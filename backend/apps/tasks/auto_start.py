"""Start nach der Überschneidungsprüfung (Phase 5.1).

Wer einen Task nach „In Bearbeitung“ schiebt, bevor seine Berührungsfläche bekannt ist, musste
bisher die Analyse von Hand starten, warten und den Statuswechsel dann wiederholen. Jetzt merkt
sich der Task den gewünschten Wechsel (`touch_surface["pending_start"]`), und die Analyse läuft
von selbst an. Ist das Ergebnis konfliktfrei, wechselt der Task den Status. Sonst bleibt er
stehen, und der Grund steht als Kommentar am Task und im Prüfdialog.

Der Wunsch hängt am Analyse-Lauf: Er endet mit dessen Ergebnis, auch wenn es ein Fehler ist.
Gestartet wird damit nur der Status, kein KI-Lauf und kein Git-Zugriff.
"""
import logging
from typing import Any, Dict, Optional

from django.utils import timezone

from .models import Task

logger = logging.getLogger(__name__)

PENDING_KEY = "pending_start"
NOTE_KEY = "start_note"
GUARD_NAME = "KIKokon Guard"


def auto_start_enabled() -> bool:
    from apps.system_settings.models import SystemSettings

    return bool(SystemSettings.get_solo().overlap_auto_start_enabled)


def _pending(task: Task, actor: str) -> Dict[str, Any]:
    return {
        "status": "IN_PROGRESS",
        "from_status": task.status,
        "requested_by": actor,
        "requested_at": timezone.now().isoformat(),
    }


def only_analysis_missing(state: Dict[str, Any]) -> bool:
    """Steht dem Start nur noch die fehlende Analyse im Weg? (Kein Blocker, keine Kontingentpause.)"""
    return bool(
        state.get("enabled")
        and state.get("needs_analysis")
        and not state.get("blockers")
        and not (state.get("surface") or {}).get("quota_pause")
    )


def remember_start(task: Task, actor: str = "") -> None:
    """Merkt den Startwunsch an einer bereits laufenden Analyse."""
    surface = dict(task.touch_surface or {})
    surface[PENDING_KEY] = _pending(task, actor)
    surface.pop(NOTE_KEY, None)
    task.touch_surface = surface
    task.save(update_fields=["touch_surface", "updated_at"])


def defer_start(task: Task, actor: str = "") -> bool:
    """Startet die Analyse (oder hängt sich an die laufende) und merkt den Statuswechsel.

    False, wenn das hier nicht geht: ausgeschaltet, ein anderer KI-Lauf des Tasks läuft, kein
    Analyse-Profil. Der Aufrufer meldet dann wie bisher, dass die Prüfung fehlt.
    """
    from apps.ai_assistant.models import AgentExecutionRun
    from apps.tasks.overlap import AnalysisProfileError, overlap_state, start_analysis

    if not auto_start_enabled():
        return False
    state = overlap_state(task, with_worktrees=False)
    if not only_analysis_missing(state):
        return False
    if state["surface"]["status"] == "RUNNING":
        remember_start(task, actor)
        return True
    if AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
        return False
    try:
        start_analysis(task, actor=actor, extra={PENDING_KEY: _pending(task, actor)})
    except AnalysisProfileError as exc:
        logger.info("[%s] Analyse für den gemerkten Start nicht möglich: %s", task.task_key, exc)
        return False
    return True


def is_pending(task: Task) -> bool:
    surface = task.touch_surface or {}
    return surface.get("status") == "RUNNING" and bool(surface.get(PENDING_KEY))


def _comment(task: Task, text: str) -> None:
    from apps.collaboration.models import Comment

    Comment.objects.create(
        task=task, author=None, author_name=GUARD_NAME, is_ai_agent=True, agent_name=GUARD_NAME, content=text
    )


def _stay(task: Task, reason: str) -> None:
    surface = dict(task.touch_surface or {})
    surface[NOTE_KEY] = reason[:500]
    task.touch_surface = surface
    task.save(update_fields=["touch_surface", "updated_at"])
    _comment(task, f"⏸️ **Start nicht ausgeführt:** {reason} Der Task bleibt in seiner Spalte.")


def finish_pending_start(task: Task, pending: Optional[Dict[str, Any]], analysis_ok: bool) -> bool:
    """Führt den gemerkten Statuswechsel aus, wenn nichts dagegen spricht. True = Task gestartet."""
    if not pending:
        return False
    from apps.ai_assistant.skills_registry import get_default_implementation_skill_id, is_refinement_skill
    from apps.tasks.overlap import start_block_reason
    from apps.tasks.plan_order import dependency_block_reason
    from apps.tasks.release_gate import ensure_implementation_release

    task.refresh_from_db()
    if task.status != pending.get("from_status"):
        return False  # inzwischen von Hand verschoben: Der Wunsch ist überholt
    if task.is_paused or (task.project is not None and getattr(task.project, "is_paused", False)):
        _stay(task, "Task oder Projekt ist pausiert (Not-Aus).")
        return False
    if not analysis_ok:
        error = (task.touch_surface or {}).get("error") or "ohne Ergebnis"
        _stay(task, f"Die Überschneidungsprüfung ist fehlgeschlagen ({error}).")
        return False
    try:
        ensure_implementation_release(task.release_id)
        reason = dependency_block_reason(task) or start_block_reason(task)
    except Exception as exc:  # HttpError der Release-Regel oder ein nicht erreichbarer Worker
        reason = str(exc) or exc.__class__.__name__
    if reason:
        _stay(task, reason)
        return False

    replaced = ""
    if is_refinement_skill(task.required_skill):
        replaced = task.required_skill
        task.required_skill = get_default_implementation_skill_id()
    task.status = "IN_PROGRESS"
    task.completed_at = None
    task.save(update_fields=["status", "completed_at", "required_skill", "updated_at"])
    if replaced:
        from apps.tasks.router import _announce_skill_switch

        _announce_skill_switch(task, replaced)
    who = pending.get("requested_by") or "unbekannt"
    _comment(
        task,
        f"▶️ **In Bearbeitung:** Die Überschneidungsprüfung fand keinen Konflikt. "
        f"Der von {who} angeforderte Statuswechsel wurde ausgeführt.",
    )
    return True
