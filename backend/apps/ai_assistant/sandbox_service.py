import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import requests
from django.utils.crypto import salted_hmac
from ninja.errors import HttpError

from config.legacy_names import HISTORIC_REPO_META_DIR, REPO_META_DIR

if TYPE_CHECKING:
    from apps.tasks.models import Task
    from .models_workers import Worker
    from .worker_service import WorkerService

# TW-491: Neue Worktree- und Markerverzeichnisse. Worker und Backend akzeptieren beide Namen.
# TW-505: LEGACY_WORKTREES_DIR bleibt bewusst als Rückfall. Auf dem Worker liegen dort die
# laufenden Task-Worktrees (u. a. offener PRs); der Ordner wird laut Anleitung nicht verschoben
# (docs/TW-491_TECHNISCHE_BEZEICHNER.md, Schritt E). Ein vorhandener Worktree unter
# WORKTREES_DIR hat Vorrang. Ein Build-Profil unter .kikokon/ hat Vorrang vor dem historischen
# Ordner in älteren Anwendungs-Repos (HISTORIC_REPO_META_DIR).
WORKTREES_DIR = ".kikokon-worktrees"
LEGACY_WORKTREES_DIR = ".threadweaver-worktrees"
WORKTREE_DIRS = (WORKTREES_DIR, LEGACY_WORKTREES_DIR)
MERGE_STATUS_TIMEOUT = 2
READ_ACTIONS = {"status", "secret-scan", "preview/status", "preview/stop", "preview/pr-stop"}
BUILD_PROFILE_FILE = f"{REPO_META_DIR}/build-profile"
LEGACY_BUILD_PROFILE_FILE = f"{HISTORIC_REPO_META_DIR}/build-profile"


def worktree_path(repo_path: Path, slug: str) -> Path:
    """Pfad des Task-Worktrees; identisch zu ``worktree_path`` in scripts/imac_worker_preview_routes.py."""
    name = f"{repo_path.name}-{slug}"
    current = repo_path.parent / WORKTREES_DIR / name
    if current.exists():
        return current
    return repo_path.parent / LEGACY_WORKTREES_DIR / name


def is_task_worktree(path: str) -> bool:
    """True, wenn der Pfad in einem der Worktree-Verzeichnisse liegt."""
    from pathlib import PurePosixPath

    parts = PurePosixPath(path or "").parts
    return any(name in parts for name in WORKTREE_DIRS)


def worktree_has_unpushed_changes(
    status: Dict[str, Any], pr_head_sha: str, *, previous_halt_sha: str = "",
) -> bool:
    """True, wenn der Worktree uncommittete Änderungen oder eigene, noch nicht gepushte Commits hat.

    Ein älterer Worktree hinter einem inzwischen auf Forgejo weiterentwickelten PR-Kopf gilt NICHT
    als neuer lokaler Stand (TW-591).
    """
    if not status.get("exists"):
        return False
    uncommitted = [f for f in (status.get("uncommitted_files") or []) if str(f).strip()]
    if uncommitted:
        return True
    relation = str(status.get("remote_relation") or "").strip().lower()
    if relation in ("equal", "behind", "diverged"):
        return False
    if relation in ("ahead", "unpushed"):
        return True
    local_head = str(status.get("head_sha") or "").strip().lower()
    pr_head = str(pr_head_sha or "").strip().lower()
    prev_halt = str(previous_halt_sha or "").strip().lower()
    if not local_head or not pr_head or local_head == pr_head:
        return False
    if prev_halt and local_head == prev_halt and pr_head != prev_halt:
        return False
    return True


class WorktreeMergeBlock(HttpError):
    def __init__(self, code: str, message: str, confirmation: str = ""):
        super().__init__(409, message)
        self.code = code
        self.confirmation = confirmation


def worker_for_worktree(task: "Task | None") -> "Worker | None":
    """Die erste bestätigte Zuteilung gilt auch für Läufe ohne Worktree."""
    if task is None or not getattr(task, "pk", None):
        return None
    from .models_workers import TaskWorkerBinding

    binding = TaskWorkerBinding.objects.select_related("worker").filter(task_id=task.pk).first()
    if binding:
        return binding.worker
    # Vor der Einführung der Bindung war der letzte Worktree maßgeblich.
    run = task.execution_runs.filter(worker__isnull=False, worktree_path__isnull=False, queue_entry__isnull=True).exclude(
        worktree_path=""
    ).select_related("worker").first()
    return run.worker if run else None


def ensure_worktree_idle(task) -> None:
    if task.execution_runs.filter(status="PENDING").exists():
        raise WorktreeMergeBlock(
            "WORKTREE_BUSY", "Für diesen Task läuft ein KI-Lauf. Bitte vor dem Freigeben oder Mergen warten.",
        )


def _worktree_known(task) -> bool:
    """Gibt es einen Hinweis darauf, dass für den Task ein Worktree angelegt wurde?"""
    from .models_workers import TaskWorkerBinding
    from .worker_bindings import NO, UNKNOWN, unpublished_state
    from .worker_service import START_TRACKED

    if any(
        runs.exclude(worktree_path="").exclude(worktree_path=None).exists()
        for runs in (task.execution_runs, task.automation_runs, task.verify_runs)
    ):
        return True
    rows = TaskWorkerBinding.objects.filter(task=task)
    binding = rows.first()
    if not binding or binding.repo_path == "" or unpublished_state(binding) == NO:
        return False
    if binding.repo_path is None and binding.source_run_id:
        run = binding.source_run
        ctx = run.resume_context
        # _run_worker_async speichert bei Repo-Zugriff immer repo_path und cwd.
        if (run and run.worker_id == binding.worker_id and run.task_id == task.pk and ctx.get(START_TRACKED) is True
                and "post_process" in ctx and ctx.get("worktree_path") == "" and not ctx.get("repo_override")
                and "repo_path" not in ctx and "cwd" not in ctx):
            marked = rows.filter(
                pk=binding.pk, source_run=run, worker_id=run.worker_id, repo_path=None,
                unpublished=UNKNOWN, checked_at=None, hold_note="",
            ).update(repo_path="")
            return not marked
    return True


def check_merge_worktree(task, pr_head: str) -> bool:
    """Prüft den Merge und gibt zurück, ob ein sauberer Worktree vorhanden ist."""
    from .worker_service import WorkerRepoMissing

    ensure_worktree_idle(task)
    try:
        status = TaskWorktreeService().get_worktree_status(task, merge_head=pr_head)
    except WorkerRepoMissing:
        # Ohne Repo-Pfad kann kein Worktree entstanden sein. Ist doch einer bekannt, bleibt die Sperre.
        status = {} if _worktree_known(task) else {"supported": True, "exists": False}
    except (OSError, subprocess.SubprocessError, requests.RequestException, ValueError):
        status = {}
    ensure_worktree_idle(task)
    if status.get("supported") is not True or not isinstance(status.get("exists"), bool):
        code = "WORKTREE_UNAVAILABLE"
        message = "Worktree nicht prüfbar. Der Worker ist nicht erreichbar oder konnte den Stand nicht ermitteln."
    elif not status["exists"]:
        return False
    else:
        # Ältere Worker vergleichen mit dem lokal gespeicherten origin-Ref.
        # Dessen Beziehung zum Worktree gilt nur für den abgefragten PR-Kopf.
        remote_sha = status.get("remote_sha")
        if remote_sha is not None and remote_sha != pr_head:
            status = {**status, "remote_relation": ""}
        if not worktree_has_unpushed_changes(status, pr_head) and status.get("remote_relation") != "diverged":
            return True
        code = "WORKTREE_CHANGED"
        files = set(status.get("uncommitted_files") or [])
        if status.get("head_sha") != pr_head and status.get("remote_relation") != "behind":
            files.update(status.get("changed_files") or [])
        count = len(files)
        message = "Lokale Commits im Worktree sind noch nicht im Pull-Request."
        if count == 1:
            message = "Im Worktree ist 1 Datei noch nicht im Pull-Request."
        elif count > 1:
            message = f"Im Worktree sind {count} Dateien noch nicht im Pull-Request."
    # Die Bestätigung gilt nur für die angezeigte Warnung zu diesem Task und PR-Stand.
    confirmation = salted_hmac(
        "worktree-merge", f"{task.pk}:{pr_head}:{code}:{status.get('head_sha')}:{message}",
        algorithm="sha256",
    ).hexdigest()
    raise WorktreeMergeBlock(code, message, confirmation)


class TaskWorktreeService:
    """
    Verwaltet isolierte Git-Worktrees pro Task, damit KI-Umsetzungen
    in einem geschützten Branch laufen und erst nach expliziter Freigabe
    in den Basis-Branch (z. B. main) übernommen werden.
    """

    MAX_DIFF_CHARS = 25000

    def __init__(self, auto_wake: bool = False, *, quick_status: bool = False, worker: "Worker | None" = None):
        self.auto_wake = auto_wake
        self.quick_status = quick_status
        self.worker = worker
        # Nur worker_bindings räumt unter der eigenen Sperrfrist auf.
        self.cleaning = False

    def _worker_client(self, task: "Task | None" = None) -> "WorkerService":
        from .worker_service import WorkerService

        return WorkerService(self.worker or worker_for_worktree(task))

    def _run_git(self, cwd: Path, args: List[str], timeout: int = 30) -> subprocess.CompletedProcess:
        return subprocess.run(
            # Eine Abfrage trägt sonst nebenbei Dateizeiten in den Index ein.
            ["git", "--no-optional-locks", "-c", "diff.autoRefreshIndex=false", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    def _raw_repo_path(self, task, repo_path_override: Optional[str] = None) -> str:
        from .worker_service import worker_repo_path

        raw = (repo_path_override or "").strip()
        worker = self.worker or worker_for_worktree(task)
        if worker is None and task is not None and getattr(task, "project", None) is not None:
            worker = self._worker_client(task).worker
        return worker_repo_path(worker, task, fallback=raw)

    def _git_url(self, task) -> str:
        from apps.projects.models_applications import task_repo

        return task_repo(task)[0]

    def _resolve_repo_path(self, task, repo_path_override: Optional[str] = None, *, timeout: int = 30) -> Optional[Path]:
        if self.worker or worker_for_worktree(task):
            return None
        raw = self._raw_repo_path(task, repo_path_override)
        if not raw:
            return None
        path = Path(raw)
        if not path.exists() or not path.is_dir():
            return None
        if task is not None and self._worker_client(task).worker is not None:
            return None
        probe = self._run_git(path, ["rev-parse", "--is-inside-work-tree"], timeout=timeout)
        if probe.returncode != 0 or probe.stdout.strip() != "true":
            return None
        return path

    def _direct_preview_worker(self, target, bound, validate):
        from .models_workers import Worker
        from .worker_selection import MissingSpecialCapability, SpecialWorkerError, supports_special
        from .worker_service import CLI_WORKER_DISABLED_MESSAGE, WorkerService, is_cli_worker_enabled

        if not is_cli_worker_enabled():
            raise SpecialWorkerError(CLI_WORKER_DISABLED_MESSAGE)

        if target is not None:
            client = WorkerService(target.worker)
            if not client.base_url:
                raise SpecialWorkerError(f"Worker {target.worker.name} für preview nicht erreichbar.")
            if validate:
                validate(client.base_url)
            return client

        workers = [bound] if bound is not None else list(Worker.objects.all())
        if not workers:
            workers = [None]

        candidates, disturbed = [], ""
        for worker in workers:
            known = worker is not None and worker.status_checked_at is not None
            if known and not supports_special(worker.capabilities, "preview"):
                continue
            if worker is not None and (problem := worker.config_problem):
                if bound is not None:
                    raise SpecialWorkerError(problem)
                disturbed = disturbed or problem
                continue
            client = WorkerService(worker)
            if not client.base_url:
                continue
            candidates.append((known, client))

        if not candidates and disturbed:
            raise SpecialWorkerError(disturbed)
        if not candidates:
            if bound is not None:
                raise MissingSpecialCapability(f"Worker {bound.name} meldet die Fähigkeit preview nicht.")
            raise MissingSpecialCapability("Kein Worker meldet die Fähigkeit preview.")

        known, client = candidates[0]
        if known or len(candidates) == 1:
            if validate:
                validate(client.base_url)
            return client
        return None

    def _preview_worker(self, action, payload, task):
        from apps.cicd.services import validate_deploy_url

        from .models_preview import PreviewWorker
        from .worker_selection import special_worker
        from .worker_service import validate_worker_paths, worker_repo_path

        slug = payload["slug"]
        is_start = action in ("preview/start", "preview/pr-start")
        target = None if is_start else PreviewWorker.objects.select_related("worker").filter(pk=slug).first()
        bound = target.worker if target else (worker_for_worktree(task) or self.worker)
        pr_preview = slug.startswith("pr-")
        validate = validate_deploy_url if pr_preview else None
        worker = None
        status = {}
        if not is_start:
            worker = self._direct_preview_worker(target, bound, validate)
        if worker is None:
            worker, status = special_worker(
                "preview", bound=bound,
                wake=action == "preview/start" or (action == "preview/pr-start" and self.auto_wake),
                timeout=1.0, max_wait=18,
                validate=validate,
            )
        if target:
            payload["repo_path"] = target.repo_path
        elif task is not None and "repo_path" in payload:
            payload["repo_path"] = worker_repo_path(worker.worker, task, fallback=payload.get("repo_path", ""))
        if "repo_path" in payload and (payload["repo_path"] or (worker.worker and worker.worker.repo_root.strip())):
            validate_worker_paths(worker.worker, payload["repo_path"], status=status)
        if worker.worker and is_start:
            PreviewWorker.objects.get_or_create(
                slug=slug,
                defaults={"worker": worker.worker, "repo_path": payload.get("repo_path", "")},
            )
        return worker, status

    def _stop_previous_preview(self, action: str, slug: str, previous) -> None:
        import logging

        from apps.cicd.services import validate_deploy_url

        from .worker_service import WorkerService, is_cli_worker_enabled, validate_worker_paths

        if not is_cli_worker_enabled():
            return
        try:
            client = WorkerService(previous.worker)
            if not client.base_url:
                return
            if slug.startswith("pr-"):
                validate_deploy_url(client.base_url)
            if previous.repo_path or previous.worker.repo_root.strip():
                validate_worker_paths(previous.worker, previous.repo_path)
            stop_action = "preview/pr-stop" if action == "preview/pr-start" else "preview/stop"
            client.post_json(
                f"/worktree/{stop_action}",
                {"repo_path": previous.repo_path, "slug": slug},
                timeout=10,
            )
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Frühere Vorschau %s auf Worker %s konnte nach Umzug nicht gestoppt werden: %s",
                slug, previous.worker.name, exc,
            )

    # `unclear` in der Antwort heißt: Der Worker hat die Frage nicht beantwortet, `exists` sagt dann nichts aus.
    def _call_remote_worktree(
        self, action: str, payload: Dict[str, Any], timeout: int = 30, *, task: "Task | None" = None,
    ) -> Optional[Dict[str, Any]]:
        """Aufruf am Worker. Schreibende Aktionen machen den gespeicherten Prüfstand der Bindung ungültig."""
        from apps.tasks.models import Task

        if action in READ_ACTIONS or self.cleaning or not isinstance(task, Task) or not task.pk:
            return self._request_worktree(action, payload, timeout, task=task)
        from . import worker_bindings

        if not worker_bindings.begin_write(task.pk):
            return {
                "supported": False, "exists": False, "success": False, "message": worker_bindings.CLEANING_MESSAGE,
            }
        try:
            return self._request_worktree(action, payload, timeout, task=task)
        finally:
            # Eine Prüfung während der Änderung kann den Zwischenstand gelesen haben.
            worker_bindings.invalidate(task.pk)

    def _request_worktree(
        self, action: str, payload: Dict[str, Any], timeout: int = 30, *, task: "Task | None" = None,
    ) -> Optional[Dict[str, Any]]:
        from . import maintenance

        if action in READ_ACTIONS:
            return self._send_worktree(action, payload, timeout, task=task)
        try:
            # Vor dem Wecken: In der Wartung (TW-826) beginnt am Worktree nichts Neues.
            with maintenance.work("Vorschau" if action.startswith("preview/") else "Worktree ändern", timeout_sec=timeout):
                return self._send_worktree(action, payload, timeout, task=task)
        except maintenance.MaintenanceActive as exc:
            return {"supported": False, "exists": False, "success": False, "message": str(exc)}

    def _send_worktree(
        self, action: str, payload: Dict[str, Any], timeout: int = 30, *, task: "Task | None" = None,
    ) -> Optional[Dict[str, Any]]:
        from .worker_selection import SpecialWorkerError
        from .worker_service import WorkerRepoError, missing_repo_message, validate_worker_paths

        try:
            preview = action.startswith("preview/")
            if preview:
                worker, worker_status = self._preview_worker(action, payload, task)
            else:
                worker = self._worker_client(task)
                worker_status = {}
            if "merge_head" in payload and not worker.base_url:
                # Ohne eingerichteten Remote-Worker gibt es nur lokale Worktrees.
                return {"supported": True, "exists": False}
            if not preview and getattr(self, "auto_wake", False):
                wake_res = worker.ensure_awake(max_wait_sec=2) if self.quick_status else worker.ensure_awake()
                if not wake_res.get("is_awake") or not wake_res.get("agent_reachable", True):
                    if self.quick_status:
                        return {"deferred": True}
                    return {
                        "supported": False,
                        "exists": False,
                        "success": False,
                        "unclear": True,
                        "message": wake_res.get("message") or "Worker konnte nicht geweckt werden.",
                        "wake_attempted": bool(wake_res.get("wake_attempted")),
                    }
                worker_status = wake_res.get("status") or {}
                capabilities = worker_status.get("capabilities")
                if action == "sync" and capabilities is not None and "worktree_sync" not in capabilities:
                    return {"legacy": True}
            elif not preview and worker.worker is not None and worker.worker.repo_root:
                worker_status = worker.get_status()
            if payload.get("keep_head"):
                # Gespeicherte Fähigkeiten reichen nicht: Der Worker kann inzwischen zurückgesetzt worden sein.
                if "keep_head" not in ((worker_status or worker.get_status()).get("capabilities") or []):
                    return {"supported": False, "exists": False, "message": (
                        "Der Worker kann für eine Analyse noch keinen Worktree anlegen (Fähigkeit keep_head fehlt). "
                        "Bitte den Worker aktualisieren.")}
            if not preview:
                validate_worker_paths(worker.worker, payload["repo_path"], status=worker_status)
            if action in ("preview/start", "preview/pr-start"):
                from .worker_queue import hold_worker

                with hold_worker(worker, timeout_sec=timeout):
                    status, data = worker.post_json(f"/worktree/{action}", payload, timeout)
            else:
                status, data = worker.post_json(f"/worktree/{action}", payload, timeout)
            if action == "prepare" and status == 200 and data.get("code") == "ORIGIN_UNCONFIRMED":
                worker.confirm_repo_origin(self._git_url(task), payload["repo_path"], timeout)
                status, data = worker.post_json("/worktree/prepare", payload, timeout)
            elif action == "prepare" and status == 200 and worker.worker and worker.worker.auto_ensure_repo:
                missing = missing_repo_message(worker.worker, task, payload["repo_path"], data.get("message"))
                if missing:
                    try:
                        worker.setup_project_repo(task.project, task=task, status=worker_status, auto=True)
                    except WorkerRepoError as exc:
                        return {"supported": False, "exists": False, "repo_missing": True, "message": str(exc)}
                    status, data = worker.post_json("/worktree/prepare", payload, timeout)
            if status == 404 and action == "sync":
                return {"legacy": True}
            if status == 404:
                return {
                    "supported": False,
                    "exists": False,
                    "success": False,
                    "unclear": True,
                    "message": f"Worker stellt /worktree/{action} noch nicht bereit (HTTP 404).",
                }
            if status >= 400:
                raise requests.HTTPError(f"HTTP {status}")
            if data.get("supported") is False or data.get("success") is False:
                missing = missing_repo_message(worker.worker, task, payload.get("repo_path", ""), data.get("message"))
                if missing:
                    return {
                        "supported": False, "exists": False, "success": False,
                        "repo_missing": True, "message": missing,
                    }
            if data.get("worktree_path") and worker.worker is not None:
                validate_worker_paths(worker.worker, payload["repo_path"], cwd=data["worktree_path"])
                if len(data["worktree_path"]) > 500:
                    raise WorkerRepoError("Der Worktree-Pfad ist zu lang.")
            if action in ("preview/start", "preview/pr-start") and data.get("success") and worker.worker:
                from .models_preview import PreviewWorker

                slug = payload["slug"]
                previous = PreviewWorker.objects.select_related("worker").filter(pk=slug).first()
                PreviewWorker.objects.update_or_create(
                    slug=slug, defaults={"worker": worker.worker, "repo_path": payload.get("repo_path", "")},
                )
                if previous and previous.worker_id != worker.worker_id:
                    self._stop_previous_preview(action, slug, previous)
            if action in ("preview/stop", "preview/pr-stop") and data.get("success"):
                from .models_preview import PreviewWorker

                PreviewWorker.objects.filter(pk=payload["slug"], worker_id=worker.worker_id).delete()
            return data
        except SpecialWorkerError as exc:
            if action in ("preview/start", "preview/pr-start") and exc.sleeping:
                return {
                    "supported": True,
                    "exists": False,
                    "success": False,
                    "retryable": True,
                    "message": str(exc),
                }
            return {"supported": False, "exists": False, "success": False, "unclear": True, "message": str(exc)}
        except WorkerRepoError as exc:
            return {"supported": False, "exists": False, "success": False, "unclear": True, "message": str(exc)}
        except requests.Timeout as exc:
            if self.quick_status:
                return {"deferred": True}
            return {"supported": False, "exists": False, "success": False, "timed_out": True, "unclear": True, "message": str(exc)}
        except Exception as exc:
            return {
                "supported": False,
                "exists": False,
                "success": False,
                "unclear": True,
                "message": f"Remote-Worktree über Worker nicht erreichbar: {exc}",
            }

    @staticmethod
    def base_slug(task) -> str:
        num = getattr(task, "task_number", None)
        short_id = str(getattr(task, "id", "task"))[:8]
        return f"tw-{num}" if num else re.sub(r"[^a-zA-Z0-9_-]", "", short_id) or "task"

    def _task_slug(self, task) -> str:
        slug = self.base_slug(task)
        if getattr(task, "dummy_round_started_at", None):
            round_number = task.initialized_dummy_state()["round"]
            return f"{slug}-dummy-{round_number}"
        return slug

    def _branch_name(self, task) -> str:
        return f"ai/{self._task_slug(task)}"

    @staticmethod
    def release_base_branch(task) -> str:
        """Zielbranch des Releases, dem der Task zugeordnet ist; leer = Standardbranch des Repos (origin/HEAD).

        Abzweigen, Vergleichen, Abgleichen und der Pull-Request müssen denselben Branch meinen. Sonst
        zweigt ein Hotfix-Task von main ab, und sein PR zeigt auf den Hotfix-Branch.
        """
        if getattr(task, "ui_phase", None) == "DUMMY":
            from apps.projects.services_release_merge import task_merge_release

            release = task_merge_release(task)
            return (release.target_branch or "main").strip() if release else ""
        if not getattr(task, "release_id", None):
            return ""
        try:
            return (task.release.target_branch or "main").strip()
        except Exception:  # Release inzwischen gelöscht
            return ""

    def _worktree_path(self, repo_path: Path, task) -> Path:
        return worktree_path(repo_path, self._task_slug(task))

    def _current_branch(self, repo_path: Path) -> str:
        res = self._run_git(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"])
        name = res.stdout.strip()
        return name if res.returncode == 0 and name and name != "HEAD" else "main"

    def _remember_repo(self, task, repo: str) -> None:
        """Hält an einer bestehenden Bindung fest, in welchem Repo der Worktree liegt. Neue Bindungen kennen es selbst."""
        from .models_workers import TaskWorkerBinding

        worker = self.worker or worker_for_worktree(task)
        if worker is not None and getattr(task, "pk", None):
            TaskWorkerBinding.objects.filter(task_id=task.pk, worker=worker).exclude(repo_path=repo).update(repo_path=repo)

    def prepare_worktree(self, task, repo_path_override: Optional[str] = None, *, keep_head: bool = False) -> Dict[str, Any]:
        """`keep_head`: Der Worker zieht einen vorhandenen Worktree nicht auf den neuen Stand des Zweigs."""
        raw_repo = self._raw_repo_path(task, repo_path_override)
        repo_path = self._resolve_repo_path(task, repo_path_override)
        if not repo_path:
            if raw_repo:
                payload: Dict[str, Any] = {
                    "repo_path": raw_repo,
                    "branch": self._branch_name(task),
                    "slug": self._task_slug(task),
                    "base_branch": self.release_base_branch(task),
                    **({"keep_head": True} if keep_head else {}),
                }
                remote = self._call_remote_worktree(
                    "prepare",
                    payload,
                    task=task,
                    timeout=90,
                )
                if remote is not None:
                    if remote.get("supported") and remote.get("worktree_path"):
                        self._remember_repo(task, raw_repo)
                    return remote
            return {
                "supported": False,
                "exists": False,
                "message": "Kein lokales Git-Repository unter repo_path gefunden (Worktree-Isolation übersprungen).",
            }

        branch = self._branch_name(task)
        wt_path = self._worktree_path(repo_path, task)
        base_branch = self._current_branch(repo_path)

        if wt_path.exists():
            status = self.get_worktree_status(task, repo_path_override=str(repo_path))
            status["supported"] = True
            status["message"] = f"Bestehender geschützter Worktree ({branch}) wird weiterverwendet."
            return status

        wt_path.parent.mkdir(parents=True, exist_ok=True)
        branch_exists = self._run_git(repo_path, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"]).returncode == 0

        if branch_exists:
            add_res = self._run_git(repo_path, ["worktree", "add", str(wt_path), branch])
        else:
            add_res = self._run_git(repo_path, ["worktree", "add", "-b", branch, str(wt_path), base_branch])

        if add_res.returncode != 0:
            return {
                "supported": False,
                "exists": False,
                "branch": branch,
                "base_branch": base_branch,
                "worktree_path": str(wt_path),
                "message": f"Worktree konnte nicht angelegt werden: {add_res.stderr.strip() or add_res.stdout.strip()}",
            }

        status = self.get_worktree_status(task, repo_path_override=str(repo_path))
        status["supported"] = True
        status["message"] = f"Geschützter Worktree erstellt ({branch} auf Basis von {base_branch})."
        return status

    def get_worktree_status(
        self, task, repo_path_override: Optional[str] = None, *, sync_remote: bool = False,
        merge_head: Optional[str] = None,
    ) -> Dict[str, Any]:
        raw_repo = self._raw_repo_path(task, repo_path_override)
        timeout = MERGE_STATUS_TIMEOUT if merge_head is not None or self.quick_status else 30
        repo_path = self._resolve_repo_path(task, repo_path_override, timeout=timeout)
        if not repo_path:
            if raw_repo:
                payload: Dict[str, Any] = {
                    "repo_path": raw_repo,
                    "branch": self._branch_name(task),
                    "slug": self._task_slug(task),
                    "base_branch": self.release_base_branch(task),
                }
                if sync_remote:
                    payload["sync_remote"] = True
                if merge_head is not None:
                    payload["merge_head"] = merge_head
                remote = self._call_remote_worktree(
                    "status",
                    payload,
                    task=task,
                    timeout=90 if sync_remote else timeout,
                )
                if remote is not None:
                    if merge_head is not None and (
                        not isinstance(remote, dict) or remote.get("exists") and (
                            not remote.get("head_sha") or not isinstance(remote.get("uncommitted_files"), list)
                        )
                    ):
                        return {"supported": False}
                    return remote
            return {
                "supported": merge_head is not None and not raw_repo,
                "exists": False,
                "branch": "",
                "base_branch": "",
                "worktree_path": "",
                "has_changes": False,
                "changed_files": [],
                "uncommitted_files": [],
                "diff_stat": "",
                "diff": "",
                "diff_truncated": False,
                "message": "Kein lokales Git-Repository konfiguriert.",
            }

        branch = self._branch_name(task)
        wt_path = self._worktree_path(repo_path, task)
        if merge_head is not None:
            return self._local_merge_status(wt_path, merge_head)
        base_branch = self._current_branch(repo_path)

        if not wt_path.exists():
            return {
                "supported": True,
                "exists": False,
                "branch": branch,
                "base_branch": base_branch,
                "worktree_path": str(wt_path),
                "has_changes": False,
                "changed_files": [],
                "uncommitted_files": [],
                "diff_stat": "",
                "diff": "",
                "diff_truncated": False,
                "message": "Noch kein aktiver Worktree für diesen Task.",
            }

        # Gleiches versioniertes Profil wie beim Freigabe-Gate des Workers.
        marker = BUILD_PROFILE_FILE
        entry = self._run_git(wt_path, ["ls-tree", "HEAD", "--", marker])
        if not entry.returncode and not entry.stdout:
            legacy_entry = self._run_git(wt_path, ["ls-tree", "HEAD", "--", LEGACY_BUILD_PROFILE_FILE])
            if legacy_entry.returncode or legacy_entry.stdout:
                marker, entry = LEGACY_BUILD_PROFILE_FILE, legacy_entry
        profile_info = {"build_profile": ""}
        if entry.returncode:
            profile_info = {"build_profile_error": "Build-Profil des Worktrees nicht lesbar."}
        elif entry.stdout:
            value = self._run_git(wt_path, ["show", f"HEAD:{marker}"])
            if value.returncode or not entry.stdout.startswith(("100644 blob ", "100755 blob ")) or value.stdout.strip() not in ("jakarta-angular", "bestand-eap"):
                profile_info = {"build_profile_error": "Ungültiges Build-Profil im Worktree."}
            else:
                profile_info = {"build_profile": value.stdout.strip()}

        porcelain = self._run_git(wt_path, ["status", "--porcelain"]).stdout
        changed_files = [line[3:].strip() for line in porcelain.splitlines() if line.strip()]

        # Compare both committed and uncommitted changes against base_branch
        diff_stat = self._run_git(wt_path, ["diff", "--stat", base_branch]).stdout.strip()
        if not diff_stat and changed_files:
            diff_stat = f"{len(changed_files)} Datei(en) geändert/neu (uncommitted)"

        raw_diff = self._run_git(wt_path, ["diff", base_branch]).stdout
        diff_truncated = len(raw_diff) > self.MAX_DIFF_CHARS
        diff_preview = raw_diff[: self.MAX_DIFF_CHARS] if diff_truncated else raw_diff

        ahead_res = self._run_git(wt_path, ["rev-list", "--count", f"{base_branch}..HEAD"])
        ahead_commits = int(ahead_res.stdout.strip() or "0") if ahead_res.returncode == 0 else 0
        has_changes = bool(changed_files) or ahead_commits > 0

        return {
            "supported": True,
            "exists": True,
            "branch": branch,
            "base_branch": base_branch,
            "worktree_path": str(wt_path),
            "head_sha": self._run_git(wt_path, ["rev-parse", "HEAD"]).stdout.strip(),
            "has_changes": has_changes,
            **profile_info,
            "changed_files": changed_files,
            "uncommitted_files": changed_files,
            "diff_stat": diff_stat,
            "diff": diff_preview,
            "diff_truncated": diff_truncated,
            "message": (
                f"{len(changed_files)} geänderte Datei(en) im geschützten Worktree ({branch})."
                if has_changes
                else f"Geschützter Worktree ({branch}) aktiv, noch keine Änderungen."
            ),
        }

    def _local_merge_status(self, path: Path, pr_head: str) -> Dict[str, Any]:
        if not path.exists():
            return {"supported": True, "exists": False}
        head = self._run_git(path, ["rev-parse", "HEAD"], timeout=MERGE_STATUS_TIMEOUT)
        open_files = self._run_git(
            path, ["--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames"],
            timeout=MERGE_STATUS_TIMEOUT,
        )
        if head.returncode or open_files.returncode or not head.stdout.strip():
            return {"supported": False}
        sha = head.stdout.strip()
        uncommitted = [entry[3:] for entry in open_files.stdout.split("\0") if entry]
        files = set(uncommitted)
        relation = ""
        if sha == pr_head:
            relation = "equal"
        if sha != pr_head and re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", pr_head):
            ancestor = self._run_git(path, ["merge-base", "--is-ancestor", sha, pr_head], timeout=MERGE_STATUS_TIMEOUT)
            relation = "behind" if not ancestor.returncode else "unpushed"
            if relation == "unpushed":
                diff = self._run_git(
                    path, ["diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", "--no-renames", pr_head, "HEAD"],
                    timeout=MERGE_STATUS_TIMEOUT,
                )
                if not diff.returncode:
                    files.update(filter(None, diff.stdout.split("\0")))
        return {
            "supported": True, "exists": True, "head_sha": sha, "remote_relation": relation,
            "uncommitted_files": uncommitted, "changed_files": sorted(files),
        }

    def approve_and_merge(
        self,
        task,
        commit_message: Optional[str] = None,
        repo_path_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        raw_repo = self._raw_repo_path(task, repo_path_override)
        repo_path = self._resolve_repo_path(task, repo_path_override)
        if not repo_path:
            if raw_repo:
                remote = self._call_remote_worktree(
                    "approve",
                    {
                        "repo_path": raw_repo,
                        "branch": self._branch_name(task),
                        "slug": self._task_slug(task),
                        "commit_message": commit_message,
                        "push": True,
                    },
                    task=task,
                    timeout=60,
                )
                if remote is not None:
                    return remote
            return {"success": False, "message": "Kein lokales Git-Repository gefunden."}

        branch = self._branch_name(task)
        wt_path = self._worktree_path(repo_path, task)
        base_branch = self._current_branch(repo_path)

        if not wt_path.exists():
            return {"success": False, "message": "Kein aktiver Worktree zum Übernehmen vorhanden."}

        # Check main repo working tree is clean so merge is safe
        main_status = self._run_git(repo_path, ["status", "--porcelain"]).stdout.strip()
        if main_status:
            return {
                "success": False,
                "message": (
                    f"Im Haupt-Repository ({base_branch}) liegen noch uncommittete Änderungen. "
                    "Bitte zuerst committen oder stashen, bevor der KI-Worktree gemergt wird."
                ),
            }

        # Stage and commit any uncommitted work inside the worktree
        wt_status = self._run_git(wt_path, ["status", "--porcelain"]).stdout.strip()
        if wt_status:
            add_res = self._run_git(wt_path, ["add", "-A"])
            if add_res.returncode != 0:
                return {"success": False, "message": f"git add fehlgeschlagen: {add_res.stderr.strip()}"}
            slug = self._task_slug(task).upper()
            msg = (commit_message or "").strip() or f"feat({slug}): {getattr(task, 'title', 'KI-Umsetzung')[:72]}"
            commit_res = self._run_git(wt_path, ["commit", "-m", msg])
            if commit_res.returncode != 0:
                return {
                    "success": False,
                    "message": f"Commit im Worktree fehlgeschlagen: {commit_res.stderr.strip() or commit_res.stdout.strip()}",
                }

        ahead_res = self._run_git(repo_path, ["rev-list", "--count", f"{base_branch}..{branch}"])
        ahead_commits = int(ahead_res.stdout.strip() or "0") if ahead_res.returncode == 0 else 0
        if ahead_commits == 0:
            return {"success": False, "message": "Keine Änderungen zum Übernehmen vorhanden."}

        merge_msg = (commit_message or "").strip() or f"merge({self._task_slug(task).upper()}): Freigegebene KI-Umsetzung"
        merge_res = self._run_git(repo_path, ["merge", "--no-ff", branch, "-m", merge_msg])
        if merge_res.returncode != 0:
            self._run_git(repo_path, ["merge", "--abort"])
            return {
                "success": False,
                "message": f"Merge-Konflikt mit {base_branch} – Merge wurde abgebrochen: {merge_res.stderr.strip() or merge_res.stdout.strip()}",
            }

        merge_sha = self._run_git(repo_path, ["rev-parse", "--short", "HEAD"]).stdout.strip()

        # Clean up temporary worktree & branch after successful merge
        self._cleanup_worktree(repo_path, wt_path, branch, force_branch=False)

        return {
            "success": True,
            "merge_commit_sha": merge_sha,
            "branch": branch,
            "base_branch": base_branch,
            "message": f"Änderungen aus {branch} freigegeben und in {base_branch} übernommen ({merge_sha}).",
        }

    def sync_branch(self, task, repo: str, base: str) -> Dict[str, Any]:
        """Lokaler Abgleich im Hintergrund. Nur ein fehlender Endpunkt erlaubt den alten KI-Weg."""
        return self._call_remote_worktree(
            "sync",
            {
                "repo_path": self._raw_repo_path(task, repo),
                "branch": self._branch_name(task),
                "slug": self._task_slug(task),
                "base_branch": base,
            },
            task=task,
            timeout=1200,
        ) or {}

    def publish_branch(
        self, task, commit_message: Optional[str] = None, build_check: str = "", merge_remote: bool = False,
    ) -> Dict[str, Any]:
        """Committet den Worktree und pusht den Task-Zweig nach origin (Grundlage für den Pull-Request).

        Erfolg nur bei bestätigtem Push. Nur über den Worker (dort liegen Worktrees und Zugangsdaten).
        """
        raw_repo = self._raw_repo_path(task)
        if not raw_repo:
            return {"success": False, "pushed": False, "message": "Am Projekt ist kein Repo-Pfad (Worker) eingetragen."}
        from apps.ai_assistant.verify_runs import timeout_seconds
        from apps.projects.models_applications import task_application
        app = task_application(task)

        remote = self._call_remote_worktree(
            "publish-checked" if build_check else "publish",
            {
                "repo_path": raw_repo,
                "branch": self._branch_name(task),
                "slug": self._task_slug(task),
                "base_branch": self.release_base_branch(task),
                "commit_message": commit_message or f"feat({self._task_slug(task).upper()}): {getattr(task, 'title', '')[:72]}",
                "build_check": build_check,
                "eap_build": app.eap_build if app else None,
                "build_timeout_sec": timeout_seconds(),
                "merge_remote": bool(merge_remote and not build_check),
            },
            task=task,
            timeout=180,
        )
        remote = remote or {}
        remote["pushed"] = bool(remote.get("success") and remote.get("pushed"))
        remote["success"] = remote["pushed"]
        return remote

    def squash_branch(self, task, expected_head: str = "") -> Dict[str, Any]:
        """Fasst die Commits des Task-Zweigs zusammen und pusht mit --force-with-lease (TW-514, nur Worker).

        Der Worker prüft: nur ai/<slug>, nie der Zielbranch; Tree unverändert; Secret-Scan des neuen Commits
        ohne Fund; Lease gegen expected_head (PR-Head auf Forgejo). Danach steht der Worktree auf dem neuen Commit.
        """
        raw_repo = self._raw_repo_path(task)
        if not raw_repo:
            return {"success": False, "pushed": False, "message": "Am Projekt ist kein Repo-Pfad (Worker) eingetragen."}
        branch = self._branch_name(task)
        base = self.release_base_branch(task)
        if branch in ("main", "master") or (base and branch == base):
            return {"success": False, "pushed": False, "message": "Zusammenfassen ist für den Zielbranch nicht erlaubt."}
        remote = self._call_remote_worktree(
            "squash",
            {
                "repo_path": raw_repo,
                "branch": branch,
                "slug": self._task_slug(task),
                "base_branch": base,
                "expected_head": expected_head,
                "commit_message": f"feat({self._task_slug(task).upper()}): {getattr(task, 'title', '')[:72]}",
            },
            task=task,
            timeout=420,
        )
        remote = remote or {}
        remote["success"] = bool(remote.get("success") and remote.get("pushed"))
        return remote

    def secret_scan_head(self, task) -> Dict[str, Any]:
        """Secret-Scan über den committeten Stand des Task-Zweigs als ein Commit (TW-514, nur lesend)."""
        raw_repo = self._raw_repo_path(task)
        if not raw_repo:
            return {"supported": False, "message": "Am Projekt ist kein Repo-Pfad (Worker) eingetragen."}
        return self._call_remote_worktree(
            "secret-scan",
            {
                "repo_path": raw_repo,
                "branch": self._branch_name(task),
                "slug": self._task_slug(task),
                "base_branch": self.release_base_branch(task),
            },
            task=task,
            timeout=150,
        ) or {"supported": False}

    def repo_health(self, repo_path: str, *, detect_eap=False) -> Dict[str, Any]:
        """Zustand des Worker-Klons: lokales main vs. Forgejo, Worktrees, Migrations-Kollisionen."""
        try:
            from .worker_service import validate_worker_paths

            worker = self._worker_client()
            # Die Erkennung (detect_eap) löst der Benutzer aus, die übrigen Aufrufe sind Anzeigen.
            if not detect_eap and (outage := worker.polled_outage()):
                return {"supported": False, "message": outage}
            worker_status = worker.get_status(timeout=1.0)
            if not worker_status.get("is_awake"):
                if worker.is_off is True:
                    return {"supported": False, "message": worker_status["status_detail"]}
                if worker_status.get("always_on"):
                    return {"supported": False, "message": "Worker nicht erreichbar. Repo-Zustand derzeit unbekannt."}
                return {"supported": False, "message": "Worker schläft – Repo-Zustand wird beim nächsten Wachsein geprüft."}
            validate_worker_paths(worker.worker, repo_path, status=worker_status)
            status, data = worker.post_json(
                "/repo/health", {"repo_path": repo_path, "detect_eap": detect_eap}, timeout=90,
            )
            if status == 404:
                return {"supported": False, "message": "Worker kennt /repo/health noch nicht (Routen-Modul aktualisieren)."}
            if status >= 400:
                raise requests.HTTPError(f"HTTP {status}")
            return data
        except Exception as exc:
            return {"supported": False, "message": f"Worker nicht erreichbar: {exc}"}

    def discard_worktree(
        self, task, repo_path_override: Optional[str] = None, *, merge_head: Optional[str] = None,
    ) -> Dict[str, Any]:
        raw_repo = self._raw_repo_path(task, repo_path_override)
        repo_path = self._resolve_repo_path(task, repo_path_override)
        if not repo_path:
            if raw_repo:
                payload = {"repo_path": raw_repo, "branch": self._branch_name(task), "slug": self._task_slug(task)}
                action = "discard"
                if merge_head is not None:
                    # Ältere Worker würden einen zusätzlichen Parameter bei „discard“ ignorieren.
                    action = "cleanup-merged"
                    payload["merge_head"] = merge_head
                remote = self._call_remote_worktree(action, payload, task=task)
                if remote is not None:
                    return remote
            return {"success": False, "message": "Kein lokales Git-Repository gefunden."}

        branch = self._branch_name(task)
        wt_path = self._worktree_path(repo_path, task)
        if merge_head is None:
            self._cleanup_worktree(repo_path, wt_path, branch, force_branch=True)
        else:
            status = self._local_merge_status(wt_path, merge_head)
            if status.get("remote_relation") not in ("equal", "behind") or status["uncommitted_files"]:
                return {"success": False, "message": "Worktree nicht mehr sauber oder nicht prüfbar."}
            ensure_worktree_idle(task)
            removed = self._run_git(repo_path, ["worktree", "remove", str(wt_path)])
            if removed.returncode:
                return {"success": False, "message": "Worktree konnte nicht sicher entfernt werden."}
            deleted = self._run_git(repo_path, ["update-ref", "-d", f"refs/heads/{branch}", status["head_sha"]])
            if deleted.returncode:
                return {"success": False, "message": "Lokaler Zweig konnte nicht sicher entfernt werden."}
        return {
            "success": True,
            "branch": branch,
            "message": f"Geschützter Worktree und Branch {branch} verworfen. Haupt-Branch bleibt unverändert.",
        }

    def _cleanup_worktree(self, repo_path: Path, wt_path: Path, branch: str, force_branch: bool) -> None:
        if wt_path.exists():
            rem = self._run_git(repo_path, ["worktree", "remove", "--force", str(wt_path)])
            if rem.returncode != 0 and wt_path.exists():
                shutil.rmtree(wt_path, ignore_errors=True)
                self._run_git(repo_path, ["worktree", "prune"])
        branch_flag = "-D" if force_branch else "-d"
        self._run_git(repo_path, ["branch", branch_flag, branch])


    @staticmethod
    def _preview_limits() -> Dict[str, int]:
        try:
            from apps.system_settings.models import SystemSettings

            cfg = SystemSettings.get_solo()
            return {
                "static_max_slots": int(cfg.preview_static_max_slots),
                "static_ttl_hours": int(getattr(cfg, "preview_static_ttl_hours", 48) or 48),
                "backend_max_slots": int(getattr(cfg, "preview_backend_max_slots", 1) if getattr(cfg, "preview_backend_max_slots", 1) is not None else 1),
                "backend_ttl_hours": int(getattr(cfg, "preview_backend_ttl_hours", 4) or 4),
            }
        except Exception:
            return {
                "static_max_slots": 6,
                "static_ttl_hours": 48,
                "backend_max_slots": 1,
                "backend_ttl_hours": 4,
            }

    @staticmethod
    def _resolve_preview_mode(task, requested: Optional[str] = None) -> str:
        from apps.ai_assistant.dummy_context import resolve_dummy_profile
        from apps.projects.models_applications import Application

        req = (requested or "").strip().lower()
        if req in ("static", "backend", "device_sim"):
            return req
        if getattr(task, "ui_phase", "") == "DUMMY":
            if resolve_dummy_profile(task) == Application.DummyProfile.DEVICE_SIM:
                return "device_sim"
            return "static"
        return "auto"

    def get_preview_status(self, task, repo_path_override: Optional[str] = None) -> Dict[str, Any]:
        slug = self._task_slug(task)
        remote = self._call_remote_worktree(
            "preview/status",
            {
                "repo_path": (repo_path_override or "").strip(),
                "slug": slug,
                "branch": self._branch_name(task),
                "limits": self._preview_limits(),
            },
            task=task,
            timeout=10,
        )
        if remote and remote.get("supported", True) is not False:
            running = bool(remote.get("running"))
            active_slug = str(remote.get("slug") or "")
            active_for_task = bool(remote.get("active_for_task")) if "active_for_task" in remote else bool(running and active_slug == slug)
            return {
                "supported": True,
                "success": True,
                "running": running,
                "active_for_task": active_for_task,
                "slug": active_slug,
                "branch": str(remote.get("branch") or ""),
                "mode": str(remote.get("mode") or ""),
                "preview_url": str(remote.get("preview_url") or ""),
                "backend_url": str(remote.get("backend_url") or ""),
                "simulator_kind": str(remote.get("simulator_kind") or ""),
                "simulator_url": str(remote.get("simulator_url") or ""),
                "simulator_scenarios": list(remote.get("simulator_scenarios") or []),
                "message": str(remote.get("message") or ""),
                "evicted_slugs": list(remote.get("evicted_slugs") or []),
                "slots": list(remote.get("slots") or []),
                "capacity": remote.get("capacity"),
            }
        return {
            "supported": False,
            "success": False,
            "running": False,
            "active_for_task": False,
            "slug": "",
            "branch": "",
            "mode": "",
            "preview_url": "",
            "backend_url": "",
            "message": (remote or {}).get("message", "Test-Stage Preview auf dem Worker nicht erreichbar."),
            "evicted_slugs": [],
            "slots": [],
            "capacity": None,
        }

    def start_preview(
        self,
        task,
        repo_path_override: Optional[str] = None,
        *,
        mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        slug = self._task_slug(task)
        branch = self._branch_name(task)
        effective_mode = self._resolve_preview_mode(task, mode)
        from apps.ai_assistant.dummy_context import resolve_dummy_profile
        from apps.cicd.services import DeployConfigurationError, validate_deploy_url
        from apps.projects.models_applications import Application, task_application

        dummy_profile = resolve_dummy_profile(task)
        ha_demo_url = ""
        if effective_mode == "device_sim" or dummy_profile == Application.DummyProfile.DEVICE_SIM:
            app = task_application(task)
            raw_ha = (getattr(app, "simulator_ha_url", "") or "").strip() if app else ""
            if raw_ha:
                try:
                    ha_demo_url = validate_deploy_url(raw_ha)
                except DeployConfigurationError as exc:
                    return {
                        "supported": True,
                        "success": False,
                        "running": False,
                        "active_for_task": False,
                        "slug": "",
                        "branch": branch,
                        "mode": effective_mode,
                        "preview_url": "",
                        "backend_url": "",
                        "message": str(exc),
                        "evicted_slugs": [],
                        "slots": [],
                        "capacity": None,
                    }
        remote = self._call_remote_worktree(
            "preview/start",
            {
                "repo_path": (repo_path_override or "").strip(),
                "slug": slug,
                "branch": branch,
                "task_title": getattr(task, "title", ""),
                "mode": effective_mode,
                "dummy_profile": dummy_profile,
                "ha_demo_url": ha_demo_url,
                "dummy_flags": "*",
                "limits": self._preview_limits(),
            },
            task=task,
            timeout=120,
        )
        if remote and remote.get("success"):
            return {
                "supported": True,
                "success": True,
                "running": bool(remote.get("running", True)),
                "active_for_task": True,
                "slug": str(remote.get("slug") or slug),
                "branch": str(remote.get("branch") or branch),
                "mode": str(remote.get("mode") or ("" if effective_mode == "auto" else effective_mode)),
                "preview_url": str(remote.get("preview_url") or ""),
                "backend_url": str(remote.get("backend_url") or ""),
                "simulator_kind": str(remote.get("simulator_kind") or ""),
                "simulator_url": str(remote.get("simulator_url") or ""),
                "simulator_scenarios": list(remote.get("simulator_scenarios") or []),
                "message": str(remote.get("message") or "Test-Preview gestartet."),
                "evicted_slugs": list(remote.get("evicted_slugs") or []),
                "slots": list(remote.get("slots") or []),
                "capacity": remote.get("capacity"),
            }
        return {
            "supported": bool((remote or {}).get("supported", True)),
            "success": False,
            "running": False,
            "active_for_task": False,
            "slug": "",
            "branch": branch,
            "mode": str((remote or {}).get("mode") or ""),
            "preview_url": "",
            "backend_url": "",
            "message": (remote or {}).get("message", "Start der Test-Preview fehlgeschlagen."),
            "evicted_slugs": list((remote or {}).get("evicted_slugs") or []),
            "slots": list((remote or {}).get("slots") or []),
            "capacity": (remote or {}).get("capacity"),
        }

    def stop_preview(self, task, repo_path_override: Optional[str] = None) -> Dict[str, Any]:
        slug = self._task_slug(task)
        return self.stop_preview_by_slug(slug, (repo_path_override or "").strip(), task=task)

    def stop_preview_by_slug(self, slug: str, raw_repo: str = "", *, task=None) -> Dict[str, Any]:
        remote = self._call_remote_worktree(
            "preview/stop",
            {"repo_path": raw_repo, "slug": slug},
            timeout=25,
            task=task,
        )
        ok = bool((remote or {}).get("success", False))
        return {
            "supported": bool((remote or {}).get("supported", True)),
            "success": ok,
            "running": False,
            "active_for_task": False,
            "slug": "",
            "branch": "",
            "mode": "",
            "preview_url": str((remote or {}).get("preview_url") or ""),
            "backend_url": str((remote or {}).get("backend_url") or ""),
            "message": (remote or {}).get("message", "Test-Preview gestoppt."),
            "evicted_slugs": [],
            "slots": list((remote or {}).get("slots") or []),
            "capacity": (remote or {}).get("capacity"),
        }

    def stop_preview_if_awake(self, task, repo_path_override: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Stoppt eine laufende Preview nach Merge nur, wenn der Worker bereits wach ist."""
        raw_repo = self._raw_repo_path(task, repo_path_override)
        if not raw_repo:
            return None
        return self.stop_preview_slug_if_awake(self._task_slug(task), raw_repo)

    def stop_preview_slug_if_awake(self, slug: str, raw_repo: str = "") -> Optional[Dict[str, Any]]:
        """Stoppt eine laufende Preview nach Commit nur bei erreichbarem Worker."""
        if not raw_repo or not slug:
            return None
        return self.stop_preview_by_slug(slug, raw_repo)
