from datetime import datetime
from typing import List, Optional
from uuid import UUID
from ninja import Schema


class UserSummaryOut(Schema):
    id: int
    username: str
    display_name: str
    role: str
    avatar_color: str


class CommentIn(Schema):
    content: str
    author_name: str = ""  # Kompatibilitätsfeld; die Identität ermittelt der Server.
    task_id: Optional[UUID] = None
    thread_id: Optional[UUID] = None
    # HINWEIS, ANWEISUNG oder VORPRUEFUNG; leer = automatisch (Frage an einen KI-Agenten = Vorprüfung)
    kind: str = ""


class CommentUpdateIn(Schema):
    content: str
    kind: Optional[str] = None


class CommentOut(Schema):
    id: UUID
    task_id: Optional[UUID] = None
    thread_id: Optional[UUID] = None
    author_name: str
    is_ai_agent: bool
    agent_name: str
    content: str
    kind: str = "HINWEIS"
    mentioned_usernames: List[str] = []
    created_at: datetime

    @staticmethod
    def resolve_kind(obj):
        if obj.kind == "ANWEISUNG" and (not obj.author_authenticated or obj.is_ai_agent):
            return "HINWEIS"
        return obj.kind


class NotificationOut(Schema):
    id: UUID
    actor_name: str
    title: str
    message: str
    link_url: str
    is_read: bool
    created_at: datetime

from typing import Dict, Any


# --- F-08: Collaboration Widgets ---

class CollaborationWidgetIn(Schema):
    thread_id: Optional[UUID] = None
    task_id: Optional[UUID] = None
    widget_type: str = "CHECKLIST"
    title: str
    content_data: Dict[str, Any] = {}
    author_name: str = ""  # leer = Standard-Benutzer aus den Systemeinstellungen


class CollaborationWidgetOut(Schema):
    id: UUID
    thread_id: Optional[UUID] = None
    task_id: Optional[UUID] = None
    widget_type: str
    title: str
    content_data: Dict[str, Any]
    author_name: str
    created_at: datetime
    updated_at: datetime


# --- F-10: Rollenspezifischer Dokumentations-Pool ---

class RoleDocPoolIn(Schema):
    role_type: str
    title: str
    guidelines_markdown: str
    is_global_default: bool = True
    version: str = "1.0.0"


class RoleDocPoolOut(Schema):
    id: UUID
    role_type: str
    title: str
    guidelines_markdown: str
    is_global_default: bool
    version: str
    created_at: datetime
    updated_at: datetime


# --- F-09: Zentrale Schnittstellen-Mockups ---

class SharedInterfaceMockupIn(Schema):
    name: str
    endpoint_path: str
    http_method: str = "GET"
    description: str = ""
    request_schema_sample: Dict[str, Any] = {}
    mock_response_data: Dict[str, Any] = {}
    response_status_code: int = 200
    is_active: bool = True


class SharedInterfaceMockupOut(Schema):
    id: UUID
    name: str
    endpoint_path: str
    http_method: str
    description: str
    request_schema_sample: Dict[str, Any]
    mock_response_data: Dict[str, Any]
    response_status_code: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


# --- TW-66: Team-Inbox Kanban & Triage ---

class PreviewFeedbackOptionOut(Schema):
    task_id: str
    task_key: str
    title: str
    is_candidate: bool = False


class InboxItemOut(Schema):
    id: str
    kind: str
    triage_status: str
    title: str
    subtitle: str
    detail: str
    priority: str
    target_route: str
    project_id: Optional[str] = None
    project_name: Optional[str] = None
    thread_id: Optional[str] = None
    thread_key: str = ""
    thread_title: Optional[str] = None
    task_id: Optional[str] = None
    task_key: str = ""
    ticket_id: Optional[str] = None
    ticket_key: str = ""
    assignee_username: str = ""
    assignee_display: str = ""
    assignee_type: str = "HUMAN"
    source_status: str = ""
    version: str
    created_at: datetime
    updated_at: datetime
    can_transition: bool = True
    can_approve: bool = False
    allowed_target_statuses: List[str] = []
    requires_confirmation_for: List[str] = []
    # Strukturierte KI-Rückfrage („Wartet auf Antwort“): Antwort über /automation/questions/{id}/answer
    question_id: Optional[str] = None
    answer_options: List[str] = []
    can_answer: bool = False
    # Mehrdeutiges Vorschau-Feedback: Zuordnung über /preview-shares/feedback/{id}/assign
    preview_feedback_id: Optional[int] = None
    preview_feedback_screenshot_url: Optional[str] = None
    preview_feedback_stories: List[PreviewFeedbackOptionOut] = []
    preview_feedback_ai_status: Optional[str] = None
    preview_feedback_ai_task_id: Optional[str] = None
    preview_feedback_ai_task_key: Optional[str] = None
    preview_feedback_ai_task_title: Optional[str] = None
    preview_feedback_ai_reason: Optional[str] = None
    can_assign_feedback: bool = False
    permission_hint: str = ""
    primary_action_label: Optional[str] = None


class InboxCountsOut(Schema):
    total_active: int = 0
    new: int = 0
    waiting: int = 0
    ready_for_review: int = 0
    done: int = 0
    arch: int = 0
    review: int = 0
    paused_or_sd: int = 0


class InboxListOut(Schema):
    revision: str
    generated_at: datetime
    counts: InboxCountsOut
    items: List[InboxItemOut]


class InboxRevisionOut(Schema):
    revision: str
    total_active: int


class InboxTransitionIn(Schema):
    item_id: str
    target_status: str
    action: Optional[str] = None
    expected_version: Optional[str] = None


class InboxTransitionOut(Schema):
    success: bool
    message: str
    revision: str
    item: InboxItemOut
