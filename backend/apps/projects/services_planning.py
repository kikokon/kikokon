"""Planungssitzung (TW-121): Auswahl der Tasks und Kontext für die KI.

Der Kontext nennt die ausgewählten Tasks, ihre verbundenen Tasks (Beziehungen „blockiert“,
„hängt zusammen mit“, „dupliziert“), die bestehenden Releases mit Ziel und Zieltermin (fix/weich)
und die Stages. Die Sitzung legt nichts an; das geschieht erst mit der Bestätigung durch den PO.
"""
from typing import Any, Dict, Iterable, List, Optional

from django.db.models import F, Q
from django.utils import timezone

from apps.tasks.models import Task, TaskLink

from .models import Project, ProjectRelease, ProjectStage
from .models_planning import ReleasePlanningSession

SELECTABLE_STATUSES = ("TODO", "REFINEMENT")
MAX_TASKS = 200
DESCRIPTION_CHARS = 600
LINK_LABELS = {
    ("BLOCKS", "out"): "blockiert",
    ("BLOCKS", "in"): "wartet auf",
    ("RELATES_TO", "out"): "hängt zusammen mit",
    ("RELATES_TO", "in"): "hängt zusammen mit",
    ("DUPLICATES", "out"): "dupliziert",
    ("DUPLICATES", "in"): "wird dupliziert von",
}


class PlanningError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def create_session(
    project: Project,
    *,
    statuses: Optional[Iterable[str]] = None,
    tql_query: str = "",
    task_ids: Optional[Iterable[Any]] = None,
    actor: str = "",
) -> ReleasePlanningSession:
    """Legt eine Sitzung an: entweder über Status (TODO/REFINEMENT) oder über eine TQL-Abfrage mit ihren Treffern."""
    tql_query = (tql_query or "").strip()
    wanted_ids = [str(i) for i in (task_ids or [])]
    if tql_query:
        if not wanted_ids:
            raise PlanningError("Die TQL-Abfrage hat keine Tasks ergeben.")
        if len(wanted_ids) > MAX_TASKS:
            raise PlanningError(f"Eine Sitzung fasst höchstens {MAX_TASKS} Tasks. Bitte die Abfrage eingrenzen.")
        found = {str(i) for i in Task.objects.filter(project=project, id__in=wanted_ids).values_list("id", flat=True)}
        missing = [i for i in wanted_ids if i not in found]
        if missing:
            raise PlanningError("Mindestens ein Task gehört nicht zu diesem Projekt.")
        mode, chosen_statuses, ids = "TQL", [], list(dict.fromkeys(wanted_ids))
    else:
        chosen_statuses = list(dict.fromkeys(SELECTABLE_STATUSES if statuses is None else statuses))
        invalid = [s for s in chosen_statuses if s not in SELECTABLE_STATUSES]
        if invalid or not chosen_statuses:
            raise PlanningError("Die Auswahl nach Status geht mit TODO und/oder REFINEMENT.")
        tasks = Task.objects.filter(project=project, status__in=chosen_statuses).order_by(
            F("plan_step").asc(nulls_last=True), "created_at"
        )
        ids = [str(i) for i in tasks.values_list("id", flat=True)[: MAX_TASKS + 1]]
        if len(ids) > MAX_TASKS:
            raise PlanningError(f"Eine Sitzung fasst höchstens {MAX_TASKS} Tasks. Bitte per TQL eingrenzen.")
        if not ids:
            raise PlanningError("In den gewählten Status gibt es keine Tasks.")
        mode = "STATUS"
    return ReleasePlanningSession.objects.create(
        project=project,
        selection_mode=mode,
        selection_statuses=chosen_statuses,
        tql_query=tql_query,
        task_ids=ids,
        created_by=actor,
        messages=[{
            "role": "SYSTEM", "author": actor, "at": timezone.now().isoformat(),
            "content": f"Planungssitzung angelegt mit {len(ids)} Task(s) "
                       + (f"aus der Abfrage „{tql_query}“." if mode == "TQL" else f"im Status {', '.join(chosen_statuses)}."),
        }],
    )


def cancel_session(session: ReleasePlanningSession, actor: str = "") -> ReleasePlanningSession:
    changed = ReleasePlanningSession.objects.filter(pk=session.pk, status="OPEN").update(
        status="CANCELLED", closed_at=timezone.now(), updated_at=timezone.now()
    )
    if not changed:
        raise PlanningError("Die Sitzung ist bereits abgeschlossen.", 409)
    session.refresh_from_db()
    session.messages = list(session.messages or []) + [{
        "role": "SYSTEM", "author": actor, "at": timezone.now().isoformat(),
        "content": f"Sitzung abgebrochen von {actor or 'unbekannt'}. Es wurde nichts angelegt.",
    }]
    session.save(update_fields=["messages", "updated_at"])
    return session


def _task_row(task: Task) -> Dict[str, Any]:
    return {
        "id": str(task.id),
        "task_key": task.task_key,
        "title": task.title,
        "status": task.status,
        "priority": task.priority,
        "category": task.category,
        "task_kind": task.task_kind,
        "story_points": task.story_points,
        "application": task.application.name if task.application_id else "",
        "thread_key": task.thread.thread_key if task.thread_id else "",
        "thread_title": task.thread.title if task.thread_id else "",
        "release_version": task.release.version if task.release_id else "",
        "plan_step": task.plan_step,
        "description": (task.description or "").strip()[:DESCRIPTION_CHARS],
    }


def build_context(session: ReleasePlanningSession) -> Dict[str, Any]:
    """Kontext für die KI: ausgewählte Tasks mit Beziehungen, verbundene Tasks, bestehende Releases, Stages."""
    project = session.project
    selected = list(
        Task.objects.filter(project=project, id__in=session.task_ids or [])
        .select_related("application", "thread", "release")
        .order_by(F("plan_step").asc(nulls_last=True), "created_at")
    )
    selected_ids = {t.id for t in selected}
    links = list(
        TaskLink.objects.filter(Q(source_task_id__in=selected_ids) | Q(target_task_id__in=selected_ids))
        .select_related("source_task__release", "target_task__release")
        .order_by("created_at")
    )
    relations: Dict[Any, List[Dict[str, Any]]] = {t.id: [] for t in selected}
    connected: Dict[Any, Task] = {}
    for link in links:
        for own, other, direction in ((link.source_task, link.target_task, "out"), (link.target_task, link.source_task, "in")):
            if own.id not in selected_ids:
                continue
            relations[own.id].append({
                "link_type": link.link_type,
                "direction": direction,
                "label": LINK_LABELS[(link.link_type, direction)],
                "task_id": str(other.id),
                "task_key": other.task_key,
                "title": other.title,
                "status": other.status,
                "in_selection": other.id in selected_ids,
            })
            if other.id not in selected_ids:
                connected[other.id] = other

    rows = []
    for task in selected:
        row = _task_row(task)
        row["links"] = relations[task.id]
        rows.append(row)

    releases = (
        ProjectRelease.objects.filter(project=project)
        .order_by(F("order").asc(nulls_last=True), F("target_date").asc(nulls_last=True), "created_at")
    )
    release_rows = [
        {
            "id": str(r.id),
            "version": r.version,
            "title": r.title,
            "status": r.status,
            "release_kind": r.release_kind,
            "order": r.order,
            "goal": r.goal,
            "target_date": r.target_date.isoformat() if r.target_date else None,
            "target_date_kind": r.target_date_kind,
            "constraints": r.constraints,
            "target_branch": r.target_branch or "main",
            "task_count": r.tasks.count(),
        }
        for r in releases
    ]
    stage_rows = [
        {
            "id": str(s.id), "name": s.name, "role": s.role, "stage_type": s.stage_type,
            "current_release_version": s.current_release_version or "",
        }
        for s in ProjectStage.objects.filter(project=project).order_by("order", "name")
    ]
    connected_rows = [
        {
            "id": str(t.id), "task_key": t.task_key, "title": t.title, "status": t.status,
            "release_version": t.release.version if t.release_id else "",
        }
        for t in connected.values()
    ]
    return {
        "project": {"id": str(project.id), "name": project.name},
        "tasks": rows,
        "connected_tasks": connected_rows,
        "releases": release_rows,
        "stages": stage_rows,
        "missing_task_count": len(session.task_ids or []) - len(selected),
    }


def context_text(context: Dict[str, Any]) -> str:
    """Derselbe Kontext als Text für den Prompt."""
    lines = [f"Projekt: {context['project']['name']}", "", f"Ausgewählte Tasks ({len(context['tasks'])}):"]
    for t in context["tasks"]:
        extras = [t["status"], t["priority"], t["category"]]
        if t["application"]:
            extras.append(f"Anwendung {t['application']}")
        if t["thread_key"]:
            extras.append(f"Thread {t['thread_key']}")
        if t["release_version"]:
            extras.append(f"bereits in Release {t['release_version']}")
        lines.append(f"- {t['task_key'] or t['id']} {t['title']} [{', '.join(extras)}]")
        if t["description"]:
            lines.append(f"  {t['description'].splitlines()[0][:240]}")
        for link in t["links"]:
            where = "" if link["in_selection"] else " (nicht in der Auswahl)"
            lines.append(f"  · {link['label']} {link['task_key'] or link['title']} [{link['status']}]{where}")
    if context["connected_tasks"]:
        lines += ["", "Verbundene Tasks außerhalb der Auswahl:"]
        for t in context["connected_tasks"]:
            rel = f", Release {t['release_version']}" if t["release_version"] else ""
            lines.append(f"- {t['task_key'] or t['id']} {t['title']} [{t['status']}{rel}]")
    lines += ["", "Bestehende Releases:"]
    if not context["releases"]:
        lines.append("- keine")
    for r in context["releases"]:
        date = "ohne Zieltermin"
        if r["target_date"]:
            date = f"Zieltermin {r['target_date']} ({'fix' if r['target_date_kind'] == 'FIXED' else 'weich'})"
        order = f"Reihenfolge {r['order']}, " if r["order"] is not None else ""
        lines.append(f"- {r['version']} „{r['title']}“ [{r['status']}, {order}{date}, {r['task_count']} Tasks, Zielbranch {r['target_branch']}]")
        if r["goal"]:
            lines.append(f"  Ziel: {r['goal']}")
        if r["constraints"]:
            lines.append(f"  Rahmenbedingungen: {r['constraints'][:300]}")
    lines += ["", "Stages:"]
    if not context["stages"]:
        lines.append("- keine")
    for s in context["stages"]:
        current = f", aktuell {s['current_release_version']}" if s["current_release_version"] else ""
        lines.append(f"- {s['name']} ({'Prod' if s['role'] == 'PROD' else 'Test'}{current})")
    return "\n".join(lines)


def _job(session: ReleasePlanningSession) -> Dict[str, Any]:
    from .services_planning_ai import job_view

    return job_view(session)


def serialize(session: ReleasePlanningSession, with_context: bool = False) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "id": session.id,
        "project_id": session.project_id,
        "status": session.status,
        "selection_mode": session.selection_mode,
        "selection_statuses": list(session.selection_statuses or []),
        "tql_query": session.tql_query,
        "task_ids": [str(i) for i in (session.task_ids or [])],
        "task_count": len(session.task_ids or []),
        "messages": list(session.messages or []),
        "proposal": session.proposal or {},
        "job": _job(session),
        "created_by": session.created_by,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "closed_at": session.closed_at,
        "context": None,
    }
    if with_context:
        data["context"] = build_context(session)
    return data
