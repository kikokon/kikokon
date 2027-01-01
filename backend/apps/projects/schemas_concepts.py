from datetime import datetime
from typing import Annotated, Any, Literal, Optional
from uuid import UUID

from ninja import Field, Schema

# TW-493-Übergang (entfernen ab 2027-06-30): alte IDs imac-* werden angenommen und beim Speichern
# auf worker-* umgestellt (config.legacy_names.canonical_profile_id).
ConceptProviderType = Literal[
    "worker-claude", "worker-agy", "worker-codex", "litellm", "imac-claude", "imac-agy", "imac-codex"
]


class ConceptCreateIn(Schema):
    project_id: UUID
    title: str = Field(..., min_length=1, max_length=200)
    objective: str = ""
    description: str = ""
    ai_provider: ConceptProviderType = "worker-claude"
    ai_model: str = Field("", max_length=160)


class ConceptMessageOut(Schema):
    id: UUID
    role: str
    author_name: str
    content: str
    model_name: str
    duration_ms: int
    summarized: bool
    created_at: datetime
    actions: list[dict[str, Any]] = []
    executed_actions: list[dict[str, Any]] = []


class ConceptSummaryOut(Schema):
    id: UUID
    thread_key: str
    project_id: UUID
    project_name: str
    title: str
    status: str
    ai_provider: str
    ai_model: str
    ai_model_resolved: str
    message_count: int
    plan_applied: bool
    archived: bool = False
    updated_at: datetime


class ConceptOut(ConceptSummaryOut):
    objective: str
    description: str
    documentation_markdown: str
    conversation_summary: str
    is_paused: bool
    project_has_repo: bool
    messages: list[ConceptMessageOut]
    plan_draft: dict[str, Any]
    plan_tasks: list[dict[str, Any]] = []
    use_repo_context: bool = True
    related_application_ids: list[str] = []
    context_paths: list[str] = []
    open_check_points: list[str] = []
    job: dict[str, Any] = {}
    situation_enabled: bool = False
    target_structure: str = ""


class ConceptMessageIn(Schema):
    text: str = Field(..., min_length=1, max_length=50000)
    # None = gespeicherte Einstellung des Konzepts verwenden; True/False wird am Konzept gemerkt
    use_repo_context: Optional[bool] = None


class ConceptRelatedIn(Schema):
    related_application_ids: list[UUID] = Field(default_factory=list, max_length=3)


class ConceptContextPathsIn(Schema):
    # Der Worker liest höchstens 8 Dateien je Runde
    paths: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=8)


class ConceptFileSearchOut(Schema):
    items: list[str]
    message: str = ""


class ConceptArchiveIn(Schema):
    archived: bool = True


class ConceptDocumentIn(Schema):
    documentation_markdown: str = Field("", max_length=400000)


class ConceptTargetStructureIn(Schema):
    target_structure: str = Field("", max_length=6000)


class ConceptSwitchModelIn(Schema):
    ai_provider: ConceptProviderType
    ai_model: str = Field("", max_length=160)
    reason: str = Field(..., min_length=3, max_length=500)


class ConceptDeriveIn(Schema):
    instructions: str = Field("", max_length=10000)


class ConceptPlanDraftIn(Schema):
    draft: dict[str, Any]


class ConceptCreatedThreadOut(Schema):
    id: UUID
    thread_key: str
    title: str
    position: Optional[int] = None
    task_count: int


class ConceptApplyOut(Schema):
    created_threads: list[ConceptCreatedThreadOut]
    concept: ConceptOut


class OrderIn(Schema):
    ids: list[UUID]


class NextTaskOut(Schema):
    task_id: Optional[UUID] = None
    task_key: str = ""
    title: str = ""
    position: Optional[int] = None
    blocked_task_ids: list[UUID] = []
    # Threads, auf die dieser Thread laut Konzeptplan noch wartet (dann ist kein Task dran)
    blocked_by_threads: list[dict] = []


class ConceptSituationIn(Schema):
    enabled: bool


class ConceptSituationPreviewOut(Schema):
    text: str


class ConceptActionIn(Schema):
    message_id: UUID
    index: int = Field(..., ge=0, le=50)


class ConceptActionOut(Schema):
    index: int
    ok: bool
    message: str
    actor: str = ""
    at: str = ""
    concept: ConceptOut
