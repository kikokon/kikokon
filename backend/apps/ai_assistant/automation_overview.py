"""Zentrale Übersicht der Automatikläufe und der Warteschlange der KI-Umsetzungen (TW-496).

Fasst Task-, Konzept- und Release-Automatikläufe zu einer Liste zusammen, zeigt die Last je
Worker-Profil und Benutzer und die Warteschlange auf dem Worker (Sperre plus wartende Läufe).

Sichtbarkeit: KIKokon kennt keine Projektmitglieder; wie im übrigen System sehen alle angemeldeten
Benutzer alle Läufe. Steuern (pausieren, fortsetzen, abbrechen, Warteschlange) dürfen aus der
Übersicht nur Admins – die Aktionen an Task, Konzept und Release behalten ihre eigenen Rechte.
"""
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import Q
from django.utils import timezone

from apps.ai_assistant import automation
from apps.ai_assistant.models import (
    AgentExecutionRun, AutomationRun, ConceptAutomationRun, ReleaseAutomationRun,
)

KINDS = ("TASK", "CONCEPT", "RELEASE")
KIND_LABELS = {"TASK": "Task", "CONCEPT": "Konzept", "RELEASE": "Projekt/Release"}
OPEN_DISPLAY_STATES = ("RUNNING", "WAITING", "HALTED", "PAUSED")
CLOSED_STATES = ("DONE", "CANCELLED")
STATE_FILTERS = ("OPEN", "ALL") + OPEN_DISPLAY_STATES + CLOSED_STATES
DISPLAY_LABELS = {
    "RUNNING": "Läuft",
    "WAITING": "Wartet",
    "HALTED": "Hält an",
    "PAUSED": "Pausiert",
    "DONE": "Abgeschlossen",
    "CANCELLED": "Abgebrochen",
}
# Halte, die einer Pause entsprechen (Wunsch des Menschen, Not-Aus, Kontingentpause)
PAUSE_HALT_CODES = ("PAUSE_REQUESTED", "PAUSED", "QUOTA")
# Ein aktiver Lauf ohne Lebenszeichen über diese Zeit hängt: Die Wiederaufnahme hätte ihn schon übernehmen müssen.
STALE_AFTER_SECONDS = 2 * automation.RESUME_AFTER_SECONDS
ACTION_LABELS = {"pause": "Pausieren", "resume": "Fortsetzen", "cancel": "Abbrechen"}
MAX_LIMIT = 200


class OverviewError(ValueError):
    pass


def _queue_limits() -> Tuple[int, int]:
    from apps.ai_assistant.router import CLI_QUEUE_MAX_WAIT_MINUTES

    # Warnung ab 80 % der Höchstwartezeit, danach gilt der Lauf als verwaist
    return CLI_QUEUE_MAX_WAIT_MINUTES, int(CLI_QUEUE_MAX_WAIT_MINUTES * 0.8)


def _display_state(state: str, halt_code: str, exec_status: Optional[str], exec_phase: Optional[str]) -> str:
    if state in CLOSED_STATES:
        return state
    if state == "HALTED":
        return "PAUSED" if halt_code in PAUSE_HALT_CODES else "HALTED"
    if exec_status == "PENDING" and exec_phase == "WARTET":
        return "WAITING"
    return "RUNNING"


def _rows(kind: str, project_id=None, triggered_by: str = "", open_only: bool = False) -> List[Dict[str, Any]]:
    """Leichte Zeilen (ohne Objekte) für Zählen, Filtern, Sortieren und Seitenaufteilung."""
    if kind == "TASK":
        qs = AutomationRun.objects.all()
        project_q = Q(task__project_id=project_id)
        exec_prefix = "execution_run__"
    elif kind == "CONCEPT":
        qs = ConceptAutomationRun.objects.all()
        project_q = Q(thread__project_id=project_id)
        exec_prefix = "current_run__execution_run__"
    else:
        qs = ReleaseAutomationRun.objects.all()
        project_q = Q(release__project_id=project_id)
        exec_prefix = "current_run__execution_run__"
    if project_id:
        qs = qs.filter(project_q)
    if triggered_by:
        qs = qs.filter(triggered_by__iexact=triggered_by.strip())
    if open_only:
        qs = qs.filter(state__in=AutomationRun.OPEN_STATES)
    rows = []
    for values in qs.values(
        "id", "state", "halt_code", "created_at", "triggered_by", "profile_id",
        f"{exec_prefix}status", f"{exec_prefix}phase",
    ):
        rows.append({
            "kind": kind,
            "id": values["id"],
            "created_at": values["created_at"],
            "triggered_by": values["triggered_by"] or "",
            "profile_id": values["profile_id"] or "",
            "display_state": _display_state(
                values["state"], values["halt_code"] or "",
                values[f"{exec_prefix}status"], values[f"{exec_prefix}phase"],
            ),
        })
    return rows


class _ProfileNames(dict):
    def __missing__(self, profile_id: str) -> str:
        try:
            name = automation.profile_name(profile_id)
        except Exception:  # die Übersicht darf an kaputten Profilen nie scheitern
            name = profile_id or "Route „Umsetzung“"
        self[profile_id] = name
        return name


def _parents() -> Dict[Any, Tuple[str, str, str]]:
    """Task-Läufe, die gerade von einem offenen Konzept- oder Release-Lauf gesteuert werden."""
    parents: Dict[Any, Tuple[str, str, str]] = {}
    for run in ConceptAutomationRun.objects.filter(
        state__in=AutomationRun.OPEN_STATES, current_run__isnull=False,
    ).select_related("thread"):
        parents[run.current_run_id] = ("CONCEPT", str(run.id), f"Konzept {_thread_label(run.thread)}")
    for run in ReleaseAutomationRun.objects.filter(
        state__in=AutomationRun.OPEN_STATES, current_run__isnull=False,
    ).select_related("release"):
        parents[run.current_run_id] = ("RELEASE", str(run.id), f"Release {run.release.version}")
    return parents


def _thread_label(thread) -> str:
    key = getattr(thread, "thread_key", "") if getattr(thread, "thread_number", None) else ""
    return f"{key} {thread.title}".strip()


def _task_label(task) -> str:
    if task is None:
        return ""
    return f"{task.task_key} {task.title}".strip() if getattr(task, "task_number", None) else task.title


def _is_stale(state: str, heartbeat, now) -> bool:
    if state != "ACTIVE":
        return False
    return heartbeat is None or heartbeat < now - timedelta(seconds=STALE_AFTER_SECONDS)


def _active_exec(exec_run: Optional[AgentExecutionRun]) -> Tuple[Optional[Any], str]:
    if exec_run is None or exec_run.status != "PENDING":
        return None, ""
    return exec_run.id, exec_run.phase or ""


def _actions(kind: str, run) -> List[Dict[str, str]]:
    if run.state not in AutomationRun.OPEN_STATES:
        return []
    ids = []
    if kind == "RELEASE" and run.state == "ACTIVE" and not run.pause_requested:
        ids.append("pause")
    if run.state == "HALTED" and "resume" in (run.halt_actions or []):
        from apps.ai_assistant.release_automation import TARGET_HALTS

        # Am Ziel des Release-Laufs führt „Fortsetzen“ nur mit neuer Laufgrenze weiter (dort im Release)
        if not (kind == "RELEASE" and run.halt_code in TARGET_HALTS):
            ids.append("resume")
    ids.append("cancel")
    return [{"id": a, "label": ACTION_LABELS[a]} for a in ids]


def _serialize(kind: str, run, profiles: _ProfileNames, parents, now) -> Dict[str, Any]:
    if kind == "TASK":
        task = run.task
        project = task.project
        exec_id, exec_phase = _active_exec(run.execution_run)
        target_id, target_label = task.id, _task_label(task)
        current_task = task
        step_label = automation.STEP_LABELS.get(run.step, run.step)
        route = f"/tasks?task={task.id}"
        pause_requested = False
    else:
        child = run.current_run
        exec_id, exec_phase = _active_exec(child.execution_run if child else None)
        current_task = run.current_task
        child_step = automation.STEP_LABELS.get(child.step, child.step) if child else ""
        if current_task is not None:
            step_label = f"{_task_label(current_task)}: {child_step}" if child_step else _task_label(current_task)
        else:
            step_label = "Nächsten Task wählen" if run.state == "ACTIVE" else ""
        if kind == "CONCEPT":
            project = run.thread.project
            target_id, target_label = run.thread.id, _thread_label(run.thread)
            route = f"/projects?project={project.id}&thread={run.thread.id}"
            pause_requested = False
        else:
            release = run.release
            project = release.project
            target_id = release.id
            target_label = f"Release {release.version}" + (f" – {release.title}" if release.title else "")
            if project is not None:
                route = f"/projects?project={project.id}"
            else:
                route = "/applications"
            pause_requested = run.pause_requested
    parent = parents.get(run.id) if kind == "TASK" else None
    project_name = project.name if project is not None else ""
    if not project_name and kind == "RELEASE" and run.release.application_id:
        project_name = run.release.application.name
    display = _display_state(
        run.state, run.halt_code or "", "PENDING" if exec_id else None, exec_phase or None,
    )
    return {
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "id": run.id,
        "project_id": project.id if project is not None else None,
        "project_name": project_name,
        "target_id": target_id,
        "target_label": target_label,
        "current_task_id": current_task.id if current_task is not None else None,
        "current_task_label": _task_label(current_task),
        "route": route,
        "state": run.state,
        "display_state": display,
        "display_label": DISPLAY_LABELS[display],
        "step_label": step_label,
        "halt_code": run.halt_code or "",
        "halt_reason": run.halt_reason or "",
        "pause_requested": pause_requested,
        "triggered_by": run.triggered_by or "",
        "created_at": run.created_at,
        "heartbeat_at": run.heartbeat_at,
        "finished_at": run.finished_at,
        "stale": _is_stale(run.state, run.heartbeat_at, now),
        "profile_id": run.profile_id or "",
        "profile_name": profiles[run.profile_id or ""],
        "execution_run_id": exec_id,
        "execution_run_phase": exec_phase,
        "parent_kind": parent[0] if parent else "",
        "parent_id": parent[1] if parent else "",
        "parent_label": parent[2] if parent else "",
        "actions": _actions(kind, run),
    }


def _load(kind: str, ids) -> Dict[Any, Any]:
    if kind == "TASK":
        qs = AutomationRun.objects.select_related("task__project", "execution_run")
    elif kind == "CONCEPT":
        qs = ConceptAutomationRun.objects.select_related(
            "thread__project", "current_task", "current_run__execution_run",
        )
    else:
        qs = ReleaseAutomationRun.objects.select_related(
            "release__project", "release__application", "current_task", "current_run__execution_run",
        )
    return {run.id: run for run in qs.filter(id__in=list(ids))}


def load_run(kind: str, run_id):
    run = _load(kind, [run_id]).get(run_id)
    if run is None:
        raise LookupError("Automatiklauf nicht gefunden.")
    return run


def serialize_one(kind: str, run) -> Dict[str, Any]:
    return _serialize(kind, run, _ProfileNames(), _parents(), timezone.now())


def _group(rows: List[Dict[str, Any]], key: str, labels) -> List[Dict[str, Any]]:
    groups: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        value = row[key]
        entry = groups.setdefault(value, {
            "key": value, "label": labels(value), "total": 0,
            **{state: 0 for state in OPEN_DISPLAY_STATES},
        })
        entry["total"] += 1
        entry[row["display_state"]] += 1
    return sorted(groups.values(), key=lambda g: (-g["total"], g["label"].lower()))


def queue_view() -> Dict[str, Any]:
    """Wer die Sperre der Worker-CLI hält und welche KI-Läufe in welcher Reihenfolge warten."""
    max_wait, warn_after = _queue_limits()
    now = timezone.now()
    pending = list(
        AgentExecutionRun.objects.filter(status="PENDING").select_related("task__project").order_by("created_at")
    )
    automations = {
        run.execution_run_id: run
        for run in AutomationRun.objects.filter(
            state__in=AutomationRun.OPEN_STATES, execution_run_id__in=[r.id for r in pending],
        )
    }
    profiles = _ProfileNames()

    def entry(run: AgentExecutionRun) -> Dict[str, Any]:
        auto = automations.get(run.id)
        task = run.task
        project = task.project if task is not None else None
        return {
            "id": run.id,
            "title": run.title,
            "model_name": run.model_name,
            "phase": run.phase or "",
            "task_id": task.id if task is not None else None,
            "task_label": _task_label(task),
            "project_id": project.id if project is not None else None,
            "project_name": project.name if project is not None else "",
            "triggered_by": run.triggered_by or "",
            "created_at": run.created_at,
            "started_at": run.started_at,
            "automation_run_id": auto.id if auto else None,
            "profile_name": profiles[auto.profile_id or ""] if auto else "",
        }

    running = sorted((r for r in pending if r.started_at), key=lambda r: r.started_at, reverse=True)
    holder = entry(running[0]) if running else None
    waiting = []
    for position, run in enumerate((r for r in pending if not r.started_at), start=1):
        item = entry(run)
        minutes = max(0, int((now - run.created_at).total_seconds() // 60))
        item.update({"position": position, "wait_minutes": minutes, "near_limit": minutes >= warn_after})
        waiting.append(item)
    return {
        "holder": holder,
        "waiting": waiting,
        "max_wait_minutes": max_wait,
        "warn_after_minutes": warn_after,
        # Die Datei-Sperre (flock) vergibt keinen festen Platz: Die Reihenfolge ist die Ankunft, nach vorn
        # ziehen ist nicht möglich (siehe docs/entscheidungen/0009-automatiklauf-uebersicht-sichtbarkeit-und-warteschlange.md).
        "can_reorder": False,
    }


def overview(
    *, state: str = "OPEN", kind: str = "", project_id=None, triggered_by: str = "",
    limit: int = 50, offset: int = 0,
) -> Dict[str, Any]:
    state = (state or "OPEN").strip().upper()
    kind = (kind or "").strip().upper()
    if state not in STATE_FILTERS:
        raise OverviewError("Unbekannter Zustand.")
    if kind and kind not in KINDS:
        raise OverviewError("Unbekannte Art.")
    limit = max(1, min(int(limit or 50), MAX_LIMIT))
    offset = max(0, int(offset or 0))
    kinds = [kind] if kind else list(KINDS)
    open_only = state not in ("ALL",) + CLOSED_STATES
    rows = [r for k in kinds for r in _rows(k, project_id, triggered_by, open_only=open_only)]
    open_rows = [r for r in rows if r["display_state"] in OPEN_DISPLAY_STATES]
    if state == "OPEN":
        selected = open_rows
    elif state == "ALL":
        selected = rows
    else:
        selected = [r for r in rows if r["display_state"] == state]
    selected.sort(key=lambda r: r["created_at"], reverse=True)
    page = selected[offset:offset + limit]
    loaded: Dict[str, Dict[Any, Any]] = {}
    for k in kinds:
        ids = [r["id"] for r in page if r["kind"] == k]
        loaded[k] = _load(k, ids) if ids else {}
    profiles = _ProfileNames()
    parents = _parents()
    now = timezone.now()
    items = [
        _serialize(r["kind"], loaded[r["kind"]][r["id"]], profiles, parents, now)
        for r in page if r["id"] in loaded[r["kind"]]
    ]
    counts = {s: sum(1 for r in open_rows if r["display_state"] == s) for s in OPEN_DISPLAY_STATES}
    return {
        "total": len(selected),
        "limit": limit,
        "offset": offset,
        "counts": counts,
        "items": items,
        "load": {
            "by_profile": _group(open_rows, "profile_id", lambda p: profiles[p]),
            "by_user": _group(open_rows, "triggered_by", lambda u: u or "unbekannt"),
        },
        "stale_after_seconds": STALE_AFTER_SECONDS,
        "queue": queue_view(),
    }


def apply_action(kind: str, run, action: str, actor: str = "") -> None:
    """Pausieren, Fortsetzen oder Abbrechen aus der Übersicht – über die bestehenden Aktionen des Laufs."""
    from apps.ai_assistant import concept_automation, release_automation

    allowed = {a["id"] for a in _actions(kind, run)}
    if action not in ACTION_LABELS:
        raise automation.AutomationError("Unbekannte Aktion.")
    if action not in allowed:
        if action == "pause" and kind != "RELEASE":
            raise automation.AutomationError(
                "Pausieren gibt es nur für Release-Automatikläufe; diesen Lauf bitte abbrechen oder am Halt beantworten."
            )
        raise automation.AutomationError("Diese Aktion passt nicht zum aktuellen Zustand des Laufs.")
    if kind == "RELEASE" and action == "pause":
        release_automation.request_pause(run, actor=actor)
        return
    if kind == "TASK":
        automation.apply_action(run, action, actor=actor)
    elif kind == "CONCEPT":
        concept_automation.apply_action(run, action, actor=actor)
    else:
        release_automation.apply_action(run, action, actor=actor)


def cancel_queued(run_id, actor: str = "") -> AgentExecutionRun:
    """Nimmt einen wartenden KI-Lauf aus der Warteschlange. Der Hintergrund-Thread überspringt ihn,
    sobald er die Sperre bekommt, weil der Lauf dann nicht mehr PENDING ist."""
    run = AgentExecutionRun.objects.filter(id=run_id).first()
    if run is None:
        raise LookupError("KI-Lauf nicht gefunden.")
    now = timezone.now()
    steps = list(run.steps or [])
    steps.append({
        "step_index": len(steps) + 1,
        "type": "CANCELLED",
        "title": "In der Warteschlange abgebrochen",
        "detail": f"Abgebrochen von {actor or 'unbekannt'} (Übersicht der Automatikläufe).",
        "timestamp": now.isoformat(),
    })
    changed = AgentExecutionRun.objects.filter(id=run.id, status="PENDING", started_at__isnull=True).update(
        status="FAILED", phase="", cli_outcome="ABGEBROCHEN", steps=steps,
        summary=f"In der Warteschlange abgebrochen von {actor or 'unbekannt'}.",
        total_duration_ms=max(1, int((now - run.created_at).total_seconds() * 1000)),
    )
    if not changed:
        raise automation.AutomationError("Der KI-Lauf wartet nicht (mehr) in der Warteschlange.")
    run.refresh_from_db()
    return run
