"""TW-479: Endpunkte der öffentlichen Roadmap (Freigabe, öffentliche Texte, KI-Vorschlag, Vorschau)."""
from typing import Literal
from uuid import UUID

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.tasks.models import Task
from config.auth import ROLES_PO_ADMIN, allow_roles, require_roles
from config.actor import actor_name

from . import roadmap, roadmap_draft
from .models import Application, Project, ProjectRelease

roadmap_router = Router(tags=["Öffentliche Roadmap"])

PO_ROLES = {"PRODUCT_OWNER", "ADMIN"}
PO_REQUIRED = "Die öffentliche Roadmap pflegen nur PRODUCT_OWNER oder ADMIN."
Kind = Literal["task", "release"]


class PublicFieldsIn(Schema):
    is_public: bool = False
    public_title: str = ""
    public_summary: str = ""


class ApplicationRoadmapIn(Schema):
    public_roadmap: bool


class RoadmapDraftIn(Schema):
    project_id: UUID


def _object(kind: str, object_id: UUID):
    if kind == "task":
        return get_object_or_404(Task.objects.select_related("project", "application", "release__application"), pk=object_id)
    return get_object_or_404(ProjectRelease.objects.select_related("project", "application"), pk=object_id)


def _guard(call):
    try:
        return call()
    except roadmap.RoadmapError as exc:
        raise HttpError(exc.status, str(exc)) from exc


@roadmap_router.get("/preview", response=dict)
@allow_roles(ROLES_PO_ADMIN, message=PO_REQUIRED)
def preview_roadmap(request):
    """Vorschau der ROADMAP.md mit allen Filter-Treffern (schreibt nichts)."""
    require_roles(request, PO_ROLES, PO_REQUIRED)
    return roadmap.build_roadmap().as_dict()


@roadmap_router.get("/markdown")
@allow_roles(ROLES_PO_ADMIN, message=PO_REQUIRED)
def download_roadmap(request):
    """ROADMAP.md zum Herunterladen; bei einem Filter-Treffer HTTP 409 mit der Stelle."""
    require_roles(request, PO_ROLES, PO_REQUIRED)
    markdown = _guard(roadmap.render_roadmap)
    response = HttpResponse(markdown, content_type="text/markdown; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="ROADMAP.md"'
    return response


@roadmap_router.get("/draft", response=dict)
@allow_roles(ROLES_PO_ADMIN, message=PO_REQUIRED)
def preview_roadmap_draft(request, project_id: UUID):
    """TW-510: Entwurf für docs/roadmap.md und docs/roadmap.de.md mit Filter-Treffern (schreibt nichts)."""
    require_roles(request, PO_ROLES, PO_REQUIRED)
    project = get_object_or_404(Project, pk=project_id)
    return roadmap_draft.build_draft(project).as_dict()


@roadmap_router.post("/draft/pull-request", response=dict)
@allow_roles(ROLES_PO_ADMIN, message=PO_REQUIRED)
def propose_roadmap_draft(request, payload: RoadmapDraftIn):
    """TW-510: Schlägt den Entwurf als Commit auf einem eigenen Zweig mit Pull-Request vor (gemergt wird von Hand)."""
    require_roles(request, PO_ROLES, PO_REQUIRED)
    project = get_object_or_404(Project, pk=payload.project_id)
    actor = actor_name(request)
    return _guard(lambda: roadmap_draft.propose_pull_request(project, actor=actor))


@roadmap_router.put("/applications/{application_id}", response=dict)
@allow_roles(ROLES_PO_ADMIN, message=PO_REQUIRED)
def set_application_roadmap(request, application_id: UUID, payload: ApplicationRoadmapIn):
    """Schaltet die öffentliche Roadmap für eine Anwendung ein oder aus."""
    require_roles(request, PO_ROLES, PO_REQUIRED)
    app = get_object_or_404(Application, pk=application_id)
    app.public_roadmap = payload.public_roadmap
    app.save(update_fields=["public_roadmap", "updated_at"])
    return {"id": str(app.id), "public_roadmap": app.public_roadmap}


@roadmap_router.get("/{kind}/{object_id}", response=dict)
@allow_roles(ROLES_PO_ADMIN, message=PO_REQUIRED)
def get_public_fields(request, kind: Kind, object_id: UUID):
    """Öffentliche Felder eines Tasks oder Releases samt Stand des KI-Vorschlags."""
    return roadmap.public_state(_object(kind, object_id))


@roadmap_router.put("/{kind}/{object_id}", response=dict)
@allow_roles(ROLES_PO_ADMIN, message=PO_REQUIRED)
def save_public_fields(request, kind: Kind, object_id: UUID, payload: PublicFieldsIn):
    """Speichert Titel und Kurzbeschreibung und gibt den Eintrag frei (nur PO/ADMIN)."""
    require_roles(request, PO_ROLES, PO_REQUIRED)
    obj = _object(kind, object_id)
    return _guard(lambda: roadmap.save_public_fields(obj, payload.is_public, payload.public_title, payload.public_summary))


@roadmap_router.post("/{kind}/{object_id}/suggestion", response={202: dict})
@allow_roles(ROLES_PO_ADMIN, message=PO_REQUIRED)
def start_public_suggestion(request, kind: Kind, object_id: UUID):
    """Lässt die KI einen neutralen öffentlichen Text vorschlagen (Hintergrundlauf, nichts wird übernommen)."""
    require_roles(request, PO_ROLES, PO_REQUIRED)
    obj = _object(kind, object_id)
    actor = actor_name(request)
    return 202, _guard(lambda: roadmap.start_suggestion(obj, actor))


@roadmap_router.delete("/{kind}/{object_id}/suggestion", response=dict)
@allow_roles(ROLES_PO_ADMIN, message=PO_REQUIRED)
def discard_public_suggestion(request, kind: Kind, object_id: UUID):
    """Verwirft den KI-Vorschlag."""
    require_roles(request, PO_ROLES, PO_REQUIRED)
    return roadmap.discard_suggestion(_object(kind, object_id))
