"""Verwaltung der Vorschau-Freigaben und öffentlicher Feedback-Eingang."""
import re
import secrets
from datetime import datetime, timedelta
from hashlib import sha256
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import UUID

from django.db import models, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError
from pydantic import Field

from apps.cicd.services import DeployConfigurationError, validate_deploy_url
from apps.projects import services_apex_preview
from apps.projects.dummy_stage import is_preview_stage
from apps.projects.models import ProjectStage
from apps.projects.models_apex import ApexPreview
from config.auth import ROLES_PO_ADMIN, allow_roles, role_exempt
from apps.git_server import GitServerError, git_server
from apps.projects.models_applications import ProjectApplication, task_application
from apps.tasks.models import Task
from apps.tasks.schemas import TaskKindIn

from . import pr_previews
from .models_preview import PreviewFeedback, PreviewShare, PreviewSlot
from .preview_feedback import read_feedback
from .preview_feedback_ai import start_feedback_ai_suggestion
from .preview_feedback_assignment import (
    FeedbackAssignmentError,
    adopt_feedback_to_tasks,
    create_task_from_feedback,
    process_preview_feedback,
    screenshot_format,
)
from config.actor import actor_name

router = Router(tags=["Vorschau-Freigaben"])
FEEDBACK_LIMIT = 10
FEEDBACK_WINDOW = timedelta(minutes=1)
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")


class ShareIn(Schema):
    customer_label: str = Field(max_length=150)
    expires_at: datetime


class ShareOut(Schema):
    id: UUID
    customer_label: str
    expires_at: datetime
    revoked_at: datetime | None


class ShareCreated(ShareOut):
    url: str


class AssignFeedbackIn(Schema):
    task_id: UUID | None = None
    task_ids: list[UUID] = []


class AssignFeedbackOut(Schema):
    feedback_id: int
    task_id: UUID
    task_key: str
    comment_id: UUID
    attachment_id: UUID | None = None
    assigned_task_ids: list[UUID] = []
    assigned_task_keys: list[str] = []


class CreateTaskFromFeedbackIn(TaskKindIn):
    title: str = ""


class CreateTaskFromFeedbackOut(Schema):
    feedback_id: int
    task_id: UUID
    task_key: str
    task_title: str
    attachment_id: UUID | None = None


def _require_po(request):
    if request.tw_role not in ("PRODUCT_OWNER", "ADMIN"):
        raise HttpError(403, "Vorschau-Freigaben erfordern die Rolle PRODUCT_OWNER oder ADMIN.")


def _token_hash(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def _validate_share(data):
    if not data.customer_label.strip() or timezone.is_naive(data.expires_at) or data.expires_at <= timezone.now():
        raise HttpError(422, "Kundenbezeichnung und ein zukünftiger Ablaufzeitpunkt mit Zeitzone sind erforderlich.")


def _stage_application(stage):
    return stage.application or (stage.project.primary_application if stage.project_id else None)


def _issue(data, application_id, url, **target):
    try:
        parts = urlsplit(validate_deploy_url(url))
    except DeployConfigurationError as exc:
        raise HttpError(409, "Die Vorschau-URL ist nicht als Deploy-Ziel freigegeben.") from exc

    token = secrets.token_urlsafe(32)
    share = PreviewShare.objects.create(
        application_id=application_id, customer_label=data.customer_label.strip(), expires_at=data.expires_at,
        token_hash=_token_hash(token), **target,
    )
    fragment = urlencode({"tw-feedback": token, "tw-scope": share.scope})
    return JsonResponse({
        **ShareOut.model_validate(share).model_dump(mode="json"),
        "url": urlunsplit(parts._replace(fragment=fragment)),
    }, status=201, headers={"Cache-Control": "no-store"})


@router.get("/stage/{stage_id}", response=list[ShareOut])
@allow_roles(ROLES_PO_ADMIN)
def stage_shares(request, stage_id: UUID):
    _require_po(request)
    return PreviewShare.objects.filter(stage_id=stage_id)


@router.post("/stage/{stage_id}", response={201: ShareCreated})
@allow_roles(ROLES_PO_ADMIN, message="Vorschau-Freigaben erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def create_stage_share(request, stage_id: UUID, data: ShareIn):
    _require_po(request)
    stage = get_object_or_404(ProjectStage.objects.select_related("application", "project"), pk=stage_id)
    application = _stage_application(stage)
    if not application or not is_preview_stage(stage) or not stage.target_url:
        raise HttpError(409, "Die Stage muss eine aktive Vorschau einer Anwendung mit Ziel-URL sein.")
    _validate_share(data)
    return _issue(data, application.pk, stage.target_url, stage=stage)


@router.get("/pr/{task_id}", response=list[ShareOut])
@allow_roles(ROLES_PO_ADMIN)
def pr_shares(request, task_id: UUID):
    _require_po(request)
    return PreviewShare.objects.filter(pr_task_id=task_id)


@router.post("/pr/{task_id}", response={201: ShareCreated})
@allow_roles(ROLES_PO_ADMIN, message="Vorschau-Freigaben erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def create_pr_share(request, task_id: UUID, data: ShareIn):
    _require_po(request)
    task = get_object_or_404(Task.objects.select_related("project", "application"), pk=task_id)
    application = task_application(task)
    if not task.forgejo_pr_number:
        raise HttpError(409, "Für diesen Task ist keine PR-Vorschau verfügbar.")
    _validate_share(data)
    try:
        pr = git_server().get_pull(task)
        if pr["state"] != "open" or pr["merged"] or pr["number"] != task.forgejo_pr_number:
            raise HttpError(409, "Eine PR-Freigabe benötigt einen offenen Pull-Request.")
        url = pr_previews.live_url(task, pr, share_expires_at=data.expires_at) if application else ""
    except (GitServerError, DeployConfigurationError) as exc:
        raise HttpError(409, "Die PR-Vorschau ist nicht erreichbar.") from exc
    head_sha = pr.get("head_sha") or ""
    if not head_sha:
        raise HttpError(409, "Für diesen PR-Stand ist keine aktive Vorschau mit Feedback verfügbar.")
    if url:
        slot = PreviewSlot.objects.filter(
            task=task, pr_number=pr["number"], commit_sha=head_sha, status="ready", cleanup_requested=False,
        ).first()
        if slot:
            return _issue(data, application.pk, url, pr_slot=slot, pr_task=task, pr_number=slot.pr_number)

    preview = ApexPreview.objects.select_related("stage").filter(
        task=task, pr_number=pr["number"], commit_sha=head_sha, status="ready", cleanup_requested=False,
    ).first()
    if preview and (url := services_apex_preview.share_url(preview, task)):
        return _issue(
            data, application.pk if application else None, url, apex_preview=preview, apex_commit_sha=preview.commit_sha,
            pr_task=task, pr_number=preview.pr_number,
        )
    raise HttpError(409, "Für diesen PR-Stand ist keine aktive Vorschau mit Feedback verfügbar.")


@router.post("/{share_id}/revoke")
@allow_roles(ROLES_PO_ADMIN, message="Vorschau-Freigaben erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def revoke_share(request, share_id: UUID):
    _require_po(request)
    share = get_object_or_404(PreviewShare, pk=share_id)
    PreviewShare.objects.filter(pk=share.pk, revoked_at__isnull=True).update(revoked_at=timezone.now())
    share.refresh_from_db(fields=["revoked_at"])
    return {"revoked": True, "revoked_at": share.revoked_at}


def _active_target(share):
    if share.stage_id:
        stage = share.stage
        return is_preview_stage(stage) and bool(stage.target_url) and _stage_application(stage) == share.application
    if share.pr_slot_id:
        slot = share.pr_slot
        task = slot.task
        return (
            slot.status == "ready" and not slot.cleanup_requested and task
            and task.pk == share.pr_task_id and task_application(task) == share.application
            and task.forgejo_pr_number == share.pr_number == slot.pr_number
            and task.ui_phase == Task.UiPhase.DUMMY and task.status == "REVIEW" and not task.forgejo_pr_merged
            and not task.is_paused and not (task.project and task.project.is_paused)
        )
    if share.apex_preview_id:
        preview = share.apex_preview
        task = share.pr_task
        return (
            task and task_application(task) == share.application
            and preview.pr_number == share.pr_number and preview.commit_sha == share.apex_commit_sha
            and bool(services_apex_preview.share_url(preview, task))
        )
    return False


def _authorized_share(request, now):
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not TOKEN_RE.fullmatch(token):
        raise HttpError(401, "Ungültiger Vorschau-Freigabelink.")

    active = PreviewShare.objects.filter(token_hash=_token_hash(token), revoked_at__isnull=True, expires_at__gt=now)
    share = active.select_related(
        "application", "stage__application", "stage__project", "pr_slot__task__application", "pr_slot__task__project",
        "apex_preview__stage", "pr_task__application", "pr_task__project",
    ).first()
    if not share or not _active_target(share) or request.headers.get("X-TW-Preview-Scope") != share.scope:
        raise HttpError(401, "Ungültiger Vorschau-Freigabelink.")

    return active, share


def _preview_stories(share):
    stories = Task.objects.filter(ui_phase=Task.UiPhase.DUMMY)
    if share.pr_task_id:
        return stories.filter(pk=share.pr_task_id)
    projects = ProjectApplication.objects.filter(application_id=share.application_id, is_primary=True).values("project_id")
    return stories.filter(
        models.Q(application_id=share.application_id)
        | models.Q(application__isnull=True, project_id__in=projects)
    )


@router.get("/tw-stories.json", auth=None)
@role_exempt("Story-Manifest nur mit gültigem Freigabetoken und passendem Vorschau-Bereich.")
def story_manifest(request):
    _, share = _authorized_share(request, timezone.now())
    return JsonResponse(
        {story.task_key: story.title for story in _preview_stories(share).only("task_number", "title")},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/feedback", auth=None)
@role_exempt("Kunden-Feedback aus externen Vorschau-Freigaben; geschützt durch eigenen Bearer-Freigabetoken (_authorized_share).")
def submit_feedback(request):
    now = timezone.now()
    active, share = _authorized_share(request, now)
    data = read_feedback(request, _preview_stories(share))

    # Ein bedingtes UPDATE hält Rate und Speicherung auch bei parallelen Gunicorn-Workern konsistent.
    fresh_window = models.Q(feedback_window_started_at__isnull=True) | models.Q(
        feedback_window_started_at__lte=now - FEEDBACK_WINDOW,
    )
    feedback = None
    with transaction.atomic():
        reserved = active.filter(fresh_window | models.Q(feedback_window_count__lt=FEEDBACK_LIMIT)).update(
            feedback_window_started_at=models.Case(
                models.When(fresh_window, then=models.Value(now)), default=models.F("feedback_window_started_at"),
            ),
            feedback_window_count=models.Case(
                models.When(fresh_window, then=models.Value(1)), default=models.F("feedback_window_count") + 1,
            ),
        )
        if reserved:
            feedback = PreviewFeedback.objects.create(share=share, **data)
    if not reserved:
        if not active.exists():
            raise HttpError(401, "Ungültiger Vorschau-Freigabelink.")
        return JsonResponse({"detail": "Zu viele Rückmeldungen. Bitte kurz warten."}, status=429,
                            headers={"Retry-After": "60", "Cache-Control": "no-store"})
    process_preview_feedback(feedback)
    return JsonResponse({"accepted": True}, status=201, headers={"Cache-Control": "no-store"})


@router.get("/feedback/{feedback_id}/screenshot")
@allow_roles(ROLES_PO_ADMIN)
def feedback_screenshot(request, feedback_id: int):
    """Liefert den gespeicherten Screenshot eines Vorschau-Feedbacks für die PO-Prüfung aus."""
    if not getattr(request, "tw_authenticated", ""):
        raise HttpError(401, "Für Vorschau-Screenshots ist eine Anmeldung erforderlich.")
    _require_po(request)
    fb = get_object_or_404(PreviewFeedback, pk=feedback_id)
    if not fb.screenshot:
        raise HttpError(404, "Für dieses Vorschau-Feedback liegt kein Screenshot vor.")
    raw = bytes(fb.screenshot)
    _, content_type = screenshot_format(raw)
    return HttpResponse(raw, content_type=content_type, headers={
        "Cache-Control": "private, no-store",
        "Content-Disposition": "inline",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/feedback/{feedback_id}/assign", response=AssignFeedbackOut)
@allow_roles(ROLES_PO_ADMIN, message="Vorschau-Freigaben erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def assign_feedback(request, feedback_id: int, payload: AssignFeedbackIn):
    """Ordnet ein mehrdeutiges Vorschau-Feedback im PO-Eingang einer oder mehreren Storys als Hinweis zu."""
    _require_po(request)
    fb = get_object_or_404(
        PreviewFeedback.objects.select_related("share__application", "share__stage", "share__pr_task"),
        pk=feedback_id,
    )
    target_ids: list[UUID] = []
    if payload.task_id:
        target_ids.append(payload.task_id)
    for tid in payload.task_ids:
        if tid not in target_ids:
            target_ids.append(tid)
    if not target_ids:
        raise HttpError(422, "Mindestens eine Ziel-Story ist erforderlich.")
    by_id = {t.pk: t for t in Task.objects.filter(pk__in=target_ids)}
    tasks = [by_id[tid] for tid in target_ids if tid in by_id]
    if len(tasks) != len(target_ids):
        raise HttpError(404, "Mindestens eine ausgewählte Story wurde nicht gefunden.")

    actor = actor_name(request)
    try:
        updated = adopt_feedback_to_tasks(fb, tasks, actor=actor, from_inbox=True)
    except FeedbackAssignmentError as exc:
        raise HttpError(exc.status_code, str(exc)) from exc
    return AssignFeedbackOut(
        feedback_id=updated.pk,
        task_id=tasks[0].pk,
        task_key=tasks[0].task_key,
        comment_id=updated.assigned_comment_id,
        attachment_id=updated.assigned_attachment_id,
        assigned_task_ids=[t.pk for t in tasks],
        assigned_task_keys=[t.task_key for t in tasks],
    )


@router.post("/feedback/{feedback_id}/create-task", response={201: CreateTaskFromFeedbackOut})
@allow_roles(ROLES_PO_ADMIN, message="Vorschau-Freigaben erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def create_task_from_preview_feedback(request, feedback_id: int, payload: CreateTaskFromFeedbackIn | None = None):
    """Legt aus übergreifendem oder unklarem Vorschau-Feedback im PO-Eingang einen eigenen Task an."""
    _require_po(request)
    fb = get_object_or_404(
        PreviewFeedback.objects.select_related("share__application", "share__stage__project", "share__pr_task__project"),
        pk=feedback_id,
    )
    actor = actor_name(request)
    try:
        data = payload or CreateTaskFromFeedbackIn()
        updated, new_task, att = create_task_from_feedback(
            fb, title=data.title, task_kind=data.task_kind, actor=actor,
        )
    except FeedbackAssignmentError as exc:
        raise HttpError(exc.status_code, str(exc)) from exc
    return 201, CreateTaskFromFeedbackOut(
        feedback_id=updated.pk,
        task_id=new_task.pk,
        task_key=new_task.task_key,
        task_title=new_task.title,
        attachment_id=att.pk if att else None,
    )


@router.post("/feedback/{feedback_id}/suggest")
@allow_roles(ROLES_PO_ADMIN, message="Vorschau-Freigaben erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def retry_feedback_suggestion(request, feedback_id: int):
    """Startet oder wiederholt den asynchronen KI-Zuordnungsvorschlag für ein Vorschau-Feedback."""
    _require_po(request)
    fb = get_object_or_404(
        PreviewFeedback.objects.select_related("share__application", "share__stage__project", "share__pr_task__project"),
        pk=feedback_id,
    )
    if fb.status != PreviewFeedback.Status.AMBIGUOUS:
        raise HttpError(409, "Ein KI-Vorschlag ist nur für noch offenes, mehrdeutiges Feedback möglich.")
    run = start_feedback_ai_suggestion(fb, force=True)
    return {
        "feedback_id": fb.pk,
        "ai_status": fb.ai_suggestion_status,
        "run_id": str(run.id) if run else None,
        "reason": fb.ai_suggestion_reason,
    }
