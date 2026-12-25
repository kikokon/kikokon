from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID
from ninja import Field, Schema


class OllamaStatusOut(Schema):
    is_online: bool
    base_url: str
    default_model: str
    available_models: List[str]
    error: Optional[str] = None


class PromptExecuteIn(Schema):
    task_id: Optional[UUID] = None
    user_prompt: str
    system_prompt: Optional[str] = ""
    model: Optional[str] = None
    purpose: str = "CUSTOM"


class PromptExecuteOut(Schema):
    id: UUID
    model: str
    response: str
    duration_ms: int
    tokens_used: int
    status_ok: bool
    error: Optional[str] = None


class GenerateYamlIn(Schema):
    task_id: Optional[UUID] = None
    instruction: str
    snippet_type: str = "HA_AUTOMATION"
    device_context: Optional[str] = ""
    model: Optional[str] = None


class GenerateYamlOut(Schema):
    log_id: UUID
    model: str
    raw_response: str
    extracted_yaml: str
    is_valid_yaml: bool
    validation_errors: List[str]
    parsed_keys: List[str]
    duration_ms: int


class PromptLogOut(Schema):
    id: UUID
    task_id: Optional[UUID]
    thread_id: Optional[UUID] = None
    thread_title: str = ""
    model_name: str
    prompt_purpose: str
    system_prompt: str
    user_prompt: str
    response_text: str
    tokens_used: int
    duration_ms: int
    created_at: datetime

    @staticmethod
    def resolve_thread_title(obj) -> str:
        thread = getattr(obj, "thread", None)
        return thread.title if thread else ""


class PromptLogSummaryOut(Schema):
    id: UUID
    task_id: Optional[UUID]
    thread_id: Optional[UUID] = None
    thread_title: str = ""
    model_name: str
    prompt_purpose: str
    prompt_preview: str
    tokens_used: int
    duration_ms: int
    created_at: datetime


class PromptLogPagedOut(Schema):
    total: int
    limit: int
    offset: int
    items: List[PromptLogSummaryOut]
    available_models: List[str] = []
    available_purposes: List[str] = []


class PromptCleanupOut(Schema):
    deleted_count: int
    retention_days: int
    duration_ms: Optional[int] = None
    created_at: Optional[datetime] = None


class ExecutionStep(Schema):
    index: int
    step_type: str  # CONTEXT_LOAD, ANALYSIS, CODE_GEN, VALIDATION, AUDIT, COMPLETED
    title: str
    detail: str
    code_snippet: Optional[str] = None
    status: str = "SUCCESS"  # SUCCESS, WARNING, FAILED


class AgentExecutionRunOut(Schema):
    id: UUID
    task_id: Optional[UUID] = None
    title: str
    model_name: str
    skill_used: str
    status: str
    summary: str
    steps: List[dict] = []
    total_tokens: int
    total_duration_ms: int
    created_at: datetime
    started_at: Optional[datetime] = None
    phase: str = ""
    cli_outcome: str = ""
    cli_exit_code: Optional[int] = None
    worktree_has_changes: Optional[bool] = None
    include_comments: Optional[bool] = None
    changed_files_count: Optional[int] = None
    test_evidence: str = ""
    # TW-507: Zwischenfälle des Laufs
    incidents: List[dict] = []
    incidents_acknowledged_at: Optional[datetime] = None
    incidents_acknowledged_by: str = ""
    incident_followup_task_id: Optional[UUID] = None
    incident_followup_task_key: str = ""
    has_open_incidents: bool = False
    incident_followup: Optional[dict] = None

    @staticmethod
    def resolve_incident_followup_task_key(obj) -> str:
        task = getattr(obj, "incident_followup_task", None) if getattr(obj, "incident_followup_task_id", None) else None
        return getattr(task, "task_key", "") or "" if task is not None else ""

    @staticmethod
    def resolve_has_open_incidents(obj) -> bool:
        from apps.ai_assistant.incidents import has_open_incidents

        return has_open_incidents(obj)

    @staticmethod
    def resolve_incident_followup(obj) -> Optional[dict]:
        from apps.ai_assistant.incidents import followup_suggestion

        if not getattr(obj, "incidents", None) or getattr(obj, "incident_followup_task_id", None):
            return None
        return followup_suggestion(obj)


class IncidentFollowupIn(Schema):
    title: str = Field(..., min_length=3, max_length=200)
    description: str = Field("", max_length=20000)


class AgentRunResolveIn(Schema):
    status: str = "SUCCESS"
    summary: Optional[str] = None


class ClaudeAuditIn(Schema):
    target_name: str
    code_content: str
    context_description: Optional[str] = ""
    task_id: Optional[UUID] = None
    preferred_cli: Optional[str] = None  # "agy" | "claude" | "gemini"


class ClaudeAuditOut(Schema):
    configured: bool
    auditor: str
    verdict: str  # APPROVED, WARNING, BLOCKED
    risk_score: Optional[int] = 1
    summary: Optional[str] = ""
    findings: Optional[List[str]] = []
    raw_response: Optional[str] = ""
    error: Optional[str] = None


class WorkerStatusOut(Schema):
    is_awake: bool
    host: str
    mac: str
    host_reachable: bool = False
    agent_reachable: bool = False
    status_detail: str = ""
    cpu_temp_c: float = 0.0
    idle_minutes: int = 0
    idle_threshold_minutes: int = 15
    agy_installed: bool = True
    claude_installed: bool = True
    claude_version: str = ""
    claude_authenticated: bool = False
    claude_auth_info: str = ""
    gemini_installed: bool = True
    gemini_version: str = ""
    gemini_authenticated: bool = False
    gemini_auth_info: str = ""
    agy_version: str = ""
    codex_installed: bool = True
    codex_version: str = ""
    jdk_version: str = ""
    node_version: str = ""
    agent_version: str = ""
    agent_commit: str = ""
    protocol_version: str = ""
    capabilities: List[str] = []


class HelpChatMessageIn(Schema):
    role: str
    text: str


class HelpChatImageIn(Schema):
    name: str = "screenshot.png"
    data_url: str


class HelpChatIn(Schema):
    message: str
    username: str = ""  # leer = Standard-Benutzer aus den Systemeinstellungen
    model_target: str = "agy"  # "agy" | "claude" | "codex" | "ollama" | "litellm"
    current_route: str = ""
    current_page_title: str = ""
    current_dialog: str = ""
    history: List[HelpChatMessageIn] = []
    images: List[HelpChatImageIn] = []


class HelpChatOut(Schema):
    reply: str
    model: str
    duration_ms: int = 0
    project_name: str = "KIKokon"


class WorkerActionOut(Schema):
    success: bool
    is_awake: bool
    message: str
    status: WorkerStatusOut


class WorktreeStatusOut(Schema):
    supported: bool = False
    exists: bool = False
    branch: str = ""
    base_branch: str = ""
    worktree_path: str = ""
    build_profile: Optional[str] = None
    build_profile_error: str = ""
    has_changes: bool = False
    changed_files: List[str] = []
    diff_stat: str = ""
    diff: str = ""
    diff_truncated: bool = False
    message: str = ""


class WorktreeApproveIn(Schema):
    commit_message: Optional[str] = None
    build_check: str = ""


class WorktreeMergeIn(Schema):
    allow_pending_ci: bool = False
    override_stage3: bool = False
    override_reason: str = ""
    # Repo ohne CI-Status und ohne bestandenen Prüflauf: bewusst trotzdem mergen (mit Begründung)
    accept_no_evidence: bool = False
    no_evidence_reason: str = ""


class WorktreeActionOut(Schema):
    success: bool
    message: str
    merge_commit_sha: Optional[str] = None
    branch: Optional[str] = None
    base_branch: Optional[str] = None
    pushed: bool = False
    build_check: str = ""
    pr_number: Optional[int] = None
    pr_url: Optional[str] = None


class PrPreviewOut(Schema):
    status: str
    message: str


class SecretFindingOut(Schema):
    commit: str = ""
    commit7: str = ""
    file: str = ""
    line: Optional[int] = None
    rule: str = ""
    value: str = "***"  # nie der gefundene Wert (TW-514)


class AuditFindingOut(Schema):
    ecosystem: str = ""
    package: str = ""
    version: str = ""
    severity: str = ""
    ids: List[str] = []
    fix: str = ""


class CiLogExcerptOut(Schema):
    """Auszug aus dem Log des fehlgeschlagenen CI-Jobs (TW-514), Werte maskiert."""
    kind: str = "generic"
    job: str = ""
    secret_findings: List[SecretFindingOut] = []
    audit_findings: List[AuditFindingOut] = []
    lines: List[str] = []
    history_only: Optional[bool] = None
    error: str = ""


class SecretScanOut(Schema):
    """Fund des Vorab-Secret-Scans am Worker (TW-514): current = aktueller Stand, history = früherer Commit."""
    state: str = ""
    findings: List[SecretFindingOut] = []


class CiDetailsOut(Schema):
    sha: str = ""
    sha7: str = ""
    checked_at: str = ""
    failed_job: str = ""
    failed_jobs: List[str] = []
    run_url: str = ""
    previous_sha: str = ""
    previous_sha7: str = ""
    same_as_last_failure: Optional[bool] = None
    stand_label: str = ""
    log_excerpt: Optional[CiLogExcerptOut] = None


class WorktreePrOut(Schema):
    exists: bool
    number: Optional[int] = None
    url: str = ""
    state: str = ""
    merged: bool = False
    mergeable: Optional[bool] = None
    ci_state: str = "none"
    ci_description: str = ""
    ci_details: Optional[CiDetailsOut] = None
    preview: Optional[PrPreviewOut] = None
    apex_preview_available: bool = False
    apex_preview: Optional[Dict[str, Any]] = None
    # Nachweis bei Repos ohne CI (Prüflauf im Worktree), siehe verify_runs.evidence_state
    verify: Optional[Dict[str, Any]] = None
    message: str = ""


class WorkerModelOut(Schema):
    id: str
    label: str


class WorkerModelsOut(Schema):
    cli: str
    models: List[WorkerModelOut] = []
    # Modell aus der Config-Datei der CLI: gilt, wenn das Profil keines nennt
    default: str = ""
    # False: Worker schläft oder der Agent kann noch keine Modellwahl
    supported: bool = True
    error: str = ""


class WorkerProfileTestOut(Schema):
    success: bool
    run_id: Optional[UUID] = None
    error: Optional[str] = None


class WorkerExecuteIn(Schema):
    cli: str = "default"  # configured profile id or legacy adapter name
    prompt: str
    timeout_sec: int = 1200
    auto_wake: bool = True
    async_mode: bool = False
    task_id: Optional[UUID] = None
    project_id: Optional[UUID] = None
    use_repo_context: bool = False
    use_isolated_worktree: bool = True
    cwd: Optional[str] = None
    agent_skill: Optional[str] = None
    allow_refinement_skill: bool = False
    # TW-513: Kommentare des Tasks als Prompt-Kontext (fehlt → nein)
    include_comments: bool = False


class WorkerExecuteOut(Schema):
    success: bool
    cli: str
    model: str
    output: str
    duration_ms: int
    error: Optional[str] = None
    worktree: Optional[WorktreeStatusOut] = None
    effective_skill: Optional[str] = None
    skill_guard_warning: Optional[str] = None
    run_id: Optional[UUID] = None
    status: Optional[str] = None


class ProjectAiPersonUsageOut(Schema):
    person: str
    prompts_count: int
    runs_count: int
    total_count: int
    tokens: int
    duration_ms: int
    estimated_cost_eur: float


class ProjectAiModelUsageOut(Schema):
    model_name: str
    count: int
    tokens: int
    duration_ms: int
    estimated_cost_eur: float


class ProjectAiPurposeUsageOut(Schema):
    purpose: str
    count: int
    tokens: int
    duration_ms: int


class ProjectAiUsageOut(Schema):
    project_id: UUID
    project_name: str
    total_prompts: int
    total_runs: int
    total_tasks_with_ai: int
    total_tokens: int
    total_duration_ms: int
    avg_duration_ms: int
    estimated_cost_eur: float
    last_activity_at: Optional[datetime] = None
    by_person: List[ProjectAiPersonUsageOut]
    by_model: List[ProjectAiModelUsageOut]
    by_purpose: List[ProjectAiPurposeUsageOut]



class WorktreePreviewSlotOut(Schema):
    slug: str = ""
    branch: str = ""
    mode: str = "static"
    fe_port: int = 0
    be_port: Optional[int] = None
    sim_port: Optional[int] = None
    preview_url: str = ""
    backend_url: str = ""
    simulator_kind: str = ""
    simulator_url: str = ""
    simulator_scenarios: List[str] = Field(default_factory=list)
    dummy_flags: str = "*"
    created_at: Optional[float] = None
    last_accessed_at: Optional[float] = None
    expires_at: Optional[float] = None


class WorktreePreviewCapacityOut(Schema):
    static_used: int = 0
    static_max: int = 6
    static_ttl_hours: int = 48
    backend_used: int = 0
    backend_max: int = 1
    backend_ttl_hours: int = 4


class WorktreePreviewOut(Schema):
    supported: bool = True
    success: bool = True
    running: bool = False
    active_for_task: bool = False
    slug: str = ""
    branch: str = ""
    mode: str = ""
    preview_url: str = ""
    backend_url: str = ""
    simulator_kind: str = ""
    simulator_url: str = ""
    simulator_scenarios: List[str] = Field(default_factory=list)
    message: str = ""
    evicted_slugs: List[str] = Field(default_factory=list)
    slots: List[WorktreePreviewSlotOut] = Field(default_factory=list)
    capacity: Optional[WorktreePreviewCapacityOut] = None
