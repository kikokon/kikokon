"""API für Container-Stages (TW-205): Konfiguration, verschlüsselte Secrets, Aufträge.

Schreibende Aufrufe liegen wie alle anderen hinter dem Schreibschutz (`config.auth`).
Secrets kommen nur hinein, nie heraus („gesetzt ja/nein“, Variablennamen).
"""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import File, Form, Router, Schema, UploadedFile
from ninja.errors import HttpError
from config.auth import ROLE_ADMIN, ROLES_OPS_PO_ARCH_ADMIN, ROLES_PO_ADMIN, allow_roles, require_roles

from . import container, secret_box, services_container
from .apex_fields import WALLET_MAX_BYTES
from .models import ProjectRelease, ProjectStage
from .models_container import ContainerJob
from .services_release_deploy import INACTIVE_STAGE_REASON
from config.actor import actor_name

router = Router(tags=["Container-Stages"])


class ContainerJobOut(Schema):
    id: UUID
    stage_id: UUID
    kind: str
    status: str
    commit_sha: str = ""
    image_ref: str = ""
    running_digest: str = ""
    health_status: str = ""
    smoke_status: str = ""
    failed_step: str = ""
    steps: List[Dict[str, Any]] = []
    diagnosis: Dict[str, Any] = {}
    message: str = ""
    restored_previous: bool = False
    migration_status: str = ""
    schema_version: str = ""
    db_check: Dict[str, Any] = {}
    release_id: Optional[UUID] = None
    triggered_by: str = ""
    created_at: datetime
    finished_at: Optional[datetime] = None


class ContainerStageOut(Schema):
    stage_id: UUID
    deploy_kind: str
    role: str
    target_url: str = ""
    runtime: str
    ssh_host: str = ""
    ssh_port: int = 22
    ssh_user: str = ""
    ssh_host_key: str = ""
    image_repository: str = ""
    platform: str = "linux/amd64"
    container_name: str = ""
    network: str = ""
    host_port: int = 8080
    container_port: int = 8080
    health_path: str = ""
    db_health_path: str = ""
    env_vars: Dict[str, str] = {}
    db_jdbc_url: str = ""
    db_user: str = ""
    migrate_command: str = ""
    smoke_routes: List[str] = []
    health_timeout_seconds: int = 180
    db_migration_user: str = ""
    db_expected_service: str = ""
    db_schema: str = ""
    db_required_privileges: List[str] = []
    db_required_privileges_effective: List[str] = []
    db_tool_image: str = ""
    db_schema_version: str = ""
    db_migration_password_set: bool = False
    db_check_missing: str = ""
    secrets_key_configured: bool
    private_key_set: bool = False
    db_password_set: bool = False
    db_wallet_set: bool = False
    db_wallet_filename: str = ""
    registry_base_url: str = ""
    registry_username: str = ""
    registry_token_set: bool = False
    smoke_user: str = ""
    smoke_password_set: bool = False
    registry_effective: str = ""
    publish_localhost_only: bool = False
    smoke_rollback: bool = True
    secret_env_keys: List[str] = []
    secrets_updated_at: Optional[datetime] = None
    current_image_ref: str = ""
    previous_image_ref: str = ""
    health_status: str = ""
    health_checked_at: Optional[datetime] = None
    missing: List[str] = []
    ready: bool = False
    dummy_mode: str = "off"
    dummy_task_numbers: List[int] = []
    dummy_flags: str = ""
    jobs: List[ContainerJobOut] = []


class ContainerConfigIn(Schema):
    confirm_credential_targets: bool = False
    runtime: Optional[str] = None
    ssh_host: Optional[str] = None
    ssh_port: Optional[int] = None
    ssh_user: Optional[str] = None
    ssh_host_key: Optional[str] = None
    image_repository: Optional[str] = None
    platform: Optional[str] = None
    container_name: Optional[str] = None
    network: Optional[str] = None
    host_port: Optional[int] = None
    container_port: Optional[int] = None
    health_path: Optional[str] = None
    db_health_path: Optional[str] = None
    env_vars: Optional[Dict[str, str]] = None
    db_jdbc_url: Optional[str] = None
    db_user: Optional[str] = None
    migrate_command: Optional[str] = None
    smoke_routes: Optional[List[str]] = None
    health_timeout_seconds: Optional[int] = None
    db_migration_user: Optional[str] = None
    db_expected_service: Optional[str] = None
    db_schema: Optional[str] = None
    db_required_privileges: Optional[List[str]] = None
    db_tool_image: Optional[str] = None
    registry_base_url: Optional[str] = None
    registry_username: Optional[str] = None
    publish_localhost_only: Optional[bool] = None
    smoke_rollback: Optional[bool] = None


def _stage(stage_id: UUID) -> ProjectStage:
    return get_object_or_404(ProjectStage.objects.select_related("project", "application"), id=stage_id)


def _status(stage: ProjectStage) -> Dict[str, Any]:
    return {**container.stage_status(stage), "jobs": services_container.latest_jobs(stage)}


@router.get("/stages/{stage_id}", response=ContainerStageOut)
def get_container_stage(request, stage_id: UUID):
    """Konfiguration und letzte Läufe einer Container-Stage – Secrets nur als „gesetzt ja/nein“."""
    return _status(_stage(stage_id))


@router.put("/stages/{stage_id}", response=ContainerStageOut)
@allow_roles(ROLE_ADMIN, message="Container-Konfiguration erfordert ADMIN.")
def update_container_stage(request, stage_id: UUID, payload: ContainerConfigIn):
    require_roles(request, {"ADMIN"}, "Container-Konfiguration erfordert ADMIN.")
    stage = _stage(stage_id)
    try:
        container.update_config(stage, payload.dict(exclude_none=True))
    except (TypeError, ValueError) as exc:
        raise HttpError(400, str(exc))
    return _status(stage)


@router.post("/stages/{stage_id}/secrets", response=ContainerStageOut)
@allow_roles(ROLE_ADMIN, message="Container-Secrets erfordern ADMIN.")
def set_container_secrets(
    request,
    stage_id: UUID,
    private_key: str = Form(""),
    db_password: str = Form(""),
    migration_password: str = Form(""),
    secret_env_name: str = Form(""),
    secret_env_value: str = Form(""),
    registry_token: str = Form(""),
    smoke_user: str = Form(""),
    smoke_password: str = Form(""),
    smoke_clear: bool = Form(False),
    wallet: Optional[UploadedFile] = File(None),
):
    """SSH-Deploy-Schlüssel, DB-Passwort, Passwort des Migrationsbenutzers, Registry-Token der Stage, eine Secret-Variable
    (leerer Wert löscht sie), Smoke-Zugang (TW-278, smoke_clear entfernt ihn) oder Wallet verschlüsselt speichern."""
    require_roles(request, {"ADMIN"}, "Container-Secrets erfordern ADMIN.")
    stage = _stage(stage_id)
    wallet_bytes = None
    if wallet is not None:
        if (wallet.size or 0) > WALLET_MAX_BYTES:
            raise HttpError(400, "Die Wallet-Datei ist zu groß (höchstens 1 MB).")
        wallet_bytes = wallet.read(WALLET_MAX_BYTES + 1)
    secret_env = {secret_env_name.strip(): secret_env_value} if secret_env_name.strip() else None
    try:
        container.store_secrets(stage, private_key=private_key or None, db_password=db_password or None,
                                migration_password=migration_password or None, secret_env=secret_env,
                                wallet_bytes=wallet_bytes, wallet_filename=getattr(wallet, "name", "") or "",
                                registry_token=registry_token or None, smoke_user=smoke_user or None,
                                smoke_password=smoke_password or None, smoke_clear=smoke_clear)
    except secret_box.SecretsKeyMissing as exc:
        raise HttpError(409, str(exc))
    except secret_box.SecretDecryptError as exc:
        raise HttpError(409, str(exc))
    except ValueError as exc:
        raise HttpError(400, str(exc))
    return _status(stage)


@router.delete("/stages/{stage_id}/secrets", response=ContainerStageOut)
@allow_roles(ROLE_ADMIN, message="Container-Secrets erfordern ADMIN.")
def delete_container_secrets(request, stage_id: UUID):
    require_roles(request, {"ADMIN"}, "Container-Secrets erfordern ADMIN.")
    stage = _stage(stage_id)
    container.clear_secrets(stage)
    return _status(stage)


def _start_stage(request, stage: ProjectStage, kind: str):
    try:
        job = services_container.start(stage, kind, actor=actor_name(request))
    except services_container.ContainerJobError as exc:
        raise HttpError(exc.status, str(exc))
    return 202, services_container.serialize(job)


def _start(request, stage_id: UUID, kind: str):
    return _start_stage(request, _stage(stage_id), kind)


@router.post("/stages/{stage_id}/check", response={202: ContainerJobOut})
@allow_roles(ROLES_OPS_PO_ARCH_ADMIN)
def check_container_stage(request, stage_id: UUID):
    """„Verbindung prüfen“: SSH mit geprüftem Hostschlüssel und Laufzeit (asynchron)."""
    return _start(request, stage_id, "CHECK")


@router.post("/stages/{stage_id}/rollback", response={202: ContainerJobOut})
@allow_roles(ROLES_PO_ADMIN, message="Rollback einer Container-Stage erfordert PRODUCT_OWNER oder ADMIN.")
def rollback_container_stage(request, stage_id: UUID):
    """Vorherigen Stand (Digest) wiederherstellen – mit Health-Check und auf TEST mit Smoke-Test."""
    stage = _stage(stage_id)
    if not stage.is_active:
        raise HttpError(409, INACTIVE_STAGE_REASON)
    return _start_stage(request, stage, "ROLLBACK")


@router.get("/jobs/{job_id}", response=ContainerJobOut)
def get_container_job(request, job_id: UUID, screenshot: bool = False):
    services_container.expire_stale()
    return services_container.serialize(get_object_or_404(ContainerJob, id=job_id), with_screenshot=screenshot)


@router.get("/releases/{release_id}/jobs", response=List[ContainerJobOut])
def release_container_jobs(request, release_id: UUID):
    """Container-Läufe eines Releases samt Health, Smoke-Test und Diagnose (jüngste zuerst)."""
    rel = get_object_or_404(ProjectRelease, id=release_id)
    services_container.expire_stale()
    return [services_container.serialize(j) for j in rel.container_jobs.select_related("stage")[:20]]
