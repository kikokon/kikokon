"""Automatiklauf für ein Konzept (Phase 6.2): die Tasks des Umsetzungsplans nacheinander.

Die Reihenfolge entsteht aus Planschritten, Task-Beziehungen und blockierenden Threads
(`apps.tasks.plan_order`). Für jeden Task läuft die Pipeline aus Phase 6.1; sie prüft Release,
Status, Basis und Überschneidungen vor jedem Task neu. Der Lauf hält, sobald ein Task hält –
spätestens vor „PR mergen“. Erst wenn der Mensch gemergt hat, kommt der nächste Task.
"""
import time
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.db import IntegrityError, close_old_connections
from django.db.models import Q
from django.utils import timezone

from apps.ai_assistant import automation, maintenance
from apps.ai_assistant.automation import NEXT, STOP, WAIT, AutomationError
from apps.ai_assistant.models import AutomationRun, ConceptAutomationRun, task_control_conflict
from apps.notifications import service as notifications
from apps.tasks.models import Task
from apps.tasks.plan_order import concept_tasks, is_settled, waiting_for

logger = automation.logger

OPEN_STATES = AutomationRun.OPEN_STATES
ACTION_LABELS = {
    "resume": "Erneut prüfen und fortsetzen",
    "skip_task": "Diesen Task überspringen",
    "cancel": "Automatiklauf abbrechen",
}
CHECKPOINTS = [
    "Vor jedem Task prüft KIKokon Release, Status, Basis und offene Überschneidungen neu.",
    "Nach jedem Task: Halt vor „PR mergen“. Erst nach Ihrem Merge beginnt der nächste Task.",
    "Der Lauf hält außerdem bei Fehlern, Konflikten, fehlendem Testnachweis und offenen Entscheidungen.",
    "Test-Bereitstellung und Prod-Promotion löst der Lauf nie aus.",
]


# ---------------------------------------------------------------------------
# Reihenfolge und Vorschau
# ---------------------------------------------------------------------------

def _task_note(task: Task) -> str:
    """Grund, warum der Lauf an diesem Task anhalten würde ("" = startklar)."""
    from apps.tasks.release_gate import ReleaseRequiredError, ensure_implementation_release

    if automation.open_run_for(task) is not None:
        return ""  # ein offener Lauf des Tasks wird übernommen
    reason = automation.start_block_reason(task)
    if reason:
        return reason
    try:
        ensure_implementation_release(task.release_id)
    except ReleaseRequiredError as exc:
        return str(exc)
    return ""


def _is_concept(thread) -> bool:
    return getattr(thread, "thread_kind", "") == "CONCEPT"


def open_run_for(thread) -> Optional[ConceptAutomationRun]:
    return ConceptAutomationRun.objects.filter(thread=thread, state__in=OPEN_STATES).first()


def start_block_reason(thread, tasks: Optional[List[Task]] = None) -> Optional[str]:
    if reason := automation.automation_pause_reason():
        return reason
    if not _is_concept(thread):
        return "Der Automatiklauf fürs Konzept geht nur an einem Konzept-Thread."
    if open_run_for(thread) is not None:
        return "Für dieses Konzept läuft bereits ein Automatiklauf."
    if thread.is_paused or getattr(thread.project, "is_paused", False):
        return "Konzept oder Projekt ist pausiert (Not-Aus)."
    tasks = concept_tasks(thread) if tasks is None else tasks
    if not tasks:
        return "Aus diesem Konzept sind noch keine Tasks abgeleitet."
    if all(is_settled(t) for t in tasks):
        return "Alle Tasks dieses Konzepts sind bereits erledigt."
    return None


def preview(thread) -> Dict[str, Any]:
    """„Automatiklauf vorbereiten“: Reihenfolge, Ziel-Release, Worker-Profil und Freigabepunkte."""
    from apps.ai_assistant.worker_service import WorkerService

    tasks = concept_tasks(thread)
    run = open_run_for(thread) or ConceptAutomationRun.objects.filter(thread=thread).first()
    skipped = set((run.context or {}).get("skipped") or []) if run and run.state in OPEN_STATES else set()
    rows: List[Dict[str, Any]] = []
    releases: Dict[Any, Dict[str, Any]] = {}
    warnings: List[str] = []
    next_marked = False
    for task in tasks:
        settled = is_settled(task)
        waits = [] if settled else waiting_for(task)
        note = "" if settled else _task_note(task)
        if settled:
            state = "done"
        elif str(task.id) in skipped:
            state = "skipped"
        elif note:
            state = "attention"
        elif waits:
            state = "waiting"
        elif not next_marked:
            state, next_marked = "next", True
        else:
            state = "queued"
        if task.release_id and not settled:
            entry = releases.setdefault(
                task.release_id,
                {
                    "id": str(task.release_id), "version": task.release.version, "title": task.release.title,
                    "status": task.release.status, "target_branch": task.release.target_branch or "main",
                    "task_count": 0,
                },
            )
            entry["task_count"] += 1
        if state == "attention":
            warnings.append(f"{task.task_key or task.title}: {note}")
        rows.append(
            {
                "task_id": str(task.id),
                "task_key": task.task_key,
                "title": task.title,
                "thread_key": task.thread.thread_key if task.thread else "",
                "plan_step": task.plan_step,
                "plan_key": task.plan_key,
                "status": task.status,
                "task_kind": task.task_kind,
                "release_version": task.release.version if task.release_id else "",
                "waiting_for": waits,
                "state": state,
                "note": note,
            }
        )
    profile, adapter, error = WorkerService().resolve_cli_profile("default", "IMPLEMENTATION")
    if error:
        warnings.append(f"Worker-Profil für die Umsetzung: {error}")
    reason = start_block_reason(thread, tasks)
    from apps.ai_assistant.parallel_runs import other_runs_for_concept

    return {
        "thread_id": str(thread.id),
        "thread_key": thread.thread_key,
        "title": thread.title,
        "can_start": reason is None,
        "block_reason": reason or "",
        "default_profile": {
            "id": str((profile or {}).get("id") or adapter or ""),
            "name": str((profile or {}).get("name") or adapter or ""),
        },
        "releases": list(releases.values()),
        "tasks": rows,
        "open_count": sum(1 for r in rows if r["state"] != "done"),
        "checkpoints": CHECKPOINTS,
        "warnings": warnings,
        "run": serialize(run) if run else None,
        "parallel_runs": other_runs_for_concept(thread),
    }


# ---------------------------------------------------------------------------
# Zustand speichern
# ---------------------------------------------------------------------------

def _log(run: ConceptAutomationRun, note: str, kind: str = "INFO") -> None:
    history = list(run.history or [])
    history.append({"at": timezone.now().isoformat(), "kind": kind, "note": note[:600]})
    run.history = history[-automation.HISTORY_MAX:]


def _commit(run: ConceptAutomationRun) -> bool:
    return bool(
        ConceptAutomationRun.objects.filter(pk=run.pk, state="ACTIVE").update(
            current_task=run.current_task, current_run=run.current_run, context=run.context, history=run.history,
            updated_at=timezone.now(),
        )
    )


# Halt-Codes, die nur den Halt des Task-Laufs weitergeben (keine eigene Benachrichtigung, TW-412)
MIRRORED_HALT_CODES = frozenset({"TASK"})


def _halt(run: ConceptAutomationRun, code: str, reason: str, actions: List[str]) -> str:
    run.state, run.halt_code = "HALTED", code
    run.halt_reason = (reason or "").strip()[:2000]
    run.halt_actions = [a for a in actions if a != "cancel"] + ["cancel"]
    _log(run, f"Halt: {run.halt_reason}", "HALT")
    halted = ConceptAutomationRun.objects.filter(pk=run.pk, state="ACTIVE").update(
        state="HALTED", halt_code=code, halt_reason=run.halt_reason, halt_actions=run.halt_actions,
        current_task=run.current_task, current_run=run.current_run, context=run.context, history=run.history,
        updated_at=timezone.now(),
    )
    if halted and code not in MIRRORED_HALT_CODES:  # gespiegelte Halts meldet bereits der Task-Lauf
        notifications.emit("halt", run, code=code, text=run.halt_reason, aktionen=run.halt_actions)
    return STOP


def _finish(run: ConceptAutomationRun, note: str) -> str:
    run.state = "DONE"
    _log(run, note, "DONE")
    done = ConceptAutomationRun.objects.filter(pk=run.pk, state__in=OPEN_STATES).update(
        state="DONE", halt_code="", halt_reason="", halt_actions=[], current_task=None, current_run=None,
        context=run.context, history=run.history, finished_at=timezone.now(), updated_at=timezone.now(),
    )
    if done:
        notifications.halt_ended(run, "erledigt")
        run.current_task = None
        notifications.emit("fertig", run, code="DONE", text=note, gruppe="info")
    return STOP


# ---------------------------------------------------------------------------
# Schritte
# ---------------------------------------------------------------------------

def _label(task: Optional[Task]) -> str:
    return (task.task_key or task.title[:40]) if task else "Task"


@maintenance.automation_step
def step(run: ConceptAutomationRun) -> str:
    """Ein Schritt: laufenden Task-Lauf beobachten oder den nächsten Task starten."""
    if run.state != "ACTIVE":
        return STOP
    thread = run.thread
    if thread.is_paused or getattr(thread.project, "is_paused", False):
        return _halt(run, "PAUSED", "Konzept oder Projekt ist pausiert (Not-Aus).", ["resume"])
    try:
        return _step(run, thread)
    except Exception as exc:  # ein Fehler hält den Lauf an, statt ihn still zu beenden
        logger.exception("[Automatiklauf Konzept %s] Schritt fehlgeschlagen", run.id)
        return _halt(run, "ERROR", f"Unerwarteter Fehler: {exc}", ["resume"])


def _step(run: ConceptAutomationRun, thread) -> str:
    child = run.current_run
    if child is not None:
        child = automation.refresh(child)
        label = _label(run.current_task)
        if child.state == "ACTIVE":
            return WAIT
        if child.state == "HALTED":
            return _halt(run, "TASK", f"{label}: {child.halt_reason}", ["resume", "skip_task"])
        if child.state == "CANCELLED":
            run.current_run = None
            return _halt(
                run, "TASK_CANCELLED", f"{label}: Der Automatiklauf des Tasks wurde abgebrochen.",
                ["resume", "skip_task"],
            )
        _log(run, f"{label} ist abgeschlossen.", "TASK_DONE")
        run.current_run = None
        run.current_task = None
        if not _commit(run):
            return STOP

    ctx = dict(run.context or {})
    skipped = set(ctx.get("skipped") or [])
    tasks = concept_tasks(thread)
    open_tasks = [t for t in tasks if not is_settled(t) and str(t.id) not in skipped]
    if not open_tasks:
        note = "Alle Tasks des Konzepts sind erledigt."
        if skipped:
            note = f"Alle übrigen Tasks sind erledigt ({len(skipped)} übersprungen)."
        return _finish(run, note)

    task = open_tasks[0]
    conflict = task_control_conflict(task, exclude=run)
    if conflict:
        run.current_task = None
        return _halt(run, "TASK_CONFLICT", f"{_label(task)}: {conflict}", ["resume", "skip_task"])
    run.current_task = task
    waits = waiting_for(task)
    if waits:
        return _halt(
            run, "WAITING", f"{_label(task)} wartet auf {', '.join(waits)}. Der Plan sieht diese zuerst vor.",
            ["resume", "skip_task"],
        )
    child = automation.open_run_for(task)
    if child is None:
        try:
            child = automation.start_run(
                task, actor=run.triggered_by, profile_id=run.profile_id, only_profile=run.only_profile
            )
        except AutomationError as exc:
            return _halt(run, "TASK_START", f"{_label(task)}: {exc}", ["resume", "skip_task"])
        _log(run, f"{_label(task)}: Automatiklauf gestartet.", "TASK_START")
    else:
        _log(run, f"{_label(task)}: laufender Automatiklauf übernommen.", "TASK_START")
    run.current_run = child
    return NEXT if _commit(run) else STOP


def _load(run_id) -> Optional[ConceptAutomationRun]:
    return (
        ConceptAutomationRun.objects.select_related("thread__project", "current_task", "current_run")
        .filter(id=run_id)
        .first()
    )


def advance(run_id, max_steps: int = 10) -> str:
    outcome = STOP
    for _ in range(max_steps):
        run = _load(run_id)
        if run is None:
            return STOP
        outcome = step(run)
        if outcome != NEXT:
            break
    return outcome


def _drive(run_id, token: str) -> None:
    close_old_connections()
    try:
        while True:
            claimed = ConceptAutomationRun.objects.filter(id=run_id, state="ACTIVE", driver_token=token).update(
                heartbeat_at=timezone.now()
            )
            if not claimed:
                return
            if advance(run_id) != WAIT:
                return
            time.sleep(automation.POLL_SECONDS)
    except Exception:
        logger.exception("[Automatiklauf Konzept %s] Treiber beendet", run_id)
    finally:
        close_old_connections()


def _spawn(run: ConceptAutomationRun) -> None:
    token = uuid.uuid4().hex
    ConceptAutomationRun.objects.filter(pk=run.pk).update(driver_token=token, heartbeat_at=timezone.now())
    run.driver_token = token
    automation.run_in_background(_drive, run.id, token)


def resume_orphaned_runs() -> int:
    """Nimmt aktive Konzept-Läufe ohne Treiber wieder auf und weckt Läufe, deren Task weitergekommen ist."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=automation.RESUME_AFTER_SECONDS)
    candidates = (
        ConceptAutomationRun.objects.filter(state="ACTIVE")
        .filter(Q(heartbeat_at__isnull=True) | Q(heartbeat_at__lt=cutoff))
        .values_list("id", "heartbeat_at")
    )
    resumed = 0
    for run_id, heartbeat in list(candidates):
        token = uuid.uuid4().hex
        claimed = ConceptAutomationRun.objects.filter(id=run_id, state="ACTIVE", heartbeat_at=heartbeat).update(
            heartbeat_at=now, driver_token=token
        )
        if claimed:
            automation.run_in_background(_drive, run_id, token)
            resumed += 1
    return resumed + wake_waiting_runs()


def wake_waiting_runs(task_id=None) -> int:
    """Hält ein Konzept-Lauf an seinem Task und dieser läuft wieder oder ist fertig: weiter."""
    waiting = ConceptAutomationRun.objects.filter(state="HALTED", halt_code="TASK").select_related("current_run")
    if task_id is not None:
        waiting = waiting.filter(current_task_id=task_id)
    woken = 0
    for run in waiting:
        child = run.current_run
        if child is not None and automation.refresh(child).state == "HALTED":
            continue
        changed = ConceptAutomationRun.objects.filter(pk=run.pk, state="HALTED", halt_code="TASK").update(
            state="ACTIVE", halt_code="", halt_reason="", halt_actions=[], updated_at=timezone.now()
        )
        if changed:
            _spawn(run)
            woken += 1
    return woken


# ---------------------------------------------------------------------------
# Start und Aktionen
# ---------------------------------------------------------------------------

def start_run(
    thread, *, actor: str = "", profile_id: str = "", only_profile: bool = False, confirm_parallel: bool = False,
) -> ConceptAutomationRun:
    from apps.ai_assistant.parallel_runs import ParallelAutomationRunError, other_runs_for_concept

    reason = start_block_reason(thread)
    if reason:
        raise AutomationError(reason)
    profile_id = (profile_id or "").strip()
    if profile_id:
        from apps.ai_assistant.worker_service import WorkerService

        _profile, _adapter, error = WorkerService().resolve_cli_profile(profile_id, "IMPLEMENTATION")
        if error:
            raise AutomationError(error)
    if not confirm_parallel:
        others = other_runs_for_concept(thread)
        if others:
            raise ParallelAutomationRunError(others)
    try:
        run = automation.create_automation_run(
            ConceptAutomationRun,
            thread=thread,
            profile_id=profile_id,
            only_profile=bool(only_profile and profile_id),
            triggered_by=actor,
            history=[{
                "at": timezone.now().isoformat(), "kind": "START",
                "note": f"Automatiklauf fürs Konzept gestartet von {actor or 'unbekannt'}.",
            }],
        )
    except IntegrityError:
        raise AutomationError("Für dieses Konzept läuft bereits ein Automatiklauf.")
    _spawn(run)
    return run


def _checked_profile(profile_id: str) -> str:
    """Prüft ein gewähltes Worker-Profil (leer = Route „Umsetzung“) und gibt seinen Anzeigenamen zurück."""
    return automation.validate_profile(profile_id, "IMPLEMENTATION")[2]


def _profile_name(profile_id: str) -> str:
    return automation.profile_name(profile_id, "IMPLEMENTATION")


def apply_action(
    run: ConceptAutomationRun, action: str, actor: str = "", *,
    profile_id: Optional[str] = None, only_profile: bool = False,
) -> ConceptAutomationRun:
    """Beantwortet einen Halt. `profile_id` (None = unverändert, leer = Route) wechselt dabei das Worker-Profil."""
    action = (action or "").strip()
    if action not in ACTION_LABELS:
        raise AutomationError("Unbekannte Aktion.")
    if run.state not in OPEN_STATES:
        raise AutomationError("Der Automatiklauf ist bereits beendet.")
    if action == "cancel":
        _log(run, f"Abgebrochen von {actor or 'unbekannt'}. Ein laufender Task-Lauf bleibt, wie er ist.", "CANCEL")
        ConceptAutomationRun.objects.filter(pk=run.pk, state__in=OPEN_STATES).update(
            state="CANCELLED", halt_actions=[], history=run.history, finished_at=timezone.now(),
            updated_at=timezone.now(),
        )
        run.refresh_from_db()
        notifications.halt_ended(run, "abgebrochen")
        return run
    if run.state != "HALTED" or action not in (run.halt_actions or []):
        raise AutomationError("Diese Aktion passt nicht zum aktuellen Halt.")
    ctx = dict(run.context or {})
    updates: Dict[str, Any] = {}
    if action == "skip_task":
        if run.current_task_id:
            ctx["skipped"] = sorted(set(ctx.get("skipped") or []) | {str(run.current_task_id)})
        updates = {"current_task": None, "current_run": None}
    if profile_id is not None:
        new_id = profile_id.strip()
        new_only = bool(only_profile and new_id)
        new_name = _checked_profile(new_id)
        if (new_id, new_only) != (run.profile_id, run.only_profile):
            old_name = _profile_name(run.profile_id)
            suffix = " (nur dieses Profil)" if new_only else ""
            _log(run, f"Worker-Profil gewechselt: {old_name} → {new_name}{suffix} ({actor or 'unbekannt'}).", "PROFILE")
            updates.update(profile_id=new_id, only_profile=new_only)
    _log(run, f"{ACTION_LABELS[action]} ({actor or 'unbekannt'}).", "ACTION")
    changed = ConceptAutomationRun.objects.filter(pk=run.pk, state="HALTED", halt_code=run.halt_code).update(
        state="ACTIVE", halt_code="", halt_reason="", halt_actions=[], context=ctx, history=run.history,
        updated_at=timezone.now(), **updates,
    )
    if not changed:
        raise AutomationError("Der Halt wurde inzwischen schon beantwortet.")
    run.refresh_from_db()
    notifications.halt_ended(run, "fortgesetzt")
    _spawn(run)
    return run


def serialize(run: ConceptAutomationRun) -> Dict[str, Any]:
    task = run.current_task
    child = run.current_run
    return {
        "id": run.id,
        "thread_id": run.thread_id,
        "state": run.state,
        "profile_id": run.profile_id,
        "only_profile": run.only_profile,
        "current_task_id": task.id if task else None,
        "current_task_key": task.task_key if task else "",
        "current_task_title": task.title if task else "",
        "current_step_label": automation.STEP_LABELS.get(child.step, "") if child else "",
        "halt_code": run.halt_code,
        "halt_reason": run.halt_reason,
        "wait_reason": maintenance.run_wait_reason(run, child.execution_run if child else None),
        "halt_actions": [{"id": a, "label": ACTION_LABELS.get(a, a)} for a in (run.halt_actions or [])],
        "skipped_task_ids": list((run.context or {}).get("skipped") or []),
        "history": list(run.history or []),
        "triggered_by": run.triggered_by,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "finished_at": run.finished_at,
    }
