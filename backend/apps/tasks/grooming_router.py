"""Backlog-Grooming (TW-165): Sitzungen je Projekt, KI-Runden im Hintergrund, jeder Vorschlag einzeln entschieden."""
from typing import Any, Dict, List, Optional
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.ai_assistant import maintenance
from apps.tasks import grooming
from apps.tasks.models import BacklogGroomingSession
from config.auth import ROLES_PO_ARCH_ADMIN, allow_roles
from config.actor import actor_name

router = Router()


class GroomingSessionIn(Schema):
    project_id: UUID
    application_id: Optional[UUID] = None
    note: str = Field("", max_length=8000)


class GroomingMessageIn(Schema):
    content: str = Field("", max_length=8000)


def _session(session_id: UUID) -> BacklogGroomingSession:
    return get_object_or_404(BacklogGroomingSession.objects.select_related("project", "application"), id=session_id)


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


def _guard(call):
    try:
        return call()
    except grooming.GroomingError as exc:
        raise HttpError(exc.status, str(exc))


@router.get("/sessions", response=List[Dict[str, Any]])
def list_sessions(request, project_id: UUID):
    """Grooming-Sitzungen eines Projekts, neueste zuerst (ohne Verlauf)."""
    qs = BacklogGroomingSession.objects.filter(project_id=project_id)[:20]
    return [grooming.serialize(s, full=False) for s in qs]


@router.post("/sessions", response={202: Dict[str, Any]})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_session(request, payload: GroomingSessionIn):
    """Legt eine Sitzung über den offenen Backlog an und startet die erste KI-Runde im Hintergrund."""
    from apps.projects.models import Application, Project

    maintenance.require_off()
    project = get_object_or_404(Project, id=payload.project_id)
    application = get_object_or_404(Application, id=payload.application_id) if payload.application_id else None
    actor = actor_name(request)
    session = _guard(lambda: grooming.create_session(project, application, actor=actor))
    session = _guard(lambda: grooming.start_turn(session, payload.note, actor=actor))
    run_in_background(grooming.run_job, session.id)
    return 202, grooming.serialize(session)


@router.get("/sessions/{session_id}", response=Dict[str, Any])
def get_session(request, session_id: UUID):
    return grooming.serialize(_session(session_id))


@router.post("/sessions/{session_id}/messages", response={202: Dict[str, Any]})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def post_message(request, session_id: UUID, payload: GroomingMessageIn):
    """Hinweis an die KI oder Bitte um weitere Vorschläge. Die Antwort kommt im Hintergrund."""
    maintenance.require_off()
    session = _guard(lambda: grooming.start_turn(_session(session_id), payload.content, actor=actor_name(request)))
    run_in_background(grooming.run_job, session.id)
    return 202, grooming.serialize(session)


@router.post("/sessions/{session_id}/suggestions/{suggestion_id}/apply", response=Dict[str, Any])
@allow_roles(ROLES_PO_ARCH_ADMIN)
def apply_suggestion(request, session_id: UUID, suggestion_id: str):
    """Übernimmt genau einen Vorschlag. Geprüft wird gegen den aktuellen Stand der Tasks."""
    session = _session(session_id)
    try:
        session = grooming.decide(session, suggestion_id, accept=True, actor=actor_name(request))
    except grooming.GroomingError as exc:
        session.refresh_from_db()
        if exc.status == 409 and any(s.get("id") == suggestion_id and s.get("state") == "FAILED" for s in session.suggestions or []):
            # Der Grund steht am Vorschlag; die Oberfläche zeigt ihn dort
            return {**grooming.serialize(session), "error": str(exc)}
        raise HttpError(exc.status, str(exc))
    return grooming.serialize(session)


@router.post("/sessions/{session_id}/suggestions/{suggestion_id}/reject", response=Dict[str, Any])
@allow_roles(ROLES_PO_ARCH_ADMIN)
def reject_suggestion(request, session_id: UUID, suggestion_id: str):
    return grooming.serialize(_guard(lambda: grooming.decide(_session(session_id), suggestion_id, accept=False, actor=actor_name(request))))


@router.post("/sessions/{session_id}/close", response=Dict[str, Any])
@allow_roles(ROLES_PO_ARCH_ADMIN)
def close_session(request, session_id: UUID):
    """Schließt die Sitzung. Offene Vorschläge verfallen; nichts wird mehr geändert."""
    return grooming.serialize(grooming.close_session(_session(session_id), actor=actor_name(request)))
