"""Prüflauf vor dem Merge bei Repos ohne CI (Phase 7.3).

Meldet Forgejo für den Stand eines Pull-Requests keinen CI-Status, führt der Worker die effektiven
Prüfbefehle im Worktree des Tasks aus. Das Ergebnis wird als Nachweis für genau diesen
Stand gespeichert. Ohne Nachweis hält der Merge an.
"""
import logging
import re
import shlex
import threading
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.db import close_old_connections, transaction
from django.utils import timezone

from apps.ai_assistant.models import VerifyRun

logger = logging.getLogger(__name__)

MAX_COMMANDS = 20
MAX_COMMAND_CHARS = 500
MAX_OUTPUT_CHARS = 20000
# Ohne Lebenszeichen des treibenden Threads (Backend-Neustart) fragt die nächste Abfrage den Worker selbst
HEARTBEAT_STALE_SECONDS = 45
ORPHAN_GRACE_SECONDS = 180


class VerifyError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _settings():
    from apps.system_settings.models import SystemSettings

    return SystemSettings.get_solo()


def is_required() -> bool:
    try:
        return bool(_settings().merge_require_verify_evidence)
    except Exception:
        return True


def timeout_seconds() -> int:
    try:
        return max(2, min(int(_settings().verify_run_timeout_minutes or 20), 120)) * 60
    except Exception:
        return 1200


def application_repo(task) -> bool:
    """Braucht der Task eine eigene Prüfkonfiguration außerhalb des Projekt-Repos?"""
    from apps.projects.models_applications import task_application, task_repo

    project = getattr(task, "project", None)
    app = task_application(task)
    if app is None:
        return False
    if project is None:
        return True
    git_url, repo = task_repo(task)
    project_repo = (project.repo_path or "").strip()
    project_git = (project.git_url or "").strip()
    # Hauptanwendungen ohne eigenes Projekt-Repo übernehmen dessen vorhandene Prüfkonfiguration.
    # Ein abweichendes Repo oder eine explizite Nebenanwendung braucht dagegen einen eigenen Prüfplan.
    return bool(
        (project_repo and repo != project_repo)
        or (project_git and git_url != project_git)
        or (getattr(task, "application_id", None) and app != project.primary_application)
    )


def verification_context(task, worktree=None) -> Dict[str, Any]:
    """Ein Prüfplan für Prompt, Worker-Prüflauf und Audit; Profil stammt aus dem effektiven Worktree."""
    from apps.projects.models_applications import task_application, task_repo

    project = getattr(task, "project", None)
    app = task_application(task)
    _, repo = task_repo(task)
    own_repo = application_repo(task)
    status = worktree or {}
    profile = status.get("build_profile") or ""
    warning = status.get("build_profile_error") or ""
    apex = apex_validate_commands(project, application=app if own_repo else None, application_only=own_repo)
    commands = []
    if own_repo:
        if not repo:
            warning = "Der Zielanwendung fehlt ein Repo-Pfad auf dem Worker. Bitte die Zuordnung klären."
        elif not status.get("exists"):
            warning = "Der Worktree der Zielanwendung ist nicht verfügbar. Bitte den Worker und Repo-Pfad prüfen."
        elif "build_profile" not in status and not warning:
            warning = "Der Worker meldet kein Build-Profil. Bitte den Worker aktualisieren und die Zuordnung prüfen."
        elif profile == "jakarta-angular" and apex:
            warning = "Jakarta-/Angular-Profil und APEX-Stages sind gleichzeitig zugeordnet. Bitte die Zuordnung klären."
        elif not warning and profile == "jakarta-angular":
            commands = ["/home/runner/bin/tw-verify-jakarta-angular"]
        elif not warning and not profile and apex:
            profile = "apexlang"
            commands = apex
        else:
            warning = warning or "Kein unterstütztes Build-Profil für die Zielanwendung ermittelt. Bitte Repo-Profil oder APEX-Stage klären."
    else:
        raw = getattr(project, "verify_commands", "") or ""
        commands = [line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith("#")]
        commands.extend(command for command in apex if command not in commands)
        profile = profile or ("apexlang" if apex else "Projektkonfiguration")
    if not warning:
        commands.extend(command for command in dummy_check_commands(task) if command not in commands)
    return {
        "application": app.name if app else "",
        "application_id": str(app.pk) if app else "",
        "application_repo": own_repo,
        "repo": repo,
        "worktree": status.get("worktree_path") or "",
        "profile": profile, "commands": commands, "warning": warning,
    }


def project_build_profile_check(project, health: Dict[str, Any]) -> Dict[str, Any]:
    """TW-230: Vom Worker gemeldetes Repo-Profil mit den Prüfbefehlen des Projekts abgleichen.

    Ergänzt ``health`` um ``build_profile`` (Repo, Worker), ``project_build_profile`` (aus den
    Prüfbefehlen) und eine Warnung, wenn beide auseinanderlaufen. Ältere Worker ohne Profil-Feld
    bleiben unverändert, damit kein Fehlalarm entsteht.
    """
    from apps.ai_assistant.skills_registry import JAKARTA_ANGULAR_VERIFY, _project_has_jakarta_angular

    if not health.get("supported"):
        return health
    result = dict(health)
    expected = "jakarta-angular" if _project_has_jakarta_angular(project) else ""
    result["project_build_profile"] = expected
    error = (result.get("build_profile_error") or "").strip()
    warning = ""
    if error:
        warning = f"Build-Profil im Repo nicht auswertbar: {error}"
    elif "build_profile" in result:
        actual = result.get("build_profile") or ""
        if actual == "jakarta-angular" and not expected:
            warning = (
                f"Das Repo meldet das Build-Profil „{actual}“, in den Prüfbefehlen des Projekts fehlt aber "
                f"`{JAKARTA_ANGULAR_VERIFY}`. Bitte die Projekteinstellung ergänzen."
            )
        elif expected and not actual:
            warning = (
                f"Die Prüfbefehle des Projekts enthalten `{JAKARTA_ANGULAR_VERIFY}`, das Repo hat aber kein "
                "Build-Profil (.kikokon/build-profile). Bitte Repo oder Projekteinstellung angleichen."
            )
    warnings = list(result.get("warnings") or [])
    if warning:
        warnings.append(warning)
    result["build_profile_warning"] = warning
    result["warnings"] = warnings
    result["ok"] = bool(result.get("ok", True)) and not warnings
    return result


def commands_for(task, worktree=None) -> List[str]:
    return verification_context(task, worktree)["commands"]


def describe_context(context: Dict[str, Any]) -> str:
    lines = [
        f"Zielanwendung: {context['application'] or 'Projekt'}",
        f"Repository (Worker): {context['repo'] or 'nicht konfiguriert'}",
        f"Worktree: {context['worktree'] or 'nicht ermittelt'}",
        f"Build-Profil: {context['profile'] or 'nicht ermittelt'}",
    ]
    if context["warning"]:
        lines.append(f"Warnung: {context['warning']}")
    if context["commands"]:
        lines.append("Prüfbefehle im Worktree:\n" + "\n".join(f"`{c}`" for c in context["commands"]))
    return "\n".join(lines)


def add_verification_context(prompt: str, context: Dict[str, Any]) -> str:
    from apps.ai_assistant.skills_registry import get_skill_instruction

    section = describe_context(context)
    if context["application_repo"]:
        section += "\nFür den Technologie-Stack der Zielanwendung gelten dieses Repo, sein Build-Profil und seine Umsetzungsvorlage."
    if context["warning"]:
        section += "\nBei unklarer Prüfkonfiguration die Zuordnung melden und keine fremden Projektbefehle ausführen."
    if context["profile"] in ("jakarta-angular", "apexlang") and not context["warning"]:
        skill = get_skill_instruction(context["profile"])
        if skill and skill not in prompt:
            section += "\n\n" + skill
        marker = "TW_JAKARTA_VERIFIED" if context["profile"] == "jakarta-angular" else "TW_APEX_VALIDATED"
        section += f"\nIm Ergebnis die ausgegebene Prüf-Nachweiszeile {marker} wörtlich nennen."
    return f"{prompt}\n\n=== EFFEKTIVER PRÜFKONTEXT ===\n{section}"


APEX_VALIDATE_BIN = "/home/runner/bin/tw-apex-validate"
DUMMY_CHECK_BIN = "/home/runner/bin/tw-dummy-check"


def dummy_check_commands(task) -> List[str]:
    """TW-305 / TW-314: Prüft Klick-Dummy-Regeln bzw. deren Entfernung bei Web-, APEX- und Geräte-Dummies."""
    if task is None or getattr(task, "ui_phase", "") not in ("DUMMY", "UMSETZUNG"):
        return []
    from apps.projects.models_applications import task_application

    app = task_application(task)
    profile = getattr(app, "dummy_profile", "NONE") if app else "NONE"
    if profile not in ("WEB_MOCK", "APEX", "DEVICE_SIM"):
        return []
    if profile == "APEX":
        mode = "apex"
    elif profile == "DEVICE_SIM" and not (getattr(app, "simulator_ha_url", "") or "").strip():
        mode = "device-sim"
    else:
        mode = "web"
    cmd = f"{DUMMY_CHECK_BIN} --phase {task.ui_phase} --mode {mode}"
    if getattr(task, "task_number", None):
        cmd += f" --story TW-{task.task_number}"
    return [cmd]


def apex_validate_commands(project, *, application=None, application_only=False) -> List[str]:
    """TW-177: Hat das Projekt eine APEX-Stage, prüft jeder Prüflauf auch den APEXlang-Ordner (`apex validate`).

    Der Wrapper auf dem Worker überspringt die Prüfung, solange es den Ordner im Repo noch nicht gibt.
    """
    if not application and (project is None or not getattr(project, "pk", None)):
        return []
    from django.db.models import Q

    from apps.projects.models import ProjectStage

    primary = getattr(project, "primary_application", None)
    if application_only:
        q = Q(application=application)
    else:
        q = Q(project=project, application__isnull=True)
        if primary:
            q |= Q(application=primary)
    dirs = (
        ProjectStage.objects.filter(q, deploy_kind="apex", is_active=True)
        .values_list("apex_source_dir", flat=True)
        .distinct()
    )
    return [f"{APEX_VALIDATE_BIN} {shlex.quote(d or 'apex')}" for d in sorted(set(dirs))]


def run_in_background(fn, *args) -> None:
    """Startet fn nach dem Commit in einem Daemon-Thread mit eigener DB-Verbindung (in Tests gepatcht)."""

    def _wrapped():
        try:
            fn(*args)
        except Exception:  # der Thread darf nie still sterben, ohne dass der Lauf endet
            logger.exception("Prüflauf abgebrochen")
        finally:
            close_old_connections()

    transaction.on_commit(lambda: threading.Thread(target=_wrapped, daemon=True).start())


def serialize(run: Optional[VerifyRun]) -> Optional[Dict[str, Any]]:
    if run is None:
        return None
    return {
        "id": str(run.id),
        "state": run.state,
        "head_sha": run.head_sha,
        "commands": [c for c in run.commands.splitlines() if c],
        "verification_context": run.verification_context,
        "output": run.output,
        "error": run.error,
        "triggered_by": run.triggered_by,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def _fail(run: VerifyRun, error: str, output: str = "") -> VerifyRun:
    return _finish(run, "FAILED", error, output)


def _finish(run: VerifyRun, state: str, error: str, output: str) -> VerifyRun:
    """Der erste Abschluss gilt (Thread und Abfrage können gleichzeitig abschließen)."""
    changed = VerifyRun.objects.filter(pk=run.pk, state="RUNNING").update(
        state=state, error=error[:2000], output=(output or "")[-MAX_OUTPUT_CHARS:], finished_at=timezone.now(),
    )
    run.refresh_from_db()
    if changed:
        _record_comment(run)
    return run


def _record_comment(run: VerifyRun) -> None:
    """Der Nachweis steht auch am Task, damit er ohne den Dialog nachlesbar ist."""
    try:
        from apps.collaboration.models import Comment

        verdict = "bestanden" if run.state == "PASSED" else f"fehlgeschlagen ({run.error})"
        commands = "\n".join(f"- `{c}`" for c in run.commands.splitlines() if c)
        context = describe_context(run.verification_context) if run.verification_context else commands
        Comment.objects.create(
            task=run.task,
            author_name="KIKokon",
            content=f"Prüflauf im Worktree für Stand `{run.head_sha[:10]}`: {verdict}.\n{context}",
        )
    except Exception:
        logger.exception("Kommentar zum Prüflauf nicht gespeichert")


def conclude(run: VerifyRun, view: Dict[str, Any]) -> VerifyRun:
    """Bewertet das Ergebnis des Workers. Bestanden ist nur der geprüfte Stand selbst, ohne offene Änderungen."""
    output = str(view.get("output") or "")
    if not view.get("success"):
        failed = re.search(r"^TW_VERIFY_FAILED=(\d+)$", output, re.M)
        if failed:
            last = re.findall(r"^\+ (.+)$", output, re.M)
            error = f"Prüfbefehl fehlgeschlagen (Code {failed.group(1)}): {last[-1] if last else '?'}"
        else:
            error = str(view.get("error") or "Der Prüflauf ist ohne Ergebnis geendet.")[:500]
        return _fail(run, error, output)
    head = re.search(r"^TW_VERIFY_HEAD=([0-9a-f]{40,64})$", output, re.M)
    dirty = re.search(r"^TW_VERIFY_DIRTY=(\d+)$", output, re.M)
    if not head or not dirty or not re.search(r"^TW_VERIFY_OK$", output, re.M):
        return _fail(run, "Der Prüflauf lieferte kein vollständiges Ergebnis.", output)
    if head.group(1) != run.head_sha:
        return _fail(
            run,
            f"Der Worktree steht auf {head.group(1)[:10]}, der Pull-Request auf {run.head_sha[:10]}. "
            "Erst „Freigeben“, dann erneut prüfen.",
            output,
        )
    if int(dirty.group(1)) > 0:
        return _fail(run, "Im Worktree liegen nicht freigegebene Änderungen. Erst „Freigeben“, dann erneut prüfen.", output)
    if run.verification_context.get("application_repo"):
        profile = run.verification_context.get("profile")
        if profile == "jakarta-angular" and f"TW_JAKARTA_VERIFIED={run.head_sha}" not in output.splitlines():
            return _fail(run, "Der Jakarta-/Angular-Prüfnachweis fehlt für diesen Commit.", output)
        if profile == "apexlang":
            for command in run.commands.splitlines():
                args = shlex.split(command)
                if args and args[0] == APEX_VALIDATE_BIN and f"TW_APEX_VALIDATED={args[1]}" not in output.splitlines():
                    return _fail(run, f"Der APEXlang-Prüfnachweis für {args[1]} fehlt.", output)
    return _finish(run, "PASSED", "", output)


def _execute(run_id) -> None:
    from apps.ai_assistant.worker_service import WorkerService, is_agent_reachable

    run = VerifyRun.objects.filter(pk=run_id, state="RUNNING").first()
    if run is None:
        return
    worker = WorkerService()
    try:
        status = worker.get_status(timeout=1.5)
        if not is_agent_reachable(status):
            wake_res = worker.wake(wait_for_online=True)
            wake_status = (
                wake_res.get("status")
                if isinstance(wake_res, dict) and isinstance(wake_res.get("status"), dict)
                else None
            )
            status = (
                wake_status
                if is_agent_reachable(wake_status)
                else worker.get_status(timeout=1.5)
            )
        if not is_agent_reachable(status):
            _fail(run, "Der Worker ist nicht erreichbar.")
            return
        from .worker_service import worker_protocol_error

        if error := worker_protocol_error(status):
            _fail(run, error)
            return
        if "verify" not in (status.get("capabilities") or []):
            _fail(
                run,
                "Der Worker-Agent kann noch keine Prüfläufe (er wird mit dem nächsten normalen Prod-Release aktualisiert).",
            )
            return
        from apps.projects.models_applications import task_repo

        data = worker.start_job({
            "cli": "verify",
            "job_id": run.job_id,
            "commands": [c for c in run.commands.splitlines() if c],
            "cwd": run.worktree_path,
            "repo_path": task_repo(run.task)[1],
            "timeout_sec": run.timeout_sec,
        })
        if data.get("state") == "RUNNING":
            def beat(_view):
                VerifyRun.objects.filter(pk=run.pk, state="RUNNING").update(heartbeat_at=timezone.now())

            data = worker.wait_for_job(run.job_id, run.timeout_sec, on_progress=beat)
        if data.get("state") != "DONE":
            _fail(run, str(data.get("error") or "Der Prüflauf konnte nicht gestartet werden.")[:500])
            return
        conclude(run, data)
    except Exception as exc:
        logger.exception("Prüflauf %s fehlgeschlagen", run_id)
        _fail(run, f"Der Prüflauf ist abgebrochen: {exc.__class__.__name__}")


def reconcile(run: VerifyRun) -> VerifyRun:
    """Nimmt einen Lauf wieder auf, dessen Thread nicht mehr lebt (Neustart): Ergebnis vom Worker holen oder beenden."""
    if run.state != "RUNNING":
        return run
    now = timezone.now()
    beat = run.heartbeat_at or run.created_at
    if beat and now - beat < timedelta(seconds=HEARTBEAT_STALE_SECONDS):
        return run
    overdue = now - run.created_at > timedelta(seconds=run.timeout_sec + ORPHAN_GRACE_SECONDS)
    try:
        import requests

        from apps.ai_assistant.worker_service import WorkerService

        worker = WorkerService()
        resp = requests.get(f"{worker.base_url}/jobs/{run.job_id}", headers=worker.auth_headers(), timeout=5, allow_redirects=False)
        if resp.status_code == 404:
            # Kurz nach dem Start kennt der Worker den Job womöglich noch nicht
            if now - run.created_at > timedelta(seconds=HEARTBEAT_STALE_SECONDS * 2):
                return _fail(run, "Der Worker kennt diesen Prüflauf nicht mehr. Bitte erneut starten.")
            return run
        view = resp.json()
        if isinstance(view, dict) and view.get("state") == "DONE":
            return conclude(run, view)
        if not overdue:
            VerifyRun.objects.filter(pk=run.pk, state="RUNNING").update(heartbeat_at=now)
    except Exception:
        pass
    if overdue:
        return _fail(run, "Der Prüflauf ist ohne Ergebnis geblieben (Neustart oder Worker nicht erreichbar).")
    return run


def latest(task, head_sha: str) -> Optional[VerifyRun]:
    if not head_sha:
        return None
    run = VerifyRun.objects.filter(task=task, head_sha=head_sha).order_by("-created_at").first()
    return reconcile(run) if run else None


def evidence_state(task, head_sha: str, ci_state: str = "none") -> Dict[str, Any]:
    """Was der Merge an Nachweis braucht und hat.

    state: not_needed | passed | running | failed | missing | no_commands
    """
    needed = ci_state == "none" and bool(head_sha)
    own_repo = application_repo(task)
    run = latest(task, head_sha) if needed else None
    worktree = None
    if own_repo and needed:
        from apps.ai_assistant.sandbox_service import TaskWorktreeService

        if run and run.verification_context:
            # Profil und Prüfbefehle eines nachgewiesenen Commits bleiben auch bei schlafendem Worker
            # gültig, solange Ziel-Repo, Anwendung und Stage-Konfiguration weiter übereinstimmen.
            recorded = run.verification_context
            candidate = {
                "exists": True, "worktree_path": recorded.get("worktree", ""),
                "build_profile": "jakarta-angular" if recorded.get("profile") == "jakarta-angular" else "",
            }
            if verification_context(task, candidate) == recorded:
                worktree = candidate
        if worktree is None:
            worktree = TaskWorktreeService().get_worktree_status(task)
    context = verification_context(task, worktree)
    commands = context["commands"]
    if not needed and commands:
        run = latest(task, head_sha)
    # Ein alter, mit Projektbefehlen erstellter Nachweis gilt für die Anwendung nicht.
    if run and run.state != "RUNNING" and (own_repo or run.verification_context.get("application_repo")):
        if run.verification_context != context:
            run = None
    required = needed and is_required()
    base = {
        "required": required, "commands": commands, "run": serialize(run), "can_start": False,
        "verification_context": context,
        # Bewusster Merge ohne Nachweis (mit Begründung): nie bei Release-Tasks
        "allow_override": required and not getattr(task, "release_id", None),
    }
    if not needed:
        return {**base, "state": "not_needed", "message": ""}
    if getattr(task, "release_id", None):
        base["required"] = True  # ein Release-Task braucht immer CI oder einen bestandenen Prüflauf
    if run and run.state == "PASSED" and not context["warning"]:
        return {**base, "state": "passed", "message": "Der Prüflauf im Worktree ist für diesen Stand bestanden."}
    if run and run.state == "RUNNING":
        return {**base, "state": "running", "message": "Der Prüflauf läuft auf dem Worker."}
    if own_repo and worktree and worktree.get("supported") is False:
        return {**base, "state": "missing", "can_start": True,
                "message": "Der Worker ist nicht erreichbar. Zum Ermitteln des Build-Profils den Prüflauf starten."}
    if context["warning"] or not commands:
        return {
            **base, "state": "no_commands",
            "message": context["warning"] or ("Dieses Repo meldet keine CI-Prüfung, und am Projekt sind keine Prüfbefehle hinterlegt. "
                       "Prüfbefehle am Projekt eintragen oder einen CI-Workflow im Repo anlegen."),
        }
    if run and run.state == "FAILED":
        return {**base, "state": "failed", "can_start": True, "message": f"Der Prüflauf ist fehlgeschlagen: {run.error}"}
    return {
        **base, "state": "missing", "can_start": True,
        "message": "Dieses Repo meldet keine CI-Prüfung. Für diesen Stand fehlt der Prüflauf im Worktree.",
    }


def start(task, head_sha: str, actor: str = "") -> VerifyRun:
    """Startet den Prüflauf für den Stand des Pull-Requests. Ein laufender Prüflauf wird nicht verdoppelt."""
    from apps.ai_assistant.sandbox_service import TaskWorktreeService

    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head_sha or ""):
        raise VerifyError("Für den Prüflauf fehlt der Stand des Pull-Requests. Erst „Freigeben“.")
    if task.is_paused or (task.project and getattr(task.project, "is_paused", False)):
        raise VerifyError("Task oder Projekt ist pausiert (Not-Aus).", 423)
    if not application_repo(task) and not commands_for(task):
        raise VerifyError("Am Projekt sind keine Prüfbefehle hinterlegt.", 400)
    running = VerifyRun.objects.filter(task=task, state="RUNNING").order_by("-created_at").first()
    if running is not None:
        running = reconcile(running)
        if running.state == "RUNNING":
            if running.head_sha == head_sha:
                return running
            raise VerifyError("Für einen älteren Stand dieses Tasks läuft noch ein Prüflauf. Bitte kurz warten.")
    worktree = TaskWorktreeService(auto_wake=True).get_worktree_status(task)
    if worktree.get("supported") is False:
        raise VerifyError(worktree.get("message") or "Der Worker ist nicht erreichbar.")
    if not worktree.get("exists") or not worktree.get("worktree_path"):
        raise VerifyError("Der Worktree des Tasks ist nicht mehr vorhanden. Der Prüflauf braucht ihn.")
    if application_repo(task) and worktree.get("head_sha") and worktree["head_sha"] != head_sha:
        raise VerifyError("Der Worktree steht auf einem anderen Commit als der Pull-Request. Erst freigeben, dann prüfen.")
    context = verification_context(task, worktree)
    if context["warning"]:
        raise VerifyError(context["warning"], 400)
    commands = context["commands"]
    if not commands:
        raise VerifyError("Für das Repository sind keine Prüfbefehle hinterlegt.", 400)
    if len(commands) > MAX_COMMANDS or any(len(c) > MAX_COMMAND_CHARS for c in commands):
        raise VerifyError(
            f"Die Prüfbefehle sind zu umfangreich (höchstens {MAX_COMMANDS} Zeilen mit je "
            f"{MAX_COMMAND_CHARS} Zeichen).", 400,
        )
    run = VerifyRun.objects.create(
        task=task, head_sha=head_sha, commands="\n".join(commands), job_id=uuid.uuid4().hex,
        verification_context=context,
        worktree_path=str(worktree["worktree_path"])[:500], triggered_by=(actor or "")[:150],
        timeout_sec=timeout_seconds(), heartbeat_at=timezone.now(),
    )
    run_in_background(_execute, run.id)
    return run


def record_override(task, reason: str, head_sha: str, actor: str = "") -> None:
    """Protokolliert den bewussten Merge ohne Nachweis als Kommentar am Task."""
    from apps.collaboration.models import Comment

    Comment.objects.create(
        task=task,
        author_name=actor or "PO",
        content=(
            f"Merge ohne Prüfnachweis (kein CI-Status, kein bestandener Prüflauf) für Stand `{head_sha[:10]}`.\n"
            f"Begründung: {reason.strip()}"
        ),
    )
