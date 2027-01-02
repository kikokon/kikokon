from datetime import datetime, date
from uuid import UUID
from typing import Annotated, Optional, Literal, Any, Dict
from ninja import Schema, Field
from pydantic import field_validator
from apps.tasks.schemas import TaskKindIn
from .apex_fields import validate_apex_identifier, validate_source_dir, validate_tns_alias
from .models import ProjectStage
from .schemas_applications import ProjectApplicationLinkOut

ThreadStatusType = Literal["PLANNING", "ACTIVE", "IN_REVIEW", "COMPLETED", "PAUSED", "ARCHIVED"]
ThreadPhaseType = Literal["SPECIFICATION", "IN_DEVELOPMENT", "ARCH_APPROVAL", "PEER_REVIEW", "DOCS_READY", "COMPLETED"]
PriorityType = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
# Müssen Project.STATUS_CHOICES bzw. PORTFOLIO_PRIO_CHOICES entsprechen (Test: tests_project_save.py)
ProjectStatusType = Literal["IDEA", "PLANNING", "ACTIVE", "OPERATION", "ARCHIVED"]
PortfolioPrioType = Literal["LOW", "MEDIUM", "HIGH", "STRATEGIC"]
ReleaseStatusType = Literal["PLANNED", "READY", "DEPLOYED_TEST", "DEPLOYED_PROD"]
ReleaseKindType = Literal["FEATURE", "PATCH", "HOTFIX"]
TargetDateKindType = Literal["FIXED", "SOFT"]
StageRoleType = Literal["TEST", "PROD"]
DeployKindType = Literal["docker", "apex", "container"]
DummyTaskNumber = Annotated[int, Field(strict=True, gt=0)]


class ProjectStageOut(Schema):
    id: UUID
    name: str
    stage_type: str
    role: str = "TEST"
    dummy_mode: ProjectStage.DummyMode = ProjectStage.DummyMode.OFF
    dummy_task_numbers: list[int] = Field(default_factory=list)
    deployed_image: str = ""
    target_url: str
    docker_image: str
    portainer_webhook_url: str
    current_release_version: str = ""
    is_active: bool
    is_current: bool
    order: int
    deploy_kind: str = "docker"
    apex_tns_alias: str = ""
    apex_db_user: str = ""
    apex_workspace: str = ""
    apex_app_id: Optional[int] = None
    apex_parsing_schema: str = ""
    apex_source_dir: str = "apex"
    # Zugangsdaten nur als „gesetzt ja/nein“ – nie der Inhalt.
    apex_password_set: bool = False
    apex_wallet_set: bool = False
    apex_wallet_password_set: bool = False

    @staticmethod
    def resolve_apex_password_set(obj) -> bool:
        return bool(getattr(obj, "apex_password_enc", ""))

    @staticmethod
    def resolve_apex_wallet_set(obj) -> bool:
        return bool(getattr(obj, "apex_wallet_enc", ""))

    @staticmethod
    def resolve_apex_wallet_password_set(obj) -> bool:
        return bool(getattr(obj, "apex_wallet_password_enc", ""))


class ProjectThreadOut(Schema):
    id: UUID
    thread_number: Optional[int] = None
    thread_key: str = ""
    project_id: UUID
    title: str
    description: str
    objective: str
    status: str
    phase: str
    priority: str
    tags: list[str] = []
    is_paused: bool = False
    arch_approved_by: str = ""
    arch_approved_at: Optional[datetime] = None
    peer_reviewed_by: str = ""
    peer_reviewed_at: Optional[datetime] = None
    # Dieselbe Person hat Architektur und Code freigegeben (Einzelbetrieb, TW-796)
    peer_review_same_person: bool = False
    documentation_markdown: str = ""
    runbook_markdown: str = ""
    training_markdown: str = ""
    docs_generation_status: str = "IDLE"
    docs_generation_error: str = ""
    task_count: int = 0
    completed_task_count: int = 0
    # Nur CLOSED und WONT_DO; DONE zählt noch als offen (Filter „Abgeschlossen“ im Aufgabenboard)
    closed_task_count: int = 0
    thread_kind: str = "FEATURE"
    position: Optional[int] = None
    source_concept_id: Optional[UUID] = None
    blocked_by_ids: list[UUID] = []
    public_summary: str = ""
    public_handbook: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ProjectThreadIn(Schema):
    title: str
    description: str = ""
    objective: str = ""
    status: ThreadStatusType = "ACTIVE"
    phase: ThreadPhaseType = "SPECIFICATION"
    priority: PriorityType = "MEDIUM"
    tags: list[str] = []
    is_paused: bool = False
    documentation_markdown: str = ""
    runbook_markdown: str = ""
    training_markdown: str = ""
    # TW-510: Fehlt das Feld, bleibt der gespeicherte Text erhalten
    public_summary: Optional[str] = Field(default=None, max_length=600)
    public_handbook: Optional[bool] = None


class ThreadHandbook(Schema):
    public_handbook: bool


class ThreadDocsOut(Schema):
    thread_id: UUID
    title: str
    documentation_markdown: str
    runbook_markdown: str
    training_markdown: str = ""
    file_path: Optional[str] = None


class ProjectOut(Schema):
    id: UUID
    name: str
    short_key: str = ""
    description: str
    git_url: str
    repo_path: str = ""
    repo_path_hint: str = ""
    status: str
    portfolio_prio: str = "MEDIUM"
    allocated_budget_sp: int = 50
    used_sp: int = 0
    remaining_sp: int = 50
    budget_usage_percent: int = 0
    budget_threshold_warned: bool = False
    budget_reapproval_required: bool = False
    intake_customer_name: str = ""
    intake_needs_summary: str = ""
    target_objective: str
    architectural_rules: str
    verify_commands: str = ""
    test_scopes: dict = Field(default_factory=dict)
    is_self: bool
    is_paused: bool = False
    backend_tests_total: Optional[int] = None
    backend_tests_passed: Optional[int] = None
    backend_coverage_percent: Optional[float] = None
    frontend_tests_total: Optional[int] = None
    frontend_tests_passed: Optional[int] = None
    frontend_coverage_percent: Optional[float] = None
    coverage_target_percent: float = 80.0
    tests_commit_sha: str = ""
    tests_updated_at: Optional[datetime] = None
    sbom_components_total: Optional[int] = None
    sbom_vuln_critical: Optional[int] = None
    sbom_vuln_high: Optional[int] = None
    sbom_vuln_medium: Optional[int] = None
    sbom_vuln_low: Optional[int] = None
    sbom_license_issues: Optional[int] = None
    sbom_scanner: str = ""
    sbom_format: str = ""
    sbom_report_url: str = ""
    sbom_commit_sha: str = ""
    sbom_updated_at: Optional[datetime] = None
    sbom_has_components: bool = False
    stages: list[ProjectStageOut] = []
    threads: list[ProjectThreadOut] = []
    applications: list[ProjectApplicationLinkOut] = []


class ProjectTestMetricsIn(Schema):
    project_id: Optional[UUID] = None
    git_url: Optional[str] = None
    backend_tests_total: Optional[int] = None
    backend_tests_passed: Optional[int] = None
    backend_coverage_percent: Optional[float] = None
    frontend_tests_total: Optional[int] = None
    frontend_tests_passed: Optional[int] = None
    frontend_coverage_percent: Optional[float] = None
    coverage_target_percent: Optional[float] = None
    commit_sha: Optional[str] = None


class ProjectTestMetricsOut(Schema):
    success: bool
    project_id: UUID
    project_name: str
    backend_tests_total: Optional[int] = None
    backend_tests_passed: Optional[int] = None
    backend_coverage_percent: Optional[float] = None
    frontend_tests_total: Optional[int] = None
    frontend_tests_passed: Optional[int] = None
    frontend_coverage_percent: Optional[float] = None
    coverage_target_percent: float = 80.0
    tests_commit_sha: str = ""
    tests_updated_at: Optional[datetime] = None


class ProjectSbomMetricsIn(Schema):
    """Aggregierte SBOM-/Scan-Kennzahlen aus der CI (Trivy, Grype, JFrog Xray, ...).

    TW-470: Mit ``components`` (Name, Version, Typ, Lizenz, purl, license_issue, vulnerabilities[{id, severity}])
    speichert KIKokon die Liste und berechnet Komponentenzahl und CVE-Zahlen daraus. ``application_id``
    ordnet die Meldung einer Anwendung statt einem Projekt zu.
    """
    project_id: Optional[UUID] = None
    application_id: Optional[UUID] = None
    git_url: Optional[str] = None
    components: Optional[list[dict]] = Field(default=None, max_length=20000)
    scanner: str = Field(..., min_length=1, max_length=40)
    sbom_format: Optional[str] = Field(default=None, max_length=40)
    components_total: Optional[int] = Field(default=None, ge=0)
    vuln_critical: Optional[int] = Field(default=None, ge=0)
    vuln_high: Optional[int] = Field(default=None, ge=0)
    vuln_medium: Optional[int] = Field(default=None, ge=0)
    vuln_low: Optional[int] = Field(default=None, ge=0)
    license_issues: Optional[int] = Field(default=None, ge=0)
    report_url: Optional[str] = Field(default=None, max_length=500)
    commit_sha: Optional[str] = None


class ProjectSbomMetricsOut(Schema):
    success: bool
    project_id: Optional[UUID] = None
    project_name: str = ""
    application_id: Optional[UUID] = None
    application_name: str = ""
    sbom_has_components: bool = False
    sbom_components_total: Optional[int] = None
    sbom_vuln_critical: Optional[int] = None
    sbom_vuln_high: Optional[int] = None
    sbom_vuln_medium: Optional[int] = None
    sbom_vuln_low: Optional[int] = None
    sbom_license_issues: Optional[int] = None
    sbom_scanner: str = ""
    sbom_format: str = ""
    sbom_report_url: str = ""
    sbom_commit_sha: str = ""
    sbom_updated_at: Optional[datetime] = None


class SbomVulnerabilityOut(Schema):
    id: str
    severity: str


class SbomComponentOut(Schema):
    name: str
    version: str = ""
    type: str = ""
    license: str = ""
    purl: str = ""
    license_issue: Optional[bool] = None
    vulnerabilities: list[SbomVulnerabilityOut] = []


class SbomComponentsOut(Schema):
    """TW-470: Gespeicherte SBOM-Komponentenliste eines Projekts oder einer Anwendung."""
    owner_kind: str
    owner_id: UUID
    owner_name: str
    commit_sha: str = ""
    scanner: str = ""
    sbom_format: str = ""
    updated_at: Optional[datetime] = None
    has_document: bool = False
    components: list[SbomComponentOut] = []


class ProjectIn(Schema):
    name: str
    description: str = ""
    git_url: str = ""
    repo_path: str = ""
    status: ProjectStatusType = "ACTIVE"
    portfolio_prio: PortfolioPrioType = "MEDIUM"
    allocated_budget_sp: int = Field(default=50, ge=0, le=10000)
    intake_customer_name: str = ""
    intake_needs_summary: str = ""
    target_objective: str = ""
    architectural_rules: str = ""
    # None = nicht mitgeschickt: bestehender Wert bleibt (ältere Clients kennen das Feld nicht)
    verify_commands: Optional[str] = Field(default=None, max_length=4000)
    test_scopes: Optional[dict] = None
    short_key: Optional[str] = Field(default=None, max_length=50)
    is_paused: bool = False


# F-01: Vorhaben-Intake mit KI
class IntakeChatRequest(Schema):
    customer_name: str = ""
    user_message: str
    history: list[dict] = []


class IntakeChatResponse(Schema):
    ai_reply: str
    extracted_title: Optional[str] = None
    extracted_needs: Optional[str] = None
    extracted_objective: Optional[str] = None
    suggested_budget_sp: int = 20
    is_ready_for_conversion: bool = False


class ConvertIntakeRequest(Schema):
    project_name: str
    customer_name: str
    needs_summary: str
    target_objective: str
    portfolio_prio: str = "MEDIUM"
    allocated_budget_sp: int = 25


# F-20: Lastenheft-Upload & KI-Strukturanalyse
class SpecificationUploadRequest(TaskKindIn):
    document_title: str
    document_text: str
    suggested_prio: str = "HIGH"


class SpecificationAnalysisThread(Schema):
    title: str
    objective: str
    description: str
    priority: str = "HIGH"
    estimated_sp: int = 8
    sample_tasks: list[str] = []


class SpecificationAnalysisResponse(Schema):
    project_id: UUID
    project_name: str
    document_title: str
    executive_summary: str
    extracted_technical_requirements: list[str]
    identified_threads: list[SpecificationAnalysisThread]
    total_suggested_sp: int
    created_threads_count: int




class ProjectStageIn(Schema):
    name: str
    stage_type: str = "dev"
    role: Optional[StageRoleType] = None
    dummy_mode: ProjectStage.DummyMode = ProjectStage.DummyMode.OFF
    dummy_task_numbers: list[DummyTaskNumber] = Field(default_factory=list)
    deployed_image: str = ""
    target_url: str = ""
    docker_image: str = ""
    portainer_webhook_url: str = ""
    is_active: bool = True
    order: int = 0
    deploy_kind: Optional[DeployKindType] = None
    apex_tns_alias: Optional[str] = None
    apex_db_user: Optional[str] = None
    apex_workspace: Optional[str] = None
    apex_app_id: Optional[int] = Field(None, ge=0, le=2_147_483_647)
    apex_parsing_schema: Optional[str] = None
    apex_source_dir: Optional[str] = None

    @field_validator("apex_tns_alias")
    @classmethod
    def _tns_alias(cls, v):
        return None if v is None else validate_tns_alias(v)

    @field_validator("apex_db_user", "apex_workspace", "apex_parsing_schema")
    @classmethod
    def _identifier(cls, v):
        return None if v is None else validate_apex_identifier(v)

    @field_validator("apex_source_dir")
    @classmethod
    def _source_dir(cls, v):
        return None if v is None else validate_source_dir(v)


class StageDeployOut(Schema):
    success: bool
    message: str
    stage_name: str
    project_name: str


class ReleaseTaskSummaryOut(Schema):
    id: UUID
    title: str
    status: str
    category: str
    forgejo_issue_number: Optional[int] = None
    forgejo_pr_url: str = ""
    forgejo_pr_number: Optional[int] = None
    forgejo_pr_merged: bool = False
    task_key: str = ""
    release_position: Optional[int] = None
    # TW-337: Offene Vorgänger (TaskLink oder blockierender Thread), die im Release erst später kommen
    order_conflicts: list[str] = []


class ProjectPagedOut(Schema):
    total: int
    limit: int
    offset: int
    items: list[dict]


class ProjectReleaseIn(Schema):
    version: str = ""
    title: str
    order: Optional[int] = Field(default=None, ge=0, le=10000)
    target_date: Optional[date] = None
    goal: str = ""
    target_date_kind: TargetDateKindType = "FIXED"
    constraints: str = ""
    target_structure: str = Field("", max_length=6000)
    process_diagram: str = Field("", max_length=20000)
    target_branch: str = "main"
    base_release_id: Optional[UUID] = None
    release_kind: ReleaseKindType = "FEATURE"
    git_tag: str = ""
    release_notes_user: str = ""
    task_ids: list[UUID] = Field(default_factory=list)


class ReleaseAssignVersionIn(Schema):
    bump_type: Literal["MAJOR", "MINOR", "PATCH"] = "MINOR"
    custom_version: Optional[str] = None


class ReleaseSemverPreviewOut(Schema):
    current_highest: str
    next_patch: str
    next_minor: str
    next_major: str
    # Version im Code des Stands, der auf Prod ginge; leer ohne Versionsdatei
    code_version: str = ""


class ProjectReleaseUpdateIn(Schema):
    version: Optional[str] = None
    title: Optional[str] = None
    order: Optional[int] = Field(default=None, ge=0, le=10000)
    target_date: Optional[date] = None
    goal: Optional[str] = None
    target_date_kind: Optional[TargetDateKindType] = None
    constraints: Optional[str] = None
    target_structure: Optional[str] = Field(None, max_length=6000)
    process_diagram: Optional[str] = Field(None, max_length=20000)
    target_branch: Optional[str] = None
    base_release_id: Optional[UUID] = None
    status: Optional[ReleaseStatusType] = None
    release_kind: Optional[ReleaseKindType] = None
    release_notes_user: Optional[str] = None
    git_tag: Optional[str] = None
    prod_commit_sha: Optional[str] = Field(None, pattern=r"^([0-9a-fA-F]{40}|[0-9a-fA-F]{64})?$")


class ReleaseStageDeploymentOut(Schema):
    stage_id: UUID
    stage_name: str
    stage_role: str = ""
    status: str = "UNVERIFIED"
    source_image_refs: dict[str, str] = {}
    image_refs: dict[str, str] = {}
    deployed_image: str = ""
    deployed_at: datetime
    worker_update: dict = {}


class ProjectReleaseOut(Schema):
    id: UUID
    project_id: Optional[UUID] = None
    application_id: Optional[UUID] = None
    release_kind: str = "FEATURE"
    version: str
    title: str
    order: Optional[int] = None
    target_date: Optional[date] = None
    goal: str = ""
    target_date_kind: str = "FIXED"
    constraints: str = ""
    target_structure: str = ""
    process_diagram: str = ""
    target_branch: str = "main"
    base_release_id: Optional[UUID] = None
    stage_deployments: list[ReleaseStageDeploymentOut] = []
    delete_block_reason: str = ""
    status: str
    release_notes_user: str = ""
    # TW-418: Änderungsinfo zum Bericht, gesichertes Diagramm und Stand der KI-Nacherzeugung
    release_notes_updated_by: str = ""
    release_notes_updated_at: Optional[datetime] = None
    history_diagram: str = ""
    history_captured_at: Optional[datetime] = None
    history_generation_status: str = "NONE"
    git_tag: str = ""
    unnumbered_promote_by: str = ""
    forgejo_milestone_id: Optional[int] = None
    deployed_test_at: Optional[datetime] = None
    deployed_prod_at: Optional[datetime] = None
    prod_commit_sha: str = ""
    rollback: Dict[str, Any] = {}
    backmerge: dict = {}
    tasks_total: int = 0
    tasks_merged: int = 0
    tasks_done: int = 0
    tasks: list[ReleaseTaskSummaryOut] = []
    # TW-337: Stand der gespeicherten Reihenfolge (für PUT …/order) und Konfliktwarnungen
    order_version: str = ""
    order_warnings: list[str] = []
    created_at: datetime
    updated_at: datetime


class ReleaseHistoryArtifactsIn(Schema):
    """TW-418: Bericht und Diagramm per KI erzeugen; vorhandene nur mit ausdrücklicher Bestätigung ersetzen."""
    overwrite: bool = False


class ReleaseOrderIn(Schema):
    """TW-337: Vollständige Reihenfolge aller Tasks des Releases plus der zuletzt geladene Stand."""
    task_ids: list[UUID]
    order_version: str = Field(..., min_length=1, max_length=64)


class ReleaseAssignTasksIn(Schema):
    task_ids: list[UUID]
    # TW-227: "add" ergänzt nur (Standard für API/Skript/KI), "replace" setzt die Liste exakt (Auswahldialog)
    mode: Literal["add", "replace"] = "add"


class ReleaseAssignTasksOut(ProjectReleaseOut):
    added_task_keys: list[str] = []
    removed_task_keys: list[str] = []


class UrgentChangeIn(Schema):
    task_id: UUID
    action: str = Field(..., max_length=10)
    version: str = Field("", max_length=50)
    title: str = Field("", max_length=200)


class ReleaseMergeTaskOut(Schema):
    task_id: UUID
    pr_number: int | None


class ReleaseMergeSkippedOut(ReleaseMergeTaskOut):
    reason: str
    message: str


class ReleaseMergeOut(Schema):
    release_id: UUID
    merged: list[ReleaseMergeTaskOut]
    skipped: list[ReleaseMergeSkippedOut]


class ReleaseGateOut(Schema):
    """Lage vor Merge und Promote: PR-Stand je Task, „Merge freigeben“ und erlaubte Stages mit Grund."""

    release_id: UUID
    is_active: bool
    inactive_reason: str = ""
    target_branch: str = "main"
    merge_allowed: bool
    merge_block_reason: str = ""
    mergeable_count: int = 0
    tasks: list[dict] = []
    stages: list[dict] = []
    backmerge: dict = {}


class ReleaseDeployIn(Schema):
    stage_id: UUID
    mark_tasks_done: bool = False
    close_tasks: bool = False
    without_version: bool = Field(default=False, description="Bestätigt den Promote eines Entwurfs ohne Versionsnummer")
    deployed_image: Optional[str] = Field(
        default=None, deprecated=True, description="Kompatibilitätsfeld. Der Server ermittelt den Image-Stand.",
    )


class ReleaseDeployOut(Schema):
    success: bool
    message: str
    release_version: str
    release_status: str
    stage_name: str
    # CONFIRMED, UNVERIFIED (ohne Digest-Nachweis), WAITING_FOR_BUILD oder FAILED
    outcome: str = ""


class ProjectForgejoSyncOut(Schema):
    success: bool
    message: str
    issues_created: int
    issues_imported: int
    issues_closed: int = 0
    wiki_pages_synced: int
    milestones_synced: int = 0
    warnings: list[str] = []

