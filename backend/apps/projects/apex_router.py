"""API für APEX-Stages (TW-177): Zugangsdaten hinterlegen, Bereitschaft abfragen.

Schreibende Aufrufe liegen wie alle anderen hinter dem Schreibschutz (Phase 7.1, `config.auth`).
"""
from datetime import datetime
from typing import Any, Dict, Optional
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import File, Form, Router, Schema, UploadedFile
from ninja.errors import HttpError

from . import apex, secret_box, services_apex
from .apex_fields import WALLET_MAX_BYTES
from .models import ProjectStage
from .models_apex import ApexJob
from .services_release_deploy import INACTIVE_STAGE_REASON
from config.auth import ROLE_ADMIN, ROLES_OPS_PO_ARCH_ADMIN, ROLES_PO_ADMIN, allow_roles
from config.actor import actor_name

router = Router(tags=["APEX"])


class ApexStageStatusOut(Schema):
    stage_id: UUID
    deploy_kind: str
    secrets_key_configured: bool
    password_set: bool
    wallet_set: bool
    wallet_password_set: bool
    wallet_filename: str = ""
    wallet_aliases: list[str] = []
    without_wallet: bool = False
    credentials_updated_at: Optional[datetime] = None
    missing: list[str] = []
    ready: bool = False
    test_user: str = ""
    test_password_set: bool = False
    smoke_ready: bool = False
    jobs: Dict[str, Optional["ApexJobOut"]] = {}


class ApexJobOut(Schema):
    id: UUID
    stage_id: UUID
    kind: str
    status: str
    commit_sha: str = ""
    message: str = ""
    output: str = ""
    result: Dict[str, Any] = {}
    triggered_by: str = ""
    created_at: datetime
    finished_at: Optional[datetime] = None


class ApexCommitIn(Schema):
    commit: str = ""


ApexStageStatusOut.model_rebuild()


def _status(stage: ProjectStage) -> Dict[str, Any]:
    return {**apex.stage_status(stage), "jobs": services_apex.latest_jobs(stage)}


@router.get("/stages/{stage_id}", response=ApexStageStatusOut)
def get_apex_stage(request, stage_id: UUID):
    """Stand der APEX-Angaben einer Stage – Zugangsdaten nur als „gesetzt ja/nein“."""
    return _status(get_object_or_404(ProjectStage, id=stage_id))


@router.post("/stages/{stage_id}/credentials", response=ApexStageStatusOut)
@allow_roles(ROLE_ADMIN, message="APEX-Zugangsdaten darf nur Administrator (ADMIN) speichern.")
def set_apex_credentials(
    request,
    stage_id: UUID,
    db_password: str = Form(""),
    wallet_password: str = Form(""),
    test_user: str = Form(""),
    test_password: str = Form(""),
    wallet: Optional[UploadedFile] = File(None),
):
    """DB-Passwort, Wallet-ZIP und Wallet-Passwort verschlüsselt speichern (leere Teile bleiben unverändert)."""
    stage = get_object_or_404(ProjectStage, id=stage_id)
    wallet_bytes = None
    if wallet is not None:
        if (wallet.size or 0) > WALLET_MAX_BYTES:
            raise HttpError(400, "Die Wallet-Datei ist zu groß (höchstens 1 MB).")
        wallet_bytes = wallet.read(WALLET_MAX_BYTES + 1)
    try:
        apex.store_credentials(
            stage,
            db_password=db_password or None,
            wallet_bytes=wallet_bytes,
            wallet_filename=getattr(wallet, "name", "") or "",
            wallet_password=wallet_password or None,
            test_user=test_user or None,
            test_password=test_password or None,
        )
    except secret_box.SecretsKeyMissing as exc:
        raise HttpError(409, str(exc))
    except ValueError as exc:
        raise HttpError(400, str(exc))
    return _status(stage)


@router.delete("/stages/{stage_id}/credentials", response=ApexStageStatusOut)
@allow_roles(ROLE_ADMIN, message="APEX-Zugangsdaten darf nur Administrator (ADMIN) löschen.")
def delete_apex_credentials(request, stage_id: UUID):
    """Alle hinterlegten APEX-Zugangsdaten der Stage löschen."""
    stage = get_object_or_404(ProjectStage, id=stage_id)
    return _status(apex.clear_credentials(stage))


def _start_stage(request, stage: ProjectStage, kind: str, commit: str = ""):
    try:
        job = services_apex.start(stage, kind, commit=commit, actor=actor_name(request))
    except services_apex.ApexJobError as exc:
        raise HttpError(exc.status, str(exc))
    return 202, services_apex.serialize(job)


def _start(request, stage_id: UUID, kind: str, commit: str = ""):
    stage = get_object_or_404(ProjectStage.objects.select_related("project", "application"), id=stage_id)
    return _start_stage(request, stage, kind, commit)


@router.post("/stages/{stage_id}/ping", response={202: ApexJobOut})
@allow_roles(ROLES_OPS_PO_ARCH_ADMIN)
def ping_apex_stage(request, stage_id: UUID):
    """„Verbindung testen“: asynchron über den Worker (SQLcl). Stand per GET …/jobs/{id} abfragen."""
    return _start(request, stage_id, "PING")


@router.post("/stages/{stage_id}/validate", response={202: ApexJobOut})
@allow_roles(ROLES_OPS_PO_ARCH_ADMIN)
def validate_apex_stage(request, stage_id: UUID, payload: ApexCommitIn):
    """`apex validate` für einen Commit (leer = grüner Kopf von main)."""
    stage = get_object_or_404(ProjectStage.objects.select_related("project", "application"), id=stage_id)
    commit = (payload.commit or "").strip().lower()
    if not commit:
        try:
            commit = services_apex.green_main_commit(stage)
        except services_apex.ApexJobError as exc:
            raise HttpError(exc.status, str(exc))
    return _start(request, stage_id, "VALIDATE", commit)


@router.get("/jobs/{job_id}", response=ApexJobOut)
def get_apex_job(request, job_id: UUID):
    services_apex.expire_stale()
    return services_apex.serialize(get_object_or_404(ApexJob, id=job_id))


@router.post("/stages/{stage_id}/export", response={202: ApexJobOut})
@allow_roles(ROLES_PO_ADMIN, message="APEX-Export erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
def export_apex_stage(request, stage_id: UUID):
    """„Stand aus Test-DB holen“: APEXlang-Export in einen Branch und als Pull-Request (asynchron)."""
    stage = get_object_or_404(ProjectStage.objects.select_related("project", "application"), id=stage_id)
    try:
        job = services_apex.start_export(stage, actor=actor_name(request))
    except services_apex.ApexJobError as exc:
        raise HttpError(exc.status, str(exc))
    return 202, services_apex.serialize(job)


@router.post("/stages/{stage_id}/dbscripts", response={202: ApexJobOut})
@allow_roles(ROLES_PO_ADMIN, message="DB-Skripte auf einer APEX-Stage einspielen erfordert PRODUCT_OWNER oder ADMIN.")
def db_scripts_apex_stage(request, stage_id: UUID, payload: ApexCommitIn):
    """Neue DB-Skripte (db/NN_*.sql) eines Commits einspielen (leer = grüner Kopf von main); nur Test-Stages."""
    stage = get_object_or_404(ProjectStage.objects.select_related("project", "application"), id=stage_id)
    if not stage.is_active:
        raise HttpError(409, INACTIVE_STAGE_REASON)
    try:
        job = services_apex.start_db_scripts(stage, actor=actor_name(request), commit=(payload.commit or "").strip().lower())
    except services_apex.ApexJobError as exc:
        raise HttpError(exc.status, str(exc))
    return 202, services_apex.serialize(job)


@router.post("/stages/{stage_id}/prepare-schema", response={202: ApexJobOut})
@allow_roles(ROLES_PO_ADMIN, message="Schema vorbereiten auf einer APEX-Stage erfordert PRODUCT_OWNER oder ADMIN.")
def prepare_schema_apex_stage(request, stage_id: UUID):
    """TW-197: Parsing-Schema vorbereiten (anlegen falls nötig, Quota, Rechte, Zuordnung zum Workspace) – asynchron."""
    stage = get_object_or_404(ProjectStage.objects.select_related("project", "application"), id=stage_id)
    if not stage.is_active:
        raise HttpError(409, INACTIVE_STAGE_REASON)
    return _start_stage(request, stage, "PREPARE")


@router.post("/stages/{stage_id}/smoke", response={202: ApexJobOut})
@allow_roles(ROLES_OPS_PO_ARCH_ADMIN)
def smoke_apex_stage(request, stage_id: UUID):
    """TW-200: Smoke-Test der App auf dieser Stage (Login mit Testbenutzer, alle Seiten) – asynchron."""
    return _start(request, stage_id, "SMOKE")
