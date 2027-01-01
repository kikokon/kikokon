"""Statuskarten des Dashboards (TW-411): Automatikläufe, KI-Läufe, Warteschlange und nächste Releases.

Eine Antwort für alle vier Karten. Jede Karte wird für sich berechnet: Scheitert eine, liefert sie
`error` und leere Einträge, die übrigen Karten bleiben gefüllt. Der Projektfilter gilt serverseitig,
bei Tasks über das Projekt des Tasks, bei Releases über das Projekt des Releases.
Rein lesend: Die Karten stoßen weder Wiederaufnahmen noch andere Aktionen an.
"""
import logging
from datetime import timedelta
from typing import Any, Callable, Dict, List

from django.db.models import Count, F, Q
from django.utils import timezone

from apps.ai_assistant.automation_overview import Scope, _task_label, run_overview
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, ConceptAutomationRun, ReleaseAutomationRun

logger = logging.getLogger(__name__)

CARD_LIMIT = 10
RELEASE_LIMIT = 3
RECENT_HOURS = 24
FINISHED_STATUSES = ("SUCCESS", "WARNING", "FAILED", "CANCELLED")
# Für den Release-Fortschritt gilt ein Task ab Review (bzw. gemergt) als erledigt
PROGRESS_DONE_STATUSES = ("REVIEW", "APPROVED", "DONE", "CLOSED")


def _task_route(task_id) -> str:
    return f"/tasks?task={task_id}"


def _minutes_since(moment, now) -> int:
    return max(0, int((now - moment).total_seconds() // 60))


# ---------------------------------------------------------------------------
# Karte 1: Automatikläufe
# ---------------------------------------------------------------------------

def automation_card(project_id=None) -> Dict[str, Any]:
    data = run_overview(Scope(project_id), limit=CARD_LIMIT)
    items = [
        {
            "id": item["id"],
            "kind": item["kind"],
            "kind_label": item["kind_label"],
            "target_label": item["target_label"],
            "route": item["route"],
            "step_label": item["step_label"],
            "worker_name": item["worker_name"],
            "state": item["state"],
            "display_state": item["display_state"],
            "display_label": item["display_label"],
            "halted": item["state"] == "HALTED",
            "halt_reason": item["halt_reason"],
            "project_name": item["project_name"],
            "created_at": item["created_at"],
        }
        for item in data["items"]
    ]
    return {"items": items, "total": data["total"]}


# ---------------------------------------------------------------------------
# Karte 2: KI-Läufe (laufende und in den letzten 24 h abgeschlossene)
# ---------------------------------------------------------------------------

def _exec_base(project_id):
    qs = AgentExecutionRun.objects.select_related("task", "worker")
    if project_id:
        qs = qs.filter(task__project_id=project_id)
    return qs


def _exec_item(run: AgentExecutionRun, now, running: bool) -> Dict[str, Any]:
    start = run.started_at or run.created_at
    if running:
        duration_ms = max(0, int((now - start).total_seconds() * 1000))
        finished_at = None
    else:
        duration_ms = run.total_duration_ms or 0
        finished_at = start + timedelta(milliseconds=duration_ms)
    task = run.task
    return {
        "id": run.id,
        "title": run.title,
        "model_name": run.model_name,
        "status": run.status,
        "phase": run.phase or "",
        "running": running,
        "worker_name": run.running_worker_name,
        "task_id": task.id if task is not None else None,
        "task_label": _task_label(task) if task is not None else run.title,
        "route": _task_route(task.id) if task is not None else "/ai?tab=runs",
        "duration_ms": duration_ms,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": finished_at,
    }


def ai_runs_card(project_id=None) -> Dict[str, Any]:
    now = timezone.now()
    cutoff = now - timedelta(hours=RECENT_HOURS)
    qs = _exec_base(project_id)
    running = list(qs.filter(status="PENDING").exclude(phase="WARTET").order_by("-created_at"))
    # Ende = Start + Dauer; vorgefiltert über den Start, damit nur wenige Zeilen in Python landen
    candidates = qs.filter(status__in=FINISHED_STATUSES).filter(
        Q(started_at__gte=cutoff - timedelta(hours=RECENT_HOURS))
        | Q(started_at__isnull=True, created_at__gte=cutoff - timedelta(hours=RECENT_HOURS))
    )
    finished = [_exec_item(r, now, running=False) for r in candidates]
    finished = [i for i in finished if i["finished_at"] >= cutoff]
    finished.sort(key=lambda i: i["finished_at"], reverse=True)
    items = [_exec_item(r, now, running=True) for r in running] + finished
    return {"items": items[:CARD_LIMIT], "total": len(items)}


# ---------------------------------------------------------------------------
# Karte 3: Warteschlange
# ---------------------------------------------------------------------------

def _pending_automation_tasks(run, tasks, kind: str, label: str, project_id, now) -> List[Dict[str, Any]]:
    """Tasks eines offenen Konzept-/Release-Laufs, die noch auf ihre Bearbeitung warten."""
    from apps.tasks.plan_order import is_settled, waiting_for

    skipped = set((run.context or {}).get("skipped") or [])
    result = []
    for task in tasks:
        if is_settled(task) or task.id == run.current_task_id or str(task.id) in skipped:
            continue
        if project_id and str(task.project_id) != str(project_id):
            continue
        state = "waiting" if waiting_for(task) else ("next" if not result else "queued")
        result.append({
            "id": f"{kind.lower()}-{run.id}-{task.id}",
            "source": kind,
            "source_label": label,
            "queue_state": state,
            "task_id": task.id,
            "task_label": _task_label(task),
            "route": _task_route(task.id),
            "queued_at": run.created_at,
            "wait_minutes": _minutes_since(run.created_at, now),
        })
    return result


def queue_card(project_id=None) -> Dict[str, Any]:
    from apps.ai_assistant.automation_overview import _thread_label, queue_view
    from apps.ai_assistant.release_automation import ordered_tasks
    from apps.tasks.plan_order import concept_tasks

    now = timezone.now()
    items: List[Dict[str, Any]] = []
    for run in queue_view(Scope(project_id))["waiting"]:
        task_id = run["task_id"]
        items.append({
            "id": f"exec-{run['id']}",
            "source": "AI_RUN",
            "source_label": "KI-Lauf",
            "queue_state": "worker",
            "task_id": task_id,
            "task_label": run["task_label"] or run["title"],
            "route": _task_route(task_id) if task_id else "/ai?tab=runs",
            "queued_at": run["arrived_at"],
            "wait_minutes": run["wait_minutes"],
            "position": run["position"],
            "worker_name": run["worker_name"],
            "wait_reason": run["wait_reason"],
        })
    open_states = AutomationRun.OPEN_STATES
    for run in ConceptAutomationRun.objects.filter(state__in=open_states).select_related("thread").order_by("created_at"):
        label = f"Konzept-Automatik {_thread_label(run.thread)}".strip()
        items += _pending_automation_tasks(run, concept_tasks(run.thread), "CONCEPT", label, project_id, now)
    for run in ReleaseAutomationRun.objects.filter(state__in=open_states).select_related("release").order_by("created_at"):
        label = f"Release-Automatik {run.release.version}"
        items += _pending_automation_tasks(run, ordered_tasks(run), "RELEASE", label, project_id, now)
    return {"items": items[:CARD_LIMIT], "total": len(items)}


# ---------------------------------------------------------------------------
# Karte 4: Nächste Releases
# ---------------------------------------------------------------------------

def releases_card(project_id=None) -> Dict[str, Any]:
    from apps.projects.models import ProjectRelease

    qs = ProjectRelease.objects.exclude(status="DEPLOYED_PROD")
    if project_id:
        qs = qs.filter(project_id=project_id)
    total = qs.count()
    qs = qs.annotate(
        total_tasks=Count("tasks", filter=~Q(tasks__status="WONT_DO")),
        done_tasks=Count("tasks", filter=Q(tasks__status__in=PROGRESS_DONE_STATUSES)),
    ).order_by(F("target_date").asc(nulls_last=True), F("order").asc(nulls_last=True), "created_at")
    items = []
    for release in qs[:RELEASE_LIMIT]:
        percent = round(release.done_tasks * 100 / release.total_tasks) if release.total_tasks else None
        route = f"/projects?project={release.project_id}" if release.project_id else "/applications"
        items.append({
            "id": release.id,
            "version": release.version,
            "title": release.title,
            "status": release.status,
            "status_label": release.get_status_display(),
            "target_date": release.target_date,
            "target_date_kind": release.target_date_kind,
            "done_tasks": release.done_tasks,
            "total_tasks": release.total_tasks,
            "progress_percent": percent,
            "route": route,
        })
    return {"items": items, "total": total}


# ---------------------------------------------------------------------------
# Gesamtantwort
# ---------------------------------------------------------------------------

def _safe(name: str, builder: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    try:
        card = builder()
    except Exception:  # eine kaputte Karte darf das Dashboard nie lahmlegen
        logger.exception("Dashboard-Karte %s fehlgeschlagen", name)
        return {"items": [], "total": 0, "error": "Diese Karte konnte nicht geladen werden."}
    card.setdefault("error", "")
    return card


def overview(project_id=None) -> Dict[str, Any]:
    return {
        "automation": _safe("automation", lambda: automation_card(project_id)),
        "ai_runs": _safe("ai_runs", lambda: ai_runs_card(project_id)),
        "queue": _safe("queue", lambda: queue_card(project_id)),
        "releases": _safe("releases", lambda: releases_card(project_id)),
        "card_limit": CARD_LIMIT,
        "generated_at": timezone.now(),
    }
