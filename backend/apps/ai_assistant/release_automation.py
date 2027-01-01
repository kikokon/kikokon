"""Automatiklauf für ein Release (TW-343): die offenen Release-Tasks nacheinander.

Die Reihenfolge ist die gespeicherte Release-Reihenfolge; offene Vorgänger (Task-Beziehung
„blockiert“, blockierende Threads) kommen immer zuerst (`apps.tasks.plan_order.release_merge_order`).
Für jeden Task läuft die Task-Pipeline (`automation.start_run`). Ein schon offener Task-Lauf wird
übernommen, ein laufender KI-Lauf abgewartet und ein vorhandener Pull-Request nach seinem Zustand
in Forgejo behandelt – so entstehen weder doppelte CLI-Läufe noch doppelte PRs.

Der Lauf hält mit sichtbarem Grund bei Konflikten, Rückfragen, Not-Aus, Kontingentpausen und
Pausenwunsch. Vor „PR mergen“ entscheidet die Merge-Regel des Laufs (TW-345): `MANUAL` hält und wartet
auf den PO; `AUTO_AFTER_CI` mergt über die vorhandene Task-Merge-Aktion (gemeinsame PR-Sperre,
Freigabe-, Release-, Konflikt- und CI-Prüfung) genau den aktuell freigegebenen, mergefähigen PR.
Ein in Forgejo gemergter PR wird erkannt und übernommen. Der Lauf löst weder Test- noch
Prod-Deployment aus. Statusabfragen (`status`, `serialize`) lesen nur und starten nichts.

Nach dem Merge (TW-344) beginnt der nächste Task erst, wenn ein grüner Build des Zielbranches im
Repository des Tasks nachweislich den Merge-Commit enthält (Zielbranch-Gate, `context["build_gate"]`).

Laufsteuerung (TW-346): Eine Laufgrenze (`target_task`) hält den Lauf nach dem Zieltask und dessen
Zielbranch-Gate an (`TARGET_REACHED`); „Fortsetzen“ kann die Grenze ändern oder aufheben. Ein
Pausenwunsch (`pause_requested`) ist gespeichert, lässt den laufenden Task zu Ende laufen und verhindert
den Start des nächsten Tasks – auch nach Webhooks und Neustarts, bis der PO fortsetzt. Entfernte oder
gelöschte Zieltasks (`TARGET_REMOVED`) und aus dem Release genommene aktuelle Tasks (`TASK_REMOVED`) halten
mit Grund; neue oder entfernte Release-Tasks werden im Verlauf vermerkt.
"""
import time
import uuid
from datetime import timedelta
from urllib.parse import urlsplit
from typing import Any, Dict, List, Optional

from django.db import IntegrityError, close_old_connections
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.ai_assistant import automation, maintenance
from apps.ai_assistant.automation import NEXT, STOP, WAIT, AutomationError
from apps.ai_assistant.models import (
    AgentExecutionRun,
    AutomationRun,
    ReleaseAutomationRun,
    task_control_conflict,
)
from apps.notifications import service as notifications
from apps.tasks.models import Task
from apps.tasks.plan_order import dependency_block_reason, is_settled, release_merge_order, release_tasks

logger = automation.logger

OPEN_STATES = AutomationRun.OPEN_STATES
ACTION_LABELS = {
    "resume": "Erneut prüfen und fortsetzen",
    "skip_task": "Diesen Task überspringen",
    "accept_no_ci": "Bestätigen und ohne Forgejo-CI fortsetzen",
    "cancel": "Automatiklauf abbrechen",
}
# Halte, an denen „Fortsetzen“ nur mit geänderter Laufgrenze weiterführt
TARGET_HALTS = ("TARGET_REACHED", "TARGET_REMOVED")
# Halt des Task-Laufs → sichtbarer Haltegrund des Release-Laufs
CHILD_HALTS = {
    "QUESTION": ("QUESTION", "Rückfrage der KI (auch im Posteingang)"),
    "QUOTA": ("QUOTA", "Kontingentpause"),
    "CONFLICT": ("CONFLICT", "Konflikt"),
    "PAUSED": ("PAUSED", "Not-Aus"),
    "MERGE_READY": ("MERGE", "Wartet auf „PR mergen“ durch den PO"),
    "APPROVAL_STALE": ("MERGE", "PR-Freigabe veraltet"),
    "MERGE_BLOCKED": ("MERGE", "Merge gesperrt"),
    "WORKTREE_CHANGED": ("MERGE", "Worktree geändert"),
    "WORKTREE_UNAVAILABLE": ("MERGE", "Merge gesperrt"),
    "WORKTREE_BUSY": ("MERGE", "KI-Lauf aktiv"),
    "CHECK_BLOCKED": ("CHECK_BLOCKED", "Prüfaufgabe nicht erfüllt"),
    "INCIDENT": ("INCIDENT", "Zwischenfall im KI-Lauf"),
    "RUN_CANCELLED": ("RUN_CANCELLED", "KI-Lauf abgebrochen"),
}
AUTO_MERGE_ACTOR = "Release-Automatiklauf (automatischer Merge)"
CHECKPOINTS = [
    "Die Tasks laufen in der gespeicherten Release-Reihenfolge; offene Vorgänger kommen immer zuerst.",
    "Mit Zieltask hält der Lauf nach diesem Task und dessen Zielbranch-Build an; „Fortsetzen“ kann die "
    "Grenze ändern oder aufheben.",
    "„Anhalten“ lässt den laufenden Task zu Ende laufen und startet keinen weiteren; die Pause gilt bis "
    "zum Fortsetzen, auch nach Webhooks und Neustarts.",
    "Nach jedem Task: Halt vor „PR mergen“ – außer bei ausdrücklich gewähltem automatischem Merge. "
    "Erst nach dem Merge beginnt der nächste Task.",
    "Der automatische Merge mergt nur den aktuell freigegebenen, mergefähigen PR mit grüner CI; "
    "geänderte PR-Stände, fehlende Freigaben, Release-Sperren und Konflikte halten den Lauf an.",
    "Nach dem Merge wartet der Lauf auf einen grünen Build des Zielbranches, der den Merge-Commit enthält.",
    "Der Lauf hält bei Konflikten, Rückfragen, Not-Aus, Kontingentpausen und Fehlern mit sichtbarem Grund.",
    "Während des Laufs entstandene Folgetasks kommen ans Ende der Release-Reihenfolge und laufen mit; "
    "nötige Schärfungen und unpassende Anwendungen halten zur PO-Entscheidung.",
    "Test-Bereitstellung und Prod-Promotion löst der Lauf nie aus.",
]


# ---------------------------------------------------------------------------
# Reihenfolge
# ---------------------------------------------------------------------------

def ordered_tasks(run_or_release, target_task_id=None) -> List[Task]:
    """Tasks des Laufs in Abarbeitungsreihenfolge, bei einem Zieltask bis einschließlich zu diesem."""
    release = getattr(run_or_release, "release", run_or_release)
    if isinstance(run_or_release, ReleaseAutomationRun):
        target_task_id = run_or_release.target_task_id
    tasks = release_merge_order(release_tasks(release))
    if target_task_id is not None:
        ids = [t.id for t in tasks]
        if target_task_id in ids:
            tasks = tasks[: ids.index(target_task_id) + 1]
    return tasks


def _owner_paused(release) -> bool:
    owner = release.project or release.application
    return bool(getattr(owner, "is_paused", False))


def open_run_for(release) -> Optional[ReleaseAutomationRun]:
    return ReleaseAutomationRun.open_run_for(release)


# ---------------------------------------------------------------------------
# Laufgrenze und Release-Zuordnung (TW-346)
# ---------------------------------------------------------------------------

def _target_note(task: Optional[Task]) -> Dict[str, str]:
    """Merkzettel zum Zieltask: Damit bleibt er auch nach dem Löschen (FK → NULL) benennbar."""
    if task is None:
        return {}
    return {"id": str(task.id), "key": task.task_key or "", "title": task.title or ""}


def _target_problem(run: ReleaseAutomationRun) -> str:
    """Grund, warum die gespeicherte Laufgrenze nicht mehr gilt (leer = in Ordnung)."""
    note = (run.context or {}).get("target") or {}
    if run.target_task_id is None:
        if note.get("id"):
            return (
                f"Der Zieltask {note.get('key') or note.get('title') or note['id']} wurde gelöscht. "
                "Bitte einen neuen Zieltask wählen oder die Grenze aufheben."
            )
        return ""
    target = Task.objects.select_related("release").filter(pk=run.target_task_id).first()
    if target is None:
        return ""
    if target.release_id != run.release_id:
        where = f"jetzt Release {target.release.version or target.release.title}" if target.release else "keinem Release"
        return (
            f"Der Zieltask {_label(target)} gehört nicht mehr zu diesem Release ({where} zugeordnet). "
            "Bitte einen neuen Zieltask wählen oder die Grenze aufheben."
        )
    return ""


def _open_tasks(release, target_task_id, skipped) -> List[Task]:
    tasks = ordered_tasks(release, target_task_id)
    return [t for t in tasks if not is_settled(t) and str(t.id) not in skipped]


def _note_release_changes(run: ReleaseAutomationRun) -> None:
    """Vergleicht die Tasks des Releases mit dem letzten Stand und vermerkt Zu- und Abgänge im Verlauf."""
    tasks = {str(t.id): t for t in release_tasks(run.release)}
    ctx = dict(run.context or {})
    known = ctx.get("task_ids")
    if known is not None and set(known) != set(tasks):
        parts = []
        added = [_label(tasks[i]) for i in tasks if i not in known]
        if added:
            parts.append("neu: " + ", ".join(added))
        removed = [i for i in known if i not in tasks]
        if removed:
            keys = {str(t.id): _label(t) for t in Task.objects.filter(id__in=removed)}
            parts.append("entfernt: " + ", ".join(keys.get(i, "gelöschter Task") for i in removed))
        _log(run, "Release-Zuordnung geändert (" + "; ".join(parts) + ").", "RELEASE_CHANGED")
    ctx["task_ids"] = sorted(tasks)
    run.context = ctx


def _register_followups(run: ReleaseAutomationRun) -> List[str]:
    """Nimmt seit dem Start entstandene KI-Folgetasks der Release-Tasks in den Lauf auf (TW-348).

    Folgetasks im Release stehen schon am Ende der Release-Reihenfolge und laufen regulär mit; das wird
    einmal im Verlauf vermerkt. Folgetasks außerhalb des Releases (unzulässige Anwendungszuordnung) liefern
    je eine Zeile für den Halt zur PO-Entscheidung. Jeder Folgetask wird nur einmal behandelt. Läuft im
    Treiber, damit der gespeicherte Laufkontext nicht mit dem Anlegen der Folgetasks konkurriert.
    """
    from apps.ai_assistant.followups import FOLLOWUP_TAG
    from apps.tasks.models import TaskLink

    ctx = dict(run.context or {})
    known = dict(ctx.get("followups") or {})
    sources = Q(source_task__release_id=run.release_id) | Q(source_task_id__in=list((ctx.get("finished") or {})))
    links = (
        TaskLink.objects.filter(sources, link_type="RELATES_TO", target_task__created_at__gte=run.created_at)
        .exclude(target_task_id__in=list(known))
        .select_related("source_task", "target_task__release", "target_task__application")
        .order_by("target_task__created_at")
    )
    decisions = []
    for link in links:
        task = link.target_task
        if FOLLOWUP_TAG not in (task.tags or []) or str(task.id) in known:
            continue
        origin = _label(link.source_task)
        if task.release_id == run.release_id:
            known[str(task.id)] = "refinement" if task.status == "REFINEMENT" else "queued"
            note = (
                "braucht eine Schärfung; der Lauf hält, sobald er an der Reihe ist" if task.status == "REFINEMENT"
                else "wird mit abgearbeitet"
            )
            _log(run, f"Folgetask {_label(task)} aus {origin} am Ende der Release-Reihenfolge ergänzt ({note}).",
                 "FOLLOWUP")
            continue
        known[str(task.id)] = "decision"
        app = task.application.name if task.application else "ohne Anwendung"
        where = f"Release {task.release.version or task.release.title}" if task.release else "ohne Release"
        decisions.append(f"- {_label(task)} „{task.title}“ aus {origin}: Anwendung „{app}“ passt nicht zu diesem "
                         f"Release ({where} angelegt).")
        _log(run, f"Folgetask {_label(task)} aus {origin} passt nicht zum Release ({app}).", "FOLLOWUP")
    if known != (ctx.get("followups") or {}):
        ctx["followups"] = known
        run.context = ctx
    return decisions


# ---------------------------------------------------------------------------
# Zustand speichern
# ---------------------------------------------------------------------------

def _log(run: ReleaseAutomationRun, note: str, kind: str = "INFO") -> None:
    history = list(run.history or [])
    history.append({"at": timezone.now().isoformat(), "kind": kind, "note": note[:600]})
    run.history = history[-automation.HISTORY_MAX:]


def _commit(run: ReleaseAutomationRun) -> bool:
    return bool(
        ReleaseAutomationRun.objects.filter(pk=run.pk, state="ACTIVE").update(
            current_task=run.current_task, current_run=run.current_run, context=run.context, history=run.history,
            progress=run.progress, updated_at=timezone.now(),
        )
    )


def _halt(
    run: ReleaseAutomationRun, code: str, reason: str, actions: List[str], *, child: Optional[AutomationRun] = None,
) -> str:
    """Hält an. `child` = der Halt kommt von diesem Task-Lauf; geht er weiter, wacht der Release-Lauf auf."""
    uncut = child is not None and child.halt_code in automation.UNCUT_HALT_CODES
    run.state, run.halt_code = "HALTED", code
    run.halt_reason = (reason or "").strip()[:None if uncut else 2000]
    run.halt_actions = [a for a in actions if a != "cancel"] + ["cancel"]
    ctx = dict(run.context or {})
    if child:
        ctx["child_halt"] = automation.halt_ref(child)
    else:
        ctx.pop("child_halt", None)
    run.context = ctx
    _log(run, f"Halt: {run.halt_reason}", "HALT")
    halted = ReleaseAutomationRun.objects.filter(pk=run.pk, state="ACTIVE").update(
        state="HALTED", halt_code=code, halt_reason=run.halt_reason, halt_actions=run.halt_actions,
        current_task=run.current_task, current_run=run.current_run, context=run.context, history=run.history,
        progress=run.progress, updated_at=timezone.now(),
    )
    if halted and not child:  # gespiegelte Halts meldet bereits der Task-Lauf
        notifications.emit("halt", run, code=code, text=run.halt_reason, aktionen=run.halt_actions)
    return STOP


def _finish(run: ReleaseAutomationRun, note: str) -> str:
    run.state = "DONE"
    _log(run, note, "DONE")
    done = ReleaseAutomationRun.objects.filter(pk=run.pk, state__in=OPEN_STATES).update(
        state="DONE", halt_code="", halt_reason="", halt_actions=[], current_task=None, current_run=None,
        pause_requested=False, context=run.context, history=run.history, progress=run.progress,
        finished_at=timezone.now(), updated_at=timezone.now(),
    )
    if done:
        notifications.halt_ended(run, "erledigt")
        run.current_task = None
        notifications.emit("fertig", run, code="DONE", text=note, gruppe="info")
    return STOP


def _progress(run: ReleaseAutomationRun, tasks: List[Task], skipped) -> Dict[str, Any]:
    return {
        "done": sum(1 for t in tasks if is_settled(t)),
        "total": len(tasks),
        "skipped": sorted(skipped),
    }


# ---------------------------------------------------------------------------
# Schritte
# ---------------------------------------------------------------------------

def _label(task: Optional[Task]) -> str:
    return (task.task_key or task.title[:40]) if task else "Task"


@maintenance.automation_step
def step(run: ReleaseAutomationRun) -> str:
    """Ein Schritt: laufenden Task-Lauf beobachten oder den nächsten Task starten."""
    if run.state != "ACTIVE":
        return STOP
    if _owner_paused(run.release):
        return _halt(run, "PAUSED", "Projekt oder Anwendung ist pausiert (Not-Aus).", ["resume"])
    try:
        return _step(run)
    except Exception as exc:  # ein Fehler hält den Lauf an, statt ihn still zu beenden
        logger.exception("[Automatiklauf Release %s] Schritt fehlgeschlagen", run.id)
        return _halt(run, "ERROR", f"Unerwarteter Fehler: {exc}", ["resume"])


def _observe_child(run: ReleaseAutomationRun, child: AutomationRun) -> Optional[str]:
    """Beobachtet den Task-Lauf. None = er ist fertig, der nächste Task ist dran."""
    child = automation.refresh(child)
    label = _label(run.current_task)
    if child.state == "ACTIVE":
        return WAIT
    note = ""
    if child.state == "HALTED" and child.step == "MERGE":
        child, note = _settle_merge_halt(run, child)
    if child.state == "HALTED":
        code, prefix = CHILD_HALTS.get(child.halt_code, ("TASK", ""))
        reason = f"{prefix}: {child.halt_reason}" if prefix else child.halt_reason
        if note:
            reason += f"\n{note}"
        return _halt(run, code, f"{label}: {reason}", ["resume", "skip_task"], child=child)
    if child.state == "CANCELLED":
        run.current_run = None
        return _halt(
            run, "TASK_CANCELLED", f"{label}: Der Automatiklauf des Tasks wurde abgebrochen.", ["resume", "skip_task"],
        )
    ctx = dict(run.context or {})
    if run.current_task_id:
        ctx["finished"] = {**(ctx.get("finished") or {}), str(run.current_task_id): str(child.id)}
    run.context = ctx
    _log(run, f"{label} ist abgeschlossen.", "TASK_DONE")
    run.current_run = None
    # Ein gemergter Task bleibt aktuell, bis sein Zielbranch-Build grün ist (TW-344)
    if not _needs_build_gate(run, run.current_task):
        run.current_task = None
    return None if _commit(run) else STOP


def _step(run: ReleaseAutomationRun) -> str:
    current = run.current_task
    if current is not None and current.release_id != run.release_id and not (run.context or {}).get("build_gate"):
        return _halt(
            run, "TASK_REMOVED",
            f"{_label(current)}: Der Task gehört nicht mehr zu diesem Release. Ein laufender Task-Lauf bleibt, "
            "wie er ist; „Fortsetzen“ macht mit dem nächsten Task des Releases weiter.",
            ["resume"],
        )
    if run.current_run is not None:
        outcome = _observe_child(run, run.current_run)
        if outcome is not None:
            return outcome
    outcome = _gate_step(run)
    if outcome is not None:
        return outcome

    decisions = _register_followups(run)
    if decisions:
        run.current_task = None
        return _halt(
            run, "FOLLOWUP_DECISION",
            "Neue Folgetasks lassen sich nicht in dieses Release aufnehmen und brauchen eine Entscheidung des PO "
            "(z. B. passendes Release zuordnen oder bewusst außerhalb lassen):\n" + "\n".join(decisions)
            + "\n„Fortsetzen“ macht mit dem nächsten Task des Releases weiter.",
            ["resume"],
        )
    _note_release_changes(run)
    ctx = dict(run.context or {})
    skipped = set(ctx.get("skipped") or [])
    problem = _target_problem(run)
    if problem:
        run.current_task = None
        return _halt(run, "TARGET_REMOVED", problem, ["resume"])
    tasks = ordered_tasks(run)
    run.progress = _progress(run, tasks, skipped)
    open_tasks = [t for t in tasks if not is_settled(t) and str(t.id) not in skipped]
    if not open_tasks:
        rest = _open_tasks(run.release, None, skipped) if run.target_task_id else []
        if rest:
            run.current_task = None
            return _halt(
                run, "TARGET_REACHED",
                f"Laufgrenze erreicht: {_label(run.target_task)} und alle Tasks davor sind erledigt "
                f"({len(rest)} weitere offen). Zum Weitermachen einen späteren Zieltask wählen oder die Grenze "
                "aufheben.",
                ["resume"],
            )
        note = "Alle Tasks des Releases sind erledigt."
        if run.target_task_id:
            note = "Alle Tasks bis zum Zieltask sind erledigt."
        if skipped:
            note += f" ({len(skipped)} übersprungen)"
        return _finish(run, note)

    task = open_tasks[0]
    if run.pause_requested and run.current_task_id != task.id:
        run.current_task = None
        return _halt(run, "PAUSE_REQUESTED", "Angehalten auf Wunsch, bevor der nächste Task beginnt.", ["resume"])
    conflict = task_control_conflict(task, exclude=run)
    if conflict:
        run.current_task = None
        return _halt(run, "TASK_CONFLICT", f"{_label(task)}: {conflict}", ["resume", "skip_task"])
    run.current_task = task
    if task.status == "REFINEMENT":
        return _halt(
            run, "REFINEMENT",
            f"{_label(task)}: Der Task braucht noch eine Schärfung durch den PO (Status „Schärfung“). Nach der "
            "Schärfung (Status „To Do“) „Fortsetzen“, sonst den Task überspringen.",
            ["resume", "skip_task"],
        )
    waits = dependency_block_reason(task)
    if waits:
        return _halt(run, "WAITING", f"{_label(task)}: {waits}", ["resume", "skip_task"])

    child = automation.open_run_for(task)
    if child is not None:
        _log(run, f"{_label(task)}: laufender Automatiklauf übernommen.", "TASK_START")
    else:
        if str(task.id) in (ctx.get("finished") or {}):
            return _halt(
                run, "TASK_UNSETTLED",
                f"{_label(task)}: Der Automatiklauf des Tasks ist abgeschlossen, der Task ist aber weder erledigt "
                "noch gemergt. Bitte den Task prüfen; „Fortsetzen“ startet ihn erneut.",
                ["resume", "skip_task"],
            )
        if task.status not in automation.START_STATUSES and task.forgejo_pr_number:
            return _existing_pr(run, task)
        if _execution_running(task):
            if not ctx.get("awaiting_execution") == str(task.id):
                ctx["awaiting_execution"] = str(task.id)
                run.context = ctx
                _log(run, f"{_label(task)}: Ein KI-Lauf läuft bereits; der Lauf wartet auf dessen Ende.")
            return WAIT if _commit(run) else STOP
        ctx.pop("awaiting_execution", None)
        run.context = ctx
        try:
            child = automation.start_run(
                task, actor=run.triggered_by, profile_id=run.profile_id, only_profile=run.only_profile
            )
        except AutomationError as exc:
            # Ein paralleler Start (z. B. zweiter Treiber) hat den Task-Lauf schon angelegt: übernehmen
            child = automation.open_run_for(task)
            if child is None:
                return _halt(run, "TASK_START", f"{_label(task)}: {exc}", ["resume", "skip_task"])
        _log(run, f"{_label(task)}: Automatiklauf gestartet.", "TASK_START")
    run.current_run = child
    return NEXT if _commit(run) else STOP


# ---------------------------------------------------------------------------
# Merge-Regel (TW-345)
# ---------------------------------------------------------------------------

def _merged_in_forgejo(task: Optional[Task]) -> bool:
    """Ist der PR des Tasks (auch extern in Forgejo) gemergt? Ein neuer Merge wird einmalig übernommen."""
    from apps.cicd.services_forgejo import mark_pr_merged
    from apps.tasks import services_forgejo

    if task is None or not task.forgejo_pr_number:
        return False
    task.refresh_from_db()
    if task.forgejo_pr_merged:
        return True
    try:
        pr = services_forgejo.get_pr(task)
    except services_forgejo.ForgejoSyncError as exc:
        logger.info("[%s] Merge-Stand in Forgejo nicht abrufbar: %s", task.task_key, exc)
        return False
    if not pr.get("merged"):
        return False
    # Übernimmt den Merge (forgejo_pr_merged=True, Status bleibt REVIEW und gilt als freigegeben, TW-498) und beendet den Task-Lauf
    mark_pr_merged(task, pr.get("url") or "", external_head=pr.get("head_sha", ""))
    task.refresh_from_db(fields=["forgejo_pr_merged", "status"])
    return bool(task.forgejo_pr_merged)


def _auto_merge_allowed() -> bool:
    """Ist der automatische Merge im Release-Lauf laut Betriebsprofil und Systemeinstellungen erlaubt (TW-396, TW-424)?"""
    from config.profiles import has_capability

    if not has_capability("auto_merge_enabled"):
        return False
    return bool(automation._settings().release_auto_merge_enabled)


def _auto_merge_block(run: ReleaseAutomationRun, child: AutomationRun, task: Task) -> str:
    """Grund, warum der Lauf nicht selbst mergt (leer = automatischer Merge erlaubt)."""
    if child.halt_code != "MERGE_READY" or "merge" not in (child.halt_actions or []):
        return "Automatischer Merge nicht ausgeführt: Der Merge ist gesperrt."
    if run.pause_requested:
        return "Automatischer Merge nicht ausgeführt: Anhalten nach dem aktuellen Task ist gewünscht."
    if task.release_id != run.release_id:
        return "Automatischer Merge nicht ausgeführt: Der Task gehört nicht mehr zu diesem Release."
    if task.is_paused:
        return "Automatischer Merge nicht ausgeführt: Der Task ist pausiert (Not-Aus)."
    return ""


def _settle_merge_halt(run: ReleaseAutomationRun, child: AutomationRun) -> tuple:
    """Task-Lauf hält vor „PR mergen“: externen Merge übernehmen oder nach Merge-Regel mergen.

    (Task-Lauf, Hinweis). Gemergt wird nur über die Task-Merge-Aktion (`automation.apply_action`):
    gemeinsame PR-Sperre, aktueller freigegebener PR-Stand, Mergebarkeit, Release-Sperre, Stufe 3 und CI.
    Ein gesperrter automatischer Merge wird nicht von selbst wiederholt (der Task-Lauf steht dann auf
    MERGE_BLOCKED); erst eine neue Freigabe bzw. „Erneut prüfen“ am Task führt zu einem neuen Versuch.
    """
    task = run.current_task
    number = task.forgejo_pr_number if task else None
    if _merged_in_forgejo(task):
        _log(run, f"{_label(task)}: PR #{number} wurde in Forgejo gemergt; der Merge ist übernommen.", "MERGED")
        child.refresh_from_db()
        return automation.refresh(child), ""
    if run.merge_rule != "AUTO_AFTER_CI" or task is None:
        return child, ""
    if not _auto_merge_allowed():
        return (
            child,
            "Automatischer Merge ist in den Systemeinstellungen deaktiviert; der Lauf wird wie „Manuelle Prüfung“ behandelt.",
        )
    block = _auto_merge_block(run, child, task)
    if block:
        return child, block
    try:
        child = automation.apply_action(child, "merge", actor=AUTO_MERGE_ACTOR)
    except AutomationError:  # der Halt wurde inzwischen anders beantwortet: Stand neu lesen
        child.refresh_from_db()
        return automation.refresh(child), ""
    if child.state == "HALTED":
        _log(run, f"{_label(task)}: Automatischer Merge von PR #{number} gesperrt: {child.halt_reason}", "MERGE")
        return child, "Automatischer Merge nicht ausgeführt. Bitte am Task die nächste Aktion wählen."
    _log(run, f"{_label(task)}: PR #{number} automatisch gemergt (Merge-Regel „Automatisch nach grüner CI“).",
         "MERGED")
    return child, ""


def detect_external_merges() -> int:
    """Watchdog: Läufe, die vor „PR mergen“ halten, prüfen, ob der PR inzwischen in Forgejo gemergt ist.

    Die Übernahme (`mark_pr_merged`) beendet den Task-Lauf und weckt den Release-Lauf.
    """
    found = 0
    halted = ReleaseAutomationRun.objects.filter(
        state="HALTED", halt_code__in=("MERGE", "PR_OPEN"), current_task__isnull=False,
    ).select_related("current_task")
    for run in halted:
        try:
            if _merged_in_forgejo(run.current_task):
                found += 1
        except Exception:
            logger.exception("[Automatiklauf Release %s] Merge-Stand nicht geprüft", run.id)
    return found


def _execution_running(task: Task) -> bool:
    if not AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
        return False
    from apps.ai_assistant.router import reconcile_stale_pending_runs

    reconcile_stale_pending_runs()  # verwaiste Läufe nach einem Neustart nicht ewig abwarten
    return AgentExecutionRun.objects.filter(task=task, status="PENDING").exists()


def _existing_pr(run: ReleaseAutomationRun, task: Task) -> str:
    """Der Task hat schon einen Pull-Request: dessen Zustand in Forgejo entscheidet, nie ein zweiter PR."""
    from apps.cicd.services_forgejo import mark_pr_merged
    from apps.tasks import services_forgejo

    number = task.forgejo_pr_number
    try:
        pr = services_forgejo.get_pr(task)
    except services_forgejo.ForgejoSyncError as exc:
        return _halt(run, "FORGEJO", f"{_label(task)}: PR #{number} ist nicht abrufbar: {exc}", ["resume", "skip_task"])
    if pr.get("merged"):
        mark_pr_merged(task, pr.get("url") or "", external_head=pr.get("head_sha", ""))
        task.refresh_from_db()
        if not is_settled(task):
            return _halt(
                run, "TASK", f"{_label(task)}: PR #{number} ist gemergt, der Merge ließ sich aber nicht übernehmen.",
                ["resume", "skip_task"],
            )
        _log(run, f"{_label(task)}: PR #{number} war bereits gemergt.", "TASK_DONE")
        return NEXT if _commit(run) else STOP  # der Task bleibt aktuell: zuerst das Zielbranch-Gate
    if pr.get("state") != "open":
        return _halt(
            run, "PR_CLOSED", f"{_label(task)}: PR #{number} ist geschlossen, aber nicht gemergt.",
            ["resume", "skip_task"],
        )
    return _halt(
        run, "PR_OPEN",
        f"{_label(task)}: PR #{number} liegt bereits vor und wartet auf „PR mergen“ durch den PO. "
        "Nach dem Merge geht der Lauf weiter.",
        ["resume", "skip_task"],
    )


# ---------------------------------------------------------------------------
# Zielbranch-Gate nach dem Merge (TW-344)
# ---------------------------------------------------------------------------

GATE_HALTS = ("BUILD_FAILED", "BUILD_MISSING", "BUILD_UNVERIFIABLE", "BUILD_BRANCH", "BUILD_REPO")
# Uhrabweichung zwischen Forgejo und Backend: ältere Builds können den Merge nicht enthalten
BUILD_CLOCK_SKEW = timedelta(minutes=5)


def _needs_build_gate(run: ReleaseAutomationRun, task: Optional[Task]) -> bool:
    """Gemergter Task, dessen Zielbranch-Build noch nicht nachgewiesen ist."""
    if task is None:
        return False
    task.refresh_from_db(fields=["forgejo_pr_merged", "forgejo_pr_number", "status"])
    return bool(task.forgejo_pr_merged) and str(task.id) not in ((run.context or {}).get("merges") or {})


def _gate_halt(run: ReleaseAutomationRun, code: str, task: Task, reason: str, *actions: str) -> str:
    # Kein „Überspringen“: Ohne grünen Zielbranch-Build darf der nächste Task nicht beginnen
    return _halt(run, code, f"{_label(task)}: {reason}", ["resume", *actions])


def _gate_scope(task: Task):
    """Repository (owner/repo) und Build-Ziel des Tasks; beide müssen eindeutig dasselbe Repository sein."""
    from apps.projects.models_applications import task_application, task_repo
    from apps.tasks import services_forgejo

    git_url, _ = task_repo(task)
    _, owner, repo = services_forgejo.parse_forgejo_repo(git_url)
    slug = f"{owner}/{repo}"
    app = task_application(task)
    if app is not None and (app.git_url or "").strip():
        _, app_owner, app_repo = services_forgejo.parse_forgejo_repo(app.git_url)
        if f"{app_owner}/{app_repo}".lower() != slug.lower():
            raise services_forgejo.ForgejoSyncError(
                f"Die Anwendung „{app.name}“ zeigt auf {app_owner}/{app_repo}, der Task auf {slug}."
            )
    if app is None and task.project is None:
        raise services_forgejo.ForgejoSyncError("Der Task gehört weder zu einem Projekt noch zu einer Anwendung.")
    return slug, (str(app.id) if app else ""), ("" if app else str(task.project_id))


def _open_gate(run: ReleaseAutomationRun, task: Task) -> Optional[str]:
    """Merge-Commit und Zielbranch aus Forgejo ermitteln und am Lauf speichern. None = Gate offen."""
    from apps.tasks import services_forgejo

    number = task.forgejo_pr_number
    if not number:
        return _gate_halt(
            run, "BUILD_UNVERIFIABLE", task,
            "Der Task ist gemergt, die PR-Nummer fehlt aber. Der Merge-Commit lässt sich nicht ermitteln.",
        )
    try:
        slug, application_id, project_id = _gate_scope(task)
        pr = services_forgejo.get_pr(task)
    except services_forgejo.ForgejoSyncError as exc:
        return _gate_halt(run, "BUILD_UNVERIFIABLE", task, f"Merge von PR #{number} nicht prüfbar: {exc}")
    path = urlsplit(pr.get("url") or "").path.lower()
    if not path.startswith(f"/{slug.lower()}/pulls/"):
        return _gate_halt(
            run, "BUILD_REPO", task,
            f"PR #{number} gehört laut Forgejo nicht zum Repository {slug} ({pr.get('url') or 'ohne URL'}).",
        )
    commit = str(pr.get("merge_commit_sha") or "").lower()
    if not pr.get("merged") or not services_forgejo.COMMIT_SHA.fullmatch(commit):
        return _gate_halt(
            run, "BUILD_UNVERIFIABLE", task, f"Forgejo liefert für PR #{number} keinen gültigen Merge-Commit.",
        )
    branch = str(pr.get("base_ref") or "")
    expected = (run.release.target_branch or "main").strip() or "main"
    if branch != expected:
        return _gate_halt(
            run, "BUILD_BRANCH", task,
            f"PR #{number} wurde in „{branch or '?'}“ gemergt, das Release erwartet den Zielbranch „{expected}“.",
        )
    merged_at = parse_datetime(str(pr.get("merged_at") or ""))
    now = timezone.now().isoformat()
    ctx = dict(run.context or {})
    ctx["build_gate"] = {
        "task_id": str(task.id), "task_key": task.task_key, "pr_number": number, "merge_commit": commit,
        "target_branch": branch, "repo": slug, "application_id": application_id, "project_id": project_id,
        "merged_at": merged_at.isoformat() if merged_at else "", "opened_at": now, "waiting_since": now,
        "checked": {}, "reason": "", "no_ci_confirmed": slug in (ctx.get("no_ci_repos") or []),
    }
    run.context = ctx
    _log(run, f"{_label(task)}: PR #{number} gemergt als {commit[:12]} in {slug}:{branch}; warte auf grünen Build.",
         "BUILD_WAIT")
    return None


def _gate_builds(gate: Dict[str, Any]):
    from apps.cicd.models import BuildRun

    if gate.get("application_id"):
        builds = BuildRun.objects.filter(application_id=gate["application_id"])
    else:
        builds = BuildRun.objects.filter(application__isnull=True, project_id=gate.get("project_id") or None)
    builds = builds.filter(branch=gate["target_branch"])
    merged_at = parse_datetime(gate.get("merged_at") or "")
    if merged_at:
        builds = builds.filter(created_at__gte=merged_at - BUILD_CLOCK_SKEW)
    return builds.order_by("-created_at")


IMAGE_JOB = "Build Multi-Arch Images & Push to Forgejo"
REPORT_JOB = "Build-Meldung an KIKokon"
STAGE_JOB = "Test-Stage auf dem Worker-Host aktualisieren"
FAILURE_JOB = "CI-Fehler auf main an KIKokon melden"
# Diese Jobs prüfen nichts und laufen erst nach dem Image-Bau: Auf ihr Ende wartet kein Task (TW-780).
UNCHECKED_JOBS = (REPORT_JOB, STAGE_JOB, FAILURE_JOB)


def _job_name(context: str) -> str:
    from apps.tasks import services_forgejo

    return services_forgejo._job_short_name(context)


def _runner_note(ci: Dict[str, Any]) -> str:
    from apps.tasks import services_forgejo

    return services_forgejo.runner_wait_note(ci.get("waiting_jobs"))


def _red_check(ci: Dict[str, Any]) -> bool:
    if ci.get("state") != "failure":
        return False
    # Der Versand ist ein eigener Job. Sein Fehler lässt die gebauten Images gültig.
    failed = ci.get("failed_jobs") or []
    return not failed or any(_job_name(name) != REPORT_JOB for name in failed)


def _note_ci(gate: Dict[str, Any], ci: Dict[str, Any], sha: str) -> None:
    """Merkt sich je Commit, dass es eine CI gibt und welche Prüfungen rot oder offen sind.

    Fehlt so eine Prüfung in einer späteren Antwort, bleibt sie offen, bis Forgejo sie wieder als grün meldet.
    """
    state = ci.get("state")
    seen = gate.setdefault("ci_seen", [])
    if state not in ("none", "unknown") and sha not in seen:
        seen.append(sha)
    if state == "unknown":
        return
    known = gate.setdefault("open_checks", {})
    failed = [name for name in ci.get("failed_jobs") or [] if _job_name(name) != REPORT_JOB]
    pending = [name for name in ci.get("pending_jobs") or [] if _job_name(name) not in UNCHECKED_JOBS]
    known[sha] = list(dict.fromkeys(_vanished_checks(gate, ci, sha) + failed + pending))


def _vanished_checks(gate: Dict[str, Any], ci: Dict[str, Any], sha: str) -> List[str]:
    """Offene Prüfungen, die in der Antwort fehlen. Ein Neustart zählt auch mit anderem Auslöser als derselbe Job."""
    from apps.tasks.services_forgejo import _normalize_status_context

    reported = {_normalize_status_context(name) for name in ci.get("jobs") or []}
    return [
        name for name in (gate.get("open_checks") or {}).get(sha, []) if _normalize_status_context(name) not in reported
    ]


def _reports_only(task: Task, gate: Dict[str, Any], ci: Dict[str, Any]) -> bool:
    """Forgejo verweigert den CI-Stand, und die App hat belegt oder bestätigt keine Forgejo-CI.

    Einziger Beleg: Actions ist am Repository abgeschaltet. Ein Build in einem anderen System belegt nichts, daneben
    können Prüfungen in Forgejo laufen. Frühere Läufe in Forgejo belegen umgekehrt keine heutige CI. Ohne Beleg wartet der Lauf und bietet nach der
    Frist die Bestätigung an (`ci_unconfirmed`). Ein Ausfall (HTTP 5xx) zählt nie.
    Der übliche Fall ohne CI ist eine lesbare, leere Statusliste und kommt hier nicht an.
    """
    from apps.tasks import services_forgejo

    if ci.get("http_status") not in (403, 404) or gate.get("ci_seen"):
        return False
    if services_forgejo.actions_disabled(task):
        return True
    if gate.get("no_ci_confirmed"):
        return True
    gate["ci_unconfirmed"] = True
    return False


def _running_checks(task: Task, gate: Dict[str, Any], ci: Dict[str, Any], sha: str) -> str:
    """Grund, warum trotz fertigem Image noch zu warten ist, sonst leer.

    Die Wartezeit beginnt einmal neu, beim ersten fertigen Image. Spätere Commits verlängern sie nicht.
    """
    if ci.get("state") == "unknown":
        if _reports_only(task, gate, ci):
            return ""
        reason = f"CI-Status nicht abrufbar: {ci.get('description')}"
    elif ci.get("state") == "none":
        if sha not in gate.get("ci_seen", []):
            return ""
        reason = "Forgejo meldet zu diesem Commit keine Prüfungen mehr"
    else:
        names = [_job_name(name) for name in ci.get("pending_jobs") or []]
        names = [name for name in names if name not in UNCHECKED_JOBS]
        vanished = [_job_name(name) for name in _vanished_checks(gate, ci, sha)]
        reason = ". ".join(filter(None, (
            f"Noch nicht fertig: {', '.join(names)}" if names else "",
            f"Forgejo meldet nicht mehr: {', '.join(vanished)}" if vanished else "",
        )))
        if not reason:
            return ""
    if not gate.get("image_commit"):
        gate["waiting_since"] = timezone.now().isoformat()
    gate["image_commit"] = sha
    return f"Image-Bau grün. {reason}"


def _push_evidence(task: Task, commit: str, branch: str, pending_image: str = "") -> tuple:
    from apps.tasks import services_forgejo

    run_number, jobs = services_forgejo.get_push_jobs(task, commit, branch)
    image_status = None
    for job in jobs:
        name, status = job["name"], job.get("status")
        if name == IMAGE_JOB:
            image_status = status
        if name != REPORT_JOB and status in (
            "failure", "error", "timed_out", "cancelled", "canceled", "startup_failure",
        ):
            return "FAILED", f"Prüfung „{name}“ im Push-Lauf #{run_number} fehlgeschlagen", None
    if image_status == "success":
        return "PASS", f"Image-Bau grün, Meldung fehlt (Forgejo-Push #{run_number})", {
            "forgejo_run_id": run_number, "build_commit": commit,
        }
    if image_status == "skipped":
        return "WAIT", "Image-Bau übersprungen", None
    if image_status == "running" or pending_image == "Has started running":
        return "WAIT", "Image-Bau läuft", None
    if pending_image == "Waiting to run":
        return "WAIT", "Image-Bau wartet auf einen Runner", None
    if pending_image == "Blocked by required conditions":
        return "WAIT", "Image-Bau wartet auf vorherige Prüfungen", None
    if run_number is None:
        return "WAIT", "Kein Push-Lauf für den Merge-Commit gefunden", None
    return "WAIT", "Image-Bau ohne bestätigten Erfolg", None


def _descends(task: Task, gate: Dict[str, Any], sha: str, other: str) -> bool:
    """True, wenn `sha` ein anderer Commit ist, der `other` enthält. Scheitert der Vergleich, ForgejoSyncError."""
    from apps.tasks import services_forgejo

    if sha == other or sha == gate["merge_commit"]:
        return False
    if other == gate["merge_commit"]:
        return True  # nur Commits mit dem Merge-Commit werden bewertet
    key = f"{sha}>{other}"
    if key not in gate["checked"]:
        gate["checked"][key] = bool(services_forgejo.commit_includes(task, sha, other))
    return gate["checked"][key]


def _read_ci(task: Task, gate: Dict[str, Any], sha: str) -> Dict[str, Any]:
    from apps.tasks import services_forgejo

    try:
        ci = services_forgejo.get_ci_state(task, sha, exclude_pull_request=True)
    except services_forgejo.ForgejoSyncError as exc:
        ci = {"state": "unknown", "description": str(exc)}
    _note_ci(gate, ci, sha)
    return ci


def _judge_build(task: Task, gate: Dict[str, Any], build, sha: str, ci: Optional[Dict[str, Any]]) -> tuple:
    """(PASS | WAIT | FAILED, Grund, Nachweis) für einen einzelnen Commit mit fertigem Build."""
    commit, target = gate["merge_commit"], f"{gate['repo']}:{gate['target_branch']}"
    if build.status == "FAILURE":
        return "FAILED", f"Der Build {sha[:12]} von {target} mit dem Merge-Commit {commit[:12]} ist rot.", build
    # Die Meldung belegt nur den Image-Bau. Andere Workflows desselben Commits zählen mit (TW-780).
    if _red_check(ci):
        return "FAILED", f"Die CI für {target} mit dem Commit {sha[:12]} ist rot: {ci.get('description')}", None
    waiting = _running_checks(task, gate, ci, sha)
    if waiting:
        return "WAIT", f"{waiting} für {target} mit dem Commit {sha[:12]}. {_runner_note(ci)}".strip(), None
    return "PASS", f"Grüner Build {sha[:12]} von {target} enthält den Merge-Commit {commit[:12]}.", {
        "build_id": str(build.id), "build_commit": sha,
    }


def _decide_builds(task: Task, gate: Dict[str, Any], results: Dict[str, tuple]) -> Optional[tuple]:
    """Entscheidet nach der Abstammung der Commits, nie nach der Reihenfolge der Meldungen.

    Ein roter Commit hält an, bis ein Nachfolger grün ist oder noch läuft. Ein grüner Commit genügt, solange kein
    Nachfolger rot ist. Scheitert ein Vergleich, auf den es ankommt, ForgejoSyncError.
    """
    red = [sha for sha, result in results.items() if result[0] == "FAILED"]
    seen = gate.setdefault("red_commits", [])
    seen += [sha for sha in red if sha not in seen]
    # War ein Commit rot, zählt nur ein grüner Nachweis. Ausfall, fehlender Status oder Neustart lassen ihn offen.
    unproven = [sha for sha in seen if results.get(sha, ("",))[0] != "PASS"]
    open_red = [
        sha for sha in red
        if not any(_descends(task, gate, other, sha) for other in results if other not in red)
    ]
    if open_red:
        latest = next((s for s in open_red if not any(_descends(task, gate, o, s) for o in open_red)), open_red[0])
        return results[latest]
    blocked = ""
    for sha, result in results.items():
        if result[0] != "PASS":
            continue
        blocker = next((other for other in unproven if _descends(task, gate, other, sha)), "")
        if not blocker:
            return result
        blocked = blocked or blocker
    waiting = next((result for result in results.values() if result[0] == "WAIT"), None)
    if waiting or not blocked:
        return waiting
    return "WAIT", f"Der Commit {blocked[:12]} auf {gate['target_branch']} war rot, ein grüner Nachweis fehlt noch.", None


def _evaluate_gate(task: Task, gate: Dict[str, Any]) -> tuple:
    """(Ergebnis, Grund, Nachweis): PASS | WAIT | FAILED | UNVERIFIABLE."""
    from apps.tasks import services_forgejo

    commit, branch, repo = gate["merge_commit"], gate["target_branch"], gate["repo"]
    checked = gate.setdefault("checked", {})
    gate.pop("ci_unconfirmed", None)
    pending, reported = [], {}  # je Commit nur der zuletzt gemeldete Build
    for build in _gate_builds(gate):
        sha = (build.commit_sha or "").lower()
        if build.status not in ("SUCCESS", "FAILURE"):
            pending.append(build)
            if sha == commit:
                continue  # Den Merge-Commit ohne fertigen Build belegt Forgejo selbst
        if services_forgejo.COMMIT_SHA.fullmatch(sha):
            reported.setdefault(sha, build)
    builds = {}
    for sha, build in reported.items():
        key = str(build.id)
        if key not in checked:
            try:
                checked[key] = bool(services_forgejo.commit_includes(task, sha, commit))
            except services_forgejo.ForgejoSyncError as exc:
                # Auf einen laufenden Bau kommt es noch nicht an. Der nächste Durchlauf fragt erneut.
                state = "UNVERIFIABLE" if build.status in ("SUCCESS", "FAILURE") else "WAIT"
                return state, f"Build {sha[:12]} von {repo}:{branch} nicht prüfbar: {exc}", None
        if checked[key]:
            builds[sha] = build
    # Erst alle Antworten lesen, die des Merge-Commits immer: Zeigt ein Commit eine CI, gilt für keinen mehr
    # „ohne Forgejo-CI“.
    shas = dict.fromkeys([sha for sha, build in builds.items() if build.status != "FAILURE"] + [commit])
    states = {sha: _read_ci(task, gate, sha) for sha in shas}
    # Ein laufender Bau zählt nur, wenn am Commit schon eine Prüfung rot ist.
    results = {
        sha: _judge_build(task, gate, build, sha, states.get(sha)) for sha, build in builds.items()
        if build.status in ("SUCCESS", "FAILURE") or _red_check(states[sha])
    }
    try:
        decision = _decide_builds(task, gate, results)
        if commit in results or (decision and decision[0] != "WAIT"):
            return decision
        # Ohne Meldung zum Merge-Commit belegt Forgejo selbst seinen Stand. Es gelten dieselben Regeln.
        return _decide_builds(task, gate, {**results, commit: _judge_merge_commit(task, gate, states[commit], pending)})
    except services_forgejo.ForgejoSyncError as exc:
        return "WAIT", f"Reihenfolge der Commits auf {repo}:{branch} nicht abrufbar: {exc}", None


def _judge_merge_commit(task: Task, gate: Dict[str, Any], ci: Dict[str, Any], pending: list) -> tuple:
    """(PASS | WAIT | FAILED, Grund, Nachweis) für den Merge-Commit ohne Build-Meldung, allein aus Forgejo."""
    from apps.tasks import services_forgejo

    commit, branch, repo = gate["merge_commit"], gate["target_branch"], gate["repo"]
    context = f"{repo}:{branch} mit dem Merge-Commit {commit[:12]}"
    if _red_check(ci):
        return "FAILED", f"Die CI für {context} ist rot: {ci.get('description')}", None
    if ci.get("state") == "unknown":
        return "WAIT", f"CI-Status für {context} nicht abrufbar: {ci.get('description')}", None
    pending_image = ci.get("pending_push_jobs", {}).get(IMAGE_JOB, "")
    try:
        result, reason, proof = _push_evidence(task, commit, branch, pending_image)
    except services_forgejo.ForgejoSyncError as exc:
        return "WAIT", f"Forgejo-Prüfung für {context} fehlgeschlagen: {exc}", None
    waiting = _running_checks(task, gate, ci, commit) if result == "PASS" else ""
    if waiting:
        return "WAIT", f"{waiting} für {context}. {_runner_note(ci)}".strip(), None
    if result == "WAIT" and pending:
        reason += f" (ausstehend: {', '.join(b.commit_sha[:12] for b in pending[:3])})"
    return result, f"{reason} für {context}. {_runner_note(ci) if result == 'WAIT' else ''}".strip(), proof


def _gate_wait_limit() -> timedelta:
    return timedelta(minutes=max(1, int(automation._settings().automation_ci_wait_minutes or 30)))


def _gate_step(run: ReleaseAutomationRun) -> Optional[str]:
    """Zielbranch-Gate des aktuellen Tasks. None = kein Gate offen, der nächste Task darf beginnen."""
    task = run.current_task
    ctx = dict(run.context or {})
    gate = ctx.get("build_gate")
    if gate and (task is None or gate.get("task_id") != str(task.id)):
        ctx.pop("build_gate", None)  # Task übersprungen oder Lauf umgestellt: altes Gate verwerfen
        run.context, gate = ctx, None
    if gate is None:
        if not _needs_build_gate(run, task):
            return None
        halted = _open_gate(run, task)
        if halted is not None:
            return halted
        gate = run.context["build_gate"]
    reports = _gate_builds(gate).order_by("id").values_list("id", "status")
    before = list(reports)
    result, reason, proof = _evaluate_gate(task, gate)
    ctx = dict(run.context or {})
    if list(reports.all()) != before:
        # Die Abfragen dauern. Was inzwischen gemeldet wurde, zählt vor jeder Entscheidung, auch vor dem Zeitlimit.
        ctx["build_gate"] = {**gate, "reason": "Während der Prüfung kam eine neue Build-Meldung, der Lauf prüft erneut"}
        run.context = ctx
        return WAIT if _commit(run) else STOP
    if result == "PASS":
        ctx.pop("build_gate", None)
        if gate.get("ci_seen") and ctx.get("no_ci_repos"):  # Bestätigung überholt: Es gibt doch eine CI
            ctx["no_ci_repos"] = [name for name in ctx["no_ci_repos"] if name != gate["repo"]]
        ctx["merges"] = {**(ctx.get("merges") or {}), gate["task_id"]: {
            "merge_commit": gate["merge_commit"], "target_branch": gate["target_branch"], "repo": gate["repo"],
            "pr_number": gate["pr_number"], **proof,
            "verified_at": timezone.now().isoformat(),
        }}
        run.context = ctx
        _log(run, f"{_label(task)}: {reason}", "BUILD_OK")
        run.current_task = None
        return NEXT if _commit(run) else STOP
    ctx["build_gate"] = {**gate, "reason": reason}
    run.context = ctx
    if result == "FAILED":
        return _gate_halt(run, "BUILD_FAILED", task, reason)
    if result == "UNVERIFIABLE":
        return _gate_halt(run, "BUILD_UNVERIFIABLE", task, reason)
    since = maintenance.effective_since(parse_datetime(gate.get("waiting_since") or "") or timezone.now())
    limit = _gate_wait_limit()
    if timezone.now() - since > limit:
        minutes = int(limit.total_seconds() // 60)
        missing = "Prüfungen nicht abgeschlossen" if gate.get("image_commit") else "Kein grüner Build"
        if gate.get("ci_unconfirmed"):
            reason += (
                f" Hat {gate['repo']} eine CI, braucht der Forgejo-Token Leserecht darauf. Hat es keine, "
                f"„{ACTION_LABELS['accept_no_ci']}“ wählen. Das gilt dann für diesen Lauf."
            )
            return _gate_halt(run, "BUILD_MISSING", task, f"{missing} nach {minutes} Minuten. {reason}", "accept_no_ci")
        return _gate_halt(run, "BUILD_MISSING", task, f"{missing} nach {minutes} Minuten. {reason}")
    if gate.get("reason") != reason:
        _log(run, f"{_label(task)}: {reason}", "BUILD_WAIT")
    return WAIT if _commit(run) else STOP


def on_build_reported(build) -> int:
    """Ein Build wurde gemeldet: Läufe, die wegen ihres Zielbranch-Builds halten, prüfen erneut.

    Aktive Läufe beobachtet ihr Treiber ohnehin. Der Zustandswechsel ist atomar; doppelte
    Webhooks wecken einen Lauf deshalb höchstens einmal.
    """
    if build.status != "SUCCESS":
        return 0
    woken = 0
    for run in ReleaseAutomationRun.objects.filter(state="HALTED", halt_code__in=("BUILD_FAILED", "BUILD_MISSING")):
        gate = (run.context or {}).get("build_gate") or {}
        if gate.get("target_branch") != build.branch:
            continue
        same_target = (
            str(build.application_id or "") == gate.get("application_id")
            and str(build.project_id or "") == (gate.get("project_id") or "")
            if gate.get("application_id") else
            build.application_id is None and str(build.project_id or "") == gate.get("project_id")
        )
        if not same_target:
            continue
        ctx = {**run.context, "build_gate": {**gate, "waiting_since": timezone.now().isoformat()}}
        changed = ReleaseAutomationRun.objects.filter(pk=run.pk, state="HALTED", halt_code=run.halt_code).update(
            state="ACTIVE", halt_code="", halt_reason="", halt_actions=[], context=ctx, updated_at=timezone.now()
        )
        if changed:
            notifications.halt_ended(run, "fortgesetzt")
            _spawn(run)
            woken += 1
    return woken


# ---------------------------------------------------------------------------
# Treiber, Wiederaufnahme, Wecken
# ---------------------------------------------------------------------------

def _load(run_id) -> Optional[ReleaseAutomationRun]:
    return (
        ReleaseAutomationRun.objects.select_related(
            "release__project", "release__application", "current_task", "current_run",
        )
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
            claimed = ReleaseAutomationRun.objects.filter(id=run_id, state="ACTIVE", driver_token=token).update(
                heartbeat_at=timezone.now()
            )
            if not claimed:
                return
            if advance(run_id) != WAIT:
                return
            time.sleep(automation.POLL_SECONDS)
    except Exception:
        logger.exception("[Automatiklauf Release %s] Treiber beendet", run_id)
    finally:
        close_old_connections()


def _spawn(run: ReleaseAutomationRun) -> None:
    token = uuid.uuid4().hex
    ReleaseAutomationRun.objects.filter(pk=run.pk).update(driver_token=token, heartbeat_at=timezone.now())
    run.driver_token = token
    automation.run_in_background(_drive, run.id, token)


def resume_orphaned_runs() -> int:
    """Nimmt aktive Release-Läufe ohne Treiber (Backend-Neustart) genau einmal wieder auf."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=automation.RESUME_AFTER_SECONDS)
    candidates = (
        ReleaseAutomationRun.objects.filter(state="ACTIVE")
        .filter(Q(heartbeat_at__isnull=True) | Q(heartbeat_at__lt=cutoff))
        .values_list("id", "heartbeat_at")
    )
    resumed = 0
    for run_id, heartbeat in list(candidates):
        token = uuid.uuid4().hex
        claimed = ReleaseAutomationRun.objects.filter(id=run_id, state="ACTIVE", heartbeat_at=heartbeat).update(
            heartbeat_at=now, driver_token=token
        )
        if claimed:
            automation.run_in_background(_drive, run_id, token)
            resumed += 1
    detect_external_merges()
    return resumed + wake_waiting_runs()


def _ready_to_wake(run: ReleaseAutomationRun) -> bool:
    if run.halt_code == "PR_OPEN":
        return run.current_task is not None and is_settled(run.current_task)
    if not (run.context or {}).get("child_halt"):
        return False
    child = run.current_run
    return child is None or automation.refresh(child).state != "HALTED"


def wake_waiting_runs(task_id=None) -> int:
    """Hält ein Release-Lauf an seinem Task und dieser läuft wieder, ist fertig oder gemergt: weiter."""
    waiting = ReleaseAutomationRun.objects.filter(state="HALTED", current_task__isnull=False).select_related(
        "current_task", "current_run"
    )
    if task_id is not None:
        waiting = waiting.filter(current_task_id=task_id)
    woken = 0
    for run in waiting:
        if not _ready_to_wake(run):
            continue
        ctx = dict(run.context or {})
        ctx.pop("child_halt", None)
        changed = ReleaseAutomationRun.objects.filter(pk=run.pk, state="HALTED", halt_code=run.halt_code).update(
            state="ACTIVE", halt_code="", halt_reason="", halt_actions=[], context=ctx, updated_at=timezone.now()
        )
        if changed:
            notifications.halt_ended(run, "fortgesetzt")
            _spawn(run)
            woken += 1
    return woken


# ---------------------------------------------------------------------------
# Start und Aktionen
# ---------------------------------------------------------------------------

def start_run(
    release, *, actor: str = "", profile_id: str = "", only_profile: bool = False, target_task=None,
    merge_rule: str = "MANUAL", confirm_parallel: bool = False,
) -> ReleaseAutomationRun:
    from apps.ai_assistant.parallel_runs import ParallelAutomationRunError, other_runs_for_release

    reason = ReleaseAutomationRun.start_block_reason(release, target_task=target_task)
    if reason:
        raise AutomationError(reason)
    if merge_rule not in dict(ReleaseAutomationRun.MERGE_RULE_CHOICES):
        raise AutomationError("Unbekannte Merge-Regel.")
    if merge_rule == "AUTO_AFTER_CI" and not _auto_merge_allowed():
        raise AutomationError("Automatischer Merge im Release-Lauf ist in den Systemeinstellungen deaktiviert.")
    stored_profile_id, _resolved_id, _ = automation.validate_profile(profile_id, "IMPLEMENTATION")
    if not confirm_parallel:
        others = other_runs_for_release(release)
        if others:
            raise ParallelAutomationRunError(others)
    try:
        run = automation.create_automation_run(
            ReleaseAutomationRun,
            release=release,
            profile_id=stored_profile_id,
            only_profile=bool(only_profile and stored_profile_id),
            target_task=target_task,
            merge_rule=merge_rule,
            triggered_by=actor,
            context={"target": _target_note(target_task)} if target_task else {},
            history=[{
                "at": timezone.now().isoformat(), "kind": "START",
                "note": f"Automatiklauf fürs Release gestartet von {actor or 'unbekannt'}.",
            }],
        )
    except IntegrityError:
        raise AutomationError("Für dieses Release läuft bereits ein Automatiklauf.")
    _spawn(run)
    return run


def update_profile_for_task(
    task_id, *, profile_id: Optional[str] = None, only_profile: Optional[bool] = None, actor: str = "",
) -> Optional[ReleaseAutomationRun]:
    """Übernimmt einen am Task (z. B. bei Rückfrage) gewählten Profilwechsel in den offenen Release-Lauf."""
    run = ReleaseAutomationRun.objects.filter(current_task_id=task_id, state__in=OPEN_STATES).first()
    if run is None:
        return None
    resolved = automation._resolve_profile_change(run.profile_id, run.only_profile, profile_id, only_profile)
    if resolved is None:
        return run
    new_id, new_only, _ = resolved
    if (new_id, new_only) == (run.profile_id, run.only_profile):
        return run
    history = list(run.history or [])
    history.append(
        automation.profile_switch_entry(
            previous_profile_id=run.profile_id,
            previous_only_profile=run.only_profile,
            new_profile_id=new_id,
            new_only_profile=new_only,
            actor=actor,
        )
    )
    history = history[-automation.HISTORY_MAX:]
    ReleaseAutomationRun.objects.filter(pk=run.pk, state__in=OPEN_STATES).update(
        profile_id=new_id, only_profile=new_only, history=history, updated_at=timezone.now(),
    )
    run.refresh_from_db()
    return run


def _child_resume_action(child: AutomationRun, *, profile_changed: bool) -> Optional[str]:
    """Passende Fortsetzungsaktion am gehaltenen Task-Lauf; None bei MERGE und offenen Rückfragen."""
    if child.state == "HALTED" and child.halt_code == "REWORK_UNCLEAR":
        return "resume"  # Einen neuen Versuch, der die Nachbesserung verwirft, wählt nur der Mensch am Task-Lauf.
    if child.state != "HALTED" or child.step == "MERGE" or child.halt_code == "QUESTION":
        return None
    actions = set(child.halt_actions or [])
    if child.halt_code == "QUOTA":
        for candidate in ("retry_run", "retry_sync", "resume"):
            if candidate in actions:
                return candidate
    if child.halt_code == "CONFLICT" and "sync" in actions:
        return "sync"
    if child.halt_code in ("CI_FAILED", "VERIFY_FAILED"):
        if profile_changed and "retry_run" in actions:
            return "retry_run"
        return "resume" if "resume" in actions else None
    for candidate in ("retry_run", "retry_sync", "resume"):
        if candidate in actions:
            return candidate
    return None


def request_pause(run: ReleaseAutomationRun, actor: str = "") -> ReleaseAutomationRun:
    """Anhalten am nächsten sicheren Punkt: Der laufende Task läuft zu Ende, der nächste beginnt nicht."""
    if run.state not in OPEN_STATES:
        raise AutomationError("Der Automatiklauf ist bereits beendet.")
    if run.pause_requested:
        return run
    _log(run, f"Anhalten nach dem aktuellen Task gewünscht von {actor or 'unbekannt'}.", "ACTION")
    # Nur das Flag setzen ist atomar; der Verlaufseintrag kommt dazu, wenn der Lauf gerade hält
    changed = ReleaseAutomationRun.objects.filter(pk=run.pk, state__in=OPEN_STATES).update(
        pause_requested=True, updated_at=timezone.now()
    )
    if not changed:
        raise AutomationError("Der Automatiklauf ist bereits beendet.")
    ReleaseAutomationRun.objects.filter(pk=run.pk).update(history=run.history)
    run.refresh_from_db()
    return run


def apply_action(
    run: ReleaseAutomationRun, action: str, actor: str = "", *,
    profile_id: Optional[str] = None, only_profile: Optional[bool] = None, target_task_id: Optional[str] = None,
    halt_ref: str = "",
) -> ReleaseAutomationRun:
    """Beantwortet einen Halt. `profile_id` (None = unverändert, leer = Route) wechselt dabei das Worker-Profil,
    `target_task_id` (None = unverändert, leer = ganzes Release) die Laufgrenze. `halt_ref` ist die Kennung des
    gesehenen Halts wie bei automation.apply_action."""
    action = (action or "").strip()
    if action not in ACTION_LABELS:
        raise AutomationError("Unbekannte Aktion.")
    if run.state not in OPEN_STATES:
        raise AutomationError("Der Automatiklauf ist bereits beendet.")
    automation.check_halt_ref(run, halt_ref)
    if action == "cancel":
        _log(run, f"Abgebrochen von {actor or 'unbekannt'}. Ein laufender Task-Lauf bleibt, wie er ist.", "CANCEL")
        automation.cancel_open_run(run, halt_ref)
        run.refresh_from_db()
        notifications.halt_ended(run, "abgebrochen")
        return run
    if run.state != "HALTED" or action not in (run.halt_actions or []):
        raise AutomationError("Diese Aktion passt nicht zum aktuellen Halt.")
    ctx = dict(run.context or {})
    shown_halt = ctx.pop("child_halt", None)
    updates: Dict[str, Any] = {}
    if target_task_id is not None:
        if action != "resume":
            raise AutomationError("Die Laufgrenze lässt sich nur beim Fortsetzen ändern.")
        target = _checked_target(run, target_task_id, set(ctx.get("skipped") or []))
        if (target.id if target else None) != run.target_task_id:
            _log(
                run, f"Laufgrenze geändert: {_target_label(run)} → {_label(target) if target else 'ganzes Release'} "
                f"({actor or 'unbekannt'}).", "TARGET",
            )
        updates["target_task"] = target
        ctx["target"] = _target_note(target)
    elif run.halt_code == "TARGET_REACHED" or (run.halt_code == "TARGET_REMOVED" and _target_problem(run)):
        raise AutomationError("Bitte zum Fortsetzen einen späteren Zieltask wählen oder die Grenze aufheben.")
    if run.halt_code == "TASK_REMOVED":
        ctx.pop("build_gate", None)
        updates.update(current_task=None, current_run=None)
    if run.halt_code == "PAUSE_REQUESTED" or (run.halt_code in TARGET_HALTS and action == "resume"):
        # Fortsetzen zwischen zwei Tasks ist die ausdrückliche Entscheidung des PO weiterzumachen
        updates["pause_requested"] = False
    if action == "skip_task":
        if run.current_task_id:
            ctx["skipped"] = sorted(set(ctx.get("skipped") or []) | {str(run.current_task_id)})
        ctx.pop("build_gate", None)
        updates.update(current_task=None, current_run=None)
    elif run.halt_code in GATE_HALTS and ctx.get("build_gate"):
        # Erneut prüfen: Wartezeit neu beginnen, Vergleiche mit dem Merge-Commit bleiben gültig
        ctx["build_gate"] = {**ctx["build_gate"], "waiting_since": timezone.now().isoformat()}
        if action == "accept_no_ci":
            ctx["build_gate"]["no_ci_confirmed"] = True
            ctx["no_ci_repos"] = sorted({*(ctx.get("no_ci_repos") or []), ctx["build_gate"]["repo"]})
    elif run.halt_code == "TASK_UNSETTLED" and run.current_task_id:
        finished = dict(ctx.get("finished") or {})
        finished.pop(str(run.current_task_id), None)
        ctx["finished"] = finished
    resolved_profile = automation._resolve_profile_change(run.profile_id, run.only_profile, profile_id, only_profile)
    profile_changed = False
    if resolved_profile is not None:
        new_id, new_only, _ = resolved_profile
        if (new_id, new_only) != (run.profile_id, run.only_profile):
            profile_changed = True
            history = list(run.history or [])
            history.append(
                automation.profile_switch_entry(
                    previous_profile_id=run.profile_id,
                    previous_only_profile=run.only_profile,
                    new_profile_id=new_id,
                    new_only_profile=new_only,
                    actor=actor,
                )
            )
            run.history = history[-automation.HISTORY_MAX:]
            updates.update(profile_id=new_id, only_profile=new_only)
    _log(run, f"{ACTION_LABELS[action]} ({actor or 'unbekannt'}).", "ACTION")
    changed = ReleaseAutomationRun.objects.filter(
        pk=run.pk, state="HALTED", halt_code=run.halt_code, updated_at=run.updated_at,
    ).update(
        state="ACTIVE", halt_code="", halt_reason="", halt_actions=[], context=ctx, history=run.history,
        updated_at=timezone.now(), **updates,
    )
    if not changed:
        raise AutomationError("Der Halt wurde inzwischen schon beantwortet.")
    run.refresh_from_db()
    notifications.halt_ended(run, "fortgesetzt")
    if action == "resume" and run.current_run_id:
        child = AutomationRun.objects.select_related("task").filter(pk=run.current_run_id).first()
        if child is not None and child.state in OPEN_STATES:
            sync_profile = resolved_profile is not None
            child_profile_id = run.profile_id if sync_profile else None
            child_only = run.only_profile if sync_profile else None
            if child.state == "HALTED":
                child_action = _child_resume_action(
                    child,
                    profile_changed=bool(profile_changed or (resolved_profile is not None and child.halt_code in ("CI_FAILED", "VERIFY_FAILED"))),
                )
                child_ref = automation.halt_ref(child)
                seen = bool(halt_ref) and shown_halt == child_ref
                if child.halt_code == "REWORK_UNCLEAR" and not seen:
                    child_action = None  # Noch nicht gesehen: Der nächste Schritt zeigt die Liste und hält wieder an.
                if child_action is not None:
                    try:
                        automation.apply_action(
                            child, child_action, actor=actor,
                            profile_id=child_profile_id, only_profile=child_only, prefer_rework=True,
                            halt_ref=child_ref if seen else "",
                        )
                    except AutomationError:
                        if sync_profile:
                            automation.update_profile(
                                child, profile_id=child_profile_id, only_profile=child_only, actor=actor,
                            )
                elif sync_profile:
                    automation.update_profile(
                        child, profile_id=child_profile_id, only_profile=child_only, actor=actor,
                    )
            elif sync_profile:
                automation.update_profile(
                    child, profile_id=child_profile_id, only_profile=child_only, actor=actor,
                )
    _spawn(run)
    return run


def _target_label(run: ReleaseAutomationRun) -> str:
    if run.target_task_id is None:
        note = (run.context or {}).get("target") or {}
        return f"{note.get('key') or 'Zieltask'} (gelöscht)" if note.get("id") else "ganzes Release"
    return _label(run.target_task)


def _checked_target(run: ReleaseAutomationRun, target_task_id: str, skipped) -> Optional[Task]:
    """Prüft eine neue Laufgrenze: Task des Releases, bis zu dem noch etwas offen ist. Leer = keine Grenze."""
    value = (target_task_id or "").strip()
    if not value:
        if not _open_tasks(run.release, None, skipped):
            raise AutomationError("Im Release ist kein Task mehr offen.")
        return None
    try:
        target_uuid = uuid.UUID(value)
    except ValueError:
        raise AutomationError("Ungültiger Zieltask.")
    target = Task.objects.filter(pk=target_uuid, release_id=run.release_id).first()
    if target is None:
        raise AutomationError("Der Zieltask gehört nicht zu diesem Release.")
    if not _open_tasks(run.release, target.id, skipped):
        raise AutomationError(f"Bis einschließlich {_label(target)} ist nichts mehr offen; bitte einen späteren Zieltask wählen.")
    return target


# ---------------------------------------------------------------------------
# Anzeige (nur lesen: keine KI-Aufrufe, keine Starts)
# ---------------------------------------------------------------------------

def _gate_view(gate) -> Optional[Dict[str, Any]]:
    if not gate:
        return None
    keys = ("task_id", "task_key", "pr_number", "merge_commit", "target_branch", "repo", "merged_at", "opened_at", "reason")
    return {k: gate.get(k) for k in keys}


def serialize(run: ReleaseAutomationRun) -> Dict[str, Any]:
    task = run.current_task
    child = run.current_run
    return {
        "id": run.id,
        "release_id": run.release_id,
        "state": run.state,
        "profile_id": run.profile_id,
        "profile_name": automation.profile_name(run.profile_id),
        "only_profile": run.only_profile,
        "merge_rule": run.merge_rule,
        "target_task_id": run.target_task_id,
        "target_task_key": run.target_task.task_key if run.target_task else ((run.context or {}).get("target") or {}).get("key", ""),
        "target_task_title": run.target_task.title if run.target_task else ((run.context or {}).get("target") or {}).get("title", ""),
        "target_problem": _target_problem(run) if run.state in OPEN_STATES else "",
        "pause_requested": run.pause_requested,
        "current_task_id": task.id if task else None,
        "current_task_key": task.task_key if task else "",
        "current_task_title": task.title if task else "",
        "current_run_id": child.id if child else None,
        "current_step_label": automation.STEP_LABELS.get(child.step, "") if child else "",
        "halt_code": run.halt_code,
        "halt_reason": run.halt_reason,
        "halt_ref": automation.halt_ref(run),
        "wait_reason": maintenance.run_wait_reason(run, child.execution_run if child else None),
        "halt_actions": [{"id": a, "label": ACTION_LABELS.get(a, a)} for a in (run.halt_actions or [])],
        "progress": dict(run.progress or {}),
        "skipped_task_ids": list((run.context or {}).get("skipped") or []),
        "build_gate": _gate_view((run.context or {}).get("build_gate")),
        "history": list(run.history or []),
        "triggered_by": run.triggered_by,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "finished_at": run.finished_at,
    }


def status(release) -> Dict[str, Any]:
    """Reihenfolge, Zustand je Task und aktueller Lauf – nur aus gespeicherten Daten."""
    from apps.tasks.plan_order import waiting_for

    run = open_run_for(release) or ReleaseAutomationRun.objects.filter(release=release).first()
    skipped = set((run.context or {}).get("skipped") or []) if run and run.state in OPEN_STATES else set()
    rows: List[Dict[str, Any]] = []
    next_marked = False
    gate = (run.context or {}).get("build_gate") if run and run.state in OPEN_STATES else None
    followups = set(((run.context or {}).get("followups") or {}) if run else ())
    for task in ordered_tasks(release, run.target_task_id if run else None):
        settled = is_settled(task)
        waits = [] if settled else waiting_for(task)
        if gate and gate.get("task_id") == str(task.id):
            state = "build"  # gemergt, wartet auf den grünen Zielbranch-Build
        elif settled:
            state = "done"
        elif run and run.state in OPEN_STATES and run.current_task_id == task.id:
            state = "current"
        elif str(task.id) in skipped:
            state = "skipped"
        elif waits:
            state = "waiting"
        elif not next_marked:
            state, next_marked = "next", True
        else:
            state = "queued"
        rows.append({
            "task_id": str(task.id),
            "task_key": task.task_key,
            "title": task.title,
            "status": task.status,
            "release_position": task.release_position,
            "waiting_for": waits,
            "pr_number": task.forgejo_pr_number,
            "state": state,
            "followup": str(task.id) in followups,
        })
    from apps.ai_assistant.worker_service import WorkerService

    worker = WorkerService()
    profile, adapter, _error = worker.resolve_cli_profile("default", "IMPLEMENTATION")
    reason = ReleaseAutomationRun.start_block_reason(release)
    auto_merge_enabled = _auto_merge_allowed()
    from apps.ai_assistant.parallel_runs import other_runs_for_release

    return {
        "release_id": str(release.id),
        "version": release.version,
        "can_start": reason is None,
        "block_reason": reason or "",
        "auto_merge_enabled": auto_merge_enabled,
        "available_merge_rules": ["MANUAL", "AUTO_AFTER_CI"] if auto_merge_enabled else ["MANUAL"],
        "default_profile": {
            "id": str((profile or {}).get("id") or adapter or ""),
            "name": str((profile or {}).get("name") or adapter or ""),
        },
        "available_profiles": worker.list_cli_profiles("IMPLEMENTATION"),
        "tasks": rows,
        "checkpoints": CHECKPOINTS,
        "run": serialize(run) if run else None,
        "parallel_runs": other_runs_for_release(release),
    }
