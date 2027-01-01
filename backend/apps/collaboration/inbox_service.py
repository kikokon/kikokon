from apps.system_settings.fallback_user import fallback_username
import hashlib
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse
from uuid import UUID

from django.db import models, transaction
from django.utils import timezone
from ninja.errors import HttpError

from apps.collaboration.models import Comment, InboxTriageState, Notification
from apps.collaboration.schemas import (
    InboxCountsOut,
    InboxItemOut,
    InboxListOut,
    InboxRevisionOut,
    InboxTransitionIn,
    InboxTransitionOut,
    PreviewFeedbackOptionOut,
)
from apps.projects import review_gate
from apps.projects.models import ProjectThread
from apps.projects.models_applications import ProjectApplication
from apps.servicedesk.models import ServiceDeskTicket
from apps.tasks.models import Task
from config.actor import actor_identity, actor_name, actor_role, is_same_person

VALID_TRIAGE_STATUSES = ("NEW", "WAITING", "READY_FOR_REVIEW", "DONE")
ACTIVE_TRIAGE_STATUSES = ("NEW", "WAITING", "READY_FOR_REVIEW")
TEAM_ROLES = {"PRODUCT_OWNER", "ARCHITECT", "LEAD_ARCHITECT", "DEVELOPER", "OPERATOR", "ADMIN"}


def _normalize_priority(raw: Optional[str]) -> str:
    val = (raw or "MEDIUM").strip().upper()
    if "CRITICAL" in val or val.startswith("1"):
        return "CRITICAL"
    if "HIGH" in val or val.startswith("2"):
        return "HIGH"
    if "LOW" in val or val.startswith("4"):
        return "LOW"
    return "MEDIUM"


def _make_version(source_token: str, source_updated: Optional[datetime], triage: Optional[InboxTriageState]) -> str:
    ts = int(source_updated.timestamp() * 1000) if source_updated else 0
    triage_ver = triage.version if triage else 0
    triage_status = triage.triage_status if triage else "DEFAULT"
    raw = f"{source_token}:{ts}:{triage_status}:{triage_ver}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _resolve_actor(request) -> Tuple[str, str]:
    """Benutzername und Rolle für Rechte und Zuordnung (für den Verlauf: actor_name)."""
    return actor_identity(request), actor_role(request) or "DEVELOPER"


def _evaluate_permissions(
    *,
    kind: str,
    triage_status: str,
    actor_username: str,
    actor_role: str,
    assignee_username: str = "",
    is_paused_source: bool = False,
    arch_approved_by: str = "",
    solo_mode: bool = False,
) -> dict:
    role = actor_role.upper()
    actor_lc = actor_username.strip().lower()
    assignee_lc = assignee_username.strip().lower()

    can_transition = False
    can_approve = False
    allowed: List[str] = []
    requires_confirm: List[str] = []
    hint = ""
    primary_label: Optional[str] = None

    if kind == "TASK_REVIEW":
        can_transition = role in TEAM_ROLES
        can_approve = role in {"PRODUCT_OWNER", "ADMIN"}
        if can_transition:
            allowed = list(ACTIVE_TRIAGE_STATUSES)
        if can_approve:
            allowed.append("DONE")
            requires_confirm.append("DONE")
            primary_label = "Freigeben"
        else:
            primary_label = "Freigeben"
            hint = f"Freigabe von Task-Reviews nur für Product Owner oder Admin zulässig (aktuell: {role})."

    elif kind == "ARCH_GATE":
        can_transition = role in {"ARCHITECT", "LEAD_ARCHITECT", "PRODUCT_OWNER", "ADMIN"}
        if is_paused_source:
            can_approve = False
            hint = "Not-Aus aktiv: Pausierte Threads oder Projekte können nicht freigegeben werden."
        else:
            can_approve = role in {"ARCHITECT", "LEAD_ARCHITECT", "ADMIN"}
            if not can_approve:
                hint = f"Architektur-Freigabe erfordert Rolle ARCHITECT oder ADMIN (aktuell: {role})."
        if can_transition:
            allowed = list(ACTIVE_TRIAGE_STATUSES)
        if can_approve:
            allowed.append("DONE")
            requires_confirm.append("DONE")
        primary_label = "Architektur freigeben"

    elif kind == "CODE_GATE":
        can_transition = role in {"DEVELOPER", "ARCHITECT", "LEAD_ARCHITECT", "PRODUCT_OWNER", "ADMIN"}
        same_as_arch = is_same_person(arch_approved_by, actor_username)
        if is_paused_source:
            can_approve = False
            hint = "Not-Aus aktiv: Pausierte Threads oder Projekte können nicht freigegeben werden."
        elif same_as_arch and not solo_mode:
            can_approve = False
            hint = (
                f"Vier-Augen-Prinzip: Code-Review darf nicht durch dieselbe Person erfolgen "
                f"wie die Architektur-Freigabe ({arch_approved_by}). {review_gate.SOLO_HINT}"
            )
        elif role in {"DEVELOPER", "ARCHITECT", "LEAD_ARCHITECT", "ADMIN"}:
            can_approve = True
            if same_as_arch:
                hint = review_gate.SOLO_NOTE
        else:
            can_approve = False
            hint = f"Code-Review-Freigabe erfordert Rolle DEVELOPER, ARCHITECT oder ADMIN (aktuell: {role})."

        if can_transition:
            allowed = list(ACTIVE_TRIAGE_STATUSES)
        if can_approve:
            allowed.append("DONE")
            requires_confirm.append("DONE")
        primary_label = "Code freigeben"

    elif kind == "PAUSED_TASK":
        can_transition = role in TEAM_ROLES
        can_approve = role in {"PRODUCT_OWNER", "ARCHITECT", "LEAD_ARCHITECT", "ADMIN"}
        if can_transition:
            allowed = list(ACTIVE_TRIAGE_STATUSES)
        if can_approve:
            allowed.append("DONE")
            requires_confirm.append("DONE")
        else:
            hint = f"Not-Aus aufheben / Fortsetzen nur für Product Owner, Architekt oder Admin (aktuell: {role})."
        primary_label = "Fortsetzen"

    elif kind == "AI_QUESTION":
        can_transition = role in {"PRODUCT_OWNER", "ARCHITECT", "LEAD_ARCHITECT", "DEVELOPER", "ADMIN"}
        can_approve = can_transition
        if can_transition:
            allowed = list(VALID_TRIAGE_STATUSES)
        else:
            hint = f"KI-Rückfragen können von Rolle {role} nur im Lesemodus eingesehen werden."
        primary_label = "Als geklärt markieren"

    elif kind == "MENTION":
        is_owner = bool(assignee_lc and actor_lc == assignee_lc) or role in {"PRODUCT_OWNER", "ADMIN"}
        can_transition = is_owner
        can_approve = is_owner
        if is_owner:
            allowed = list(VALID_TRIAGE_STATUSES)
        else:
            target_label = f"@{assignee_username}" if assignee_username else "Zuständige Person"
            hint = f"Nur {target_label}, Product Owner oder Admin darf diese Erwähnung bearbeiten."
        primary_label = "Als erledigt markieren"

    elif kind == "SERVICE_DESK":
        can_transition = role in TEAM_ROLES
        can_approve = role in {"OPERATOR", "PRODUCT_OWNER", "ARCHITECT", "LEAD_ARCHITECT", "ADMIN"}
        if can_transition:
            allowed = list(ACTIVE_TRIAGE_STATUSES)
        if can_approve:
            allowed.append("DONE")
            requires_confirm.append("DONE")
        else:
            hint = f"Service-Desk-Ticket abschließen nur für Operator, PO, Architekt oder Admin (aktuell: {role})."
        primary_label = "Als gelöst markieren"

    elif kind == "PREVIEW_FEEDBACK":
        can_transition = role in TEAM_ROLES
        can_approve = role in {"PRODUCT_OWNER", "ADMIN"}
        if can_transition:
            allowed = list(ACTIVE_TRIAGE_STATUSES)
        if can_approve:
            allowed.append("DONE")
            requires_confirm.append("DONE")
        else:
            hint = f"Vorschau-Feedback bearbeiten erfordert Rolle Product Owner oder Admin (aktuell: {role})."
        primary_label = "Verwerfen"

    else:  # SYSTEM_NOTICE
        is_allowed = (not assignee_lc) or actor_lc == assignee_lc or role in {"OPERATOR", "PRODUCT_OWNER", "ADMIN"}
        can_transition = is_allowed
        can_approve = is_allowed
        if is_allowed:
            allowed = list(VALID_TRIAGE_STATUSES)
        else:
            hint = f"Nur zuständige Person (@{assignee_username}), Operator, PO oder Admin darf diesen Hinweis erledigen."
        primary_label = "Quittieren"

    if triage_status == "DONE":
        primary_label = None
        if kind in ("ARCH_GATE", "CODE_GATE"):
            can_transition = False
            can_approve = False
            allowed = []
            requires_confirm = []
            hint = "Bereits freigegebene Gates können nicht über den Posteingang zurückgesetzt werden."

    return {
        "can_transition": can_transition,
        "can_approve": can_approve,
        "allowed_target_statuses": allowed,
        "requires_confirmation_for": requires_confirm,
        "permission_hint": hint,
        "primary_action_label": primary_label,
    }


def _collect_preview_feedback_items(
    *,
    add_item,
    triage_map: Dict[str, InboxTriageState],
    actor_username: str,
    actor_role: str,
    project_id: Optional[UUID],
) -> None:
    from apps.ai_assistant.models_preview import PreviewFeedback
    from apps.ai_assistant.preview_feedback_ai import refresh_running_feedback_suggestions
    from apps.ai_assistant.preview_feedback_assignment import (
        process_pending_preview_feedback,
        story_options_for_feedback,
    )

    if PreviewFeedback.objects.filter(status=PreviewFeedback.Status.PENDING).exists():
        process_pending_preview_feedback()
    if PreviewFeedback.objects.filter(
        status=PreviewFeedback.Status.AMBIGUOUS,
        ai_suggestion_status=PreviewFeedback.AiSuggestionStatus.RUNNING,
    ).exists():
        refresh_running_feedback_suggestions()

    fb_qs = (
        PreviewFeedback.objects.select_related(
            "share__application",
            "share__stage__project",
            "share__pr_task__project",
            "share__pr_task__thread",
            "assigned_task__project",
            "assigned_task__thread",
            "ai_suggested_task",
        )
        .prefetch_related("assigned_tasks")
        .filter(models.Q(status=PreviewFeedback.Status.AMBIGUOUS) | models.Q(needs_po_triage=True))
        .order_by("-created_at")[:60]
    )
    if not fb_qs:
        return

    primary_projects = {
        pa.application_id: pa.project
        for pa in ProjectApplication.objects.select_related("project").filter(is_primary=True)
    }

    for fb in fb_qs:
        share = fb.share
        linked_task = fb.assigned_task or share.pr_task
        proj = (
            (fb.assigned_task.project if fb.assigned_task else None)
            or (share.pr_task.project if share.pr_task else None)
            or (share.stage.project if share.stage else None)
            or primary_projects.get(share.application_id)
        )
        if project_id and (not proj or proj.id != project_id):
            continue

        fb_key = f"preview-feedback-{fb.id}"
        triage_fb = triage_map.get(fb_key)
        is_assigned = fb.status == PreviewFeedback.Status.ASSIGNED
        is_task_created = fb.status == PreviewFeedback.Status.TASK_CREATED
        is_resolved_with_task = is_assigned or is_task_created
        is_done = is_resolved_with_task or fb.status == PreviewFeedback.Status.DISMISSED
        if is_done:
            triage_status = "DONE"
        elif triage_fb and triage_fb.triage_status in ACTIVE_TRIAGE_STATUSES:
            triage_status = triage_fb.triage_status
        else:
            triage_status = "NEW"

        perms = _evaluate_permissions(
            kind="PREVIEW_FEEDBACK",
            triage_status=triage_status,
            actor_username=actor_username,
            actor_role=actor_role,
        )
        if is_resolved_with_task:
            perms.update(
                can_transition=False,
                can_approve=False,
                allowed_target_statuses=[],
                requires_confirmation_for=[],
                permission_hint="Bereits bearbeitetes Vorschau-Feedback kann nicht wieder geöffnet werden.",
            )

        ctx = fb.context if isinstance(fb.context, dict) else {}
        app_name = share.application.name if share.application else ""
        source_label = (
            f"PR #{share.pr_number}"
            if share.pr_number
            else (f"Stage: {share.stage.name}" if share.stage_id and share.stage else app_name)
        )
        page = ctx.get("page") or ""
        subtitle = " · ".join(p for p in [proj.name if proj else app_name, source_label, page] if p)

        markers = list(dict.fromkeys(m for m in (ctx.get("markers") or []) if isinstance(m, str) and m.strip()))
        detail_parts = [(fb.message or "").strip()]
        if markers:
            detail_parts.append(f"Erkannte Story-Markierungen: {', '.join(markers)}")
        else:
            detail_parts.append("Keine eindeutige Story-Markierung erkannt.")
        assigned_many = list(fb.assigned_tasks.all()) if is_assigned else []
        if is_assigned and assigned_many:
            keys_str = ", ".join(t.task_key or str(t.pk) for t in assigned_many)
            detail_parts.append(f"Zugeordnet zu {keys_str} durch {fb.resolved_by or 'PO'}.")
        elif is_assigned and fb.assigned_task:
            detail_parts.append(f"Zugeordnet zu {fb.assigned_task.task_key} durch {fb.resolved_by or 'PO'}.")
        elif is_task_created and fb.assigned_task:
            detail_parts.append(f"Neuer Task {fb.assigned_task.task_key} angelegt durch {fb.resolved_by or 'PO'}.")
        elif fb.status == PreviewFeedback.Status.DISMISSED:
            detail_parts.append(f"Verworfen durch {fb.resolved_by or 'PO'}.")

        updated_at = fb.resolved_at or fb.created_at
        if triage_fb and triage_fb.updated_at > updated_at:
            updated_at = triage_fb.updated_at
        version = _make_version(
            f"fb:{fb.status}:{fb.assigned_task_id}:{fb.resolved_at}:{fb.ai_suggestion_status}:{fb.ai_suggested_task_id}",
            updated_at,
            triage_fb,
        )

        linked_thread = linked_task.thread if linked_task else None
        story_opts = [] if is_done else [PreviewFeedbackOptionOut(**opt) for opt in story_options_for_feedback(fb)]
        ai_task = fb.ai_suggested_task if not is_done else None
        title_str = f"Vorschau-Feedback zuordnen: {share.customer_label}"
        if is_assigned and fb.assigned_task:
            title_str = f"Vorschau-Feedback ({fb.assigned_task.task_key}): {share.customer_label}"
        elif is_task_created and fb.assigned_task:
            title_str = f"Vorschau-Feedback ({fb.assigned_task.task_key} angelegt): {share.customer_label}"
        add_item(
            InboxItemOut(
                id=fb_key,
                kind="PREVIEW_FEEDBACK",
                triage_status=triage_status,
                title=title_str,
                subtitle=subtitle,
                detail="\n".join(detail_parts)[:1500],
                priority="MEDIUM",
                target_route=(
                    f"/tasks?task={linked_task.id}"
                    if linked_task
                    else (f"/tasks?project={proj.id}" if proj else "/tasks")
                ),
                project_id=str(proj.id) if proj else None,
                project_name=proj.name if proj else None,
                thread_id=str(linked_thread.id) if linked_thread else None,
                thread_key=linked_thread.thread_key if linked_thread else "",
                thread_title=linked_thread.title if linked_thread else None,
                task_id=str(linked_task.id) if linked_task else None,
                task_key=linked_task.task_key if linked_task else "",
                assignee_username=triage_fb.assignee_username if triage_fb else "",
                assignee_display="Product Owner",
                assignee_type="HUMAN",
                source_status=fb.status.upper(),
                version=version,
                created_at=fb.created_at,
                updated_at=updated_at,
                preview_feedback_id=fb.id,
                preview_feedback_screenshot_url=f"/api/v1/preview-shares/feedback/{fb.id}/screenshot" if fb.screenshot else None,
                preview_feedback_stories=story_opts,
                preview_feedback_ai_status=fb.ai_suggestion_status or None,
                preview_feedback_ai_task_id=str(ai_task.id) if ai_task else None,
                preview_feedback_ai_task_key=ai_task.task_key if ai_task else None,
                preview_feedback_ai_task_title=ai_task.title if ai_task else None,
                preview_feedback_ai_reason=fb.ai_suggestion_reason or None,
                can_assign_feedback=(not is_done) and perms["can_approve"],
                **perms,
            ),
            is_completed=(triage_status == "DONE"),
        )


def _collect_raw_inbox_items(
    *,
    actor_username: str,
    actor_role: str,
    actor_authenticated: bool = False,
    project_id: Optional[UUID] = None,
    include_completed: bool = False,
    include_tickets: bool = False,
) -> Tuple[List[InboxItemOut], InboxCountsOut, str]:
    triage_map: Dict[str, InboxTriageState] = {
        ts.item_key: ts for ts in InboxTriageState.objects.all()
    }

    all_items: List[InboxItemOut] = []
    revision_parts: List[str] = []

    def add_item(item: InboxItemOut, is_completed: bool):
        revision_parts.append(f"{item.id}|{item.triage_status}|{item.version}")
        if is_completed and not include_completed:
            return
        all_items.append(item)

    # 1. Threads: ARCH_GATE & CODE_GATE
    threads_qs = ProjectThread.objects.select_related("project").all()
    if project_id:
        threads_qs = threads_qs.filter(project_id=project_id)

    solo_mode = review_gate.solo_mode_enabled()
    for th in threads_qs:
        is_paused_source = bool(th.is_paused or (th.project and th.project.is_paused))
        # ARCH_GATE
        arch_key = f"arch-{th.id}"
        triage = triage_map.get(arch_key)
        is_arch_open = (not th.arch_approved_at) and th.phase in ("SPECIFICATION", "ARCH_APPROVAL")
        is_arch_done = bool(th.arch_approved_at)
        if is_arch_open or is_arch_done:
            if is_arch_done:
                triage_status = "DONE"
            elif triage and triage.triage_status in ACTIVE_TRIAGE_STATUSES:
                triage_status = triage.triage_status
            else:
                triage_status = "READY_FOR_REVIEW" if th.phase == "ARCH_APPROVAL" else "NEW"

            version = _make_version(f"arch:{th.phase}:{bool(th.arch_approved_at)}:{is_paused_source}", th.updated_at, triage)
            perms = _evaluate_permissions(
                kind="ARCH_GATE",
                triage_status=triage_status,
                actor_username=actor_username,
                actor_role=actor_role,
                is_paused_source=is_paused_source,
            )
            add_item(
                InboxItemOut(
                    id=arch_key,
                    kind="ARCH_GATE",
                    triage_status=triage_status,
                    title=th.title,
                    subtitle=f"{th.project.name} · {th.thread_key or 'Thread'} · Phase: {th.phase}",
                    detail=th.objective or th.description or "Architektur-Freigabe steht noch aus.",
                    priority=_normalize_priority(th.priority),
                    target_route=f"/projects?project={th.project_id}&thread={th.id}",
                    project_id=str(th.project_id),
                    project_name=th.project.name,
                    thread_id=str(th.id),
                    thread_key=th.thread_key,
                    thread_title=th.title,
                    assignee_username=triage.assignee_username if triage and triage.assignee_username else "architekt",
                    assignee_display=th.arch_approved_by or "Architekt",
                    assignee_type="HUMAN",
                    source_status=th.phase,
                    version=version,
                    created_at=th.created_at,
                    updated_at=max(th.updated_at, triage.updated_at) if triage else th.updated_at,
                    **perms,
                ),
                is_completed=(triage_status == "DONE"),
            )

        # CODE_GATE
        code_key = f"code-{th.id}"
        triage_code = triage_map.get(code_key)
        is_code_open = (not th.peer_reviewed_at) and th.phase == "PEER_REVIEW"
        is_code_done = bool(th.peer_reviewed_at)
        if is_code_open or is_code_done:
            if is_code_done:
                triage_status = "DONE"
            elif triage_code and triage_code.triage_status in ACTIVE_TRIAGE_STATUSES:
                triage_status = triage_code.triage_status
            else:
                triage_status = "READY_FOR_REVIEW"

            version = _make_version(
                f"code:{th.phase}:{bool(th.peer_reviewed_at)}:{th.arch_approved_by}:{is_paused_source}{':solo' if solo_mode else ''}",
                th.updated_at,
                triage_code,
            )
            perms = _evaluate_permissions(
                kind="CODE_GATE",
                triage_status=triage_status,
                actor_username=actor_username,
                actor_role=actor_role,
                is_paused_source=is_paused_source,
                arch_approved_by=th.arch_approved_by or "",
                solo_mode=solo_mode,
            )
            add_item(
                InboxItemOut(
                    id=code_key,
                    kind="CODE_GATE",
                    triage_status=triage_status,
                    title=th.title,
                    subtitle=f"{th.project.name} · {th.thread_key or 'Thread'} · Phase: PEER_REVIEW",
                    detail=th.objective or "Peer-/Code-Review vor Release erforderlich.",
                    priority=_normalize_priority(th.priority),
                    target_route=f"/projects?project={th.project_id}&thread={th.id}",
                    project_id=str(th.project_id),
                    project_name=th.project.name,
                    thread_id=str(th.id),
                    thread_key=th.thread_key,
                    thread_title=th.title,
                    assignee_username=triage_code.assignee_username if triage_code and triage_code.assignee_username else "lead_dev",
                    assignee_display=th.peer_reviewed_by or ("Developer" if solo_mode else "Developer (Vier-Augen)"),
                    assignee_type="HUMAN",
                    source_status=th.phase,
                    version=version,
                    created_at=th.created_at,
                    updated_at=max(th.updated_at, triage_code.updated_at) if triage_code else th.updated_at,
                    **perms,
                ),
                is_completed=(triage_status == "DONE"),
            )

    # 2. Tasks: TASK_REVIEW & PAUSED_TASK
    tasks_qs = Task.objects.select_related("project", "thread", "release").all()
    if project_id:
        tasks_qs = tasks_qs.filter(project_id=project_id)

    for t in tasks_qs:
        # Paused Task (active or previously unpaused via inbox)
        paused_key = f"paused-{t.id}"
        triage_paused = triage_map.get(paused_key)
        if t.is_paused or (triage_paused and triage_paused.triage_status == "DONE"):
            if not t.is_paused:
                triage_status = "DONE"
            elif triage_paused and triage_paused.triage_status in ACTIVE_TRIAGE_STATUSES:
                triage_status = triage_paused.triage_status
            else:
                triage_status = "WAITING"

            version = _make_version(f"paused:{t.is_paused}:{t.status}", t.updated_at, triage_paused)
            perms = _evaluate_permissions(
                kind="PAUSED_TASK",
                triage_status=triage_status,
                actor_username=actor_username,
                actor_role=actor_role,
            )
            add_item(
                InboxItemOut(
                    id=paused_key,
                    kind="PAUSED_TASK",
                    triage_status=triage_status,
                    title=t.title,
                    subtitle=f"{t.project.name if t.project else 'Projekt'} · {t.thread.thread_key + ' ' if (t.thread and t.thread.thread_key) else ''}{t.thread.title if t.thread else 'Ohne Thread'}",
                    detail=t.description or "Task ist aktuell pausiert und wartet auf Freigabe/Fortsetzung.",
                    priority=_normalize_priority(t.priority),
                    target_route=f"/tasks?task={t.id}",
                    project_id=str(t.project_id) if t.project_id else None,
                    project_name=t.project.name if t.project else None,
                    thread_id=str(t.thread_id) if t.thread_id else None,
                    thread_key=t.thread.thread_key if t.thread else "",
                    thread_title=t.thread.title if t.thread else None,
                    task_id=str(t.id),
                    task_key=t.task_key,
                    assignee_username=triage_paused.assignee_username if triage_paused else "",
                    assignee_display="Human" if t.is_for_developer else "KI-Worker",
                    assignee_type="HUMAN" if t.is_for_developer else "AI",
                    source_status="PAUSED" if t.is_paused else t.status,
                    version=version,
                    created_at=t.created_at,
                    updated_at=max(t.updated_at, triage_paused.updated_at) if triage_paused else t.updated_at,
                    **perms,
                ),
                is_completed=(triage_status == "DONE"),
            )

        # Task Review (active REVIEW, or completed APPROVED / DONE when include_completed)
        if not t.is_paused and t.status in ("REVIEW", "APPROVED", "DONE"):
            review_key = f"review-{t.id}"
            triage_review = triage_map.get(review_key)
            if t.status in ("APPROVED", "DONE"):
                triage_status = "DONE"
            elif triage_review and triage_review.triage_status in ACTIVE_TRIAGE_STATUSES:
                triage_status = triage_review.triage_status
            else:
                triage_status = "READY_FOR_REVIEW"

            version = _make_version(f"review:{t.status}:{t.forgejo_pr_merged}", t.updated_at, triage_review)
            perms = _evaluate_permissions(
                kind="TASK_REVIEW",
                triage_status=triage_status,
                actor_username=actor_username,
                actor_role=actor_role,
            )
            pr_hint = "PR gemergt" if t.forgejo_pr_merged else ("PR verknüpft" if t.forgejo_pr_url else f"Status: {t.status}")
            add_item(
                InboxItemOut(
                    id=review_key,
                    kind="TASK_REVIEW",
                    triage_status=triage_status,
                    title=t.title,
                    subtitle=f"{t.project.name if t.project else 'Projekt'} · {pr_hint}",
                    detail=t.description or "Bereit für Review und Freigabe (FREIGEGEBEN).",
                    priority=_normalize_priority(t.priority),
                    target_route=f"/tasks?task={t.id}",
                    project_id=str(t.project_id) if t.project_id else None,
                    project_name=t.project.name if t.project else None,
                    thread_id=str(t.thread_id) if t.thread_id else None,
                    thread_key=t.thread.thread_key if t.thread else "",
                    thread_title=t.thread.title if t.thread else None,
                    task_id=str(t.id),
                    task_key=t.task_key,
                    assignee_username=triage_review.assignee_username if triage_review else fallback_username(),
                    assignee_display="Human (Dev)" if t.is_for_developer else "KI-Umsetzung → PO Review",
                    assignee_type="HUMAN" if t.is_for_developer else "AI",
                    source_status=t.status,
                    version=version,
                    created_at=t.created_at,
                    updated_at=max(t.updated_at, triage_review.updated_at) if triage_review else t.updated_at,
                    **perms,
                ),
                is_completed=(triage_status == "DONE"),
            )

        # KI-Folgetasks in „To Do“ (und bestehende in „Schärfung“) als Posteingangs-Hinweis
        if "ki-folgetask" in (t.tags or []):
            fu_key = f"followup-{t.id}"
            triage_fu = triage_map.get(fu_key)
            is_fu_open = t.status in ("TODO", "REFINEMENT")
            is_fu_done = (not is_fu_open) or bool(triage_fu and triage_fu.triage_status == "DONE")
            if is_fu_open or triage_fu is not None:
                if is_fu_done:
                    triage_status = "DONE"
                elif triage_fu and triage_fu.triage_status in ACTIVE_TRIAGE_STATUSES:
                    triage_status = triage_fu.triage_status
                else:
                    triage_status = "NEW"

                version = _make_version(f"followup:{t.status}", t.updated_at, triage_fu)
                perms = _evaluate_permissions(
                    kind="SYSTEM_NOTICE",
                    triage_status=triage_status,
                    actor_username=actor_username,
                    actor_role=actor_role,
                )
                project_label = t.project.name if t.project else "Projekt"
                release_suffix = f" · Release {t.release.version}" if t.release else ""
                if t.status == "REFINEMENT":
                    fu_title = f"Folgetask schärfen: {t.title}"
                    fu_subtitle = f"{project_label} · KI-Folgetask wartet in „Schärfung“{release_suffix}"
                    fu_detail = t.description or "Neuer Folgetask aus einer KI-Umsetzung wartet auf fachliche Schärfung."
                    fu_assignee = "Product Owner / Schärfung"
                else:
                    fu_title = f"Folgetask angelegt: {t.title}"
                    fu_subtitle = f"{project_label} · KI-Folgetask in „To Do“{release_suffix}"
                    fu_detail = t.description or "Neuer Folgetask aus einer KI-Umsetzung liegt in „To Do“ bereit."
                    fu_assignee = "Product Owner / Folgetask"
                add_item(
                    InboxItemOut(
                        id=fu_key,
                        kind="SYSTEM_NOTICE",
                        triage_status=triage_status,
                        title=fu_title,
                        subtitle=fu_subtitle,
                        detail=fu_detail,
                        priority=_normalize_priority(t.priority),
                        target_route=f"/tasks?task={t.id}",
                        project_id=str(t.project_id) if t.project_id else None,
                        project_name=t.project.name if t.project else None,
                        thread_id=str(t.thread_id) if t.thread_id else None,
                        thread_key=t.thread.thread_key if t.thread else "",
                        thread_title=t.thread.title if t.thread else None,
                        task_id=str(t.id),
                        task_key=t.task_key,
                        assignee_username=triage_fu.assignee_username if triage_fu else "",
                        assignee_display=fu_assignee,
                        assignee_type="AI",
                        source_status=t.status,
                        version=version,
                        created_at=t.created_at,
                        updated_at=max(t.updated_at, triage_fu.updated_at) if triage_fu else t.updated_at,
                        **perms,
                    ),
                    is_completed=(triage_status == "DONE"),
                )

    # 3. AI Questions from Comments (is_ai_agent=True with question)
    ai_comments_qs = (
        Comment.objects.select_related("task__project", "task__thread", "thread__project")
        .filter(is_ai_agent=True)
        .order_by("-created_at")[:40]
    )
    seen_ai_targets = set()
    for c in ai_comments_qs:
        content_txt = (c.content or "").strip()
        if "?" not in content_txt and "```questions" not in content_txt:
            continue
        if content_txt.startswith("⏸️"):
            continue
        target_key = f"task:{c.task_id}" if c.task_id else (f"thread:{c.thread_id}" if c.thread_id else f"c:{c.id}")
        if target_key in seen_ai_targets:
            continue
        seen_ai_targets.add(target_key)

        proj = (c.task.project if c.task else None) or (c.thread.project if c.thread else None)
        if project_id and (not proj or proj.id != project_id):
            continue

        aiq_key = f"aiq-{c.id}"
        triage_aiq = triage_map.get(aiq_key)
        # Check if a human replied after this AI comment
        has_human_reply = Comment.objects.filter(
            task_id=c.task_id,
            thread_id=c.thread_id,
            is_ai_agent=False,
            created_at__gt=c.created_at,
        ).exists() if (c.task_id or c.thread_id) else False

        if triage_aiq:
            triage_status = triage_aiq.triage_status
        else:
            triage_status = "DONE" if has_human_reply else "WAITING"

        version = _make_version(f"aiq:{has_human_reply}", c.updated_at, triage_aiq)
        perms = _evaluate_permissions(
            kind="AI_QUESTION",
            triage_status=triage_status,
            actor_username=actor_username,
            actor_role=actor_role,
        )
        thread_obj = (c.task.thread if c.task else None) or c.thread
        target_route = (
            f"/tasks?task={c.task_id}"
            if c.task_id
            else (f"/projects?project={proj.id}&thread={c.thread_id}" if (proj and c.thread_id) else "/tasks")
        )
        add_item(
            InboxItemOut(
                id=aiq_key,
                kind="AI_QUESTION",
                triage_status=triage_status,
                title=f"KI-Rückfrage: {c.task.title if c.task else (c.thread.title if c.thread else c.author_name)}",
                subtitle=f"{proj.name if proj else 'Projekt'} · von {c.agent_name or c.author_name}",
                detail=content_txt[:260],
                priority=_normalize_priority(c.task.priority if c.task else (c.thread.priority if c.thread else "MEDIUM")),
                target_route=target_route,
                project_id=str(proj.id) if proj else None,
                project_name=proj.name if proj else None,
                thread_id=str(thread_obj.id) if thread_obj else None,
                thread_key=thread_obj.thread_key if thread_obj else "",
                thread_title=thread_obj.title if thread_obj else None,
                task_id=str(c.task_id) if c.task_id else None,
                task_key=c.task.task_key if c.task else "",
                assignee_username=triage_aiq.assignee_username if triage_aiq else (c.mentioned_usernames[0] if c.mentioned_usernames else ""),
                assignee_display=c.agent_name or c.author_name or "KI-Agent",
                assignee_type="AI",
                source_status="ANSWERED" if has_human_reply else "OPEN_QUESTION",
                version=version,
                created_at=c.created_at,
                updated_at=max(c.updated_at, triage_aiq.updated_at) if triage_aiq else c.updated_at,
                **perms,
            ),
            is_completed=(triage_status == "DONE"),
        )

    # 3b. Strukturierte KI-Rückfragen: Der Lauf wartet auf eine Antwort (Befund, Frage, Optionen)
    from apps.ai_assistant.models import AgentQuestion
    from .services import QUESTION_ANSWER_ROLES

    questions_qs = AgentQuestion.objects.select_related("task__project", "task__thread").exclude(status="WITHDRAWN")
    if project_id:
        questions_qs = questions_qs.filter(task__project_id=project_id)
    for q in questions_qs.order_by("-created_at")[:40]:
        task = q.task
        answered = q.status == "ANSWERED"
        triage_status = "DONE" if answered else "NEW"
        can_answer = not answered and actor_authenticated and actor_role.upper() in QUESTION_ANSWER_ROLES
        detail = q.question if not q.finding else f"{q.finding}\n\nFrage: {q.question}"
        if answered:
            detail = f"{detail}\n\nAntwort von {q.answered_by or 'unbekannt'}: {q.answer}"
        add_item(
            InboxItemOut(
                id=f"question-{q.id}",
                kind="AI_QUESTION",
                triage_status=triage_status,
                title=f"Wartet auf Antwort: {task.title}",
                subtitle=f"{task.project.name if task.project else 'Ohne Projekt'} · KI-Lauf braucht eine Entscheidung",
                detail=detail[:1500],
                priority=_normalize_priority(task.priority),
                target_route=f"/tasks?task={task.id}",
                project_id=str(task.project_id) if task.project_id else None,
                project_name=task.project.name if task.project else None,
                thread_id=str(task.thread_id) if task.thread_id else None,
                thread_key=task.thread.thread_key if task.thread else "",
                thread_title=task.thread.title if task.thread else None,
                task_id=str(task.id),
                task_key=task.task_key,
                assignee_display="KI-Umsetzung",
                assignee_type="AI",
                source_status="ANSWERED" if answered else "WAITING_FOR_ANSWER",
                version=_make_version(f"question:{q.status}", q.updated_at, None),
                created_at=q.created_at,
                updated_at=q.updated_at,
                # Kein Verschieben und kein „Als geklärt markieren“: erledigt ist die Karte erst mit der Antwort
                can_transition=False,
                can_approve=False,
                allowed_target_statuses=[],
                requires_confirmation_for=[],
                permission_hint="" if can_answer or answered else "Rückfragen der KI beantworten Product Owner, Architekt, Entwickler oder Admin.",
                primary_action_label=None,
                question_id=str(q.id),
                answer_options=list(q.options or []),
                can_answer=can_answer,
            ),
            is_completed=answered,
        )

    # 4. Notifications: MENTION & SYSTEM_NOTICE (team-wide visible!)
    noti_qs = Notification.objects.select_related("recipient__profile").all()[:80]
    task_ids_from_links = set()
    thread_ids_from_links = set()
    parsed_noti_refs = {}
    for n in noti_qs:
        raw_url = (n.link_url or "").strip()
        if "?" in raw_url:
            q = parse_qs(urlparse(raw_url).query)
            tid = (q.get("task") or [None])[0]
            thid = (q.get("thread") or [None])[0]
            pid = (q.get("project") or [None])[0]
            parsed_noti_refs[n.id] = (tid, thid, pid)
            if tid:
                try:
                    task_ids_from_links.add(UUID(tid))
                except ValueError:
                    pass
            if thid:
                try:
                    thread_ids_from_links.add(UUID(thid))
                except ValueError:
                    pass

    noti_tasks = {
        str(t.id): t
        for t in Task.objects.select_related("project", "thread").filter(id__in=task_ids_from_links)
    } if task_ids_from_links else {}
    noti_threads = {
        str(th.id): th
        for th in ProjectThread.objects.select_related("project").filter(id__in=thread_ids_from_links)
    } if thread_ids_from_links else {}

    for n in noti_qs:
        ref_tid, ref_thid, ref_pid = parsed_noti_refs.get(n.id, (None, None, None))
        linked_task = noti_tasks.get(ref_tid) if ref_tid else None
        linked_thread = (linked_task.thread if linked_task else None) or (noti_threads.get(ref_thid) if ref_thid else None)
        linked_project = (
            (linked_task.project if linked_task else None)
            or (linked_thread.project if linked_thread else None)
        )
        resolved_project_id = str(linked_project.id) if linked_project else (ref_pid or None)
        if project_id and resolved_project_id and resolved_project_id != str(project_id):
            continue

        noti_key = f"noti-{n.id}"
        triage_noti = triage_map.get(noti_key)
        is_mention = ("erwähnung" in (n.title or "").lower()) or ("@" in (n.title or ""))
        kind = "MENTION" if is_mention else "SYSTEM_NOTICE"

        if n.is_read:
            triage_status = "DONE"
        elif triage_noti and triage_noti.triage_status in ACTIVE_TRIAGE_STATUSES:
            triage_status = triage_noti.triage_status
        else:
            triage_status = "NEW"

        recipient_username = n.recipient.username if n.recipient else ""
        recipient_profile = getattr(n.recipient, "profile", None) if n.recipient else None
        recipient_display = (
            recipient_profile.display_name
            if (recipient_profile and recipient_profile.display_name)
            else recipient_username
        )
        version = _make_version(f"noti:{n.is_read}", n.created_at, triage_noti)
        perms = _evaluate_permissions(
            kind=kind,
            triage_status=triage_status,
            actor_username=actor_username,
            actor_role=actor_role,
            assignee_username=recipient_username,
        )
        add_item(
            InboxItemOut(
                id=noti_key,
                kind=kind,
                triage_status=triage_status,
                title=n.title,
                subtitle=f"Von {n.actor_name} · an @{recipient_username}",
                detail=n.message,
                priority="MEDIUM" if is_mention else "LOW",
                target_route=n.link_url or "/tasks",
                project_id=resolved_project_id,
                project_name=linked_project.name if linked_project else None,
                thread_id=str(linked_thread.id) if linked_thread else None,
                thread_key=linked_thread.thread_key if linked_thread else "",
                thread_title=linked_thread.title if linked_thread else None,
                task_id=str(linked_task.id) if linked_task else None,
                task_key=linked_task.task_key if linked_task else "",
                assignee_username=recipient_username,
                assignee_display=recipient_display,
                assignee_type="HUMAN" if is_mention else "AI",
                source_status="READ" if n.is_read else "UNREAD",
                version=version,
                created_at=n.created_at,
                updated_at=triage_noti.updated_at if triage_noti else n.created_at,
                **perms,
            ),
            is_completed=(triage_status == "DONE"),
        )

    # 5. Service Desk Tickets
    sd_qs = ServiceDeskTicket.objects.select_related("project", "created_task__thread").all()
    if not include_tickets:
        sd_qs = sd_qs.none()
    if project_id:
        sd_qs = sd_qs.filter(project_id=project_id)

    for sd in sd_qs:
        sd_key = f"sd-{sd.id}"
        triage_sd = triage_map.get(sd_key)
        is_sd_done = sd.status in ("RESOLVED", "CLOSED")
        if is_sd_done:
            triage_status = "DONE"
        elif triage_sd and triage_sd.triage_status in ACTIVE_TRIAGE_STATUSES:
            triage_status = triage_sd.triage_status
        elif sd.status in ("IN_ANALYSIS", "ANALYZING"):
            triage_status = "WAITING"
        elif sd.status == "TASK_CREATED":
            triage_status = "READY_FOR_REVIEW"
        else:
            triage_status = "NEW"

        version = _make_version(f"sd:{sd.status}", sd.updated_at, triage_sd)
        perms = _evaluate_permissions(
            kind="SERVICE_DESK",
            triage_status=triage_status,
            actor_username=actor_username,
            actor_role=actor_role,
        )
        linked_task = sd.created_task
        linked_thread = linked_task.thread if linked_task else None
        add_item(
            InboxItemOut(
                id=sd_key,
                kind="SERVICE_DESK",
                triage_status=triage_status,
                title=f"{sd.external_ticket_id}: {sd.title}",
                subtitle=f"{sd.project.name if sd.project else 'Service Desk'} · Status: {sd.status}",
                detail=sd.description or "Offenes Service-Desk-Ticket wartet auf Triage.",
                priority=_normalize_priority(sd.severity),
                target_route="/servicedesk",
                project_id=str(sd.project_id) if sd.project_id else None,
                project_name=sd.project.name if sd.project else None,
                thread_id=str(linked_thread.id) if linked_thread else None,
                thread_key=linked_thread.thread_key if linked_thread else "",
                thread_title=linked_thread.title if linked_thread else None,
                task_id=str(linked_task.id) if linked_task else None,
                task_key=linked_task.task_key if linked_task else "",
                ticket_id=str(sd.id),
                ticket_key=sd.external_ticket_id,
                assignee_username=triage_sd.assignee_username if triage_sd else "",
                assignee_display="Service Desk / Support",
                assignee_type="HUMAN",
                source_status=sd.status,
                version=version,
                created_at=sd.created_at,
                updated_at=max(sd.updated_at, triage_sd.updated_at) if triage_sd else sd.updated_at,
                **perms,
            ),
            is_completed=(triage_status == "DONE"),
        )

    # 6. Mehrdeutiges Vorschau-Feedback zur PO-Bearbeitung (TW-322)
    _collect_preview_feedback_items(
        add_item=add_item,
        triage_map=triage_map,
        actor_username=actor_username,
        actor_role=actor_role,
        project_id=project_id,
    )

    # Compute counts across ALL active & done items
    # Note: to get accurate counts even when include_completed=False, count from revision_parts for done
    new_cnt = sum(1 for i in all_items if i.triage_status == "NEW")
    waiting_cnt = sum(1 for i in all_items if i.triage_status == "WAITING")
    review_col_cnt = sum(1 for i in all_items if i.triage_status == "READY_FOR_REVIEW")
    done_cnt = sum(1 for p in revision_parts if "|DONE|" in p)
    active_items = [i for i in all_items if i.triage_status != "DONE"]

    counts = InboxCountsOut(
        total_active=len(active_items),
        new=new_cnt,
        waiting=waiting_cnt,
        ready_for_review=review_col_cnt,
        done=done_cnt,
        arch=sum(1 for i in active_items if i.kind == "ARCH_GATE"),
        review=sum(1 for i in active_items if i.kind in ("TASK_REVIEW", "CODE_GATE")),
        paused_or_sd=sum(1 for i in active_items if i.kind in ("PAUSED_TASK", "AI_QUESTION", "SERVICE_DESK")),
    )

    revision_parts.sort()
    revision = hashlib.sha256("\n".join(revision_parts).encode("utf-8")).hexdigest()[:16]
    return all_items, counts, revision


def get_inbox_list(
    request,
    project_id: Optional[UUID] = None,
    include_completed: bool = False,
) -> InboxListOut:
    from .services import is_authenticated_human

    actor_username, actor_role = _resolve_actor(request)
    items, counts, revision = _collect_raw_inbox_items(
        actor_username=actor_username,
        actor_role=actor_role,
        actor_authenticated=is_authenticated_human(request),
        project_id=project_id,
        include_completed=include_completed,
        include_tickets=actor_role == "ADMIN",
    )
    return InboxListOut(
        revision=revision,
        generated_at=timezone.now(),
        counts=counts,
        items=items,
    )


def get_inbox_revision(request, project_id: Optional[UUID] = None) -> InboxRevisionOut:
    from .services import is_authenticated_human

    actor_username, actor_role = _resolve_actor(request)
    _, counts, revision = _collect_raw_inbox_items(
        actor_username=actor_username,
        actor_role=actor_role,
        actor_authenticated=is_authenticated_human(request),
        project_id=project_id,
        include_completed=True,
        include_tickets=actor_role == "ADMIN",
    )
    return InboxRevisionOut(revision=revision, total_active=counts.total_active)


@transaction.atomic
def transition_inbox_item(request, payload: InboxTransitionIn) -> InboxTransitionOut:
    from .services import is_authenticated_human

    actor_username, actor_role = _resolve_actor(request)
    history_name = actor_name(request)
    target_status = (payload.target_status or "").strip().upper()
    action = (payload.action or "").strip().upper()

    if action == "APPROVE":
        target_status = "DONE"

    if target_status not in VALID_TRIAGE_STATUSES:
        raise HttpError(400, f"Ungültiger Zielstatus '{target_status}'.")

    # Fetch full item list (including completed) to locate target item & current version
    all_items, _, _ = _collect_raw_inbox_items(
        actor_username=actor_username,
        actor_role=actor_role,
        actor_authenticated=is_authenticated_human(request),
        include_completed=True,
        include_tickets=True,
    )
    current_item = next((i for i in all_items if i.id == payload.item_id), None)
    if not current_item:
        raise HttpError(404, f"Posteingangs-Eintrag '{payload.item_id}' wurde nicht gefunden.")

    # Optimistic concurrency / stale check
    if payload.expected_version and payload.expected_version != current_item.version:
        raise HttpError(
            409,
            "Veralteter Stand – dieser Eintrag wurde zwischenzeitlich von einer anderen Person oder einem Worker geändert. Bitte aktualisieren.",
        )

    # Server-side RBAC / permission enforcement
    if target_status not in current_item.allowed_target_statuses:
        raise HttpError(
            403,
            current_item.permission_hint
            or f"Fehlende Berechtigung für Statuswechsel nach '{target_status}' (Rolle: {actor_role}).",
        )

    item_id = current_item.id
    kind = current_item.kind
    message = "Status aktualisiert."

    # Execute domain side effects based on item kind & target status
    if kind == "TASK_REVIEW" and current_item.task_id:
        task = Task.objects.select_for_update().get(id=current_item.task_id)
        if target_status == "DONE":
            task.status = "APPROVED"
            task.save(update_fields=["status", "updated_at"])
            message = f"Task {task.task_key or task.title} wurde auf FREIGEGEBEN gesetzt."
        elif task.status in ("APPROVED", "DONE") and target_status in ACTIVE_TRIAGE_STATUSES:
            task.status = "REVIEW"
            task.completed_at = None
            task.save(update_fields=["status", "completed_at", "updated_at"])
            message = f"Task {task.task_key or task.title} wieder in Review zurückgesetzt."

    elif kind == "ARCH_GATE" and current_item.thread_id:
        thread = ProjectThread.objects.select_related("project").select_for_update().get(id=current_item.thread_id)
        if target_status == "DONE":
            if thread.is_paused or (thread.project and thread.project.is_paused):
                raise HttpError(409, "Not-Aus aktiv: Pausierte Threads oder Projekte können nicht freigegeben werden.")
            review_gate.approve_architecture(thread, history_name)
            message = f"Architektur-Gate für '{thread.title}' freigegeben."

    elif kind == "CODE_GATE" and current_item.thread_id:
        thread = ProjectThread.objects.select_related("project").select_for_update().get(id=current_item.thread_id)
        if target_status == "DONE":
            if thread.is_paused or (thread.project and thread.project.is_paused):
                raise HttpError(409, "Not-Aus aktiv: Pausierte Threads oder Projekte können nicht freigegeben werden.")
            if not thread.arch_approved_by or not thread.arch_approved_at:
                raise HttpError(400, "Code-Review erfordert zuerst eine abgeschlossene Architektur-Freigabe.")
            same_person = is_same_person(thread.arch_approved_by, actor_username)
            if same_person and not review_gate.solo_mode_enabled():
                raise HttpError(
                    400,
                    f"Vier-Augen-Prinzip verletzt: Code-Review ({actor_username}) darf nicht durch dieselbe Person erfolgen wie die Architektur-Freigabe ({thread.arch_approved_by}). "
                    f"{review_gate.SOLO_HINT}",
                )
            thread.peer_reviewed_by = history_name
            thread.peer_reviewed_at = timezone.now()
            thread.phase = "DOCS_READY"
            thread.save(update_fields=["peer_reviewed_by", "peer_reviewed_at", "phase", "updated_at"])
            if same_person:
                review_gate.record_solo_review(thread)
            message = f"Code-Review-Gate für '{thread.title}' freigegeben."

    elif kind == "PAUSED_TASK" and current_item.task_id:
        task = Task.objects.select_for_update().get(id=current_item.task_id)
        if target_status == "DONE":
            task.is_paused = False
            task.save(update_fields=["is_paused", "updated_at"])
            message = f"Task {task.task_key or task.title} wurde fortgesetzt (Not-Aus aufgehoben)."
        elif not task.is_paused and target_status in ACTIVE_TRIAGE_STATUSES:
            task.is_paused = True
            task.save(update_fields=["is_paused", "updated_at"])
            message = f"Task {task.task_key or task.title} wieder pausiert."

    elif kind in ("MENTION", "SYSTEM_NOTICE"):
        if item_id.startswith("noti-"):
            noti_id = item_id.replace("noti-", "", 1)
            noti = Notification.objects.select_for_update().get(id=noti_id)
            if target_status == "DONE":
                noti.is_read = True
                noti.save(update_fields=["is_read"])
                message = "Eintrag als erledigt markiert."
            else:
                noti.is_read = False
                noti.save(update_fields=["is_read"])
        elif target_status == "DONE":
            message = "Hinweis quittiert."

    elif kind == "SERVICE_DESK" and current_item.ticket_id:
        sd = ServiceDeskTicket.objects.select_for_update().get(id=current_item.ticket_id)
        status_map = {
            "NEW": "NEW",
            "WAITING": "IN_ANALYSIS",
            "READY_FOR_REVIEW": "TASK_CREATED",
            "DONE": "RESOLVED",
        }
        sd.status = status_map[target_status]
        sd.save(update_fields=["status", "updated_at"])
        message = f"Service-Desk-Ticket {sd.external_ticket_id} auf Status '{sd.status}' gesetzt."

    elif kind == "PREVIEW_FEEDBACK" and current_item.preview_feedback_id is not None:
        from apps.ai_assistant.models_preview import PreviewFeedback

        fb = PreviewFeedback.objects.select_for_update().get(pk=current_item.preview_feedback_id)
        if fb.status in (PreviewFeedback.Status.ASSIGNED, PreviewFeedback.Status.TASK_CREATED):
            raise HttpError(409, "Bereits bearbeitetes Vorschau-Feedback kann nicht geändert werden.")
        if target_status == "DONE":
            fb.status = PreviewFeedback.Status.DISMISSED
            fb.needs_po_triage = True
            fb.resolved_by = history_name
            fb.resolved_at = timezone.now()
            fb.save(update_fields=["status", "needs_po_triage", "resolved_by", "resolved_at"])
            message = "Vorschau-Feedback ohne Zuordnung geschlossen."
        elif fb.status == PreviewFeedback.Status.DISMISSED:
            fb.status = PreviewFeedback.Status.AMBIGUOUS
            fb.resolved_by = ""
            fb.resolved_at = None
            fb.save(update_fields=["status", "resolved_by", "resolved_at"])
            message = "Vorschau-Feedback wieder zur Zuordnung geöffnet."

    # Persist triage state with incremented version
    triage_obj, created = InboxTriageState.objects.select_for_update().get_or_create(
        item_key=item_id,
        defaults={
            "triage_status": target_status,
            "assignee_username": current_item.assignee_username,
            "version": 1,
            "updated_by": history_name,
        },
    )
    if not created:
        triage_obj.triage_status = target_status
        triage_obj.version = triage_obj.version + 1
        triage_obj.updated_by = history_name
        triage_obj.save(update_fields=["triage_status", "version", "updated_by", "updated_at"])

    # Reload updated item & new revision
    refreshed_items, _, new_revision = _collect_raw_inbox_items(
        actor_username=actor_username,
        actor_role=actor_role,
        actor_authenticated=is_authenticated_human(request),
        include_completed=True,
        include_tickets=True,
    )
    updated_item = next((i for i in refreshed_items if i.id == item_id), None)
    if not updated_item:
        raise HttpError(500, "Aktualisierter Posteingangs-Eintrag konnte nicht geladen werden.")

    return InboxTransitionOut(
        success=True,
        message=message,
        revision=new_revision,
        item=updated_item,
    )
