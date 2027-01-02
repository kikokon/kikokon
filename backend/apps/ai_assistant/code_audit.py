"""Vier-Augen-Audit als KI-Lauf im Hintergrund (TW-828).

Der Auftrag und das ausgewertete Ergebnis stehen in `AgentExecutionRun.audit`. Dateien aus dem Repo prüft immer ein
Worker: Er meldet, was er dem Modell mitgegeben hat. Ohne diesen Nachweis gibt es keine Freigabe.
"""
import logging
import os
import re
import threading
from typing import Any

from django.core.exceptions import ValidationError
from django.utils import timezone
from ninja.errors import HttpError

from config.cli_adapters import CLI_ADAPTER_ALIASES, CLI_ADAPTER_IDS
from config.legacy_names import canonical_profile_id

from . import maintenance
from .audit_verdict import NOT_ASSESSABLE, evaluate, not_assessable, verdict_label
from .models import AgentExecutionRun

POST_PROCESS = "code_audit"
MAX_FILES = 10
# Bis zur Übernahme durch einen Worker-Job gilt dieses Limit; danach das konfigurierte Zeitlimit der KI-Läufe.
START_TIMEOUT_SEC = 300
RUN_STATUS = {"APPROVED": "SUCCESS", "WARNING": "WARNING", "BLOCKED": "FAILED"}
WORKER_PROVIDERS = ("worker-agy", "worker-claude", "worker-gemini", "worker-codex")
CONTEXT_NOTE = "Self-Destruction Guard und ARM64-Kompatibilität"

# Dieselben Regeln gelten im Worker (contracts/worker/tests/context_files.json, Abschnitt „pfade“).
_SECRET_DIRS = {".git", ".ssh", ".aws", ".gnupg", ".docker", ".kube", "secrets", "credentials"}
_SECRET_NAMES = {".netrc", ".npmrc", ".pypirc", ".pgpass", ".dockercfg", "kubeconfig", "_netrc", ".my.cnf", ".terraformrc", "terraform.rc"}
_SECRET_SUFFIXES = (
    ".env", ".pem", ".key", ".p12", ".pfx", ".kdbx", ".jks", ".keystore", ".ppk", ".sqlite", ".sqlite3", ".db", ".tfstate",
    ".tfstate.backup", ".tfvars", ".tfvars.json",
)
_SECRET_WORDS = ("secret", "credential", "passw", "token")


def path_problem(path: str) -> str | None:
    """Warum ein Pfad schon ohne Blick ins Repo ausscheidet; None, wenn er zulässig ist."""
    parts = path.split("/")
    if ".." in parts or path.startswith(("/", "~")) or re.match(r"[A-Za-z]:", path):
        return "liegt außerhalb des Repos."
    if "" in parts or "." in parts or "\\" in path or any(ord(char) < 32 for char in path):
        return "ist kein gültiger Pfad."
    lowered = path.lower().split("/")
    name = lowered[-1]
    if any(part in _SECRET_DIRS for part in lowered) or name != ".env.example" and (
        name in _SECRET_NAMES or name.startswith(".env.") or name.endswith(_SECRET_SUFFIXES)
        or re.fullmatch(r"id_[a-z0-9]+", name) or any(word in name for word in _SECRET_WORDS)
    ):
        return "enthält dem Namen nach Zugangsdaten und wird nicht gesendet."
    return None


def clean_context(raw: Any) -> dict[str, Any] | None:
    """Meldung des Workers, was im Kontext lag. Ein unlesbarer Eintrag gilt nie als vollständig."""
    if not isinstance(raw, dict) or not isinstance(raw.get("files"), list):
        return None
    files = []
    for item in raw["files"][:50]:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        size, sent = (value if type(value) is int and value >= 0 else None for value in (item.get("bytes"), item.get("sent_bytes")))
        files.append({
            "path": item["path"][:500], "bytes": size, "sent_bytes": sent or 0, "named": item.get("named") is True,
            "complete": item.get("complete") is True and size is not None and size == sent,
        })
    commit = raw.get("commit")
    return {"commit": commit[:64] if isinstance(commit, str) else "", "files": files}


def _missing(files: list[str], context: dict[str, Any] | None) -> str:
    if not files:
        return ""
    if context is None:
        return "Der Worker hat nicht gemeldet, welche Dateien das Modell bekommen hat. Bitte den Worker aktualisieren."
    sent = {}
    for item in context["files"]:
        sent[item["path"]] = item["complete"] and sent.get(item["path"], True)
    open_files = [path for path in files if not sent.get(path)]
    return f"Nicht vollständig mitgeschickt: {', '.join(open_files)}." if open_files else ""


def store(run: AgentExecutionRun, result: dict[str, Any], context: dict[str, Any] | None = None) -> None:
    """Trägt das Ergebnis am Lauf ein (ohne zu speichern)."""
    run.audit = {**(run.audit or {}), "result": {**result, "context": context}}
    run.status = RUN_STATUS.get(result["verdict"]) or ("FAILED" if result.get("stated_verdict") == "BLOCKED" else "WARNING")
    run.phase = ""
    label = verdict_label(result["verdict"])
    run.summary = f"Urteil: {label}. {result.get('reason') or result.get('summary') or ''}".strip()
    risk = result.get("risk_score")
    run.steps = [*(run.steps or []), {
        "step_index": len(run.steps or []) + 1, "type": "AUDIT",
        "title": f"Urteil: {label}", "detail": f"Risiko: {f'{risk}/5' if risk else 'nicht angegeben'}. {result.get('reason') or ''}".strip(),
        "timestamp": timezone.now().isoformat(),
    }]


def store_worker_result(run: AgentExecutionRun, res: dict[str, Any], *, usable: bool) -> None:
    """Auswertung eines Worker-Laufs, auch nach der Wiederaufnahme."""
    context = clean_context(res.get("context"))
    fields = {"auditor": f"Worker ({run.model_name})", "model": run.model_name}
    if usable:
        missing = _missing((run.audit or {}).get("files") or [], context)
        # Beendet der Worker eine hängende CLI, ist offen, ob ihre Antwort schon fertig war.
        result = evaluate(res.get("output") or "", truncated=res.get("cli_outcome") == "HING", missing=missing, **fields)
    else:
        reason = res.get("error") or res.get("output") or "Der Lauf auf dem Worker ist fehlgeschlagen."
        state = "abgeschlossen" if run.worker_job_id else "gestartet"
        result = not_assessable(f"Audit nicht {state}: {reason}", raw_response=res.get("output") or "", **fields)
    store(run, result, context)


def start(*, target_name: str, code: str, files: list[str], description: str, task, project, cli: str, actor: str, identity: str) -> AgentExecutionRun:
    """Prüft den Auftrag und legt den Lauf an. Alles, was das Modell oder den Worker braucht, folgt im Hintergrund."""
    from . import router
    from .services import check_ai_execution_guard
    from .worker_service import CLI_WORKER_DISABLED_MESSAGE, is_cli_worker_enabled

    if guard := check_ai_execution_guard(task):
        raise HttpError(409, guard[1])
    task_project = getattr(task, "project", None)
    if project and task_project and project.pk != task_project.pk:
        raise HttpError(400, f"Der Task gehört zu einem anderen Projekt („{task_project.name}“). Bitte Task oder Projekt ändern.")
    project = project or task_project
    if getattr(project, "is_paused", False):
        raise HttpError(409, f"[NOT-AUS AKTIV: Projekt '{project.name}' ist pausiert.]")
    files = list(dict.fromkeys(path.strip().removeprefix("./") for path in files if path.strip()))
    if not code.strip() and not files:
        raise HttpError(400, "Bitte Code einfügen oder eine Datei aus dem Repo angeben.")
    if len(files) > MAX_FILES:
        raise HttpError(400, f"Höchstens {MAX_FILES} Dateien je Audit.")
    for path in files:
        if problem := path_problem(path):
            raise HttpError(400, f"„{path}“ {problem}")
    if files:
        if not (project and (project.git_url or project.repo_path)):
            raise HttpError(400, "Für Dateien aus dem Repo braucht der Audit ein Projekt mit Repository.")
        if not is_cli_worker_enabled():
            raise HttpError(403, CLI_WORKER_DISABLED_MESSAGE)
    with maintenance.work("Sicherheits-Audit"):
        run = _create(target_name, code, files, task, project, actor)
        router.run_in_background(
            _run, run.pk, code, description, task.pk if task else None, project.pk if project else None, cli, identity,
        )
    return run


def _create(target_name, code, files, task, project, actor) -> AgentExecutionRun:
    now = timezone.now()
    # Der Task steht nur im Auftrag: Automatiklauf, Prüfaufgaben und Merge-Freigabe werten Läufe am Task aus.
    return AgentExecutionRun.objects.create(
        task=None, title=f"Sicherheits-Audit: {target_name}"[:255], model_name="", skill_used="verification-audit",
        status="PENDING", phase="LAEUFT", started_at=now, poll_heartbeat_at=now, triggered_by=actor,
        summary="Der Audit läuft…", resume_context={"timeout_sec": START_TIMEOUT_SEC},
        audit={
            "target_name": target_name, "files": files, "task_id": str(task.pk) if task else None,
            "project_id": str(project.pk) if project else None,
        },
        steps=[{
            "step_index": 1, "type": "AUDIT", "title": "Audit gestartet",
            "detail": f"Dateien: {', '.join(files)}" if files else "Eingefügter Code", "timestamp": now.isoformat(),
        }],
    )


@maintenance.continues_run
def _run(run_id, code, description, task_id, project_id, cli, identity) -> None:
    from apps.projects.models import Project
    from apps.tasks.models import Task

    from . import router

    router.close_old_connections()
    stop = threading.Event()
    heartbeat = None
    try:
        run = AgentExecutionRun.objects.filter(pk=run_id, status="PENDING").first()
        if run is None:
            return
        heartbeat = threading.Thread(target=router._preparation_heartbeat, args=(run_id, run.started_at, stop), daemon=True)
        heartbeat.start()
        task = Task.objects.select_related("project", "thread", "application").filter(pk=task_id).first() if task_id else None
        project = Project.objects.filter(pk=project_id).first() if project_id else None
        _execute(run, code, description, task, project, cli, identity, stop)
    except ValidationError as exc:  # z. B. eine nicht freigegebene Worker-Adresse
        _finish(run_id, not_assessable(f"Audit nicht gestartet: {' '.join(exc.messages)}"))
    except Exception as exc:
        logging.getLogger(__name__).exception("Audit %s fehlgeschlagen", run_id)
        _finish(run_id, not_assessable(f"Audit nicht abgeschlossen: {exc}"))
    finally:
        stop.set()
        if heartbeat and heartbeat.is_alive():
            heartbeat.join()
        router.close_old_connections()


def _finish(run_id, result: dict[str, Any]) -> None:
    """Ergebnis eines Wegs ohne Worker-Job. Ein inzwischen abgebrochener Lauf bleibt abgebrochen."""
    run = AgentExecutionRun.objects.filter(pk=run_id, status="PENDING").first()
    if run is None:
        return
    run.model_name = str(result.get("model") or run.model_name)[:100]
    run.total_duration_ms = int(result.get("duration_ms") or 0)
    store(run, result)
    AgentExecutionRun.objects.filter(pk=run_id, status="PENDING").update(**{
        field: getattr(run, field)
        for field in ("audit", "status", "phase", "summary", "steps", "model_name", "total_duration_ms")
    })


def _execute(run, code, description, task, project, cli, identity, stop) -> None:
    from apps.system_settings.models import SystemSettings

    from . import worker_queue, worker_selection
    from .claude_service import ClaudeAuditService
    from .gemini_service import GeminiAuditService
    from .litellm_service import LiteLLMService
    from .sandbox_service import worker_for_worktree
    from .worker_service import WorkerService

    target, files = run.audit["target_name"], run.audit["files"]
    provider = canonical_profile_id((os.getenv("AI_PROVIDER") or "auto").lower())
    litellm, gemini, claude = LiteLLMService(), GeminiAuditService(), ClaudeAuditService()
    wanted = cli or (provider.removeprefix("worker-") if provider in WORKER_PROVIDERS else "default" if files else "")
    bound = worker_for_worktree(task)
    selected = bound
    if bound is None:
        try:
            selected = worker_queue.worker_for_new_run(
                project, ai=True, cli=wanted, purpose="CODE_REVIEW", needs={"context_files"} if files else set(),
            )
        except worker_selection.WorkerClosed:
            pass  # Ohne annehmenden Worker bleiben Cloud-Anbieter oder die Meldung des ersten Workers.
    worker = WorkerService(selected)
    profiles = {
        canonical_profile_id(profile.get("id"))
        for profile in getattr(SystemSettings.get_solo(), "ai_worker_profiles", []) if profile.get("kind") == "CLI"
    }
    request = {"target_name": target, "code_content": code, "context_description": description, "task": task}
    if (
        files or cli in (*CLI_ADAPTER_IDS, *CLI_ADAPTER_ALIASES) or canonical_profile_id(cli) in profiles
        or provider in WORKER_PROVIDERS
    ):
        _run_on_worker(run, worker, wanted, request, project, stop)
    elif (provider == "litellm" or litellm.is_configured()) and provider not in ("gemini", "claude", "ollama"):
        _finish(run.pk, litellm.audit_changes(**request, user_id=identity or "system-auditor"))
    elif gemini.is_configured() and provider != "claude":
        _finish(run.pk, gemini.audit_changes(**request))
    elif claude.is_configured():
        _finish(run.pk, claude.audit_changes(**request))
    else:
        # Kein Cloud-Zugang: den Worker bei Bedarf wecken und dort prüfen
        status = worker.get_status(timeout=0.8)
        if not status.get("is_awake") and (worker.worker is None or worker.worker.accepts_run(bound=bound is not None)):
            woken = worker.wake(wait_for_online=True, max_wait_sec=18)
            if woken.get("is_awake"):
                status = woken.get("status", {})
        choice = next((name for name, key in (
            ("claude", "claude_authenticated"), ("agy", "agy_installed"), ("gemini", "gemini_authenticated"),
        ) if status.get(key)), "")
        if choice:
            _run_on_worker(run, worker, choice, request, project, stop)
        else:
            _finish(run.pk, claude.audit_changes(**request))


def _run_on_worker(run, worker, cli, request, project, stop) -> None:
    from . import router
    from .worker_service import WorkerRepoError, worker_repo_path

    files = run.audit["files"]
    timeout_sec = router.implementation_timeout_seconds()
    ctx = {"cli": cli, "timeout_sec": timeout_sec, "post_process": POST_PROCESS, "actor": run.triggered_by}
    used = {"worker_id": worker.worker_id}

    def job_started(job_id, prompt_log_id):
        stop.set()
        ctx["prompt_log_id"] = str(prompt_log_id) if prompt_log_id else None
        # Mit Job und Worker am Lauf nimmt das Backend den Audit nach einem Neustart wieder auf.
        AgentExecutionRun.objects.filter(pk=run.pk, status="PENDING").update(
            worker_job_id=job_id, worker_id=used["worker_id"], resume_context=ctx, poll_heartbeat_at=timezone.now(),
        )

    options = {}
    if files:
        try:
            options = {
                "cwd": worker_repo_path(worker.worker, request["task"], project=project, fallback=project.repo_path),
                "context_files": files,
            }
        except WorkerRepoError as exc:
            _finish(run.pk, not_assessable(f"Audit nicht gestartet: {exc}"))
            return
    res = worker.audit_changes_via_cli(
        cli=cli, **request, project=project, timeout_sec=timeout_sec, job_id=run.pk.hex, on_job_started=job_started,
        on_worker=lambda worker_id: used.update(worker_id=worker_id),
        on_busy=lambda busy: router._update_busy_run(run.pk, busy), on_progress=router._progress_reporter(run.pk), **options,
    )
    if res.get("busy"):
        _finish(run.pk, not_assessable("Audit nicht gestartet: Der Worker ist belegt."))
        return
    router._finish_worker_run(run.pk, res, ctx)


def view(run: AgentExecutionRun) -> dict[str, Any]:
    """Stand für die Oberfläche. Ein ohne Ergebnis beendeter Lauf ist „Nicht prüfbar“."""
    from . import router

    if run.status == "PENDING":
        router.resume_orphaned_job_runs()  # nach einem Neustart fragt sonst niemand den Worker-Job ab
        now = timezone.now()
        if router.stale_pending_runs(now).filter(pk=run.pk).exists():
            router.interrupt_run(run, now, START_TIMEOUT_SEC // 60 + router.STALE_RUN_RESERVE_MINUTES)
            run.refresh_from_db()
    order = run.audit or {}
    base = {
        "run_id": run.pk, "target_name": order.get("target_name", ""), "task_id": order.get("task_id"),
        "project_id": order.get("project_id"), "files": order.get("files") or [],
    }
    if run.status == "PENDING":
        return {**base, "state": "RUNNING", "waiting": run.phase == "WARTET", "configured": True, "verdict": None}
    result = order.get("result")
    if not result:
        reasons = {
            "CANCELLED": "Der Audit wurde abgebrochen.",
            "WARNING": "Der Audit wurde unterbrochen (z. B. durch einen Neustart). Bitte erneut starten.",
        }
        result = not_assessable(reasons.get(run.status) or f"Audit nicht abgeschlossen: {run.summary}", model=run.model_name)
    return {**base, "state": "DONE", **result, "verdict_label": verdict_label(result.get("verdict") or NOT_ASSESSABLE)}
