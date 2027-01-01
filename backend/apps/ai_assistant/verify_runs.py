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
from contextlib import suppress
from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.db import DatabaseError, close_old_connections, transaction
from django.utils import timezone

from apps.ai_assistant import worker_queue
from apps.ai_assistant.models import AgentExecutionRun, VerifyRun, Worker
from apps.ai_assistant.models_workers import WorkerConfigurationError
from apps.ai_assistant.sandbox_service import worker_for_worktree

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
    if project is None or getattr(app, "eap_build", None):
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


def verification_context(task, worktree=None, *, repo=None) -> Dict[str, Any]:
    """Ein Prüfplan für Prompt, Worker-Prüflauf und Audit; Profil stammt aus dem effektiven Worktree."""
    from apps.projects.models_applications import task_application, task_repo

    project = getattr(task, "project", None)
    app = task_application(task)
    if repo is None:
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
        elif getattr(app, "eap_build", None) or profile == "bestand-eap":
            if profile != "bestand-eap" or not app.eap_build or apex:
                warning = "Bestand EAP in Anwendung und .kikokon/build-profile abgleichen und Stage-Zuordnung prüfen."
            elif not warning:
                from pydantic import ValidationError as PydanticValidationError
                from apps.projects.schemas_applications import EapBuild

                try:
                    config = EapBuild.model_validate(app.eap_build).model_dump()
                except PydanticValidationError:
                    warning = "Ungültige Bestand-EAP-Konfiguration an der Anwendung. Bitte als ADMIN prüfen."
                else:
                    commands = [f"/home/runner/bin/tw-verify-bestand-eap {config['tool']} {config['java']} "
                                f"{config['server']} {config['version']}"]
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
    from apps.projects.test_scopes import has_test_scopes

    scoped_tests = bool(not own_repo and project is not None and has_test_scopes(getattr(project, "test_scopes", None)))
    return {
        "application": app.name if app else "",
        "application_id": str(app.pk) if app else "",
        "application_repo": own_repo,
        "repo": repo,
        "worktree": status.get("worktree_path") or "",
        "profile": profile, "commands": commands, "warning": warning,
        "scoped_tests": scoped_tests,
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
    primary = getattr(project, "primary_application", None)
    expected = "bestand-eap" if getattr(primary, "eap_build", None) else (
        "jakarta-angular" if _project_has_jakarta_angular(project) else "")
    result["project_build_profile"] = expected
    error = (result.get("build_profile_error") or "").strip()
    warning = ""
    if error:
        warning = f"Build-Profil im Repo nicht auswertbar: {error}"
    elif "build_profile" in result:
        actual = result.get("build_profile") or ""
        if actual != expected and "bestand-eap" in (actual, expected):
            warning = "Bestand EAP in Hauptanwendung und .kikokon/build-profile abgleichen."
        elif actual == "jakarta-angular" and not expected:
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
        header = (
            "Prüfbefehle im Worktree (gemäß Prüfbereichen nach geänderten Pfaden ausführen):"
            if context.get("scoped_tests")
            else "Prüfbefehle im Worktree:"
        )
        lines.append(header + "\n" + "\n".join(f"`{c}`" for c in context["commands"]))
    return "\n".join(lines)


def add_verification_context(prompt: str, context: Dict[str, Any]) -> str:
    from apps.ai_assistant.skills_registry import get_skill_instruction

    section = describe_context(context)
    if context["application_repo"]:
        section += "\nFür den Technologie-Stack der Zielanwendung gelten dieses Repo, sein Build-Profil und seine Umsetzungsvorlage."
    if context["warning"]:
        section += "\nBei unklarer Prüfkonfiguration die Zuordnung melden und keine fremden Projektbefehle ausführen."
    markers = {"jakarta-angular": "TW_JAKARTA_VERIFIED", "bestand-eap": "TW_EAP_VERIFIED", "apexlang": "TW_APEX_VALIDATED"}
    if context["profile"] in markers and not context["warning"]:
        skill = get_skill_instruction(context["profile"])
        if skill and skill not in prompt:
            section += "\n\n" + skill
        marker = markers[context["profile"]]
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
        cmd += f" --story TW-{int(task.task_number)}"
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


def _fail(run: VerifyRun, error: str, output: str = "", *, unchanged: bool = False) -> VerifyRun:
    return _finish(run, "FAILED", error, output, unchanged=unchanged)


@worker_queue.queue_transaction
def _store_result(run: VerifyRun, state: str, error: str, output: str, unchanged: bool) -> bool:
    """Prüflauf und Ausführungslauf enden zusammen oder gar nicht."""
    verify = VerifyRun.objects.filter(pk=run.pk, state="RUNNING")
    if unchanged:
        verify = verify.filter(heartbeat_at=run.heartbeat_at)
    if run.execution_run_id:
        execution = AgentExecutionRun.objects.filter(pk=run.execution_run_id, status="PENDING")
        if unchanged:
            seen = run.execution_run
            execution = execution.filter(worker_job_id=seen.worker_job_id, poll_heartbeat_at=seen.poll_heartbeat_at)
        # Zuerst der Ausführungslauf: Er ist auch die Sperre gegen ein gleichzeitiges Vormerken.
        if not execution.update(
            status="SUCCESS" if state == "PASSED" else "FAILED", phase="", summary=error,
        ) and unchanged:
            return False
    if verify.update(
        state=state, error=error[:2000], output=(output or "")[-MAX_OUTPUT_CHARS:], finished_at=timezone.now(),
    ):
        return True
    transaction.set_rollback(True)
    return False


def _finish(run: VerifyRun, state: str, error: str, output: str, *, unchanged: bool = False) -> VerifyRun:
    """Der erste Abschluss gilt (Thread und Abfrage können gleichzeitig abschließen).

    unchanged: Nur abschließen, wenn seit dem Lesen weder ein Job vorgemerkt noch ein Lebenszeichen gespeichert wurde.
    """
    changed = _store_result(run, state, error, output, unchanged)
    run.refresh_from_db()
    if changed:
        if run.execution_run_id:
            worker_queue.finish(run.execution_run_id)
        _record_comment(run)
    return run


def _record_comment(run: VerifyRun) -> None:
    """Der Nachweis steht auch am Task, damit er ohne den Dialog nachlesbar ist."""
    try:
        from apps.collaboration.models import Comment

        verdict = "bestanden" if run.state == "PASSED" else f"fehlgeschlagen ({run.error})"
        commands = "\n".join(f"- `{c}`" for c in run.commands.splitlines() if c)
        # Ältere wartende Prüfläufe enthalten bis zur Worktree-Abfrage nur "commands".
        context = describe_context(run.verification_context) if "application" in run.verification_context else commands
        Comment.objects.create(
            task=run.task,
            author_name="KIKokon",
            content=f"Prüflauf im Worktree für Stand `{run.head_sha[:10]}`: {verdict}.\n{context}",
        )
    except Exception:
        logger.exception("Kommentar zum Prüflauf nicht gespeichert")


def conclude(run: VerifyRun, view: Dict[str, Any], *, unchanged: bool = False) -> VerifyRun:
    """Bewertet das Ergebnis des Workers. Bestanden ist nur der geprüfte Stand selbst, ohne offene Änderungen."""
    output = str(view.get("output") or "")
    if not view.get("success"):
        failed = re.search(r"^TW_VERIFY_FAILED=(\d+)$", output, re.M)
        if failed:
            last = re.findall(r"^\+ (.+)$", output, re.M)
            error = f"Prüfbefehl fehlgeschlagen (Code {failed.group(1)}): {last[-1] if last else '?'}"
        else:
            error = str(view.get("error") or "Der Prüflauf ist ohne Ergebnis geendet.")[:500]
        return _fail(run, error, output, unchanged=unchanged)
    head = re.search(r"^TW_VERIFY_HEAD=([0-9a-f]{40,64})$", output, re.M)
    dirty = re.search(r"^TW_VERIFY_DIRTY=(\d+)$", output, re.M)
    if not head or not dirty or not re.search(r"^TW_VERIFY_OK$", output, re.M):
        return _fail(run, "Der Prüflauf lieferte kein vollständiges Ergebnis.", output, unchanged=unchanged)
    if head.group(1) != run.head_sha:
        return _fail(
            run,
            f"Der Worktree steht auf {head.group(1)[:10]}, der Pull-Request auf {run.head_sha[:10]}. "
            "Erst „Freigeben“, dann erneut prüfen.",
            output, unchanged=unchanged,
        )
    if int(dirty.group(1)) > 0:
        return _fail(
            run, "Im Worktree liegen nicht freigegebene Änderungen. Erst „Freigeben“, dann erneut prüfen.",
            output, unchanged=unchanged,
        )
    if run.verification_context.get("application_repo"):
        profile = run.verification_context.get("profile")
        if profile == "bestand-eap" and f"TW_EAP_VERIFIED={run.head_sha}" not in output.splitlines():
            return _fail(run, "Der Bestand-EAP-Prüfnachweis fehlt für diesen Commit.", output, unchanged=unchanged)
        if profile == "jakarta-angular" and f"TW_JAKARTA_VERIFIED={run.head_sha}" not in output.splitlines():
            return _fail(run, "Der Jakarta-/Angular-Prüfnachweis fehlt für diesen Commit.", output, unchanged=unchanged)
        if profile == "apexlang":
            for command in run.commands.splitlines():
                args = shlex.split(command)
                if args and args[0] == APEX_VALIDATE_BIN and f"TW_APEX_VALIDATED={args[1]}" not in output.splitlines():
                    return _fail(run, f"Der APEXlang-Prüfnachweis für {args[1]} fehlt.", output, unchanged=unchanged)
    return _finish(run, "PASSED", "", output, unchanged=unchanged)


def _execute(run_id) -> None:
    from apps.ai_assistant.worker_service import START_OPEN_SINCE, WorkerService, is_agent_reachable

    run = VerifyRun.objects.filter(pk=run_id, state="RUNNING").first()
    if run is None:
        return
    if run.execution_run_id:
        if not worker_queue.start_assigned(run.execution_run):
            return
        bound_worker = run.execution_run.worker
    else:
        bound_worker = worker_for_worktree(run.task)
    try:
        worker = WorkerService(bound_worker)
        if run.execution_run_id:
            status = worker_queue.ready_for_start(run.execution_run, worker)
            if status is None:
                return
        else:
            status = worker.get_status(timeout=1.5)
        if not run.execution_run_id and not is_agent_reachable(status):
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
            used = bound_worker or Worker.objects.first()
            problem = used.config_problem if used else ""
            _fail(run, problem or "Der Worker ist nicht erreichbar.")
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
        if run.execution_run_id and not run.worktree_path:
            try:
                worktree, context = _verify_worktree(run.task, run.head_sha, bound_worker)
            except VerifyError as exc:
                if worker_queue.defer_if_offline(run.execution_run):
                    return
                _fail(run, str(exc))
                return
            run.worktree_path = worktree["worktree_path"]
            run.verification_context = context
            run.commands = "\n".join(context["commands"])
            run.save(update_fields=["worktree_path", "verification_context", "commands"])
        from .worker_service import validate_worker_paths, worker_repo_path

        repo = worker_repo_path(bound_worker, run.task)
        validate_worker_paths(bound_worker, repo, status=status, cwd=run.worktree_path)

        def heartbeat(_view: object) -> bool:
            if run.execution_run_id:
                AgentExecutionRun.objects.filter(pk=run.execution_run_id, status="PENDING").update(
                    poll_heartbeat_at=timezone.now(),
                )
            return bool(VerifyRun.objects.filter(pk=run.pk, state="RUNNING").update(heartbeat_at=timezone.now()))

        def announce(waiting: bool) -> bool:
            """Vor jedem Senden vormerken. Nur ein noch offener Prüflauf darf hinausgehen."""
            if not waiting and run.execution_run_id:
                run.execution_run.resume_context["timeout_sec"] = run.timeout_sec
                if not worker_queue.note_start(run.execution_run, run.job_id):
                    return False
            return heartbeat(None)

        if not announce(False):
            return
        data = worker.start_job({
            "cli": "verify",
            "job_id": run.job_id,
            "commands": [c for c in run.commands.splitlines() if c],
            "cwd": run.worktree_path,
            "repo_path": repo,
            "timeout_sec": run.timeout_sec,
        }, on_busy=announce)
        if data.get("busy"):
            return
        if data.get("unconfirmed") or data.get("state") == "RUNNING" or (
            data.get("state") == "DONE" and data.get("success")
        ):
            if run.execution_run_id:
                resume_context = run.execution_run.resume_context
                resume_context.pop(START_OPEN_SINCE, None)
                if data.get("unconfirmed"):
                    resume_context[START_OPEN_SINCE] = timezone.now().isoformat()

            def store_job():
                worker_queue.bind_task(run.task, bound_worker, run=run.execution_run)
                if run.execution_run_id:
                    AgentExecutionRun.objects.filter(pk=run.execution_run_id, status="PENDING").update(
                        worker_job_id=run.job_id, resume_context=resume_context,
                    )

            worker_queue.store_open_job(store_job)
        if data.get("state") == "RUNNING":
            data = worker.wait_for_job(run.job_id, run.timeout_sec, on_progress=heartbeat)
        if data.get("unconfirmed") and run.execution_run_id:
            from . import worker_repair

            worker_repair.keep_open(run.execution_run_id, data["error"])
            with suppress(DatabaseError):  # Der Platz bleibt auch ohne frisches Lebenszeichen belegt.
                heartbeat(None)
            return
        if data.get("state") != "DONE":
            _fail(run, str(data.get("error") or "Der Prüflauf konnte nicht gestartet werden.")[:500])
            return
        conclude(run, data)
    except Exception as exc:
        if worker_queue.is_storage_error(exc):
            # Kein Ergebnis der Prüfung: Der Lauf bleibt offen, und reconcile() klärt ihn mit dem Worker.
            logger.warning("Prüflauf %s nicht gespeichert (%s). Er bleibt offen.", run_id, type(exc).__name__)
            return
        logger.exception("Prüflauf %s fehlgeschlagen", run_id)
        reason = str(exc) if isinstance(exc, WorkerConfigurationError) else type(exc).__name__
        _fail(run, f"Der Prüflauf ist abgebrochen: {reason}")


def _overdue(run: VerifyRun, now) -> bool:
    started = run.execution_run.started_at if run.execution_run_id else run.created_at
    return bool(started and now - started > timedelta(seconds=run.timeout_sec + ORPHAN_GRACE_SECONDS))


def stale_run_count(now) -> int:
    cutoff = now - timedelta(seconds=HEARTBEAT_STALE_SECONDS)
    candidates = VerifyRun.objects.filter(state="RUNNING", created_at__lte=cutoff).only(
        "heartbeat_at", "created_at", "timeout_sec", "execution_run_id",
    )
    return sum(1 for run in candidates if (run.heartbeat_at or run.created_at) <= cutoff and _overdue(run, now))


def reconcile(run: VerifyRun) -> VerifyRun:
    """Nimmt einen Lauf wieder auf, dessen Thread nicht mehr lebt (Neustart): Ergebnis vom Worker holen oder beenden."""
    if run.state != "RUNNING":
        return run
    if run.execution_run_id:
        execution = run.execution_run
        if execution.status != "PENDING":
            return _fail(run, execution.summary or "Der Prüflauf wurde abgebrochen.")
        if not execution.started_at:
            return run
    now = timezone.now()
    beat = run.heartbeat_at or run.created_at
    if beat and now - beat < timedelta(seconds=HEARTBEAT_STALE_SECONDS):
        return run
    overdue = _overdue(run, now)
    if run.execution_run_id and not execution.worker_job_id:
        from . import router

        router.note_untracked_start(execution)  # Die Abfrage kann vor dem ersten Durchlauf des Watchdogs kommen.
        execution.refresh_from_db()
    if run.execution_run_id and execution.worker_job_id:
        from . import worker_repair

        data = worker_repair.probe_job(execution)
        if data and data.get("state") == "DONE":
            return conclude(run, data, unchanged=True)
        run.heartbeat_at = timezone.now()
        VerifyRun.objects.filter(pk=run.pk, state="RUNNING").update(heartbeat_at=run.heartbeat_at)
        return run
    try:
        from apps.ai_assistant.worker_service import JOB_START_GRACE_SECONDS, WorkerService

        worker = WorkerService(run.execution_run.worker if run.execution_run_id else worker_for_worktree(run.task))
        status, view = worker.get_job(run.job_id, timeout=5)
        if status == 404:
            # Kurz nach dem Start kennt der Worker den Job womöglich noch nicht
            since, grace = run.created_at, HEARTBEAT_STALE_SECONDS * 2
            if run.execution_run_id:
                # Ohne vorgemerkten Job (ältere Version): Der Start lag frühestens beim letzten Lebenszeichen.
                since, grace = max(beat, execution.started_at), JOB_START_GRACE_SECONDS
            if now - since > timedelta(seconds=grace):
                return _fail(run, "Der Worker kennt diesen Prüflauf nicht mehr. Bitte erneut starten.", unchanged=True)
            return run
        if status != 200:
            raise ValueError("Prüflauf nicht abrufbar.")
        if isinstance(view, dict) and view.get("state") == "DONE":
            return conclude(run, view, unchanged=True)
        if not overdue:
            VerifyRun.objects.filter(pk=run.pk, state="RUNNING").update(heartbeat_at=now)
            if run.execution_run_id:
                AgentExecutionRun.objects.filter(pk=run.execution_run_id, status="PENDING").update(poll_heartbeat_at=now)
    except Exception as exc:
        if worker_queue.is_storage_error(exc):
            return run  # Die nächste Abfrage speichert das Ergebnis.
    if overdue:
        return _fail(
            run, "Der Prüflauf ist ohne Ergebnis geblieben (Neustart oder Worker nicht erreichbar).", unchanged=True,
        )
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
                "build_profile": recorded.get("profile") if recorded.get("profile") in ("jakarta-angular", "bestand-eap") else "",
            }
            if verification_context(task, candidate) == recorded:
                worktree = candidate
        if worktree is None:
            worktree = TaskWorktreeService().get_worktree_status(task)
    context = verification_context(task, worktree)
    commands = context["commands"]
    if not needed and commands:
        run = latest(task, head_sha)
    # Ein Fehler vor der Kontextermittlung gehört zum angefragten Commit.
    failed_before_context = bool(run and run.state == "FAILED" and not run.verification_context)
    # Ein alter, mit Projektbefehlen erstellter Nachweis gilt für die Anwendung nicht.
    if (run and run.state != "RUNNING" and not failed_before_context
            and (own_repo or run.verification_context.get("application_repo"))):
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
        if run.execution_run_id and not run.execution_run.started_at:
            return {**base, "state": "running", "message": "Der Prüflauf wartet auf einen freien Platz auf dem Worker."}
        return {**base, "state": "running", "message": "Der Prüflauf läuft auf dem Worker."}
    if not failed_before_context and own_repo and worktree and worktree.get("supported") is False:
        return {**base, "state": "missing", "can_start": True,
                "message": "Der Worker ist nicht erreichbar. Zum Ermitteln des Build-Profils den Prüflauf starten."}
    if not failed_before_context and (context["warning"] or not commands):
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


def _worker_for_start(task):
    """Der gebundene, sonst der erste Worker. Von Hand geschlossen lehnt er ab, sonst hinge der Prüflauf dort fest."""
    if bound := worker_for_worktree(task):
        return bound
    first = Worker.objects.first()
    if first and first.closed_by_hand:
        raise VerifyError(
            f"Der Worker {first.closed_note()} und nimmt keinen neuen Prüflauf an. "
            "Im Normalbetrieb des Workers erneut starten."
        )
    return first


def start(task, head_sha: str, actor: str = "") -> VerifyRun:
    """Startet den Prüflauf für den Stand des Pull-Requests. Ein laufender Prüflauf wird nicht verdoppelt."""
    from apps.ai_assistant.worker_service import worker_start_block_reason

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
    if reason := worker_start_block_reason():
        raise VerifyError(reason, 423)
    bound = _worker_for_start(task)
    if bound:
        # Erst nach der Zuteilung den aktuellen Status prüfen und ggf. wecken.
        worktree, context = {}, {}
    else:
        worktree, context = _verify_worktree(task, head_sha, bound)
    with transaction.atomic():
        worker_queue.lock_queue()
        if reason := worker_start_block_reason(for_update=True):
            raise VerifyError(reason, 423)
        if _worker_for_start(task) != bound:
            raise VerifyError("Die Worker-Bindung hat sich geändert. Bitte erneut prüfen.")
        run = VerifyRun.objects.create(
            task=task, head_sha=head_sha, commands="\n".join(context.get("commands", [])), job_id=uuid.uuid4().hex,
            verification_context=context,
            worktree_path=str(worktree.get("worktree_path") or "")[:500], triggered_by=(actor or "")[:150],
            timeout_sec=timeout_seconds(), heartbeat_at=timezone.now(),
        )
        if bound:
            execution = AgentExecutionRun.objects.create(
                task=task, title="Prüflauf im Worktree", model_name="Verify", triggered_by=run.triggered_by,
                status="PENDING", phase="WARTET", poll_heartbeat_at=timezone.now(),
                resume_context={"timeout_sec": run.timeout_sec, "implementation_run": False},
            )
            run.execution_run = execution
            run.save(update_fields=["execution_run"])
            worker_queue.enqueue(execution, project_id=task.project_id, cli="verify", worker=bound)
        else:
            run_in_background(_execute, run.id)
    return run


def _verify_worktree(task, head_sha, bound):
    from .sandbox_service import TaskWorktreeService

    worktree = TaskWorktreeService(worker=bound, auto_wake=not bound).get_worktree_status(task)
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
    return worktree, context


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
