from datetime import datetime
from typing import List, Optional
from uuid import UUID
from ninja import Schema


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
