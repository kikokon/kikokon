from datetime import datetime
from typing import List, Optional, Any, Dict, Literal
from uuid import UUID
from ninja import Schema, Field
from .models import Task

TaskStatusType = Literal["TODO", "REFINEMENT", "IN_PROGRESS", "REVIEW", "APPROVED", "BLOCKED", "DONE", "CLOSED", "WONT_DO"]
TaskLinkType = Literal["BLOCKS", "RELATES_TO", "DUPLICATES"]
TaskPriorityType = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
# Muss alle Task.CATEGORY_CHOICES enthalten (Test prüft das), sonst lehnt die API Kategorien aus der Oberfläche mit 422 ab.
TaskCategoryType = Literal[
    "FEATURE_FULLSTACK",
    "BUGFIX",
    "BACKEND_SERVICE",
    "FRONTEND_UI",
    "KUBERNETES_DEVOPS",
    "DATABASE_MIGRATION",
    "SECURITY_COMPLIANCE",
    "HOME_ASSISTANT",
    "ESPHOME",
    "NODE_RED",
    "HARDWARE",
    "DOCKER_INFRA",
    "GENERAL",
]


# --- Code Snippet Schemas ---
class CodeSnippetIn(Schema):
    snippet_type: str = "HA_AUTOMATION"
    title: str
    code_content: str


class CodeSnippetUpdateIn(Schema):
    snippet_type: Optional[str] = None
    title: Optional[str] = None
    code_content: Optional[str] = None


class CodeSnippetOut(Schema):
    id: UUID
    task_id: UUID
    snippet_type: str
    title: str
    code_content: str
    is_valid_yaml: bool
    validation_errors: List[str]
    created_at: datetime
    updated_at: datetime


# --- YAML Validation Schemas ---
class YamlValidationRequest(Schema):
    code_content: str
    snippet_type: str = "GENERIC_YAML"


class YamlValidationResponse(Schema):
    is_valid: bool
    errors: List[str]
    parsed_keys: List[str]
    details: Dict[str, Any]


# --- Task Schemas ---
TaskKindType = Literal["UMSETZUNG", "PRUEFUNG"]


class TaskPendingLinkIn(Schema):
    """Beziehung, die direkt beim Anlegen eines Tasks mit entsteht (aus Sicht des neuen Tasks)."""

    other_task_id: UUID
    # BLOCKED_BY = „hängt ab von“: gespeichert wird die Gegenrichtung, der andere Task blockiert den neuen
    relation: Literal["BLOCKS", "BLOCKED_BY", "RELATES_TO", "DUPLICATES"] = "RELATES_TO"


class TaskKindIn(Schema):
    task_kind: TaskKindType = "UMSETZUNG"


class TaskIn(TaskKindIn):
    title: str
    # Abhängigkeiten und Beziehungen, die gleich mit angelegt werden (höchstens 30)
    pending_links: List[TaskPendingLinkIn] = Field(default_factory=list, max_length=30)
    description: str = ""
    status: TaskStatusType = "TODO"
    ui_phase: Task.UiPhase = Task.UiPhase.NONE
    dummy_state: dict[str, Any] = Field(default_factory=dict)
    priority: TaskPriorityType = "MEDIUM"
    category: TaskCategoryType = "BACKEND_SERVICE"
    required_skill: str = "none"
    device_target: str = ""
    tags: List[str] = []
    is_for_developer: bool = False
    is_paused: bool = False
    story_points: int = Field(default=1, ge=0, le=100)
    project_id: Optional[UUID] = None
    application_id: Optional[UUID] = None
    thread_id: Optional[UUID] = None
    target_stage_id: Optional[UUID] = None
    release_id: Optional[UUID] = None


class TaskUpdateIn(Schema):
    title: Optional[str] = None
    description: Optional[str] = None
    task_kind: Optional[TaskKindType] = None
    status: Optional[TaskStatusType] = None
    ui_phase: Task.UiPhase = Task.UiPhase.NONE
    dummy_state: dict[str, Any] = Field(default_factory=dict)
    priority: Optional[TaskPriorityType] = None
    category: Optional[TaskCategoryType] = None
    required_skill: Optional[str] = None
    device_target: Optional[str] = None
    tags: Optional[List[str]] = None
    is_for_developer: Optional[bool] = None
    is_paused: Optional[bool] = None
    story_points: Optional[int] = Field(default=None, ge=0, le=100)
    project_id: Optional[UUID] = None
    application_id: Optional[UUID] = None
    thread_id: Optional[UUID] = None
    target_stage_id: Optional[UUID] = None
    release_id: Optional[UUID] = None


class TaskLinkOut(Schema):
    id: UUID
    direction: Literal["OUTGOING", "INCOMING"]
    link_type: TaskLinkType
    relation_label: str
    related_task_id: UUID
    related_task_key: str = ""
    related_task_title: str
    related_task_status: str
    created_at: datetime


class TaskOut(Schema):
    id: UUID
    task_number: Optional[int] = None
    task_key: str = ""
    title: str
    description: str
    task_kind: str = "UMSETZUNG"
    status: str
    ui_phase: Task.UiPhase = Task.UiPhase.NONE
    dummy_state: dict[str, Any] = Field(default_factory=dict)
    # Die Überschneidungsprüfung läuft; bei konfliktfreiem Ergebnis wechselt der Task selbst nach „In Bearbeitung“.
    start_pending: bool = False
    priority: str
    category: str
    required_skill: str = "none"
    device_target: str
    tags: List[str]
    is_for_developer: bool = False
    is_paused: bool = False
    has_active_ai_run: bool = False
    active_ai_run_id: Optional[UUID] = None
    has_ai_result: bool = False
    story_points: int = 1
    position: Optional[int] = None
    release_position: Optional[int] = None
    release_order_conflicts: List[str] = []
    plan_key: str = ""
    plan_step: Optional[int] = None
    completed_at: Optional[datetime] = None
    snippet_count: int = 0
    prompt_count: int = 0
    project_id: Optional[UUID] = None
    project_name: Optional[str] = None
    application_id: Optional[UUID] = None
    application_name: Optional[str] = None
    has_repo: bool = False
    thread_id: Optional[UUID] = None
    thread_title: Optional[str] = None
    thread_key: str = ""
    thread_status: str = ""
    links: List[TaskLinkOut] = []
    target_stage_id: Optional[UUID] = None
    target_stage_name: Optional[str] = None
    release_id: Optional[UUID] = None
    release_version: Optional[str] = None
    forgejo_issue_number: Optional[int] = None
    forgejo_issue_url: str = ""
    forgejo_pr_url: str = ""
    forgejo_pr_number: Optional[int] = None
    forgejo_pr_merged: bool = False
    refined_at_commit: str = ""
    created_at: datetime
    updated_at: datetime


class RunTokenUsageOut(Schema):
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cache_read_tokens: Optional[int] = None
    cache_write_tokens: Optional[int] = None
    total_tokens: Optional[int] = None


class RunUsageSummaryOut(Schema):
    model: Optional[str] = None
    duration_ms: Optional[int] = None
    usage: RunTokenUsageOut


class LastRunNoticeOut(Schema):
    status: str
    cli_outcome: str
    message: str
    worktree_has_changes: Optional[bool] = None
    timeout_minutes: Optional[int] = None


class TaskDetailOut(Schema):
    id: UUID
    task_number: Optional[int] = None
    task_key: str = ""
    title: str
    description: str
    task_kind: str = "UMSETZUNG"
    status: str
    ui_phase: Task.UiPhase = Task.UiPhase.NONE
    dummy_state: dict[str, Any] = Field(default_factory=dict)
    priority: str
    category: str
    required_skill: str = "none"
    device_target: str
    tags: List[str]
    is_for_developer: bool = False
    is_paused: bool = False
    has_active_ai_run: bool = False
    active_ai_run_id: Optional[UUID] = None
    has_ai_result: bool = False
    last_run_usage: Optional[RunUsageSummaryOut] = None
    last_run_notice: Optional[LastRunNoticeOut] = None
    story_points: int = 1
    completed_at: Optional[datetime] = None
    project_id: Optional[UUID] = None
    application_id: Optional[UUID] = None
    application_name: Optional[str] = None
    has_repo: bool = False
    thread_id: Optional[UUID] = None
    thread_title: Optional[str] = None
    target_stage_id: Optional[UUID] = None
    release_id: Optional[UUID] = None
    release_position: Optional[int] = None
    release_order_conflicts: List[str] = []
    forgejo_issue_number: Optional[int] = None
    forgejo_issue_url: str = ""
    forgejo_pr_url: str = ""
    forgejo_pr_number: Optional[int] = None
    forgejo_pr_merged: bool = False
    refined_at_commit: str = ""
    snippets: List[CodeSnippetOut]
    created_at: datetime
    updated_at: datetime


class TaskLinkIn(Schema):
    target_task_id: UUID
    link_type: TaskLinkType = "RELATES_TO"


class TaskAttachmentOut(Schema):
    id: UUID
    task_id: Optional[UUID] = None
    thread_id: Optional[UUID] = None
    ticket_id: Optional[UUID] = None
    filename: str
    content_type: str
    size_bytes: int
    url: str
    created_at: datetime


class TaskReleaseOptionOut(Schema):
    project_id: Optional[UUID] = None
    application_id: Optional[UUID] = None
    """TW-341: Release als Filteroption im Aufgabenboard (Projekt- oder Anwendungsrelease)."""
    id: UUID
    version: str
    title: str
    status: str
    scope: Literal["PROJECT", "APPLICATION"]
    scope_name: str
    label: str


class TaskPagedOut(Schema):
    total: int
    limit: int
    offset: int
    items: List[TaskOut]


class TaskDuplicateIn(Schema):
    target_project_id: Optional[UUID] = None
    target_thread_id: Optional[UUID] = None
    include_snippets: bool = True
    title: Optional[str] = None



class TaskFreshnessOut(Schema):
    stale: bool = False
    changed_files: List[str] = []
    since_commit: str = ""
    main_commit: str = ""
    message: str = ""
