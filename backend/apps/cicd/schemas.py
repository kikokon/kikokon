from datetime import datetime
from typing import List, Optional
from uuid import UUID
from ninja import Field, Schema


class BuildWebhookIn(Schema):
    commit_sha: str
    application_id: Optional[UUID] = None
    project_id: Optional[UUID] = None
    self_build: bool = False
    commit_message: Optional[str] = ""
    branch: Optional[str] = "main"
    workflow_name: Optional[str] = "CI/CD Pipeline"
    status: str = "SUCCESS"  # PENDING, IN_PROGRESS, SUCCESS, FAILURE
    deployed_to_pi: Optional[bool] = False
    image_tag: Optional[str] = ""
    failed_job: Optional[str] = ""
    run_url: Optional[str] = ""
    duration_seconds: Optional[int] = 0
    task_ids: Optional[List[UUID]] = []


class JobFailureIn(Schema):
    """Gescheiterter CI-Job samt Log-Ende (scripts/ci_report_failure.py)."""
    repository: str = Field(max_length=200, pattern=r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
    commit_sha: str = Field(pattern=r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
    job: str = Field(min_length=1, max_length=200)
    log: str = Field(max_length=400_000)
    pr_number: Optional[int] = Field(default=None, ge=1, le=2_147_483_647)
    run_url: str = Field(default="", max_length=500)


class JobFailureOut(Schema):
    stored: bool
    failed_tests: int


class BuildRunOut(Schema):
    id: UUID
    application_id: Optional[UUID] = None
    project_id: Optional[UUID] = None
    commit_sha: str
    commit_message: str
    branch: str
    workflow_name: str
    status: str
    deployed_to_pi: bool
    image_tag: str
    failed_job: str = ""
    run_url: str = ""
    duration_seconds: int
    task_count: int = 0
    created_at: datetime
    updated_at: datetime


class PipelineStatusOut(Schema):
    latest_build: Optional[BuildRunOut] = None
    total_builds: int
    success_rate_percent: int
    current_commit_sha: str
    is_deployed: bool
    backend_build: str = ""


class MainBuildStatusOut(Schema):
    latest_main_build: Optional[BuildRunOut] = None
    latest_main_failed: bool = False
    staging_commit_sha: str = ""
    staging_commit_sha7: str = ""
    main_head_sha: str = ""
    main_head_sha7: str = ""
    staging_diverges: bool = False
    can_restart_main_build: bool = False
    restart_in_flight: bool = False
    last_dispatch_run_url: str = ""
    forgejo_error: str = ""


class StageReleaseShareOut(Schema):
    version: str
    title: str = ""
    contained: int
    total: int


class StageVersionOut(Schema):
    """Einordnung von :staging zu den Versionen; leere Felder heißen „nicht belegbar“."""
    staging_commit_sha: str = ""
    base_version: str = ""
    base_on_prod: bool = False
    exact: bool = False
    change_count: int = 0
    change_unit: str = ""  # PR | COMMIT
    releases: List[StageReleaseShareOut] = []
    build_state: str = ""  # RUNNING | FAILED | NONE, leer: :staging ist aktuell oder unbekannt
    runner_waiting: str = ""  # Hinweis auf Jobs, die zu lange auf einen Runner warten
    stage_update_failed: bool = False  # :staging ist gebaut, die Teststage läuft aber noch auf dem alten Stand
    stage_update_url: str = ""


class MainBuildRestartIn(Schema):
    application_id: Optional[UUID] = None
    project_id: Optional[UUID] = None


class MainBuildRestartOut(Schema):
    success: bool
    message: str
    run_url: str = ""
    dispatched_at: str = ""


class DeployResultOut(Schema):
    success: bool
    message: str
    status_code: Optional[int] = None
