from apps.ai_assistant import maintenance
from apps.system_settings.fallback_user import fallback_display_name
import logging
import os
import re
from typing import Optional
from uuid import UUID
from ninja import Field, Router, Schema
from ninja.errors import HttpError
from config.write_security import multipart_upload
from config.auth import (
    ROLES_ALL_WRITE,
    ROLES_ARCH_ADMIN,
    ROLES_DEV_ARCH_ADMIN,
    ROLES_PO_ADMIN,
    ROLES_PO_ARCH_ADMIN,
    ROLES_SEC_PO_ARCH_ADMIN,
    allow_roles,
    require_roles,
    role_exempt,
)
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.db.models import Count, Q
from django.db.models.deletion import ProtectedError
from .services_release_deploy import (
    deploy_release, execute_stage_deploy, note_self_promote, release_stage_target_block_reason,
)
from .models import Project, ProjectStage, ProjectThread, ProjectRelease
from .models_applications import repo_path_hint
from . import release_artifacts
from .schemas import (
    ReleaseHistoryArtifactsIn,
    ProjectOut,
    ProjectIn,
    ProjectStageIn,
    ProjectStageOut,
    StageDeployOut,
    ProjectThreadIn,
    ProjectThreadOut,
    ThreadHandbook,
    IntakeChatRequest,
    IntakeChatResponse,
    ConvertIntakeRequest,
    SpecificationUploadRequest,
    SpecificationAnalysisResponse,
    SpecificationAnalysisThread,
    ProjectReleaseIn,
    ProjectReleaseUpdateIn,
    ProjectReleaseOut,
    ReleaseStageDeploymentOut,
    ReleaseAssignVersionIn,
    ReleaseSemverPreviewOut,
    ReleaseTaskSummaryOut,
    ReleaseAssignTasksIn,
    ReleaseOrderIn,
    ReleaseAssignTasksOut,
    UrgentChangeIn,
    ReleaseGateOut,
    ReleaseMergeOut,
    ReleaseDeployIn,
    ReleaseDeployOut,
    ProjectForgejoSyncOut,
    ProjectTestMetricsIn,
    ProjectTestMetricsOut,
    ProjectSbomMetricsIn,
    ProjectSbomMetricsOut,
    SbomComponentsOut,
)
from .services_release import (
    assign_release_tasks as assign_release_task_records,
    delete_release as delete_release_record,
    release_delete_block_reason,
    save_release_order,
    save_user_release_notes_draft,
    update_release_metadata,
    validate_base_release_id,
)
from apps.git_server import GitServerError, git_server
from apps.git_server.errors import InvalidIssueTaskKind
from apps.tasks.services_forgejo import serialize_pr_operations

from .schemas_concepts import OrderIn, NextTaskOut
from apps.tasks.plan_order import release_order_conflicts, release_order_version, sort_release_tasks
from .schemas_applications import ProjectApplicationLinkOut
from .applications_router import applications_router
from .short_links import clean_short_key, next_draft_version, remember_draft_version
from .design_router import design_guides_router, implementation_templates_router

from . import review_gate
from .planning_router import planning_router
from config.actor import actor_identity, actor_name, is_same_person

router = Router(tags=["projects"])
router.add_router("/applications", applications_router)
router.add_router("/design-guides", design_guides_router)
router.add_router("/implementation-templates", implementation_templates_router)
router.add_router("", planning_router)


def _serialize_thread(th: ProjectThread) -> ProjectThreadOut:
    """Einheitliche Serialisierung eines Feature-Threads inkl. is_paused und Task-Zählern."""
    tasks_qs = th.tasks.all()
    if hasattr(th, '_prefetched_objects_cache') and 'tasks' in th._prefetched_objects_cache:
        all_tasks = list(tasks_qs)
        total = len(all_tasks)
        completed = sum(1 for t in all_tasks if t.status in ('DONE', 'CLOSED'))
        closed = sum(1 for t in all_tasks if t.status in ('CLOSED', 'WONT_DO'))
    else:
        counts = tasks_qs.aggregate(
            total=Count('id'),
            completed=Count('id', filter=Q(status__in=['DONE', 'CLOSED'])),
            closed=Count('id', filter=Q(status__in=['CLOSED', 'WONT_DO'])),
        )
        total = counts['total'] or 0
        completed = counts['completed'] or 0
        closed = counts['closed'] or 0

    return ProjectThreadOut(
        id=th.id,
        thread_number=th.thread_number,
        thread_key=th.thread_key,
        project_id=th.project_id,
        title=th.title,
        description=th.description,
        objective=th.objective,
        status=th.status,
        phase=th.phase,
        priority=th.priority,
        tags=th.tags or [],
        is_paused=th.is_paused,
        arch_approved_by=th.arch_approved_by,
        arch_approved_at=th.arch_approved_at,
        peer_reviewed_by=th.peer_reviewed_by,
        peer_reviewed_at=th.peer_reviewed_at,
        peer_review_same_person=review_gate.reviewed_by_same_person(th),
        documentation_markdown=th.documentation_markdown,
        runbook_markdown=th.runbook_markdown,
        training_markdown=th.training_markdown,
        docs_generation_status=th.docs_generation_status or "IDLE",
        docs_generation_error=th.docs_generation_error or "",
        task_count=total,
        completed_task_count=completed,
        closed_task_count=closed,
        thread_kind=th.thread_kind or "FEATURE",
        position=th.position,
        source_concept_id=th.source_concept_id,
        blocked_by_ids=[b.id for b in th.blocked_by.all()],
        public_summary=th.public_summary or "",
        public_handbook=th.public_handbook,
        created_at=th.created_at,
        updated_at=th.updated_at,
    )


def _project_has_sbom_list(p: Project) -> bool:
    """TW-470: Annotiert in Listen (_build_projects_queryset), sonst Einzelabfrage."""
    annotated = getattr(p, "sbom_has_list", None)
    if annotated is not None:
        return bool(annotated)
    from .models import SbomSnapshot

    return SbomSnapshot.objects.filter(project_id=p.id).exists()


def _serialize_project(p: Project) -> ProjectOut:
    """Read-Only Serialisierung eines Projekts ohne Seiteneffekte während GET."""
    threads = list(p.threads.all())
    used_sp = sum(
        (t.story_points or 0)
        for th in threads
        for t in th.tasks.all()
    )
    budget = p.allocated_budget_sp or 50
    remaining_sp = max(0, budget - used_sp)
    usage_pct = int((used_sp / budget * 100)) if budget > 0 else 0

    thread_list = [_serialize_thread(th) for th in threads]

    app_links = list(p.application_links.all())
    app_links.sort(key=lambda lk: (not lk.is_primary, lk.application.name.lower()))
    applications_out = [
        ProjectApplicationLinkOut(
            id=lk.application_id,
            name=lk.application.name,
            lifecycle_status=lk.application.lifecycle_status,
            is_primary=lk.is_primary,
        )
        for lk in app_links
    ]

    primary_app = p.primary_application
    if primary_app is not None:
        stages_list = list(
            ProjectStage.objects.filter(Q(project=p) | Q(application=primary_app))
            .distinct()
            .order_by("order", "name")
        )
    else:
        stages_list = list(p.stages.all())

    return ProjectOut(
        id=p.id,
        name=p.name,
        short_key=p.short_key,
        description=p.description,
        git_url=p.git_url,
        repo_path=p.repo_path,
        repo_path_hint=repo_path_hint(p),
        status=p.status,
        portfolio_prio=p.portfolio_prio,
        allocated_budget_sp=p.allocated_budget_sp,
        used_sp=used_sp,
        remaining_sp=remaining_sp,
        budget_usage_percent=usage_pct,
        budget_threshold_warned=p.budget_threshold_warned or (usage_pct >= 80),
        budget_reapproval_required=p.budget_reapproval_required or (usage_pct >= 100),
        intake_customer_name=p.intake_customer_name,
        intake_needs_summary=p.intake_needs_summary,
        target_objective=p.target_objective,
        architectural_rules=p.architectural_rules,
        verify_commands=p.verify_commands,
        test_scopes=p.test_scopes or {},
        is_self=p.is_self,
        is_paused=p.is_paused,
        backend_tests_total=p.backend_tests_total,
        backend_tests_passed=p.backend_tests_passed,
        backend_coverage_percent=p.backend_coverage_percent,
        frontend_tests_total=p.frontend_tests_total,
        frontend_tests_passed=p.frontend_tests_passed,
        frontend_coverage_percent=p.frontend_coverage_percent,
        coverage_target_percent=p.coverage_target_percent if p.coverage_target_percent is not None else 80.0,
        tests_commit_sha=p.tests_commit_sha or "",
        tests_updated_at=p.tests_updated_at,
        sbom_components_total=p.sbom_components_total,
        sbom_vuln_critical=p.sbom_vuln_critical,
        sbom_vuln_high=p.sbom_vuln_high,
        sbom_vuln_medium=p.sbom_vuln_medium,
        sbom_vuln_low=p.sbom_vuln_low,
        sbom_license_issues=p.sbom_license_issues,
        sbom_scanner=p.sbom_scanner,
        sbom_format=p.sbom_format,
        sbom_report_url=p.sbom_report_url,
        sbom_commit_sha=p.sbom_commit_sha,
        sbom_updated_at=p.sbom_updated_at,
        sbom_has_components=_project_has_sbom_list(p),
        stages=stages_list,
        threads=thread_list,
        applications=applications_out,
    )


def _build_projects_queryset(
    search: Optional[str] = None,
    status: Optional[str] = None,
    portfolio_prio: Optional[str] = None,
):
    from django.db.models import Q

    from django.db.models import Exists, OuterRef
    from .models import SbomSnapshot

    qs = Project.objects.prefetch_related('stages', 'threads__tasks', 'threads__blocked_by', 'application_links__application').annotate(
        sbom_has_list=Exists(SbomSnapshot.objects.filter(project_id=OuterRef('pk')))
    )
    if status and status != 'undefined':
        qs = qs.filter(status=status)
    if portfolio_prio and portfolio_prio != 'undefined':
        qs = qs.filter(portfolio_prio=portfolio_prio)
    if search and search != 'undefined':
        term = search.strip()
        if term:
            qs = qs.filter(
                Q(name__icontains=term)
                | Q(description__icontains=term)
                | Q(target_objective__icontains=term)
                | Q(intake_customer_name__icontains=term)
            )
    return qs


def _apply_test_metrics(project: Project, payload: ProjectTestMetricsIn) -> ProjectTestMetricsOut:
    from django.utils import timezone

    update_fields = ["tests_updated_at", "updated_at"]
    if payload.backend_tests_total is not None:
        project.backend_tests_total = payload.backend_tests_total
        update_fields.append("backend_tests_total")
    if payload.backend_tests_passed is not None:
        project.backend_tests_passed = payload.backend_tests_passed
        update_fields.append("backend_tests_passed")
    if payload.backend_coverage_percent is not None:
        project.backend_coverage_percent = round(float(payload.backend_coverage_percent), 1)
        update_fields.append("backend_coverage_percent")
    if payload.frontend_tests_total is not None:
        project.frontend_tests_total = payload.frontend_tests_total
        update_fields.append("frontend_tests_total")
    if payload.frontend_tests_passed is not None:
        project.frontend_tests_passed = payload.frontend_tests_passed
        update_fields.append("frontend_tests_passed")
    if payload.frontend_coverage_percent is not None:
        project.frontend_coverage_percent = round(float(payload.frontend_coverage_percent), 1)
        update_fields.append("frontend_coverage_percent")
    if payload.coverage_target_percent is not None:
        project.coverage_target_percent = round(float(payload.coverage_target_percent), 1)
        update_fields.append("coverage_target_percent")
    if payload.commit_sha:
        project.tests_commit_sha = payload.commit_sha.strip()[:64]
        update_fields.append("tests_commit_sha")
    project.tests_updated_at = timezone.now()
    project.save(update_fields=list(dict.fromkeys(update_fields)))
    return ProjectTestMetricsOut(
        success=True,
        project_id=project.id,
        project_name=project.name,
        backend_tests_total=project.backend_tests_total,
        backend_tests_passed=project.backend_tests_passed,
        backend_coverage_percent=project.backend_coverage_percent,
        frontend_tests_total=project.frontend_tests_total,
        frontend_tests_passed=project.frontend_tests_passed,
        frontend_coverage_percent=project.frontend_coverage_percent,
        coverage_target_percent=project.coverage_target_percent,
        tests_commit_sha=project.tests_commit_sha or "",
        tests_updated_at=project.tests_updated_at,
    )


@router.post("/test-metrics", auth=None, response=ProjectTestMetricsOut)
@role_exempt("Eingehender CI-Testmetrik-Webhook; geschützt durch verify_webhook_secret (X-Webhook-Secret).")
def ingest_project_test_metrics(request, payload: ProjectTestMetricsIn):
    """Nimmt CI-/Test-Metriken (Testanzahl & Coverage %) via Webhook entgegen."""
    from config.auth import verify_webhook_secret

    verify_webhook_secret(request)
    project = _resolve_metrics_project(payload.project_id, payload.git_url)
    return _apply_test_metrics(project, payload)


def _resolve_metrics_project(project_id: Optional[UUID], git_url: Optional[str]) -> Project:
    """Ordnet CI-Metriken einem Projekt zu: project_id -> git_url -> KIKokon-Systemprojekt."""
    project = None
    if project_id:
        project = Project.objects.filter(id=project_id).first()
    if project is None and git_url:
        norm = git_url.strip().rstrip("/").removesuffix(".git")
        for cand in Project.objects.all():
            cand_norm = (cand.git_url or "").strip().rstrip("/").removesuffix(".git")
            if cand_norm and cand_norm == norm:
                project = cand
                break
    if project is None:
        project = Project.objects.filter(is_self=True).first()
    if project is None:
        from ninja.errors import HttpError
        raise HttpError(404, "Kein passendes Projekt gefunden.")
    return project


def _resolve_sbom_target(project_id: Optional[UUID], application_id: Optional[UUID], git_url: Optional[str]):
    """TW-470: application_id -> Anwendung, sonst Projektzuordnung wie bei den Testmetriken."""
    if application_id:
        from .models import Application

        return get_object_or_404(Application, id=application_id)
    return _resolve_metrics_project(project_id, git_url)


def _sbom_snapshot_owner_kwargs(target) -> dict:
    return {"project": target} if isinstance(target, Project) else {"application": target}


def _sbom_out(target) -> ProjectSbomMetricsOut:
    from .models import SbomSnapshot

    is_project = isinstance(target, Project)
    return ProjectSbomMetricsOut(
        success=True,
        project_id=target.id if is_project else None,
        project_name=target.name if is_project else "",
        application_id=None if is_project else target.id,
        application_name="" if is_project else target.name,
        sbom_has_components=SbomSnapshot.objects.filter(**_sbom_snapshot_owner_kwargs(target)).exists(),
        sbom_components_total=target.sbom_components_total,
        sbom_vuln_critical=target.sbom_vuln_critical,
        sbom_vuln_high=target.sbom_vuln_high,
        sbom_vuln_medium=target.sbom_vuln_medium,
        sbom_vuln_low=target.sbom_vuln_low,
        sbom_license_issues=target.sbom_license_issues,
        sbom_scanner=target.sbom_scanner,
        sbom_format=target.sbom_format,
        sbom_report_url=target.sbom_report_url,
        sbom_commit_sha=target.sbom_commit_sha,
        sbom_updated_at=target.sbom_updated_at,
    )


def _store_sbom_components(target, components: list[dict], *, document: str, license_issues_fallback=None) -> list[str]:
    """Speichert die Liste als letzten Stand und überträgt die daraus berechneten Kennzahlen aufs Ziel."""
    from .models import SbomSnapshot
    from .sbom import compute_metrics

    metrics = compute_metrics(components)
    if metrics["sbom_license_issues"] is None:
        metrics["sbom_license_issues"] = license_issues_fallback
    for field, value in metrics.items():
        setattr(target, field, value)
    SbomSnapshot.objects.update_or_create(
        **_sbom_snapshot_owner_kwargs(target),
        defaults={
            "components": components,
            "document": document,
            "commit_sha": target.sbom_commit_sha or "",
            "scanner": target.sbom_scanner or "",
            "sbom_format": target.sbom_format or "",
        },
    )
    return list(metrics)


def _apply_sbom_metrics(target, payload: ProjectSbomMetricsIn) -> ProjectSbomMetricsOut:
    from django.utils import timezone
    from .models import SbomSnapshot
    from .sbom import SbomInputError, normalize_components

    components = None
    if payload.components is not None:
        try:
            components = normalize_components(payload.components)
        except SbomInputError as exc:
            raise HttpError(400, str(exc))

    field_map = {
        "components_total": "sbom_components_total",
        "vuln_critical": "sbom_vuln_critical",
        "vuln_high": "sbom_vuln_high",
        "vuln_medium": "sbom_vuln_medium",
        "vuln_low": "sbom_vuln_low",
        "license_issues": "sbom_license_issues",
    }
    update_fields = ["sbom_scanner", "sbom_updated_at", "updated_at"]
    # TW-465: Weggelassene Felder bleiben unverändert, explizites null bedeutet „unbekannt“.
    sent_fields = payload.model_fields_set
    for src, dst in field_map.items():
        value = getattr(payload, src)
        if value is not None or src in sent_fields:
            setattr(target, dst, value)
            update_fields.append(dst)
    target.sbom_scanner = payload.scanner.strip().lower()[:40]
    if payload.sbom_format:
        target.sbom_format = payload.sbom_format.strip()[:40]
        update_fields.append("sbom_format")
    if payload.report_url is not None:
        url = payload.report_url.strip()
        if url and not url.startswith(("http://", "https://")):
            raise HttpError(400, "report_url muss mit http:// oder https:// beginnen.")
        target.sbom_report_url = url[:500]
        update_fields.append("sbom_report_url")
    if payload.commit_sha:
        target.sbom_commit_sha = payload.commit_sha.strip()[:64]
        update_fields.append("sbom_commit_sha")
    target.sbom_updated_at = timezone.now()
    with transaction.atomic():
        if components is not None:
            # TW-470: Kennzahlen kommen aus der Liste, getrennt gemeldete Zahlen werden überschrieben.
            update_fields += _store_sbom_components(
                target, components, document="", license_issues_fallback=payload.license_issues,
            )
        elif "components_total" in sent_fields:
            # Neue Zahlen ohne Liste: die alte Liste passt nicht mehr dazu.
            SbomSnapshot.objects.filter(**_sbom_snapshot_owner_kwargs(target)).delete()
        target.save(update_fields=list(dict.fromkeys(update_fields)))
    return _sbom_out(target)


def _check_sbom_body_size(request) -> int:
    """TW-470: Lehnt zu große SBOM-Meldungen mit 413 ab (Grenze aus den Admin-Einstellungen)."""
    from .sbom import max_upload_bytes

    limit = max_upload_bytes()
    try:
        declared = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        declared = 0
    if declared > limit:
        raise HttpError(413, f"SBOM ist zu groß (höchstens {limit // 1024} KB).")
    return limit


@router.post("/sbom-metrics", auth=None, response=ProjectSbomMetricsOut)
@role_exempt("Eingehender CI-SBOM-Metrik-Webhook; geschützt durch verify_webhook_secret (X-Webhook-Secret).")
def ingest_project_sbom_metrics(request, payload: ProjectSbomMetricsIn):
    """Nimmt SBOM-/Scan-Kennzahlen (Trivy, Grype, JFrog Xray, ...) und optional die Komponentenliste via CI-Webhook entgegen."""
    from config.auth import verify_webhook_secret

    verify_webhook_secret(request)
    limit = _check_sbom_body_size(request)
    if len(request.body) > limit:
        raise HttpError(413, f"SBOM ist zu groß (höchstens {limit // 1024} KB).")
    target = _resolve_sbom_target(payload.project_id, payload.application_id, payload.git_url)
    return _apply_sbom_metrics(target, payload)


@router.post("/sbom-upload", auth=None, response=ProjectSbomMetricsOut)
@multipart_upload
@role_exempt("Eingehender CI-Upload einer CycloneDX-SBOM-Datei; geschützt durch verify_webhook_secret.")
def upload_project_sbom(
    request,
    project_id: Optional[UUID] = None,
    application_id: Optional[UUID] = None,
    git_url: Optional[str] = None,
    commit_sha: Optional[str] = None,
    scanner: str = "cyclonedx",
    report_url: Optional[str] = None,
):
    """TW-470: Nimmt eine CycloneDX-JSON-Datei (Rohdaten oder multipart ``file``) per CI-Webhook entgegen.

    Secret und Größe werden geprüft, bevor der Inhalt gelesen wird. Kennzahlen werden aus der Datei berechnet.
    """
    import json as _json

    from django.utils import timezone
    from config.auth import verify_webhook_secret
    from .sbom import SbomInputError, parse_cyclonedx

    verify_webhook_secret(request)
    limit = _check_sbom_body_size(request)
    content_type = (request.META.get("CONTENT_TYPE") or "").lower()
    if content_type.startswith("multipart/form-data"):
        upload = request.FILES.get("file")
        if upload is None:
            raise HttpError(400, "Datei fehlt (Feld „file“).")
        if upload.size > limit:
            raise HttpError(413, f"SBOM ist zu groß (höchstens {limit // 1024} KB).")
        raw = upload.read(limit + 1)
    else:
        raw = request.read(limit + 1)
    if len(raw) > limit:
        raise HttpError(413, f"SBOM ist zu groß (höchstens {limit // 1024} KB).")
    try:
        text = raw.decode("utf-8-sig")
        doc = _json.loads(text)
        components, sbom_format = parse_cyclonedx(doc)
    except (UnicodeDecodeError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, SbomInputError) else "SBOM ist kein gültiges JSON."
        raise HttpError(400, detail)

    target = _resolve_sbom_target(project_id, application_id, git_url)
    update_fields = ["sbom_scanner", "sbom_format", "sbom_updated_at", "updated_at"]
    target.sbom_scanner = (scanner or "cyclonedx").strip().lower()[:40] or "cyclonedx"
    target.sbom_format = sbom_format
    if report_url is not None:
        url = report_url.strip()
        if url and not url.startswith(("http://", "https://")):
            raise HttpError(400, "report_url muss mit http:// oder https:// beginnen.")
        target.sbom_report_url = url[:500]
        update_fields.append("sbom_report_url")
    if commit_sha:
        target.sbom_commit_sha = commit_sha.strip()[:64]
        update_fields.append("sbom_commit_sha")
    target.sbom_updated_at = timezone.now()
    with transaction.atomic():
        update_fields += _store_sbom_components(target, components, document=text)
        target.save(update_fields=list(dict.fromkeys(update_fields)))
    return _sbom_out(target)


@router.post("/{project_id}/sbom-metrics", response=ProjectSbomMetricsOut)
@allow_roles(ROLES_SEC_PO_ARCH_ADMIN | {"OPERATOR"})
def update_project_sbom_metrics(request, project_id: UUID, payload: ProjectSbomMetricsIn):
    """Aktualisiert SBOM-Kennzahlen eines Projekts direkt."""
    project = get_object_or_404(Project, id=project_id)
    return _apply_sbom_metrics(project, payload)


@router.get("/{project_id}/sbom/components", response=SbomComponentsOut)
def get_project_sbom_components(request, project_id: UUID):
    """TW-470: Gespeicherte SBOM-Komponentenliste des Projekts (404 ohne Liste)."""
    from .sbom import serialize_snapshot

    project = get_object_or_404(Project, id=project_id)
    return serialize_snapshot(project, "project")


@router.get("/{project_id}/sbom/download")
def download_project_sbom(request, project_id: UUID):
    """TW-470: SBOM als CycloneDX-JSON-Datei (Originaldatei oder aus der Liste erzeugt)."""
    from .sbom import download_response

    project = get_object_or_404(Project, id=project_id)
    return download_response(project)


@router.post("/{project_id}/test-metrics", response=ProjectTestMetricsOut)
@allow_roles(ROLES_ALL_WRITE)
def update_project_test_metrics(request, project_id: UUID, payload: ProjectTestMetricsIn):
    """Aktualisiert Test- und Coverage-Kennzahlen eines Projekts direkt."""
    project = get_object_or_404(Project, id=project_id)
    return _apply_test_metrics(project, payload)


@router.get("/", response=list[ProjectOut])
def list_projects(
    request,
    search: Optional[str] = None,
    status: Optional[str] = None,
    portfolio_prio: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
):
    """Alle Projekte mit ihren Stages, Threads und Budget-Metriken (PRM) abrufen (optional gefiltert & paginiert)."""
    qs = _build_projects_queryset(search=search, status=status, portfolio_prio=portfolio_prio)
    safe_offset = max(0, offset)
    if limit is not None:
        safe_limit = max(1, min(limit, 500))
        qs = qs[safe_offset : safe_offset + safe_limit]
    elif safe_offset > 0:
        qs = qs[safe_offset:]
    return [_serialize_project(p) for p in qs]


@router.get("/paged")
def list_projects_paged(
    request,
    search: Optional[str] = None,
    status: Optional[str] = None,
    portfolio_prio: Optional[str] = None,
    limit: int = 24,
    offset: int = 0,
):
    """Paginierter Projekte-Endpunkt mit serverseitiger Suche & Gesamtanzahl (für 500+ Projekte)."""
    qs = _build_projects_queryset(search=search, status=status, portfolio_prio=portfolio_prio)
    total = qs.count()
    safe_limit = max(1, min(limit, 500))
    safe_offset = max(0, offset)
    page_items = qs[safe_offset : safe_offset + safe_limit]
    return {
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "items": [_serialize_project(p).model_dump() for p in page_items],
    }


logger = logging.getLogger(__name__)


def _reject_unusable_git_server(git_url: Optional[str], current: Optional[str] = "") -> None:
    """Lehnt ein neues oder geändertes Repo ab, wenn der Git-Server falsch eingestellt ist (TW-657)."""
    from apps.git_server.config import connect_repo_error

    reason = connect_repo_error(git_url, current)
    if reason:
        raise HttpError(409, f"Das Repo kann nicht verbunden werden: {reason}")


def _derive_default_repo_path(name: str, git_url: Optional[str], repo_path: Optional[str]) -> Optional[str]:
    """Leitet einen Standard-Worker-Pfad ab, wenn git_url gesetzt und repo_path leer ist."""
    cleaned_repo = (repo_path or "").strip()
    if cleaned_repo:
        return cleaned_repo
    cleaned_git = (git_url or "").strip()
    if not cleaned_git:
        return repo_path

    raw_slug = cleaned_git.rstrip("/").rsplit("/", 1)[-1]
    if raw_slug.endswith(".git"):
        raw_slug = raw_slug[:-4]
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw_slug or name or "project").strip("-").lower() or "project"
    base_dir = os.getenv("WORKER_REPOS_BASE_DIR", "/home/runner/repos").rstrip("/")
    return f"{base_dir}/{slug}"


@router.post("/", response=ProjectOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_project(request, payload: ProjectIn):
    """Neues Projekt anlegen."""
    from apps.system_settings.worker_command_guard import (
        record_worker_command_audit,
        require_worker_command_admin,
    )

    from apps.projects.test_scopes import validate_test_scopes

    data = payload.dict()
    _reject_unusable_git_server(data.get("git_url"))
    verify_val = data.get("verify_commands") or ""
    data["verify_commands"] = verify_val
    if verify_val.strip():
        require_worker_command_admin(request, field_label="Prüfbefehle des Projekts")
    raw_scopes = data.get("test_scopes")
    if raw_scopes is None:
        scopes_val = {}
    else:
        try:
            scopes_val = validate_test_scopes(raw_scopes)
        except ValueError as exc:
            raise HttpError(422, str(exc)) from exc
    data["test_scopes"] = scopes_val
    if scopes_val:
        require_worker_command_admin(request, field_label="Prüfbereiche des Projekts")
    data["repo_path"] = _derive_default_repo_path(
        data.get("name", ""),
        data.get("git_url"),
        data.get("repo_path"),
    )
    data["short_key"] = clean_short_key(data.get("short_key"))
    project = Project.objects.create(**data)
    if verify_val.strip():
        record_worker_command_audit(
            request,
            target_type="project",
            target_id=project.id,
            target_name=project.name,
            field_name="verify_commands",
            old_value="",
            new_value=verify_val,
            action="CREATE",
        )
    if scopes_val:
        record_worker_command_audit(
            request,
            target_type="project",
            target_id=project.id,
            target_name=project.name,
            field_name="test_scopes",
            old_value={},
            new_value=scopes_val,
            action="CREATE",
        )
    return _serialize_project(project)


@router.get("/{project_id}", response=ProjectOut)
def get_project(request, project_id: UUID):
    project = get_object_or_404(
        Project.objects.prefetch_related('stages', 'threads__tasks', 'threads__blocked_by', 'application_links__application'),
        id=project_id,
    )
    return _serialize_project(project)


@router.put("/{project_id}", response=ProjectOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_project(request, project_id: UUID, payload: ProjectIn):
    from apps.system_settings.worker_command_guard import (
        record_worker_command_audit,
        require_worker_command_admin,
    )

    project = get_object_or_404(
        Project.objects.prefetch_related('stages', 'threads__tasks', 'threads__blocked_by', 'application_links__application'),
        id=project_id,
    )
    from apps.projects.test_scopes import normalize_test_scopes, validate_test_scopes

    # Nur mitgeschickte Felder übernehmen, sonst setzen Schema-Defaults gespeicherte Werte zurück
    data = payload.dict(exclude_unset=True)
    old_verify = project.verify_commands or ""
    verify_changed = False
    if data.get("verify_commands") is None:
        data.pop("verify_commands", None)
    else:
        new_verify = data["verify_commands"]
        if new_verify != old_verify:
            require_worker_command_admin(request, field_label="Prüfbefehle des Projekts")
            verify_changed = True
    old_scopes = normalize_test_scopes(project.test_scopes)
    scopes_changed = False
    if data.get("test_scopes") is None:
        data.pop("test_scopes", None)
    else:
        try:
            new_scopes = validate_test_scopes(data["test_scopes"])
        except ValueError as exc:
            raise HttpError(422, str(exc)) from exc
        data["test_scopes"] = new_scopes
        if new_scopes != old_scopes:
            require_worker_command_admin(request, field_label="Prüfbereiche des Projekts")
            scopes_changed = True
    if data.get("short_key") is None:
        data.pop("short_key", None)
    else:
        data["short_key"] = clean_short_key(data["short_key"], project)
    if "git_url" in data:
        _reject_unusable_git_server(data["git_url"], project.git_url)
    if "git_url" in data or "repo_path" in data:
        data["repo_path"] = _derive_default_repo_path(
            data.get("name", project.name),
            data.get("git_url", project.git_url),
            data.get("repo_path", project.repo_path),
        )
    for attr, value in data.items():
        setattr(project, attr, value)
    project.save()
    if verify_changed:
        record_worker_command_audit(
            request,
            target_type="project",
            target_id=project.id,
            target_name=project.name,
            field_name="verify_commands",
            old_value=old_verify,
            new_value=project.verify_commands or "",
            action="UPDATE",
        )
    if scopes_changed:
        record_worker_command_audit(
            request,
            target_type="project",
            target_id=project.id,
            target_name=project.name,
            field_name="test_scopes",
            old_value=old_scopes,
            new_value=project.test_scopes or {},
            action="UPDATE",
        )
    return _serialize_project(project)


_STAGE_DEPLOYMENT_MARKERS = ~Q(current_release_version="") | ~Q(deployed_image="")


@router.delete("/{project_id}")
@allow_roles(ROLES_PO_ADMIN, message="Projekte dürfen nur PRODUCT_OWNER oder ADMIN löschen.")
def delete_project(request, project_id: UUID):
    """Projekt ohne Release-Historie löschen. Das Systemprojekt ist geschützt."""
    project = get_object_or_404(Project, id=project_id)
    if project.is_self:
        raise HttpError(403, "Das KIKokon-Systemprojekt darf nicht gelöscht werden.")
    message = "Das Projekt kann wegen vorhandener Releases, Deployment-Nachweise oder anderer geschützter Daten nicht gelöscht werden. Bitte das Projekt archivieren."
    # Ältere Deployments können nur über die Stage-Felder dokumentiert sein.
    if project.stages.filter(_STAGE_DEPLOYMENT_MARKERS).exists():
        raise HttpError(409, message)
    try:
        project.delete()
    except ProtectedError as exc:
        raise HttpError(409, message) from exc
    return {"success": True}


# --- Stages ---

def _project_stages_q(project: Project) -> Q:
    primary = project.primary_application
    return Q(project=project) | Q(application=primary) if primary else Q(project=project)


def _require_container_config_role(request, stage: ProjectStage, deploy_kind: Optional[str] = None) -> None:
    if stage.deploy_kind == "container" or deploy_kind == "container":
        require_roles(request, {"ADMIN"}, "Container-Konfiguration erfordert ADMIN.")


def _collect_stage_command_changes(
    stage: ProjectStage,
    *,
    is_create: bool,
    old_kind: str = "",
    old_dir: str = "apex",
    old_active: bool = True,
) -> list[tuple[str, object, object]]:
    """Ermittelt Änderungen an Stage-Feldern, aus denen der Worker Prüfbefehle bildet (APEX-Validierung)."""
    new_kind = stage.deploy_kind or "docker"
    new_dir = (stage.apex_source_dir or "apex").strip() or "apex"
    new_active = bool(stage.is_active)
    changes: list[tuple[str, object, object]] = []
    if is_create:
        if new_kind == "apex":
            changes.append(("deploy_kind", "", "apex"))
            changes.append(("apex_source_dir", "", new_dir))
        elif new_dir != "apex":
            changes.append(("apex_source_dir", "apex", new_dir))
        return changes
    if old_kind != new_kind and "apex" in (old_kind, new_kind):
        changes.append(("deploy_kind", old_kind, new_kind))
    if old_dir != new_dir:
        changes.append(("apex_source_dir", old_dir, new_dir))
    if old_active != new_active and "apex" in (old_kind, new_kind):
        changes.append(("is_active", old_active, new_active))
    return changes


def _save_stage_configuration(stage: ProjectStage) -> ProjectStage:
    try:
        stage.clean()
    except ValidationError as exc:
        raise HttpError(400, " ".join(exc.messages)) from exc
    stage.save()
    return stage


@router.post("/{project_id}/stages/", response=ProjectStageOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def add_stage(request, project_id: UUID, payload: ProjectStageIn):
    """Stage zu einem Projekt (und dessen Hauptanwendung, falls vorhanden) hinzufügen."""
    from apps.system_settings.worker_command_guard import (
        record_worker_command_changes,
        require_worker_command_admin,
    )

    project = get_object_or_404(Project, id=project_id)
    stage = ProjectStage(
        project=project,
        application=project.primary_application,
        **payload.dict(exclude_none=True),
    )
    _require_container_config_role(request, stage)
    command_changes = _collect_stage_command_changes(stage, is_create=True)
    if command_changes:
        require_worker_command_admin(request, field_label="APEX-Prüfkonfiguration der Stage")
    saved = _save_stage_configuration(stage)
    if command_changes:
        record_worker_command_changes(
            request,
            target_type="project_stage",
            target_id=saved.id,
            target_name=f"{saved.owner_name} / {saved.name}",
            changes=command_changes,
            action="CREATE",
        )
    return saved


@router.put("/{project_id}/stages/{stage_id}", response=ProjectStageOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_stage(request, project_id: UUID, stage_id: UUID, payload: ProjectStageIn):
    from apps.system_settings.worker_command_guard import (
        record_worker_command_changes,
        require_worker_command_admin,
    )

    project = get_object_or_404(Project, id=project_id)
    stage = get_object_or_404(ProjectStage.objects.filter(_project_stages_q(project)), id=stage_id)
    _require_container_config_role(request, stage, payload.deploy_kind)
    old_kind = stage.deploy_kind or "docker"
    old_dir = (stage.apex_source_dir or "apex").strip() or "apex"
    old_active = bool(stage.is_active)
    for attr, value in payload.dict(exclude_unset=True, exclude_none=True).items():
        setattr(stage, attr, value)
    command_changes = _collect_stage_command_changes(
        stage,
        is_create=False,
        old_kind=old_kind,
        old_dir=old_dir,
        old_active=old_active,
    )
    if command_changes:
        require_worker_command_admin(request, field_label="APEX-Prüfkonfiguration der Stage")
    saved = _save_stage_configuration(stage)
    if command_changes:
        record_worker_command_changes(
            request,
            target_type="project_stage",
            target_id=saved.id,
            target_name=f"{saved.owner_name} / {saved.name}",
            changes=command_changes,
            action="UPDATE",
        )
    return saved


@router.delete("/{project_id}/stages/{stage_id}")
@allow_roles(ROLES_PO_ADMIN, message="Stages dürfen nur PRODUCT_OWNER oder ADMIN löschen.")
def delete_stage(request, project_id: UUID, stage_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    stage = get_object_or_404(ProjectStage.objects.filter(_project_stages_q(project)), id=stage_id)
    _require_container_config_role(request, stage)
    message = "Die Stage kann wegen vorhandener Deployment-Nachweise oder anderer geschützter Daten nicht gelöscht werden. Bitte die Stage deaktivieren."
    if stage.current_release_version or stage.deployed_image:
        raise HttpError(409, message)
    try:
        stage.delete()
    except ProtectedError as exc:
        raise HttpError(409, message) from exc
    return {"success": True}


@router.post("/{project_id}/stages/{stage_id}/deploy", response=StageDeployOut)
@allow_roles(ROLES_PO_ADMIN, message="Stage-Deployments erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def deploy_to_stage(request, project_id: UUID, stage_id: UUID):
    """Löst einen serverseitig konfigurierten Testdeploy aus."""
    project = get_object_or_404(Project, id=project_id)
    stage = get_object_or_404(
        ProjectStage.objects.select_related("project", "application").filter(_project_stages_q(project)),
        id=stage_id,
    )
    return execute_stage_deploy(stage)


# --- Threads (Feature Streams / Epics) ---

@router.get("/{project_id}/threads/", response=list[ProjectThreadOut])
def list_threads(request, project_id: UUID):
    """Alle Feature-Threads eines Projekts abrufen."""
    threads = ProjectThread.objects.prefetch_related('tasks', 'blocked_by').filter(project_id=project_id)
    return [_serialize_thread(th) for th in threads]


def _thread_data(request, payload: ProjectThreadIn, *, public_handbook: bool = False, only_sent: bool = False) -> dict:
    data = payload.dict(exclude_unset=only_sent)
    if payload.public_handbook is None or payload.public_handbook == public_handbook:
        data.pop("public_handbook", None)
    else:
        require_roles(request, ROLES_PO_ADMIN, "Die Handbuchfreigabe erfordert PRODUCT_OWNER oder ADMIN.")
    if data.get("public_summary") is None:
        data.pop("public_summary", None)
    else:
        data["public_summary"] = data["public_summary"].strip()
    return data


@router.post("/{project_id}/threads/", response=ProjectThreadOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_thread(request, project_id: UUID, payload: ProjectThreadIn):
    """Neuen Feature-Thread / Epic in einem Projekt anlegen."""
    project = get_object_or_404(Project, id=project_id)
    data = _thread_data(request, payload)
    # Neue Threads starten maximal in SPECIFICATION, IN_DEVELOPMENT oder ARCH_APPROVAL
    if data.get("phase") in ("PEER_REVIEW", "DOCS_READY", "COMPLETED"):
        data["phase"] = "SPECIFICATION"
    thread = ProjectThread.objects.create(project=project, **data)
    return _serialize_thread(thread)


@router.put("/{project_id}/threads/{thread_id}", response=ProjectThreadOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
@transaction.atomic
def update_thread(request, project_id: UUID, thread_id: UUID, payload: ProjectThreadIn):
    """
    Feature-Thread bearbeiten.
    Governance-Gates (PEER_REVIEW, DOCS_READY, COMPLETED) können nicht direkt ohne
    erteilte Freigaben gesetzt werden.
    """
    thread = get_object_or_404(ProjectThread.objects.select_for_update(), id=thread_id, project_id=project_id)
    # Nur mitgeschickte Felder übernehmen: Der Bearbeiten-Dialog kennt die Doku-Texte nicht und würde sie sonst leeren
    data = _thread_data(request, payload, public_handbook=thread.public_handbook, only_sent=True)
    target_phase = data.get("phase", thread.phase)

    if target_phase != thread.phase:
        if target_phase == "PEER_REVIEW" and not thread.arch_approved_by:
            raise HttpError(400, "Übergang in PEER_REVIEW erfordert zuerst die Architektur-Freigabe (approve-architecture).")
        if target_phase == "DOCS_READY" and (not thread.arch_approved_by or not thread.peer_reviewed_by):
            raise HttpError(400, "Übergang in DOCS_READY erfordert Architektur-Freigabe und Vier-Augen-Peer-Review.")
        if target_phase == "COMPLETED" and (not thread.arch_approved_by or not thread.peer_reviewed_by):
            raise HttpError(400, "Übergang in COMPLETED erfordert alle Freigabe-Gates und generierte Dokumentation.")

    for attr, value in data.items():
        setattr(thread, attr, value)
    thread.save(update_fields=[*data, "updated_at"])
    return _serialize_thread(thread)


@router.post("/{project_id}/handbook/pull-request", response=dict)
@allow_roles(ROLES_PO_ADMIN, message="Die Handbuchveröffentlichung erfordert PRODUCT_OWNER oder ADMIN.")
def publish_handbook(request, project_id: UUID):
    from .handbook_pr import propose_handbook

    return propose_handbook(get_object_or_404(Project, pk=project_id))


@router.patch("/{project_id}/threads/{thread_id}", response=ThreadHandbook)
@allow_roles(ROLES_PO_ADMIN, message="Die Handbuchfreigabe erfordert PRODUCT_OWNER oder ADMIN.")
def update_thread_handbook(request, project_id: UUID, thread_id: UUID, payload: ThreadHandbook):
    thread = get_object_or_404(ProjectThread, id=thread_id, project_id=project_id)
    thread.public_handbook = payload.public_handbook
    thread.save(update_fields=["public_handbook", "updated_at"])
    return thread


@router.delete("/{project_id}/threads/{thread_id}")
@allow_roles(ROLES_PO_ADMIN, message="Feature-Threads dürfen nur PRODUCT_OWNER oder ADMIN löschen.")
def delete_thread(request, project_id: UUID, thread_id: UUID, task_action: str = "KEEP"):
    """Feature-Thread löschen mit wählbarer Behandlung zugeordneter Tasks (KEEP, WONT_DO, DONE, BLOCKED, DELETE)."""
    thread = get_object_or_404(ProjectThread, id=thread_id, project_id=project_id)
    action = (task_action or "KEEP").upper()
    if action in ("WONT_DO", "DONE", "BLOCKED"):
        task_ids = list(thread.tasks.values_list("pk", flat=True)) if action in ("WONT_DO", "DONE") else []
        thread.tasks.update(status=action, thread=None)
        if task_ids:
            from apps.ai_assistant.automation import finish_halted_runs_for_tasks

            finish_halted_runs_for_tasks(task_ids)
    elif action == "DELETE":
        thread.tasks.all().delete()
    thread.delete()
    return {"success": True, "task_action": action}


@router.post("/{project_id}/toggle-pause")
@allow_roles(ROLES_PO_ADMIN, message="Projekt-Pause erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
def toggle_project_pause(request, project_id: UUID):
    """Not-Aus Schalter für gesamtes Projekt: Pausiert oder reaktiviert das Projekt."""
    project = get_object_or_404(Project, id=project_id)
    project.is_paused = not project.is_paused
    project.save(update_fields=['is_paused'])
    return {"success": True, "project_id": str(project.id), "is_paused": project.is_paused}


@router.post("/{project_id}/threads/{thread_id}/toggle-pause")
@allow_roles(ROLES_PO_ADMIN, message="Thread-Pause erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
def toggle_thread_pause(request, project_id: UUID, thread_id: UUID):
    """Not-Aus Schalter für Feature-Thread: Pausiert oder reaktiviert einen einzelnen Thread."""
    thread = get_object_or_404(ProjectThread, id=thread_id, project_id=project_id)
    thread.is_paused = not thread.is_paused
    thread.save(update_fields=['is_paused'])
    return {"success": True, "thread_id": str(thread.id), "is_paused": thread.is_paused}


# --- Freigabe-Workflows & Confluence-Ersatz (Living Docs) ---

@router.post("/{project_id}/threads/{thread_id}/approve-architecture", response=ProjectThreadOut)
@allow_roles(ROLES_ARCH_ADMIN, message="Architektur-Freigabe erfordert die Rolle ARCHITECT oder ADMIN.")
@transaction.atomic
def approve_architecture(request, project_id: UUID, thread_id: UUID, username: str = ""):
    """
    Stufe 3: Architektur-Gate durch Softwarearchitekt (Rolle ARCHITECT oder ADMIN).
    Gibt den Entwurf frei und schaltet weiter zur Peer-Review-Phase.
    """
    from ninja.errors import HttpError

    thread = get_object_or_404(ProjectThread.objects.select_for_update(), id=thread_id, project_id=project_id)
    if thread.is_paused or (thread.project and thread.project.is_paused):
        raise HttpError(409, "Not-Aus aktiv: Pausierte Threads oder Projekte können nicht freigegeben werden.")

    actor = actor_name(request) or username or fallback_display_name()
    role = getattr(request, "tw_role", "ARCHITECT").upper()
    if role not in ("ARCHITECT", "LEAD_ARCHITECT", "ADMIN"):
        raise HttpError(403, f"Architektur-Freigabe erfordert die Rolle ARCHITECT oder ADMIN (aktuell: {role}).")

    if thread.phase not in ("SPECIFICATION", "IN_DEVELOPMENT", "ARCH_APPROVAL", "PEER_REVIEW"):
        raise HttpError(400, f"Architektur-Freigabe ist in Phase '{thread.phase}' nicht zulässig.")

    review_gate.approve_architecture(thread, actor)
    return _serialize_thread(thread)


@router.post("/{project_id}/threads/{thread_id}/approve-code", response=ProjectThreadOut)
@allow_roles(ROLES_DEV_ARCH_ADMIN, message="Code-Review-Freigabe erfordert DEVELOPER, ARCHITECT oder ADMIN.")
@transaction.atomic
def approve_code_review(request, project_id: UUID, thread_id: UUID, username: str = "Alex"):
    """
    Stufe 4: Peer-Review durch Softwareentwickler (Vier-Augen-Prinzip).
    Erfordert vorliegende Architektur-Freigabe und einen vom Architektur-Freigeber verschiedenen Prüfer.
    Einzige Ausnahme ist der Einzelbetrieb; jede solche Freigabe steht im Verlauf des Threads.
    """
    from django.utils import timezone
    from ninja.errors import HttpError

    thread = get_object_or_404(ProjectThread.objects.select_for_update(), id=thread_id, project_id=project_id)
    if thread.is_paused or (thread.project and thread.project.is_paused):
        raise HttpError(409, "Not-Aus aktiv: Pausierte Threads oder Projekte können nicht freigegeben werden.")

    if not thread.arch_approved_by or not thread.arch_approved_at:
        raise HttpError(400, "Code-Review erfordert zuerst eine abgeschlossene Architektur-Freigabe (Stufe 3).")

    # Ein übergebener Name gilt nur im offenen Betrieb. Mit Anmeldung zählt die angemeldete Person.
    actor = actor_name(request) or username
    if not getattr(request, "tw_authenticated", "") and username and username.lower() != "alex":
        actor = username
    same_person = is_same_person(thread.arch_approved_by, actor)
    if same_person and not review_gate.solo_mode_enabled():
        raise HttpError(
            400,
            f"Vier-Augen-Prinzip verletzt: Code-Review ({actor}) darf nicht durch dieselbe Person erfolgen wie die Architektur-Freigabe ({thread.arch_approved_by}). "
            f"{review_gate.SOLO_HINT}",
        )

    thread.peer_reviewed_by = actor
    thread.peer_reviewed_at = timezone.now()
    thread.phase = 'DOCS_READY'
    thread.save(update_fields=["peer_reviewed_by", "peer_reviewed_at", "phase", "updated_at"])
    if same_person:
        review_gate.record_solo_review(thread)
    return _serialize_thread(thread)


def _run_thread_docs_bg(project_id: UUID, thread_id: UUID, username: str) -> None:
    """Hintergrund-Wrapper für die Doku-Generierung inkl. Status- & Fehlerpersistierung."""
    import logging
    from django.db import close_old_connections

    logger = logging.getLogger("kikokon.api")
    close_old_connections()
    try:
        _execute_thread_docs_generation(project_id, thread_id, username)
    except Exception as exc:
        err_msg = getattr(exc, "message", None) or str(exc)
        ProjectThread.objects.filter(id=thread_id).update(
            docs_generation_status="FAILED",
            docs_generation_error=err_msg,
        )
        logger.error("Thread %s Doku-Generierung fehlgeschlagen: %s", thread_id, err_msg)
    finally:
        close_old_connections()


@router.post("/{project_id}/threads/{thread_id}/generate-docs")
@allow_roles(ROLES_ALL_WRITE)
def generate_thread_documentation(request, project_id: UUID, thread_id: UUID):
    """
    Stufe 5: Startet Living-Documentation-, Runbook- & Schulungsgenerierung als asynchronen Hintergrund-Job.
    """
    import os
    import sys
    import threading
    from ninja.errors import HttpError

    thread = get_object_or_404(ProjectThread.objects.select_related('project'), id=thread_id, project_id=project_id)
    if thread.is_paused or (thread.project and thread.project.is_paused):
        raise HttpError(409, "Not-Aus aktiv: Dokumentation kann für pausierte Threads nicht generiert werden.")

    if thread.docs_generation_status == "RUNNING":
        return {
            "success": True,
            "status": "RUNNING",
            "message": "Dokumentations-Generierung läuft bereits im Hintergrund.",
            "documentation_markdown": thread.documentation_markdown,
            "runbook_markdown": thread.runbook_markdown,
            "training_markdown": thread.training_markdown,
        }

    maintenance.require_off()
    thread.docs_generation_status = "RUNNING"
    thread.docs_generation_error = ""
    thread.save(update_fields=["docs_generation_status", "docs_generation_error", "updated_at"])

    username = actor_identity(request) or "doc-generator"
    if "test" in sys.argv or os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            return _execute_thread_docs_generation(project_id, thread_id, username)
        except HttpError as exc:
            ProjectThread.objects.filter(id=thread_id).update(
                docs_generation_status="FAILED",
                docs_generation_error=str(exc.message),
            )
            raise

    threading.Thread(
        target=_run_thread_docs_bg,
        args=(project_id, thread_id, username),
        daemon=True,
    ).start()

    return {
        "success": True,
        "status": "RUNNING",
        "message": "Generierung im Hintergrund gestartet – du kannst das Fenster jederzeit schließen.",
        "documentation_markdown": thread.documentation_markdown,
        "runbook_markdown": thread.runbook_markdown,
        "training_markdown": thread.training_markdown,
    }


@maintenance.guarded("Thread-Doku erzeugen")
def _execute_thread_docs_generation(project_id: UUID, thread_id: UUID, username: str) -> dict:
    """Führt die KI-Doku-, Runbook- und Schulungsgenerierung synchron aus."""
    import re
    from pathlib import Path
    from django.conf import settings
    from ninja.errors import HttpError
    from apps.ai_assistant.services import OllamaService
    from apps.ai_assistant.gemini_service import GeminiAuditService
    from apps.ai_assistant.litellm_service import LiteLLMService

    thread = get_object_or_404(ProjectThread.objects.select_related('project'), id=thread_id, project_id=project_id)
    is_final_approved = bool(thread.arch_approved_by and thread.peer_reviewed_by)

    tasks = thread.tasks.prefetch_related('snippets').all()

    # Aggregiere den Kontext
    context_lines = [
        f"# Projekt: {thread.project.name}",
        f"## Feature-Thread: {thread.title}",
        f"**Ziel / User Story:** {thread.objective}",
        f"**Architektur-Freigabe:** Durch {thread.arch_approved_by} am {thread.arch_approved_at.isoformat() if thread.arch_approved_at else '-'}",
        f"**Code-Review:** Durch {thread.peer_reviewed_by} am {thread.peer_reviewed_at.isoformat() if thread.peer_reviewed_at else '-'}",
        "\n### Zugehörige Tasks & Code-Komponenten:"
    ]

    for t in tasks:
        context_lines.append(f"- **Task: {t.title}** ({t.category}, Status: {t.status}, Skill: {t.required_skill})")
        if t.device_target:
            context_lines.append(f"  Zielgerät: {t.device_target}")
        for s in t.snippets.all():
            context_lines.append(f"  * Snippet [{s.snippet_type}] {s.title}:\n```\n{s.code_content[:400]}\n```")

    full_context = "\n".join(context_lines)

    training_audience = "Endanwender & Support"
    try:
        from apps.system_settings.models import SystemSettings
        training_audience = SystemSettings.get_solo().default_training_audience or training_audience
    except Exception:
        pass

    prompt = (
        "Du bist ein Senior IT-Architekt, Technical Writer und Trainer für Enterprise- und E-Government-Systeme.\n"
        "Erstelle auf Basis der folgenden Tasks und Code-Snippets eine vollständige technische Dokumentation, ein Betriebshandbuch und praxisnahe Schulungsunterlagen.\n\n"
        "Strukturiere deine Antwort exakt in drei Abschnitte mit folgenden Trennern:\n"
        "=== DOKUMENTATION ===\n"
        "(Hier: Funktionsbeschreibung, Architektur-Entscheidungen ADR, beteiligte Komponenten, Datenfluss)\n\n"
        "=== BETRIEBSHANDBUCH ===\n"
        "(Hier: Deployment-Schritte, Schnittstellen, Umgebungsvariablen, Wartung, Rollback-Plan, Troubleshooting)\n\n"
        "=== SCHULUNGSUNTERLAGEN ===\n"
        f"(Zielgruppe: {training_audience}. Hier: verständliche Schritt-für-Schritt-Anleitung für die tägliche Arbeit, Praxisbeispiel/Übungsszenario, häufige Fehler & 1st-Level-FAQ)\n\n"
        f"Kontext:\n{full_context}"
    )

    raw_response = ""
    llm_succeeded = False
    litellm = LiteLLMService()
    gemini = GeminiAuditService()

    if litellm.is_configured():
        raw_response = litellm.chat_completion(
            messages=[{"role": "user", "content": prompt}],
            user_id=username,
        )
        llm_succeeded = bool(raw_response and not raw_response.startswith("[LiteLLM"))
    elif gemini.is_configured():
        import requests as http_req
        try:
            resp = http_req.post(
                gemini.api_url,
                headers={"Content-Type": "application/json", "x-goog-api-key": gemini.api_key},
                json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048}},
                timeout=30,
            )
            if resp.status_code == 200:
                candidates = resp.json().get("candidates", [])
                if candidates and "content" in candidates[0]:
                    parts = candidates[0]["content"].get("parts", [])
                    if parts:
                        raw_response = parts[0].get("text", "")
                        llm_succeeded = bool(raw_response.strip())
        except Exception:
            llm_succeeded = False
    else:
        ollama = OllamaService()
        res = ollama.execute_prompt(user_prompt=prompt, purpose="CUSTOM")
        raw_response = res.get("response", "")
        llm_succeeded = bool(res.get("status_ok") and raw_response and not raw_response.startswith("[SIMULIERTER FALLBACK"))

    if not llm_succeeded:
        try:
            from apps.ai_assistant.worker_service import WorkerService
            worker = WorkerService()
            repo_cwd = thread.project.repo_path.strip() if (thread.project and thread.project.repo_path) else None
            for cli_name in ("claude", "agy"):
                cli_res = worker.execute_cli(
                    cli=cli_name,
                    prompt=prompt,
                    timeout_sec=240,
                    auto_wake=True,
                    purpose="CUSTOM",
                    cwd=repo_cwd,
                    thread=thread,
                )
                if cli_res.get("success") and (cli_res.get("output") or "").strip():
                    raw_response = cli_res["output"]
                    llm_succeeded = True
                    break
        except Exception:
            llm_succeeded = False

    if not llm_succeeded:
        raise HttpError(
            503,
            "Kein KI-Modell (LiteLLM, Gemini, Ollama oder Worker-CLI) erreichbar. Bitte Konfiguration in den Einstellungen prüfen.",
        )

    # Teile in Doku, Betriebshandbuch und Schulungsunterlagen auf
    doc_text = raw_response
    runbook_text = ""
    training_text = ""
    if "=== SCHULUNGSUNTERLAGEN ===" in raw_response:
        before_training, training_part = raw_response.split("=== SCHULUNGSUNTERLAGEN ===", 1)
        training_text = training_part.strip()
    else:
        before_training = raw_response

    if "=== DOKUMENTATION ===" in before_training and "=== BETRIEBSHANDBUCH ===" in before_training:
        parts = before_training.split("=== BETRIEBSHANDBUCH ===", 1)
        doc_text = parts[0].replace("=== DOKUMENTATION ===", "").strip()
        runbook_text = parts[1].strip()
    elif "=== BETRIEBSHANDBUCH ===" in before_training:
        parts = before_training.split("=== BETRIEBSHANDBUCH ===", 1)
        doc_text = parts[0].strip()
        runbook_text = parts[1].strip()

    # Speichern in DB
    thread.documentation_markdown = doc_text
    thread.runbook_markdown = runbook_text or "Betriebshandbuch automatisch generiert."
    thread.training_markdown = training_text or "Schulungsunterlagen automatisch generiert."
    thread.docs_generation_status = "COMPLETED"
    thread.docs_generation_error = ""
    fields = [
        "documentation_markdown", "runbook_markdown", "training_markdown",
        "docs_generation_status", "docs_generation_error", "updated_at",
    ]
    with transaction.atomic():
        # Während des Modelllaufs kann die Code-Freigabe verfallen sein (TW-821).
        if is_final_approved and ProjectThread.objects.select_for_update().exclude(peer_reviewed_by="").filter(pk=thread.pk).exists():
            thread.phase = 'COMPLETED'
            thread.status = 'COMPLETED'
            fields.extend(["phase", "status"])
        thread.save(update_fields=fields)

    # Speichern im persistenten DATA_DIR/runbooks statt im Quellbaum (W9 / O11)
    saved_file = None
    try:
        slug = re.sub(r'[^a-zA-Z0-9_\-]', '-', thread.title.lower()).strip('-')
        runbooks_dir = Path(settings.DATA_DIR) / "runbooks"
        runbooks_dir.mkdir(parents=True, exist_ok=True)
        file_path = runbooks_dir / f"{slug}.md"

        file_content = (
            f"# {thread.title} • Feature Documentation, Runbook & Schulung\n\n"
            f"> Projekt: **{thread.project.name}** | Freigegeben durch: {thread.arch_approved_by} (Architektur), {thread.peer_reviewed_by} (Code)\n\n"
            f"## 1. Technische Dokumentation & ADR\n\n{doc_text}\n\n"
            f"---\n\n## 2. Betriebshandbuch (Runbook)\n\n{runbook_text}\n\n"
            f"---\n\n## 3. Schulungsunterlagen & Anwenderleitfaden\n\n{thread.training_markdown}\n"
        )
        file_path.write_text(file_content, encoding="utf-8")
        saved_file = str(file_path)
    except Exception:
        saved_file = None

    return {
        "success": True,
        "status": "COMPLETED",
        "message": (
            "Dokumentation, Betriebshandbuch und Schulungsunterlagen erfolgreich generiert."
            if is_final_approved
            else "Entwurfs-Unterlagen generiert (Abschluss auf COMPLETED folgt nach Architektur-Freigabe & Peer-Review)."
        ),
        "file_path": saved_file,
        "documentation_markdown": thread.documentation_markdown,
        "runbook_markdown": thread.runbook_markdown,
        "training_markdown": thread.training_markdown,
    }


# ==============================================================================
# F-01: Vorhaben-Intake mit KI-Begleitung & Portfolio-Übernahme (PRM)
# ==============================================================================

@router.post("/intake/chat", response=IntakeChatResponse)
@allow_roles(ROLES_ALL_WRITE)
def chat_intake(request, payload: IntakeChatRequest):
    """
    Dialoggeführter Vorhaben-Intake für Kunden und Stakeholder.
    Fragt gezielt nach Ausgangssituation, Ziel und Dringlichkeit.
    """
    customer = payload.customer_name or "Kunde"
    msg = payload.user_message.strip()

    # Heuristische / KI-gestützte Strukturierung
    extracted_title = f"Vorhaben: {msg[:50]}..." if len(msg) > 10 else f"Neues Vorhaben ({customer})"
    needs = f"Kundenbedürfnis ({customer}): {msg}"
    objective = f"Erfolgreiche Realisierung von: {msg}"
    
    # Antwort des KI-Intake-Assistenten
    ai_reply = (
        f"Vielen Dank {customer}! Ich habe deine Anforderungen erfasst:\n\n"
        f"• **Ausgangssituation:** {msg}\n"
        f"• **Vorläufiges Ziel:** {objective}\n"
        f"• **Empfohlenes Initial-Budget:** ca. 25 Story Points\n\n"
        f"Dieses Vorhaben ist jetzt bereit für die Übernahme durch den Portfoliomanager."
    )

    return IntakeChatResponse(
        ai_reply=ai_reply,
        extracted_title=extracted_title,
        extracted_needs=needs,
        extracted_objective=objective,
        suggested_budget_sp=25,
        is_ready_for_conversion=True,
    )


@router.post("/intake/convert", response=ProjectOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def convert_intake_to_project(request, payload: ConvertIntakeRequest):
    """
    Portfoliomanager übernimmt das strukturierte Vorhaben und wandelt es in ein verbindliches Projekt um.
    """
    project = Project.objects.create(
        name=payload.project_name,
        description=payload.needs_summary,
        status="PLANNING",
        portfolio_prio=payload.portfolio_prio,
        allocated_budget_sp=payload.allocated_budget_sp,
        intake_customer_name=payload.customer_name,
        intake_needs_summary=payload.needs_summary,
        target_objective=payload.target_objective,
    )

    # Erzeuge direkt den ersten Initial-Thread für das Projekt
    ProjectThread.objects.create(
        project=project,
        title="1. Anforderungsanalyse & MVP-Spezifikation",
        objective=payload.target_objective,
        phase="SPECIFICATION",
        status="ACTIVE",
        priority="HIGH",
    )

    return get_project(request, project.id)


@router.post("/{project_id}/reapprove-budget")
@allow_roles(ROLES_PO_ADMIN, message="Budget-Nachgenehmigung erfordert PRODUCT_OWNER oder ADMIN.")
def reapprove_project_budget(request, project_id: UUID, add_sp: int = 25):
    """
    F-03: Portfoliomanager genehmigt nach Schwellenwert-Erreichen ein zusätzliches Budget.
    """
    project = get_object_or_404(Project, id=project_id)
    project.allocated_budget_sp += add_sp
    project.budget_threshold_warned = False
    project.budget_reapproval_required = False
    project.save(update_fields=['allocated_budget_sp', 'budget_threshold_warned', 'budget_reapproval_required'])
    return {
        "success": True,
        "project_id": str(project.id),
        "new_budget_sp": project.allocated_budget_sp,
        "message": f"Zusätzliches Budget von {add_sp} SP genehmigt. Projekt läuft regulär weiter."
    }


# ==============================================================================
# F-20: Lastenheft-Analyse & Automatische Thread-Strukturierung
# ==============================================================================

@router.post("/{project_id}/specification/analyze", response=SpecificationAnalysisResponse)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def analyze_and_structure_specification(request, project_id: UUID, payload: SpecificationUploadRequest):
    """
    Analysiert ein hochgeladenes oder eingefügtes Lastenheft (Requirements Specification)
    mittels KI und erzeugt daraus automatisch eine saubere Feature-Thread-Architektur inkl. Tasks.
    """
    from apps.tasks.models import Task
    project = get_object_or_404(Project, id=project_id)
    doc_text = payload.document_text.strip()
    doc_title = payload.document_title.strip() or "Lastenheft / Fachspezifikation"

    # KI-gestützte oder heurischtische Extraktion der Domänen
    lower_text = doc_text.lower()

    # Struktur-Erkennung
    identified_threads = []
    
    # 1. Authentifizierung & Stammdaten
    if any(k in lower_text for k in ["authentifizierung", "id austria", "login", "benutzer", "identität", "bpk", "sso"]):
        identified_threads.append(SpecificationAnalysisThread(
            title="Bürger- & Benutzeridentifikation (ID Austria / SSO)",
            objective="Rechtssichere Authentifizierung, Rollenzuweisung und Stammdatenübernahme nach E-Gov-Standards.",
            description="Anbindung an den Identitätsverbund, Session-Handling und Berechtigungsprüfung.",
            priority="HIGH",
            estimated_sp=8,
            sample_tasks=[
                "SAML2 / OpenID-Connect Token Validierung implementieren",
                "Stammdaten-Mapping (bPK / Meldedaten) aufbauen",
                "Rollen- und Berechtigungsprüfung nach dem Least-Privilege-Prinzip"
            ]
        ))

    # 2. Fachlogik & Validierung
    if any(k in lower_text for k in ["antrag", "förderung", "prüfung", "kataster", "grundbuch", "gis", "berechnung", "plausibilität"]):
        identified_threads.append(SpecificationAnalysisThread(
            title="Antrags-Vorprüfung & Registerabgleich (Fachlogik)",
            objective="Automatisierte Plausibilitätsprüfungen, Registerabgleiche (GIS/Kataster) und Bewilligungsberechnung.",
            description="Fachliche Kernregeln zur Prüfung von Förderanträgen und Schwellenwerten.",
            priority="CRITICAL",
            estimated_sp=13,
            sample_tasks=[
                "Eingabevalidierung & Vollständigkeitsprüfung der Formulardaten",
                "Automatisierte Schnittstellenabfrage gegen Register",
                "Berechnungsengine für Fördersätze und Deckelungen"
            ]
        ))

    # 3. Schnittstellen & Buchungssystem
    if any(k in lower_text for k in ["sap", "buchung", "auszahlung", "schnittstelle", "finanz", "lho", "konto", "sepa"]):
        identified_threads.append(SpecificationAnalysisThread(
            title="Haushalt & Auszahlungs-Schnittstelle (SAP / LHO)",
            objective="Revisionssichere Anweisung der bewilligten Mittel an die Landesbuchhaltung nach dem Vier-Augen-Prinzip.",
            description="SEPA/SAP-Schnittstellenanbindung mit strikter Buchungsbeleg-Referenzierung.",
            priority="HIGH",
            estimated_sp=8,
            sample_tasks=[
                "Rechtliche Vier-Augen-Gegenzeichnung (Human Challenge)",
                "Generierung von SAP-Buchungsbelegen nach Landeshaushaltsordnung",
                "Transaktions-Auditlog und Quittungs-Rückmeldung"
            ]
        ))

    # 4. Fallback: Allgemeine Modulzerlegung falls Text generisch
    if not identified_threads:
        identified_threads = [
            SpecificationAnalysisThread(
                title="1. Modul: Daten-Ingest & Erfassung",
                objective="Erfassung der im Lastenheft definierten Eingabedaten und strukturierte Speicherung.",
                description=f"Basierend auf Lastenheft '{doc_title}'.",
                priority="HIGH",
                estimated_sp=8,
                sample_tasks=["Datenmodell definieren", "REST-API Endpunkte anlegen"]
            ),
            SpecificationAnalysisThread(
                title="2. Modul: Fachliche Verarbeitungslogik",
                objective="Verarbeitung und Transformation der Daten gemäß Spezifikationskriterien.",
                description="Zentrale Business-Logik.",
                priority="HIGH",
                estimated_sp=13,
                sample_tasks=["Regel-Engine implementieren", "Fehlerbehandlung & Alerts"]
            ),
            SpecificationAnalysisThread(
                title="3. Modul: Reporting, Abnahme & Export",
                objective="Erzeugung von Bescheiden, Exporten und Revisionsberichten.",
                description="Abschließende Fachverfahrensstufe.",
                priority="MEDIUM",
                estimated_sp=5,
                sample_tasks=["Export-Schnittstelle aufbauen", "Abnahmetests durchführen"]
            )
        ]

    # Speichere die Threads direkt im Projekt ab
    created_count = 0
    total_sp = 0
    for t_spec in identified_threads:
        th = ProjectThread.objects.create(
            project=project,
            title=t_spec.title,
            objective=t_spec.objective,
            description=f"{t_spec.description}\n\n[Quelle: Lastenheft '{doc_title}']",
            priority=t_spec.priority,
            phase="SPECIFICATION",
            status="ACTIVE",
        )
        created_count += 1
        total_sp += t_spec.estimated_sp

        # Lege auch die abgeleiteten Beispiel-Tasks an
        for task_title in t_spec.sample_tasks:
            is_dev = "vier-augen" in task_title.lower() or "human" in task_title.lower()
            Task.objects.create(
                task_kind=payload.task_kind,
                project=project,
                thread=th,
                title=task_title,
                description=f"Automatisch aus Lastenheft '{doc_title}' abgeleitete Fachaufgabe.",
                status="TODO",
                priority=t_spec.priority,
                category="GENERAL",
                story_points=max(1, t_spec.estimated_sp // len(t_spec.sample_tasks)),
                is_for_developer=is_dev,
            )

    # Aktualisiere das Projektziel & Beschreibung falls noch generisch
    if not project.target_objective:
        project.target_objective = f"Umsetzung des Lastenhefts '{doc_title}'"
        project.save(update_fields=['target_objective'])

    exec_summary = (
        f"Das Lastenheft '{doc_title}' ({len(doc_text)} Zeichen) wurde erfolgreich analysiert. "
        f"Es wurden {created_count} modulare Feature-Threads mit insgesamt {total_sp} geschätzten Story Points "
        f"identifiziert und direkt im Projekt angelegt."
    )

    reqs = [
        "Einhaltung der definierten Datenmodelle und Schnittstellenprotokolle",
        "Rechtssichere Protokollierung und Nachvollziehbarkeit aller Fachschritte",
        "Modulare Entkoppelung der Frontend-, Fachlogik- und Backend-Stufen",
        "Automatische Einhaltung von Sicherheits- und Barrierefreiheitsstandards",
    ]

    return SpecificationAnalysisResponse(
        project_id=project.id,
        project_name=project.name,
        document_title=doc_title,
        executive_summary=exec_summary,
        extracted_technical_requirements=reqs,
        identified_threads=identified_threads,
        total_suggested_sp=total_sp,
        created_threads_count=created_count,
    )


# --- Releaseplan (PO Release-Pakete & User-Bericht) ---

def _project_releases_q(project: Project) -> Q:
    primary = project.primary_application
    return Q(project=project) | Q(application=primary) if primary else Q(project=project)


def _flat_refs(refs) -> dict:
    """Image-Refs als {Name: Text}. Ältere APEX-Nachweise (TW-177) speicherten verschachtelte Werte – nie mit 500 abbrechen."""
    if not isinstance(refs, dict):
        return {}
    import json as _json

    return {str(k): v if isinstance(v, str) else _json.dumps(v, ensure_ascii=False, sort_keys=True) for k, v in refs.items()}


def _serialize_release(rel: ProjectRelease) -> ProjectReleaseOut:
    tasks = sort_release_tasks(rel.tasks.all())
    conflicts = release_order_conflicts(tasks)
    prefetched = getattr(rel, "_prefetched_objects_cache", None) or {}
    if "stage_deployments" in prefetched:
        stage_deps = list(prefetched["stage_deployments"])
    else:
        stage_deps = list(rel.stage_deployments.select_related("stage").all())
    return ProjectReleaseOut(
        id=rel.id,
        project_id=rel.project_id,
        application_id=rel.application_id,
        release_kind=rel.release_kind or "FEATURE",
        version=rel.version,
        title=rel.title,
        order=rel.order,
        target_date=rel.target_date,
        goal=rel.goal,
        target_date_kind=rel.target_date_kind,
        constraints=rel.constraints,
        target_structure=rel.target_structure,
        process_diagram=rel.process_diagram,
        target_branch=rel.target_branch,
        base_release_id=rel.base_release_id,
        stage_deployments=[
            ReleaseStageDeploymentOut(
                stage_id=d.stage_id,
                stage_name=d.stage.name,
                stage_role=d.stage_role or d.stage.role,
                status=d.status,
                source_image_refs=_flat_refs(d.source_image_refs),
                image_refs=_flat_refs(d.image_refs),
                deployed_image=d.deployed_image,
                deployed_at=d.deployed_at,
                worker_update=d.worker_update,
            )
            for d in stage_deps
        ],
        status=rel.status,
        delete_block_reason=release_delete_block_reason(rel, sorted(tasks, key=lambda task: (task.task_number or 0, task.created_at))),
        release_notes_user=rel.release_notes_user,
        release_notes_updated_by=rel.release_notes_updated_by,
        release_notes_updated_at=rel.release_notes_updated_at,
        history_diagram=rel.history_diagram,
        history_captured_at=rel.history_captured_at,
        history_generation_status=release_artifacts.stored_status(rel),
        git_tag=rel.git_tag,
        forgejo_milestone_id=rel.forgejo_milestone_id,
        deployed_test_at=rel.deployed_test_at,
        deployed_prod_at=rel.deployed_prod_at,
        prod_commit_sha=rel.prod_commit_sha,
        rollback=rel.rollback or {},
        backmerge=rel.backmerge or {},
        tasks_total=len(tasks),
        tasks_merged=sum(1 for t in tasks if t.forgejo_pr_merged or t.status in ("DONE", "CLOSED")),
        tasks_done=sum(1 for t in tasks if t.status in ("DONE", "CLOSED")),
        tasks=[
            ReleaseTaskSummaryOut(
                id=t.id,
                title=t.title,
                status=t.status,
                category=t.category,
                forgejo_issue_number=t.forgejo_issue_number,
                forgejo_pr_url=t.forgejo_pr_url,
                forgejo_pr_number=t.forgejo_pr_number,
                forgejo_pr_merged=t.forgejo_pr_merged,
                task_key=t.task_key or "",
                release_position=t.release_position,
                order_conflicts=conflicts[t.id],
            )
            for t in tasks
        ],
        order_version=release_order_version(tasks),
        order_warnings=[f"{t.task_key or t.title}: {msg}" for t in tasks for msg in conflicts[t.id]],
        created_at=rel.created_at,
        updated_at=rel.updated_at,
    )


def _parse_semver(version: str) -> Optional[tuple[int, int, int]]:
    import re

    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)\s*$", version or "", re.IGNORECASE)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _highest_project_semver(project: Project, exclude_release_id: Optional[UUID] = None) -> tuple[int, int, int]:
    qs = ProjectRelease.objects.filter(_project_releases_q(project)).distinct()
    if exclude_release_id:
        qs = qs.exclude(id=exclude_release_id)
    parsed = [p for r in qs if (p := _parse_semver(r.version)) is not None]
    if not parsed:
        return (1, 0, 0)
    return max(parsed)


def _compute_next_semver(project: Project, bump_type: str, exclude_release_id: Optional[UUID] = None) -> str:
    qs = ProjectRelease.objects.filter(_project_releases_q(project)).distinct()
    if exclude_release_id:
        qs = qs.exclude(id=exclude_release_id)
    parsed = [p for r in qs if (p := _parse_semver(r.version)) is not None]
    if not parsed:
        if bump_type == "MAJOR":
            return "v1.0.0"
        if bump_type == "MINOR":
            return "v1.0.0"
        return "v1.0.1"
    major, minor, patch = max(parsed)
    if bump_type == "MAJOR":
        return f"v{major + 1}.0.0"
    if bump_type == "MINOR":
        return f"v{major}.{minor + 1}.0"
    return f"v{major}.{minor}.{patch + 1}"


def _next_draft_version_for_qs(qs) -> str:
    return next_draft_version(qs)


def _next_draft_version(project: Project) -> str:
    return _next_draft_version_for_qs(ProjectRelease.objects.filter(_project_releases_q(project)))


@router.get("/{project_id}/releases/semver-preview", response=ReleaseSemverPreviewOut)
def get_release_semver_preview(request, project_id: UUID):
    """Liefert die nächste Patch-, Minor- und Major-Version gemäß zentraler SemVer-Regel."""
    project = get_object_or_404(Project, id=project_id)
    qs = ProjectRelease.objects.filter(_project_releases_q(project)).distinct()
    has_semver = any(_parse_semver(r.version) is not None for r in qs)
    highest = _highest_project_semver(project)
    return ReleaseSemverPreviewOut(
        current_highest=f"v{highest[0]}.{highest[1]}.{highest[2]}" if has_semver else "keine",
        next_patch=_compute_next_semver(project, "PATCH"),
        next_minor=_compute_next_semver(project, "MINOR"),
        next_major=_compute_next_semver(project, "MAJOR"),
    )


@router.get("/{project_id}/releases/", response=list[ProjectReleaseOut])
def list_releases(request, project_id: UUID):
    """Alle Releases eines Projekts (inkl. Patch-Releases seiner Hauptanwendung) abrufen."""
    from django.db.models import F

    project = get_object_or_404(Project, id=project_id)
    releases = (
        ProjectRelease.objects.filter(_project_releases_q(project))
        .distinct()
        .prefetch_related("tasks__thread__blocked_by", "stage_deployments__stage")
        .order_by(F("order").asc(nulls_last=True), F("target_date").asc(nulls_last=True), "created_at")
    )
    return [_serialize_release(r) for r in releases]


@router.post("/{project_id}/releases/", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
@transaction.atomic
def create_release(request, project_id: UUID, payload: ProjectReleaseIn):
    """Neues PO-Releasepaket im Projekt (und dessen Hauptanwendung) anlegen."""
    project = get_object_or_404(Project, id=project_id)
    data = payload.dict()
    task_ids = data.pop("task_ids")
    data["target_structure"] = (data.get("target_structure") or "").strip()
    validate_base_release_id(data.get("base_release_id"))
    raw_version = (data.get("version") or "").strip()
    if not raw_version:
        data["version"] = _next_draft_version(project)
    else:
        data["version"] = raw_version
    rel = ProjectRelease.objects.create(
        project=project,
        application=project.primary_application,
        **data,
    )
    if task_ids:
        assign_release_task_records(rel, ReleaseAssignTasksIn(task_ids=task_ids))
    return _serialize_release(rel)


@router.post("/{project_id}/releases/{release_id}/assign-version", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def assign_release_version(request, project_id: UUID, release_id: UUID, payload: ReleaseAssignVersionIn):
    """Vergibt nachträglich eine SemVer-Releasenummer gemäß zentraler Vorgabe (PATCH/MINOR/MAJOR)."""
    from ninja.errors import HttpError

    project = get_object_or_404(Project, id=project_id)
    rel = get_object_or_404(
        ProjectRelease.objects.filter(_project_releases_q(project)).prefetch_related("tasks"),
        id=release_id,
    )
    if rel.status == "DEPLOYED_PROD":
        raise HttpError(400, "Bereits auf Prod ausgerollte Releases können nicht neu nummeriert werden.")

    if payload.custom_version and payload.custom_version.strip():
        next_version = payload.custom_version.strip()
    else:
        next_version = _compute_next_semver(project, payload.bump_type, exclude_release_id=rel.id)

    if ProjectRelease.objects.filter(_project_releases_q(project)).exclude(id=rel.id).filter(version=next_version).exists():
        raise HttpError(400, f"Version '{next_version}' existiert in diesem Projekt bzw. dieser Anwendung bereits.")

    remember_draft_version(rel, next_version)
    rel.version = next_version
    rel.git_tag = next_version
    rel.save(update_fields=["version", "draft_version", "git_tag", "updated_at"])
    return _serialize_release(rel)


@router.put("/{project_id}/releases/{release_id}", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_release(request, project_id: UUID, release_id: UUID, payload: ProjectReleaseUpdateIn):
    """Release-Metadaten, Status oder Enduser-Bericht aktualisieren."""
    project = get_object_or_404(Project, id=project_id)
    rel = get_object_or_404(ProjectRelease.objects.filter(_project_releases_q(project)), id=release_id)
    return _serialize_release(update_release_metadata(rel, payload, actor=actor_name(request)))


def history_artifacts_response(rel: ProjectRelease, state: dict) -> dict:
    rel.refresh_from_db()
    return {"state": state, "release": _serialize_release(rel).dict()}


def start_history_artifacts(request, rel: ProjectRelease, payload: ReleaseHistoryArtifactsIn):
    state = _diagram_guard(lambda: release_artifacts.start(rel, actor=actor_name(request), overwrite=payload.overwrite))
    return 202, history_artifacts_response(rel, state)


@router.get("/{project_id}/releases/{release_id}/history-artifacts", response=dict)
def get_history_artifacts(request, project_id: UUID, release_id: UUID):
    """TW-418: Stand der KI-Erzeugung von Bericht und Diagramm samt aktuellem Release (die Oberfläche fragt nach)."""
    _, rel = _diagram_release(project_id, release_id)
    state = release_artifacts.view(rel)
    return history_artifacts_response(rel, state)


@router.post("/{project_id}/releases/{release_id}/history-artifacts", response={202: dict})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def generate_history_artifacts(request, project_id: UUID, release_id: UUID, payload: ReleaseHistoryArtifactsIn):
    """TW-418: Bericht und Diagramm nachträglich per KI erzeugen (Hintergrund; ersetzt nichts ohne Bestätigung)."""
    _, rel = _diagram_release(project_id, release_id)
    return start_history_artifacts(request, rel, payload)


def _diagram_release(project_id: UUID, release_id: UUID):
    project = get_object_or_404(Project, id=project_id)
    return project, get_object_or_404(ProjectRelease.objects.filter(_project_releases_q(project)), id=release_id)


def _diagram_guard(call):
    from ninja.errors import HttpError

    from .diagram_suggestion import DiagramSuggestionError

    try:
        return call()
    except DiagramSuggestionError as exc:
        raise HttpError(exc.status, str(exc))


@router.get("/{project_id}/releases/{release_id}/diagram-suggestion", response=dict)
def get_diagram_suggestion(request, project_id: UUID, release_id: UUID):
    """Stand des KI-Vorschlags für das Prozessdiagramm (die Oberfläche fragt nach, solange er läuft)."""
    from . import diagram_suggestion

    _, rel = _diagram_release(project_id, release_id)
    return diagram_suggestion.view(rel)


@router.post("/{project_id}/releases/{release_id}/diagram-suggestion", response={202: dict})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def start_diagram_suggestion(request, project_id: UUID, release_id: UUID):
    """Lässt die KI ein Prozessdiagramm vorschlagen. Der Lauf läuft im Hintergrund; übernommen wird nichts von selbst."""
    from . import diagram_suggestion

    project, rel = _diagram_release(project_id, release_id)
    actor = actor_name(request)
    return 202, _diagram_guard(lambda: diagram_suggestion.start(rel, project, actor))


@router.delete("/{project_id}/releases/{release_id}/diagram-suggestion", response=dict)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def discard_diagram_suggestion(request, project_id: UUID, release_id: UUID):
    """Verwirft den Vorschlag der KI."""
    from . import diagram_suggestion

    _, rel = _diagram_release(project_id, release_id)
    return diagram_suggestion.discard(rel)


@router.delete("/{project_id}/releases/{release_id}")
@allow_roles(ROLES_PO_ADMIN, message="Releases dürfen nur PRODUCT_OWNER oder ADMIN löschen.")
def delete_release(request, project_id: UUID, release_id: UUID):
    """Release löschen (Tasks bleiben erhalten, Zuordnung wird gelöst)."""
    project = get_object_or_404(Project, id=project_id)
    rel = get_object_or_404(ProjectRelease.objects.filter(_project_releases_q(project)), id=release_id)
    delete_release_record(rel)
    return {"success": True}


def apply_release_task_assignment(rel: ProjectRelease, payload: ReleaseAssignTasksIn) -> ReleaseAssignTasksOut:
    added_task_keys, removed_task_keys = assign_release_task_records(rel, payload)
    rel = ProjectRelease.objects.prefetch_related("tasks").get(id=rel.id)
    base = _serialize_release(rel)
    return ReleaseAssignTasksOut(
        **base.dict(),
        added_task_keys=added_task_keys,
        removed_task_keys=removed_task_keys,
    )


@router.post("/{project_id}/releases/{release_id}/tasks", response=ReleaseAssignTasksOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def assign_release_tasks(request, project_id: UUID, release_id: UUID, payload: ReleaseAssignTasksIn):
    """Ordnet einem Release Tasks zu: mode="add" (Standard) ergänzt, mode="replace" setzt die Liste exakt."""
    project = get_object_or_404(Project, id=project_id)
    rel = get_object_or_404(ProjectRelease.objects.filter(_project_releases_q(project)), id=release_id)
    return apply_release_task_assignment(rel, payload)


@router.put("/{project_id}/releases/{release_id}/order", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_release_order(request, project_id: UUID, release_id: UUID, payload: ReleaseOrderIn):
    """TW-337: Speichert die vollständige Task-Reihenfolge des Releases (mit Prüfung auf veraltete Stände)."""
    project = get_object_or_404(Project, id=project_id)
    rel = get_object_or_404(ProjectRelease.objects.filter(_project_releases_q(project)), id=release_id)
    return apply_release_order(rel, payload)


def apply_release_order(rel: ProjectRelease, payload: ReleaseOrderIn) -> ProjectReleaseOut:
    save_release_order(rel, payload)
    return _serialize_release(ProjectRelease.objects.get(id=rel.id))


@router.post("/{project_id}/releases/{release_id}/release-notes-draft", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def generate_release_notes_draft(request, project_id: UUID, release_id: UUID):
    """Erstellt einen leicht lesbaren Enduser-Änderungsbericht (Vorschlag) für das Release."""
    project = get_object_or_404(Project, id=project_id)
    rel = get_object_or_404(
        ProjectRelease.objects.filter(_project_releases_q(project)).prefetch_related("tasks"),
        id=release_id,
    )
    save_user_release_notes_draft(rel)
    return _serialize_release(rel)


class HotfixReleaseIn(Schema):
    version: str = Field("", max_length=50)
    title: str = Field("", max_length=200)
    prod_commit_sha: str = Field("", max_length=64)
    # Weicht der vermerkte Prod-Stand vom laufenden Build ab: ausdrücklich vom laufenden Stand abzweigen
    use_running_commit: bool = False


@router.get("/{project_id}/hotfix-release", response=dict)
def preview_hotfix_release(request, project_id: UUID):
    """Vorschau: Basis-Release, Version (Prod plus Patch), Zweig und ob der Prod-Commit bekannt ist. Legt nichts an."""
    from . import services_hotfix as hotfix

    return hotfix.preview(get_object_or_404(Project, id=project_id))


@router.post("/{project_id}/hotfix-release", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ADMIN, message="Hotfix-Releases erfordern PRODUCT_OWNER oder ADMIN.")
def create_hotfix_release(request, project_id: UUID, payload: HotfixReleaseIn):
    """Legt das Hotfix-Release an und zweigt `hotfix/x.y.z` beim Git-Server genau vom Prod-Commit des Basis-Release ab."""
    from ninja.errors import HttpError

    from . import services_hotfix as hotfix

    project = get_object_or_404(Project, id=project_id)
    actor = actor_name(request)
    try:
        release = hotfix.create_hotfix_release(
            project, version=payload.version, title=payload.title, prod_commit_sha=payload.prod_commit_sha, actor=actor,
            use_running_commit=payload.use_running_commit,
        )
    except hotfix.HotfixError as exc:
        raise HttpError(exc.status, str(exc))
    return _serialize_release(release)


class RollbackIn(Schema):
    # Bei Migrationen, mit denen alter Code nicht sicher zurechtkommt, muss die Warnung bestätigt sein
    acknowledge: bool = False


@router.get("/{project_id}/releases/{release_id}/rollback", response=dict)
def preview_release_rollback(request, project_id: UUID, release_id: UUID):
    """TW-176: Ob und wie Prod auf dieses frühere Release zurück könnte (Image vorhanden, Migrationen dazwischen)."""
    from . import services_rollback as rollback

    project = get_object_or_404(Project, id=project_id)
    rel = get_object_or_404(ProjectRelease.objects.filter(_project_releases_q(project)), id=release_id)
    return rollback.preview(rel)


@router.post("/{project_id}/releases/{release_id}/rollback", response=dict)
@allow_roles(ROLES_PO_ADMIN, message="Release-Rollback erfordert PRODUCT_OWNER oder ADMIN.")
def perform_release_rollback(request, project_id: UUID, release_id: UUID, payload: RollbackIn):
    """TW-176: Hängt das Image dieses Release wieder auf :latest und :prod. Die Datenbank bleibt unverändert."""
    from ninja.errors import HttpError

    from . import services_rollback as rollback

    project = get_object_or_404(Project, id=project_id)
    rel = get_object_or_404(ProjectRelease.objects.filter(_project_releases_q(project)), id=release_id)
    actor = actor_name(request)
    try:
        check, message = rollback.perform(rel, actor=actor, acknowledge=payload.acknowledge)
    except rollback.RollbackError as exc:
        raise HttpError(exc.status, str(exc))
    return {"success": True, "message": message, "release_version": rel.version, "target_commit": check["target_commit"]}


@router.post("/{project_id}/releases/{release_id}/backmerge", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ADMIN, message="Hotfix-Rückführung erfordert PRODUCT_OWNER oder ADMIN.")
def refresh_release_backmerge(request, project_id: UUID, release_id: UUID):
    """Rückführung eines ausgerollten Hotfix nach main: Stand vom Git-Server lesen bzw. den Pull-Request (erneut) anlegen. Mergt nie."""
    from ninja.errors import HttpError

    from . import services_backmerge as backmerge

    project = get_object_or_404(Project, id=project_id)
    release = get_object_or_404(
        ProjectRelease.objects.select_related("project", "application").filter(_project_releases_q(project)),
        id=release_id,
    )
    try:
        backmerge.ensure_backmerge(release)
    except backmerge.BackmergeError as exc:
        raise HttpError(409, str(exc))
    release.refresh_from_db()
    return _serialize_release(release)


def _urgent_objects(project_id: UUID, release_id: UUID, task_id: UUID):
    from apps.tasks.models import Task

    project = get_object_or_404(Project, id=project_id)
    release = get_object_or_404(
        ProjectRelease.objects.select_related("project", "application").filter(_project_releases_q(project)),
        id=release_id,
    )
    task = get_object_or_404(Task.objects.select_related("release"), id=task_id)
    return release, task


@router.get("/{project_id}/releases/{release_id}/urgent", response=dict)
def preview_urgent_change(request, project_id: UUID, release_id: UUID, task_id: UUID):
    """Vorschau für eine dringende Änderung: Vorziehen oder Release-Schnitt, mit Empfehlung. Ändert nichts."""
    from ninja.errors import HttpError

    from . import services_release_urgent as urgent

    release, task = _urgent_objects(project_id, release_id, task_id)
    try:
        return urgent.preview(release, task)
    except urgent.UrgentChangeError as exc:
        raise HttpError(exc.status, str(exc))


@router.post("/{project_id}/releases/{release_id}/urgent", response=dict)
@allow_roles(ROLES_PO_ADMIN, message="Dringende Release-Änderungen erfordern PRODUCT_OWNER oder ADMIN.")
def apply_urgent_change(request, project_id: UUID, release_id: UUID, payload: UrgentChangeIn):
    """Bestätigung durch den PO: führt Vorziehen (ADVANCE) oder Schnitt (CUT) in einer Transaktion aus."""
    from ninja.errors import HttpError

    from . import services_release_urgent as urgent

    release, task = _urgent_objects(project_id, release_id, payload.task_id)
    actor = actor_name(request)
    try:
        return urgent.apply(release, task, payload.action, version=payload.version, title=payload.title, actor=actor)
    except urgent.UrgentChangeError as exc:
        raise HttpError(exc.status, str(exc))


@router.get("/{project_id}/releases/{release_id}/gate", response=ReleaseGateOut)
def get_project_release_gate(request, project_id: UUID, release_id: UUID):
    """Lage vor Merge und Promote (nur lesend): PR-Stand je Task, „Merge freigeben“, erlaubte Stages mit Grund."""
    from .services_release_gate import release_gate

    project = get_object_or_404(Project, id=project_id)
    release = get_object_or_404(
        ProjectRelease.objects.select_related("project", "application").filter(_project_releases_q(project)),
        id=release_id,
    )
    stages = list(ProjectStage.objects.select_related("project", "application").filter(_project_stages_q(project)))
    return release_gate(release, stages)


@router.post("/{project_id}/releases/{release_id}/merge", response=ReleaseMergeOut)
@allow_roles(ROLES_PO_ADMIN, message="Release-Merge erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
@serialize_pr_operations
def approve_project_release_merge(request, project_id: UUID, release_id: UUID):
    """Gibt die in KIKokon approbierten PRs des aktiven Releases zum Merge frei."""
    from .services_release_merge import merge_release

    project = get_object_or_404(Project, id=project_id)
    release = get_object_or_404(ProjectRelease.objects.filter(_project_releases_q(project)), id=release_id)
    return merge_release(release)


def execute_release_deploy(
    rel: ProjectRelease,
    stage: ProjectStage,
    mark_tasks_done: bool = False,
    close_tasks: bool = False,
) -> ReleaseDeployOut:
    """Gemeinsame Release-Deploy-Logik für Projekt- und Anwendungs-Releases."""
    from .models_applications import resolve_repo

    if blocked := release_stage_target_block_reason(rel, stage):
        raise HttpError(400, blocked)
    result = deploy_release(rel, stage, mark_tasks_done, close_tasks=close_tasks)
    # Ein noch offener Versuch ist kein Fehlschlag. Seine Bestätigung meldet sich selbst.
    if stage.role == "PROD" and not rel.stage_deployments.filter(stage=stage, status="PENDING").exists():
        note_self_promote(rel.project, rel.application, result.success, rel.prod_commit_sha)
    if not result.success or stage.role != "PROD":
        return result

    try:
        from apps.servicedesk.models import ServiceDeskTicket

        release_note = (
            f"\n\n---\n🚀 **Produktiv ausgerollt:** Release `{rel.version}` ({rel.title}) "
            f"wurde auf Stage **{stage.name}** deployed."
        )
        if (rel.release_notes_user or "").strip():
            release_note += f"\n\n{rel.release_notes_user.strip()}"

        linked_tickets = ServiceDeskTicket.objects.filter(
            created_task_id__in=rel.tasks.values_list("id", flat=True)
        ).exclude(status__in=["RESOLVED", "CLOSED"])
        for ticket in linked_tickets:
            ticket.status = "RESOLVED"
            if release_note not in (ticket.faq_solution_proposal or ""):
                ticket.faq_solution_proposal = ((ticket.faq_solution_proposal or "") + release_note).strip()
            ticket.save(update_fields=["status", "faq_solution_proposal", "updated_at"])
    except Exception:
        pass

    eff_git_url, _ = resolve_repo(project=rel.project, application=rel.application)
    if eff_git_url:
        try:
            server = git_server()
            server.sync_milestone(rel, close_if_prod=True)
            server.sync_release(rel)
        except Exception:
            pass

    return result


@router.post("/{project_id}/releases/{release_id}/deploy", response=ReleaseDeployOut)
@allow_roles(ROLES_PO_ADMIN, message="Release-Deployments und Promote erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def deploy_release_to_stage(request, project_id: UUID, release_id: UUID, payload: ReleaseDeployIn):
    """PO-Freigabe: Rollt ein Releasepaket gezielt auf eine Stage (test/prod) aus."""
    project = get_object_or_404(Project, id=project_id)
    rel = get_object_or_404(
        ProjectRelease.objects.select_related("project", "application").filter(_project_releases_q(project)).prefetch_related("tasks"),
        id=release_id,
    )
    stage = get_object_or_404(
        ProjectStage.objects.select_related("project", "application").filter(_project_stages_q(project)),
        id=payload.stage_id,
    )
    return execute_release_deploy(
        rel,
        stage,
        mark_tasks_done=payload.mark_tasks_done,
        close_tasks=payload.close_tasks,
    )


@router.post("/{project_id}/sync-forgejo", response=ProjectForgejoSyncOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def sync_project_forgejo_endpoint(request, project_id: UUID):
    """Gleicht Tasks (Issues) und Dokumentation (Wiki) eines Projekts mit Forgejo ab."""
    from ninja.errors import HttpError

    project = get_object_or_404(Project.objects.prefetch_related("stages", "threads", "tasks"), id=project_id)
    try:
        return git_server().sync_project(project)
    except InvalidIssueTaskKind as exc:
        raise HttpError(422, str(exc)) from exc
    except GitServerError as exc:
        raise HttpError(400, str(exc))





# --- Reihenfolge von Threads und Tasks (Umsetzungsplan) ---

@router.put("/{project_id}/threads-order", response=list[ProjectThreadOut])
@allow_roles(ROLES_PO_ARCH_ADMIN)
def set_threads_order(request, project_id: UUID, payload: OrderIn):
    """Setzt die Reihenfolge der genannten Threads (1..n). Nicht genannte Threads behalten ihre Position."""
    from ninja.errors import HttpError
    ids = list(dict.fromkeys(payload.ids))
    threads = {th.id: th for th in ProjectThread.objects.filter(project_id=project_id, id__in=ids)}
    if len(threads) != len(ids):
        raise HttpError(400, "Mindestens ein Thread gehört nicht zu diesem Projekt.")
    for pos, tid in enumerate(ids, start=1):
        th = threads[tid]
        if th.position != pos:
            th.position = pos
            th.save(update_fields=["position"])
    qs = ProjectThread.objects.prefetch_related('tasks', 'blocked_by').filter(project_id=project_id)
    return [_serialize_thread(th) for th in qs]


@router.put("/{project_id}/threads/{thread_id}/tasks-order")
@allow_roles(ROLES_PO_ARCH_ADMIN)
def set_tasks_order(request, project_id: UUID, thread_id: UUID, payload: OrderIn):
    """Setzt die Reihenfolge der genannten Tasks innerhalb eines Threads (1..n)."""
    from ninja.errors import HttpError
    from apps.tasks.models import Task
    get_object_or_404(ProjectThread, id=thread_id, project_id=project_id)
    ids = list(dict.fromkeys(payload.ids))
    tasks = {t.id: t for t in Task.objects.filter(thread_id=thread_id, id__in=ids)}
    if len(tasks) != len(ids):
        raise HttpError(400, "Mindestens ein Task gehört nicht zu diesem Thread.")
    for pos, tid in enumerate(ids, start=1):
        if tasks[tid].position != pos:
            Task.objects.filter(id=tid).update(position=pos)
    return {"success": True, "task_ids": [str(i) for i in ids]}


@router.get("/{project_id}/threads/{thread_id}/next-task", response=NextTaskOut)
def get_next_task(request, project_id: UUID, thread_id: UUID):
    """Erster offene Task nach Reihenfolge, auf den weder ein Task noch ein blockierender Thread des Plans wartet."""
    from django.db.models import F
    from apps.tasks.models import Task
    from apps.tasks.plan_order import is_settled, open_blocking_threads, waiting_for

    thread = get_object_or_404(ProjectThread.objects.prefetch_related("blocked_by"), id=thread_id, project_id=project_id)
    open_tasks = [
        t
        for t in Task.objects.filter(thread_id=thread_id)
        .select_related("thread")
        .order_by(F("position").asc(nulls_last=True), "created_at")
        if not is_settled(t)
    ]
    blocking_threads = [
        {"thread_id": b.id, "thread_key": b.thread_key, "title": b.title} for b in open_blocking_threads(thread)
    ]
    if blocking_threads:
        # Der ganze Thread wartet laut Plan auf andere Threads: kein Task ist dran
        return {"blocked_task_ids": [t.id for t in open_tasks], "blocked_by_threads": blocking_threads}
    blocked = []
    for t in open_tasks:
        if waiting_for(t):
            blocked.append(t.id)
            continue
        return {"task_id": t.id, "task_key": t.task_key, "title": t.title, "position": t.position, "blocked_task_ids": blocked}
    return {"blocked_task_ids": blocked}


# --- Floorplan-Code-Karte (Repo-Grundriss + Live-Task-Baustellen) ---

@router.get("/{project_id}/code-map", response=dict)
def get_project_code_map(request, project_id: UUID):
    """Liefert den gecachten Repo-Grundriss des Projekts kombiniert mit Live-Task-Baustellen und Hotspots."""
    from .code_map import build_project_code_map

    project = get_object_or_404(Project, id=project_id)
    return build_project_code_map(project)


@router.post("/{project_id}/code-map/scan", response=dict)
@allow_roles(ROLES_ALL_WRITE)
def trigger_project_code_map_scan(request, project_id: UUID, auto_wake: bool = False):
    """Aktualisiert den gecachten Repo-Grundriss über den Worker bzw. Forgejo-Fallback."""
    from .code_map import scan_project_code_map

    project = get_object_or_404(Project, id=project_id)
    return scan_project_code_map(project, auto_wake=auto_wake)

