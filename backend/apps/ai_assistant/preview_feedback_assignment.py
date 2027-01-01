"""Zuordnung gespeicherter Vorschau-Rückmeldungen zu Storys (TW-322)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from django.conf import settings as django_settings
from django.db import models, transaction
from django.utils import timezone

from apps.collaboration.models import Comment
from apps.projects.models_applications import ProjectApplication
from apps.tasks.models import Task, TaskAttachment

from .models_preview import PreviewFeedback

STORY_KEY_RE = re.compile(r"^TW-([1-9][0-9]{0,9})$")


class FeedbackAssignmentError(ValueError):
    """Wird geworfen, wenn ein Vorschau-Feedback nicht (mehr) zugeordnet werden kann."""

    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def screenshot_format(raw_bytes: bytes) -> tuple[str, str]:
    """Liefert (Dateiendung, Content-Type) passend zu PNG- oder JPEG-Bytes."""
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    return ".jpg", "image/jpeg"


def application_stories(application_id):
    """Alle Tasks/Storys, die zur Anwendung einer Vorschau-Freigabe gehören."""
    if not application_id:
        return Task.objects.none()
    primary_projects = ProjectApplication.objects.filter(
        application_id=application_id, is_primary=True,
    ).values("project_id")
    return Task.objects.filter(
        models.Q(application_id=application_id)
        | models.Q(application__isnull=True, project_id__in=primary_projects)
    )


def share_stories(share):
    """Alle Tasks/Storys im Geltungsbereich einer Vorschau-Freigabe (inkl. App-loser APEX-PR-Freigaben)."""
    if share.application_id:
        return application_stories(share.application_id)
    if share.pr_task_id:
        pr_task = share.pr_task
        if pr_task and pr_task.project_id:
            return Task.objects.filter(
                models.Q(pk=share.pr_task_id)
                | models.Q(application__isnull=True, project_id=pr_task.project_id)
            )
        return Task.objects.filter(pk=share.pr_task_id)
    return Task.objects.none()


def _story_number(key: object) -> Optional[int]:
    if not isinstance(key, str):
        return None
    match = STORY_KEY_RE.fullmatch(key.strip())
    return int(match.group(1)) if match else None


def resolve_story_candidates(feedback: PreviewFeedback) -> tuple[Optional[Task], list[Task]]:
    """Ermittelt (eindeutige Story, Kandidatenliste) für ein PreviewFeedback."""
    share = feedback.share
    ctx = feedback.context if isinstance(feedback.context, dict) else {}
    app_tasks = share_stories(share).select_related("project", "thread")

    story_num = _story_number(ctx.get("story"))
    if story_num is not None:
        task = app_tasks.filter(task_number=story_num).first()
        return (task, [task]) if task else (None, [])

    raw_markers = ctx.get("markers") if isinstance(ctx.get("markers"), list) else []
    unique_nums: list[int] = []
    seen_nums: set[int] = set()
    invalid_markers = False
    for raw in raw_markers:
        num = _story_number(raw)
        if num is None:
            invalid_markers = True
            continue
        if num not in seen_nums:
            seen_nums.add(num)
            unique_nums.append(num)

    if unique_nums or invalid_markers:
        by_num = {t.task_number: t for t in app_tasks.filter(task_number__in=unique_nums)}
        candidates = [by_num[n] for n in unique_nums if n in by_num]
        if len(unique_nums) == 1 and not invalid_markers and len(candidates) == 1:
            matched = candidates[0]
            if share.pr_task_id and matched.pk != share.pr_task_id:
                pr_task = app_tasks.filter(pk=share.pr_task_id).first()
                if pr_task:
                    return None, [matched, pr_task]
            return matched, candidates
        if share.pr_task_id and all(t.pk != share.pr_task_id for t in candidates):
            pr_task = app_tasks.filter(pk=share.pr_task_id).first()
            if pr_task:
                candidates.insert(0, pr_task)
        return None, candidates

    if share.pr_task_id:
        pr_task = app_tasks.filter(pk=share.pr_task_id).first()
        if pr_task:
            return pr_task, [pr_task]

    return None, []


def story_options_for_feedback(feedback: PreviewFeedback, limit: int = 60) -> list[dict]:
    """Auswahl-Liste für die PO-Zuordnung im Eingang (Kandidaten zuerst, dann App-Storys)."""
    _, candidates = resolve_story_candidates(feedback)
    candidate_ids = {t.pk for t in candidates}
    ordered = list(candidates)

    phase_rank = models.Case(
        models.When(ui_phase=Task.UiPhase.DUMMY, then=0),
        models.When(ui_phase=Task.UiPhase.UMSETZUNG, then=1),
        default=2,
        output_field=models.IntegerField(),
    )
    remaining = (
        share_stories(feedback.share)
        .exclude(status="WONT_DO")
        .exclude(pk__in=candidate_ids)
        .annotate(_phase_rank=phase_rank)
        .order_by("_phase_rank", "-task_number", "-created_at")
        .only("id", "task_number", "title")[:limit]
    )
    ordered.extend(remaining)
    return [
        {
            "task_id": str(task.id),
            "task_key": task.task_key,
            "title": task.title,
            "is_candidate": task.pk in candidate_ids,
        }
        for task in ordered
    ]


def _save_screenshot_attachment(feedback: PreviewFeedback, task: Task) -> Optional[TaskAttachment]:
    if not feedback.screenshot:
        return None
    raw_bytes = bytes(feedback.screenshot)
    if not raw_bytes:
        return None
    ext, content_type = screenshot_format(raw_bytes)
    att = TaskAttachment(
        task=task,
        filename=f"vorschau-feedback-{feedback.pk}{ext}",
        content_type=content_type,
        stored_name="",
        size_bytes=len(raw_bytes),
    )
    att_dir = Path(django_settings.DATA_DIR) / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{att.id}{ext}"
    (att_dir / stored_name).write_bytes(raw_bytes)
    att.stored_name = stored_name
    att.save()
    return att


def _format_feedback_comment(
    feedback: PreviewFeedback,
    attachment: Optional[TaskAttachment],
    *,
    actor: str = "",
    from_inbox: bool = False,
) -> str:
    share = feedback.share
    ctx = feedback.context if isinstance(feedback.context, dict) else {}
    label = (share.customer_label or "Vorschau").strip()
    source_parts = []
    if share.pr_number:
        source_parts.append(f"PR #{share.pr_number}")
    elif share.stage_id and share.stage:
        source_parts.append(f"Stage „{share.stage.name}“")
    source_suffix = f" ({', '.join(source_parts)})" if source_parts else ""

    if feedback.kind == PreviewFeedback.Kind.RECOMMENDATION:
        header = f"**Vorschau-Empfehlung („Passt so“)** von **{label}**{source_suffix}"
    else:
        header = f"**Vorschau-Rückmeldung** von **{label}**{source_suffix}"

    lines = [header, "", (feedback.message or "").strip()]
    meta_lines = []
    if ctx.get("page"):
        meta_lines.append(f"- Seite: `{ctx['page']}`")
    area = ctx.get("area")
    viewport = ctx.get("viewport")
    if isinstance(area, dict) and isinstance(viewport, dict):
        meta_lines.append(
            f"- Markierter Bereich: x={area.get('x')}, y={area.get('y')}, "
            f"{area.get('width')}×{area.get('height')} px "
            f"(Ansicht {viewport.get('width')}×{viewport.get('height')} px)"
        )
    if ctx.get("target"):
        meta_lines.append(f"- Element: `{ctx['target']}`")
    if from_inbox and actor:
        meta_lines.append(f"- Zugeordnet durch: {actor}")

    if meta_lines:
        lines.append("")
        lines.extend(meta_lines)
    if attachment is not None:
        lines.append("")
        lines.append(f"![Vorschau-Screenshot](/api/v1/tasks/attachments/{attachment.id}/file)")
    return "\n".join(lines)


def _feedback_source_suffix(share) -> str:
    parts = []
    if share.pr_number:
        parts.append(f"PR #{share.pr_number}")
    elif share.stage_id and share.stage:
        parts.append(f"Stage „{share.stage.name}“")
    return f" ({', '.join(parts)})" if parts else ""


def _resolve_feedback_project(share):
    if share.stage_id and share.stage and share.stage.project_id:
        return share.stage.project
    if share.pr_task_id and share.pr_task and share.pr_task.project_id:
        return share.pr_task.project
    if share.application_id:
        pa = ProjectApplication.objects.select_related("project").filter(
            application_id=share.application_id, is_primary=True,
        ).first()
        if pa:
            return pa.project
    return None


@transaction.atomic
def adopt_feedback_to_tasks(
    feedback: PreviewFeedback,
    tasks: list[Task],
    *,
    actor: str = "",
    from_inbox: bool = False,
) -> PreviewFeedback:
    """Übernimmt Kundenfeedback als unverbindlichen Story-Hinweis inkl. Screenshot."""
    locked = (
        PreviewFeedback.objects.select_for_update()
        .select_related("share__application", "share__stage", "share__pr_task")
        .get(pk=feedback.pk)
    )
    if locked.status in (
        PreviewFeedback.Status.ASSIGNED,
        PreviewFeedback.Status.TASK_CREATED,
        PreviewFeedback.Status.DISMISSED,
    ):
        if from_inbox:
            raise FeedbackAssignmentError("Dieses Vorschau-Feedback wurde bereits bearbeitet.", status_code=409)
        return locked

    unique_tasks: list[Task] = []
    seen_ids = set()
    for t in tasks:
        if t.pk not in seen_ids:
            seen_ids.add(t.pk)
            unique_tasks.append(t)
    if not unique_tasks:
        raise FeedbackAssignmentError("Mindestens eine Ziel-Story ist erforderlich.", status_code=422)

    if from_inbox:
        allowed_count = share_stories(locked.share).filter(pk__in=seen_ids).count()
        if allowed_count != len(seen_ids):
            raise FeedbackAssignmentError("Mindestens eine gewählte Story gehört nicht zur Anwendung dieser Vorschau.", status_code=422)

    label = (locked.share.customer_label or "Vorschau").strip()
    first_comment = None
    first_attachment = None
    for target in unique_tasks:
        attachment = _save_screenshot_attachment(locked, target)
        comment = Comment.objects.create(
            task=target,
            author=None,
            author_name=f"{label} (Vorschau)"[:150],
            author_authenticated=False,
            is_ai_agent=False,
            kind=Comment.KIND_HINT,
            content=_format_feedback_comment(locked, attachment, actor=actor, from_inbox=from_inbox),
        )
        if first_comment is None:
            first_comment = comment
            first_attachment = attachment

    locked.status = PreviewFeedback.Status.ASSIGNED
    locked.assigned_task = unique_tasks[0]
    locked.assigned_comment = first_comment
    locked.assigned_attachment = first_attachment
    if from_inbox:
        locked.needs_po_triage = True
        locked.resolved_by = actor
        locked.resolved_at = timezone.now()
    locked.save(update_fields=[
        "status", "assigned_task", "assigned_comment", "assigned_attachment",
        "needs_po_triage", "resolved_by", "resolved_at",
    ])
    locked.assigned_tasks.set(unique_tasks)
    return locked


def adopt_feedback_to_task(
    feedback: PreviewFeedback,
    task: Task,
    *,
    actor: str = "",
    from_inbox: bool = False,
) -> PreviewFeedback:
    """Übernimmt ein PreviewFeedback als Story-Hinweis (Comment) inkl. Screenshot an einen Task."""
    return adopt_feedback_to_tasks(feedback, [task], actor=actor, from_inbox=from_inbox)


@transaction.atomic
def create_task_from_feedback(
    feedback: PreviewFeedback,
    *,
    title: str = "",
    task_kind: str = "UMSETZUNG",
    actor: str = "",
) -> tuple[PreviewFeedback, Task, Optional[TaskAttachment]]:
    """Legt aus übergreifendem oder unklarem Vorschau-Feedback einen eigenen Task inkl. Screenshot an."""
    locked = (
        PreviewFeedback.objects.select_for_update()
        .select_related("share__application", "share__stage__project", "share__pr_task__project")
        .get(pk=feedback.pk)
    )
    if locked.status in (
        PreviewFeedback.Status.ASSIGNED,
        PreviewFeedback.Status.TASK_CREATED,
        PreviewFeedback.Status.DISMISSED,
    ):
        raise FeedbackAssignmentError("Dieses Vorschau-Feedback wurde bereits bearbeitet.", status_code=409)

    share = locked.share
    ctx = locked.context if isinstance(locked.context, dict) else {}
    raw_msg = (locked.message or "").strip()
    clean_title = (title or "").strip()
    if not clean_title:
        first_line = raw_msg.splitlines()[0] if raw_msg else "Vorschau-Rückmeldung"
        clean_title = f"Vorschau-Rückmeldung: {first_line[:75]}"

    label = (share.customer_label or "Vorschau").strip()
    desc_lines = [
        f"Aus Kunden-Vorschau von **{label}**{_feedback_source_suffix(share)}",
        "",
        raw_msg,
    ]
    meta = []
    if ctx.get("page"):
        meta.append(f"- Seite: `{ctx['page']}`")
    if ctx.get("target"):
        meta.append(f"- Element: `{ctx['target']}`")
    markers = [m for m in (ctx.get("markers") or []) if isinstance(m, str) and m.strip()]
    if markers:
        meta.append(f"- Erkannte Markierungen: {', '.join(markers)}")
    if meta:
        desc_lines.append("")
        desc_lines.extend(meta)

    project = _resolve_feedback_project(share)
    new_task = Task.objects.create(
        task_kind=task_kind,
        title=clean_title[:255],
        description="\n".join(desc_lines),
        status="TODO",
        priority="MEDIUM",
        category="FRONTEND_UI",
        project=project,
        application=share.application,
        tags=["vorschau-feedback"],
    )
    attachment = _save_screenshot_attachment(locked, new_task)
    if attachment is not None:
        new_task.description = (
            f"{new_task.description}\n\n![Vorschau-Screenshot](/api/v1/tasks/attachments/{attachment.id}/file)"
        )
        new_task.save(update_fields=["description", "updated_at"])

    locked.status = PreviewFeedback.Status.TASK_CREATED
    locked.assigned_task = new_task
    locked.assigned_attachment = attachment
    locked.needs_po_triage = True
    locked.resolved_by = actor
    locked.resolved_at = timezone.now()
    locked.save(update_fields=[
        "status", "assigned_task", "assigned_attachment", "needs_po_triage", "resolved_by", "resolved_at",
    ])
    return locked, new_task, attachment


def process_preview_feedback(feedback: PreviewFeedback) -> PreviewFeedback:
    """Ordnet neues PreviewFeedback bei Eindeutigkeit direkt zu oder markiert es für den PO-Eingang."""
    if feedback.status != PreviewFeedback.Status.PENDING:
        return feedback
    unique_task, _ = resolve_story_candidates(feedback)
    if unique_task is not None:
        return adopt_feedback_to_task(feedback, unique_task, from_inbox=False)

    updated = PreviewFeedback.objects.filter(
        pk=feedback.pk, status=PreviewFeedback.Status.PENDING,
    ).update(status=PreviewFeedback.Status.AMBIGUOUS, needs_po_triage=True)
    if updated:
        feedback.refresh_from_db(fields=["status", "needs_po_triage"])
        from .preview_feedback_ai import start_feedback_ai_suggestion

        start_feedback_ai_suggestion(feedback)
    return feedback


def process_pending_preview_feedback() -> None:
    """Verarbeitet noch nicht ausgewertete PreviewFeedback-Einträge (z. B. Altbestand)."""
    pending = (
        PreviewFeedback.objects.filter(status=PreviewFeedback.Status.PENDING)
        .select_related("share__application", "share__stage", "share__pr_task")
        .order_by("id")
    )
    for fb in pending:
        process_preview_feedback(fb)
