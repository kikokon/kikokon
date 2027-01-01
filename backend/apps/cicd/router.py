import os
import subprocess
from typing import List, Optional
from uuid import UUID
from django.db.models import Q
from django.utils import timezone
from ninja import Router

from apps.cicd.models import BuildRun
from apps.cicd.schemas import (
    BuildWebhookIn,
    BuildRunOut,
    JobFailureIn,
    JobFailureOut,
    PipelineStatusOut,
    MainBuildStatusOut,
    MainBuildRestartIn,
    MainBuildRestartOut,
    StageVersionOut,
    DeployResultOut,
)
from apps.cicd.services import (
    MainRestartConflictError,
    builds_for_target,
    fetch_main_branch_head,
    get_main_restart_state,
    process_build_event,
    restart_main_build_for_repo,
)
from apps.cicd.failure_reports import store_failure_report
from apps.cicd.services_forgejo import process_forgejo_webhook
from config.auth import ROLES_PO_ADMIN, ROLES_PO_ARCH_ADMIN, allow_roles, role_exempt

ALLOWED_MAIN_BUILD_RESTART_ROLES = ROLES_PO_ARCH_ADMIN

router = Router()


@router.post("/forgejo-webhook", auth=None)
@role_exempt("Eingehender Forgejo-Webhook; geschützt durch verify_webhook_secret (X-Webhook-Secret).")
def receive_forgejo_webhook(request):
    """Inbound Webhook für Forgejo Pull Requests & Issues (abgesichert via X-Webhook-Secret)."""
    import json
    from config.auth import verify_webhook_secret

    verify_webhook_secret(request)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        payload = {}

    event_type = (
        request.headers.get("X-Forgejo-Event")
        or request.headers.get("X-GitHub-Event")
        or ""
    )
    return process_forgejo_webhook(event_type, payload)


@router.post("/job-failure", auth=None, response=JobFailureOut)
@role_exempt("Die CI meldet einen gescheiterten Job; geschützt durch verify_webhook_secret (X-Webhook-Secret).")
def receive_job_failure(request, payload: JobFailureIn):
    """Speichert nur den maskierten Auszug für diesen Commit. Ändert weder Tasks noch Läufe und löst nichts aus."""
    from config.auth import verify_webhook_secret

    verify_webhook_secret(request)
    report = store_failure_report(**payload.dict())
    return {"stored": True, "failed_tests": len(report.excerpt.get("failed_tests") or [])}


@router.post("/webhook", auth=None, response={200: BuildRunOut, 201: BuildRunOut})
@role_exempt("Eingehender CI/CD-Build-Webhook; geschützt durch verify_webhook_secret (X-Webhook-Secret).")
def receive_build_webhook(request, payload: BuildWebhookIn):
    """
    Inbound webhook endpoint for GitHub Actions, Tekton, or ArgoCD.
    Logs build run, links referenced tasks, and updates statuses.
    """
    from config.auth import verify_webhook_secret
    from django.core.exceptions import ObjectDoesNotExist
    from ninja.errors import HttpError

    verify_webhook_secret(request)
    try:
        build_run = process_build_event(payload.dict())
    except ObjectDoesNotExist as exc:
        raise HttpError(422, "Die Zielanwendung oder das Zielprojekt des Builds existiert nicht.") from exc
    build_run.task_count = build_run.tasks.count()
    return 200, build_run


def _resolve_backend_build_label() -> str:
    explicit = (os.getenv("APP_BUILD_LABEL") or "").strip()
    if explicit:
        return explicit
    sha = (os.getenv("CI_COMMIT_SHA") or os.getenv("GITHUB_SHA") or "").strip()[:7]
    if not sha:
        try:
            sha = subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            ).strip()
        except Exception:
            sha = ""
    # Lokale Zeit (settings.TIME_ZONE, Europe/Vienna) statt Container-Zeit (meist UTC),
    # damit Frontend- und Backend-Label in der Pipeline-Anzeige dieselbe Zeitzone zeigen.
    stamp = timezone.localtime(timezone.now()).strftime("%d.%m. %H:%M")
    from config.version import APP_VERSION

    return f"v{APP_VERSION} · {sha} ({stamp})" if sha else f"v{APP_VERSION} ({stamp})"


_BACKEND_BUILD_LABEL = _resolve_backend_build_label()


def _is_running_on_pi(commit_sha: str) -> bool:
    """True, wenn diese Instanz eine Produktions-Instanz mit Selbst-Prod-Tracking ist und mit genau diesem Commit gebaut wurde."""
    from config.profiles import tracks_running_prod_commit

    if not tracks_running_prod_commit():
        return False
    running = (os.getenv("CI_COMMIT_SHA") or "").strip().lower()
    build = (commit_sha or "").strip().lower()
    if len(running) < 7 or len(build) < 7:
        return False
    return running.startswith(build) or build.startswith(running)


def _self_projects():
    from apps.projects.models import Project

    return list(Project.objects.filter(is_self=True)[:2])


def _scoped_builds(application_id: Optional[UUID] = None, project_id: Optional[UUID] = None):
    """Builds einer Zielanwendung bzw. eines Projekts; ohne Angabe die der laufenden KIKokon-Instanz.

    Liefert (QuerySet, is_self). Nur bei is_self darf der Abgleich mit dem laufenden Pi-Commit
    das deployed_to_pi-Flag setzen – fremde Anwendungen laufen nicht in diesem Container.
    """
    from django.shortcuts import get_object_or_404
    from apps.projects.models import Application, Project
    from apps.projects.models_applications import is_self_application

    if application_id:
        application = get_object_or_404(Application, pk=application_id)
        return builds_for_target(application=application), is_self_application(application=application)
    if project_id:
        project = get_object_or_404(Project, pk=project_id)
        return builds_for_target(project=project), is_self_application(project=project)

    # Standard: eigene Instanz + Altbestand ohne Zielbezug (Builds vor TW-373).
    untargeted = BuildRun.objects.filter(application__isnull=True, project__isnull=True)
    projects = _self_projects()
    if len(projects) != 1:
        return untargeted, True
    own = builds_for_target(project=projects[0])
    return BuildRun.objects.filter(Q(pk__in=own.values("pk")) | Q(pk__in=untargeted.values("pk"))), True


@router.get("/status", response=PipelineStatusOut)
def get_pipeline_status(request, application_id: Optional[UUID] = None, project_id: Optional[UUID] = None):
    """
    CI/CD-Status und letzter Build der Zielanwendung bzw. des Projekts
    (ohne Angabe: die laufende KIKokon-Instanz).
    """
    qs, is_self = _scoped_builds(application_id, project_id)
    total = qs.count()
    latest = qs.first()
    success_count = qs.filter(status='SUCCESS').count()
    success_rate = int((success_count / total * 100)) if total > 0 else 100

    if is_self and latest and not latest.deployed_to_pi and _is_running_on_pi(latest.commit_sha):
        # Watchtower antwortet beim Promote oft erst nach der Wartezeit (es startet dieses
        # Backend selbst neu) – dann wurde das Flag nie gesetzt. Läuft der Pi nachweislich
        # mit dem Commit des letzten Builds, wird das hier nachgezogen.
        latest.deployed_to_pi = True
        latest.save(update_fields=["deployed_to_pi"])

    latest_out = None
    if latest:
        latest.task_count = latest.tasks.count()
        latest_out = latest

    return {
        "latest_build": latest_out,
        "total_builds": total,
        "success_rate_percent": success_rate,
        "current_commit_sha": latest.commit_sha if latest else "initial",
        "is_deployed": latest.deployed_to_pi if latest else True,
        "backend_build": _BACKEND_BUILD_LABEL,
    }


@router.get("/builds", response=List[BuildRunOut])
def list_builds(
    request,
    branch: Optional[str] = None,
    application_id: Optional[UUID] = None,
    project_id: Optional[UUID] = None,
):
    """Letzte Builds der Zielanwendung bzw. des Projekts (ohne Angabe: die laufende KIKokon-Instanz)."""
    qs, _ = _scoped_builds(application_id, project_id)
    if branch:
        qs = qs.filter(branch=branch)

    builds = list(qs[:30])
    for b in builds:
        b.task_count = b.tasks.count()
    return builds


@router.post("/deploy", response=DeployResultOut)
@allow_roles(ROLES_PO_ADMIN, message="Deployments erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def trigger_deploy_now(request):
    """Der bisherige globale Prod-Trigger benötigt jetzt einen Release-Bezug."""
    return {"success": False, "message": "Produktivdeployments sind nur über ein Release möglich."}


def _resolve_target_git_url(application_id: Optional[UUID] = None, project_id: Optional[UUID] = None) -> str:
    from django.shortcuts import get_object_or_404
    from apps.projects.models import Application, Project
    from apps.projects.models_applications import resolve_repo

    if application_id:
        application = get_object_or_404(Application, pk=application_id)
        return resolve_repo(application=application)[0]
    if project_id:
        project = get_object_or_404(Project, pk=project_id)
        return resolve_repo(project=project)[0]
    projects = _self_projects()
    if len(projects) == 1:
        return resolve_repo(project=projects[0])[0]
    return ""


def _can_dispatch_repo(git_url: str) -> bool:
    from django.conf import settings
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    if not git_url or not getattr(settings, "FORGEJO_API_TOKEN", "").strip():
        return False
    try:
        parse_forgejo_repo(git_url)
    except ForgejoSyncError:
        return False
    return True


@router.get("/main-status", response=MainBuildStatusOut)
def get_main_build_status(
    request,
    application_id: Optional[UUID] = None,
    project_id: Optional[UUID] = None,
):
    """Stand von :staging vs. main-Head in Forgejo sowie Status des letzten main-Builds (TW-402)."""
    qs, _ = _scoped_builds(application_id, project_id)
    main_qs = qs.filter(branch="main")
    latest_main = main_qs.first()
    if latest_main is not None:
        latest_main.task_count = latest_main.tasks.count()
    latest_green = main_qs.filter(status="SUCCESS").first()
    staging_sha = (latest_green.commit_sha or "").strip().lower() if latest_green else ""

    git_url = _resolve_target_git_url(application_id, project_id)
    main_head_sha, forgejo_error = fetch_main_branch_head(git_url)
    diverges = bool(staging_sha and main_head_sha and staging_sha != main_head_sha)
    latest_failed = bool(latest_main is not None and latest_main.status == "FAILURE")

    role = str(getattr(request, "tw_role", "") or "").strip().upper()
    restart_in_flight, last_dispatch_run_url = get_main_restart_state(git_url)
    can_restart = (
        latest_failed
        and role in ALLOWED_MAIN_BUILD_RESTART_ROLES
        and _can_dispatch_repo(git_url)
    )
    return {
        "latest_main_build": latest_main,
        "latest_main_failed": latest_failed,
        "staging_commit_sha": staging_sha,
        "staging_commit_sha7": staging_sha[:7] if staging_sha else "",
        "main_head_sha": main_head_sha,
        "main_head_sha7": main_head_sha[:7] if main_head_sha else "",
        "staging_diverges": diverges,
        "can_restart_main_build": can_restart,
        "restart_in_flight": restart_in_flight,
        "last_dispatch_run_url": last_dispatch_run_url,
        "forgejo_error": forgejo_error,
    }


@router.get("/staging-version", response=StageVersionOut)
def get_staging_version(request, application_id: Optional[UUID] = None, project_id: Optional[UUID] = None):
    """Wie weit :staging vom letzten Prod-Release entfernt ist und welche offenen Releases darin stecken."""
    from django.shortcuts import get_object_or_404
    from apps.cicd.services_stage_version import stage_version
    from apps.projects.models import Project, ProjectRelease
    from apps.projects.services_release_merge import application_release_scope, project_release_scope

    main_qs = _scoped_builds(application_id, project_id)[0].filter(branch="main")
    latest_main = main_qs.first()
    latest_green = main_qs.filter(status="SUCCESS").first()
    if application_id:
        scope = application_release_scope(application_id)
    else:
        projects = [get_object_or_404(Project, pk=project_id)] if project_id else _self_projects()
        if len(projects) != 1:
            return {}
        scope = project_release_scope(projects[0])
    failed = latest_main is not None and latest_main.status == "FAILURE"
    return stage_version(
        ProjectRelease.objects.filter(scope),
        git_url=_resolve_target_git_url(application_id, project_id),
        staging_sha=(latest_green.commit_sha or "").strip().lower() if latest_green else "",
        failed_main_sha=(latest_main.commit_sha or "").strip().lower() if failed else "",
    )


@router.post("/main-build/restart", response=MainBuildRestartOut)
@allow_roles(ALLOWED_MAIN_BUILD_RESTART_ROLES, message="main-Build neu starten erfordert die Rolle ADMIN, ARCHITECT oder PRODUCT_OWNER.")
def restart_main_build(request, payload: Optional[MainBuildRestartIn] = None):
    """Startet den CI-Build auf `main` über Forgejo workflow_dispatch neu (nur ADMIN/ARCHITECT/PRODUCT_OWNER)."""
    from ninja.errors import HttpError
    from apps.tasks.services_forgejo import ForgejoSyncError

    role = str(getattr(request, "tw_role", "") or "").strip().upper()
    if role not in ALLOWED_MAIN_BUILD_RESTART_ROLES:
        raise HttpError(
            403,
            f"main-Build neu starten erfordert die Rolle ADMIN, ARCHITECT oder PRODUCT_OWNER (aktuell: {role or 'unbekannt'}).",
        )

    payload = payload or MainBuildRestartIn()
    qs, _ = _scoped_builds(payload.application_id, payload.project_id)
    latest_main = qs.filter(branch="main").first()
    if latest_main is None or latest_main.status != "FAILURE":
        raise HttpError(409, "Der letzte main-Lauf ist nicht fehlgeschlagen.")

    git_url = _resolve_target_git_url(payload.application_id, payload.project_id)
    if not git_url:
        raise HttpError(409, "Für dieses Ziel ist kein Forgejo-Repository hinterlegt.")

    try:
        return restart_main_build_for_repo(git_url)
    except MainRestartConflictError as exc:
        raise HttpError(409, str(exc)) from exc
    except ForgejoSyncError as exc:
        raise HttpError(502, str(exc)) from exc
