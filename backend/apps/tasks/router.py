from typing import Any, Dict, List, Literal, Optional
from uuid import UUID
from pathlib import Path
from django.conf import settings as django_settings
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from datetime import timedelta
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.utils import timezone
from ninja import Router, Field, File, Form, Schema, UploadedFile
from ninja.errors import HttpError

from config.auth import ROLE_ADMIN, ROLES_ALL_WRITE, ROLES_PO_ADMIN, ROLES_PO_ARCH_ADMIN, allow_roles, require_roles
from config.upload_validation import IMAGE_EXTENSIONS, IMAGE_TYPES, UploadValidationError, validate_upload

from apps.projects.services_release import validate_release_task_removal
from apps.tasks.models import Task, CodeSnippet, TaskLink, TaskAttachment
from apps.tasks.release_gate import ensure_implementation_release, validate_release_assignment
from apps.tasks.plan_order import release_order_conflicts_by_task
from apps.tasks.schemas import (
    TaskIn, TaskUpdateIn, TaskOut, TaskDetailOut, TaskFreshnessOut,
    CodeSnippetIn, CodeSnippetUpdateIn, CodeSnippetOut,
    TaskLinkIn, TaskLinkOut, TaskAttachmentOut, TaskPagedOut, TaskDuplicateIn, TaskReleaseOptionOut,
    YamlValidationRequest, YamlValidationResponse
)
from apps.tasks.services import validate_yaml_content
from apps.git_server import GitServerError, git_server
from apps.tasks.pr_approval import record_linked_pr_approval
from apps.tasks.services_forgejo import serialize_pr_operations
from apps.ai_assistant.freshness import ALREADY_DONE_MARKER, REDESIGN_MARKER
from config.actor import actor_name

router = Router()



def _active_run_q(cutoff=None):
    """Aktiv = innerhalb des Lauf-Zeitlimits + Reserve, laufend abgefragt oder noch wartend."""
    if cutoff is None:
        from apps.ai_assistant.router import active_pending_run_q

        return active_pending_run_q()
    return Q(created_at__gte=cutoff) | Q(started_at__gte=cutoff) | Q(started_at__isnull=True)

def _serialize_task_links(task: Task) -> List[TaskLinkOut]:
    results: List[TaskLinkOut] = []
    for ln in task.outgoing_links.all():
        results.append(
            TaskLinkOut(
                id=ln.id,
                direction="OUTGOING",
                link_type=ln.link_type,
                relation_label=_link_label(ln.link_type, "OUTGOING"),
                related_task_id=ln.target_task.id,
                related_task_key=ln.target_task.task_key or "",
                related_task_title=ln.target_task.title,
                related_task_status=ln.target_task.status,
                created_at=ln.created_at,
            )
        )
    for ln in task.incoming_links.all():
        results.append(
            TaskLinkOut(
                id=ln.id,
                direction="INCOMING",
                link_type=ln.link_type,
                relation_label=_link_label(ln.link_type, "INCOMING"),
                related_task_id=ln.source_task.id,
                related_task_key=ln.source_task.task_key or "",
                related_task_title=ln.source_task.title,
                related_task_status=ln.source_task.status,
                created_at=ln.created_at,
            )
        )
    return results


# Abgeschlossene KI-Läufe, nach denen auf dem Task-Branch bereits KI-Code liegen kann.
AI_RESULT_STATUSES = ("SUCCESS", "WARNING")
# Läufe, die ohne Änderung gestoppt haben (NEEDS_REDESIGN / ALREADY_DONE), zählen nicht als KI-Code.


def _finished_ai_runs_qs(task_id, ui_phase, round_started_at):
    """Abgeschlossene KI-Läufe eines Tasks, begrenzt auf die angegebene UI-Phase."""
    from apps.ai_assistant.models import AgentExecutionRun

    runs = (
        AgentExecutionRun.objects.filter(
            task_id=task_id,
            ui_phase=ui_phase,
            status__in=AI_RESULT_STATUSES,
        )
        .exclude(summary__startswith=REDESIGN_MARKER)
        .exclude(summary__startswith=ALREADY_DONE_MARKER)
    )
    if round_started_at is not None:
        runs = runs.filter(
            Q(task__dummy_round_started_at__isnull=True) | Q(created_at__gte=round_started_at),
        )
    return runs


def _task_has_repo(task: Task) -> bool:
    """Kann die KI-Umsetzung für diesen Task ein Repo nutzen (Anwendung oder Projekt)?"""
    from apps.projects.models_applications import task_repo

    return bool((task_repo(task)[1] or "").strip())


def _enrich_task_out(task: Task, with_counts: bool = False) -> Task:
    from apps.ai_assistant.dummy_summary import reconcile_approval_summary
    from apps.ai_assistant.models import AgentExecutionRun

    reconcile_approval_summary(task)
    task.project_name = task.project.name if task.project else None
    task.application_name = task.application.name if task.application_id and task.application else None
    task.has_repo = _task_has_repo(task)
    task.thread_title = task.thread.title if task.thread else None
    surface = task.touch_surface or {}
    task.start_pending = surface.get("status") == "RUNNING" and bool(surface.get("pending_start"))
    task.thread_key = task.thread.thread_key if task.thread else ""
    task.thread_status = task.thread.status if task.thread else ""
    task.target_stage_name = task.target_stage.name if task.target_stage else None
    task.release_version = task.release.version if task.release else None
    task.links = _serialize_task_links(task)
    if not hasattr(task, "release_order_conflicts"):
        task.release_order_conflicts = release_order_conflicts_by_task([task]).get(task.id, [])
    if not hasattr(task, "has_active_ai_run"):
        active_run_id = (
            AgentExecutionRun.objects.filter(
                task_id=task.id,
                status="PENDING",
            )
            .filter(_active_run_q())
            .order_by("-created_at")
            .values_list("id", flat=True)
            .first()
        )
        task.has_active_ai_run = active_run_id is not None
        task.active_ai_run_id = active_run_id
    elif not hasattr(task, "active_ai_run_id"):
        task.active_ai_run_id = None
    if not hasattr(task, "has_ai_result"):
        task.has_ai_result = _finished_ai_runs_qs(task.id, task.ui_phase or "", task.dummy_round_started_at).exists()
    if with_counts:
        task.snippet_count = task.snippets.count()
        task.prompt_count = task.prompt_logs.count()
    return task


def _enrich_task_list(tasks) -> List[Task]:
    """TW-337: Reihenfolgekonflikte für die ganze Liste gebündelt berechnen."""
    tasks = list(tasks)
    conflicts = release_order_conflicts_by_task(tasks)
    for task in tasks:
        task.release_order_conflicts = conflicts.get(task.id, [])
    return [_enrich_task_out(t) for t in tasks]


def _build_tasks_queryset(
    status: Optional[str] = None,
    priority: Optional[str] = None,
    category: Optional[str] = None,
    required_skill: Optional[str] = None,
    search: Optional[str] = None,
    project_id: Optional[UUID] = None,
    application_id: Optional[UUID] = None,
    thread_id: Optional[UUID] = None,
    release_id: Optional[UUID] = None,
):
    from apps.ai_assistant.models import AgentExecutionRun
    from apps.ai_assistant.router import reconcile_stale_pending_runs

    reconcile_stale_pending_runs()
    active_runs_subq = AgentExecutionRun.objects.filter(
        task_id=OuterRef("pk"),
        status="PENDING",
    ).filter(_active_run_q()).order_by("-created_at")
    finished_runs_subq = _finished_ai_runs_qs(OuterRef("pk"), OuterRef("ui_phase"), OuterRef("dummy_round_started_at"))
    qs = (
        Task.objects.select_related('project', 'application', 'thread', 'target_stage', 'release')
        .prefetch_related('outgoing_links__target_task', 'incoming_links__source_task')
        .annotate(
            snippet_count=Count('snippets', distinct=True),
            prompt_count=Count('prompt_logs', distinct=True),
            has_active_ai_run=Exists(active_runs_subq),
            active_ai_run_id=Subquery(active_runs_subq.values("id")[:1]),
            has_ai_result=Exists(finished_runs_subq),
        )
        # TW-814: Durch das Zählen (GROUP BY) wendet Django Meta.ordering nicht an.
        .order_by("-created_at", "id")
    )

    if status and status != 'undefined':
        qs = qs.filter(status=status)
    if priority and priority != 'undefined':
        qs = qs.filter(priority=priority)
    if category and category != 'undefined':
        qs = qs.filter(category=category)
    if required_skill and required_skill != 'undefined':
        qs = qs.filter(required_skill=required_skill)
    if project_id and str(project_id) != 'undefined':
        qs = qs.filter(project_id=project_id)
    if application_id:
        from apps.projects.models_applications import ProjectApplication
        primary_projects = ProjectApplication.objects.filter(application_id=application_id, is_primary=True)
        qs = qs.filter(Q(application_id=application_id) | Q(
            application_id__isnull=True, project_id__in=primary_projects.values("project_id")
        ))
    if thread_id and str(thread_id) != 'undefined':
        qs = qs.filter(thread_id=thread_id)
    if release_id and str(release_id) != 'undefined':
        # TW-341: Gleiche Reihenfolge wie im Releaseplan (plan_order.release_order_key), über alle Threads und Status.
        qs = qs.filter(release_id=release_id).order_by(
            F("release_position").asc(nulls_last=True),
            F("plan_step").asc(nulls_last=True),
            F("thread__position").asc(nulls_last=True),
            F("position").asc(nulls_last=True),
            "created_at",
            "id",
        )
    if search and search != 'undefined':
        import re

        q_filter = Q(title__icontains=search) | Q(device_target__icontains=search)
        num_match = re.match(r'^(?:tw-)?(\d+)$', search.strip(), re.IGNORECASE)
        if num_match:
            q_filter = q_filter | Q(task_number=int(num_match.group(1)))
        qs = qs.filter(q_filter)
    return qs


@router.get("/release-options", response=List[TaskReleaseOptionOut])
def list_task_release_options(request):
    """TW-341: Projekt- und Anwendungsreleases als eindeutig bezeichnete Filteroptionen für Board und Liste."""
    from apps.projects.models import ProjectRelease

    options = []
    releases = ProjectRelease.objects.select_related("project", "application").order_by("created_at")
    for release in releases:
        scope = "PROJECT" if release.project_id else "APPLICATION"
        scope_label = "Projekt" if scope == "PROJECT" else "Anwendung"
        scope_name = release.owner_name
        title = f" – {release.title}" if release.title else ""
        options.append({
            "id": release.id,
            "version": release.version,
            "title": release.title,
            "status": release.status,
            "scope": scope,
            "scope_name": scope_name,
            "project_id": release.project_id,
            "application_id": release.application_id,
            "label": f"{scope_label} {scope_name} · {release.version}{title}",
            "_sort": (scope != "PROJECT", scope_name.lower(), release.order is None, release.order or 0),
        })
    options.sort(key=lambda o: o.pop("_sort"))
    return options


@router.get("", response=List[TaskOut])
def list_tasks(
    request,
    status: Optional[str] = None,
    priority: Optional[str] = None,
    category: Optional[str] = None,
    required_skill: Optional[str] = None,
    search: Optional[str] = None,
    project_id: Optional[UUID] = None,
    application_id: Optional[UUID] = None,
    thread_id: Optional[UUID] = None,
    release_id: Optional[UUID] = None,
    limit: Optional[int] = None,
    offset: int = 0,
):
    """Retrieve tasks with optional filtering and pagination."""
    qs = _build_tasks_queryset(
        status=status,
        priority=priority,
        category=category,
        required_skill=required_skill,
        search=search,
        project_id=project_id,
        application_id=application_id,
        thread_id=thread_id,
        release_id=release_id,
    )
    safe_offset = max(0, offset)
    if limit is not None:
        safe_limit = max(1, min(limit, 500))
        qs = qs[safe_offset : safe_offset + safe_limit]
    elif safe_offset > 0:
        qs = qs[safe_offset:]

    return _enrich_task_list(qs)


@router.get("/paged", response=TaskPagedOut)
def list_tasks_paged(
    request,
    status: Optional[str] = None,
    priority: Optional[str] = None,
    category: Optional[str] = None,
    required_skill: Optional[str] = None,
    search: Optional[str] = None,
    project_id: Optional[UUID] = None,
    application_id: Optional[UUID] = None,
    thread_id: Optional[UUID] = None,
    release_id: Optional[UUID] = None,
    limit: int = 100,
    offset: int = 0,
):
    """Paginated tasks endpoint for large workspaces (returns total count + items)."""
    qs = _build_tasks_queryset(
        status=status,
        priority=priority,
        category=category,
        required_skill=required_skill,
        search=search,
        project_id=project_id,
        application_id=application_id,
        thread_id=thread_id,
        release_id=release_id,
    )
    total = qs.count()
    safe_limit = max(1, min(limit, 500))
    safe_offset = max(0, offset)
    page_items = qs[safe_offset : safe_offset + safe_limit]
    return TaskPagedOut(
        total=total,
        limit=safe_limit,
        offset=safe_offset,
        items=_enrich_task_list(page_items),
    )


def _serialize_attachment(att: TaskAttachment) -> TaskAttachmentOut:
    return TaskAttachmentOut(
        id=att.id,
        task_id=att.task_id,
        thread_id=att.thread_id,
        ticket_id=att.ticket_id,
        filename=att.filename,
        content_type=att.content_type,
        size_bytes=att.size_bytes,
        url=f"/api/v1/tasks/attachments/{att.id}/file",
        created_at=att.created_at,
    )


@router.get("/attachments", response=List[TaskAttachmentOut])
def list_attachments(
    request,
    task_id: Optional[UUID] = None,
    thread_id: Optional[UUID] = None,
    ticket_id: Optional[UUID] = None,
):
    """Listet Bild-/Datei-Anhänge für einen Task, Feature-Thread oder ein Service-Desk-Ticket."""
    qs = TaskAttachment.objects.all()
    if task_id:
        qs = qs.filter(task_id=task_id)
    if thread_id:
        qs = qs.filter(thread_id=thread_id)
    if ticket_id:
        require_roles(request, ROLE_ADMIN, "Ticketanhänge erfordern die Rolle ADMIN.")
        qs = qs.filter(ticket_id=ticket_id)
    if not task_id and not thread_id and not ticket_id:
        return []
    return [_serialize_attachment(att) for att in qs]


@router.post("/attachments", response=TaskAttachmentOut)
@allow_roles(ROLES_ALL_WRITE)
def upload_attachment(
    request,
    file: UploadedFile = File(...),
    task_id: Optional[UUID] = Form(None),
    thread_id: Optional[UUID] = Form(None),
    ticket_id: Optional[UUID] = Form(None),
):
    """Lädt ein Bild (Upload oder Clipboard-Paste) für einen Task, Feature-Thread oder ein Service-Desk-Ticket hoch."""
    if not task_id and not thread_id and not ticket_id:
        raise HttpError(400, "Bitte task_id, thread_id oder ticket_id angeben.")

    max_bytes = 10 * 1024 * 1024
    raw_bytes = file.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise HttpError(400, "Datei ist größer als 10 MB.")

    fname = Path(file.name or "screenshot.png").name
    try:
        ctype = validate_upload(raw_bytes, IMAGE_TYPES)
    except UploadValidationError as exc:
        raise HttpError(400, str(exc)) from exc
    ext = IMAGE_EXTENSIONS[ctype]

    task_obj = get_object_or_404(Task, id=task_id) if task_id else None
    thread_obj = None
    if thread_id:
        from apps.projects.models import ProjectThread
        thread_obj = get_object_or_404(ProjectThread, id=thread_id)
    ticket_obj = None
    if ticket_id:
        from apps.servicedesk.models import ServiceDeskTicket
        ticket_obj = get_object_or_404(ServiceDeskTicket, id=ticket_id)

    att = TaskAttachment(
        task=task_obj,
        thread=thread_obj,
        ticket=ticket_obj,
        filename=fname,
        content_type=ctype,
        stored_name="",
        size_bytes=len(raw_bytes),
    )
    att_dir = Path(django_settings.DATA_DIR) / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{att.id}{ext}"
    (att_dir / stored_name).write_bytes(raw_bytes)
    att.stored_name = stored_name
    att.save()
    return _serialize_attachment(att)


def _is_svg_attachment(att: TaskAttachment) -> bool:
    """Erkennt SVG-Anhänge anhand von Content-Type oder Dateiendung (TW-395)."""
    media_type = (att.content_type or "").split(";", 1)[0].strip().lower()
    if "svg" in media_type:
        return True
    return any(Path(name or "").suffix.lower() in {".svg", ".svgz"} for name in (att.filename, att.stored_name))


@router.get("/attachments/{attachment_id}/file")
def download_attachment_file(request, attachment_id: UUID):
    """Liefert die gespeicherte Bilddatei für <img>-Tags aus (Anmeldung wie übrige API; SVG in Sandbox)."""
    att = get_object_or_404(TaskAttachment, id=attachment_id)
    if att.ticket_id:
        require_roles(request, ROLE_ADMIN, "Ticketanhänge erfordern die Rolle ADMIN.")
    file_path = Path(django_settings.DATA_DIR) / "attachments" / att.stored_name
    if not file_path.exists():
        raise HttpError(404, "Anhang-Datei nicht gefunden.")
    is_svg = _is_svg_attachment(att)
    response = FileResponse(
        open(file_path, "rb"),
        content_type=att.content_type,
        as_attachment=is_svg,
        filename=att.filename,
    )
    if is_svg:
        response["Content-Security-Policy"] = "sandbox"
    return response


@router.delete("/attachments/{attachment_id}")
@allow_roles(ROLES_ALL_WRITE)
def delete_attachment(request, attachment_id: UUID):
    """Löscht einen Anhang samt Datei."""
    att = get_object_or_404(TaskAttachment, id=attachment_id)
    file_path = Path(django_settings.DATA_DIR) / "attachments" / att.stored_name
    if file_path.exists():
        try:
            file_path.unlink()
        except OSError:
            pass
    att.delete()
    return {"success": True}


@router.post("", response={201: TaskOut})
@allow_roles(ROLES_ALL_WRITE)
def create_task(request, payload: TaskIn):
    """Create a new Task."""
    if payload.status == "IN_PROGRESS":
        ensure_implementation_release(payload.release_id)
    if payload.release_id is not None:
        validate_release_assignment(payload.release_id, payload.project_id, payload.application_id)
    # Beziehungen vorab prüfen: Ein Task entsteht nicht halb, wenn ein Ziel fehlt
    link_targets = {}
    if payload.pending_links:
        wanted = {link.other_task_id for link in payload.pending_links}
        link_targets = {t.id: t for t in Task.objects.filter(id__in=wanted)}
        missing = wanted - set(link_targets)
        if missing:
            raise HttpError(400, "Ein verknüpfter Task existiert nicht mehr. Bitte die Abhängigkeiten prüfen.")
    with transaction.atomic():
        task = _create_task_with_links(payload, link_targets)
    if (payload.description or "").strip() and payload.status != "REFINEMENT" and (task.project_id or task.application_id):
        from apps.tasks.overlap import resolve_current_main_commit

        sha = resolve_current_main_commit(task)
        if sha:
            task.refined_at_commit = sha
            task.save(update_fields=["refined_at_commit"])
    task.snippet_count = 0
    task.prompt_count = 0
    return 201, _enrich_task_out(task)


def _create_task_with_links(payload: TaskIn, link_targets: dict) -> Task:
    task = Task(
        title=payload.title,
        task_kind=payload.task_kind,
        description=payload.description,
        status=payload.status,
        ui_phase=payload.ui_phase,
        dummy_state=payload.dummy_state,
        priority=payload.priority,
        category=payload.category,
        required_skill=payload.required_skill,
        device_target=payload.device_target,
        tags=payload.tags,
        is_for_developer=payload.is_for_developer,
        is_paused=payload.is_paused,
        story_points=payload.story_points,
        project_id=payload.project_id,
        application_id=payload.application_id,
        thread_id=payload.thread_id,
        target_stage_id=payload.target_stage_id,
        release_id=payload.release_id,
    )
    if "ui_phase" not in payload.model_fields_set and task.category in ("FEATURE_FULLSTACK", "FRONTEND_UI"):
        from apps.projects.models_applications import Application, task_application

        application = task_application(task)
        if application and application.dummy_profile != Application.DummyProfile.NONE:
            task.ui_phase = Task.UiPhase.DUMMY
    task.save()
    for link in payload.pending_links:
        other = link_targets[link.other_task_id]
        if link.relation == "BLOCKED_BY":
            # „hängt ab von“ ist die Gegenrichtung von „blockiert“: der andere Task blockiert den neuen
            TaskLink.objects.get_or_create(source_task=other, target_task=task, link_type="BLOCKS")
        else:
            TaskLink.objects.get_or_create(source_task=task, target_task=other, link_type=link.relation)
    return task


@router.get("/burndown/stats")
def get_burndown_stats(request, project_id: Optional[UUID] = None, thread_id: Optional[UUID] = None):
    """
    Berechnet Burndown- und Velocity-Metriken für ein Projekt oder einen Thread.
    Liefert Gesamtaufwand, erledigten Aufwand, offene Story Points und Erledigungs-Timeline.
    """
    qs = Task.objects.all()
    if project_id:
        qs = qs.filter(project_id=project_id)
    if thread_id:
        qs = qs.filter(thread_id=thread_id)

    total_tasks = qs.count()
    completed_tasks = qs.filter(status__in=['DONE', 'CLOSED']).count()
    
    # Story points
    all_tasks = list(qs.values('id', 'title', 'status', 'priority', 'story_points', 'completed_at', 'created_at'))
    total_points = sum(t['story_points'] or 1 for t in all_tasks)
    completed_points = sum(t['story_points'] or 1 for t in all_tasks if t['status'] in ('DONE', 'CLOSED'))
    remaining_points = total_points - completed_points
    percent_done = int((completed_points / total_points * 100)) if total_points > 0 else 0

    # Human vs AI distribution
    human_tasks = qs.filter(is_for_developer=True).count()
    ai_tasks = total_tasks - human_tasks

    # Completion timeline
    timeline = [
        {
            "task_id": str(t["id"]),
            "title": t["title"],
            "story_points": t["story_points"] or 1,
            "completed_at": t["completed_at"].isoformat() if t["completed_at"] else None,
        }
        for t in all_tasks if t["status"] in ("DONE", "CLOSED") and t["completed_at"]
    ]

    return {
        "total_tasks": total_tasks,
        "completed_tasks": completed_tasks,
        "open_tasks": total_tasks - completed_tasks,
        "total_points": total_points,
        "completed_points": completed_points,
        "remaining_points": remaining_points,
        "percent_done": percent_done,
        "human_tasks": human_tasks,
        "ai_tasks": ai_tasks,
        "completion_timeline": timeline,
    }


# --- Standalone YAML Validation ---
# Statische Route muss vor /{task_id} registriert sein, sonst verschattet der untypisierte Pfadparameter POST /validate-yaml (HTTP 405).
@router.post("/validate-yaml", response=YamlValidationResponse)
@allow_roles(ROLES_ALL_WRITE)
def validate_yaml_endpoint(request, payload: YamlValidationRequest):
    """Validate YAML content on the fly without saving."""
    return validate_yaml_content(payload.code_content, payload.snippet_type)


@router.get("/{task_id}", response=TaskDetailOut)
def get_task(request, task_id: UUID):
    """Get single task with full snippets list."""
    from apps.ai_assistant.dummy_summary import reconcile_approval_summary
    from apps.ai_assistant.models import AgentExecutionRun
    from apps.ai_assistant.router import reconcile_stale_pending_runs

    reconcile_stale_pending_runs()
    task = get_object_or_404(Task.objects.select_related('thread').prefetch_related('snippets'), id=task_id)
    reconcile_approval_summary(task)
    task.thread_title = task.thread.title if task.thread else None
    task.application_name = task.application.name if task.application_id and task.application else None
    task.has_repo = _task_has_repo(task)
    active_run_id = (
        AgentExecutionRun.objects.filter(
            task_id=task.id,
            status="PENDING",
        )
        .filter(_active_run_q())
        .order_by("-created_at")
        .values_list("id", flat=True)
        .first()
    )
    task.has_active_ai_run = active_run_id is not None
    task.active_ai_run_id = active_run_id
    task.has_ai_result = _finished_ai_runs_qs(task.id, task.ui_phase or "", task.dummy_round_started_at).exists()
    last_run = (
        AgentExecutionRun.objects.filter(task_id=task.id)
        .exclude(status="PENDING")
        .order_by("-created_at")
        .only(
            "model",
            "duration_ms",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "total_tokens",
            "status",
            "cli_outcome",
            "summary",
            "worktree_has_changes",
            "resume_context",
        )
        .first()
    )
    if last_run is not None:
        from apps.ai_assistant.router import implementation_timeout_minutes
        from apps.ai_assistant.run_outcome import format_timeout_notice
        from .schemas import LastRunNoticeOut, RunTokenUsageOut, RunUsageSummaryOut

        task.last_run_usage = RunUsageSummaryOut(
            model=last_run.model,
            duration_ms=last_run.duration_ms,
            usage=RunTokenUsageOut(
                input_tokens=last_run.input_tokens,
                output_tokens=last_run.output_tokens,
                cache_read_tokens=last_run.cache_read_tokens,
                cache_write_tokens=last_run.cache_write_tokens,
                total_tokens=last_run.total_tokens,
            ),
        )
        if last_run.cli_outcome == "ZEITLIMIT":
            message, minutes = format_timeout_notice(
                summary=last_run.summary,
                has_changes=last_run.worktree_has_changes,
                timeout_sec=(last_run.resume_context or {}).get("timeout_sec"),
                fallback_minutes=implementation_timeout_minutes(),
            )
            task.last_run_notice = LastRunNoticeOut(
                status=last_run.status,
                cli_outcome=last_run.cli_outcome,
                message=message,
                worktree_has_changes=last_run.worktree_has_changes,
                timeout_minutes=minutes,
            )
        else:
            task.last_run_notice = None
    else:
        task.last_run_usage = None
        task.last_run_notice = None
    task.release_order_conflicts = release_order_conflicts_by_task([task]).get(task.id, [])
    return task


@router.put("/{task_id}", response={200: TaskOut, 202: TaskOut})
@allow_roles(ROLES_ALL_WRITE)
def update_task(request, task_id: UUID, payload: TaskUpdateIn):
    """Update task properties (cross-project moves are blocked; use duplicate instead)."""
    from apps.projects.models import ProjectThread

    task = get_object_or_404(Task, id=task_id)
    data = payload.dict(exclude_unset=True)
    start_deferred = False

    if "ui_phase" in data and data["ui_phase"] != task.ui_phase and (
        task.ui_phase == Task.UiPhase.UMSETZUNG or task.dummy_round_started_at
        or task.forgejo_pr_number or task.forgejo_pr_url or task.forgejo_pr_merged
    ):
        raise HttpError(409, "Für diesen Task sind „Dummy freigeben“ und „Zurück an Dummy“ die verfügbaren Phasenwechsel.")

    if 'project_id' in data and task.project_id is not None:
        next_proj = data['project_id']
        if next_proj is None or str(next_proj) != str(task.project_id):
            raise HttpError(
                400,
                "Bestehende Tasks können nicht in ein anderes Projekt verschoben werden. Bitte den Task stattdessen duplizieren.",
            )

    if 'thread_id' in data and data['thread_id'] is not None:
        target_thread = get_object_or_404(ProjectThread, id=data['thread_id'])
        effective_proj_id = data.get('project_id', task.project_id)
        if effective_proj_id and str(target_thread.project_id) != str(effective_proj_id):
            raise HttpError(
                400,
                "Der gewählte Thread gehört zu einem anderen Projekt. Ein Verschieben über Projektgrenzen hinweg ist nicht erlaubt.",
            )

    if 'application_id' in data and data['application_id'] is not None:
        from apps.projects.models_applications import Application

        get_object_or_404(Application, id=data['application_id'])

    if (
        'status' in data
        and task.forgejo_pr_merged
        and task.status in ('DONE', 'CLOSED')
        and data['status'] not in ('DONE', 'CLOSED')
    ):
        raise HttpError(
            409,
            f"{f'PR #{task.forgejo_pr_number}' if task.forgejo_pr_number else 'Der Pull-Request'} ist bereits in main "
            "gemergt – der Task bleibt abgeschlossen. "
            "Für Nacharbeit bitte einen Folgetask anlegen.",
        )

    starting_implementation = data.get('status') == 'IN_PROGRESS' and task.status != 'IN_PROGRESS'
    release_id = data.get('release_id', task.release_id)
    if task.release_id is not None and release_id != task.release_id:
        validate_release_task_removal(task.release, [task])
    if starting_implementation:
        ensure_implementation_release(release_id)
    if release_id is not None and release_id != task.release_id:
        validate_release_assignment(
            release_id, data.get('project_id', task.project_id), data.get('application_id', task.application_id)
        )

    if starting_implementation:
        from apps.tasks.plan_order import dependency_block_reason

        # Offene Voraussetzungen gelten immer – auch ohne Überschneidungsanalyse und ohne gemerkten Start.
        dependency_reason = dependency_block_reason(task)
        if dependency_reason:
            raise HttpError(409, dependency_reason)
        if not task.is_paused:
            from apps.tasks.overlap import start_block_reason

            reason = start_block_reason(task)
            if reason:
                from apps.tasks.auto_start import defer_start

                actor = actor_name(request)
                if not defer_start(task, actor):
                    raise HttpError(409, reason)
                # Analyse läuft an, der Wechsel ist gemerkt (202): Der Status bleibt bis zum Ergebnis stehen.
                del data['status']
                start_deferred = True
            else:
                from apps.tasks.overlap import check_applies
                from apps.tasks.rework import begin_rework, is_rework

                if check_applies(task) and is_rework(task):
                    # Nachbesserung: Ausgangsstand merken, damit nach dem Lauf nur Neues nachgeprüft wird
                    begin_rework(task, actor_name(request))

    if 'status' in data:
        from django.utils import timezone
        if data['status'] in ('DONE', 'CLOSED') and not task.completed_at:
            task.completed_at = timezone.now()
        elif data['status'] not in ('DONE', 'CLOSED'):
            task.completed_at = None

    old_status = task.status
    old_description = task.description or ""
    for attr, value in data.items():
        setattr(task, attr, value)

    # Ein Planungs-Skill würde die KI-Umsetzung am Skill-Schutz stoppen: beim Start auf den Umsetzungs-Skill umstellen.
    replaced_skill = ""
    if old_status != "IN_PROGRESS" and task.status == "IN_PROGRESS":
        from apps.ai_assistant.skills_registry import get_default_implementation_skill_id, is_refinement_skill

        if is_refinement_skill(task.required_skill):
            replaced_skill = task.required_skill
            task.required_skill = get_default_implementation_skill_id()

    leaving_refinement = old_status == "REFINEMENT" and task.status != "REFINEMENT"
    desc_changed = "description" in data and (task.description or "") != old_description
    if (leaving_refinement or desc_changed) and (task.project_id or task.application_id):
        from apps.tasks.overlap import resolve_current_main_commit

        sha = resolve_current_main_commit(task)
        if sha:
            task.refined_at_commit = sha

    task.save()
    if replaced_skill:
        _announce_skill_switch(task, replaced_skill)
    return (202 if start_deferred else 200), _enrich_task_out(task, with_counts=True)


def _announce_skill_switch(task: Task, replaced_skill: str) -> None:
    from apps.ai_assistant.skills_registry import SUPERPOWERS_SKILLS
    from apps.collaboration.models import Comment

    def name(skill_id: str) -> str:
        return SUPERPOWERS_SKILLS.get(skill_id, {}).get("name", skill_id)

    Comment.objects.create(
        task=task,
        author=None,
        author_name="KIKokon Guard",
        is_ai_agent=True,
        agent_name="KIKokon Guard",
        content=(
            f"🔁 **Skill umgestellt:** „{name(replaced_skill)}“ ist ein Schärfungs-/Planungs-Skill. "
            f"Mit dem Wechsel nach „In Bearbeitung“ gilt für die Umsetzung jetzt „{name(task.required_skill)}“. "
            "Ein anderer Skill lässt sich am Task oder beim Start der KI-Umsetzung wählen."
        ),
    )


@router.post("/{task_id}/duplicate", response=TaskOut)
@allow_roles(ROLES_ALL_WRITE)
def duplicate_task(request, task_id: UUID, payload: Optional[TaskDuplicateIn] = None):
    """Dupliziert einen bestehenden Task (im selben oder in ein anderes Projekt)."""
    from apps.projects.models import Project, ProjectThread

    source = get_object_or_404(Task.objects.prefetch_related('snippets'), id=task_id)
    body = payload or TaskDuplicateIn()

    target_project_id = body.target_project_id or source.project_id
    if target_project_id:
        get_object_or_404(Project, id=target_project_id)

    same_project = str(target_project_id) == str(source.project_id) if (target_project_id or source.project_id) else True
    target_thread_id = body.target_thread_id
    if target_thread_id is not None:
        thread = get_object_or_404(ProjectThread, id=target_thread_id)
        if target_project_id and str(thread.project_id) != str(target_project_id):
            raise HttpError(400, "Ziel-Thread gehört nicht zum ausgewählten Ziel-Projekt.")
    elif same_project:
        target_thread_id = source.thread_id
    else:
        target_thread_id = None

    default_title = f"{source.title} (Kopie)" if same_project else source.title
    next_title = (body.title or "").strip() or default_title

    cloned = Task.objects.create(
        title=next_title,
        task_kind=source.task_kind,
        description=source.description,
        status="TODO",
        priority=source.priority,
        category=source.category,
        required_skill=source.required_skill,
        device_target=source.device_target,
        tags=list(source.tags or []),
        is_for_developer=source.is_for_developer,
        is_paused=False,
        story_points=source.story_points,
        project_id=target_project_id,
        thread_id=target_thread_id,
    )

    if body.include_snippets:
        for snip in source.snippets.all():
            CodeSnippet.objects.create(
                task=cloned,
                snippet_type=snip.snippet_type,
                title=snip.title,
                code_content=snip.code_content,
                is_valid_yaml=snip.is_valid_yaml,
                validation_errors=list(snip.validation_errors or []),
            )

    return _enrich_task_out(cloned, with_counts=True)


@router.post("/{task_id}/sync-forgejo", response=TaskOut)
@allow_roles(ROLES_ALL_WRITE)
def sync_task_forgejo_endpoint(request, task_id: UUID):
    """Übergibt einen Task idempotent als Issue an Forgejo."""
    task = get_object_or_404(
        Task.objects.select_related('project', 'application', 'thread', 'target_stage', 'release'),
        id=task_id,
    )
    try:
        task = git_server().sync_task(task)
    except GitServerError as exc:
        raise HttpError(400, str(exc))
    return _enrich_task_out(task, with_counts=True)


@router.delete("/{task_id}")
@allow_roles(ROLES_ALL_WRITE)
@transaction.atomic
def delete_task(request, task_id: UUID):
    """Delete a task and cascade its snippets if the release assignment is unprotected."""
    from apps.projects.models import ProjectRelease

    task = get_object_or_404(Task.objects.select_for_update(), id=task_id)
    if task.release_id is not None:
        release = ProjectRelease.objects.select_for_update().get(pk=task.release_id)
        validate_release_task_removal(release, [task])
    task.delete()
    return {"success": True, "message": "Task gelöscht"}


class LinkedPrApprovalIn(Schema):
    release_id: UUID
    pr_number: int = Field(gt=0)
    head_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    base: str


DUMMY_PR_FIELDS = {
    "number": ("forgejo_pr_number", None),
    "url": ("forgejo_pr_url", ""),
    "merged": ("forgejo_pr_merged", False),
    "approval": ("forgejo_pr_approval", {}),
}


class DummySummaryApplyIn(Schema):
    text: str = Field(..., min_length=1, max_length=15000)
    base_description: Optional[str] = None


def _require_po_unpaused_task(request, task_id: UUID, action_label: str) -> Task:
    if request.tw_role not in ("PRODUCT_OWNER", "ADMIN"):
        raise HttpError(403, f"{action_label} erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
    task = get_object_or_404(Task.objects.select_related("project", "application", "release"), pk=task_id)
    if task.is_paused or (task.project and task.project.is_paused):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    return task


@router.post("/{task_id}/dummy/summary/apply", response=TaskOut)
@allow_roles(ROLES_PO_ADMIN, message="Die Übernahme der Zusammenfassung erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
def apply_dummy_summary(request, task_id: UUID, payload: DummySummaryApplyIn):
    """Übernimmt die (ggf. bearbeitete) Dummy-Abstimmungs-Zusammenfassung in die Task-Beschreibung."""
    from apps.ai_assistant.dummy_summary import DummySummaryError, apply_summary_to_task

    task = _require_po_unpaused_task(request, task_id, "Die Übernahme der Zusammenfassung")
    try:
        updated = apply_summary_to_task(task, payload.text, base_description=payload.base_description)
    except DummySummaryError as exc:
        raise HttpError(exc.status_code, str(exc)) from exc
    return _enrich_task_out(updated, with_counts=True)


@router.post("/{task_id}/dummy/summary/retry", response=TaskOut)
@allow_roles(ROLES_PO_ADMIN, message="Das Wiederholen der Zusammenfassung erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
def retry_dummy_summary(request, task_id: UUID):
    """Startet die KI-Zusammenfassung der Kundenkommentare nach der Dummy-Freigabe erneut."""
    from apps.ai_assistant.dummy_summary import DummySummaryError, reconcile_approval_summary, start_approval_summary

    task = _require_po_unpaused_task(request, task_id, "Das Zusammenfassen der Kundenkommentare")
    if task.ui_phase != Task.UiPhase.UMSETZUNG:
        raise HttpError(409, "Die Zusammenfassung steht erst nach „Dummy freigeben“ in der Umsetzungsphase bereit.")
    reconcile_approval_summary(task)
    summary = (task.dummy_state or {}).get("approval_summary") or {}
    if summary.get("status") == "RUNNING":
        raise HttpError(409, "Die Zusammenfassung läuft bereits im Hintergrund.")
    try:
        start_approval_summary(task, actor=actor_name(request), require_comments=True, raise_on_profile_error=True)
    except DummySummaryError as exc:
        raise HttpError(exc.status_code, str(exc)) from exc
    task.refresh_from_db()
    return _enrich_task_out(task, with_counts=True)


@router.delete("/{task_id}/dummy/summary", response=TaskOut)
@allow_roles(ROLES_PO_ADMIN, message="Das Verwerfen der Zusammenfassung erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
def discard_dummy_summary(request, task_id: UUID):
    """Verwirft einen offenen oder fehlgeschlagenen Zusammenfassungs-Vorschlag."""
    from apps.ai_assistant.dummy_summary import discard_summary_for_task

    task = _require_po_unpaused_task(request, task_id, "Das Verwerfen der Zusammenfassung")
    updated = discard_summary_for_task(task)
    return _enrich_task_out(updated, with_counts=True)


@router.post("/{task_id}/dummy/{action}", response=TaskOut)
@allow_roles(ROLES_PO_ADMIN, message="Der Phasenwechsel erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
@serialize_pr_operations
@transaction.atomic
def change_dummy_phase(request, task_id: UUID, action: Literal["approve", "return"]):
    from apps.cicd.services_forgejo import FINAL_TASK_STATUSES, recalculate_release_readiness

    if request.tw_role not in ("PRODUCT_OWNER", "ADMIN"):
        raise HttpError(403, "Der Phasenwechsel erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
    task = get_object_or_404(Task, pk=task_id)
    if task.is_paused or (task.project and task.project.is_paused):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")

    pr_fields = {field: default for field, default in DUMMY_PR_FIELDS.values()}
    has_pr = any(getattr(task, field) for field in pr_fields)
    merged_dummy = (
        task.ui_phase == Task.UiPhase.DUMMY and bool(task.forgejo_pr_number) and task.forgejo_pr_merged
        and task.status in ("REVIEW", "APPROVED")
    )
    state = task.initialized_dummy_state()
    history = task.archived_dummy_prs
    legacy = state.pop("archived_pr", None)
    if isinstance(legacy, dict) and legacy.get("number"):
        history[0] = {
            "round": state["round"], "dummy_release_id": state.get("dummy_release_id"), **history[0],
        }
    now = timezone.now()
    round_started_at = task.dummy_round_started_at

    if action == "approve":
        from apps.ai_assistant.dummy_context import resolve_dummy_profile
        from apps.projects.models_applications import Application

        images_mockup_ready = (
            task.ui_phase == Task.UiPhase.DUMMY
            and not has_pr
            and resolve_dummy_profile(task) == Application.DummyProfile.IMAGES
            and task.design_mockups.filter(render_status="ready").exists()
        )
        if not merged_dummy and not images_mockup_ready:
            raise HttpError(409, "Der Dummy-Pull-Request muss vor der Dummy-Freigabe in Forgejo gemergt sein.")
        state.update(approved_by=actor_name(request), approved_at=now.isoformat())
        phase = Task.UiPhase.UMSETZUNG
    else:
        if not merged_dummy and not (
            task.ui_phase == Task.UiPhase.UMSETZUNG and task.status not in FINAL_TASK_STATUSES and not has_pr
        ):
            raise HttpError(409, "Eine neue Dummy-Runde erfordert einen gemergten Dummy-PR oder eine Umsetzung ohne Pull-Request.")
        phase = Task.UiPhase.DUMMY
        round_started_at = now

    if merged_dummy:
        history.append({
            **{key: getattr(task, field) for key, (field, _) in DUMMY_PR_FIELDS.items()},
            "round": state["round"],
            "dummy_release_id": state.get("dummy_release_id"),
        })
    state["archived_prs"] = history
    if action == "return":
        state["round"] += 1
        for key in ("approved_by", "approved_at", "dummy_release_id", "approval_summary"):
            state.pop(key, None)

    current_pr = {field: getattr(task, field) for field, _ in DUMMY_PR_FIELDS.values()}
    if not Task.objects.filter(
        pk=task.pk, ui_phase=task.ui_phase, status=task.status, updated_at=task.updated_at, **current_pr,
    ).update(
        ui_phase=phase, status="TODO", dummy_state=state, dummy_round_started_at=round_started_at,
        completed_at=None, updated_at=now, **pr_fields,
    ):
        raise HttpError(409, "Task oder Pull-Request hat sich inzwischen geändert.")
    task.refresh_from_db()
    if action == "approve":
        from apps.ai_assistant.dummy_summary import start_approval_summary

        start_approval_summary(task, actor=actor_name(request), require_comments=False)
    elif action == "return":
        from apps.ai_assistant.automation import apply_action, open_run_for

        run = open_run_for(task)
        if run:
            apply_action(run, "cancel", actor=actor_name(request))
    recalculate_release_readiness(task.release)
    return _enrich_task_out(task, with_counts=True)


@router.post("/{task_id}/pr/approve", response=Dict[str, str])
@allow_roles(ROLES_PO_ADMIN, message="Die PR-Freigabe erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
@serialize_pr_operations
def approve_linked_task_pr(request, task_id: UUID, payload: LinkedPrApprovalIn):
    """Gibt den im Releaseplan geladenen Stand eines verknüpften Pull-Requests frei."""
    from apps.ai_assistant.sandbox_service import ensure_worktree_idle
    from apps.cicd.services_forgejo import FINAL_TASK_STATUSES
    from apps.projects.services_release_merge import ensure_task_merge_release

    if request.tw_role not in ("PRODUCT_OWNER", "ADMIN"):
        raise HttpError(403, "Die PR-Freigabe erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
    task = get_object_or_404(Task.objects.select_related("project", "application", "release"), pk=task_id)
    if task.is_paused or (task.project and task.project.is_paused):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    if task.release_id != payload.release_id:
        raise HttpError(409, "Die Release-Zuordnung hat sich geändert. Bitte den Releaseplan neu laden.")
    release = ensure_task_merge_release(task)
    if task.forgejo_pr_merged or task.status in FINAL_TASK_STATUSES or task.forgejo_pr_number != payload.pr_number:
        raise HttpError(409, "Für diesen Task ist der angezeigte Pull-Request nicht mehr offen oder verknüpft.")

    try:
        pr = git_server().get_pull(task)
        if pr["state"] != "open" or pr["merged"]:
            raise HttpError(409, "Der Pull-Request ist nicht mehr offen.")
        if pr["base_ref"] != (release.target_branch or "main"):
            raise HttpError(409, "Der Pull-Request zielt nicht auf den Zielbranch des Releases.")
        if pr["head_sha"] != payload.head_sha or pr["base_ref"] != payload.base:
            raise HttpError(409, "Der Pull-Request-Stand hat sich geändert. Bitte den aktualisierten Stand prüfen.")
        ensure_worktree_idle(task)
        record_linked_pr_approval(task, pr, actor_name(request))
    except GitServerError as exc:
        raise HttpError(400, str(exc)) from exc
    return {"message": f"Stand von PR #{pr['number']} freigegeben."}


# --- Snippet Management ---
@router.post("/{task_id}/snippets", response={201: CodeSnippetOut})
@allow_roles(ROLES_ALL_WRITE)
def add_snippet(request, task_id: UUID, payload: CodeSnippetIn):
    """Add a new code or YAML snippet to a task and auto-validate YAML."""
    task = get_object_or_404(Task, id=task_id)
    
    val_result = validate_yaml_content(payload.code_content, payload.snippet_type)
    
    snippet = CodeSnippet.objects.create(
        task=task,
        snippet_type=payload.snippet_type,
        title=payload.title,
        code_content=payload.code_content,
        is_valid_yaml=val_result["is_valid"],
        validation_errors=val_result["errors"],
    )
    return 201, snippet


@router.put("/{task_id}/snippets/{snippet_id}", response=CodeSnippetOut)
@allow_roles(ROLES_ALL_WRITE)
def update_snippet(request, task_id: UUID, snippet_id: UUID, payload: CodeSnippetUpdateIn):
    """Update an existing snippet and re-validate YAML."""
    snippet = get_object_or_404(CodeSnippet, id=snippet_id, task_id=task_id)
    data = payload.dict(exclude_unset=True)
    for attr, value in data.items():
        setattr(snippet, attr, value)

    # Re-validate
    val_result = validate_yaml_content(snippet.code_content, snippet.snippet_type)
    snippet.is_valid_yaml = val_result["is_valid"]
    snippet.validation_errors = val_result["errors"]
    snippet.save()
    return snippet


@router.delete("/{task_id}/snippets/{snippet_id}")
@allow_roles(ROLES_ALL_WRITE)
def delete_snippet(request, task_id: UUID, snippet_id: UUID):
    """Delete snippet."""
    snippet = get_object_or_404(CodeSnippet, id=snippet_id, task_id=task_id)
    snippet.delete()
    return {"success": True, "message": "Snippet gelöscht"}


@router.post("/{task_id}/toggle-pause")
@allow_roles(ROLES_PO_ARCH_ADMIN)
def toggle_task_pause(request, task_id: UUID):
    """Not-Aus Schalter für Task: Pausieren oder Fortsetzen."""
    task = get_object_or_404(Task, id=task_id)
    task.is_paused = not task.is_paused
    task.save(update_fields=['is_paused'])
    return {"success": True, "task_id": str(task.id), "is_paused": task.is_paused}


def _link_label(link_type: str, direction: str) -> str:
    if link_type == "BLOCKS":
        return "blockiert" if direction == "OUTGOING" else "wird blockiert von"
    if link_type == "DUPLICATES":
        return "dupliziert" if direction == "OUTGOING" else "wird dupliziert von"
    return "hängt zusammen mit"


@router.get("/{task_id}/links", response=List[TaskLinkOut])
def list_task_links(request, task_id: UUID):
    """Alle ausgehenden und eingehenden Beziehungen eines Tasks abrufen."""
    task = get_object_or_404(
        Task.objects.prefetch_related('outgoing_links__target_task', 'incoming_links__source_task'),
        id=task_id,
    )
    return _serialize_task_links(task)


@router.post("/{task_id}/links", response=TaskLinkOut)
@allow_roles(ROLES_ALL_WRITE)
def create_task_link(request, task_id: UUID, payload: TaskLinkIn):
    """Erstellt eine Beziehung zu einem anderen Task."""
    from ninja.errors import HttpError

    source = get_object_or_404(Task, id=task_id)
    target = get_object_or_404(Task, id=payload.target_task_id)
    if source.id == target.id:
        raise HttpError(400, "Ein Task kann nicht mit sich selbst verknüpft werden.")

    if payload.link_type == "BLOCKS" and TaskLink.objects.filter(
        source_task=target, target_task=source, link_type="BLOCKS"
    ).exists():
        # Sonst gäbe es für Planreihenfolge und Übernahme-Prüfung keine gültige Reihenfolge mehr
        raise HttpError(
            409,
            f"{target.task_key or 'Der andere Task'} blockiert diesen Task bereits. "
            "Zwei Tasks können sich nicht gegenseitig blockieren.",
        )

    link, _ = TaskLink.objects.get_or_create(
        source_task=source,
        target_task=target,
        link_type=payload.link_type,
    )
    return TaskLinkOut(
        id=link.id,
        direction="OUTGOING",
        link_type=link.link_type,
        relation_label=_link_label(link.link_type, "OUTGOING"),
        related_task_id=target.id,
        related_task_key=target.task_key or "",
        related_task_title=target.title,
        related_task_status=target.status,
        created_at=link.created_at,
    )


@router.delete("/{task_id}/links/{link_id}")
@allow_roles(ROLES_ALL_WRITE)
def delete_task_link(request, task_id: UUID, link_id: UUID):
    """Löscht eine Beziehung eines Tasks (ausgehend oder eingehend)."""
    from django.db.models import Q

    link = get_object_or_404(
        TaskLink,
        Q(id=link_id) & (Q(source_task_id=task_id) | Q(target_task_id=task_id)),
    )
    link.delete()
    return {"success": True}


# ---------------------------------------------------------------------------
# Überschneidungsprüfung paralleler Tasks
# ---------------------------------------------------------------------------

class OverlapDecisionIn(Schema):
    action: Literal["SEQUENTIAL", "COMBINE", "PARALLEL", "SKIP"]
    task_ids: List[UUID] = []
    reason: str = ""


@router.get("/{task_id}/overlap", response=Dict[str, Any])
def get_task_overlap(request, task_id: UUID):
    """Berührungsfläche des Tasks und Überschneidungen mit laufenden Tasks desselben Projekts."""
    from apps.tasks.overlap import overlap_state

    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    return overlap_state(task)


@router.post("/{task_id}/overlap/analyze", response=Dict[str, Any])
@allow_roles(ROLES_ALL_WRITE)
def analyze_task_overlap(
    request, task_id: UUID, profile: str = "", cli: str = "", fixed: bool = False, then_start: bool = False
):
    """Startet die KI-Analyse der Berührungsfläche (Hintergrund, Warteschlange des Workers).

    ``profile``: ID eines aktivierten CLI-Worker-Profils (oder Adapter wie ``claude``); ohne Angabe gilt die
    Route „Überschneidungsanalyse“ aus den Einstellungen. ``cli`` bleibt als älterer Alias erhalten.
    ``fixed``: nur dieses Profil – bei erschöpftem Kontingent kein Wechsel, sondern Kontingentpause.
    ``then_start``: Bei konfliktfreiem Ergebnis wechselt der Task selbst nach „In Bearbeitung“.
    """
    from apps.ai_assistant.models import AgentExecutionRun
    from apps.ai_assistant.router import reconcile_stale_pending_runs
    from apps.tasks.overlap import AnalysisProfileError, overlap_state, repo_path_of, resolve_analysis_profile, start_analysis

    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    if task.is_paused or (task.project and getattr(task.project, "is_paused", False)):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    if not repo_path_of(task):
        raise HttpError(400, "Am Projekt ist kein „Lokaler Repo-Pfad (Worker)“ eingetragen.")
    try:
        worker_profile = resolve_analysis_profile(profile or cli)
    except AnalysisProfileError as exc:
        raise HttpError(400, str(exc))
    reconcile_stale_pending_runs()
    actor = actor_name(request)
    extra = None
    if then_start:
        from apps.tasks.auto_start import PENDING_KEY, _pending, remember_start
        from apps.tasks.overlap import refresh_running_state

        if task.status == "IN_PROGRESS":
            raise HttpError(409, "Der Task ist bereits in Bearbeitung.")
        ensure_implementation_release(task.release_id)
        if refresh_running_state(task).get("status") == "RUNNING":
            # Die Analyse läuft schon: nur den Startwunsch anhängen
            remember_start(task, actor)
            return overlap_state(task, with_worktrees=False)
        extra = {PENDING_KEY: _pending(task, actor)}
    if AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
        raise HttpError(409, "Für diesen Task läuft bereits ein KI-Lauf.")
    try:
        start_analysis(task, actor=actor, profile=worker_profile, fixed_profile=fixed, extra=extra)
    except AnalysisProfileError as exc:
        raise HttpError(409, str(exc)) from exc
    return overlap_state(task, with_worktrees=False)


@router.post("/{task_id}/overlap/decision", response=Dict[str, Any])
@allow_roles(ROLES_PO_ARCH_ADMIN)
def decide_task_overlap(request, task_id: UUID, payload: OverlapDecisionIn):
    """Entscheidung des PO bei Überschneidung: nacheinander, zusammenlegen, bewusst parallel oder ohne Prüfung."""
    from apps.tasks.overlap import OverlapDecisionError, decide

    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    actor = actor_name(request)
    try:
        return decide(task, payload.action, [str(i) for i in payload.task_ids], payload.reason, actor=actor)
    except OverlapDecisionError as exc:
        raise HttpError(400, str(exc))



@router.get("/{task_id}/delivery", response=Dict[str, Any])
def get_task_delivery(request, task_id: UUID):
    """Auslieferung in drei getrennten Zuständen: gemergt, auf Test bestätigt, auf Prod bestätigt (aus Nachweisen)."""
    from apps.tasks.delivery import delivery_state

    task = get_object_or_404(Task.objects.select_related("release"), id=task_id)
    return delivery_state(task)


@router.get("/{task_id}/freshness", response=TaskFreshnessOut)
def get_task_freshness(request, task_id: UUID):
    """Prüft vor dem KI-Start, ob sich die Berührungsfläche seit dem Schärfen auf origin/main geändert hat."""
    from apps.tasks.overlap import check_task_description_freshness

    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    return check_task_description_freshness(task)
