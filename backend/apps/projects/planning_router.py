"""API der Planungssitzung (TW-121): anlegen, laden, abbrechen. Angelegt werden Releases erst nach Bestätigung (TW-123)."""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.ai_assistant import maintenance
from . import services_planning as planning
from .models import Project
from .models_planning import ReleasePlanningSession
from config.auth import ROLES_PO_ARCH_ADMIN, allow_roles
from config.actor import actor_name

planning_router = Router(tags=["Planungssitzung"])


class PlanningSessionIn(Schema):
    statuses: Optional[List[str]] = None
    tql_query: str = Field("", max_length=2000)
    task_ids: Optional[List[UUID]] = None


class PlanningMessageIn(Schema):
    content: str = Field("", max_length=8000)


class PlanningProposalIn(Schema):
    proposal: Dict[str, Any]


class PlanningSessionOut(Schema):
    id: UUID
    project_id: UUID
    status: str
    selection_mode: str
    selection_statuses: List[str] = []
    tql_query: str = ""
    task_ids: List[str] = []
    task_count: int = 0
    messages: List[Dict[str, Any]] = []
    proposal: Dict[str, Any] = {}
    # Laufende KI-Runde: RUNNING, DONE oder FAILED (mit Fehlertext)
    job: Dict[str, Any] = {}
    created_by: str = ""
    created_at: datetime
    updated_at: datetime
    closed_at: Optional[datetime] = None
    context: Optional[Dict[str, Any]] = None


def _session(project_id: UUID, session_id: UUID) -> ReleasePlanningSession:
    return get_object_or_404(ReleasePlanningSession.objects.select_related("project"), id=session_id, project_id=project_id)


@planning_router.get("/{project_id}/planning-sessions", response=List[PlanningSessionOut])
def list_planning_sessions(request, project_id: UUID, status: Optional[str] = None):
    """Planungssitzungen des Projekts, neueste zuerst (ohne Kontext)."""
    get_object_or_404(Project, id=project_id)
    qs = ReleasePlanningSession.objects.filter(project_id=project_id)
    if status:
        qs = qs.filter(status=status.upper())
    return [planning.serialize(s) for s in qs[:30]]


@planning_router.post("/{project_id}/planning-sessions", response={201: PlanningSessionOut})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_planning_session(request, project_id: UUID, payload: PlanningSessionIn):
    """Legt eine Sitzung an: Auswahl nach Status (TODO/REFINEMENT) oder per TQL-Abfrage mit ihren Treffern."""
    project = get_object_or_404(Project, id=project_id)
    try:
        session = planning.create_session(
            project, statuses=payload.statuses, tql_query=payload.tql_query, task_ids=payload.task_ids,
            actor=actor_name(request),
        )
    except planning.PlanningError as exc:
        raise HttpError(exc.status, str(exc))
    return 201, planning.serialize(session, with_context=True)


@planning_router.get("/{project_id}/planning-sessions/{session_id}", response=PlanningSessionOut)
def get_planning_session(request, project_id: UUID, session_id: UUID):
    """Sitzung mit Verlauf, Vorschlag und dem Kontext für die KI."""
    return planning.serialize(_session(project_id, session_id), with_context=True)


@planning_router.post("/{project_id}/planning-sessions/{session_id}/cancel", response=PlanningSessionOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def cancel_planning_session(request, project_id: UUID, session_id: UUID):
    """Bricht eine offene Sitzung ab. Es wird nichts angelegt."""
    try:
        session = planning.cancel_session(_session(project_id, session_id), actor=actor_name(request))
    except planning.PlanningError as exc:
        raise HttpError(exc.status, str(exc))
    return planning.serialize(session, with_context=True)


def run_in_background(fn, *args) -> None:
    """Startet fn in einem Daemon-Thread mit eigener DB-Verbindung, erst nach dem Commit (in Tests gepatcht)."""
    import threading

    from django.db import close_old_connections, transaction

    def _wrapped():
        try:
            fn(*args)
        finally:
            close_old_connections()

    transaction.on_commit(lambda: threading.Thread(target=_wrapped, daemon=True).start())


@planning_router.post("/{project_id}/planning-sessions/{session_id}/messages", response={202: PlanningSessionOut})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def post_planning_message(request, project_id: UUID, session_id: UUID, payload: PlanningMessageIn):
    """Nachricht an die KI. Die Antwort (Rückfragen oder Vorschlag) kommt asynchron; `job` zeigt den Stand."""
    from . import services_planning_ai as planning_ai

    maintenance.require_off()
    actor = actor_name(request)
    try:
        session = planning_ai.start_turn(_session(project_id, session_id), payload.content, actor=actor)
    except planning.PlanningError as exc:
        raise HttpError(exc.status, str(exc))
    run_in_background(planning_ai.run_job, session.id, actor)
    return 202, planning.serialize(session)


@planning_router.put("/{project_id}/planning-sessions/{session_id}/proposal", response=PlanningSessionOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_planning_proposal(request, project_id: UUID, session_id: UUID, payload: PlanningProposalIn):
    """Der PO ändert den Vorschlag (Tasks verschieben, Felder ändern). Geprüft wie der Vorschlag der KI; angelegt wird nichts."""
    from . import services_planning_ai as planning_ai

    try:
        session = planning_ai.save_proposal(_session(project_id, session_id), payload.proposal, actor=actor_name(request))
    except planning.PlanningError as exc:
        raise HttpError(exc.status, str(exc))
    return planning.serialize(session, with_context=True)


@planning_router.post("/{project_id}/planning-sessions/{session_id}/confirm", response=PlanningSessionOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def confirm_planning_session(request, project_id: UUID, session_id: UUID):
    """Bestätigung durch den PO: legt alle Releases an und ordnet die Tasks zu – in einer Transaktion."""
    from . import services_planning_ai as planning_ai

    try:
        result = planning_ai.confirm_session(_session(project_id, session_id), actor=actor_name(request))
    except planning.PlanningError as exc:
        raise HttpError(exc.status, str(exc))
    return planning.serialize(result["session"], with_context=True)
