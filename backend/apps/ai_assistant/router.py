from apps.system_settings.fallback_user import fallback_display_name
from datetime import datetime, timedelta, timezone as datetime_timezone
import copy
import logging
import os
import re
import secrets
import threading
import time
from contextlib import suppress
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID
from django.core.exceptions import ValidationError
from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.db.models import Case, F, Q, Value, When
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router, File, UploadedFile
from ninja.errors import HttpError

from config.auth import (
    ROLE_ADMIN,
    ROLES_ALL_WRITE,
    ROLES_OPS_PO_ARCH_ADMIN,
    ROLES_PO_ADMIN,
    ROLES_PO_ARCH_ADMIN,
    allow_roles,
    require_roles,
)
from config.upload_validation import DOCX_TYPE, PDF_TYPE, validate_upload

from apps.tasks.models import Task
from apps.tasks.release_gate import ReleaseRequiredError, ensure_implementation_release
from apps.ai_assistant import maintenance, worker_access, worker_queue, worker_quota, worker_selection
from apps.ai_assistant.attachments import data_url_attachment
from apps.ai_assistant.freshness import (
    add_freshness_check,
    apply_stop_outcome,
    extract_stop_outcome,
    has_freshness_check,
)
from apps.ai_assistant.followups import (
    add_followup_instruction,
    create_followups,
    followup_step,
    parse_followups,
)
from apps.ai_assistant.models import PromptLog, AgentExecutionRun, Worker, WorkerQueueEntry
from apps.ai_assistant.models_workers import WorkerConfigurationError
from apps.ai_assistant.schemas import (
    OllamaStatusOut,
    PromptExecuteIn,
    PromptExecuteOut,
    GenerateYamlIn,
    GenerateYamlOut,
    PromptLogOut,
    PromptLogSummaryOut,
    PromptLogPagedOut,
    PromptCleanupOut,
    ClaudeAuditIn,
    ClaudeAuditOut,
    AgentExecutionRunOut,
    AgentRunResolveIn,
    AgentRunCancelOut,
    IncidentAcknowledgeIn,
    IncidentFollowupIn,
    IncidentPageOut,
    WorkerStatusOut,
    WorkerModelsOut,
    WorkerAdapterOut,
    WorkerProfileTestOut,
    WorkerActionOut,
    WorkerExecuteIn,
    WorkerExecuteOut,
    ProjectAiUsageOut,
    ProjectAiPersonUsageOut,
    ProjectAiModelUsageOut,
    ProjectAiPurposeUsageOut,
    WorktreeStatusOut,
    WorktreeApproveIn,
    WorktreeCleanupIn,
    WorktreeMergeIn,
    WorktreeActionOut,
    WorktreePrOut,
    WorktreePreviewOut,
    HelpChatIn,
    HelpChatOut,
    WorkerQuotaOut,
)
from apps.ai_assistant.services import OllamaService
from apps.ai_assistant.worker_service import (
    JOB_POLL_SECONDS,
    START_OPEN_SINCE,
    START_TRACKED,
    START_UNREADABLE,
    WorkerService,
    clean_optional_nonneg_int,
    clean_reported_model,
    clean_usage,
    cli_model_name,
    complete_prompt_log,
    worker_start_block_reason,
    worker_state_write,
)
from apps.ai_assistant.run_outcome import classify_run, extract_test_evidence, is_failed_test_evidence
from apps.ai_assistant.sandbox_service import (
    TaskWorktreeService, WorktreeMergeBlock, check_merge_worktree, ensure_worktree_idle, is_task_worktree,
    worker_for_worktree,
)
from apps.git_server import GitServerError, check_state, git_server, server_name
from apps.git_server.config import git_server_config
from apps.tasks.services_forgejo import serialize_pr_operations
from apps.ai_assistant.skills_registry import (
    SUPERPOWERS_SKILLS,
    get_default_implementation_skill_id,
    is_refinement_skill,
)
from config.cli_adapters import CLI_ADAPTER_ALIASES, CLI_ADAPTER_IDS, adapter_options, is_cli_adapter, run_label
from config.actor import actor_identity, actor_name
from config.legacy_names import canonical_profile_id

router = Router()


# ---------------------------------------------------------------------------
# KI-Umsetzung im Hintergrund mit Warteschlange
# ---------------------------------------------------------------------------
# Die Warteschlange vergibt die Plätze über die Datenbank.
# Wie lange ein Lauf höchstens in der Warteschlange stehen darf, bevor er als verwaist gilt.
CLI_QUEUE_MAX_WAIT_MINUTES = 180
# Reserve über das Zeitlimit eines Laufs hinaus, bevor er ohne Lebenszeichen als verwaist gilt.
STALE_RUN_RESERVE_MINUTES = 5
# Eigenes Zeitlimit für lesende Nachschärfungsläufe.
REFINEMENT_TIMEOUT_SEC = 900
# So lange braucht der Worker nach einem Codex-Lauf höchstens, um das Kontingent neu abzufragen.
QUOTA_REFRESH_DELAY_SECONDS = 15


def implementation_timeout_minutes() -> int:
    """Konfiguriertes Zeitlimit für Umsetzungs-, Nachbesserungs- und Abgleichsläufe (nur lesend)."""
    from apps.system_settings.models import SystemSettings

    val = SystemSettings.objects.filter(pk=1).values_list("automation_run_timeout_minutes", flat=True).first()
    return max(5, min(120, int(val or 20)))


def implementation_timeout_seconds() -> int:
    return implementation_timeout_minutes() * 60


def _effective_worker_timeout_sec(requested: Optional[int], *, read_only_refinement: bool = False) -> int:
    """Maßgebliches Zeitlimit für /worker/execute: fehlendes Limit aus Einstellung, höhere Werte begrenzen."""
    configured = implementation_timeout_seconds()
    if read_only_refinement:
        if requested is not None and int(requested) > 0:
            return min(int(requested), max(REFINEMENT_TIMEOUT_SEC, configured))
        return REFINEMENT_TIMEOUT_SEC
    if requested is None or int(requested) <= 0:
        return configured
    return min(int(requested), configured)


def _run_stale_seconds(run, default_timeout_sec: int, *, default_stale_sec: Optional[int] = None) -> int:
    """Ab wann ein PENDING-Lauf ohne Lebenszeichen als verwaist gilt: eigenes Limit + Reserve."""
    reserve_sec = STALE_RUN_RESERVE_MINUTES * 60
    raw = (run.resume_context or {}).get("timeout_sec")
    try:
        own_sec = int(raw or 0)
    except (TypeError, ValueError):
        own_sec = 0
    if own_sec > 0:
        # Ein Lauf mit Worker-Job behält sein eigenes Limit, auch wenn die Einstellung später sinkt.
        limit_sec = own_sec if (run.worker_job_id or "") else min(own_sec, default_timeout_sec)
        return limit_sec + reserve_sec
    if default_stale_sec is not None:
        return default_stale_sec
    return default_timeout_sec + reserve_sec


def active_pending_run_q(now=None):
    """Filter für laufende oder wartende PENDING-Läufe (orientiert am konfigurierten Zeitlimit + Reserve)."""
    now = now or timezone.now()
    cutoff = now - timedelta(minutes=implementation_timeout_minutes() + STALE_RUN_RESERVE_MINUTES)
    polled = Q(poll_heartbeat_at__gte=now - timedelta(seconds=2 * RESUME_AFTER_SECONDS))
    return Q(created_at__gte=cutoff) | Q(started_at__gte=cutoff) | Q(started_at__isnull=True) | polled


def _append_step(
    run_id, step_type: str, title: str, detail: str = "", *, code: Optional[str] = None,
    observation: Optional[str] = None, **fields,
) -> bool:
    """Gibt an, ob ein neuer Schritt ins Protokoll aufgenommen wurde."""
    runs = AgentExecutionRun.objects.filter(id=run_id)
    if observation:
        runs = runs.select_for_update().filter(status="PENDING")
    run = runs.first()
    if not run:
        return False
    steps = list(run.steps or [])
    if observation:
        last = next((step for step in reversed(steps) if step.get("observation") == observation), None)
        if last and last["title"] == title and last["detail"] == detail[:500]:
            if fields:
                runs.update(**fields)
            return False
    steps.append(
        {
            "step_index": len(steps) + 1,
            "type": step_type,
            "title": title,
            "detail": detail[:500],
            "timestamp": timezone.now().isoformat(),
        }
    )
    if code:
        steps[-1]["code"] = code
    if observation:
        steps[-1]["observation"] = observation
    run.steps = steps
    for key, value in fields.items():
        setattr(run, key, value)
    run.save(update_fields=["steps", *fields.keys()])
    return True


def _update_last_progress_step(run_id, title: str, detail: Optional[str] = None) -> bool:
    """Aktualisiert den letzten PROGRESS-Schritt am Lauf (z. B. wenn weitere Dateien gelesen werden)."""
    run = AgentExecutionRun.objects.filter(id=run_id).first()
    if not run:
        return False
    steps = list(run.steps or [])
    if not steps or steps[-1].get("type") != "PROGRESS":
        return False
    steps[-1] = {
        **steps[-1],
        "title": title,
        **({"detail": detail[:500]} if detail is not None else {}),
        "timestamp": timezone.now().isoformat(),
    }
    run.steps = steps
    run.save(update_fields=["steps"])
    return True


PROGRESS_STEP_SECONDS = 60
LIVE_EVENT_STEP_SECONDS = 5
MAX_LIVE_PROGRESS_STEPS = 120
HEARTBEAT_SECONDS = 15
# Ohne Lebenszeichen wird der Worker-Job wieder aufgenommen oder die Startvorbereitung beendet.
RESUME_AFTER_SECONDS = 60
# Interne Phase, solange ein Thread den Lauf abschließt, gefolgt von dessen Kennung (zusammen höchstens 20 Zeichen).
# Die Oberfläche zeigt sie wie „Läuft“.
PHASE_FINISHING = "ABSCHLUSS-"
FINISH_LEASE_SECONDS = 600
FINISH_SAVE_ATTEMPTS = 12

_CLI_FLAG_SECRET_RE = re.compile(r"(?i)(--(?:token|password|passwd|secret|api[-_]key)\s+)\S+")
_CLI_USER_SECRET_RE = re.compile(r"(?i)((?:^|\s)(?:-u|--user)\s+)[^:\s'\"]+:\S+")
_PROGRESS_TEST_CMD_RE = re.compile(
    r"(?i)(?:^|[\s/&|;(])(?:pytest|py\.test|vitest|jest|mocha|playwright)\b"
    r"|\bmanage\.py\s+test\b"
    r"|\bpython[0-9.]*\s+-m\s+(?:unittest|pytest)\b"
    r"|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?(?:test|verify)\b"
    r"|\b(?:mvn|gradle|\.?/gradlew|go|cargo)\s+test\b"
)


def _clean_progress_text(value: Any, limit: int = 220) -> str:
    """Maskiert Geheimnisse (wie bei Zwischenfällen) und kürzt für den Runlog."""
    from apps.ai_assistant.incidents import _redact

    text = " ".join(str(value or "").split())
    if not text:
        return ""
    text = _redact(text)
    text = _CLI_FLAG_SECRET_RE.sub(r"\1***", text)
    text = _CLI_USER_SECRET_RE.sub(r"\1***", text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _format_running_process(proc: Any) -> str:
    if not isinstance(proc, dict):
        return ""
    cmd = _clean_progress_text(proc.get("command") or "", limit=120)
    if not cmd:
        return ""
    try:
        elapsed = max(0, int(proc.get("elapsed_sec") or 0))
    except (TypeError, ValueError):
        elapsed = 0
    if elapsed >= 3600:
        mins = (elapsed % 3600) // 60
        dur = f"{elapsed // 3600} Std. {mins} Min." if mins else f"{elapsed // 3600} Std."
    elif elapsed >= 60:
        dur = f"{elapsed // 60} Min."
    elif elapsed >= 1:
        dur = f"{elapsed} s"
    else:
        dur = ""
    return f"`{cmd}` seit {dur}" if dur else f"`{cmd}`"


def _progress_tail_detail(view: Dict[str, Any]) -> str:
    current = _clean_progress_text(view.get("current_activity") or "", limit=240)
    if current:
        return current
    lines = [line.strip() for line in str(view.get("output_tail") or "").splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("{") and line.endswith("}"):
            continue
        return _clean_progress_text(line, limit=240)
    return ""


def _progress_reporter(run_id):
    """Meldet Live-Ereignisse, laufende Prozesse und Zwischenstände eines Worker-Jobs am Lauf."""
    last: Dict[str, Any] = {
        "heartbeat": 0.0,
        "step": time.monotonic(),
        "files": None,
        "seen_seq": 0,
        "last_event_seq": None,
        "last_event_text": "",
        "live_step_at": 0.0,
        "live_steps": 0,
        "proc_cmd": "",
    }

    def report(view: Dict[str, Any]) -> None:
        now = time.monotonic()
        if now - last["heartbeat"] >= HEARTBEAT_SECONDS:
            last["heartbeat"] = now
            AgentExecutionRun.objects.filter(id=run_id, status="PENDING").update(poll_heartbeat_at=timezone.now())

        files = view.get("changed_files_count")
        files_changed = files is not None and files != last["files"] and (files or last["files"] is not None)
        periodic_due = now - last["step"] >= PROGRESS_STEP_SECONDS or (files_changed and now - last["step"] >= 20)

        raw_events = view.get("events")
        events = [
            ev for ev in (raw_events if isinstance(raw_events, list) else [])
            if isinstance(ev, dict) and isinstance(ev.get("seq"), int) and ev.get("text")
        ]
        if events:
            latest = events[-1]
            latest_text = _clean_progress_text(latest.get("text"), limit=200)
            if (
                latest["seq"] == last["last_event_seq"]
                and latest_text
                and latest_text != last["last_event_text"]
            ):
                if _update_last_progress_step(run_id, latest_text):
                    last["last_event_text"] = latest_text
            else:
                fresh = [ev for ev in events if ev["seq"] > last["seen_seq"]]
                if fresh and (last["live_step_at"] == 0.0 or now - last["live_step_at"] >= LIVE_EVENT_STEP_SECONDS):
                    texts = [_clean_progress_text(ev.get("text"), limit=200) for ev in fresh]
                    texts = [t for t in texts if t]
                    if texts:
                        title = texts[-1]
                        detail = " · ".join(texts[:-1][-3:]) if len(texts) > 1 else ""
                        if last["live_steps"] < MAX_LIVE_PROGRESS_STEPS:
                            _append_step(run_id, "PROGRESS", title, detail)
                            last["live_steps"] += 1
                        else:
                            _update_last_progress_step(run_id, title, detail)
                        last["seen_seq"] = fresh[-1]["seq"]
                        last["last_event_seq"] = fresh[-1]["seq"]
                        last["last_event_text"] = title
                        last["live_step_at"] = now
        else:
            proc = view.get("running_process")
            proc_cmd = _clean_progress_text(proc.get("command") or "", limit=120) if isinstance(proc, dict) else ""
            if proc_cmd and proc_cmd != last["proc_cmd"]:
                if periodic_due:
                    last["proc_cmd"] = proc_cmd
                elif last["live_step_at"] == 0.0 or now - last["live_step_at"] >= LIVE_EVENT_STEP_SECONDS:
                    prefix = "Tests: " if _PROGRESS_TEST_CMD_RE.search(proc_cmd) else "führt aus: "
                    title = f"{prefix}{proc_cmd}"
                    if last["live_steps"] < MAX_LIVE_PROGRESS_STEPS:
                        _append_step(run_id, "PROGRESS", title, "")
                        last["live_steps"] += 1
                    else:
                        _update_last_progress_step(run_id, title, "")
                    last["proc_cmd"] = proc_cmd
                    last["live_step_at"] = now

        if not periodic_due:
            return
        last["step"], last["files"] = now, files
        last["last_event_seq"] = None  # Zwischenstand beendet die In-Place-Fortschreibung
        minutes = max(1, int((view.get("elapsed_sec") or 0) / 60))
        parts = [f"läuft seit {minutes} Min."]
        if files:
            parts.append(f"{files} Datei(en) geändert")
        proc_summary = _format_running_process(view.get("running_process"))
        if proc_summary:
            parts.append(proc_summary)
        idle = int(view.get("idle_sec") or 0)
        if idle >= 30:
            parts.append(f"seit {idle} s keine Aktivität")
        _append_step(run_id, "PROGRESS", "Zwischenstand: " + ", ".join(parts), _progress_tail_detail(view))

    return report


def _fail_missing_directory(run_id, message: str, *, worktree: bool = False) -> None:
    from .models_workers import TaskWorkerBinding

    TaskWorkerBinding.objects.filter(source_run_id=run_id).delete()
    _append_step(
        run_id, "ERROR", "Arbeitsverzeichnis fehlt" if worktree else "Repository fehlt",
        message, status="FAILED", phase="", summary=message,
        worktree_path=None, incidents=[],
    )


def _refresh_quota(worker_id: int) -> None:
    """Holt nach einem Lauf den neuen Kontingentstand. Ein Fehler hat keine Folgen."""
    time.sleep(QUOTA_REFRESH_DELAY_SECONDS)
    close_old_connections()
    try:
        worker = Worker.objects.filter(pk=worker_id).first()
        if worker is not None:
            WorkerService(worker).refresh_quota()
    except Exception as exc:
        logging.getLogger(__name__).info("Kontingent nach dem Lauf nicht gelesen (%s).", type(exc).__name__)
    finally:
        close_old_connections()


def _finishing(now):
    """Läufe, die ein Thread gerade abschließt. Endet der Prozess dabei, läuft der Anspruch ab."""
    return Q(phase__startswith=PHASE_FINISHING, poll_heartbeat_at__gte=now - timedelta(seconds=FINISH_LEASE_SECONDS))


@worker_queue.queue_transaction
def _claim_finish(run_id) -> str:
    """Nur ein Thread schließt einen Lauf ab. Ein vorher als unterbrochen gemeldeter Lauf darf noch enden.

    Liefert die Kennung des Anspruchs oder "". Übernimmt ein anderer Thread oder bricht jemand ab, gilt sie nicht mehr.
    """
    now = timezone.now()
    claim = PHASE_FINISHING + secrets.token_hex(5)
    claimed = AgentExecutionRun.objects.filter(
        Q(status="PENDING") | Q(status="WARNING", cli_outcome="UNTERBROCHEN"), id=run_id,
    ).exclude(_finishing(now)).update(phase=claim, poll_heartbeat_at=now)
    return claim if claimed else ""


class ClaimLost(Exception):
    """Der Lauf gehört inzwischen einem anderen Thread oder ist abgebrochen."""


def _save_claimed(run_id, claim: str, operation=lambda: None) -> None:
    """Speichert nur, solange der Anspruch gilt, und verlängert ihn. Eine kurze Sperre übersteht der Abschluss."""
    def save():
        # Der erste Schreibzugriff sperrt den Lauf. Scheitert er, hat operation noch nichts verändert.
        if not AgentExecutionRun.objects.filter(id=run_id, phase=claim).update(poll_heartbeat_at=timezone.now()):
            raise ClaimLost
        operation()

    for attempt in range(1, FINISH_SAVE_ATTEMPTS + 1):
        try:
            return worker_queue.queue_transaction(save)()
        except Exception as exc:
            if attempt == FINISH_SAVE_ATTEMPTS or not worker_queue.is_storage_error(exc):
                raise
            if not connection.in_atomic_block:
                connection.close_if_unusable_or_obsolete()
            time.sleep(JOB_POLL_SECONDS)


def _release_claim(run_id, claim: str) -> None:
    """Gibt einen nicht gespeicherten Abschluss an die Wiederaufnahme zurück. Sonst läuft der Anspruch ab."""
    if not claim:
        return
    with suppress(DatabaseError):
        AgentExecutionRun.objects.filter(id=run_id, phase=claim).update(
            phase=Case(When(status="PENDING", then=Value("LAEUFT")), default=Value("")),
        )


def _finish_worker_run(run_id, res: Dict[str, Any], ctx: Dict[str, Any]) -> None:
    """Bewertet das Ergebnis eines CLI-Laufs und schließt den Lauf ab (auch nach einer Wiederaufnahme)."""
    # Ein Lauf mit Platz bleibt auch ohne gespeicherte Job-ID offen: Der Job kann laufen.
    if res.get("unconfirmed") and (ctx.get(START_OPEN_SINCE) or AgentExecutionRun.objects.filter(id=run_id).filter(
        ~Q(worker_job_id="") | Q(queue_entry__isnull=False, started_at__isnull=False)
    ).exists()):
        from . import worker_repair

        worker_repair.keep_open(run_id, res["error"], observation="poll", poll_heartbeat_at=timezone.now())
        return
    claim = _claim_finish(run_id)
    if not claim:
        return
    try:
        post_process = _complete_worker_run(run_id, res, ctx, claim)
    except ClaimLost:
        logging.getLogger(__name__).info("Lauf %s wurde bereits anderweitig abgeschlossen.", run_id)
        return
    except Exception as exc:
        _fail_run(run_id, ctx.get("cli") or "", exc, claim=claim)
        return
    if post_process is None:
        return
    try:
        post_process()
    except Exception as exc:
        logging.getLogger(__name__).exception("Nachbearbeitung von Lauf %s fehlgeschlagen", run_id)
        bg_run = AgentExecutionRun.objects.filter(id=run_id).exclude(status="CANCELLED").first()
        if bg_run is None:
            return
        if not worker_queue.is_storage_error(exc):  # Das Ergebnis des Laufs ist gespeichert und bleibt gültig.
            bg_run.status, bg_run.phase, bg_run.summary = "FAILED", "", str(exc)
            bg_run.save()
        _process_failure(bg_run, exc)


def _complete_worker_run(run_id, res: Dict[str, Any], ctx: Dict[str, Any], claim: str):
    """Speichert das Ergebnis und liefert die Nachbearbeitung, die danach folgt."""
    existing_run = AgentExecutionRun.objects.filter(id=run_id).first()
    if existing_run is not None and existing_run.status == "CANCELLED":
        return  # bereits sauber als abgebrochen gespeichert (TW-572)
    if res.get("repo_missing") or res.get("worktree_missing"):
        _save_claimed(run_id, claim, lambda: _fail_missing_directory(
            run_id, res["error"], worktree=bool(res.get("worktree_missing")),
        ))
        return
    task_id_val = ctx.get("task_id")
    cli_val = ctx.get("cli") or ""
    post_process_val = ctx.get("post_process")
    actor_val = ctx.get("actor") or ""
    write_run = bool(ctx.get("write_run"))
    bg_task = (
        Task.objects.select_related("project", "application").filter(id=task_id_val).first() if task_id_val else None
    )
    if actor_val and ctx.get("prompt_log_id"):
        PromptLog.objects.filter(id=ctx["prompt_log_id"], triggered_by="").update(triggered_by=actor_val)
    elif actor_val and bg_task is not None:
        latest_log = PromptLog.objects.filter(task=bg_task, triggered_by="").order_by("-created_at").first()
        if latest_log:
            latest_log.triggered_by = actor_val
            latest_log.save(update_fields=["triggered_by"])

    output = res.get("output") or ""
    has_changes = None
    wt_changed_files = None
    wt_changed_files_available = False
    wt_path = str(ctx.get("worktree_path") or (ctx.get("verification_context") or {}).get("worktree") or "").strip()
    if write_run and bg_task is not None:
        try:
            wt_status = TaskWorktreeService(worker=existing_run.worker if existing_run else None).get_worktree_status(
                bg_task, repo_path_override=ctx.get("repo_override")
            )
            if wt_status.get("repo_missing"):
                _save_claimed(run_id, claim, lambda: _fail_missing_directory(run_id, wt_status["message"]))
                return
            if wt_status.get("exists"):
                has_changes = bool(wt_status.get("has_changes"))
                if not wt_path and wt_status.get("worktree_path"):
                    wt_path = str(wt_status["worktree_path"]).strip()
                if (
                    wt_status.get("supported") is not False
                    and wt_status.get("changed_files_available") is not False
                    and isinstance(wt_status.get("changed_files"), list)
                ):
                    wt_changed_files = list(wt_status["changed_files"])
                    wt_changed_files_available = True
        except ClaimLost:
            raise
        except Exception as exc:  # Worker nicht erreichbar: dann zählt nur der Ausgang der CLI
            if worker_queue.is_storage_error(exc):
                raise
            logging.getLogger(__name__).info("Worktree-Status nach Lauf %s nicht abrufbar: %s", run_id, exc)
    finished_at = timezone.now()
    if isinstance(res.get("finished_at"), (int, float)):
        try:
            finished_at = datetime.fromtimestamp(res["finished_at"], tz=datetime_timezone.utc)
        except (ValueError, OverflowError, OSError):
            pass
    from apps.ai_assistant.check_tasks import is_check_task

    check_run = is_check_task(bg_task)
    check_dirty = bool(res.get("check_dirty")) or any(
        isinstance(i, dict) and i.get("kind") == "CHECK_REPO_MODIFIED" for i in (res.get("incidents") or [])
    )
    verdict = classify_run(
        ok=bool(res.get("success")),
        cli_outcome=res.get("cli_outcome") or "",
        output=output,
        write_run=write_run,
        has_changes=has_changes,
        error_text=res.get("error") or "",
        stderr=res.get("stderr") or "",
        observed_at=timezone.localtime(finished_at, timezone.get_default_timezone()),
        check_run=check_run,
        check_dirty=check_dirty,
        # Vor dem Update gestartete Läufe haben die Angabe nicht gespeichert, dort zählt der Ordner.
        check_commit_missing=bool(ctx.get("check_checkout", check_run and ctx.get("cwd"))) and not res.get("check_commit"),
        worker_unreachable=res.get("worker_unreachable") is True,
        timeout_sec=ctx.get("timeout_sec"),
    )
    if ctx.get(START_UNREADABLE) and verdict["status"] == "SUCCESS":
        verdict = {
            **verdict, "status": "WARNING", "title": "Nachbearbeitung nicht möglich",
            "detail": "Der Lauf wurde vor dem Update gestartet, und seine Startangaben sind nicht lesbar. "
                      "Das Ergebnis wurde deshalb nicht weiterverarbeitet. Bitte prüfen und bei Bedarf neu starten.",
        }
    usable = verdict["usable"]
    if usable and not res.get("success"):
        res = {**res, "success": True}  # CLI hing nach getaner Arbeit: Ergebnis gilt
    if verdict["cli_outcome"] == "KONTINGENT":
        logging.getLogger(__name__).warning("[CLI %s] Kontingentpause bei Lauf %s", cli_val, run_id)
    if verdict["status"] == "FAILED":
        task_ref = (
            f"TW-{bg_task.task_number}" if bg_task and getattr(bg_task, "task_number", None) else str(task_id_val or "-")
        )
        logging.getLogger(__name__).error(
            "[CLI %s] Task=%s Fehler: %s", cli_val, task_ref,
            res.get("error") or output or "Unbekannter CLI-Fehler",
        )

    bg_run = AgentExecutionRun.objects.filter(id=run_id).first()
    if bg_run:
        if bg_run.status == "CANCELLED":
            return  # inzwischen über den Abbruch-Endpunkt sauber beendet
        steps = list(bg_run.steps or [])

        def add_step(step_type: str, title: str, detail: str) -> None:
            steps.append({
                "step_index": len(steps) + 1, "type": step_type, "title": title, "detail": detail[:500],
                "timestamp": timezone.now().isoformat(),
            })

        if verdict["status"] == "CANCELLED":
            add_step("CANCELLED", "Lauf abgebrochen", verdict["detail"] or output or "")
        else:
            add_step(
                "COMPLETED" if usable else "ERROR",
                "CLI-Ausführung abgeschlossen" if usable else "CLI-Fehler",
                output or res.get("error") or "",
            )
            if verdict["title"]:
                add_step("WARNING" if verdict["status"] != "SUCCESS" else "INFO", verdict["title"], verdict["detail"])
        if check_run and res.get("check_commit"):
            add_step("INFO", "Geprüfter Stand", f"Commit {res['check_commit']}")
        from apps.ai_assistant.incidents import collect_incidents, incident_steps as reported_incident_steps
        from apps.ai_assistant.worker_service import incident_steps

        for incident_step in incident_steps(res.get("incidents") or []):  # TW-506: gesperrte Befehle
            steps.append({**incident_step, "step_index": len(steps) + 1, "timestamp": timezone.now().isoformat()})
        # TW-507: Abschnitt „Zwischenfälle“ und Sperrtreffer strukturiert am Lauf (ohne komplette Ausgaben)
        try:
            run_incidents = collect_incidents(
                output, res.get("incidents") or [], res.get("sandbox_limited") or [], extract_test_evidence(output),
                res.get("sandbox_skipped") or [], worktree_path=wt_path,
            )
        except Exception as exc:  # die Erkennung darf den Abschluss des Laufs nie verhindern
            logging.getLogger(__name__).warning("[CLI %s] Zwischenfälle nicht ausgewertet: %s", cli_val, exc)
            run_incidents = []
        for incident_step in reported_incident_steps(run_incidents):
            steps.append({**incident_step, "step_index": len(steps) + 1, "timestamp": timezone.now().isoformat()})
        if run_incidents:
            bg_run.incidents = run_incidents
            bg_run.incidents_acknowledged_at = None
            bg_run.incidents_acknowledged_by = ""
        is_implementation = usable and not post_process_val and bool(ctx.get("implementation"))
        stop_outcome = extract_stop_outcome(output) if is_implementation else None
        # Vor jeder Wirkung nach außen: Der Worker kann oben lange nicht geantwortet haben.
        _save_claimed(run_id, claim)
        reported_model = (
            res["reported_model"]
            if "reported_model" in res
            else clean_reported_model(res.get("model"))
        )
        reported_duration_ms = (
            res["reported_duration_ms"]
            if "reported_duration_ms" in res
            else clean_optional_nonneg_int(res.get("duration_ms"))
        )
        usage = clean_usage(res.get("usage"))
        bg_run.model = reported_model
        bg_run.model_name = reported_model or res.get("model") or bg_run.model_name
        bg_run.summary = output or res.get("error") or ""
        if verdict["title"] and verdict["status"] != "SUCCESS":
            bg_run.summary = f"{verdict['title']}. {verdict['detail']}\n\n{bg_run.summary}".strip()
        bg_run.duration_ms = reported_duration_ms
        bg_run.total_duration_ms = int(
            reported_duration_ms if reported_duration_ms is not None else (res.get("duration_ms") or 0)
        )
        bg_run.input_tokens = usage["input_tokens"] if usage else None
        bg_run.output_tokens = usage["output_tokens"] if usage else None
        bg_run.cache_read_tokens = usage["cache_read_tokens"] if usage else None
        bg_run.cache_write_tokens = usage["cache_write_tokens"] if usage else None
        bg_run.total_tokens = usage["total_tokens"] if usage else None
        bg_run.phase = ""
        bg_run.cli_outcome = verdict["cli_outcome"]
        if verdict.get("quota_reset_at"):
            bg_run.resume_context = {**(bg_run.resume_context or {}), "quota_reset_at": verdict["quota_reset_at"].isoformat()}
        # Ohne bekannte CLI gälte sonst die Standardroute, und das Kontingent stünde beim falschen Adapter.
        adapter = WorkerService.resolve_cli_profile(cli_val)[1] if cli_val else ""
        if adapter == "agy":
            with worker_state_write():
                worker_quota.note_agy_run(bg_run.worker_id, verdict["cli_outcome"], verdict.get("quota_reset_at"))
        elif adapter in ("codex", "claude") and bg_run.worker_id:
            run_in_background(_refresh_quota, bg_run.worker_id)
        bg_run.cli_exit_code = res.get("exit_code")
        bg_run.worktree_has_changes = has_changes
        bg_run.changed_files_count = res.get("changed_files_count")
        extracted_evidence = extract_test_evidence(output)
        if verdict["cli_outcome"] == "ZEITLIMIT":
            bg_run.test_evidence = extracted_evidence if is_failed_test_evidence(extracted_evidence) else ""
        else:
            bg_run.test_evidence = extracted_evidence
        if res.get("parallel_test_failed"):
            bg_run.test_evidence = "Django-Paralleltest failed (Worker-Protokoll)"
        updated_resume_ctx = dict(bg_run.resume_context or {})
        if res.get("sandbox_limited") or "sandbox_limited" in updated_resume_ctx:
            updated_resume_ctx["sandbox_limited"] = res.get("sandbox_limited") or []
        if res.get("sandbox_skipped") or "sandbox_skipped" in updated_resume_ctx:
            updated_resume_ctx["sandbox_skipped"] = res.get("sandbox_skipped") or []
        if write_run and bg_task is not None:
            updated_resume_ctx["changed_files_available"] = wt_changed_files_available
            if wt_changed_files_available and wt_changed_files is not None:
                updated_resume_ctx["changed_files"] = wt_changed_files[:500]
            else:
                updated_resume_ctx.pop("changed_files", None)
            from apps.ai_assistant.verify_runs import application_repo
            from apps.projects.test_scopes import evaluate_scope_evidence, has_test_scopes

            project = getattr(bg_task, "project", None)
            if project is not None and not check_run and not application_repo(bg_task) and has_test_scopes(project.test_scopes):
                scope_eval = evaluate_scope_evidence(
                    project.test_scopes,
                    wt_changed_files if wt_changed_files_available else None,
                    output,
                    sandbox_proven=res.get("sandbox_limited") or [],
                    is_timeout=(verdict["cli_outcome"] == "ZEITLIMIT"),
                )
                updated_resume_ctx["test_scope_results"] = scope_eval["scope_report"]
        bg_run.resume_context = updated_resume_ctx
        bg_run.status = verdict["status"]

        from apps.ai_assistant.check_tasks import prepare_check_reports, save_check_reports, save_check_result
        from apps.ai_assistant.questions import record_question
        from apps.tasks.rework import plan_recheck, save_recheck

        def optional(label, action, *args):
            """Eine Zugabe darf den Abschluss nie verhindern. Ein Speicherfehler wiederholt dagegen alles."""
            try:
                with transaction.atomic():
                    return action(*args)
            except Exception as exc:
                if worker_queue.is_storage_error(exc):
                    raise
                logging.getLogger(__name__).warning("[CLI %s] %s: %s", cli_val, label, exc)
                return None

        # Dateien und Abfragen am Worker gehören vor die Transaktion, sie würden die Datenbank lange sperren.
        reports = rework = None
        if usable and not post_process_val and bg_task is not None:
            reports = prepare_check_reports(bg_task, bg_run, res.get("check_reports") or [])
        if write_run and usable and bg_task is not None:
            # Nachbesserung: Hat der Lauf die Berührungsfläche vergrößert, die neuen Dateien nachprüfen
            try:
                rework = plan_recheck(bg_task)
            except Exception as exc:  # die Nachprüfung darf den Lauf nie scheitern lassen
                if worker_queue.is_storage_error(exc):
                    raise
                logging.getLogger(__name__).warning("[CLI %s] Nachprüfung der Nachbesserung fehlgeschlagen: %s", cli_val, exc)
        saved_run, saved_task, evaluated_steps = bg_run, bg_task, list(steps)

        def save_result():
            """Ergebnis und alles, was daraus am Task entsteht: ganz oder gar nicht. Beginnt bei jedem Versuch neu."""
            nonlocal bg_run, bg_task
            bg_run, bg_task = copy.copy(saved_run), copy.copy(saved_task)
            steps[:] = evaluated_steps
            if is_implementation and not stop_outcome and bg_task is not None:
                created = optional("Folgetasks nicht angelegt", create_followups, bg_task, parse_followups(output))
                if created:
                    steps.append(followup_step(created, len(steps) + 1))
            if reports is not None:
                if save_check_result(bg_task, bg_run, output, res.get("check_commit") or ""):
                    add_step("INFO", "Ergebnis am Task gespeichert", "Der Bericht der Prüfaufgabe steht als Kommentar am Task.")
                saved_reports = save_check_reports(bg_task, bg_run, reports)
                if saved_reports["attachments"] or saved_reports["comments"]:
                    add_step(
                        "INFO",
                        "Prüfberichte am Task gespeichert",
                        f"{saved_reports['comments']} Bericht(e) als Kommentar und {saved_reports['attachments']} Anhang/Anhänge gespeichert.",
                    )
            if rework:
                optional("Nachprüfung der Nachbesserung nicht gespeichert", save_recheck, bg_task, rework)
                if rework["info"].get("note"):
                    add_step("WARNING", "Überschneidung nach der Nachbesserung", rework["info"]["note"])
            bg_run.steps = list(steps)
            if stop_outcome:
                # NEEDS_REDESIGN → zurück in die Schärfung, ALREADY_DONE → zur Prüfung (Duplikat?).
                # Setzt Status WARNING und speichert in einem Schritt (kein kurzes SUCCESS dazwischen).
                apply_stop_outcome(bg_task, bg_run, stop_outcome[0], stop_outcome[1], output)
                return
            if post_process_val == "code_audit":
                # Urteil und Status in einem Schritt: Ein „Nicht prüfbar“ steht nie kurz auf SUCCESS.
                from apps.ai_assistant.code_audit import store_worker_result

                store_worker_result(bg_run, res, usable=usable)
            if is_implementation and bg_task is not None:
                # Braucht die KI eine Entscheidung, steht der Lauf auf „Wartet auf Antwort“ (Karte im Posteingang)
                optional("Rückfrage nicht angelegt", record_question, bg_task, bg_run, output, cli_val)
            bg_run.save()

        _save_claimed(run_id, claim, save_result)
    if post_process_val and bg_task is not None:
        post_res = {**res, "run_id": str(run_id)} if run_id and "run_id" not in res else res
        return lambda: POST_PROCESSORS[post_process_val](bg_task, post_res)
    if post_process_val and bg_run is not None and post_process_val in RUN_POST_PROCESSORS:
        return lambda: RUN_POST_PROCESSORS[post_process_val](bg_run, res)
    return None


def _process_failure(bg_run, exc: Exception) -> None:
    post_process_val = (bg_run.resume_context or {}).get("post_process")
    if post_process_val in RUN_POST_PROCESSORS:
        RUN_POST_PROCESSORS[post_process_val](bg_run, {"success": False, "error": str(exc)})
    else:
        from apps.ai_assistant.preview_feedback_ai import apply_feedback_suggestion_result

        apply_feedback_suggestion_result(bg_run, {"success": False, "error": str(exc)})


def _fail_run(run_id, cli_val, exc: Exception, *, claim: str = "") -> None:
    if worker_queue.is_storage_error(exc) and (
        claim or AgentExecutionRun.objects.filter(id=run_id).exclude(worker_job_id="").exists()
    ):
        # Der Job kann gelungen sein. Die Wiederaufnahme holt sein Ergebnis erneut ab.
        logging.getLogger(__name__).warning("Lauf %s nicht gespeichert (%s). Er bleibt offen.", run_id, type(exc).__name__)
        _release_claim(run_id, claim)
        return
    claim = claim or _claim_finish(run_id)
    if not claim:
        return
    logging.getLogger(__name__).error("[CLI %s] Hintergrund-Job %s fehlgeschlagen: %s", cli_val, run_id, exc)
    bg_run = AgentExecutionRun.objects.filter(id=run_id).first()
    if bg_run:
        if bg_run.status == "CANCELLED":
            return
        bg_run.status = "FAILED"
        bg_run.phase = ""
        bg_run.summary = str(exc)
        try:
            _save_claimed(run_id, claim, bg_run.save)
        except ClaimLost:
            return
        except Exception as error:
            if not worker_queue.is_storage_error(error):
                raise
            _release_claim(run_id, claim)
            return
        _process_failure(bg_run, exc)


def _sync_before_cli(run_id, task, repo, base, cli, service: TaskWorktreeService):
    """Der gemeinsame Warteschlangenlauf wird nur bei Bedarf zu einem CLI-Lauf."""
    if service.release_base_branch(task) not in ("", base):
        raise HttpError(409, "Der Zielbranch hat sich seit dem Einreihen geändert.")
    if not Task.objects.filter(pk=task.pk, forgejo_pr_merged=False).update(
        sync_ci_required=True, forgejo_pr_approval={}, updated_at=timezone.now(),
    ):
        raise HttpError(409, "Der Pull-Request wurde inzwischen gemergt.")
    result = service.sync_branch(task, repo, base)
    if not result.get("success") and worker_queue.defer_failed_preparation(
        AgentExecutionRun.objects.get(pk=run_id), result,
    ):
        return False
    if not AgentExecutionRun.objects.filter(id=run_id, status="PENDING").exists():
        return False
    if result.get("success") is True and result.get("head_sha"):
        detail = f"Git hat origin/{base} lokal eingearbeitet. Stand {result.get('head_sha', '')[:12]}."

        def store():
            worker_queue.bind_task(task, service.worker, run=AgentExecutionRun.objects.get(pk=run_id))
            _append_step(run_id, "COMPLETED", "Abgleich mit Git", detail, status="SUCCESS", phase="",
                         summary=detail, model_name="Git", worktree_has_changes=result.get("has_changes"))

        worker_queue.store_open_job(store)
        return False
    if result.get("conflict") is True or result.get("legacy") is True:
        reason = "Konflikt beim Git-Abgleich" if result.get("conflict") else "Älterer Worker"
        _append_step(run_id, "INFO", "Abgleich mit KI", f"{reason}. {result.get('message', '')}",
                     model_name=cli_model_name(cli))
        return True
    detail = result.get("message") or "Git-Abgleich konnte nicht bestätigt werden."
    _append_step(run_id, "ERROR", "Git-Abgleich fehlgeschlagen", detail, status="FAILED", phase="", summary=detail)
    return False


def _update_busy_run(run_id: UUID, busy: bool) -> bool:
    """Ein abgewiesener Start bleibt abbrechbar, bis der Worker erneut antwortet."""
    if busy and worker_queue.defer_busy(run_id):
        return False
    now = timezone.now()
    return bool(AgentExecutionRun.objects.filter(id=run_id, status="PENDING").update(
        phase="WARTET" if busy else "LAEUFT", started_at=None if busy else now, poll_heartbeat_at=now,
    ))


def _preparation_heartbeat(run_id, started_at, stop):
    """Auch während blockierender Worker-Aufrufe bis zur Übernahme durch die Job-Abfrage."""
    try:
        while not stop.wait(HEARTBEAT_SECONDS):
            try:
                updated = AgentExecutionRun.objects.filter(
                    pk=run_id, status="PENDING", started_at=started_at,
                ).update(poll_heartbeat_at=timezone.now())
            except DatabaseError:
                logging.getLogger(__name__).warning("Lebenszeichen der Startvorbereitung fehlgeschlagen.")
                connections.close_all()
                continue
            if not updated:
                break
    finally:
        connections.close_all()


@worker_queue.queue_transaction
def _mark_worker_started(run, sync_base):
    worker_queue.lock_queue()
    if run.task_id and hasattr(run, "queue_entry"):
        if run.queue_entry.state != WorkerQueueEntry.State.ASSIGNED or run.queue_entry.worker_id != run.worker_id:
            return
        bound = worker_for_worktree(run.task)
        if (bound and bound.pk != run.worker_id) or worker_queue.task_starting(run, bound=bool(bound)):
            WorkerQueueEntry.objects.filter(run=run).update(
                worker=bound, worker_bound=bool(bound), state=WorkerQueueEntry.State.WAITING,
            )
            AgentExecutionRun.objects.filter(pk=run.pk, started_at__isnull=True).update(worker=None)
            return
    reason = worker_start_block_reason(for_update=True)
    run.resume_context[START_TRACKED] = True
    if not AgentExecutionRun.objects.filter(
        pk=run.pk, status="PENDING", started_at__isnull=True,
    ).update(worker_id=run.worker_id, poll_heartbeat_at=timezone.now(), resume_context=run.resume_context):
        return
    if reason:
        _append_step(run.pk, "ERROR", "KI-Umsetzung nicht gestartet", reason,
                     status="FAILED", summary=reason, phase="")
        return
    from . import worker_bindings

    worker_bindings.invalidate(run.task_id)
    started_at = timezone.now()
    if run.resume_context.get("retry_busy"):
        AgentExecutionRun.objects.filter(pk=run.pk, status="PENDING").update(
            started_at=started_at, phase="LAEUFT", poll_heartbeat_at=started_at,
        )
    else:
        _append_step(
            run.pk, "STARTED", "Abgleich gestartet" if sync_base else "Umsetzung gestartet",
            "Platz in der Warteschlange erhalten.",
            started_at=started_at, phase="LAEUFT", poll_heartbeat_at=started_at,
        )
    return started_at


@worker_queue.queue_transaction
def _save_worker_context(run, ctx):
    if ctx["worktree_path"]:
        AgentExecutionRun.objects.filter(id=run.pk, status="PENDING").update(
            worker_id=run.worker_id, worktree_path=ctx["worktree_path"],
        )
    if "verification_context" in ctx:
        from .verify_runs import describe_context

        AgentExecutionRun.objects.filter(id=run.pk).update(resume_context=ctx)
        _append_step(run.pk, "INFO", "Effektiver Prüfkontext", describe_context(ctx["verification_context"]))


def uses_task_worktree(task, use_repo, use_worktree, repo) -> bool:
    """Erst alle Angaben zusammen öffnen den Worktree. Ohne Repo-Kontext oder Repo-Pfad bleibt die Option wirkungslos."""
    return bool(task is not None and use_repo and use_worktree and repo)


def is_implementation_run(task, *, use_repo, use_worktree, repo, post_process, read_only, sync_base) -> bool:
    """Setzt der Lauf den Task in seinem Repository um? Analysen und Abgleiche zählen nicht.

    Eine Prüfaufgabe läuft ohne Worktree, braucht aber ebenfalls das Repository.
    """
    from apps.ai_assistant.check_tasks import is_check_task

    if post_process or read_only or sync_base:
        return False
    return uses_task_worktree(task, use_repo, use_worktree or is_check_task(task), repo)


@maintenance.continues_run
def _run_worker_async(
    run_id,
    task_id_val,
    cli_val,
    prompt_val,
    timeout_val,
    auto_wake_val,
    use_repo_val,
    use_wt_val,
    cwd_val,
    repo_override_val,
    actor_val,
    post_process_val=None,
    read_only_refinement=False,
    require_existing_worktree=False,
    project_id=None,
    sync_base=None,
):
    close_old_connections()
    stop = threading.Event()
    heartbeat = None
    res = None
    try:
        run = AgentExecutionRun.objects.filter(id=run_id).first()
        if not run or run.status != "PENDING" or run.started_at:
            return
        bg_task = (
            Task.objects.select_related("project", "application").filter(id=task_id_val).first()
            if task_id_val
            else None
        )
        if task_id_val and post_process_val != "touch_surface" and not read_only_refinement:
            try:
                if bg_task is None:
                    raise HttpError(404, "Der Task wurde inzwischen gelöscht.")
                _ensure_task_ready_for_ai_implementation(bg_task)
            except HttpError as exc:
                _append_step(
                    run_id, "ERROR", "KI-Umsetzung nicht gestartet", str(exc),
                    code=exc.code if isinstance(exc, ReleaseRequiredError) else None,
                    status="FAILED", summary=str(exc), phase="",
                )
                return
        assigned = run.worker
        if assigned is None:
            assigned = worker_for_worktree(bg_task)
        worker = WorkerService(assigned)
        if run.worker_id is None and worker.worker_id is not None:
            run.worker_id = worker.worker_id
        started_at = _mark_worker_started(run, sync_base)
        if started_at is None:
            return
        agent = worker_selection.required_agent(cli_val)
        # Vor TW-887 angelegte Analysen tragen das Merkmal noch nicht.
        read_only = worker_selection.reads_only(run) or post_process_val == "touch_surface"
        worktrees = TaskWorktreeService(worker=run.worker, auto_wake=bool(auto_wake_val))
        heartbeat = threading.Thread(target=_preparation_heartbeat, args=(run_id, started_at, stop), daemon=True)
        heartbeat.start()
        if run.worker_id and hasattr(run, "queue_entry") and (
            run.queue_entry.worker_bound or (run.worker.reachable is False and not run.worker.capabilities)
        ):
            if not worker_queue.ready_for_start(run, worker):
                return
            auto_wake_val = False
            worktrees.auto_wake = False
        elif run.worker_id and hasattr(run, "queue_entry") and worker_queue.defer_unfit(
            # Ein Abgleich beginnt mit Git und braucht den Agenten erst danach.
            run, worker, agent="" if sync_base and not run.resume_context.get("sync_done") else agent,
            wake=bool(auto_wake_val),
        ):
            return
        configured_repo = repo_override_val
        if bg_task and use_repo_val:
            from apps.projects.models_applications import task_repo

            current_repo = task_repo(bg_task)[1]
            if use_wt_val and current_repo and repo_override_val and current_repo != repo_override_val:
                detail = "Das Ziel-Repository wurde seit dem Einreihen des KI-Laufs geändert. Bitte erneut starten."
                _append_step(run_id, "ERROR", "KI-Umsetzung nicht gestartet", detail,
                             status="FAILED", summary=detail, phase="")
                return
            if run.worker_id:
                configured_repo = current_repo
                repo_override_val = worktrees._raw_repo_path(bg_task, repo_override_val)
                cwd_val = repo_override_val
        if sync_base and not run.resume_context.get("sync_done"):
            if not _sync_before_cli(
                run_id, bg_task, repo_override_val, sync_base, cli_val,
                TaskWorktreeService(worker=run.worker, auto_wake=True),
            ):
                return
            # Auch die Worktree-Vorbereitung kann den Lauf wieder in die Warteschlange stellen.
            # Ein ungebundener Lauf kann noch wechseln und beginnt dort auch den Abgleich neu.
            run.resume_context["sync_done"] = True
            run.resume_context.pop("prepare_timeouts", None)
            queued = bool(run.worker_id) and hasattr(run, "queue_entry")
            if not queued or run.queue_entry.worker_bound:
                run.save(update_fields=["resume_context"])
            if queued and worker_queue.defer_unfit(run, worker, agent=agent, wake=True):
                return
            run.save(update_fields=["resume_context"])
        eff_cwd = cwd_val
        in_worktree = False
        worktree_info = {}
        verify_context = None
        if require_existing_worktree:
            status = (
                worktrees.get_worktree_status(
                    bg_task, repo_path_override=repo_override_val
                )
                if bg_task and repo_override_val else {}
            )
            if not (
                status.get("supported") and status.get("exists")
                and status.get("has_changes") and status.get("worktree_path")
            ):
                if worker_queue.defer_failed_preparation(run, status):
                    return
                detail = (
                    status.get("message")
                    if status.get("supported") is False and status.get("message")
                    else "Der bestehende Task-Worktree mit Änderungen ist nicht verfügbar."
                )
                _append_step(
                    run_id, "ERROR", "Abschlusslauf nicht gestartet", detail,
                    status="FAILED", summary=detail, phase="",
                )
                return
            eff_cwd = status["worktree_path"]
            worktree_info = status
            in_worktree = True
        elif uses_task_worktree(bg_task, use_repo_val, use_wt_val, repo_override_val):
            # Das Vorbereiten holt auch den neuen Stand des Zweigs. Eine Analyse lässt einen vorhandenen Worktree, wie er ist,
            # und bereitet nur vor, wenn keiner da ist. `keep_head` gilt, falls gerade jetzt ein anderer Vorgang ihn anlegt.
            prepared = worktrees.get_worktree_status(bg_task, repo_path_override=repo_override_val) if read_only else {}
            missing = prepared.get("exists") is False and (prepared.get("supported") or prepared.get("repo_missing"))
            if not read_only or (missing and not prepared.get("unclear")):
                prepared = worktrees.prepare_worktree(
                    bg_task, repo_path_override=repo_override_val, **({"keep_head": True} if read_only else {}),
                )
            ready = prepared.get("supported") and prepared.get("worktree_path") and not prepared.get("unclear")
            if ready and hasattr(run, "queue_entry") and run.queue_entry.restart_head:
                if (prepared.get("head_sha") != run.queue_entry.restart_head
                        or prepared.get("uncommitted_files") != [] or prepared.get("changed_files_available") is False):
                    detail = "Neubeginn gestoppt. Der Worktree entspricht nicht dem gepushten Stand."
                    _append_step(run_id, "ERROR", "Neubeginn gestoppt", detail,
                                 status="FAILED", summary=detail, phase="")
                    return
            if prepared.get("branch_diverged") or (run.worker_id and not ready):
                if prepared.get("repo_missing"):
                    _fail_missing_directory(run_id, prepared["message"])
                    return
                if worker_queue.defer_failed_preparation(run, prepared):
                    return
                detail = prepared.get("message") or "Der Worktree ist nicht verfügbar."
                _append_step(
                    run_id, "ERROR", "KI-Umsetzung nicht gestartet", detail,
                    status="FAILED", summary=detail, phase="",
                )
                return
            if ready:
                eff_cwd = prepared["worktree_path"]
                worktree_info = prepared
                in_worktree = True

        if bg_task and use_repo_val and use_wt_val:
            from apps.ai_assistant.verify_runs import (
                application_repo, add_verification_context, verification_context,
            )

            if application_repo(bg_task) and not in_worktree:
                detail = "Der Worktree der Zielanwendung ist nicht verfügbar. Bitte den Repo-Pfad prüfen."
                _append_step(run_id, "ERROR", "KI-Umsetzung nicht gestartet", detail,
                             status="FAILED", summary=detail, phase="")
                return
            if in_worktree:
                verify_context = verification_context(bg_task, worktree_info, repo=repo_override_val)
                prompt_val = add_verification_context(prompt_val, verify_context)

        from apps.ai_assistant.check_tasks import is_check_task

        ctx = {
            START_TRACKED: True,
            **({"read_only": True} if read_only else {}),
            "task_id": str(task_id_val) if task_id_val else None,
            "retry_busy": bool(run.resume_context.get("retry_busy")),
            "prompt_log_id": run.resume_context.get("prompt_log_id"),
            "cli": cli_val,
            "timeout_sec": int(timeout_val or 0),
            "post_process": post_process_val,
            "actor": actor_val or "",
            "repo_override": configured_repo,
            "implementation": has_freshness_check(prompt_val),
            # Umsetzung im Worktree: Der Lauf soll Dateien ändern.
            "write_run": bool(in_worktree and not read_only_refinement and not post_process_val),
            "implementation_run": is_implementation_run(
                bg_task, use_repo=use_repo_val, use_worktree=use_wt_val, repo=repo_override_val,
                post_process=post_process_val, read_only=read_only_refinement, sync_base=sync_base,
            ),
            "worktree_path": str(worktree_info.get("worktree_path") or "") if in_worktree else "",
            # Der Worker soll den neuesten Stand holen und muss ihn im Ergebnis nennen.
            "check_checkout": bool(use_repo_val and eff_cwd and is_check_task(bg_task)),
        }
        if run.resume_context.get("rework_of"):
            ctx["rework_of"] = run.resume_context["rework_of"]

        if run.worker_id and use_repo_val:
            ctx["repo_path"] = repo_override_val
            ctx["cwd"] = eff_cwd
        if sync_base:
            ctx["sync_done"] = True
        if verify_context is not None:
            ctx["verification_context"] = verify_context
        if ctx["worktree_path"] or verify_context is not None:
            _save_worker_context(run, ctx)
        run.resume_context = ctx

        def job_started(job_id: str, prompt_log_id) -> None:
            ctx["prompt_log_id"] = str(prompt_log_id) if prompt_log_id else None
            # Direkte Aufrufe ohne DB-Eintrag setzen started_at nach WORKER_BUSY neu.
            worker_queue.bind_task(bg_task, run.worker, run=run)
            AgentExecutionRun.objects.filter(id=run_id, status="PENDING", started_at__isnull=False).update(
                worker_job_id=job_id, resume_context=ctx, poll_heartbeat_at=timezone.now()
            )
            stop.set()

        project_context = {}
        if project_id and bg_task is None:
            from apps.projects.models import Project

            project_context["project"] = Project.objects.get(id=project_id)
        res = worker.execute_cli(
            cli=cli_val,
            prompt=prompt_val,
            timeout_sec=timeout_val,
            auto_wake=auto_wake_val,
            task=bg_task,
            cwd=eff_cwd,
            job_id=run_id.hex if hasattr(run_id, "hex") else str(run_id).replace("-", ""),
            execution_run=run,
            on_job_started=job_started,
            on_busy=lambda busy: _update_busy_run(run_id, busy),
            on_progress=_progress_reporter(run_id),
            read_only=read_only,
            **project_context,
        )
        if not res.get("busy"):
            _finish_worker_run(run_id, res, ctx)
    except Exception as exc:
        if res and res.get("unconfirmed") and hasattr(run, "queue_entry"):
            from . import worker_repair

            worker_repair.keep_open(run_id, res["error"], observation="poll")
        else:
            _fail_run(run_id, cli_val, exc)
    finally:
        stop.set()
        if heartbeat and heartbeat.is_alive():
            heartbeat.join()
        worker_queue.finish(run_id)
        close_old_connections()


@maintenance.continues_run
def _resume_run_async(run_id) -> None:
    """Nimmt einen Lauf wieder auf, dessen Abfrage ein Backend-Neustart unterbrochen hat."""
    close_old_connections()
    cli_val = ""
    queued = False
    data = None
    try:
        run = AgentExecutionRun.objects.filter(id=run_id).first()
        if not run or run.status != "PENDING" or not run.worker_job_id:
            return
        ctx = dict(run.resume_context or {})
        cli_val = ctx.get("cli") or ""
        started = run.started_at or run.created_at
        timeout_sec = int(ctx.get("timeout_sec") or 0) or implementation_timeout_seconds()
        ctx["timeout_sec"] = timeout_sec
        remaining = timeout_sec - int((timezone.now() - started).total_seconds())
        queued = hasattr(run, "queue_entry")
        if queued:
            from . import worker_repair

            data = worker_repair.probe_job(run, resume=True)
            if data is None:
                return
            if data.get("never_confirmed"):
                ctx["write_run"] = False  # Änderungen im Worktree lassen sich diesem Lauf nicht zuordnen.
        elif not any(step.get("type") == "RESUMED" for step in run.steps):
            _append_step(
                run_id, "RESUMED", "Lauf wieder aufgenommen",
                "Das Backend wurde neu gestartet; der Lauf auf dem Worker lief weiter.",
                poll_heartbeat_at=timezone.now(), phase="LAEUFT",
            )
        if data is None or data.get("state") == "RUNNING":
            worker = WorkerService(run.worker)
            report = _progress_reporter(run_id)
            if data:
                report(data)
            data = worker.wait_for_job(run.worker_job_id, max(0, remaining), on_progress=report)
        res = WorkerService.job_result(data, cli_val)
        if queued and res.get("unconfirmed") and res.get("cli_outcome") == "ZEITLIMIT":
            # Das lokale Wartefenster ändert den zuletzt bestätigten Zustand RUNNING nicht.
            AgentExecutionRun.objects.filter(pk=run_id, status="PENDING").update(poll_heartbeat_at=timezone.now())
            return
        if not res.get("unconfirmed") and not res["success"] and run.worker and run.task:
            from .worker_service import check_execution_directory, worker_repo_path

            repo = ctx.get("repo_path") or worker_repo_path(run.worker, run.task)
            cwd = ctx.get("cwd") or run.worktree_path or ctx.get("worktree_path") or ""
            check_execution_directory(run.worker, run.task, repo, cwd, res)
        if not res.get("unconfirmed"):
            try:
                complete_prompt_log(ctx.get("prompt_log_id"), res)
            except Exception:
                pass
        _finish_worker_run(run_id, res, ctx)
    except Exception as exc:
        if queued and (not data or data.get("state") != "DONE" or data.get("unconfirmed")):
            logging.getLogger(__name__).exception("Worker-Abfrage für Lauf %s fehlgeschlagen", run_id)
            worker_repair.keep_open(
                run_id, "Die Abfrage wurde unterbrochen. Der Platz bleibt belegt.",
                observation="poll", poll_heartbeat_at=timezone.now(),
            )
            return
        if data is None and isinstance(exc, WorkerConfigurationError):  # Der Job auf dem Worker läuft weiter.
            _finish_worker_run(run_id, {"unconfirmed": True, "error": str(exc)}, {})
            return
        _fail_run(run_id, cli_val, exc)
    finally:
        worker_queue.finish(run_id)
        close_old_connections()


def note_untracked_start(run) -> None:
    """Verwaiste Starts älterer Versionen: Dort kann der Auftrag ohne gespeicherte Job-ID hinausgegangen sein.

    Die Job-ID war auch dort die Lauf-ID, bei Prüfläufen deren eigene. Der Worker klärt damit, ob der Job läuft.
    """
    if run.worker_job_id or run.resume_context.get(START_TRACKED) or not hasattr(run, "queue_entry"):
        return
    since = run.poll_heartbeat_at or run.started_at
    context = {**run.resume_context, START_OPEN_SINCE: since.isoformat()}
    verify = getattr(run, "verify_run", None)
    if verify:
        context["timeout_sec"] = verify.timeout_sec
    elif run.queue_entry.start_parameters_enc is None:  # Konzeptlauf: ohne Startangaben und mit eigenem Zeitlimit
        context.setdefault("timeout_sec", worker_queue.CONCEPT_TIMEOUT_SECONDS)
    else:
        context.update(worker_queue.recover_context(run))
    AgentExecutionRun.objects.filter(
        pk=run.pk, status="PENDING", started_at=run.started_at, worker_job_id="",
        poll_heartbeat_at=run.poll_heartbeat_at,
    ).update(
        worker_job_id=verify.job_id if verify else run.pk.hex, resume_context=context,
    )


def _note_untracked_starts(cutoff) -> None:
    started = AgentExecutionRun.objects.filter(
        status="PENDING", started_at__isnull=False, queue_entry__isnull=False, worker_job_id="",
    ).filter(Q(poll_heartbeat_at__lt=cutoff) | Q(poll_heartbeat_at__isnull=True, started_at__lt=cutoff))
    for run in started.select_related("queue_entry", "verify_run"):
        note_untracked_start(run)


def resume_orphaned_job_runs() -> int:
    """Startet die Abfrage für laufende Worker-Jobs neu, die niemand mehr abfragt (nach Backend-Neustart)."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=RESUME_AFTER_SECONDS)
    _note_untracked_starts(cutoff)
    candidates = (
        AgentExecutionRun.objects.filter(status="PENDING")
        .filter(Q(started_at__isnull=False) | Q(queue_entry__isnull=False))
        .exclude(worker_job_id="").filter(verify_run__isnull=True)
        .filter(Q(poll_heartbeat_at__isnull=True) | Q(poll_heartbeat_at__lt=cutoff))
        .exclude(_finishing(now))
        .values_list("id", "poll_heartbeat_at")
    )
    resumed = 0
    for run_id, heartbeat in list(candidates):
        # Nur ein Prozess übernimmt: Das Lebenszeichen wird nur gesetzt, wenn es noch das alte ist.
        # Die Phase löst einen abgelaufenen Anspruch auf den Abschluss, siehe _finishing.
        claimed = AgentExecutionRun.objects.filter(id=run_id, status="PENDING", poll_heartbeat_at=heartbeat).update(
            poll_heartbeat_at=now, phase="LAEUFT",
        )
        if claimed:
            run_in_background(_resume_run_async, run_id)
            resumed += 1
    return resumed


def _post_touch_surface(task, res) -> None:
    from apps.tasks.overlap import store_analysis_result

    store_analysis_result(task, res, run_id=res.get("run_id"))


def _post_servicedesk_ticket(task, res) -> None:
    from apps.servicedesk.router import apply_ticket_analysis_result

    apply_ticket_analysis_result(task, res)


def _post_preview_feedback_suggestion(run, res) -> None:
    from apps.ai_assistant.preview_feedback_ai import apply_feedback_suggestion_result

    apply_feedback_suggestion_result(run, res)


def _post_dummy_approval_summary(run, res) -> None:
    from apps.ai_assistant.dummy_summary import apply_approval_summary_result

    apply_approval_summary_result(run, res)


def _post_design_mockup_generate(run, res) -> None:
    from apps.ai_assistant.design_mockups import apply_mockup_generation_result

    apply_mockup_generation_result(run, res)


# Nachbearbeitung abgeschlossener Läufe (Name -> Funktion(task, cli_result))
POST_PROCESSORS = {"touch_surface": _post_touch_surface, "servicedesk_ticket": _post_servicedesk_ticket}
# Nachbearbeitung für Läufe ohne Task (Name -> Funktion(run, cli_result))
RUN_POST_PROCESSORS = {
    "preview_feedback_suggestion": _post_preview_feedback_suggestion,
    "dummy_approval_summary": _post_dummy_approval_summary,
    "design_mockup_generate": _post_design_mockup_generate,
}


def run_in_background(fn, *args, **kwargs) -> None:
    """Startet fn als Daemon-Thread (in Tests gepatcht) – innerhalb einer Transaktion erst nach deren Commit.

    Sonst liest der Thread den gerade angelegten Lauf nicht (oder scheitert an der SQLite-Sperre),
    weil die Transaktion des Aufrufers noch offen ist. Wird sie zurückgerollt, startet nichts.
    """
    from django.db import transaction

    transaction.on_commit(lambda: threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True).start())


@worker_queue.queue_transaction
def start_background_cli_run(
    *,
    task,
    cli: str,
    prompt: str,
    timeout_sec: int,
    auto_wake: bool,
    use_repo_context: bool,
    use_isolated_worktree: bool,
    cwd,
    repo_override,
    actor: str,
    skill: str = "none",
    title: Optional[str] = None,
    post_process: Optional[str] = None,
    read_only_refinement: bool = False,
    require_existing_worktree: bool = False,
    project_id=None,
    include_comments: bool = False,
    sync_base: Optional[str] = None,
    read_only: bool = False,
) -> AgentExecutionRun:
    """Legt einen PENDING-Lauf an und reiht ihn in die Warteschlange der KI-Umsetzungen ein.

    `read_only`: Der Worker lässt keine Änderung zu. Das Merkmal steht am Lauf und gilt auch nach Warten und Neustart.
    """
    from apps.ai_assistant.worker_service import CLI_WORKER_DISABLED_MESSAGE, is_cli_worker_enabled
    from apps.ai_assistant.prompt_data import protect_external_task_prompt

    prompt = protect_external_task_prompt(task, prompt)
    if not is_cli_worker_enabled():
        raise HttpError(403, CLI_WORKER_DISABLED_MESSAGE)
    worker_queue.lock_queue()
    if reason := worker_start_block_reason(for_update=True):
        raise HttpError(423, reason)
    waiting = AgentExecutionRun.objects.filter(status="PENDING").count()
    run_title = title or (f"Worker-CLI ({cli}): {task.title[:100]}" if task else f"Worker-CLI ({cli})")
    from apps.ai_assistant.automation import rework_reference
    from apps.ai_assistant.check_tasks import is_check_task

    implementation = is_implementation_run(
        task, use_repo=use_repo_context, use_worktree=use_isolated_worktree, repo=repo_override,
        post_process=post_process, read_only=read_only_refinement, sync_base=sync_base,
    )
    rework_of = rework_reference(task) if implementation else {}
    checkout_label = (
        "Checkout: lesend (Zielbranch)"
        if is_check_task(task) and use_repo_context
        else f"Worktree: {'ja' if use_isolated_worktree else 'nein'}"
    )
    run = AgentExecutionRun.objects.create(
        task=task,
        ui_phase=(getattr(task, "ui_phase", "") or "") if task else "",
        title=run_title,
        model_name=cli_model_name(cli),
        skill_used=skill or "none",
        status="PENDING",
        phase="WARTET",
        triggered_by=actor,
        include_comments=include_comments,
        resume_context={
            "timeout_sec": int(timeout_sec or 0),
            "implementation_run": implementation,
            **({"rework_of": rework_of} if rework_of else {}),
            **({"read_only": True} if read_only else {}),
        },
        summary="Wartet in der Warteschlange auf einen passenden Worker…",
        steps=[
            {
                "step_index": 1,
                "type": "QUEUED",
                "title": "In Warteschlange",
                "detail": (f"Git, bei Bedarf KI ({cli}), " if sync_base else f"CLI: {cli}, ") + f"{checkout_label}, "
                f"Kommentare: {'ja' if include_comments else 'nein'}"
                + (f", vor diesem Lauf warten {waiting}" if waiting else ""),
                "timestamp": timezone.now().isoformat(),
            }
        ],
    )
    entry = worker_queue.enqueue(
        run, project_id=project_id or (task.project_id if task else None), cli=cli,
        args=(task.id if task else None, cli, prompt, timeout_sec, auto_wake, use_repo_context,
              use_isolated_worktree, cwd, repo_override, actor, post_process, read_only_refinement),
        kwargs={
            "require_existing_worktree": require_existing_worktree,
            **({"sync_base": sync_base} if sync_base else {}),
            **({"project_id": project_id} if project_id else {}),
        },
    )
    entry.refresh_from_db(fields=["state", "worker"])
    if entry.state == entry.State.ASSIGNED:
        run.worker_id = entry.worker_id
        run.summary = worker_queue.ASSIGNED_SUMMARY
        run.steps[0]["title"] = "Worker gestartet"
        run.save(update_fields=["summary", "steps"])
    else:
        run.refresh_from_db(fields=["summary"])
    return run


# Ohne eigenen Wert wären das die Standardwerte des Schemas, also erfundene Angaben.
UNKNOWN_STATUS = dict.fromkeys((
    "cpu_temp_c", "idle_minutes", "idle_threshold_minutes", "agy_installed", "claude_installed",
    "claude_authenticated", "gemini_installed", "gemini_authenticated", "codex_installed", "opencode_installed",
))


def _header_status(worker: WorkerService) -> dict:
    status = worker.display_status()
    return {**UNKNOWN_STATUS, **status} if worker.always_on is True else status


@router.get("/worker/status", response=WorkerStatusOut)
def get_worker_status(request, worker_id: int | None = None):
    """Prüft den Wach-/Schlafstatus (ACPI S3), Temperatur und CLI-Login des Workers."""
    from apps.system_settings.models import SystemSettings

    worker = get_object_or_404(Worker, pk=worker_id) if worker_id is not None else None
    try:
        return _header_status(WorkerService(worker))
    except ValidationError as exc:
        return {
            "is_awake": False, "agent_reachable": False, "host_reachable": False,
            "host": "", "mac": "", "disconnected": SystemSettings.worker_is_disconnected(),
            "always_on": bool(getattr(worker or Worker.objects.first(), "always_on", False)),
            "operating_state": getattr(worker or Worker.objects.first(), "operating_state", "ACTIVE"),
            "status_detail": "Worker nicht erreichbar. " + " ".join(exc.messages),
        }


@router.get("/worker/quota", response=List[WorkerQuotaOut])
def get_worker_quota(request, profile_id: str = "", purpose: str = "IMPLEMENTATION"):
    """Zuletzt gemeldetes Kontingent zum Profil (leer = Route des Zwecks), je Worker. Fragt keinen Worker."""
    cli = WorkerService.resolve_cli_profile(profile_id or "default", purpose)[1]
    if not cli:
        return []
    return [{**row, "worker_name": worker.name} for worker in Worker.objects.all() for row in worker_quota.rows(worker, cli)]


@router.get("/worker/adapters", response=List[WorkerAdapterOut])
def get_worker_adapters(request):
    """TW-571: CLI-Adapter für Worker-Profile (einzige Liste: config/cli_adapters.py)."""
    return adapter_options()


@router.get("/worker/models", response=WorkerModelsOut)
def get_worker_models(request, cli: str, refresh: bool = False, worker_id: int | None = None):
    """Modelle, die eine CLI auf dem Worker anbietet (für die Modellwahl je Worker-Profil)."""
    worker = get_object_or_404(Worker, pk=worker_id) if worker_id is not None else None
    if worker is None:
        try:
            worker = worker_queue.worker_for_new_run(cli=cli)
        except worker_selection.WorkerClosed:
            pass  # Ein geleerter Worker nennt seine Modelle weiter, ein ausgeschalteter den Grund.
    try:
        return WorkerService(worker).list_models(cli, refresh=refresh)
    except WorkerConfigurationError as exc:
        return {"cli": cli, "models": [], "default": "", "supported": False, "error": str(exc)}


PROFILE_TEST_PROMPT = "Antworte nur mit dem Wort ok."


@router.post("/worker/profiles/{profile_id}/test", response=WorkerProfileTestOut)
@allow_roles(ROLE_ADMIN, message="Worker-Profile testen erfordert die Rolle ADMIN.")
def test_worker_profile(request, profile_id: str):
    """Startet einen Mini-Lauf mit dem gespeicherten Profil. Der Lauf zeigt das tatsächlich verwendete Modell."""
    from apps.ai_assistant.worker_service import CLI_WORKER_DISABLED_MESSAGE, is_cli_worker_enabled

    if not is_cli_worker_enabled():
        raise HttpError(403, CLI_WORKER_DISABLED_MESSAGE)
    worker = WorkerService()
    profile, adapter, error = worker.resolve_cli_profile(profile_id, "CUSTOM")
    if error or not profile or str(profile.get("id")) != profile_id:
        return {"success": False, "error": error or "Profil nicht gefunden. Bitte die Einstellungen zuerst speichern."}
    if worker_access.enforced():
        workers = list(Worker.objects.all())
        if workers and all(item.access_refusal for item in workers):
            # Vor der Absage den aktuellen Stand lesen, ohne zu wecken (TW-820).
            for item in workers:
                try:
                    WorkerService(item).get_status()
                except ValidationError:
                    pass
            workers = list(Worker.objects.all())
            if all(item.access_refusal for item in workers):
                return {"success": False, "error": workers[0].access_refusal}
    run = start_background_cli_run(
        task=None,
        cli=profile_id,
        prompt=PROFILE_TEST_PROMPT,
        timeout_sec=180,
        auto_wake=True,
        use_repo_context=False,
        use_isolated_worktree=False,
        cwd=None,
        repo_override=None,
        actor=actor_name(request),
        title=f"Profil testen: {profile.get('name') or profile_id}"[:255],
    )
    return {"success": True, "run_id": run.id}


def _refuse_always_on(worker: WorkerService) -> None:
    if worker.is_off is True:
        raise HttpError(409, f"Der Worker {worker.worker.closed_note()}.")
    if worker.always_on:
        raise HttpError(
            409, f"Der Worker „{worker.worker.name}“ läuft dauerhaft und lässt sich nicht schlafen legen oder wecken.",
        )


@router.post("/worker/wake", response=WorkerActionOut)
@allow_roles(ROLES_ALL_WRITE)
def wake_worker(request, wait_for_online: bool = True):
    """Weckt den Worker per Wake-on-LAN (Magic Packet) auf – ideal vom Smartphone aus."""
    from apps.ai_assistant.worker_service import WOL_DISABLED_MESSAGE, is_wol_enabled

    if not is_wol_enabled():
        raise HttpError(403, WOL_DISABLED_MESSAGE)
    worker = WorkerService()
    _refuse_always_on(worker)
    return worker.wake(wait_for_online=wait_for_online)


@router.post("/worker/sleep", response=WorkerActionOut)
@allow_roles(ROLES_OPS_PO_ARCH_ADMIN)
def sleep_worker(request):
    """Versetzt den Worker sofort in den ACPI S3 Deep Sleep."""
    from apps.ai_assistant.worker_service import CLI_WORKER_DISABLED_MESSAGE, is_cli_worker_enabled

    if not is_cli_worker_enabled():
        raise HttpError(403, CLI_WORKER_DISABLED_MESSAGE)
    worker = WorkerService()
    if worker.is_off is True:
        _refuse_always_on(worker)
    if not worker.always_on:
        return worker.sleep()
    if not worker_selection.can_put_other_worker_to_sleep():
        _refuse_always_on(worker)
    # Die Kopfzeile zeigt den ersten Worker, nicht den schlafen gelegten.
    return {**worker.sleep(), "status": _header_status(WorkerService(worker.worker))}


def _ensure_task_ready_for_ai_implementation(task: Task, *, read_only_refinement: bool = False) -> None:
    """Prüft die Freigabe zur schreibenden KI-Umsetzung."""
    if read_only_refinement:
        return
    ensure_implementation_release(task.release_id)
    if task.status == "IN_PROGRESS":
        return
    label = dict(Task.STATUS_CHOICES).get(task.status, task.status)
    raise HttpError(
        409,
        f"KI-Umsetzung erst im Status „In Bearbeitung“ möglich (aktuell: {label}). "
        "Bitte den Task auf „In Bearbeitung“ setzen.",
    )


def enrich_task_prompt(
    task: Optional[Task], prompt: str, skill: str, *, in_worktree: bool, include_comments: bool = False,
) -> str:
    """Ergänzt einen Auftrag um alles, was jeder KI-Lauf zu einem Task braucht.

    Skill-Anweisung, Kommentare (nur mit `include_comments`, TW-513), Ergebnisse der Vorgänger und Ziel-Struktur; für Läufe im Worktree
    zusätzlich die Prüfung auf veraltete Beschreibungen und die Regel für Folgetasks.
    """
    from apps.ai_assistant.check_tasks import add_check_instruction, is_check_task

    from apps.ai_assistant.prompt_data import protect_external_task_prompt

    effective_prompt = protect_external_task_prompt(task, prompt)
    effective_skill = skill
    if (
        task is not None
        and getattr(task, "ui_phase", None) == Task.UiPhase.UMSETZUNG
        and effective_skill in ("dummy-web", "dummy-apex", "dummy-device-sim")
    ):
        from apps.ai_assistant.skills_registry import get_default_implementation_skill_id

        effective_skill = get_default_implementation_skill_id()
    if effective_skill and effective_skill in SUPERPOWERS_SKILLS:
        skill_meta = SUPERPOWERS_SKILLS[effective_skill]
        if skill_meta["instruction"] not in effective_prompt:
            effective_prompt = f"{skill_meta['instruction']}\n\n{effective_prompt}"
    if task is not None and include_comments:
        # TW-513: Kommentare nur, wenn der PO sie beim Start ausdrücklich mitgibt (als Fremddaten)
        from apps.ai_assistant.task_comments import add_task_comments

        effective_prompt = add_task_comments(effective_prompt, task)
    if task is not None:
        # Worauf der Task aufbaut: Ergebnisse der erledigten Tasks, auf die er gewartet hat
        from apps.ai_assistant.blocker_context import add_blocker_results

        effective_prompt = add_blocker_results(effective_prompt, task)
        # Wo der Code hingehört: Ziel-Struktur des Konzepts, aus dem der Task stammt
        from apps.ai_assistant.target_structure import add_target_structure

        effective_prompt = add_target_structure(effective_prompt, task)
        # Design Guide & freigegebene Umsetzungsvorlage am festen Commit (nur lesend)
        from apps.ai_assistant.design_template_context import add_design_template_context

        effective_prompt = add_design_template_context(effective_prompt, task)
        # Klick-Dummy-Phase (DUMMY-Regeln & -Skill oder UMSETZUNG mit Dummy-PR, AK und Bereinigung)
        from apps.ai_assistant.dummy_context import add_dummy_phase_context

        effective_prompt = add_dummy_phase_context(effective_prompt, task)
        if is_check_task(task):
            effective_prompt = add_check_instruction(effective_prompt)
            # Prüfaufgaben bekommen den Stand vom Pi als Tatsachen dazu (lesende Diagnose, falls eingerichtet)
            from apps.ai_assistant.pi_diagnose import add_pi_diagnostics

            effective_prompt = add_pi_diagnostics(effective_prompt)
    if task is not None and in_worktree:
        from apps.ai_assistant.automation import KIKOKON_BACKEND_TESTS
        from apps.ai_assistant.verify_runs import application_repo
        from apps.projects.test_scopes import build_test_scopes_prompt, has_test_scopes

        project = getattr(task, "project", None)
        own_repo = application_repo(task)
        if project and not own_repo and not is_check_task(task) and has_test_scopes(project.test_scopes):
            scope_rule = build_test_scopes_prompt(project.test_scopes)
            if "Prüfbereiche nach geänderten Pfaden" not in effective_prompt:
                effective_prompt = f"{effective_prompt}\n\n{scope_rule}"
        elif project and getattr(project, "is_self", False) and not own_repo:
            if KIKOKON_BACKEND_TESTS not in effective_prompt:
                effective_prompt = f"{effective_prompt}\n\n{KIKOKON_BACKEND_TESTS}"
        # Beschreibung kann älter sein als der Code auf main → Widersprüche melden statt raten
        effective_prompt = add_freshness_check(effective_prompt)
        # Erkenntnisse außerhalb des Auftrags → Folgetasks statt stiller Zusatzänderungen
        effective_prompt = add_followup_instruction(effective_prompt, task=task)
        # Entscheidungen, die der Mensch treffen muss → Rückfrage im Posteingang statt Raten
        from apps.ai_assistant.questions import add_question_instruction

        effective_prompt = add_question_instruction(effective_prompt)
    return effective_prompt


@router.post("/worker/execute", response=WorkerExecuteOut)
@allow_roles(ROLES_ALL_WRITE)
def execute_worker_cli(request, payload: WorkerExecuteIn):
    """Führt Google Antigravity CLI oder Claude Code CLI auf dem Worker aus (inkl. Auto-Wake & isoliertem Worktree)."""
    from apps.ai_assistant.worker_service import CLI_WORKER_DISABLED_MESSAGE, is_cli_worker_enabled
    from apps.projects.models import Project

    if not is_cli_worker_enabled():
        raise HttpError(403, CLI_WORKER_DISABLED_MESSAGE)
    if reason := worker_start_block_reason():
        raise HttpError(423, reason)

    task = None
    if payload.task_id:
        task = get_object_or_404(Task.objects.select_related("project"), id=payload.task_id)

    project = task.project if task is not None else (
        get_object_or_404(Project, id=payload.project_id) if payload.project_id else None
    )
    cwd = None
    allowed_repo = ""
    if payload.use_repo_context:
        if task is not None:
            from apps.ai_assistant.verify_runs import application_repo
            from apps.projects.models_applications import task_repo

            allowed_repo = task_repo(task)[1]
            if payload.use_isolated_worktree or application_repo(task) or not payload.cwd:
                cwd = allowed_repo or None
            else:
                cwd = payload.cwd.strip()
        else:
            allowed_repo = (project.repo_path or "").strip() if project else ""
            cwd = payload.cwd.strip() if payload.cwd else allowed_repo or None
    repo_override = cwd

    effective_skill = (payload.agent_skill or "").strip() if payload.agent_skill is not None else ""
    read_only_refinement = False
    from apps.ai_assistant.check_tasks import is_check_task

    check_run = is_check_task(task)
    if check_run:
        # Prüfaufgabe: immer lesend, nie im Worktree – egal, was der Aufrufer schickt
        payload.use_isolated_worktree = False
    if task is not None:
        if payload.agent_skill is None:
            effective_skill = task.required_skill or "none"
        read_only_refinement = (
            payload.allow_refinement_skill
            and is_refinement_skill(effective_skill)
            and not payload.use_isolated_worktree
            and not is_task_worktree(cwd or "")
        )
        _ensure_task_ready_for_ai_implementation(task, read_only_refinement=read_only_refinement)
        if payload.agent_skill is not None:
            valid_skills = set(SUPERPOWERS_SKILLS.keys()) | {"none"}
            if effective_skill in valid_skills and task.required_skill != effective_skill:
                task.required_skill = effective_skill
                task.save(update_fields=["required_skill", "updated_at"])
        if is_refinement_skill(effective_skill) and not payload.allow_refinement_skill and not check_run:
            skill_name = SUPERPOWERS_SKILLS.get(effective_skill, {}).get("name", effective_skill)
            default_skill = get_default_implementation_skill_id()
            default_name = SUPERPOWERS_SKILLS.get(default_skill, {}).get("name", default_skill)
            return {
                "success": False,
                "cli": payload.cli,
                "model": cli_model_name(payload.cli),
                "output": "",
                "duration_ms": 0,
                "effective_skill": effective_skill,
                "skill_guard_warning": (
                    f"Skill-Schutz: '{skill_name}' ist ein Schärfungs-/Planungs-Skill. "
                    f"Bitte für die Umsetzung auf '{default_name}' wechseln oder explizit bestätigen."
                ),
                "error": (
                    f"Skill-Schutz: '{skill_name}' ist ein Schärfungs-/Planungs-Skill "
                    f"und erfordert für die Umsetzung entweder einen Umsetzungs-Skill (z. B. '{default_name}') "
                    f"oder allow_refinement_skill=true."
                ),
            }

    if cwd and cwd != allowed_repo:
        raise HttpError(403, "Arbeitsverzeichnis gehört nicht zum erlaubten Repository.")

    effective_prompt = enrich_task_prompt(
        task,
        payload.prompt,
        effective_skill,
        in_worktree=bool(payload.use_repo_context and payload.use_isolated_worktree),
        include_comments=payload.include_comments,
    )

    actor = actor_name(request)

    reconcile_stale_pending_runs()

    if task is not None and AgentExecutionRun.objects.filter(
        task=task,
        status="PENDING",
    ).exists():
        return {
            "success": False,
            "cli": payload.cli,
            "model": cli_model_name(payload.cli),
            "output": "",
            "duration_ms": 0,
            "error": "Für diesen Task läuft bereits eine KI-Umsetzung im Hintergrund.",
            "effective_skill": effective_skill or None,
        }

    effective_timeout_sec = _effective_worker_timeout_sec(
        payload.timeout_sec,
        read_only_refinement=read_only_refinement,
    )

    if payload.async_mode:
        run = start_background_cli_run(
            task=task,
            cli=payload.cli,
            prompt=effective_prompt,
            timeout_sec=effective_timeout_sec,
            auto_wake=payload.auto_wake,
            use_repo_context=payload.use_repo_context,
            use_isolated_worktree=payload.use_isolated_worktree,
            cwd=cwd,
            repo_override=repo_override,
            actor=actor,
            skill=effective_skill or "none",
            read_only_refinement=read_only_refinement,
            include_comments=payload.include_comments,
            **({"project_id": project.pk} if project is not None and task is None else {}),
        )
        return {
            "success": True,
            "cli": payload.cli,
            "model": cli_model_name(payload.cli),
            "output": "",
            "duration_ms": 0,
            "run_id": run.id,
            "status": "PENDING",
            "effective_skill": effective_skill or None,
        }

    bound = worker_for_worktree(task)
    if bound is not None and not bound.accepts_run(bound=True):
        raise HttpError(409, f"Der gebundene Worker {bound.closed_note()}.")
    required = worker_selection.required_for(worker_selection.required_capability(payload.cli, task), task)
    tried = set()
    while True:
        try:
            worker = WorkerService(bound or worker_queue.worker_for_new_run(
                project, start=True, ai=True, cli=payload.cli, task=task,
            ))
        except worker_selection.WorkerClosed as exc:
            raise HttpError(409, str(exc)) from exc
        reason, movable = worker_selection.check_before_preparation(
            worker, agent=worker_selection.required_agent(payload.cli), required=required,
            wake=payload.auto_wake, bound=bound is not None,
        )
        if not reason:
            break
        if bound is not None or not movable or worker.worker_id in tried:
            raise HttpError(409, reason)
        tried.add(worker.worker_id)  # Die Auswahl kennt den neuen Stand jetzt und nimmt den nächsten Worker.
    if payload.use_repo_context and worker.worker_id and (task or project):
        from .worker_service import WorkerRepoError, worker_repo_path

        try:
            cwd = repo_override = worker_repo_path(worker.worker, task, project=project)
        except WorkerRepoError as exc:
            raise HttpError(400, str(exc)) from exc
    wt_service = TaskWorktreeService(worker=worker.worker)
    worktree_info = None
    if payload.use_repo_context and payload.use_isolated_worktree and task and repo_override:
        prepared = wt_service.prepare_worktree(task, repo_path_override=repo_override)
        if worker.worker_id and not (prepared.get("supported") and prepared.get("worktree_path")):
            raise HttpError(409, prepared.get("message") or "Der Worktree ist nicht verfügbar.")
        if prepared.get("supported") and prepared.get("worktree_path"):
            cwd = prepared["worktree_path"]
        worktree_info = prepared

    if task is not None and payload.use_repo_context and payload.use_isolated_worktree:
        from apps.ai_assistant.verify_runs import application_repo, add_verification_context, verification_context

        if application_repo(task) and not (worktree_info and worktree_info.get("supported") and worktree_info.get("worktree_path")):
            raise HttpError(409, "Der Worktree der Zielanwendung ist nicht verfügbar. Bitte den Repo-Pfad prüfen.")
        effective_prompt = add_verification_context(
            effective_prompt, verification_context(task, worktree_info, repo=repo_override)
        )

    result = worker.execute_cli(
        cli=payload.cli,
        prompt=effective_prompt,
        timeout_sec=effective_timeout_sec,
        auto_wake=payload.auto_wake,
        task=task,
        cwd=cwd,
        **({"project": project} if project is not None and task is None else {}),
    )
    actor = actor_name(request)
    if actor and task is not None:
        latest_log = PromptLog.objects.filter(task=task, triggered_by="").order_by("-created_at").first()
        if latest_log:
            latest_log.triggered_by = actor
            latest_log.save(update_fields=["triggered_by"])
    if result.get("busy"):
        return {"success": False, "status": "BUSY", "cli": payload.cli, "model": "", "output": "", "duration_ms": 0}
    if not result.get("success"):
        task_ref = (
            f"TW-{task.task_number}"
            if task and getattr(task, "task_number", None)
            else str(payload.task_id or "-")
        )
        logging.getLogger(__name__).error(
            "[CLI %s] Task=%s Fehler: %s",
            payload.cli,
            task_ref,
            result.get("error") or result.get("output") or "Unbekannter CLI-Fehler",
        )
    result["effective_skill"] = effective_skill or None

    if payload.use_repo_context and payload.use_isolated_worktree and task and repo_override:
        worktree_info = wt_service.get_worktree_status(task, repo_path_override=repo_override)
    if worktree_info is not None:
        result["worktree"] = worktree_info
    return result


@router.get("/worker/worktree/{task_id}", response=WorktreeStatusOut)
def get_task_worktree_status(request, task_id: UUID):
    """Liefert Status und Diff des geschützten Git-Worktrees für diesen Task."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    try:
        outage = WorkerService(worker_for_worktree(task)).polled_outage()
    except WorkerConfigurationError as exc:
        outage = str(exc)
    if outage:
        return {"supported": False, "exists": False, "message": outage}
    return TaskWorktreeService().get_worktree_status(task)


@router.post("/worker/worktree/{task_id}/approve", response=WorktreeActionOut)
@allow_roles(ROLES_ALL_WRITE)
def approve_task_worktree(request, task_id: UUID, payload: Optional[WorktreeApproveIn] = None):
    """Freigeben: Task-Zweig pushen und Pull-Request auf Forgejo anlegen (kein Direkt-Merge nach main).

    Erfolg nur, wenn Push UND Pull-Request geklappt haben (fail-closed).
    """
    task = get_object_or_404(Task.objects.select_related("project", "release"), id=task_id)
    if payload is None:
        payload = WorktreeApproveIn()
    return publish_task_worktree(task, payload.commit_message, payload.build_check)


@maintenance.guarded("Freigabe eines Tasks")
@serialize_pr_operations
def publish_task_worktree(
    task: Task, commit_message: Optional[str] = None, build_check: str = "", merge_remote: bool = False,
) -> Dict[str, Any]:
    """Pusht den Task-Zweig und legt den Pull-Request an (auch für den Automatiklauf)."""
    from apps.tasks.pr_approval import mark_task_approved
    from apps.projects.services_release_merge import task_merge_release

    phase_and_round = task.ui_phase, task.dummy_round_started_at
    task.refresh_from_db()
    if phase_and_round != (task.ui_phase, task.dummy_round_started_at):
        raise HttpError(409, "Die Klick-Dummy-Phase oder Runde des Tasks hat sich inzwischen geändert.")
    if task.is_paused or (task.project and getattr(task.project, "is_paused", False)):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    if task.forgejo_pr_merged:
        raise HttpError(409, "Der Pull-Request des Tasks wurde bereits gemergt.")
    if error := git_server_config().blocking_error:
        # Vor dem Push prüfen, sonst läge der Zweig ohne Pull-Request auf dem Server.
        return {"success": False, "pushed": False, "message": error}
    ensure_worktree_idle(task)
    service = TaskWorktreeService(auto_wake=True)
    pub = service.publish_branch(task, commit_message=commit_message, build_check=build_check, merge_remote=merge_remote)
    if pub.get("build_check"):
        return {"success": False, "pushed": False, "build_check": pub["build_check"], "message": pub["message"]}
    if not pub.get("success"):
        failed = {"success": False, "pushed": False, "message": pub.get("message") or "Push des Task-Zweigs fehlgeschlagen."}
        if isinstance(pub.get("secret_scan"), dict):  # TW-514: Fund des Vorab-Secret-Scans (Werte maskiert)
            failed["secret_scan"] = pub["secret_scan"]
        if isinstance(pub.get("public_scan"), dict):  # TW-590: Fund des Vorab-Export-Scans (nur Datei und Zeile)
            failed["public_scan"] = pub["public_scan"]
        if pub.get("branch_diverged"):  # TW-515 / TW-591: Forgejo-Branch hat Commits, die im Worktree fehlen
            failed["branch_diverged"] = True
            failed["remote_only_commits"] = list(pub.get("remote_only_commits") or [])[:20]
            failed["remote_only_files"] = list(pub.get("remote_only_files") or [])[:30]
        return failed
    branch = pub.get("branch") or service._branch_name(task)
    base = pub.get("base_branch") or "main"
    try:
        release = task_merge_release(task)
        if release and base != (release.target_branch or "main"):
            raise GitServerError("Der Worker hat den Zielbranch des Releases nicht bestätigt.")
        pr = git_server().publish_pull(task, branch, base, pub.get("head_sha") or "")
    except GitServerError as exc:
        return {
            "success": False,
            "pushed": True,
            "branch": branch,
            "base_branch": base,
            "message": f"Zweig {branch} ist gepusht, aber der Pull-Request ging nicht: {exc}",
        }
    behind = int(pub.get("behind") or 0)
    surface = dict(task.touch_surface or {})
    pub_files = [str(f).strip() for f in (pub.get("changed_files") or []) if str(f).strip()]
    surface_changed = False
    if pub_files:
        existing_files = [str(f).strip() for f in (surface.get("files") or []) if str(f).strip()]
        merged_files = sorted(set(existing_files) | set(pub_files))
        if merged_files != existing_files:
            surface["files"] = merged_files
            if not surface.get("status"):
                surface["status"] = "DONE"
            surface_changed = True
    if behind == 0:
        surface["synced_main_at"] = timezone.now().isoformat()
        surface_changed = True
    update_fields = ["updated_at"]
    if surface_changed:
        task.touch_surface = surface
        update_fields.append("touch_surface")
    if len(update_fields) > 1:
        task.save(update_fields=update_fields)
    waiting_for_ci = pr.get("waiting_for_ci", False)
    if not waiting_for_ci:
        mark_task_approved(task)
    verb = "angelegt" if pr.get("created") else "aktualisiert"
    hint = f" Achtung: der Zweig ist {behind} Commit(s) hinter {base}." if behind else ""
    return {
        "success": not waiting_for_ci,
        "waiting_for_ci": waiting_for_ci,
        "pushed": True,
        "branch": branch,
        "base_branch": base,
        "pr_number": pr.get("number"),
        "pr_url": pr.get("url"),
        "head_sha": pr.get("head_sha") or pub.get("head_sha"),
        "message": (
            f"Pull-Request #{pr.get('number')} {verb}. "
            + ("Prüfnachweis für diesen Stand erforderlich." if pr.get("ci_state") == "none"
               else "Nach grüner PR-CI erneut freigeben.") + hint
            if waiting_for_ci else
            f"Pull-Request #{pr.get('number')} {verb}. Noch nicht in {base} – zum Übernehmen „PR mergen“.{hint}"
        ),
    }


@router.get("/worker/worktree/{task_id}/pr", response=WorktreePrOut)
def get_task_pull_request(request, task_id: UUID):
    """Stand des Pull-Requests eines Tasks inkl. Mergebarkeit und CI-Status."""
    from apps.tasks.pr_approval import is_current_pr_approved
    from apps.projects.services_release_merge import task_merge_release
    from apps.projects import services_apex_preview
    from . import automation, pr_previews
    from .models import AutomationRun

    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    if not task.forgejo_pr_number:
        return {"exists": False, "message": "Noch kein Pull-Request (erst „Freigeben“)."}
    try:
        pr = git_server().get_pull(task)
    except GitServerError as exc:
        return {"exists": True, "number": task.forgejo_pr_number, "url": task.forgejo_pr_url, "message": str(exc)}
    head_sha = pr.get("head_sha", "")
    ci = (
        check_state(task, head_sha, include_run_fallback=True)
        if pr.get("state") == "open"
        else {"state": "none", "description": ""}
    )
    ci_details = None
    if pr.get("state") == "open" and head_sha:
        latest_run = automation.open_run_for(task) or AutomationRun.objects.filter(task=task).first()
        ci_details = automation.build_pr_ci_details(ci, pr, latest_run)
    release = task_merge_release(task)
    correct_target = (
        pr["base_ref"] == (release.target_branch or "main") if release
        else task.ui_phase != Task.UiPhase.DUMMY
    )
    if pr["merged"] and correct_target and not task.forgejo_pr_merged:
        _record_pr_merge(task, pr["url"], merge_release=release, external_head=head_sha)
    verify = None
    if pr.get("state") == "open" and not pr.get("merged"):
        from apps.ai_assistant import verify_runs

        verify = verify_runs.evidence_state(task, head_sha, ci["state"])
    preview_available = pr["state"] == "open" and not pr["merged"] and services_apex_preview.preview_stage(task) is not None
    return {
        "verify": verify,
        "preview": pr_previews.status(task, pr),
        "apex_preview_available": preview_available,
        "apex_preview": services_apex_preview.preview_status(task, pr) if preview_available else None,
        "exists": True,
        "number": pr.get("number"),
        "url": pr.get("url", ""),
        "state": pr.get("state", ""),
        "merged": pr.get("merged", False),
        "mergeable": pr.get("mergeable"),
        "sync_ci_required": task.sync_ci_required,
        "after_sync": bool((task.forgejo_pr_approval or {}).get("after_sync")),
        "approved": is_current_pr_approved(task, pr) if task.sync_ci_required else False,
        "ci_state": ci["state"],
        "ci_description": ci["description"],
        "ci_details": ci_details,
        "message": "",
    }


@router.get("/worker/worktree/{task_id}/pr/preview")
def open_pr_preview(request, task_id: UUID):
    from apps.cicd.services import DeployConfigurationError
    from . import pr_previews

    task = get_object_or_404(Task.objects.select_related("project", "application"), id=task_id)
    try:
        url = pr_previews.live_url(task, git_server().get_pull(task))
    except (GitServerError, DeployConfigurationError):
        url = ""
    if not url:
        raise HttpError(404, "Für diesen PR-Stand ist keine aktive Web-Vorschau verfügbar.")
    response = HttpResponseRedirect(url)
    response["Cache-Control"] = "no-store"
    return response


@router.post("/worker/worktree/{task_id}/pr/apex-preview", response={202: Dict[str, Any]})
@allow_roles(ROLES_ALL_WRITE)
def start_apex_pr_preview(request, task_id: UUID):
    from apps.projects import services_apex, services_apex_preview

    task = get_object_or_404(Task, id=task_id)
    if not task.forgejo_pr_number:
        raise HttpError(409, "Für diesen Task gibt es keinen Pull-Request.")
    try:
        return 202, services_apex_preview.start(task, git_server().get_pull(task))
    except services_apex.ApexJobError as exc:
        raise HttpError(exc.status, str(exc)) from exc
    except GitServerError as exc:
        raise HttpError(502, str(exc)) from exc


def _record_pr_merge(
    task, pr_url: str, *, auto_wake: bool = False, merge_release=None, keep_worktree=True, external_head="",
) -> None:
    from apps.cicd.services_forgejo import mark_pr_merged

    if not mark_pr_merged(task, pr_url, merge_release=merge_release, external_head=external_head) or keep_worktree:
        return
    from . import worker_bindings

    try:
        worker_bindings.clean_up(task, TaskWorktreeService(auto_wake=auto_wake))
    except Exception as exc:  # Aufräumen ist unabhängig von der Merge-Erfassung.
        logging.getLogger(__name__).warning("Worktree für %s nicht aufgeräumt: %s", task.task_key, exc)


@router.get("/worker/worktree/{task_id}/pr/merge-check", response=Dict[str, Any])
def get_task_pull_request_merge_check(request, task_id: UUID):
    """Prüft die aktive Release-Freigabe und Stufe 3 vor „PR mergen“."""
    from apps.projects.services_release_merge import check_task_merge

    task = get_object_or_404(Task.objects.select_related("project", "release"), id=task_id)
    return check_task_merge(task, with_worktrees=True)


@router.post("/worker/worktree/{task_id}/pr/merge", response=WorktreeActionOut)
@allow_roles(ROLES_PO_ADMIN, message="Pull-Request mergen erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
@serialize_pr_operations
def merge_task_pull_request(request, task_id: UUID, allow_pending_ci: bool = False):
    """Mergt den freigegebenen Pull-Request des Tasks."""
    import json

    body_opts = WorktreeMergeIn(allow_pending_ci=allow_pending_ci)
    content_type = (getattr(request, "content_type", "") or "").lower()
    raw_body = (request.body or b"").strip()
    if "application/json" in content_type and raw_body and raw_body not in (b"{}",):
        try:
            parsed_json = json.loads(raw_body.decode("utf-8"))
            if isinstance(parsed_json, dict):
                body_opts = WorktreeMergeIn(**parsed_json)
                if allow_pending_ci:
                    body_opts.allow_pending_ci = True
        except (ValueError, TypeError) as exc:
            raise HttpError(400, f"Ungültige Merge-Optionen: {exc}")

    task = get_object_or_404(Task.objects.select_related("project", "release"), id=task_id)
    try:
        return merge_approved_pull_request(task, body_opts, actor=actor_name(request))
    except WorktreeMergeBlock as exc:
        if not exc.confirmation:
            raise
        return {"success": False, "message": exc.message, "worktree_confirmation": exc.confirmation}


@maintenance.guarded("Merge")
def merge_approved_pull_request(task: Task, body_opts: WorktreeMergeIn, *, actor: str = "") -> dict:
    """Prüft und mergt den PR. Aufrufer halten die gemeinsame PR-Sperre."""
    from apps.projects.services_release_merge import check_current_merge_scope, ensure_task_merge_release
    from apps.tasks.overlap import merge_check_state, record_merge_override
    from apps.tasks.pr_approval import awaiting_sync_evidence, is_current_pr_approved, record_linked_pr_approval

    if task.is_paused or (task.project and getattr(task.project, "is_paused", False)):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    release = ensure_task_merge_release(task)
    try:
        pr = git_server().get_settled_pull(task)
    except GitServerError as exc:
        raise HttpError(400, str(exc))
    if release and pr["base_ref"] != (release.target_branch or "main"):
        raise HttpError(409, "Der Pull-Request zielt nicht auf den Zielbranch des Releases.")
    if pr.get("merged"):
        _record_pr_merge(task, pr["url"], merge_release=release, external_head=pr.get("head_sha", ""))
        return {"success": True, "message": f"PR #{pr['number']} war schon gemergt.", "pr_number": pr["number"], "pr_url": pr["url"]}
    if pr.get("state") != "open":
        raise HttpError(409, f"PR #{pr['number']} ist geschlossen, aber nicht gemergt. Bitte erneut „Freigeben“.")
    if pr.get("mergeable") is False:
        raise HttpError(
            409,
            f"PR #{pr['number']} hat einen Konflikt mit main. Bitte „Mit main abgleichen“ und danach erneut „Freigeben“.",
        )
    if pr["mergeable"] is not True:
        raise HttpError(409, f"{server_name()} hat die Mergebarkeit noch nicht bestätigt.")
    awaiting_evidence = awaiting_sync_evidence(task, pr)
    if not awaiting_evidence and not is_current_pr_approved(task, pr):
        raise HttpError(409, "Bitte den aktuellen Pull-Request-Stand in KIKokon freigeben.")

    stage3 = merge_check_state(task, with_worktrees=False, head_sha=pr["head_sha"])
    if not stage3["ok_to_merge"]:
        if not body_opts.override_stage3:
            raise HttpError(409, " ".join(stage3["reasons"]))
        if not stage3["allow_override"]:
            raise HttpError(409, "Vorzeitige Übernahme (PO-Freigabe) ist in den Einstellungen abgeschaltet.")
        if len(body_opts.override_reason.strip()) < 10:
            raise HttpError(
                400,
                "Bitte Begründung für die bewusste Übernahme nach main angeben (mind. 10 Zeichen).",
            )

    ci = check_state(task, pr.get("head_sha", ""))
    if (task.sync_ci_required or (task.forgejo_pr_approval or {}).get("after_sync")) and ci["state"] == "pending":
        raise HttpError(409, "Nach dem Abgleich ist für den aktuellen PR-Stand eine grüne CI erforderlich.")
    if ci["state"] == "failure":
        raise HttpError(409, f"Die CI-Prüfung des PR ist fehlgeschlagen ({ci['description']}). Erst beheben, dann mergen.")
    if ci["state"] == "pending" and (release or not body_opts.allow_pending_ci):
        wait_hint = "Bitte warten." if release else "Bitte warten oder bewusst trotzdem mergen."
        raise HttpError(409, f"Die CI-Prüfung läuft noch. {wait_hint}")
    if ci["state"] not in ("success", "none", "pending"):
        reason = f" {ci['description']}" if ci.get("unsupported") else ""
        raise HttpError(409, f"Der CI-Status des Pull-Requests konnte nicht bestätigt werden.{reason}")
    # Repo ohne CI-Status: der Prüflauf im Worktree ist der Nachweis (7.3). Ohne Nachweis hält der Merge an.
    no_evidence_override = False
    if ci["state"] == "none":
        from apps.ai_assistant import verify_runs

        evidence = verify_runs.evidence_state(task, pr.get("head_sha", ""), "none")
        if evidence["state"] != "passed":
            if release:
                raise HttpError(
                    409,
                    "Für den aktuellen Stand des Release-Pull-Requests fehlt eine erfolgreiche CI-Prüfung "
                    f"oder ein bestandener Prüflauf. {evidence['message']}",
                )
            if evidence["required"]:
                if not body_opts.accept_no_evidence:
                    raise HttpError(409, f"Ohne Prüfnachweis wird nicht gemergt. {evidence['message']}")
                if len(body_opts.no_evidence_reason.strip()) < 10:
                    raise HttpError(400, "Bitte Begründung für den Merge ohne Prüfnachweis angeben (mind. 10 Zeichen).")
                no_evidence_override = True
    keep_worktree = False
    try:
        check_merge_worktree(task, pr["head_sha"])
    except WorktreeMergeBlock as exc:
        if not exc.confirmation or body_opts.worktree_confirmation != exc.confirmation:
            raise
        keep_worktree = True
    try:
        if awaiting_evidence:
            record_linked_pr_approval(task, pr, actor, evidence_checked=True)
        task = check_current_merge_scope(task, pr)
        git_server().merge_pull(task, pr["head_sha"])
    except GitServerError as exc:
        raise HttpError(409, str(exc))
    if not stage3["ok_to_merge"] and body_opts.override_stage3:
        record_merge_override(task, body_opts.override_reason, stage3, actor=actor)
    if no_evidence_override:
        verify_runs.record_override(task, body_opts.no_evidence_reason, pr.get("head_sha", ""), actor=actor)
    _record_pr_merge(task, pr["url"], auto_wake=True, merge_release=release, keep_worktree=keep_worktree)
    return {
        "success": True,
        "pr_number": pr["number"],
        "pr_url": pr["url"],
        "message": f"PR #{pr['number']} gemergt.",
    }


def _verify_context(task_id: UUID):
    """Task, Stand des Pull-Requests und CI-Status für den Prüflauf."""
    task = get_object_or_404(Task.objects.select_related("project", "release"), id=task_id)
    if not task.forgejo_pr_number:
        raise HttpError(409, "Noch kein Pull-Request (erst „Freigeben“).")
    try:
        pr = git_server().get_pull(task)
    except GitServerError as exc:
        raise HttpError(502, str(exc))
    if pr.get("merged") or pr.get("state") != "open":
        raise HttpError(409, "Der Pull-Request ist nicht mehr offen.")
    sha = pr.get("head_sha", "")
    return task, sha, check_state(task, sha)


@router.get("/worker/worktree/{task_id}/verify", response=Dict[str, Any])
def get_task_verify_state(request, task_id: UUID):
    """Nachweis vor dem Merge bei Repos ohne CI: Stand des Prüflaufs für den aktuellen Pull-Request."""
    from apps.ai_assistant import verify_runs

    task, sha, ci = _verify_context(task_id)
    return verify_runs.evidence_state(task, sha, ci["state"])


@router.post("/worker/worktree/{task_id}/verify", response={202: Dict[str, Any]})
@allow_roles(ROLES_ALL_WRITE)
def start_task_verify_run(request, task_id: UUID):
    """Startet den Prüflauf (Prüfbefehle des Projekts im Worktree). Läuft auf dem Worker, das Ergebnis kommt per Abfrage."""
    from apps.ai_assistant import verify_runs

    task, sha, ci = _verify_context(task_id)
    actor = actor_name(request)
    try:
        verify_runs.start(task, sha, actor=actor)
    except verify_runs.VerifyError as exc:
        raise HttpError(exc.status, str(exc))
    return 202, verify_runs.evidence_state(task, sha, ci["state"])


@router.get("/pi-diagnose", response=Dict[str, Any])
def get_pi_diagnose(request, check: Optional[str] = None, file: Optional[str] = None):
    """Lesende Diagnose vom Pi: Übersicht, ein einzelner Check oder eine freigegebene Datei. Führt keine freien Befehle aus."""
    import re

    from apps.ai_assistant import pi_diagnose

    if not pi_diagnose.is_configured():
        return {"configured": False, "ok": False, "error": "Die Pi-Diagnose ist nicht eingerichtet.", "data": None}
    path = "/snapshot"
    for prefix, value in (("/check/", check), ("/file/", file)):
        if value:
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,40}", value):
                raise HttpError(400, "Ungültiger Name.")
            path = f"{prefix}{value}"
            break
    result = pi_diagnose.fetch(path)
    return {"configured": True, "ok": result["ok"], "error": result.get("error", ""), "data": result.get("data")}


@router.get("/worker/repo-health", response=Dict[str, Any])
def get_repo_health(request, project_id: UUID):
    """Zustand des Worker-Klons (lokales main vs. Forgejo, Worktrees, Migrations-Kollisionen)."""
    from apps.projects.models import Project

    project = get_object_or_404(Project, id=project_id)
    repo = (project.repo_path or "").strip()
    if not repo:
        return {"supported": False, "message": "Am Projekt ist kein Repo-Pfad (Worker) eingetragen."}
    from apps.ai_assistant.verify_runs import project_build_profile_check

    return project_build_profile_check(project, TaskWorktreeService().repo_health(repo))


SYNC_MAIN_PROMPT = """Aufgabe: Diesen Task-Zweig mit dem aktuellen Stand von {base} abgleichen, damit er konfliktfrei übernommen werden kann.

1. `git status` prüfen; offene Änderungen zuerst committen.
2. `git fetch origin` und dann `git merge origin/{base}` in diesem Worktree ausführen (immer gegen den Forgejo-Stand, nie gegen ein lokales {base}).
3. Konflikte so lösen, dass BEIDE Änderungen erhalten bleiben (die schon übernommenen aus {base} und die dieses Tasks).
   Kollidieren fortlaufend nummerierte Dateien (z. B. Datenbank-Migrationen mit gleicher Nummer oder mehreren Enden), nummeriere die Datei dieses Tasks um und passe ihre Abhängigkeit an.
4. {verify_step}
5. Ergebnis committen (Merge-Commit). Nicht pushen und nichts in {base} übernehmen – der Mensch klickt danach „Freigeben“ (aktualisiert den Pull-Request) und „PR mergen“.

Falls deine Shell in einer Sandbox läuft: Der Git-Bereich dieses Worktrees liegt außerhalb davon und ist dort schreibgeschützt. Beantrage für `git add`, `git fetch`, `git merge` und `git commit` deshalb gleich beim ersten Aufruf die Freigabe, je Befehl einzeln. Das ist hier der vorgesehene Weg. Alle anderen Befehle laufen in der Sandbox.

Fasse am Ende kurz zusammen, welche Konflikte es gab und wie du sie gelöst hast.
Task: {task_title}
"""


def build_sync_prompt(task, base: str) -> str:
    """Abgleich-Prompt ohne feste Annahmen über den Stack; Prüfbefehle kommen aus dem Projekt."""
    from apps.ai_assistant.verify_runs import application_repo, commands_for

    commands = [] if application_repo(task) else commands_for(task)
    if application_repo(task):
        return SYNC_MAIN_PROMPT.format(
            base=base, task_title=task.title,
            verify_step="Danach die Prüfungen des effektiven Build-Profils im Task-Worktree ausführen.",
        )
    if commands:
        verify_step = "Danach mit den Prüfbefehlen des Projekts prüfen:\n" + "\n".join(f"   `{c}`" for c in commands)
    else:
        verify_step = (
            "Für dieses Projekt sind keine automatischen Prüfbefehle hinterlegt. Führe die Prüfungen aus, "
            "die das Repository selbst vorsieht (README, CI-Konfiguration, Skripte), und nenne im Ergebnis, "
            "was du geprüft hast – oder dass es nichts zu prüfen gab."
        )
    return SYNC_MAIN_PROMPT.format(base=base, task_title=task.title, verify_step=verify_step)


def start_sync_run(task, repo: str, base: str, cli: Optional[str] = None, actor: str = "", reason: str = ""):
    """Reiht „Mit main abgleichen“ für den Worktree des Tasks ein (lokal, ohne Push). Liefert (Lauf, CLI)."""
    last = (
        AgentExecutionRun.objects.filter(task=task)
        .exclude(model_name__in=("", "Git", "Verify"))
        .order_by("-created_at")
        .first()
    )
    cli_val = (cli or "").strip() or ("claude" if last and "claude" in last.model_name else "agy")
    if cli_val not in ("agy", "claude"):
        # Ein Worker-Profil aus den Einstellungen (z. B. „Claude Opus“) geht ebenfalls
        profile, _adapter, error = WorkerService().resolve_cli_profile(cli_val, "IMPLEMENTATION")
        if error or not profile or str(profile.get("id")) != cli_val:
            raise HttpError(400, "cli muss agy, claude oder ein aktiviertes Worker-Profil sein.")
    run = start_background_cli_run(
        task=task,
        cli=cli_val,
        prompt=build_sync_prompt(task, base),
        timeout_sec=implementation_timeout_seconds(),
        auto_wake=True,
        use_repo_context=True,
        use_isolated_worktree=True,
        cwd=repo,
        repo_override=repo,
        actor=actor,
        skill="systematic-debugging",
        sync_base=base,
        title=f"Mit {base} abgleichen ({reason or 'Worktree'}): {task.title[:80]}",
    )
    return run, cli_val


@router.post("/worker/worktree/{task_id}/sync", response=WorkerExecuteOut)
@allow_roles(ROLES_ALL_WRITE)
def sync_task_worktree_with_main(request, task_id: UUID, cli: Optional[str] = None):
    """Reiht den lokalen Abgleich ein. Der Status steht am Lauf."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    if task.is_paused or (task.project and getattr(task.project, "is_paused", False)):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    _ensure_task_ready_for_ai_implementation(task)
    from apps.projects.models_applications import task_repo

    git_url, repo = task_repo(task)
    if not repo and not git_url:
        raise HttpError(400, "Weder an der Anwendung noch am Projekt ist ein „Lokaler Repo-Pfad (Worker)“ eingetragen.")
    if error := git_server_config().blocking_error:
        raise HttpError(409, error)
    reconcile_stale_pending_runs()
    if AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
        raise HttpError(409, "Für diesen Task läuft bereits eine KI-Umsetzung.")
    status = TaskWorktreeService(auto_wake=True, quick_status=True).get_worktree_status(task, repo_path_override=repo)
    if status.get("supported") is False and not status.get("deferred"):
        raise HttpError(502, status.get("message") or "Der Worker ist nicht erreichbar.")
    if status.get("exists") is False and not status.get("deferred"):
        raise HttpError(400, "Für diesen Task gibt es keinen Worktree zum Abgleichen.")
    base = status.get("base_branch") or TaskWorktreeService.release_base_branch(task) or "main"
    actor = actor_name(request)
    run, cli_val = start_sync_run(task, repo, base, cli=cli, actor=actor)
    return {
        "success": True,
        "cli": cli_val,
        "model": "Git",
        "output": "",
        "duration_ms": 0,
        "run_id": run.id,
        "status": "PENDING",
        "effective_skill": "systematic-debugging",
    }


@router.post("/worker/worktree/{task_id}/discard", response=WorktreeActionOut)
@allow_roles(ROLES_ALL_WRITE)
def discard_task_worktree(request, task_id: UUID):
    """Verwirft den geschützten Task-Worktree und Branch ohne Änderungen am Haupt-Branch."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    from . import worker_bindings

    return worker_bindings.clean_up(task, TaskWorktreeService(), explicit=True)


@router.get("/worker/worktree/{task_id}/preview", response=WorktreePreviewOut)
def get_task_worktree_preview(request, task_id: UUID):
    """Prüft, ob für diesen Task (bzw. allgemein) eine isolierte Test-Preview auf dem Worker läuft."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    return TaskWorktreeService().get_preview_status(task)


@router.post("/worker/worktree/{task_id}/preview", response=WorktreePreviewOut)
@allow_roles(ROLES_ALL_WRITE)
def start_task_worktree_preview(request, task_id: UUID, mode: Optional[Literal["auto", "static", "backend", "device_sim"]] = None):
    """Startet/aktualisiert den geschützten Task-Worktree auf den Worker-Vorschau-Plätzen."""
    import json

    effective_mode = mode
    if effective_mode is None:
        raw_body = (getattr(request, "body", b"") or b"").strip()
        if raw_body and raw_body != b"{}":
            try:
                parsed = json.loads(raw_body.decode("utf-8"))
                if isinstance(parsed, dict) and parsed.get("mode") in ("auto", "static", "backend", "device_sim"):
                    effective_mode = parsed["mode"]
            except (ValueError, UnicodeDecodeError):
                pass
    task = get_object_or_404(Task.objects.select_related("project", "application"), id=task_id)
    return TaskWorktreeService().start_preview(task, mode=effective_mode)


@router.post("/worker/worktree/{task_id}/preview/stop", response=WorktreePreviewOut)
@allow_roles(ROLES_ALL_WRITE)
def stop_task_worktree_preview(request, task_id: UUID):
    """Stoppt die laufende Worktree-Preview auf dem Worker."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    return TaskWorktreeService().stop_preview(task)


@router.post("/help-chat", response=HelpChatOut)
@allow_roles(ROLES_ALL_WRITE)
def help_chat(request, payload: HelpChatIn):
    """
    Interaktiver KIKokon-Hilfe-Chat mit KIKokon-Projektkontext,
    speziellem Hilfe-Skill und optionalem aktuellem Seitenkontext.
    """
    import time
    from apps.projects.models import Project
    from apps.ai_assistant.litellm_service import LiteLLMService
    from apps.ai_assistant.skills_registry import build_augmented_system_prompt

    started = time.time()
    username = (payload.username or "").strip() or fallback_display_name()
    tw_project = (
        Project.objects.filter(is_self=True).first()
        or Project.objects.filter(name__icontains="KIKokon").first()
    )
    project_name = tw_project.name if tw_project else "KIKokon"

    system_prompt = build_augmented_system_prompt(
        base_prompt="Du bist der hilfsbereite KIKokon-Produktexperte.",
        project=tw_project,
        skill_id="kikokon-help",
    )

    page_ctx = ""
    if payload.current_route or payload.current_page_title or payload.current_dialog:
        dialog_part = f" | Geöffnetes Dialogfenster: {payload.current_dialog}" if payload.current_dialog else ""
        page_ctx = (
            f"\nAktuelle Benutzer-Ansicht: {payload.current_page_title or 'KIKokon'} "
            f"(Route: {payload.current_route or '/'})"
            f"{dialog_part}"
        )

    recent_history = (payload.history or [])[-8:]
    history_block = ""
    if recent_history:
        formatted = "\n".join(
            f"- {'Benutzer' if m.role == 'user' else 'Assistent'}: {m.text[:600]}"
            for m in recent_history
            if (m.text or "").strip()
        )
        if formatted:
            history_block = f"\n\nBisheriger Chatverlauf ({username}):\n{formatted}"

    validated_images = [
        (img.name, att)
        for i, img in enumerate(payload.images[:4], start=1)
        if (att := data_url_attachment(img.data_url, f"chat-bild-{i}"))
    ]
    images_note = ""
    if validated_images:
        names = ", ".join(name for name, _ in validated_images)
        images_note = f"\n[Benutzer hat {len(validated_images)} Screenshot(s)/Bild(er) angehängt: {names}]"

    full_prompt = (
        f"{system_prompt}"
        f"{page_ctx}"
        f"{images_note}"
        f"{history_block}\n\n"
        f"Aktuelle Frage von {username}:\n{payload.message.strip()}"
    )

    target = (payload.model_target or "agy").lower()
    reply_text = ""
    used_model = target

    if target == "litellm":
        litellm = LiteLLMService()
        user_content: list | str
        if validated_images:
            user_content = [
                {"type": "text", "text": f"{page_ctx}{history_block}\n\nFrage: {payload.message.strip()}"},
                *[
                    {"type": "image_url", "image_url": {"url": f"data:{att['content_type']};base64,{att['data_b64']}"}}
                    for _, att in validated_images
                ],
            ]
        else:
            user_content = f"{page_ctx}{history_block}\n\nFrage: {payload.message.strip()}"
        used_model = "LiteLLM Gateway"
        try:
            res = litellm.chat_completion_meta(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                user_id=username,
                metadata={"purpose": "HELP_CHAT"},
                timeout_sec=60,
            )
            reply_text = res.get("text") or "Keine Antwort von LiteLLM erhalten."
            used_model = res.get("model") or res.get("requested_model") or used_model
        except RuntimeError:
            if not litellm.destination_approved:
                reply_text = "LiteLLM-Zieladresse ist nicht freigegeben oder bestätigt."
            else:
                reply_text = "LiteLLM-Gateway ist nicht erreichbar oder konnte die Anfrage nicht verarbeiten."
    elif is_cli_adapter(target):  # TW-571: alle CLI-Adapter aus config/cli_adapters.py
        worker = WorkerService()
        res = worker.execute_cli(
            cli=target,
            prompt=full_prompt,
            timeout_sec=120,
            auto_wake=True,
            cwd=tw_project.repo_path.strip() if (tw_project and tw_project.repo_path) else None,
            purpose="HELP_CHAT",
            project=tw_project,
            extra_attachments=[att for _, att in validated_images],
        )
        if res.get("success") and res.get("output"):
            reply_text = res["output"]
            used_model = run_label(target)
        else:
            ollama = OllamaService()
            o_res = ollama.execute_prompt(user_prompt=full_prompt, purpose="HELP_CHAT")
            reply_text = o_res.get("response", "Worker nicht erreichbar und Ollama lieferte keine Antwort.")
            used_model = f"Ollama Fallback ({o_res.get('model', 'lokal')})"
    else:
        ollama = OllamaService()
        o_res = ollama.execute_prompt(user_prompt=full_prompt, purpose="HELP_CHAT")
        reply_text = o_res.get("response", "Keine Antwort von Ollama erhalten.")
        used_model = o_res.get("model", "Ollama (lokal)")

    duration_ms = max(1, int((time.time() - started) * 1000))
    return HelpChatOut(
        reply=reply_text,
        model=used_model,
        duration_ms=duration_ms,
        project_name=project_name,
    )


@router.post("/extract-document")
@allow_roles(ROLES_ALL_WRITE)
def extract_document_text(request, file: UploadedFile = File(...)):
    """Extrahiert Text aus hochgeladenen Dokumenten (PDF, DOCX, TXT, MD, YAML, JSON, CSV) für Brainstorming."""
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    from pathlib import Path

    max_bytes = 15 * 1024 * 1024
    raw = file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HttpError(400, "Dokument ist größer als 15 MB.")

    fname = Path(file.name or "dokument.txt").name
    ext = Path(fname).suffix.lower()
    extracted = ""
    max_chars = 60_000
    truncated = False

    if ext == ".pdf":
        try:
            from pypdf import PdfReader

            validate_upload(raw, {PDF_TYPE})
            reader = PdfReader(io.BytesIO(raw))
            for index, page in enumerate(reader.pages):
                text = (page.extract_text() or "").strip()
                if not text:
                    continue
                remaining = max_chars - len(extracted)
                separator = "\n\n" if extracted else ""
                extracted += separator[:remaining] + text[:max(0, remaining - len(separator))]
                if len(extracted) >= max_chars:
                    truncated = len(separator) + len(text) > remaining or index + 1 < len(reader.pages)
                    break
        except Exception as exc:
            raise HttpError(400, f"PDF konnte nicht gelesen werden: {exc}")
    elif ext == ".docx":
        try:
            validate_upload(raw, {DOCX_TYPE})
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                info = zf.getinfo("word/document.xml")
                with zf.open(info) as document:
                    xml_bytes = document.read(info.file_size + 1)
            root = ET.fromstring(xml_bytes)
            paragraphs = []
            for p_el in root.iter():
                if p_el.tag.endswith("}p"):
                    texts = [t_el.text for t_el in p_el.iter() if t_el.tag.endswith("}t") and t_el.text]
                    if texts:
                        paragraphs.append("".join(texts))
            extracted = "\n".join(paragraphs)
        except Exception as exc:
            raise HttpError(400, f"DOCX konnte nicht gelesen werden: {exc}")
    else:
        for encoding in ("utf-8", "utf-8-sig", "latin-1"):
            try:
                extracted = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue

    if not truncated:
        extracted = extracted.strip()
    if not extracted:
        raise HttpError(400, "Im Dokument konnte kein lesbarer Text gefunden werden.")

    if len(extracted) > max_chars:
        extracted = extracted[:max_chars]
        truncated = True
    if truncated:
        extracted += "\n\n[... Dokument nach 60.000 Zeichen gekürzt ...]"

    return {
        "filename": fname,
        "content": extracted,
        "chars": len(extracted),
        "truncated": truncated,
    }


@router.get("/skills")
def list_superpowers_skills(request):
    """Retrieve available token-optimized Superpowers skills."""
    return [
        {
            "id": s["id"],
            "name": s["name"],
            "phase": s.get("phase", "ANY"),
            "is_implementation_default": bool(s.get("is_implementation_default", False)),
            "token_weight": s["token_weight"],
            "instruction": s["instruction"],
            "builtin": bool(s.get("builtin", True)),
            "customized": bool(s.get("customized", False)),
            "source": s.get("source", ""),
        }
        for s in SUPERPOWERS_SKILLS.values()
    ]


@router.get("/status", response=OllamaStatusOut)
def get_ollama_status(request):
    """Check connectivity to the local Ollama LLM server."""
    service = OllamaService()
    return service.check_connection()


@router.post("/execute", response=PromptExecuteOut)
@allow_roles(ROLES_ALL_WRITE)
def execute_prompt(request, payload: PromptExecuteIn):
    """Execute raw prompt on Ollama and save history log."""
    task = None
    if payload.task_id:
        task = get_object_or_404(Task, id=payload.task_id)

    service = OllamaService()
    from apps.ai_assistant.prompt_data import protect_external_task_prompt

    return service.execute_prompt(
        user_prompt=protect_external_task_prompt(task, payload.user_prompt),
        system_prompt=protect_external_task_prompt(task, payload.system_prompt or ""),
        model=payload.model,
        task=task,
        purpose=payload.purpose,
    )


@router.post("/generate-yaml", response=GenerateYamlOut)
@allow_roles(ROLES_ALL_WRITE)
def generate_yaml(request, payload: GenerateYamlIn):
    """Generate specialized YAML for Home Assistant or ESPHome with local LLM."""
    task = None
    device_context = payload.device_context or ""
    project = None
    if payload.task_id:
        task = get_object_or_404(Task.objects.select_related('project'), id=payload.task_id)
        project = task.project
        if not device_context and task.device_target:
            device_context = f"{task.device_target} ({task.title})"

    service = OllamaService()
    result = service.generate_yaml_snippet(
        prompt_instruction=payload.instruction,
        snippet_type=payload.snippet_type,
        device_context=device_context,
        task=task,
        model=payload.model,
    )

    # Detailliertes Execution Run Protokoll erzeugen
    skill_used = getattr(task, 'required_skill', 'none') if task else 'none'
    steps = [
        {
            "index": 1,
            "step_type": "CONTEXT_LOAD",
            "title": "Projekt-Ziele & Skill-Kontext geladen",
            "detail": (
                f"Projekt: '{project.name if project else 'Global'}'. "
                f"Ziel-Vorgabe: '{project.target_objective if project and project.target_objective else 'Keine'}' | "
                f"Aktiver Skill: '{skill_used}'"
            ),
            "status": "SUCCESS",
        },
        {
            "index": 2,
            "step_type": "CODE_GEN",
            "title": f"Inferenz über Modell '{result['model']}'",
            "detail": f"Dauer: {result['duration_ms']}ms | Zielformat: {payload.snippet_type}",
            "code_snippet": result.get('extracted_yaml', ''),
            "status": "SUCCESS",
        },
        {
            "index": 3,
            "step_type": "VALIDATION",
            "title": "YAML-Syntax & Safe-Load Prüfung",
            "detail": (
                "Validierung bestanden. Geparste Keys: " + ", ".join(result.get('parsed_keys', []))
                if result.get('is_valid_yaml')
                else "Syntaxfehler gefunden: " + "; ".join(result.get('validation_errors', []))
            ),
            "status": "SUCCESS" if result.get('is_valid_yaml') else "WARNING",
        },
    ]

    AgentExecutionRun.objects.create(
        task=task,
        title=f"YAML-Generierung: {payload.snippet_type}",
        model_name=result["model"],
        skill_used=skill_used,
        status="SUCCESS" if result.get('is_valid_yaml') else "WARNING",
        summary=f"Code-Generierung für {task.title if task else 'Ad-hoc Anfrage'} abgeschlossen.",
        steps=steps,
        total_tokens=0,
        total_duration_ms=result["duration_ms"],
    )

    return result


def reconcile_stale_pending_runs(max_age_minutes: Optional[int] = None) -> int:
    """Bereinigt verwaiste PENDING-Runs (z. B. nach Container-Rollout oder Timeout).

    Wartende DB-Einträge behalten ihren Platz bis zur Höchstwartezeit.
    """
    try:
        from apps.ai_assistant.automation import resume_orphaned_automation_runs

        resume_orphaned_automation_runs()
    except Exception as exc:  # ebenso die Wiederaufnahme der Automatikläufe
        logging.getLogger(__name__).warning("Wiederaufnahme der Automatikläufe fehlgeschlagen: %s", exc)
    return reconcile_worker_runs(max_age_minutes)


def reconcile_worker_runs(max_age_minutes: Optional[int] = None) -> int:
    try:
        resume_orphaned_job_runs()
    except Exception as exc:  # Die Wiederaufnahme darf die Bereinigung nie verhindern
        logging.getLogger(__name__).warning("Wiederaufnahme laufender Worker-Jobs fehlgeschlagen: %s", exc)
    now = timezone.now()
    default_timeout_sec = implementation_timeout_seconds()
    default_stale_sec = max(60, int(max_age_minutes) * 60) if max_age_minutes is not None else None
    stale_runs = list(stale_pending_runs(now, max_age_minutes))
    interrupted = 0
    for run in stale_runs:
        if run.started_at and not run.worker_job_id and hasattr(run, "queue_entry"):
            stale_minutes = max(1, round(RESUME_AFTER_SECONDS / 60))
        else:
            stale_minutes = max(1, round(_run_stale_seconds(run, default_timeout_sec, default_stale_sec=default_stale_sec) / 60))
        interrupted += interrupt_run(run, now, stale_minutes)
    worker_queue.dispatch()
    return interrupted


def interrupt_run(run, now, stale_minutes):
    elapsed_ms = max(1, int((now - run.created_at).total_seconds() * 1000))
    title = "Hintergrund-Lauf unterbrochen / abgelaufen"
    detail = f"Kein Abschluss nach {stale_minutes} Min. (z. B. Container-Neustart). Bitte Worktree-Diff prüfen."
    summary = "Hintergrund-Lauf wurde unterbrochen (z. B. Container-Rollout) – bitte Worktree-Diff prüfen."
    if run.started_at and not run.worker_job_id and run.resume_context.get(START_TRACKED):
        title = "Lauf nicht gestartet"
        detail = "Das Backend wurde unterbrochen, bevor es den Auftrag an den Worker gesendet hat."
        summary = f"Der Lauf wurde nicht gestartet. {detail}"
    steps = list(run.steps or [])
    steps.append({
        "step_index": len(steps) + 1,
        "type": "INTERRUPTED",
        "title": title,
        "detail": detail,
        "timestamp": now.isoformat(),
    })
    return AgentExecutionRun.objects.filter(
        pk=run.pk, status="PENDING", started_at=run.started_at,
        poll_heartbeat_at=run.poll_heartbeat_at, worker_job_id=run.worker_job_id,
    ).update(
        status="WARNING", phase="", cli_outcome=run.cli_outcome or "UNTERBROCHEN",
        total_duration_ms=run.total_duration_ms or elapsed_ms, steps=steps,
        summary=summary,
    )


def stale_pending_runs(now, max_age_minutes: Optional[int] = None):
    """Lesende Auswahl für Diagnose und Bereinigung (je Lauf: eigenes Zeitlimit + Reserve)."""
    pending = list(
        AgentExecutionRun.objects.filter(status="PENDING").annotate(
            queue_arrival=F("queue_entry__arrived_at"), queue_bound=F("queue_entry__worker_bound"),
            queue_held=F("queue_entry__held_at"),
        ).only(
            "id", "started_at", "created_at", "poll_heartbeat_at", "worker_job_id", "resume_context",
        )
    )
    if not pending:
        return AgentExecutionRun.objects.none()

    default_timeout_sec = implementation_timeout_seconds()
    default_stale_sec = max(60, int(max_age_minutes) * 60) if max_age_minutes is not None else None
    poll_cutoff = now - timedelta(seconds=2 * RESUME_AFTER_SECONDS)
    queue_cutoff = now - timedelta(minutes=CLI_QUEUE_MAX_WAIT_MINUTES)
    in_maintenance = maintenance.is_active()

    def is_polled(run) -> bool:
        # Ein Lauf, dessen Worker-Job gerade abgefragt wird, ist nicht verwaist – egal wie lange er läuft.
        return run.poll_heartbeat_at is not None and run.poll_heartbeat_at >= poll_cutoff

    def stale_cutoff(run):
        return now - timedelta(seconds=_run_stale_seconds(run, default_timeout_sec, default_stale_sec=default_stale_sec))

    something_running = any(
        run.started_at is not None and (is_polled(run) or run.started_at >= stale_cutoff(run))
        for run in pending
    )
    stale_ids = []
    preparing_ids = []
    for run in pending:
        if run.queue_arrival and run.worker_job_id:
            continue
        if run.queue_arrival and run.started_at:
            # Starts älterer Versionen klärt erst der Worker, siehe _note_untracked_starts.
            if run.resume_context.get(START_TRACKED):
                preparing_ids.append(run.id)
            continue
        if is_polled(run):
            continue
        if run.started_at is not None:
            if run.started_at < stale_cutoff(run):
                stale_ids.append(run.id)
        elif in_maintenance:
            continue  # Wartendes läuft in der Wartung nicht ab.
        elif run.queue_arrival:
            if not run.queue_bound and not run.resume_context.get("capability_wait") and (
                max(run.queue_arrival, run.queue_held or run.queue_arrival) <= queue_cutoff
            ):
                stale_ids.append(run.id)
        else:
            waiting_since = maintenance.effective_since(run.created_at)
            if waiting_since < queue_cutoff or (not something_running and waiting_since < stale_cutoff(run)):
                stale_ids.append(run.id)

    # Beim Auswerten der Abfrage kann die Vorbereitung bereits ein neues Lebenszeichen
    # oder eine Job-ID gemeldet haben. Danach schützt interrupt_run den gelesenen Stand.
    cutoff = now - timedelta(seconds=RESUME_AFTER_SECONDS)
    abandoned = Q(id__in=preparing_ids, worker_job_id="", started_at__isnull=False) & (
        Q(poll_heartbeat_at__lt=cutoff) | Q(poll_heartbeat_at__isnull=True, started_at__lt=cutoff)
    )
    return AgentExecutionRun.objects.filter(
        Q(id__in=stale_ids) | abandoned, status="PENDING",
    ).exclude(_finishing(now))  # Diesen Lauf schließt gerade ein Thread ab.


@router.get("/runs", response=List[AgentExecutionRunOut])
def list_execution_runs(
    request, task_id: Optional[UUID] = None, project_id: Optional[UUID] = None, open_incidents: bool = False,
):
    """List detailed step-by-step agent execution runs and audit trails."""
    reconcile_stale_pending_runs()
    qs = AgentExecutionRun.objects.select_related("task", "incident_followup_task", "worker")
    if task_id:
        qs = qs.filter(task_id=task_id)
    if project_id:
        # Ein laufender Audit hängt noch an keinem Task (TW-828).
        qs = qs.filter(Q(task__project_id=project_id) | Q(audit__project_id=str(project_id)))
    if open_incidents:  # TW-507: nur Läufe mit unbestätigten Zwischenfällen
        qs = qs.filter(incidents_acknowledged_at__isnull=True).exclude(incidents=[])
    return list(qs[:50])


@router.get("/incidents/tasks")
def incident_tasks(request, project_id: Optional[UUID] = None):
    runs = AgentExecutionRun.objects.exclude(incidents=[])
    if project_id:
        runs = runs.filter(task__project_id=project_id)
    task_ids = runs.values("task_id")
    tasks = Task.objects.filter(id__in=task_ids).only("id", "task_number", "title").order_by("-task_number")
    return [{"id": str(task.id), "label": f"{task.task_key} {task.title}".strip()} for task in tasks]


@router.get("/incidents", response=IncidentPageOut)
def list_incidents(
    request, task_id: Optional[UUID] = None, release_id: Optional[UUID] = None, project_id: Optional[UUID] = None,
    open_only: bool = False, offset: int = 0, limit: int = 25,
):
    """Zwischenfälle nach Lauf gruppiert, mit gemeinsamer Bestätigung und Folgetask."""
    qs = AgentExecutionRun.objects.exclude(incidents=[]).select_related("task", "incident_followup_task")
    if task_id:
        qs = qs.filter(task_id=task_id)
    if release_id:
        qs = qs.filter(task__release_id=release_id)
    if project_id:
        qs = qs.filter(task__project_id=project_id)
    if open_only:
        qs = qs.filter(incidents_acknowledged_at__isnull=True)
    offset = max(0, offset)
    limit = min(100, max(1, limit))
    return {"total": qs.count(), "items": list(qs.order_by("-created_at", "-id")[offset:offset + limit])}


def _acknowledge_incidents(run, actor):
    """Ein am Zwischenfall haltender Automatiklauf geht nach der Bestätigung weiter."""
    from apps.ai_assistant import automation
    from apps.ai_assistant.incidents import acknowledge
    from apps.ai_assistant.models import AutomationRun

    changed = acknowledge(run, actor)
    halted = AutomationRun.objects.filter(execution_run=run, state="HALTED", halt_code="INCIDENT").first()
    if halted is not None:
        try:
            automation.apply_action(halted, "acknowledge_incident", actor)
        except automation.AutomationError:
            pass  # der Halt wurde inzwischen anders beantwortet; die Bestätigung bleibt
    return changed


@router.post("/incidents/acknowledge")
@allow_roles(ROLES_PO_ARCH_ADMIN)
def acknowledge_incidents(request, payload: IncidentAcknowledgeIn):
    runs = list(AgentExecutionRun.objects.filter(id__in=payload.run_ids).exclude(incidents=[]))
    if len(runs) != len(set(payload.run_ids)):
        raise HttpError(400, "Mindestens ein Lauf fehlt oder hat keine Zwischenfälle.")
    actor = actor_name(request)
    return {"acknowledged": sum(_acknowledge_incidents(run, actor) for run in runs)}


@router.post("/runs/{run_id}/incidents/acknowledge", response=AgentExecutionRunOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def acknowledge_run_incidents(request, run_id: UUID):
    run = get_object_or_404(AgentExecutionRun, id=run_id)
    if not run.incidents:
        raise HttpError(400, "Dieser Lauf hat keine Zwischenfälle.")
    _acknowledge_incidents(run, actor_name(request))
    return AgentExecutionRun.objects.select_related("task", "incident_followup_task").get(id=run_id)


@router.post("/runs/{run_id}/incidents/followup")
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_incident_followup(request, run_id: UUID, payload: IncidentFollowupIn):
    """Legt auf ausdrücklichen Klick einen Folgetask zum Zwischenfall an (To Do, nicht gestartet)."""
    from apps.ai_assistant.incidents import create_followup

    run = get_object_or_404(AgentExecutionRun.objects.select_related("task"), id=run_id)
    if not run.incidents:
        raise HttpError(400, "Dieser Lauf hat keine Zwischenfälle.")
    if run.incident_followup_task_id:
        raise HttpError(409, "Zu diesem Zwischenfall gibt es schon einen Folgetask.")
    task = create_followup(run, payload.title, payload.description, task_kind=payload.task_kind)
    if task is None:
        raise HttpError(409, "Zu diesem Zwischenfall gibt es schon einen Folgetask.")
    return {"task_id": str(task.id), "task_key": task.task_key or "", "title": task.title}


@router.get("/runs/{run_id}", response=AgentExecutionRunOut)
def get_execution_run(request, run_id: UUID):
    """Get single execution run with all detailed steps."""
    reconcile_stale_pending_runs()
    return get_object_or_404(AgentExecutionRun, id=run_id)


@router.post("/runs/{run_id}/restart-on-worker")
@allow_roles(ROLES_PO_ADMIN)
def restart_on_worker(request, run_id: UUID):
    from .worker_repair import restart

    return restart(run_id, actor_name(request))


@router.post("/worker/worktree/cleanup/{cleanup_id}")
@allow_roles(ROLES_PO_ADMIN)
def cleanup_retired_worktree(request, cleanup_id: int, payload: WorktreeCleanupIn):
    from .worker_repair import cleanup

    return cleanup(cleanup_id, actor_name(request), payload.confirmation)


@router.post("/worker/worktree/cleanup/{cleanup_id}/forget")
@allow_roles(ROLE_ADMIN)
def forget_retired_worktree(request, cleanup_id: int, payload: WorktreeCleanupIn):
    """Streicht den Auftrag, ohne den Worker anzusprechen. Der Worktree bleibt auf dem Rechner."""
    from .worker_repair import forget

    return forget(cleanup_id, actor_name(request), payload.confirmation)


@router.post("/runs/{run_id}/resolve", response=AgentExecutionRunOut)
@allow_roles(ROLES_PO_ADMIN, message="Lauf manuell auflösen erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
def resolve_execution_run(request, run_id: UUID, payload: AgentRunResolveIn):
    """Setzt einen hängengebliebenen PENDING-Lauf manuell auf abgeschlossen."""
    run = get_object_or_404(AgentExecutionRun, id=run_id)
    return resolve_run(run, payload)


def resolve_run(run: AgentExecutionRun, payload: AgentRunResolveIn) -> AgentExecutionRun:
    new_status = (payload.status or "SUCCESS").strip().upper()
    if new_status not in ("SUCCESS", "WARNING", "FAILED"):
        raise HttpError(400, "Ungültiger Status (erlaubt: SUCCESS, WARNING, FAILED).")
    now = timezone.now()
    elapsed_ms = max(1, int((now - run.created_at).total_seconds() * 1000))
    steps = list(run.steps or [])
    summary_text = (payload.summary or "").strip() or "Lauf manuell abgeschlossen."
    steps.append({
        "step_index": len(steps) + 1,
        "type": "RESOLVED",
        "title": f"Lauf abgeschlossen ({new_status})",
        "detail": summary_text,
        "timestamp": now.isoformat(),
    })
    run.status = new_status
    if not run.total_duration_ms:
        run.total_duration_ms = elapsed_ms
    run.steps = steps
    run.summary = summary_text
    run.save(update_fields=["status", "total_duration_ms", "steps", "summary"])
    return run


CANCEL_RUN_ROLES = frozenset({"PRODUCT_OWNER", "ADMIN"})


def _mark_execution_run_cancelled(
    run_id: UUID,
    *,
    actor: str,
    worker_data: Optional[Dict[str, Any]] = None,
    queued: bool = False,
    local_warning: str = "",
) -> tuple[bool, AgentExecutionRun]:
    """Speichert den sauberen Endzustand CANCELLED samt Benutzer, Zeitpunkt und Audit-Log-Eintrag (TW-572)."""
    now = timezone.now()
    local_ts = timezone.localtime(now).strftime("%d.%m.%Y %H:%M:%S")
    actor_label = actor or "unbekannt"
    with transaction.atomic():
        fresh = (
            AgentExecutionRun.objects.select_for_update(of=("self",))
            .select_related("task", "incident_followup_task")
            .get(id=run_id)
        )
        # Falls der Hintergrund-Poll den Worker-Abbruch Millisekunden früher gespeichert hat (ohne Benutzer/Zeitpunkt),
        # ergänzen wir Zeitpunkt, Benutzer und Schritt; bereits anderweitig beendete Läufe bleiben unberührt.
        if queued and fresh.started_at is not None:
            return False, fresh
        if fresh.status != "PENDING" and not (fresh.status == "CANCELLED" and fresh.cancelled_at is None):
            return False, fresh
        steps = list(fresh.steps or [])
        detail = (
            f"In der Warteschlange abgebrochen von {actor_label} am {local_ts}. Task-Status bleibt unverändert."
            if queued
            else f"Abgebrochen von {actor_label} am {local_ts}. Worktree und Task-Status bleiben unverändert."
        )
        if local_warning:
            detail = f"Lokal abgebrochen von {actor_label} am {local_ts}. {local_warning}"
        steps.append({
            "step_index": len(steps) + 1,
            "type": "CANCELLED",
            "title": "Lauf abgebrochen",
            "detail": detail,
            "timestamp": now.isoformat(),
        })
        reported_model = clean_reported_model((worker_data or {}).get("model"))
        reported_duration = clean_optional_nonneg_int((worker_data or {}).get("duration_ms"))
        worker_usage = clean_usage((worker_data or {}).get("usage"))
        worker_duration = reported_duration or 0
        elapsed_ms = max(1, int((now - (fresh.started_at or fresh.created_at)).total_seconds() * 1000))
        fresh.status = "CANCELLED"
        fresh.phase = ""
        fresh.cli_outcome = "ABGEBROCHEN"
        fresh.cancelled_at = now
        fresh.cancelled_by = actor_label
        fresh.steps = steps
        fresh.summary = f"Lauf abgebrochen von {actor_label} am {local_ts}. Worktree und Task-Status bleiben unverändert."
        if local_warning:
            fresh.summary = detail
        fresh.total_duration_ms = worker_duration or fresh.total_duration_ms or elapsed_ms
        if reported_model is not None:
            fresh.model = reported_model
            fresh.model_name = reported_model
        if reported_duration is not None:
            fresh.duration_ms = reported_duration
        if worker_usage is not None:
            fresh.input_tokens = worker_usage["input_tokens"]
            fresh.output_tokens = worker_usage["output_tokens"]
            fresh.cache_read_tokens = worker_usage["cache_read_tokens"]
            fresh.cache_write_tokens = worker_usage["cache_write_tokens"]
            fresh.total_tokens = worker_usage["total_tokens"]
        if isinstance((worker_data or {}).get("changed_files_count"), int):
            count = int(worker_data["changed_files_count"])
            fresh.changed_files_count = count
            if count > 0 or bool((fresh.resume_context or {}).get("write_run")):
                fresh.worktree_has_changes = count > 0
        fresh.save(update_fields=[
            "status", "phase", "cli_outcome", "cancelled_at", "cancelled_by",
            "steps", "summary", "total_duration_ms", "changed_files_count", "worktree_has_changes",
            "model", "model_name", "duration_ms",
            "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens",
        ])

    worker_queue.finish(fresh.pk)
    task_ref = (
        fresh.task.task_key
        if fresh.task is not None and getattr(fresh.task, "task_number", None)
        else (str(fresh.task_id) if fresh.task_id else "-")
    )
    logging.getLogger("kikokon.api").info(
        "[AUDIT] KI-Lauf abgebrochen | run_id=%s | job_id=%s | task=%s | user=%s | at=%s",
        fresh.id,
        fresh.worker_job_id or "-",
        task_ref,
        actor_label,
        now.isoformat(),
    )
    from apps.ai_assistant import automation

    automation.halt_for_cancelled_execution(fresh, actor=actor_label)
    return True, fresh


@router.post("/runs/{run_id}/cancel", response=AgentRunCancelOut)
@allow_roles(ROLES_PO_ADMIN, message="KI-Lauf abbrechen erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
def cancel_execution_run(request, run_id: UUID):
    """Bricht einen laufenden KI-Lauf auf dem Worker ab (TW-572).

    Erlaubt nur für PRODUCT_OWNER und ADMIN (`require_roles`). Der Worktree bleibt erhalten und
    der Task bleibt in seinem Status. Laufende Automatikläufe halten mit sichtbarem Grund an.
    """
    require_roles(
        request,
        CANCEL_RUN_ROLES,
        "Nur Product Owner oder Administrator dürfen einen laufenden KI-Lauf abbrechen.",
    )
    run = get_object_or_404(
        AgentExecutionRun.objects.select_related("task", "incident_followup_task"),
        id=run_id,
    )
    actor = actor_name(request) or "unbekannt"
    return cancel_run(run, actor)


def cancel_run(run: AgentExecutionRun, actor: str, *, orphaned: bool = False):
    """Ein ausdrücklicher Abbruch darf nach Ablauf von Zeitlimit und Reserve lokal abschließen."""
    if run.status != "PENDING":
        msg = (
            "Dieser KI-Lauf wurde bereits abgebrochen."
            if run.status == "CANCELLED"
            else "Dieser KI-Lauf ist bereits beendet."
        )
        return {"cancelled": False, "state": "ALREADY_FINISHED", "message": msg, "run": run}

    if run.worker_job_id:
        try:
            worker_res = WorkerService(run.worker).cancel_job(run.worker_job_id)
        except WorkerConfigurationError as exc:
            worker_res = {"outcome": "UNREACHABLE", "error": str(exc)}
        outcome = worker_res.get("outcome")
        if outcome == "NOT_FOUND":
            logging.getLogger("kikokon.api").info(
                "[AUDIT] Abbruch-Anfrage ohne Wirkung (Worker HTTP 404) | run_id=%s | job_id=%s | user=%s",
                run.id,
                run.worker_job_id,
                actor,
            )
            return {
                "cancelled": False,
                "state": "NOT_FOUND",
                "message": (
                    "Der Job oder die Abbruch-Route ist auf dem Worker nicht bekannt (HTTP 404). "
                    "Der Lauf bleibt unverändert."
                ),
                "run": run,
            }
        if outcome == "ALREADY_FINISHED":
            return {
                "cancelled": False,
                "state": "ALREADY_FINISHED",
                "message": "Der Job auf dem Worker war bereits beendet. Der Lauf bleibt unverändert.",
                "run": run,
            }
        if outcome == "STOPPING":
            return {
                "cancelled": False,
                "state": "STOPPING",
                "message": (
                    "Der Worker beendet den Lauf noch, mindestens ein Prozess reagiert nicht. Der Lauf bleibt offen und wird "
                    "weiter abgefragt. Ändert sich nichts, hilft ein Neustart des Worker-Rechners, danach endet der Lauf von selbst."
                ),
                "run": run,
            }
        local_warning = ""
        if outcome in ("UNAUTHORIZED", "UNREACHABLE", "ERROR"):
            started = run.started_at or run.created_at
            limit = _run_stale_seconds(run, implementation_timeout_seconds())
            if orphaned or timezone.now() < started + timedelta(seconds=limit):
                raise HttpError(502, worker_res.get("error") or "Worker für den Abbruch nicht erreichbar.")
            local_warning = "Der Job kann auf dem Worker noch laufen. Der Worktree bleibt erhalten."
        changed, fresh = _mark_execution_run_cancelled(
            run.id, actor=actor, worker_data=worker_res.get("data"), local_warning=local_warning,
        )
        if not changed:
            return {
                "cancelled": False,
                "state": "ALREADY_FINISHED",
                "message": "Dieser KI-Lauf wurde inzwischen bereits beendet.",
                "run": fresh,
            }
        return {
            "cancelled": True,
            "state": "CANCELLED",
            "message": (
                fresh.summary if local_warning else "KI-Lauf wurde abgebrochen. Worktree und Task-Status bleiben unverändert."
            ),
            "run": fresh,
        }

    if run.started_at is None or orphaned:
        changed, fresh = _mark_execution_run_cancelled(run.id, actor=actor, queued=run.started_at is None)
        if not changed:
            return {
                "cancelled": False,
                "state": "ALREADY_FINISHED",
                "message": "Dieser KI-Lauf ist inzwischen nicht mehr in der Warteschlange.",
                "run": fresh,
            }
        return {
            "cancelled": True,
            "state": "CANCELLED",
            "message": (
                "Wartender KI-Lauf wurde abgebrochen. Task-Status bleibt unverändert."
                if run.started_at is None else "Verwaister KI-Lauf wurde abgebrochen."
            ),
            "run": fresh,
        }

    return {
        "cancelled": False,
        "state": "NO_WORKER_JOB",
        "message": "Für diesen Lauf ist auf dem Worker noch kein abbrechbarer Job bekannt. Der Lauf bleibt unverändert.",
        "run": run,
    }


@router.get("/prompts", response=List[PromptLogOut])
@allow_roles(ROLE_ADMIN)
def list_prompt_logs(request, task_id: Optional[UUID] = None, project_id: Optional[UUID] = None):
    """List recorded prompt logs and LLM metrics."""
    qs = PromptLog.objects.select_related("thread")
    if task_id:
        qs = qs.filter(task_id=task_id)
    if project_id:
        qs = qs.filter(_prompt_project_q(project_id))
    return list(qs[:100])


def _prompt_project_q(project_id):
    """Prompt gehört zum Projekt über seinen Task oder (ohne Task) über seinen Thread, z. B. Konzept-Threads."""
    return Q(task__project_id=project_id) | Q(task__isnull=True, thread__project_id=project_id)


@router.get("/prompts/search", response=PromptLogPagedOut)
@allow_roles(ROLE_ADMIN)
def search_prompt_logs(
    request,
    q: Optional[str] = None,
    purpose: Optional[str] = None,
    model_name: Optional[str] = None,
    project_id: Optional[UUID] = None,
    sort_by: Optional[str] = None,
    sort_order: Optional[str] = None,
    limit: int = 15,
    offset: int = 0,
):
    """Serverseitig paginierte & filterbare Prompt-Historie ohne Volltext-Payloads."""
    from django.db.models import Q

    safe_limit = max(1, min(limit, 100))
    safe_offset = max(0, offset)

    qs = PromptLog.objects.all()
    if project_id:
        qs = qs.filter(_prompt_project_q(project_id))
    allowed_sort = {"prompt_purpose", "model_name", "duration_ms", "created_at"}
    if sort_by in allowed_sort:
        prefix = "" if sort_order == "asc" else "-"
        qs = qs.order_by(f"{prefix}{sort_by}")
    if q and q.strip():
        term = q.strip()
        qs = qs.filter(
            Q(user_prompt__icontains=term)
            | Q(model_name__icontains=term)
            | Q(prompt_purpose__icontains=term)
        )
    if purpose and purpose.strip():
        qs = qs.filter(prompt_purpose=purpose.strip())
    if model_name and model_name.strip():
        qs = qs.filter(model_name=model_name.strip())

    total = qs.count()
    page_rows = list(
        qs.values("id", "task_id", "thread_id", "thread__title", "model_name", "prompt_purpose", "user_prompt", "tokens_used", "duration_ms", "created_at")[
            safe_offset : safe_offset + safe_limit
        ]
    )
    items = [
        PromptLogSummaryOut(
            id=r["id"],
            task_id=r["task_id"],
            thread_id=r["thread_id"],
            thread_title=r["thread__title"] or "",
            model_name=r["model_name"],
            prompt_purpose=r["prompt_purpose"],
            prompt_preview=(r["user_prompt"] or "")[:220],
            tokens_used=r["tokens_used"],
            duration_ms=r["duration_ms"],
            created_at=r["created_at"],
        )
        for r in page_rows
    ]
    models_list = list(PromptLog.objects.values_list("model_name", flat=True).distinct().order_by("model_name"))
    purposes_list = list(PromptLog.objects.values_list("prompt_purpose", flat=True).distinct().order_by("prompt_purpose"))

    return PromptLogPagedOut(
        total=total,
        limit=safe_limit,
        offset=safe_offset,
        items=items,
        available_models=[m for m in models_list if m],
        available_purposes=[p for p in purposes_list if p],
    )


def _estimate_tokens_cost_eur(model_name: str, tokens: int) -> float:
    """Schätzt Token-Kosten in EUR anhand des Modells (lokale Modelle = 0 EUR)."""
    if not tokens or tokens <= 0:
        return 0.0
    m = (model_name or "").lower()
    if any(local_kw in m for local_kw in ("ollama", "llama", "qwen", "mistral", "codellama")):
        return 0.0
    if "gemini" in m:
        rate_per_1k = 0.0015
    elif "claude" in m or "sonnet" in m or "opus" in m or "gpt" in m:
        rate_per_1k = 0.006
    else:
        rate_per_1k = 0.003
    return round((tokens / 1000.0) * rate_per_1k, 4)


def _add_tokens(current: Optional[int], value: Optional[int]) -> Optional[int]:
    """Addiert bekannte Token-Werte; ein fehlender Wert (None) macht die Summe unbekannt."""
    if current is None or value is None:
        return None
    return current + value


def _add_cost(current: Optional[float], tokens: Optional[int], model_name: str) -> Optional[float]:
    if current is None or tokens is None:
        return None
    return round(current + _estimate_tokens_cost_eur(model_name, tokens), 4)


def _token_sort_key(tokens: Optional[int]) -> int:
    return -(tokens if tokens is not None else -1)


@router.get("/projects/{project_id}/usage", response=ProjectAiUsageOut)
def get_project_ai_usage(request, project_id: UUID):
    """Aggregiert projektbezogene KI-Nutzung (Kosten, Zeit, Personen, Modelle, Zwecke)."""
    from apps.projects.models import Project

    project = get_object_or_404(Project, id=project_id)
    prompt_qs = PromptLog.objects.filter(Q(task__project_id=project_id) | Q(task__isnull=True, thread__project_id=project_id))
    run_qs = AgentExecutionRun.objects.filter(task__project_id=project_id)

    prompts = list(
        prompt_qs.values("task_id", "model_name", "prompt_purpose", "tokens_used", "duration_ms", "triggered_by", "created_at")
    )
    runs = list(
        run_qs.values("task_id", "model_name", "skill_used", "total_tokens", "total_duration_ms", "triggered_by", "created_at")
    )

    person_map: dict[str, dict] = {}
    model_map: dict[str, dict] = {}
    purpose_map: dict[str, dict] = {}
    task_ids = set()
    total_tokens: Optional[int] = 0
    total_duration_ms = 0
    total_cost: Optional[float] = 0.0
    last_activity = None

    def _touch_person(name: str):
        key = (name or "").strip() or "Unbekannt / System"
        if key not in person_map:
            person_map[key] = {
                "person": key,
                "prompts_count": 0,
                "runs_count": 0,
                "total_count": 0,
                "tokens": 0,
                "duration_ms": 0,
                "estimated_cost_eur": 0.0,
            }
        return person_map[key]

    def _touch_model(name: str):
        key = (name or "").strip() or "Unbekannt"
        if key not in model_map:
            model_map[key] = {
                "model_name": key,
                "count": 0,
                "tokens": 0,
                "duration_ms": 0,
                "estimated_cost_eur": 0.0,
            }
        return model_map[key]

    def _touch_purpose(name: str):
        key = (name or "").strip() or "CUSTOM"
        if key not in purpose_map:
            purpose_map[key] = {
                "purpose": key,
                "count": 0,
                "tokens": 0,
                "duration_ms": 0,
            }
        return purpose_map[key]

    for p in prompts:
        if p["task_id"]:
            task_ids.add(p["task_id"])
        tok = p["tokens_used"]
        dur = p["duration_ms"] or 0
        total_tokens = _add_tokens(total_tokens, tok)
        total_duration_ms += dur
        total_cost = _add_cost(total_cost, tok, p["model_name"])
        if p["created_at"] and (last_activity is None or p["created_at"] > last_activity):
            last_activity = p["created_at"]

        pe = _touch_person(p["triggered_by"])
        pe["prompts_count"] += 1
        pe["total_count"] += 1
        pe["tokens"] = _add_tokens(pe["tokens"], tok)
        pe["duration_ms"] += dur
        pe["estimated_cost_eur"] = _add_cost(pe["estimated_cost_eur"], tok, p["model_name"])

        mo = _touch_model(p["model_name"])
        mo["count"] += 1
        mo["tokens"] = _add_tokens(mo["tokens"], tok)
        mo["duration_ms"] += dur
        mo["estimated_cost_eur"] = _add_cost(mo["estimated_cost_eur"], tok, p["model_name"])

        pu = _touch_purpose(p["prompt_purpose"])
        pu["count"] += 1
        pu["tokens"] = _add_tokens(pu["tokens"], tok)
        pu["duration_ms"] += dur

    for r in runs:
        if r["task_id"]:
            task_ids.add(r["task_id"])
        tok = r["total_tokens"]
        dur = r["total_duration_ms"] or 0
        total_tokens = _add_tokens(total_tokens, tok)
        total_duration_ms += dur
        total_cost = _add_cost(total_cost, tok, r["model_name"])
        if r["created_at"] and (last_activity is None or r["created_at"] > last_activity):
            last_activity = r["created_at"]

        pe = _touch_person(r["triggered_by"])
        pe["runs_count"] += 1
        pe["total_count"] += 1
        pe["tokens"] = _add_tokens(pe["tokens"], tok)
        pe["duration_ms"] += dur
        pe["estimated_cost_eur"] = _add_cost(pe["estimated_cost_eur"], tok, r["model_name"])

        mo = _touch_model(r["model_name"])
        mo["count"] += 1
        mo["tokens"] = _add_tokens(mo["tokens"], tok)
        mo["duration_ms"] += dur
        mo["estimated_cost_eur"] = _add_cost(mo["estimated_cost_eur"], tok, r["model_name"])

        pu = _touch_purpose(f"RUN:{r['skill_used'] or 'none'}")
        pu["count"] += 1
        pu["tokens"] = _add_tokens(pu["tokens"], tok)
        pu["duration_ms"] += dur

    total_events = len(prompts) + len(runs)
    avg_duration_ms = int(total_duration_ms / total_events) if total_events > 0 else 0

    return ProjectAiUsageOut(
        project_id=project.id,
        project_name=project.name,
        total_prompts=len(prompts),
        total_runs=len(runs),
        total_tasks_with_ai=len(task_ids),
        total_tokens=total_tokens,
        total_duration_ms=total_duration_ms,
        avg_duration_ms=avg_duration_ms,
        estimated_cost_eur=round(total_cost, 4) if total_cost is not None else None,
        last_activity_at=last_activity,
        by_person=[
            ProjectAiPersonUsageOut(**v)
            for v in sorted(person_map.values(), key=lambda x: (-x["total_count"], _token_sort_key(x["tokens"])))
        ],
        by_model=[
            ProjectAiModelUsageOut(**v)
            for v in sorted(model_map.values(), key=lambda x: (-x["count"], _token_sort_key(x["tokens"])))
        ],
        by_purpose=[
            ProjectAiPurposeUsageOut(**v)
            for v in sorted(purpose_map.values(), key=lambda x: (-x["count"], _token_sort_key(x["tokens"])))
        ],
    )


# Statische Route muss vor /prompts/{prompt_id} stehen, sonst verschattet der untypisierte Pfadparameter POST /prompts/cleanup (HTTP 405).
@router.post("/prompts/cleanup", response=PromptCleanupOut)
@allow_roles(ROLE_ADMIN, message="Prompt-Logs bereinigen erfordert die Rolle ADMIN.")
def cleanup_old_prompt_logs(request):
    """Bereinigt PromptLogs älter als prompt_retention_days aus den Admin-Einstellungen."""
    from datetime import timedelta
    from django.utils import timezone
    from apps.system_settings.models import SystemSettings

    retention_days = SystemSettings.get_solo().prompt_retention_days
    if retention_days <= 0:
        return PromptCleanupOut(deleted_count=0, retention_days=0)

    cutoff = timezone.now() - timedelta(days=retention_days)
    deleted_count, _ = PromptLog.objects.filter(created_at__lt=cutoff).delete()
    return PromptCleanupOut(deleted_count=deleted_count, retention_days=retention_days)


@router.get("/prompts/{prompt_id}", response=PromptLogOut)
@allow_roles(ROLE_ADMIN)
def get_prompt_log_detail(request, prompt_id: UUID):
    """Lädt einen einzelnen PromptLog inkl. Volltext (Lazy-Loading beim Öffnen)."""
    return get_object_or_404(PromptLog, id=prompt_id)


@router.post("/claude-audit", response=ClaudeAuditOut)
@allow_roles(ROLES_ALL_WRITE)
def run_claude_audit(request, payload: ClaudeAuditIn):
    """Startet einen Audit im Hintergrund (Vier-Augen-Prinzip). Den Stand liefert GET /claude-audit/{run_id}."""
    from apps.ai_assistant import code_audit
    from apps.projects.models import Project

    run = code_audit.start(
        target_name=payload.target_name, code=payload.code_content, files=payload.files,
        description=payload.context_description or "",
        task=get_object_or_404(Task, id=payload.task_id) if payload.task_id else None,
        project=get_object_or_404(Project, id=payload.project_id) if payload.project_id else None,
        cli=payload.preferred_cli or "", actor=actor_name(request), identity=actor_identity(request),
    )
    return code_audit.view(run)


@router.get("/claude-audit/{run_id}", response=ClaudeAuditOut)
def get_claude_audit(request, run_id: UUID):
    """Stand oder Ergebnis eines Audits, auch nach einem Seitenwechsel."""
    from apps.ai_assistant import code_audit

    return code_audit.view(get_object_or_404(AgentExecutionRun, id=run_id, audit__isnull=False))
