"""Mehrstufiges Brainstorming für Tasks als gespeicherte Sitzungen (TW-96).

Vorbild sind die Konzept-Threads: Der Verlauf liegt auf dem Server, jede KI-Runde läuft im
Hintergrund, die Oberfläche fragt den Stand ab. Eine Runde ohne Lebenszeichen gilt nach einer
Frist als fehlgeschlagen. Jede Runde steht über den Worker-Aufruf in der Prompt-Historie.
"""
import logging
import threading
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional
from uuid import UUID

from django.db import close_old_connections, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.ai_assistant import maintenance
from apps.ai_assistant.models import BrainstormSession
from config.auth import ROLES_ALL_WRITE, allow_roles
from config.actor import actor_name

logger = logging.getLogger(__name__)
router = Router()

MAX_SESSIONS_LISTED = 100
MAX_TEXT_CHARS = 20000
MAX_DOCS = 5
MAX_DOC_CHARS = 60000
# So viele Zeichen des Verlaufs gehen höchstens in den Prompt (die jüngsten Runden zuerst)
MAX_HISTORY_CHARS = 60000
STALE_GRACE = timedelta(minutes=3)
FORMAT_HINT = (
    "Ausgabeformat: Strukturiertes Brainstorming & Konzept in Markdown "
    "(Ziel, User Stories / Anforderungen, Architektur-Optionen, Akzeptanzkriterien)."
)


class BrainstormDocIn(Schema):
    name: str = Field(..., max_length=200)
    content: str = Field(..., max_length=MAX_DOC_CHARS)


class BrainstormSeedIn(Schema):
    """Eine fertige Runde als Start, z. B. ein Eintrag aus der Prompt-Historie."""

    user_text: str = Field(..., max_length=200000)
    assistant_text: str = Field(..., max_length=400000)
    model: str = Field("", max_length=200)
    duration_ms: int = Field(0, ge=0)


class BrainstormCreateIn(Schema):
    title: str = Field("", max_length=200)
    project_id: Optional[UUID] = None
    thread_id: Optional[UUID] = None
    seed: Optional[BrainstormSeedIn] = None


class BrainstormUpdateIn(Schema):
    title: Optional[str] = Field(None, max_length=200)
    project_id: Optional[UUID] = None
    thread_id: Optional[UUID] = None
    is_archived: Optional[bool] = None


class BrainstormTurnIn(Schema):
    text: str = Field("", max_length=MAX_TEXT_CHARS)
    cli: str = Field("default", max_length=64)
    use_repo_context: bool = False
    docs: List[BrainstormDocIn] = Field(default_factory=list, max_length=MAX_DOCS)
    image_names: List[str] = Field(default_factory=list, max_length=10)


def timeout_seconds() -> int:
    try:
        from apps.system_settings.models import SystemSettings

        return max(2, min(int(SystemSettings.get_solo().brainstorm_timeout_minutes or 10), 60)) * 60
    except Exception:
        return 600


def run_in_background(fn, *args) -> None:
    """Startet fn nach dem Commit in einem Daemon-Thread mit eigener DB-Verbindung (in Tests gepatcht)."""

    def _wrapped():
        try:
            fn(*args)
        except Exception:
            logger.exception("Brainstorming-Runde abgebrochen")
        finally:
            close_old_connections()

    transaction.on_commit(lambda: threading.Thread(target=_wrapped, daemon=True).start())


def _reconcile(session: BrainstormSession) -> BrainstormSession:
    """Eine Runde ohne Abschluss (Neustart, verlorener Lauf) gilt nach der Frist als fehlgeschlagen."""
    if session.state != "RUNNING":
        return session
    started = session.run_started_at or session.updated_at
    if started and timezone.now() - started > timedelta(seconds=timeout_seconds()) + STALE_GRACE:
        BrainstormSession.objects.filter(pk=session.pk, state="RUNNING", run_token=session.run_token).update(
            state="FAILED",
            error="Die KI-Runde wurde nicht abgeschlossen (Neustart oder Zeitüberschreitung). Bitte erneut senden.",
            run_token="",
        )
        session.refresh_from_db()
    return session


def _rounds(session: BrainstormSession) -> int:
    return sum(1 for m in session.messages or [] if m.get("role") == "user")


def _summary(session: BrainstormSession) -> Dict[str, Any]:
    return {
        "id": str(session.id),
        "title": session.title or "Neue Sitzung",
        "state": session.state,
        "rounds": _rounds(session),
        "project_id": str(session.project_id) if session.project_id else None,
        "thread_id": str(session.thread_id) if session.thread_id else None,
        "is_archived": session.is_archived,
        "created_by": session.created_by,
        "updated_at": session.updated_at.isoformat(),
        "created_at": session.created_at.isoformat(),
    }


def _detail(session: BrainstormSession) -> Dict[str, Any]:
    return {
        **_summary(session),
        "messages": list(session.messages or []),
        "error": session.error,
        "last_cli": session.last_cli,
        "run_started_at": session.run_started_at.isoformat() if session.run_started_at else None,
        "timeout_seconds": timeout_seconds(),
    }


def _session(session_id: UUID) -> BrainstormSession:
    return _reconcile(get_object_or_404(BrainstormSession.objects.select_related("project", "thread"), id=session_id))


def build_prompt(
    session: BrainstormSession, text: str, docs: List[Dict[str, str]], image_names: List[str],
    earlier: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Der Auftrag einer Runde: Projekt-Kontext, bisheriger Verlauf (gekürzt), Anhänge, neue Eingabe."""
    context = []
    project = session.project
    if project is not None:
        context.append(f"Projekt: {project.name}")
        if project.description:
            context.append(f"Projektbeschreibung: {project.description}")
        if project.target_objective:
            context.append(f"Projekt-Ziel: {project.target_objective}")
        if project.architectural_rules:
            context.append(f"Architektur-Regeln: {project.architectural_rules}")
    thread = session.thread
    if thread is not None:
        context.append(f"Feature-Thread / Epic: {thread.title}")
        if thread.objective:
            context.append(f"Thread-Ziel: {thread.objective}")

    history_parts: List[str] = []
    used = 0
    earlier = list(session.messages or []) if earlier is None else list(earlier)
    round_no = sum(1 for m in earlier if m.get("role") == "user")
    for message in reversed(earlier):
        is_user = message.get("role") == "user"
        label = f"[Runde {round_no} - Nutzer]" if is_user else "[KI-Entwurf]"
        if is_user:
            round_no -= 1
        block = f"{label}\n{message.get('text', '')}"
        if used + len(block) > MAX_HISTORY_CHARS:
            history_parts.append("[… ältere Runden gekürzt]")
            break
        history_parts.append(block)
        used += len(block)
    history = "\n\n".join(reversed(history_parts))

    docs_block = "\n\n".join(
        f"--- Angehängtes Dokument: {d['name']} ({len(d['content'])} Zeichen) ---\n{d['content']}" for d in docs
    )
    images_note = f"[Angehängter Screenshot/Bild: {', '.join(image_names)}]" if image_names else ""
    parts = [
        "Projekt-Kontext:\n" + "\n".join(context) if context else "",
        FORMAT_HINT,
        f"Bisheriger Brainstorming-Verlauf:\n{history}" if history else "",
        docs_block,
        images_note,
        f"Neue Rückfrage / Verfeinerung:\n{text}" if history else f"Anweisung:\n{text}",
    ]
    return "\n\n".join(p for p in parts if p)


def _first_heading(text: str) -> str:
    for line in (text or "").splitlines():
        clean = line.lstrip("#").strip()
        if len(clean) > 3:
            return clean[:120]
    return ""


def _execute_turn(session_id, token: str, prompt: str, cli: str, cwd: Optional[str], project, thread) -> None:
    from apps.ai_assistant.worker_service import WorkerService

    try:
        result = WorkerService().execute_cli(
            cli=cli, prompt=prompt, timeout_sec=timeout_seconds(), auto_wake=True, purpose="CUSTOM", cwd=cwd,
            project=project, thread=thread,
        )
    except Exception as exc:  # jeder Fehler muss im Stand landen, sonst hängt die Oberfläche
        logger.exception("Brainstorming-Runde %s fehlgeschlagen", session_id)
        result = {"success": False, "error": f"Unerwarteter Fehler: {exc.__class__.__name__}"}
    with transaction.atomic():
        session = BrainstormSession.objects.select_for_update().filter(pk=session_id).first()
        if session is None or session.state != "RUNNING" or session.run_token != token:
            return  # inzwischen abgebrochen, als verwaist beendet oder gelöscht
        if result.get("success") and (result.get("output") or "").strip():
            output = result["output"]
            session.messages = [*(session.messages or []), {
                "role": "assistant", "text": output, "model": result.get("model") or "",
                "duration_ms": int(result.get("duration_ms") or 0), "at": timezone.now().isoformat(),
            }]
            if not session.title:
                session.title = _first_heading(output)[:200]
            session.state, session.error = "IDLE", ""
        else:
            session.state = "FAILED"
            session.error = str(result.get("error") or result.get("output") or "Die KI hat keine Antwort geliefert.")[:2000]
        session.run_token = ""
        session.save(update_fields=["messages", "title", "state", "error", "run_token", "updated_at"])


def _start_turn(session_id: UUID, text: str, cli: str, use_repo_context: bool, docs, image_names, append_user: bool) -> BrainstormSession:
    from apps.ai_assistant.worker_service import WorkerService

    maintenance.require_off()
    with transaction.atomic():
        session = get_object_or_404(
            BrainstormSession.objects.select_for_update().select_related("project", "thread"), id=session_id
        )
        _reconcile(session)
        if session.state == "RUNNING":
            raise HttpError(409, "In dieser Sitzung läuft bereits eine KI-Runde. Bitte warten, bis sie fertig ist.")
        if session.is_archived:
            raise HttpError(409, "Diese Sitzung ist archiviert.")
        project = session.project
        if (project is not None and project.is_paused) or (session.thread is not None and session.thread.is_paused):
            raise HttpError(423, "Projekt oder Thread ist pausiert (Not-Aus). Keine KI-Verarbeitung.")
        _profile, _adapter, error = WorkerService().resolve_cli_profile(cli, "CUSTOM")
        if error:
            raise HttpError(400, error)
        history = list(session.messages or [])
        if not append_user and history and history[-1].get("role") == "user":
            history = history[:-1]  # Wiederholung: die letzte Eingabe ist die neue, nicht Teil des Verlaufs
        prompt = build_prompt(session, text, docs, image_names, earlier=history)
        if append_user:
            session.messages = [*(session.messages or []), {
                "role": "user", "text": text, "doc_names": [d["name"] for d in docs],
                "image_names": list(image_names), "at": timezone.now().isoformat(),
            }]
        token = uuid.uuid4().hex
        session.state, session.error, session.run_token = "RUNNING", "", token
        session.run_started_at = timezone.now()
        session.last_cli = cli
        session.save(update_fields=["messages", "state", "error", "run_token", "run_started_at", "last_cli", "updated_at"])
        cwd = ((project.repo_path or "").strip() or None) if (use_repo_context and project is not None) else None
        run_in_background(_execute_turn, session.id, token, prompt, cli, cwd, project, session.thread)
    return session


@router.get("/sessions", response=List[Dict[str, Any]])
def list_sessions(request, project_id: Optional[UUID] = None, include_archived: bool = False):
    """Brainstorming-Sitzungen, zuletzt bearbeitete zuerst."""
    qs = BrainstormSession.objects.all()
    if project_id:
        qs = qs.filter(project_id=project_id)
    if not include_archived:
        qs = qs.filter(is_archived=False)
    return [_summary(_reconcile(s)) for s in qs[:MAX_SESSIONS_LISTED]]


@router.post("/sessions", response={201: Dict[str, Any]})
@allow_roles(ROLES_ALL_WRITE)
def create_session(request, payload: BrainstormCreateIn):
    from apps.projects.models import Project, ProjectThread

    project = get_object_or_404(Project, id=payload.project_id) if payload.project_id else None
    thread = get_object_or_404(ProjectThread, id=payload.thread_id) if payload.thread_id else None
    messages: List[Dict[str, Any]] = []
    title = payload.title.strip()
    if payload.seed is not None:
        now = timezone.now().isoformat()
        messages = [
            {"role": "user", "text": payload.seed.user_text, "doc_names": [], "image_names": [], "at": now},
            {"role": "assistant", "text": payload.seed.assistant_text, "model": payload.seed.model,
             "duration_ms": payload.seed.duration_ms, "at": now},
        ]
        title = title or _first_heading(payload.seed.assistant_text)[:200]
    session = BrainstormSession.objects.create(
        title=title, project=project, thread=thread, created_by=actor_name(request), messages=messages
    )
    return 201, _detail(session)


@router.get("/sessions/{session_id}", response=Dict[str, Any])
def get_session(request, session_id: UUID):
    return _detail(_session(session_id))


@router.put("/sessions/{session_id}", response=Dict[str, Any])
@allow_roles(ROLES_ALL_WRITE)
def update_session(request, session_id: UUID, payload: BrainstormUpdateIn):
    from apps.projects.models import Project, ProjectThread

    session = _session(session_id)
    data = payload.dict(exclude_unset=True)
    if "title" in data and data["title"] is not None:
        session.title = data["title"].strip()
    if "project_id" in data:
        session.project = get_object_or_404(Project, id=data["project_id"]) if data["project_id"] else None
    if "thread_id" in data:
        session.thread = get_object_or_404(ProjectThread, id=data["thread_id"]) if data["thread_id"] else None
    if data.get("is_archived") is not None:
        if data["is_archived"] and session.state == "RUNNING":
            raise HttpError(409, "Eine Sitzung mit laufender KI-Runde lässt sich nicht archivieren.")
        session.is_archived = data["is_archived"]
    session.save()
    return _detail(session)


@router.delete("/sessions/{session_id}", response=Dict[str, Any])
@allow_roles(ROLES_ALL_WRITE)
def delete_session(request, session_id: UUID):
    session = _session(session_id)
    if session.state == "RUNNING":
        raise HttpError(409, "Eine Sitzung mit laufender KI-Runde lässt sich nicht löschen.")
    session.delete()
    return {"success": True}


@router.post("/sessions/{session_id}/turns", response={202: Dict[str, Any]})
@allow_roles(ROLES_ALL_WRITE)
def post_turn(request, session_id: UUID, payload: BrainstormTurnIn):
    """Neue Eingabe an die KI. Die Antwort kommt im Hintergrund; der Stand der Sitzung zeigt sie."""
    docs = [{"name": d.name.strip() or "Dokument", "content": d.content} for d in payload.docs]
    images = [n.strip()[:200] for n in payload.image_names if n.strip()]
    text = payload.text.strip()
    if not text:
        if docs:
            text = "Bitte analysiere das angehängte Dokument und erstelle ein strukturiertes Konzept."
        elif images:
            text = "Bitte analysiere den angehängten Screenshot."
        else:
            raise HttpError(400, "Bitte eine Anweisung eingeben oder ein Dokument anhängen.")
    session = _start_turn(session_id, text, payload.cli, payload.use_repo_context, docs, images, append_user=True)
    return 202, _detail(session)


@router.post("/sessions/{session_id}/retry", response={202: Dict[str, Any]})
@allow_roles(ROLES_ALL_WRITE)
def retry_turn(request, session_id: UUID, cli: str = "default", use_repo_context: bool = False):
    """Wiederholt die letzte Eingabe nach einer fehlgeschlagenen Runde (ohne sie doppelt in den Verlauf zu schreiben)."""
    session = _session(session_id)
    messages = list(session.messages or [])
    if session.state != "FAILED" or not messages or messages[-1].get("role") != "user":
        raise HttpError(409, "Es gibt keine fehlgeschlagene Runde zum Wiederholen.")
    last = messages[-1]
    return 202, _detail(_start_turn(
        session_id, str(last.get("text") or ""), cli or session.last_cli or "default", use_repo_context,
        [], list(last.get("image_names") or []), append_user=False,
    ))


@router.post("/sessions/{session_id}/cancel", response=Dict[str, Any])
@allow_roles(ROLES_ALL_WRITE)
def cancel_turn(request, session_id: UUID):
    """Gibt eine Sitzung mit laufender Runde wieder frei. Ein schon gestarteter KI-Lauf arbeitet zu Ende, sein Ergebnis wird verworfen."""
    session = _session(session_id)
    if session.state == "RUNNING":
        BrainstormSession.objects.filter(pk=session.pk, state="RUNNING").update(
            state="FAILED", error="Die KI-Runde wurde abgebrochen.", run_token=""
        )
        session.refresh_from_db()
    return _detail(session)
