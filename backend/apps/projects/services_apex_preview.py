"""Vorschau-Aufträge für verknüpfte Pull-Requests auf apextest."""
import logging
import os
from datetime import timedelta
from urllib.parse import urlsplit, urlunsplit

from django.db.models import F, Q
from django.utils import timezone

from apps.ai_assistant import maintenance
from apps.git_server import GitServerError, git_server, server_name
from apps.tasks.models import Task

from . import apex, services_apex
from .models import ProjectStage
from .models_apex import ApexPreview
from .models_applications import task_application, task_repo

logger = logging.getLogger(__name__)
WORKER_TIMEOUT = 1800


def _app_id_base():
    value = os.getenv("APEX_PREVIEW_APP_ID_BASE", "")
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 10 else 0


def _test_stages():
    return ProjectStage.objects.filter(
        name__iexact="apextest", role="TEST", deploy_kind="apex", is_active=True,
    ).exclude(stage_type="production")


def preview_stage(task):
    if not 100 <= _app_id_base() <= 2_147_483_644:
        return None
    stages = _test_stages()
    application = task_application(task)
    if application:
        stage = stages.filter(application=application).first()
        if stage or task.application_id:
            return stage
    if task.project_id:
        return stages.filter(application__isnull=True, project=task.project).first()
    return None


def _repo_key(task):
    try:
        _, owner, repo = git_server().parse_repo(task_repo(task)[0])
    except GitServerError as exc:
        raise services_apex.ApexJobError(str(exc), 400) from exc
    return f"{owner}/{repo}".lower()


def _preview_url(preview):
    if preview.status != "ready" or preview.cleanup_requested:
        return ""
    try:
        target = urlsplit(preview.stage.target_url)
    except ValueError:
        return ""
    if target.scheme not in ("https", "http") or not target.netloc or target.username or target.password:
        return ""
    prefix = target.path.split("/r/", 1)[0].rstrip("/").removesuffix("/f")
    return urlunsplit((target.scheme, target.netloc, prefix + "/f", f"p={preview.app_id}", ""))


def _serialize(preview):
    status = "deleting" if preview.cleanup_requested else preview.status
    return {
        "app_id": preview.app_id, "status": status, "commit_sha": preview.commit_sha,
        "url": _preview_url(preview), "message": preview.message,
    }


def share_url(preview, task):
    """URL des noch aktiven, mit dem Task verknüpften APEX-Imports."""
    url = _preview_url(preview)
    if (
        not url or preview.task_id != task.pk or preview.pr_number != task.forgejo_pr_number
        or task.forgejo_pr_merged or task.is_paused or (task.project and task.project.is_paused)
        or not services_apex.SHA_RE.fullmatch(preview.commit_sha)
        or preview.stage.apex_workspace != preview.workspace or preview.stage.apex_tns_alias != preview.tns_alias
    ):
        return ""
    stage = preview_stage(task)
    if not stage or stage.pk != preview.stage_id:
        return ""
    try:
        return url if _repo_key(task) == preview.repo else ""
    except services_apex.ApexJobError:
        return ""


def preview_status(task, pr):
    preview = ApexPreview.objects.filter(task=task, pr_number=pr["number"], cleanup_requested=False).first()
    data = _serialize(preview) if preview else None
    if data and preview.commit_sha != pr.get("head_sha"):
        data.update(status="stale", url="")
    return data


def build_option_policy(stage):
    production = stage.role == "PROD" or stage.stage_type == "production"
    return dict(dummy_mode="off" if production else stage.dummy_mode, dummy_task_numbers=stage.dummy_task_numbers)


def start(task, pr):
    stage = preview_stage(task)
    if not stage:
        raise services_apex.ApexJobError("Für dieses Repository ist keine APEX-Vorschau auf apextest eingerichtet.", 404)
    if task.forgejo_pr_merged or pr["state"] != "open" or pr["merged"] or pr["number"] != task.forgejo_pr_number:
        raise services_apex.ApexJobError("Eine Vorschau benötigt einen offenen Pull-Request.")
    commit = pr.get("head_sha") or ""
    if not services_apex.SHA_RE.fullmatch(commit):
        raise services_apex.ApexJobError(f"{server_name()} meldet keinen gültigen PR-Commit.", 400)
    repo_path = task_repo(task)[1]
    if not repo_path or not stage.apex_workspace or not stage.apex_parsing_schema or apex.missing_settings(stage):
        raise services_apex.ApexJobError("APEX-Zugang, Workspace, Parsing-Schema oder Repo-Pfad fehlen.", 400)

    repo = _repo_key(task)
    previews = ApexPreview.objects.filter(repo=repo, pr_number=pr["number"])
    now = timezone.now()
    existing = previews.first()
    if not existing:
        base = _app_id_base()
        if ProjectStage.objects.filter(apex_app_id__range=(base, base + 3)).exists():
            raise services_apex.ApexJobError("Der Vorschau-ID-Bereich überschneidet sich mit einer Stage-App-ID.")
        for slot in range(4):
            candidate = ApexPreview(
                slot=slot, app_id=base + slot, stage=stage, task=task, repo=repo, pr_number=pr["number"],
                commit_sha=commit, workspace=stage.apex_workspace, tns_alias=stage.apex_tns_alias, next_attempt_at=now,
            )
            ApexPreview.objects.bulk_create([candidate], ignore_conflicts=True)
            existing = previews.first()
            if existing:
                if existing.pk == candidate.pk:
                    services_apex.run_in_background(run, existing.pk)
                    return _serialize(existing)
                break
        if not existing:
            raise services_apex.ApexJobError("Alle vier APEX-Vorschauplätze sind belegt.")
    if existing.task_id != task.pk or existing.stage_id != stage.pk or existing.cleanup_requested:
        raise services_apex.ApexJobError("Für diesen PR ist bereits ein Vorschauplatz reserviert.")
    if existing.status in ("queued", "running"):
        if existing.commit_sha != commit:
            raise services_apex.ApexJobError("Für diesen Pull-Request läuft bereits ein Vorschau-Import.")
    else:
        updated = previews.filter(pk=existing.pk, status=existing.status, commit_sha=existing.commit_sha,
                                  cleanup_requested=False).update(
            status="queued", commit_sha=commit, next_attempt_at=now, message="",
        )
        if updated:
            services_apex.run_in_background(run, existing.pk)
        existing.refresh_from_db()
    return _serialize(existing)


def request_cleanup(task_id, pr_number):
    previews = ApexPreview.objects.filter(task_id=task_id, pr_number=pr_number, cleanup_requested=False)
    for preview_id in previews.values_list("pk", flat=True):
        if previews.filter(pk=preview_id).update(cleanup_requested=True):
            services_apex.run_in_background(run, preview_id)


def _due():
    return ApexPreview.objects.filter(next_attempt_at__lte=timezone.now()).filter(
        Q(cleanup_requested=True) | Q(status__in=("queued", "running")),
    )


# Bis dahin gehört ein laufender Auftrag seinem Thread.
CLAIM_FOR = timedelta(minutes=45)


def tick():
    # Auch nach einem Neustart oder nach Löschen/Wechseln der PR-Verknüpfung aufräumen.
    orphaned = ApexPreview.objects.filter(cleanup_requested=False).filter(
        Q(task__isnull=True) | Q(task__forgejo_pr_merged=True) | Q(task__forgejo_pr_number__isnull=True)
        | ~Q(task__forgejo_pr_number=F("pr_number")),
    )
    orphaned.update(cleanup_requested=True)
    for preview_id in _due().values_list("pk", flat=True):
        services_apex.run_in_background(run, preview_id)


def run(preview_id):
    try:
        with maintenance.work("APEX-Vorschau", timeout_sec=int(CLAIM_FOR.total_seconds())):
            _run(preview_id)
    except maintenance.MaintenanceActive:
        return  # Der Auftrag bleibt fällig und beginnt nach der Wartung.


def _run(preview_id):
    claim = timezone.now() + CLAIM_FOR
    if not _due().filter(pk=preview_id).update(status="running", next_attempt_at=claim):
        return
    claimed = ApexPreview.objects.filter(pk=preview_id, next_attempt_at=claim)
    preview = claimed.select_related("stage", "task", "task__application", "task__project").get()
    stage = preview.stage
    deleting = preview.cleanup_requested
    try:
        if stage.apex_workspace != preview.workspace or stage.apex_tns_alias != preview.tns_alias:
            raise services_apex.ApexJobError("APEX-Ziel der Vorschau wurde geändert.")
        if not _test_stages().filter(pk=stage.pk).exists() or ProjectStage.objects.filter(apex_app_id=preview.app_id).exists():
            raise services_apex.ApexJobError("Die Vorschau-App-ID oder apextest-Konfiguration ist nicht mehr verfügbar.")
        payload = dict(
            app_id=preview.app_id, workspace=preview.workspace, preview_key=preview.pk.hex,
            connection=apex.connection_payload(stage),
        )
        deleting = deleting or not Task.objects.filter(
            pk=preview.task_id, forgejo_pr_number=preview.pr_number, forgejo_pr_merged=False,
        ).exists()
        if deleting:
            claimed.update(cleanup_requested=True)
        else:
            payload.update(
                repo_path=task_repo(preview.task)[1], commit=preview.commit_sha, pr_number=preview.pr_number,
                source_dir=stage.apex_source_dir or "apex", parsing_schema=stage.apex_parsing_schema,
                **build_option_policy(stage),
            )
        action = "delete" if deleting else "import"
        result = services_apex._worker_post(
            f"/apex/preview/{action}", payload, WORKER_TIMEOUT, repo=task_repo(preview.task) if not deleting else None,
        )
        if result.get("success") and deleting:
            claimed.delete()
            return
        status = "ready" if result.get("success") else "failed"
        message = str(result.get("message") or "")[:2000]
    except services_apex.ApexJobError as exc:
        status, message = "failed", str(exc)
    except Exception as exc:
        logger.warning("APEX-Vorschau %s fehlgeschlagen (%s)", preview_id, type(exc).__name__)
        status, message = "failed", "Der APEX-Worker konnte den Auftrag nicht abschließen."
    retry_at = timezone.now() + timedelta(minutes=5) if deleting else timezone.now()
    claimed.update(status=status, message=message, next_attempt_at=retry_at)
