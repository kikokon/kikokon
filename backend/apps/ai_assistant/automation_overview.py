"""Zentrale Übersicht der Automatikläufe und der Warteschlange der KI-Umsetzungen (TW-496).

Fasst Task-, Konzept- und Release-Automatikläufe zu einer Liste zusammen, zeigt die Last je
Worker-Profil und Benutzer und die DB-Warteschlange (laufende und wartende KI-Läufe).

Sichtbarkeit: KIKokon kennt keine Projektmitglieder; wie im übrigen System sehen alle angemeldeten
Benutzer alle Läufe. Steuern (pausieren, fortsetzen, abbrechen, Warteschlange) dürfen aus der
Übersicht nur Admins – die Aktionen an Task, Konzept und Release behalten ihre eigenen Rechte.
"""
import re
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from config.actor import TOKEN_MARKER
from apps.ai_assistant import automation, maintenance
from apps.ai_assistant.models import (
    AgentExecutionRun, AutomationRun, ConceptAutomationRun, ReleaseAutomationRun, RetiredWorktree,
    Worker,
)

from . import worker_queue, worker_quota, worker_selection
from .incidents import _ABS_PATH_RE, _redact
from .worker_service import worker_start_block_reason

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


@dataclass(frozen=True)
class Scope:
    project_id: object = None
    application_id: object = None
    release_id: object = None

    def __post_init__(self):
        for key, value in vars(self).items():
            if value and value != "__NONE__":
                try:
                    object.__setattr__(self, key, UUID(str(value)))
                except ValueError:
                    raise OverviewError("Ungültige Filterauswahl.") from None

    def matches(self, project_id, application_id, release_id):
        return all(
            not value or actual == (None if value == "__NONE__" else value)
            for value, actual in zip(vars(self).values(), (project_id, application_id, release_id), strict=True)
        )


def _rows(kind: str, triggered_by: str = "", open_only: bool = False) -> List[Dict[str, Any]]:
    """Leichte Zeilen für Zählen, Filtern, Sortieren und Seitenaufteilung."""
    model, fields = {
        "TASK": (AutomationRun, ("task__project_id", "task__application_id", "task__release_id")),
        "CONCEPT": (ConceptAutomationRun, ("thread__project_id", None, None)),
        "RELEASE": (ReleaseAutomationRun, ("release__project_id", "release__application_id", "release_id")),
    }[kind]
    qs = model.objects.all()
    exec_prefix = "execution_run__" if kind == "TASK" else "current_run__execution_run__"
    if triggered_by:
        name = triggered_by.strip()  # findet auch Läufe über Tokens dieser Person
        qs = qs.filter(Q(triggered_by__iexact=name) | Q(triggered_by__istartswith=name + TOKEN_MARKER))
    if open_only:
        qs = qs.filter(state__in=AutomationRun.OPEN_STATES)
    rows = []
    for values in qs.values(
        "id", "state", "halt_code", "created_at", "triggered_by", "profile_id",
        f"{exec_prefix}status", f"{exec_prefix}phase", *(field for field in fields if field),
    ):
        rows.append({
            "kind": kind,
            "scope": tuple(values.get(field) for field in fields),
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


def stale_runs(now):
    """Hängende Läufe je Art, unabhängig von der Seitengröße der Übersicht."""
    stale = Q(heartbeat_at__isnull=True) | Q(heartbeat_at__lt=now - timedelta(seconds=STALE_AFTER_SECONDS))
    for kind, model in zip(KINDS, (AutomationRun, ConceptAutomationRun, ReleaseAutomationRun), strict=True):
        yield kind, model.objects.filter(stale, state="ACTIVE")


def stale_run_count(now) -> int:
    return sum(runs.count() for _, runs in stale_runs(now))


def halt_stale_run(kind: str, run, actor: str) -> None:
    """Einen verwaisten Lauf zur manuellen Fortsetzung anhalten."""
    from apps.ai_assistant import concept_automation, release_automation

    service = {"TASK": automation, "CONCEPT": concept_automation, "RELEASE": release_automation}[kind]
    service._halt(run, "ERROR", f"Hängender Lauf zurückgesetzt von {actor}.", ["resume"])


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
        execution = run.execution_run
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
        execution = child.execution_run if child else None
        exec_id, exec_phase = _active_exec(execution)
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
        "halt_reason": _run_message(run.halt_reason),
        "halt_ref": automation.halt_ref(run),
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
        "worker_name": execution.running_worker_name if exec_id else "",
        "parent_kind": parent[0] if parent else "",
        "parent_id": parent[1] if parent else "",
        "parent_label": parent[2] if parent else "",
        "actions": _actions(kind, run),
    }


def _load(kind: str, ids) -> Dict[Any, Any]:
    if kind == "TASK":
        qs = AutomationRun.objects.select_related("task__project", "execution_run__worker")
    elif kind == "CONCEPT":
        qs = ConceptAutomationRun.objects.select_related(
            "thread__project", "current_task", "current_run__execution_run__worker",
        )
    else:
        qs = ReleaseAutomationRun.objects.select_related(
            "release__project", "release__application", "current_task", "current_run__execution_run__worker",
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


def _run_message(value):
    """Schwärzt Zugangsdaten, Webadressen und absolute Pfade in Laufmeldungen."""
    def mask(match):
        raw = match.group()
        return "***" + raw[len(raw.rstrip(".,;:!?")):]

    text = re.sub(r"""(?i)\bhttps?://[^\s<>"'`()\[\]]+""", mask, _redact(value))
    return _ABS_PATH_RE.sub(mask, text)


def _safe_message(value):
    """Freitext aus Agenten und Fehlermeldungen kann Pfade oder Prompts enthalten."""
    match = re.match(r"^Repo ([\w.-]+) fehlt auf Worker ([\w .-]+?)(?:\. |$)", value or "")
    return f"Repo {match[1]} fehlt auf Worker {match[2]}" if match else ""


def _worker_card(worker, slots):
    occupied = worker.max_parallel - slots[worker.pk]
    if worker.busy_until_next_status:
        occupied = max(occupied, worker.max_parallel)
    return {
        "name": worker.name, "operating_state": worker.operating_state, "reachable": worker.answers,
        "token_rejected": worker.rejects_token,
        "status_checked_at": worker.status_checked_at,
        "max_parallel": worker.max_parallel, "occupied": occupied,
        "running": [], "waiting": [], "hidden": 0, "events": [], "messages": [],
        "quota": worker_quota.rows(worker),
    }


def _worker_notes(cards, pending):
    """Zeigt die jüngsten Reparaturschritte und Repo-Hinweise auch nach einem Abbruch."""
    if not cards:
        return
    recent = AgentExecutionRun.objects.filter(
        worker_id__in=cards, status__in=["FAILED", "SUCCESS", "WARNING", "CANCELLED"],
    ).only("worker_id", "steps", "summary").order_by("-created_at")[:100]
    for run in [*pending, *recent]:
        queued = getattr(run, "queue_entry", None) if run.status == "PENDING" else None
        card = cards.get(run.worker_id or getattr(queued, "worker_id", None))
        if card:
            message = _safe_message(run.summary)
            if message and message not in card["messages"] and len(card["messages"]) < 5:
                card["messages"].append(message)
        for step in reversed(run.steps):
            if step.get("code") != "WORKER_REPAIR" or not step.get("timestamp") or not step.get("title"):
                continue
            observation = step.get("observation", "")
            target = cards.get(int(observation[7:])) if re.fullmatch(r"worker:\d+", observation) else card
            if target:
                target["events"].append({"title": step["title"], "timestamp": step["timestamp"]})
    for card in cards.values():
        card["events"] = sorted(card["events"], key=lambda event: event["timestamp"], reverse=True)[:5]


def _wait_reason(queued, workers, slots, checked, now):
    if not workers:
        return "Der Worker ist belegt." if slots[None] <= 0 else "Wartet auf die Zuteilung."
    if not queued:
        return "Wartet auf die Zuteilung."
    if queued.run.task_id and worker_queue.task_starting(queued.run, bound=queued.worker_bound):
        return f"Ein anderer Lauf für diesen Task {'startet gerade' if queued.worker_bound else 'läuft bereits'}."
    wake_pause = worker_queue.retry_constraints(queued.run, now, checked, slots)
    _, reason = worker_selection.selection(queued, workers, slots, wake_pause=wake_pause)
    return reason or "Wartet auf die Zuteilung."


def queue_view(scope=Scope()) -> Dict[str, Any]:
    """Die Platzbelegung und die Ankunftsfolge gelten vor jeder Anzeigeauswahl."""
    max_wait, warn_after = _queue_limits()
    now = timezone.now()
    pending = list(
        AgentExecutionRun.objects.filter(status="PENDING")
        .select_related("task__project", "queue_entry__project", "queue_entry__worker", "verify_run")
        .defer("queue_entry__start_parameters_enc", "queue_entry__worker__token_enc", "incidents")
        .annotate(arrival=Coalesce("queue_entry__arrived_at", "created_at"), occupied=worker_selection.OCCUPIED)
        .order_by("arrival", "queue_entry__pk", "pk")
    )
    automations = {
        run.execution_run_id: run
        for run in AutomationRun.objects.filter(
            state__in=AutomationRun.OPEN_STATES, execution_run_id__in=[r.id for r in pending],
        ).only("execution_run_id", "profile_id")
    }
    profiles = _ProfileNames()
    workers = list(Worker.objects.prefetch_related("projects"))
    checked = {worker.pk: worker.status_checked_at for worker in workers}
    slots = worker_selection.free_slots(workers, (r.worker_id for r in pending if r.occupied))
    cards = {worker.pk: _worker_card(worker, slots) for worker in workers}
    _worker_notes(cards, pending)
    holder = None
    waiting = []
    position = 0
    in_maintenance = maintenance.wait_reason() if pending else ""
    blocked = (worker_start_block_reason() or in_maintenance) if pending else None
    for run in pending:
        queued = getattr(run, "queue_entry", None)
        task = run.task
        project = task.project if task else getattr(queued, "project", None)
        visible = scope.matches(
            project.pk if project else None, task.application_id if task else None, task.release_id if task else None,
        )
        auto = automations.get(run.id)
        running = run.occupied
        if queued and not running:
            queued.run = run
            worker_queue.resolve_binding(queued)
        bound = bool(queued and queued.worker_bound)
        worker_id = queued.worker_id if bound else None
        if running:
            worker_id = run.worker_id or (workers[0].pk if workers else None)
        card = cards.get(worker_id)
        item = {
            "id": run.id, "title": run.title, "model_name": run.model_name, "phase": run.phase or "",
            "summary": _run_message(run.summary), "task_id": run.task_id, "task_label": _task_label(task),
            "project_id": project.id if project else None, "project_name": project.name if project else "",
            "triggered_by": run.triggered_by or "", "created_at": run.created_at, "started_at": run.started_at,
            "automation_run_id": auto.id if auto else None,
            "profile_name": profiles[auto.profile_id or ""] if auto else run.model_name,
            "worker_name": card["name"] if card else "",
        }
        if not visible and card:
            card["hidden"] += 1
        if running:
            if visible:
                item["runtime_seconds"] = max(0, int((now - (run.started_at or run.arrival)).total_seconds()))
                if card:
                    card["running"].append(item)
                if holder is None or (run.started_at or run.arrival) > (holder["started_at"] or holder["created_at"]):
                    holder = item
            continue
        position += 1
        reason = blocked or _wait_reason(queued, workers, slots, checked, now)
        if not visible:
            continue
        minutes = max(0, int((now - run.arrival).total_seconds() // 60))
        held_at = getattr(queued, "held_at", None)
        limit_minutes = (now - max(run.arrival, held_at or run.arrival)).total_seconds() // 60
        item.update({
            "position": position, "wait_minutes": minutes, "wait_reason": reason, "arrived_at": run.arrival,
            "near_limit": not in_maintenance and limit_minutes >= warn_after and not bound and not run.resume_context.get("capability_wait"),
            "can_restart": bool(bound and queued.worker
                                and (queued.worker.reachable is False or queued.worker.is_off
                                     or queued.worker.access_refusal)
                                and run.task_id and run.task.task_kind != "PRUEFUNG"
                                and run.task.status == "IN_PROGRESS" and run.task.forgejo_pr_merged is False
                                and not hasattr(run, "verify_run") and not run.worker_job_id),
        })
        waiting.append(item)
        if card:
            card["waiting"].append(item)
    return {
        "workers": list(cards.values()), "holder": holder, "waiting": waiting, "hidden": position - len(waiting),
        "max_wait_minutes": max_wait, "warn_after_minutes": warn_after, "can_reorder": False,
    }


def retired_worktrees():
    return [
        {
            "id": old.pk, "worker_name": old.worker.name,
            "task_label": _task_label(old.task) or f"{old.branch} (Task gelöscht)",
        }
        for old in RetiredWorktree.objects.select_related("task", "worker").order_by("pk")
    ]


def run_overview(
    scope: Scope,
    *, state: str = "OPEN", kind: str = "", triggered_by: str = "",
    limit: int = 50, offset: int = 0,
) -> Dict[str, Any]:
    """Die Laufseite wird auch von der Dashboard-Karte verwendet."""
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
    unfiltered = [r for k in kinds for r in _rows(k, triggered_by, open_only=open_only)]
    rows = [r for r in unfiltered if scope.matches(*r["scope"])]
    open_rows = [r for r in rows if r["display_state"] in OPEN_DISPLAY_STATES]

    def selected_state(row):
        return state == "ALL" or row["display_state"] == state or (
            state == "OPEN" and row["display_state"] in OPEN_DISPLAY_STATES
        )

    selected = [r for r in rows if selected_state(r)]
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
        "hidden": sum(selected_state(r) for r in unfiltered) - len(selected),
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
    }


def overview(
    *, state: str = "OPEN", kind: str = "", project_id=None, triggered_by: str = "",
    limit: int = 50, offset: int = 0, application_id=None, release_id=None,
) -> Dict[str, Any]:
    scope = Scope(project_id, application_id, release_id)
    data = run_overview(scope, state=state, kind=kind, triggered_by=triggered_by, limit=limit, offset=offset)
    queue = queue_view(scope)
    data["workers"] = queue.pop("workers")
    data["queue"] = queue
    return data


def apply_action(kind: str, run, action: str, actor: str = "", halt_ref: str = "") -> None:
    """Pausieren, Fortsetzen oder Abbrechen aus der Übersicht – über die bestehenden Aktionen des Laufs."""
    from apps.ai_assistant import concept_automation, release_automation

    automation.check_halt_ref(run, halt_ref)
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
        automation.apply_action(run, action, actor=actor, halt_ref=halt_ref)
    elif kind == "CONCEPT":
        concept_automation.apply_action(run, action, actor=actor)
    else:
        release_automation.apply_action(run, action, actor=actor, halt_ref=halt_ref)


def cancel_queued(run_id, actor: str = "") -> AgentExecutionRun:
    """Nimmt einen wartenden KI-Lauf aus der Warteschlange."""
    from . import worker_queue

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
    changed = AgentExecutionRun.objects.filter(
        id=run.id, status="PENDING", started_at__isnull=True, worker_job_id="",
    ).exclude(queue_entry__state="ASSIGNED").update(
        status="FAILED", phase="", cli_outcome="ABGEBROCHEN", steps=steps,
        summary=f"In der Warteschlange abgebrochen von {actor or 'unbekannt'}.",
        total_duration_ms=max(1, int((now - run.created_at).total_seconds() * 1000)),
    )
    if not changed:
        raise automation.AutomationError("Der KI-Lauf wartet nicht (mehr) in der Warteschlange.")
    worker_queue.finish(run.pk)
    run.refresh_from_db()
    return run
