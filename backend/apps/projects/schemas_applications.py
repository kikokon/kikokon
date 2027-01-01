from datetime import date, datetime
from typing import Any, Literal, Optional
from uuid import UUID
from ninja import Field, Schema
from pydantic import model_validator
from .models_applications import Application

ReleaseKindLiteral = Literal["FEATURE", "PATCH", "HOTFIX"]

ServiceTypeLiteral = Literal[
    "APPLICATION",
    "MODULE",
    "FIREWALL",
    "SERVER",
    "NETWORK",
    "WAF",
    "IDP",
    "CERTIFICATE",
    "DATABASE",
    "DEVICE",
    "OTHER",
]
LifecycleStatusLiteral = Literal[
    "IN_DEVELOPMENT",
    "ON_TEST",
    "IN_OPERATION",
    "PHASE_OUT",
    "RETIRED",
]
CriticalityLiteral = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
ApplicationOriginLiteral = Literal["MANUAL", "IMPORT", "AI_LEARNED", "CMDB"]
DependencyKindLiteral = Literal["USES", "EMBEDS", "RUNS_ON", "PROTECTED_BY", "AUTHENTICATES_VIA"]
DependencyStatusLiteral = Literal["PROPOSED", "CONFIRMED", "REJECTED"]
DependencyOriginLiteral = Literal["MANUAL", "IMPORT", "THREAD", "INCIDENT", "LOG", "CODE"]


class EapBuildSuggestion(Schema):
    tool: Literal["gradle", "maven"] = "gradle"
    java: Literal[8, 11, 17, 21] = 17
    server: Literal["eap", "tomcat", "wildfly"] = "eap"
    version: str | None = Field(default=None, max_length=20, pattern=r"^[0-9]+\.[0-9]+(\.[0-9]+)?$")

    @model_validator(mode="after")
    def check_target(self):
        if self.version is None:
            return self
        major, minor = map(int, self.version.split(".")[:2])
        if self.server == "eap" and not (major == 8 or (major, minor) == (7, 4)):
            raise ValueError("EAP 7.4 oder 8.x wählen.")
        if self.server == "eap" and major == 8 and self.java == 8:
            raise ValueError("EAP 8 benötigt mindestens Java 11.")
        if self.server == "tomcat" and major != 9:
            raise ValueError("Für javax Tomcat 9 wählen.")
        return self


class EapBuild(EapBuildSuggestion):
    version: str = Field(max_length=20, pattern=r"^[0-9]+\.[0-9]+(\.[0-9]+)?$")


class ApplicationIn(Schema):
    eap_build: EapBuild | None = None
    name: str = Field(..., min_length=1, max_length=150)
    short_key: str = Field(default="", max_length=50)
    description: str = ""
    dummy_profile: Application.DummyProfile = Application.DummyProfile.NONE
    simulator_ha_url: str = Field(default="", max_length=500)
    design_guide_id: Optional[UUID] = None
    implementation_template_id: Optional[UUID] = None
    service_type: ServiceTypeLiteral = "APPLICATION"
    lifecycle_status: LifecycleStatusLiteral = "IN_DEVELOPMENT"
    criticality: CriticalityLiteral = "MEDIUM"
    business_owner: str = Field(default="", max_length=150)
    technical_owner: str = Field(default="", max_length=150)
    git_url: str = ""
    repo_path: str = Field(default="", max_length=500)
    handbook_url: str = ""
    external_id: str = Field(default="", max_length=120)
    origin: ApplicationOriginLiteral = "MANUAL"


class ApplicationUpdateIn(Schema):
    eap_build: EapBuild | None = None
    name: Optional[str] = Field(default=None, min_length=1, max_length=150)
    short_key: Optional[str] = Field(default=None, max_length=50)
    description: Optional[str] = None
    dummy_profile: Application.DummyProfile = Application.DummyProfile.NONE
    simulator_ha_url: Optional[str] = Field(default=None, max_length=500)
    design_guide_id: Optional[UUID] = None
    implementation_template_id: Optional[UUID] = None
    service_type: Optional[ServiceTypeLiteral] = None
    lifecycle_status: Optional[LifecycleStatusLiteral] = None
    criticality: Optional[CriticalityLiteral] = None
    business_owner: Optional[str] = Field(default=None, max_length=150)
    technical_owner: Optional[str] = Field(default=None, max_length=150)
    git_url: Optional[str] = None
    repo_path: Optional[str] = Field(default=None, max_length=500)
    handbook_url: Optional[str] = None
    external_id: Optional[str] = Field(default=None, max_length=120)
    origin: Optional[ApplicationOriginLiteral] = None


class ApplicationOut(Schema):
    eap_build: EapBuild | None = None
    id: UUID
    name: str
    short_key: str = ""
    description: str = ""
    dummy_profile: Application.DummyProfile = Application.DummyProfile.NONE
    simulator_ha_url: str = ""
    design_guide_id: Optional[UUID] = None
    design_guide_name: str = ""
    implementation_template_id: Optional[UUID] = None
    implementation_template_name: str = ""
    service_type: str
    lifecycle_status: str
    criticality: str
    business_owner: str = ""
    technical_owner: str = ""
    git_url: str = ""
    repo_path: str = ""
    handbook_url: str = ""
    external_id: str = ""
    origin: str
    project_count: int = 0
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
    public_roadmap: bool = False
    created_at: datetime
    updated_at: datetime


class ApplicationDependencyIn(Schema):
    source_id: UUID
    target_id: UUID
    kind: DependencyKindLiteral = "USES"
    embedded_version: str = Field(default="", max_length=50)
    description: str = ""
    status: DependencyStatusLiteral = "CONFIRMED"
    origin: DependencyOriginLiteral = "MANUAL"
    evidence: list[dict[str, Any]] = Field(default_factory=list)


class ApplicationDependencyStatusIn(Schema):
    status: DependencyStatusLiteral


class ApplicationDependencyOut(Schema):
    id: UUID
    source_id: UUID
    source_name: str
    target_id: UUID
    target_name: str
    kind: str
    embedded_version: str = ""
    description: str = ""
    status: str
    origin: str
    evidence: list[dict[str, Any]] = []
    last_seen_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class ApplicationDependenciesOut(Schema):
    outgoing: list[ApplicationDependencyOut]
    incoming: list[ApplicationDependencyOut]


class ProjectApplicationLinkOut(Schema):
    id: UUID
    name: str
    lifecycle_status: str
    is_primary: bool


class ProjectApplicationLinksIn(Schema):
    application_ids: list[UUID] = Field(default_factory=list)
    primary_id: Optional[UUID] = None


class InventoryMarkdownImportIn(Schema):
    markdown_text: str = Field(..., min_length=1)
    dry_run: bool = False


class InventoryMarkdownImportOut(Schema):
    created: int
    updated: int
    dependencies: int
    applications_found: int
    dry_run: bool


class ForgejoInventorySyncIn(Schema):
    git_url: Optional[str] = None
    file_path: Optional[str] = None
    dry_run: bool = False


class ForgejoInventorySyncOut(InventoryMarkdownImportOut):
    source_git_url: str
    source_file: str


class ApplicationReleaseIn(Schema):
    version: str = ""
    title: str
    order: Optional[int] = Field(default=None, ge=0, le=10000)
    target_date: Optional[date] = None
    goal: str = ""
    target_date_kind: Literal["FIXED", "SOFT"] = "FIXED"
    constraints: str = ""
    target_structure: str = Field("", max_length=6000)
    target_branch: str = "main"
    base_release_id: Optional[UUID] = None
    release_kind: ReleaseKindLiteral = "PATCH"
    project_id: Optional[UUID] = None
    release_notes_user: str = ""
    git_tag: str = ""
    task_ids: list[UUID] = Field(default_factory=list)


class ApplicationProjectUsageSliceOut(Schema):
    project_id: Optional[UUID] = None
    project_name: str
    prompts_count: int = 0
    runs_count: int = 0
    tokens: Optional[int] = 0
    duration_ms: int = 0
    estimated_cost_eur: Optional[float] = 0.0
    story_points_total: int = 0
    story_points_done: int = 0


class ApplicationInvolvedProjectOut(Schema):
    project_id: UUID
    project_name: str
    status: str


class ApplicationLifecycleUsageOut(Schema):
    application_id: UUID
    application_name: str
    from_date: Optional[date] = None
    to_date: Optional[date] = None
    total_prompts: int = 0
    total_runs: int = 0
    total_tasks_with_ai: int = 0
    total_tokens: Optional[int] = 0
    total_duration_ms: int = 0
    avg_duration_ms: int = 0
    estimated_cost_eur: Optional[float] = 0.0
    last_activity_at: Optional[datetime] = None
    total_story_points: int = 0
    completed_story_points: int = 0
    releases_count: int = 0
    patch_releases_count: int = 0
    backend_tests_total: Optional[int] = None
    backend_tests_passed: Optional[int] = None
    backend_coverage_percent: Optional[float] = None
    frontend_tests_total: Optional[int] = None
    frontend_tests_passed: Optional[int] = None
    frontend_coverage_percent: Optional[float] = None
    sbom_components_total: Optional[int] = None
    sbom_vuln_critical: Optional[int] = None
    sbom_vuln_high: Optional[int] = None
    sbom_vuln_medium: Optional[int] = None
    sbom_vuln_low: Optional[int] = None
    sbom_scanner: str = ""
    # TW-470: Herkunft der SBOM-Kennzahlen (Anwendung selbst oder Hauptprojekt) und ob eine Liste gespeichert ist
    sbom_source_kind: str = ""
    sbom_source_id: Optional[UUID] = None
    sbom_has_components: bool = False
    by_person: list[dict[str, Any]] = Field(default_factory=list)
    by_model: list[dict[str, Any]] = Field(default_factory=list)
    by_purpose: list[dict[str, Any]] = Field(default_factory=list)
    by_project: list[ApplicationProjectUsageSliceOut] = Field(default_factory=list)
    involved_projects: list[ApplicationInvolvedProjectOut] = Field(default_factory=list)
