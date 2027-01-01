"""API-Router für Entwurfsbilder aus dem Design Guide & Feedback-Pins (TW-313 / D1)."""
from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional
from uuid import UUID

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import File, Router, Schema, UploadedFile
from ninja.errors import HttpError
from pydantic import Field

from apps.projects.models_applications import Application, DesignGuide, ProjectApplication, task_application
from apps.tasks.models import Task
from config.auth import ROLES_ALL_WRITE, allow_roles

from .design_mockups import (
    MAX_PNG_BYTES,
    DesignMockupError,
    build_token_css,
    create_mockup_pin,
    png_info,
    png_to_grayscale,
    reconcile_design_mockup,
    render_mockup_via_worker,
    resolve_mockup_guide,
    start_mockup_generation,
)
from .models_mockup import DesignMockup, DesignMockupPin
from config.actor import actor_name

router = Router(tags=["Entwurfsbilder"])

TargetKindType = Literal["epaper", "display", "native_app", "pdf", "email"]
PinKindType = Literal["note", "approval"]
PinStatusType = Literal["open", "resolved"]


class MockupPinOut(Schema):
    id: UUID
    pin_number: int
    x_pct: float
    y_pct: float
    message: str
    kind: str
    status: str
    author_name: str
    comment_id: Optional[UUID] = None
    resolved_by: str
    resolved_at: Optional[datetime] = None
    created_at: datetime


class MockupPinIn(Schema):
    x_pct: float = Field(ge=0.0, le=100.0)
    y_pct: float = Field(ge=0.0, le=100.0)
    message: str = Field(min_length=1, max_length=4000)
    kind: PinKindType = "note"


class MockupPinUpdateIn(Schema):
    status: Optional[PinStatusType] = None
    message: Optional[str] = None


class DesignMockupIn(Schema):
    task_id: Optional[UUID] = None
    application_id: Optional[UUID] = None
    design_guide_id: Optional[UUID] = None
    title: str = Field(min_length=1, max_length=200)
    target_kind: TargetKindType = "display"
    width: int = Field(default=800, ge=64, le=4096)
    height: int = Field(default=480, ge=64, le=4096)
    grayscale: Optional[bool] = None
    html_source: str = ""
    render_now: bool = False


class DesignMockupUpdateIn(Schema):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    target_kind: Optional[TargetKindType] = None
    width: Optional[int] = Field(default=None, ge=64, le=4096)
    height: Optional[int] = Field(default=None, ge=64, le=4096)
    grayscale: Optional[bool] = None
    html_source: Optional[str] = None


class DesignMockupRenderIn(Schema):
    html_source: Optional[str] = None
    width: Optional[int] = Field(default=None, ge=64, le=4096)
    height: Optional[int] = Field(default=None, ge=64, le=4096)
    grayscale: Optional[bool] = None


class DesignMockupGenerateIn(Schema):
    mockup_id: Optional[UUID] = None
    task_id: Optional[UUID] = None
    application_id: Optional[UUID] = None
    design_guide_id: Optional[UUID] = None
    title: str = Field(default="", max_length=200)
    target_kind: TargetKindType = "display"
    width: int = Field(default=800, ge=64, le=4096)
    height: int = Field(default=480, ge=64, le=4096)
    grayscale: Optional[bool] = None
    instructions: str = Field(default="", max_length=4000)


class DesignMockupOut(Schema):
    id: UUID
    task_id: Optional[UUID] = None
    task_key: str = ""
    task_title: str = ""
    application_id: Optional[UUID] = None
    application_name: str = ""
    design_guide_id: Optional[UUID] = None
    design_guide_name: str = ""
    tokens_version: str = ""
    title: str
    target_kind: str
    width: int
    height: int
    grayscale: bool
    html_source: str = ""
    render_status: str
    render_error: str = ""
    ai_run_id: Optional[UUID] = None
    round: int
    created_by: str
    has_image: bool
    image_url: Optional[str] = None
    open_pins_count: int
    pins: List[MockupPinOut] = []
    tokens_css: str = ""
    rendered_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


def _serialize_pin(pin: DesignMockupPin) -> MockupPinOut:
    return MockupPinOut(
        id=pin.id,
        pin_number=pin.pin_number,
        x_pct=pin.x_pct,
        y_pct=pin.y_pct,
        message=pin.message,
        kind=pin.kind,
        status=pin.status,
        author_name=pin.author_name,
        comment_id=pin.comment_id,
        resolved_by=pin.resolved_by,
        resolved_at=pin.resolved_at,
        created_at=pin.created_at,
    )


def _serialize_mockup(mockup: DesignMockup, *, include_details: bool = False) -> DesignMockupOut:
    pins = list(mockup.pins.all().order_by("pin_number", "created_at"))
    guide = resolve_mockup_guide(mockup)
    task = mockup.task
    app = mockup.application
    has_image = bool(mockup.png_bytes)
    open_count = sum(1 for p in pins if p.status == DesignMockupPin.Status.OPEN)
    return DesignMockupOut(
        id=mockup.id,
        task_id=mockup.task_id,
        task_key=task.task_key if task else "",
        task_title=task.title if task else "",
        application_id=mockup.application_id,
        application_name=app.name if app else "",
        design_guide_id=guide.id if guide else None,
        design_guide_name=guide.name if guide else "",
        tokens_version=mockup.tokens_version or (guide.tokens_version if guide else ""),
        title=mockup.title,
        target_kind=mockup.target_kind,
        width=mockup.width,
        height=mockup.height,
        grayscale=bool(mockup.grayscale),
        html_source=mockup.html_source if include_details else "",
        render_status=mockup.render_status,
        render_error=mockup.render_error,
        ai_run_id=mockup.ai_run_id,
        round=mockup.round,
        created_by=mockup.created_by,
        has_image=has_image,
        image_url=f"/api/v1/design-mockups/{mockup.id}/image" if has_image else None,
        open_pins_count=open_count,
        pins=[_serialize_pin(p) for p in pins],
        tokens_css=build_token_css(guide) if include_details else "",
        rendered_at=mockup.rendered_at,
        created_at=mockup.created_at,
        updated_at=mockup.updated_at,
    )


def _resolve_relations(
    task_id: Optional[UUID],
    application_id: Optional[UUID],
    design_guide_id: Optional[UUID],
) -> tuple[Optional[Task], Optional[Application], Optional[DesignGuide]]:
    task = get_object_or_404(Task.objects.select_related("project", "application"), pk=task_id) if task_id else None
    app = get_object_or_404(Application.objects.select_related("design_guide"), pk=application_id) if application_id else None
    if app is None and task is not None:
        app = task_application(task)
    guide = get_object_or_404(DesignGuide, pk=design_guide_id) if design_guide_id else None
    if guide is None and app is not None and app.design_guide_id:
        guide = app.design_guide
    return task, app, guide


@router.get("/", response=List[DesignMockupOut])
def list_design_mockups(
    request,
    task_id: Optional[UUID] = None,
    application_id: Optional[UUID] = None,
    project_id: Optional[UUID] = None,
    target_kind: Optional[str] = None,
):
    """Listet alle Entwurfsbilder der Galerie (optional gefiltert nach Story, Anwendung, Projekt oder Typ)."""
    qs = (
        DesignMockup.objects.select_related("task", "application", "design_guide", "ai_run")
        .prefetch_related("pins")
        .all()
    )
    if task_id:
        qs = qs.filter(task_id=task_id)
    if application_id:
        primary_proj_ids = ProjectApplication.objects.filter(
            application_id=application_id, is_primary=True,
        ).values("project_id")
        qs = qs.filter(
            Q(application_id=application_id)
            | Q(task__application_id=application_id)
            | Q(task__application__isnull=True, task__project_id__in=primary_proj_ids)
        )
    if project_id:
        qs = qs.filter(task__project_id=project_id)
    if target_kind:
        qs = qs.filter(target_kind=target_kind)

    items = list(qs.distinct())
    for item in items:
        if item.render_status == DesignMockup.RenderStatus.GENERATING:
            reconcile_design_mockup(item)
    return [_serialize_mockup(item, include_details=False) for item in items]


@router.post("/", response={201: DesignMockupOut})
@allow_roles(ROLES_ALL_WRITE)
def create_design_mockup(request, payload: DesignMockupIn):
    """Legt ein Entwurfsbild an und rendert es optional sofort im Headless-Browser (TW-202)."""
    task, app, guide = _resolve_relations(payload.task_id, payload.application_id, payload.design_guide_id)
    effective_gray = True if payload.target_kind == "epaper" else bool(payload.grayscale)
    round_num = 1
    if task is not None and isinstance(task.dummy_state, dict):
        raw_round = task.dummy_state.get("round")
        if type(raw_round) is int and raw_round >= 1:
            round_num = raw_round

    mockup = DesignMockup.objects.create(
        task=task,
        application=app,
        design_guide=guide,
        title=payload.title.strip(),
        target_kind=payload.target_kind,
        width=payload.width,
        height=payload.height,
        grayscale=effective_gray,
        tokens_version=guide.tokens_version if guide else "",
        html_source=payload.html_source or "",
        round=round_num,
        created_by=actor_name(request),
    )
    if payload.render_now:
        try:
            render_mockup_via_worker(mockup)
        except DesignMockupError as exc:
            raise HttpError(exc.status_code, str(exc)) from exc
    return 201, _serialize_mockup(mockup, include_details=True)


@router.post("/generate", response={202: DesignMockupOut})
@allow_roles(ROLES_ALL_WRITE)
def generate_design_mockup(request, payload: DesignMockupGenerateIn):
    """Startet die asynchrone KI-Erzeugung (HTML aus Design-Guide-Tokens + Headless-PNG im Worker)."""
    if payload.mockup_id:
        mockup = get_object_or_404(
            DesignMockup.objects.select_related("task", "application", "design_guide"),
            pk=payload.mockup_id,
        )
        if payload.title.strip():
            mockup.title = payload.title.strip()
        if payload.target_kind:
            mockup.target_kind = payload.target_kind
        mockup.width = payload.width
        mockup.height = payload.height
        mockup.grayscale = True if mockup.target_kind == "epaper" else (
            bool(payload.grayscale) if payload.grayscale is not None else mockup.grayscale
        )
        mockup.save(update_fields=["title", "target_kind", "width", "height", "grayscale", "updated_at"])
    else:
        task, app, guide = _resolve_relations(payload.task_id, payload.application_id, payload.design_guide_id)
        if task is None and app is None:
            raise HttpError(422, "Bitte eine Story oder eine Anwendung für das Entwurfsbild auswählen.")
        title = payload.title.strip() or (task.title if task else "Entwurfsbild")
        effective_gray = True if payload.target_kind == "epaper" else bool(payload.grayscale)
        mockup = DesignMockup.objects.create(
            task=task,
            application=app,
            design_guide=guide,
            title=title[:200],
            target_kind=payload.target_kind,
            width=payload.width,
            height=payload.height,
            grayscale=effective_gray,
            tokens_version=guide.tokens_version if guide else "",
            created_by=actor_name(request),
        )

    try:
        start_mockup_generation(mockup, instructions=payload.instructions, actor=actor_name(request))
    except DesignMockupError as exc:
        raise HttpError(exc.status_code, str(exc)) from exc
    return 202, _serialize_mockup(mockup, include_details=True)


@router.get("/{mockup_id}", response=DesignMockupOut)
def get_design_mockup(request, mockup_id: UUID):
    mockup = get_object_or_404(
        DesignMockup.objects.select_related("task", "application", "design_guide", "ai_run").prefetch_related("pins"),
        pk=mockup_id,
    )
    if mockup.render_status == DesignMockup.RenderStatus.GENERATING:
        reconcile_design_mockup(mockup)
    return _serialize_mockup(mockup, include_details=True)


@router.put("/{mockup_id}", response=DesignMockupOut)
@allow_roles(ROLES_ALL_WRITE)
def update_design_mockup(request, mockup_id: UUID, payload: DesignMockupUpdateIn):
    mockup = get_object_or_404(
        DesignMockup.objects.select_related("task", "application", "design_guide").prefetch_related("pins"),
        pk=mockup_id,
    )
    updates: list[str] = ["updated_at"]
    if payload.title is not None:
        mockup.title = payload.title.strip()
        updates.append("title")
    if payload.target_kind is not None:
        mockup.target_kind = payload.target_kind
        updates.append("target_kind")
    if payload.width is not None:
        mockup.width = payload.width
        updates.append("width")
    if payload.height is not None:
        mockup.height = payload.height
        updates.append("height")
    if payload.grayscale is not None or mockup.target_kind == DesignMockup.TargetKind.EPAPER:
        mockup.grayscale = True if mockup.target_kind == DesignMockup.TargetKind.EPAPER else bool(payload.grayscale)
        updates.append("grayscale")
    if payload.html_source is not None:
        mockup.html_source = payload.html_source
        updates.append("html_source")
    mockup.save(update_fields=list(dict.fromkeys(updates)))
    return _serialize_mockup(mockup, include_details=True)


@router.delete("/{mockup_id}")
@allow_roles(ROLES_ALL_WRITE)
def delete_design_mockup(request, mockup_id: UUID):
    mockup = get_object_or_404(DesignMockup, pk=mockup_id)
    mockup.delete()
    return {"success": True}


@router.post("/{mockup_id}/render", response=DesignMockupOut)
@allow_roles(ROLES_ALL_WRITE)
def render_design_mockup(request, mockup_id: UUID, payload: Optional[DesignMockupRenderIn] = None):
    """Rendert das HTML eines Entwurfsbilds mit Design-Guide-Tokens im Headless-Browser (TW-202) als PNG."""
    mockup = get_object_or_404(
        DesignMockup.objects.select_related("task", "application", "design_guide").prefetch_related("pins"),
        pk=mockup_id,
    )
    if payload is not None:
        changed: list[str] = []
        if payload.html_source is not None:
            mockup.html_source = payload.html_source
            changed.append("html_source")
        if payload.width is not None:
            mockup.width = payload.width
            changed.append("width")
        if payload.height is not None:
            mockup.height = payload.height
            changed.append("height")
        if payload.grayscale is not None:
            mockup.grayscale = bool(payload.grayscale)
            changed.append("grayscale")
        if changed:
            mockup.save(update_fields=[*changed, "updated_at"])
    try:
        render_mockup_via_worker(mockup)
    except DesignMockupError as exc:
        raise HttpError(exc.status_code, str(exc)) from exc
    return _serialize_mockup(mockup, include_details=True)


@router.post("/{mockup_id}/upload-image", response=DesignMockupOut)
@allow_roles(ROLES_ALL_WRITE)
def upload_design_mockup_image(request, mockup_id: UUID, file: UploadedFile = File(...)):
    """Lädt optional ein manuell erzeugtes PNG-Entwurfsbild hoch (E-Paper wird in Graustufen gewandelt)."""
    mockup = get_object_or_404(
        DesignMockup.objects.select_related("task", "application", "design_guide").prefetch_related("pins"),
        pk=mockup_id,
    )
    raw = file.read(MAX_PNG_BYTES + 1)
    if len(raw) > MAX_PNG_BYTES:
        raise HttpError(413, "Die PNG-Datei überschreitet 6 MiB.")
    try:
        info = png_info(raw)
        if mockup.grayscale or mockup.target_kind == DesignMockup.TargetKind.EPAPER:
            raw = png_to_grayscale(raw)
            mockup.grayscale = True
    except DesignMockupError as exc:
        raise HttpError(exc.status_code, str(exc)) from exc
    mockup.width = info["width"]
    mockup.height = info["height"]
    mockup.png_bytes = raw
    mockup.render_status = DesignMockup.RenderStatus.READY
    mockup.render_error = ""
    mockup.rendered_at = timezone.now()
    mockup.save(
        update_fields=[
            "width", "height", "grayscale", "png_bytes",
            "render_status", "render_error", "rendered_at", "updated_at",
        ]
    )
    return _serialize_mockup(mockup, include_details=True)


@router.get("/{mockup_id}/image")
def download_design_mockup_image(request, mockup_id: UUID):
    """Liefert das gerenderte PNG-Entwurfsbild für <img>-Tags aus (Anmeldung wie übrige API)."""
    mockup = get_object_or_404(DesignMockup, pk=mockup_id)
    if not mockup.png_bytes:
        raise HttpError(404, "Für dieses Entwurfsbild liegt noch kein gerendertes PNG vor.")
    return HttpResponse(bytes(mockup.png_bytes), content_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/{mockup_id}/pins", response={201: MockupPinOut})
@allow_roles(ROLES_ALL_WRITE)
def add_design_mockup_pin(request, mockup_id: UUID, payload: MockupPinIn):
    """Setzt einen Feedback-Pin an (x_pct, y_pct) und ergänzt bei verknüpfter Story einen Hinweis."""
    mockup = get_object_or_404(DesignMockup, pk=mockup_id)
    try:
        pin = create_mockup_pin(
            mockup,
            x_pct=payload.x_pct,
            y_pct=payload.y_pct,
            message=payload.message,
            kind=payload.kind,
            author_name=actor_name(request),
        )
    except DesignMockupError as exc:
        raise HttpError(exc.status_code, str(exc)) from exc
    return 201, _serialize_pin(pin)


@router.patch("/{mockup_id}/pins/{pin_id}", response=MockupPinOut)
@allow_roles(ROLES_ALL_WRITE)
def update_design_mockup_pin(request, mockup_id: UUID, pin_id: UUID, payload: MockupPinUpdateIn):
    pin = get_object_or_404(DesignMockupPin, pk=pin_id, mockup_id=mockup_id)
    updates: list[str] = []
    if payload.status is not None:
        pin.status = payload.status
        updates.append("status")
        if payload.status == DesignMockupPin.Status.RESOLVED:
            pin.resolved_by = actor_name(request)
            pin.resolved_at = timezone.now()
        else:
            pin.resolved_by = ""
            pin.resolved_at = None
        updates.extend(["resolved_by", "resolved_at"])
    if payload.message is not None:
        clean = payload.message.strip()
        if not clean:
            raise HttpError(422, "Die Pin-Nachricht darf nicht leer sein.")
        pin.message = clean
        updates.append("message")
    if updates:
        pin.save(update_fields=list(dict.fromkeys(updates)))
    return _serialize_pin(pin)


@router.delete("/{mockup_id}/pins/{pin_id}")
@allow_roles(ROLES_ALL_WRITE)
def delete_design_mockup_pin(request, mockup_id: UUID, pin_id: UUID):
    pin = get_object_or_404(DesignMockupPin, pk=pin_id, mockup_id=mockup_id)
    pin.delete()
    return {"success": True}
