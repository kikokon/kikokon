"""TW-108: Whiteboard – eine Person zeichnet, gespeichert wird ausdrücklich und mit Versionsprüfung."""
import json
from datetime import datetime
from typing import List, Optional
from uuid import UUID

from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, File, Form, Router, Schema, UploadedFile
from ninja.errors import HttpError

from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.system_settings.models import SystemSettings

from .models import Whiteboard
from config.auth import ROLES_ALL_WRITE, allow_roles
from config.actor import actor_name

router = Router(tags=["Whiteboard"])

# Nur diese Teile einer Szene werden gespeichert; alles andere, was ein Client mitschickt, fällt weg.
SCENE_KEYS = ("elements", "appState", "files")
# Von der Ansicht bleibt nur, was beim Wiederöffnen gebraucht wird (kein Auswahl- oder Werkzeugzustand).
APP_STATE_KEYS = ("viewBackgroundColor", "gridSize", "gridStep", "gridModeEnabled", "scrollX", "scrollY", "zoom")


class WhiteboardIn(Schema):
    project_id: UUID
    title: str = Field(..., min_length=1, max_length=200)
    release_id: Optional[UUID] = None
    thread_id: Optional[UUID] = None


class WhiteboardUpdateIn(Schema):
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    release_id: Optional[UUID] = None
    thread_id: Optional[UUID] = None
    clear_release: bool = False
    clear_thread: bool = False


class WhiteboardOut(Schema):
    id: UUID
    project_id: UUID
    release_id: Optional[UUID] = None
    release_version: Optional[str] = None
    thread_id: Optional[UUID] = None
    thread_title: Optional[str] = None
    title: str
    version: int
    size_bytes: int
    element_count: int
    created_by: str
    updated_by: str
    created_at: datetime
    updated_at: datetime


class WhiteboardSceneOut(Schema):
    id: UUID
    version: int
    scene: dict


def _out(board: Whiteboard) -> dict:
    return {
        "id": board.id,
        "project_id": board.project_id,
        "release_id": board.release_id,
        "release_version": board.release.version if board.release_id else None,
        "thread_id": board.thread_id,
        "thread_title": board.thread.title if board.thread_id else None,
        "title": board.title,
        "version": board.version,
        "size_bytes": board.size_bytes,
        "element_count": board.element_count,
        "created_by": board.created_by,
        "updated_by": board.updated_by,
        "created_at": board.created_at,
        "updated_at": board.updated_at,
    }


def _meta():
    return Whiteboard.objects.defer("scene").select_related("release", "thread")


def _board(board_id: UUID) -> Whiteboard:
    return get_object_or_404(_meta(), id=board_id)


def _release_of(project_id, release_id) -> Optional[ProjectRelease]:
    if not release_id:
        return None
    release = ProjectRelease.objects.filter(id=release_id, project_id=project_id).first()
    if not release:
        raise HttpError(400, "Das Release gehört nicht zu diesem Projekt.")
    return release


def _thread_of(project_id, thread_id) -> Optional[ProjectThread]:
    if not thread_id:
        return None
    thread = ProjectThread.objects.filter(id=thread_id, project_id=project_id).first()
    if not thread:
        raise HttpError(400, "Der Feature-Thread gehört nicht zu diesem Projekt.")
    return thread


def max_scene_bytes() -> int:
    return int(SystemSettings.get_solo().whiteboard_max_mb) * 1024 * 1024


def clean_scene(raw: bytes) -> dict:
    """Prüft die hochgeladene Szene und gibt nur die bekannten Teile zurück."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise HttpError(400, "Die Zeichnung ist kein gültiges JSON.")
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        raise HttpError(400, "Die Zeichnung hat nicht das erwartete Format (Liste „elements“ fehlt).")
    if not all(isinstance(el, dict) and isinstance(el.get("id"), str) for el in data["elements"]):
        raise HttpError(400, "Die Zeichnung enthält ein Element ohne Kennung.")
    app_state = data.get("appState") if isinstance(data.get("appState"), dict) else {}
    files = data.get("files") if isinstance(data.get("files"), dict) else {}
    return {
        "elements": data["elements"],
        "appState": {key: app_state[key] for key in APP_STATE_KEYS if key in app_state},
        "files": files,
    }


@router.get("", response=List[WhiteboardOut])
def list_whiteboards(
    request,
    project_id: Optional[UUID] = None,
    release_id: Optional[UUID] = None,
    thread_id: Optional[UUID] = None,
):
    boards = _meta()
    if project_id:
        boards = boards.filter(project_id=project_id)
    if release_id:
        boards = boards.filter(release_id=release_id)
    if thread_id:
        boards = boards.filter(thread_id=thread_id)
    return [_out(board) for board in boards[:500]]


@router.post("", response={201: WhiteboardOut})
@allow_roles(ROLES_ALL_WRITE)
def create_whiteboard(request, payload: WhiteboardIn):
    project = get_object_or_404(Project, id=payload.project_id)
    title = payload.title.strip()
    if not title:
        raise HttpError(400, "Bitte einen Titel angeben.")
    board = Whiteboard.objects.create(
        project=project,
        release=_release_of(project.id, payload.release_id),
        thread=_thread_of(project.id, payload.thread_id),
        title=title,
        created_by=actor_name(request),
        updated_by=actor_name(request),
    )
    return 201, _out(_board(board.id))


@router.get("/{board_id}", response=WhiteboardOut)
def get_whiteboard(request, board_id: UUID):
    return _out(_board(board_id))


@router.patch("/{board_id}", response=WhiteboardOut)
@allow_roles(ROLES_ALL_WRITE)
def update_whiteboard(request, board_id: UUID, payload: WhiteboardUpdateIn):
    board = _board(board_id)
    fields = ["updated_by", "updated_at"]
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HttpError(400, "Bitte einen Titel angeben.")
        board.title = title
        fields.append("title")
    if payload.clear_release or payload.release_id:
        board.release = None if payload.clear_release else _release_of(board.project_id, payload.release_id)
        fields.append("release")
    if payload.clear_thread or payload.thread_id:
        board.thread = None if payload.clear_thread else _thread_of(board.project_id, payload.thread_id)
        fields.append("thread")
    board.updated_by = actor_name(request)
    board.save(update_fields=fields)
    return _out(_board(board_id))


@router.delete("/{board_id}")
@allow_roles(ROLES_ALL_WRITE)
def delete_whiteboard(request, board_id: UUID):
    _board(board_id).delete()
    return {"success": True}


@router.get("/{board_id}/scene", response=WhiteboardSceneOut)
def get_whiteboard_scene(request, board_id: UUID):
    board = get_object_or_404(Whiteboard, id=board_id)
    try:
        scene = json.loads(board.scene) if board.scene else {}
    except ValueError:
        scene = {}
    if not isinstance(scene, dict):
        scene = {}
    return {"id": board.id, "version": board.version, "scene": {"elements": [], "appState": {}, "files": {}, **scene}}


@router.post("/{board_id}/scene", response={200: WhiteboardOut, 409: dict})
@allow_roles(ROLES_ALL_WRITE)
def save_whiteboard_scene(
    request,
    board_id: UUID,
    file: UploadedFile = File(...),
    expected_version: int = Form(...),
):
    """
    Speichert die Zeichnung. Sie kommt als Datei, weil große Zeichnungen (eingefügte Bilder) das
    Limit für gewöhnliche JSON-Anfragen sprengen. ``expected_version`` ist die Version, die der Client
    geladen hat: Hat inzwischen jemand anderes gespeichert, wird nichts überschrieben (409).
    """
    board = _board(board_id)
    limit = max_scene_bytes()
    if file.size is not None and file.size > limit:
        raise HttpError(413, f"Die Zeichnung ist größer als {limit // (1024 * 1024)} MB (Einstellungen → Whiteboard).")
    raw = file.read(limit + 1)
    if len(raw) > limit:
        raise HttpError(413, f"Die Zeichnung ist größer als {limit // (1024 * 1024)} MB (Einstellungen → Whiteboard).")
    scene = clean_scene(raw)
    text = json.dumps(scene, ensure_ascii=False, separators=(",", ":"))
    visible = sum(1 for el in scene["elements"] if not el.get("isDeleted"))
    # Vergleichen und Schreiben in einer Anweisung: zwei gleichzeitige Speicherungen können sich nicht überholen.
    written = Whiteboard.objects.filter(id=board.id, version=expected_version).update(
        scene=text,
        version=expected_version + 1,
        size_bytes=len(text.encode("utf-8")),
        element_count=visible,
        updated_by=actor_name(request),
        updated_at=timezone.now(),
    )
    current = _board(board_id)
    if not written:
        return 409, {
            "detail": (
                f"Dieses Whiteboard wurde inzwischen von {current.updated_by or 'jemand anderem'} gespeichert. "
                "Ihr Stand wurde nicht gespeichert."
            ),
            "code": "whiteboard_conflict",
            "version": current.version,
            "updated_by": current.updated_by,
        }
    return 200, _out(current)
