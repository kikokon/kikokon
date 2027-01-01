import logging
import re
import threading
from typing import Any, Dict, Optional

from django.db import connections, transaction
from django.db.models import Case, Q, QuerySet, Value, When
from django.utils import timezone

from apps.collaboration.models import Comment
from apps.git_server.config import git_server_config
from apps.projects.models import ProjectRelease
from apps.projects.models_applications import task_repo
from apps.tasks.models import Task

from .pulls import (
    ForgejoSyncError, _api_parts, _repo_web_url, is_fork_pull, parse_forgejo_repo, proves_task, url_in_repo, was_renamed_to,
)

# Name wie vor dem Umzug, damit Log-Filter weiter greifen
logger = logging.getLogger("apps.cicd.services_forgejo")
UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
ISSUE_REF_RE = re.compile(r"(?:fixes|closes|resolves|refs)?\s*#(\d+)", re.IGNORECASE)
FINAL_TASK_STATUSES = ("DONE", "CLOSED", "WONT_DO")


def recalculate_release_readiness(release: Optional[ProjectRelease]) -> None:
    """Setzt ein geplantes Release auf READY, sobald alle zugeordneten Tasks gemergt oder DONE sind."""
    if not release or release.status != "PLANNED":
        return
    pending = release.tasks.filter(
        Q(ui_phase=Task.UiPhase.DUMMY) | (Q(forgejo_pr_merged=False) & ~Q(status__in=("DONE", "CLOSED")))
    )
    if not release.tasks.exists() or pending.exists():
        return
    ProjectRelease.objects.filter(pk=release.pk, status="PLANNED").update(status="READY", updated_at=timezone.now())


def _current_pr(task: Task):
    return Task.objects.filter(
        pk=task.pk, ui_phase=task.ui_phase, dummy_round_started_at=task.dummy_round_started_at,
        forgejo_pr_number=task.forgejo_pr_number,
    )


def _cleanup_external_merge(pr_tasks: QuerySet, head: str) -> None:
    from apps.ai_assistant import maintenance, worker_bindings
    from apps.ai_assistant.sandbox_service import TaskWorktreeService, WorktreeMergeBlock, check_merge_worktree

    try:
        task = pr_tasks.filter(forgejo_pr_merged=True).select_related("project", "application", "release").first()
        if not task or not check_merge_worktree(task, head):
            return
        result = worker_bindings.clean_up(task, TaskWorktreeService(), merge_head=head)
        if not result.get("success"):
            logger.warning("Worktree für %s nicht aufgeräumt.", task.task_key)
    except (WorktreeMergeBlock, maintenance.MaintenanceActive):
        return  # In der Wartung ruht das Aufräumen. Der Takt der Worker-Bindungen holt es danach nach.
    except Exception:
        logger.exception("Worktree nach externem Merge nicht aufgeräumt.")
    finally:
        connections.close_all()


def mark_pr_merged(
    task: Task, pr_url: str = "", *, merge_release: ProjectRelease | None = None, external_head: str = "",
) -> bool:
    """Übernimmt einen bestätigten Merge einmalig und erhält spätere PO-Status."""
    updates = {"forgejo_pr_url": pr_url} if pr_url else {}
    if task.ui_phase == Task.UiPhase.DUMMY:
        from apps.projects.services_release_merge import task_merge_release

        release = merge_release or task_merge_release(task)
        state = task.initialized_dummy_state()
        if release:
            state["dummy_release_id"] = str(release.pk)
        updates["dummy_state"] = state
    current_pr = _current_pr(task)
    changed = current_pr.filter(forgejo_pr_merged=False).update(
        forgejo_pr_merged=True,
        status=Case(When(status__in=FINAL_TASK_STATUSES, then="status"), default=Value("REVIEW")),
        updated_at=timezone.now(),
        **updates,
    )
    if changed:
        if task.forgejo_pr_number and isinstance(external_head, str) and re.fullmatch(
            r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", external_head,
        ):
            transaction.on_commit(
                lambda: threading.Thread(
                    target=_cleanup_external_merge, args=(current_pr, external_head), daemon=True,
                ).start(),
                robust=True,
            )
        task.refresh_from_db(fields=["status", "release", "dummy_state", "forgejo_pr_merged"])
        _queue_preview_cleanup(task)
        recalculate_release_readiness(task.release)
        try:
            # „Bewusst parallel“-Partner bekommen den neuen Stand: Abgleich lokal im Worktree, ohne Push
            from apps.tasks.partner_sync import sync_partners_after_merge

            sync_partners_after_merge(task)
        except Exception:  # der Merge ist erfasst; der Abgleich der Partner darf das nicht kippen

            logger.exception("[%s] Abgleich der Partner nicht angestoßen", task.task_key)
        try:
            # Ein Automatiklauf, der vor „PR mergen“ hält, ist mit dem Merge fertig; das Konzept geht weiter
            from apps.ai_assistant.automation import on_task_merged

            on_task_merged(task)
        except Exception:  # der Merge ist erfasst; der Automatiklauf darf das nicht kippen

            logger.exception("[%s] Automatiklauf nach dem Merge nicht fortgesetzt", task.task_key)
        try:
            from apps.ai_assistant.models_preview import PreviewWorker
            from apps.ai_assistant.sandbox_service import TaskWorktreeService, worker_for_worktree
            from apps.ai_assistant.worker_service import WorkerRepoMissing

            svc = TaskWorktreeService(auto_wake=False, worker=worker_for_worktree(task))
            slug = svc._task_slug(task)
            target = PreviewWorker.objects.select_related("worker").filter(pk=slug).first()
            try:
                raw_repo = target.repo_path if target else svc._raw_repo_path(task)
            except WorkerRepoMissing:
                raw_repo = ""  # Ohne Repo-Pfad gibt es keine Vorschau
            stop_worker = target.worker if target else svc.worker
            if raw_repo:
                transaction.on_commit(
                    lambda s=slug, r=raw_repo, w=stop_worker: threading.Thread(
                        target=_stop_task_preview_after_merge, args=(s, r, w), daemon=True
                    ).start()
                )
        except Exception:

            logger.exception("[%s] Preview-Stopp nach Merge nicht angestoßen", task.task_key)
        try:
            from apps.projects.dummy_stage import schedule_preview_stage_refresh

            schedule_preview_stage_refresh(task)
        except Exception:

            logger.exception("[%s] Vorschau-Stage-Aktualisierung nach Dummy-Merge nicht angestoßen", task.task_key)
    return bool(changed)


def _queue_preview_cleanup(task: Task) -> None:
    from apps.ai_assistant import pr_previews
    from apps.projects import services_apex_preview

    for service in (pr_previews, services_apex_preview):
        try:
            service.request_cleanup(task.pk, task.forgejo_pr_number)
        except Exception:
            logger.exception(
                "%s für %s konnte nicht zur Bereinigung vorgemerkt werden", service.__name__, task.task_key,
            )


def _stop_task_preview_after_merge(slug: str, raw_repo: str, worker=None) -> None:
    from apps.ai_assistant.sandbox_service import TaskWorktreeService

    try:
        TaskWorktreeService(auto_wake=False, worker=worker).stop_preview_slug_if_awake(slug, raw_repo)
    except Exception:

        logger.exception("Preview-Stopp nach Merge für %s fehlgeschlagen", slug)


def _from_renamed_repo(task: Task, saved: str, event_url: str) -> bool:
    """Ob das Ereignis aus dem Repo des Tasks kommt und die gespeicherte Adresse nur dessen früheren Namen trägt."""
    try:
        api, base_url, owner, repo, headers = _api_parts(task)
        event_url = event_url.rstrip("/").lower()
        # Zuerst ohne Anfrage: Dieselbe Nummer gibt es oft auch in anderen Projekten.
        if not event_url.endswith(f"/{owner}/{repo}".lower()):
            return False
        if event_url != f"{base_url}/{owner}/{repo}".lower() and event_url != _repo_web_url(api, headers, 3).rstrip("/").lower():
            return False
        return was_renamed_to(saved, base_url, owner, repo, headers, 3)
    except ForgejoSyncError as exc:
        logger.warning("Früherer Name des Repos zu Task %s nicht prüfbar: %s", task.id, exc)
        return False


def _find_task_for_forgejo_event(payload: Dict[str, Any], text: str, issue_number: Optional[int] = None) -> Optional[Task]:
    """Findet den Task über die Task-ID im Text oder die Nummer eines Issues, das im Repo des Ereignisses liegt."""
    for match in UUID_RE.findall(text or ""):
        task = Task.objects.select_related("project", "release").filter(id=match).first()
        if task:
            return task

    repo_url = ((payload.get("repository") or {}).get("html_url") or "").rstrip("/").lower()
    if not repo_url:
        return None  # Ohne Repository sagt eine Nummer nichts aus.
    candidate_numbers = [issue_number] if issue_number else []
    for num_str in ISSUE_REF_RE.findall(text or ""):
        num = int(num_str)
        if num not in candidate_numbers:
            candidate_numbers.append(num)

    for num in candidate_numbers:
        found = list(Task.objects.select_related("project", "application", "release").filter(forgejo_issue_number=num))
        for task in found:
            if url_in_repo(task.forgejo_issue_url, repo_url):
                return task
        for task in found:
            if task.forgejo_issue_url and _from_renamed_repo(task, task.forgejo_issue_url, repo_url):
                return task
        # Altbestand ohne gespeicherte Adresse. Repo des Tasks: Anwendung vor Projekt (auch Tasks ohne Projekt)
        old = [task for task in found if not task.forgejo_issue_url]
        if old:
            return next((task for task in old if repo_url in (task_repo(task)[0] or "").lower()), old[0])
        if found:
            logger.warning("Ereignis zu Issue #%s übergangen: Die Nummer gehört am Task zu einem anderen Repo.", num)

    return None


def _add_system_comment(task: Task, message: str) -> None:
    Comment.objects.create(
        task=task,
        author_name="Forgejo Sync",
        is_ai_agent=True,
        agent_name="forgejo",
        content=message,
    )


def process_forgejo_webhook(event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Verarbeitet eingehende Forgejo-Webhooks (pull_request, issues) ohne Auto-DONE/Auto-Deploy.
    """
    action = (payload.get("action") or "").lower()
    event = (event_type or "").lower()

    if event == "pull_request":
        pr = payload.get("pull_request") or {}
        pr_url = pr.get("html_url", "")
        pr_number = pr.get("number", "")
        pr_title = pr.get("title", "")
        pr_body = pr.get("body", "") or ""
        merged = bool(pr.get("merged", False))

        if is_fork_pull(pr, payload.get("repository")):
            # TW-488: Fremd-PRs aus Forks verknüpfen, verschieben oder mergen keinen Task
            return {"handled": False, "reason": "Pull-Request aus einem Fork wird nicht automatisch verarbeitet."}

        task = _find_task_for_forgejo_event(payload, f"{pr_title}\n{pr_body}")
        if not task:
            return {"handled": False, "reason": "Kein verknüpfter Task gefunden."}
        if task.has_archived_dummy_pr(pr_number) or (
            task.forgejo_pr_number is not None and task.forgejo_pr_number != pr_number
        ):
            return {"handled": False, "reason": "Ereignis gehört nicht zum aktuellen Pull-Request des Tasks."}
        repo_url = (payload.get("repository") or {}).get("html_url")
        git_url, _ = task_repo(task)
        if git_url and not repo_url:
            return {"handled": False, "reason": "Das Ereignis nennt kein Repository."}
        if git_url:
            try:
                event_repo = parse_forgejo_repo(repo_url.lower())
                configured_repo = parse_forgejo_repo(git_url.lower())
            except ForgejoSyncError:
                reason = git_server_config().blocking_error
                return {"handled": False, "reason": reason or "Forgejo-Repository des Ereignisses ist nicht zulässig."}
            if event_repo != configured_repo:
                return {"handled": False, "reason": "Ereignis gehört nicht zum Repository des Tasks."}
        if (
            repo_url and task.forgejo_pr_url and not url_in_repo(task.forgejo_pr_url, repo_url) and not proves_task(task, pr)
            and not _from_renamed_repo(task, task.forgejo_pr_url, repo_url)
        ):
            logger.warning("Ereignis zu PR #%s übergangen: Task %s ist mit einem anderen Repo verknüpft.", pr_number, task.id)
            return {"handled": False, "reason": "Der am Task verknüpfte Pull-Request gehört zu einem anderen Repo."}

        if action in ("opened", "reopened", "synchronize", "synchronized"):
            updates = {"forgejo_pr_url": pr_url} if pr_url else {}
            if _current_pr(task).filter(forgejo_pr_merged=False).update(
                status=Case(When(status__in=(*FINAL_TASK_STATUSES, "APPROVED"), then="status"), default=Value("REVIEW")),
                updated_at=timezone.now(),
                **updates,
            ):
                _add_system_comment(
                    task,
                    f"Forgejo Pull Request #{pr_number} ({action}) verknüpft: {pr_url}".strip(),
                )
            task.refresh_from_db(fields=["status", "forgejo_pr_merged"])
            return {"handled": True, "task_id": str(task.id), "status": task.status, "merged": task.forgejo_pr_merged}

        if action == "closed" and merged:
            from apps.projects.services_release_merge import task_merge_release

            base_ref = (pr.get("base") or {}).get("ref")
            release = task_merge_release(task)
            if release and base_ref and base_ref != (release.target_branch or "main"):
                return {"handled": False, "reason": "Merge ging nicht in den Zielbranch des Releases."}
            head = (pr.get("head") or {}).get("sha", "")
            if mark_pr_merged(task, pr_url, merge_release=release, external_head=head):
                _add_system_comment(task, f"Forgejo PR #{pr_number} gemergt.")
            task.refresh_from_db(fields=["status", "forgejo_pr_merged"])
            return {"handled": True, "task_id": str(task.id), "status": task.status, "merged": task.forgejo_pr_merged}

        if action == "closed" and task.forgejo_pr_number and repo_url and git_url:
            _queue_preview_cleanup(task)

        return {"handled": False, "reason": f"PR-Aktion '{action}' ignoriert."}

    if event == "issues" and action == "closed":
        issue = payload.get("issue") or {}
        issue_number = issue.get("number")
        issue_title = issue.get("title", "")
        issue_body = issue.get("body", "") or ""
        task = _find_task_for_forgejo_event(payload, f"{issue_title}\n{issue_body}", issue_number=issue_number)
        if not task:
            return {"handled": False, "reason": "Kein verknüpfter Task gefunden."}

        if task.status in FINAL_TASK_STATUSES:
            # Der Task ist schon erledigt (KIKokon hat das Issue meist selbst geschlossen): kein Hinweis nötig
            return {"handled": True, "task_id": str(task.id), "status": task.status}
        _add_system_comment(
            task,
            f"Forgejo Issue #{issue_number} wurde geschlossen (Status in KIKokon bleibt unter PO-Hoheit).",
        )
        return {"handled": True, "task_id": str(task.id), "status": task.status}

    return {"handled": False, "reason": f"Event '{event}' nicht relevant."}
