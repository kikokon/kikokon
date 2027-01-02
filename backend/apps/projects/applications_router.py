from datetime import date
from typing import Optional
from uuid import UUID, uuid4
from django.utils import timezone
from apps.ai_assistant.verify_runs import run_in_background
from .schemas_applications import EapBuildSuggestion
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.shortcuts import get_object_or_404
from ninja import Query, Router
from ninja.errors import HttpError

from apps.tasks.services_forgejo import serialize_pr_operations
from config.auth import ROLES_PO_ADMIN, ROLES_PO_ARCH_ADMIN, allow_roles

from . import release_numbers
from .models import Project, ProjectRelease, ProjectStage
from .models_applications import (
    Application,
    ApplicationDependency,
    DesignGuide,
    ImplementationTemplate,
    ProjectApplication,
)
from .repo_paths import resolve_repo_path
from .short_links import clean_short_key
from .services_release import (
    assign_release_tasks as assign_release_task_records,
    delete_release as delete_release_record,
    save_user_release_notes_draft,
    update_release_metadata,
    validate_base_release_id,
)
from .schemas_design import ImplementationTemplateSuggestionOut
from .schemas import (
    ReleaseHistoryArtifactsIn,
    SbomComponentsOut,
    ProjectReleaseOut,
    ProjectReleaseUpdateIn,
    ProjectStageIn,
    ProjectStageOut,
    ReleaseAssignTasksIn,
    ReleaseAssignVersionIn,
    ReleaseOrderIn,
    ReleaseAssignTasksOut,
    ReleaseDeployIn,
    ReleaseDeployOut,
    ReleaseGateOut,
    ReleaseMergeOut,
    ReleaseSemverPreviewOut,
    StageDeployOut,
    UrgentChangeIn,
)
from .schemas_applications import (
    ApplicationDependenciesOut,
    ApplicationDependencyIn,
    ApplicationDependencyOut,
    ApplicationDependencyStatusIn,
    ApplicationIn,
    ApplicationInvolvedProjectOut,
    ApplicationLifecycleUsageOut,
    ApplicationOut,
    ApplicationProjectUsageSliceOut,
    ApplicationReleaseIn,
    ApplicationUpdateIn,
    InventoryMarkdownImportIn,
    InventoryMarkdownImportOut,
    ForgejoInventorySyncIn,
    ForgejoInventorySyncOut,
    ProjectApplicationLinkOut,
    ProjectApplicationLinksIn,
)
from config.actor import actor_name

applications_router = Router(tags=["applications"])


def _serialize_application(app: Application) -> ApplicationOut:
    project_count = getattr(app, "project_count_val", None)
    if project_count is None:
        project_count = app.project_links.count()
    guide = app.design_guide
    tpl = app.implementation_template
    return ApplicationOut(
        id=app.id,
        name=app.name,
        short_key=app.short_key,
        description=app.description or "",
        dummy_profile=app.dummy_profile,
        simulator_ha_url=app.simulator_ha_url or "",
        design_guide_id=app.design_guide_id,
        design_guide_name=guide.name if guide else "",
        implementation_template_id=app.implementation_template_id,
        implementation_template_name=tpl.name if tpl else "",
        service_type=app.service_type,
        lifecycle_status=app.lifecycle_status,
        criticality=app.criticality,
        business_owner=app.business_owner or "",
        technical_owner=app.technical_owner or "",
        git_url=app.git_url or "",
        repo_path=app.repo_path or "",
        eap_build=app.eap_build,
        handbook_url=app.handbook_url or "",
        external_id=app.external_id or "",
        origin=app.origin,
        project_count=int(project_count or 0),
        sbom_components_total=app.sbom_components_total,
        sbom_vuln_critical=app.sbom_vuln_critical,
        sbom_vuln_high=app.sbom_vuln_high,
        sbom_vuln_medium=app.sbom_vuln_medium,
        sbom_vuln_low=app.sbom_vuln_low,
        sbom_license_issues=app.sbom_license_issues,
        sbom_scanner=app.sbom_scanner or "",
        sbom_format=app.sbom_format or "",
        sbom_report_url=app.sbom_report_url or "",
        sbom_commit_sha=app.sbom_commit_sha or "",
        sbom_updated_at=app.sbom_updated_at,
        public_roadmap=bool(app.public_roadmap),
        created_at=app.created_at,
        updated_at=app.updated_at,
    )


def _serialize_dependency(dep: ApplicationDependency) -> ApplicationDependencyOut:
    return ApplicationDependencyOut(
        id=dep.id,
        source_id=dep.source_id,
        source_name=dep.source.name,
        target_id=dep.target_id,
        target_name=dep.target.name,
        kind=dep.kind,
        embedded_version=dep.embedded_version or "",
        description=dep.description or "",
        status=dep.status,
        origin=dep.origin,
        evidence=dep.evidence or [],
        last_seen_at=dep.last_seen_at,
        created_at=dep.created_at,
        updated_at=dep.updated_at,
    )


@applications_router.get("/", response=list[ApplicationOut])
def list_applications(
    request,
    lifecycle_status: Optional[str] = None,
    service_type: Optional[str] = None,
    q: Optional[str] = None,
):
    """Alle Anwendungen und Services des Katalogs abrufen (optional gefiltert)."""
    qs = Application.objects.select_related("design_guide", "implementation_template").annotate(
        project_count_val=Count("project_links", distinct=True)
    )
    if lifecycle_status and lifecycle_status != "undefined":
        qs = qs.filter(lifecycle_status=lifecycle_status.strip().upper())
    if service_type and service_type != "undefined":
        qs = qs.filter(service_type=service_type.strip().upper())
    if q and q != "undefined" and q.strip():
        term = q.strip()
        qs = qs.filter(
            Q(name__icontains=term)
            | Q(description__icontains=term)
            | Q(business_owner__icontains=term)
            | Q(technical_owner__icontains=term)
            | Q(external_id__icontains=term)
        )
    return [_serialize_application(a) for a in qs.order_by("name")]


def _validate_simulator_ha_url(raw_url: str) -> str:
    clean = (raw_url or "").strip()
    if not clean:
        return ""
    from apps.cicd.services import DeployConfigurationError, validate_deploy_url

    try:
        return validate_deploy_url(clean).rstrip("/")
    except DeployConfigurationError as exc:
        raise HttpError(400, f"Ungültige Home-Assistant-Testinstanz-URL: {exc}") from exc


def _validate_design_guide_id(guide_id: Optional[UUID]) -> Optional[DesignGuide]:
    if guide_id is None:
        return None
    guide = DesignGuide.objects.filter(id=guide_id).first()
    if guide is None:
        raise HttpError(400, "Der ausgewählte Design Guide wurde nicht gefunden.")
    return guide


def _validate_implementation_template_id(template_id: Optional[UUID]) -> Optional[ImplementationTemplate]:
    if template_id is None:
        return None
    tpl = ImplementationTemplate.objects.select_related("design_guide").filter(id=template_id).first()
    if tpl is None:
        raise HttpError(400, "Die ausgewählte Umsetzungsvorlage wurde nicht gefunden.")
    if tpl.status != ImplementationTemplate.Status.APPROVED:
        raise HttpError(400, "Nur freigegebene Umsetzungsvorlagen können an einer Anwendung ausgewählt werden.")
    return tpl


@applications_router.post("/", response={201: ApplicationOut})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_application(request, payload: ApplicationIn):
    """Neue Anwendung oder Infrastruktur-Komponente im Katalog anlegen."""
    from apps.system_settings.worker_command_guard import (
        record_worker_command_changes,
        require_worker_command_admin,
    )
    from .router import _reject_unusable_git_server

    data = payload.model_dump()
    clean_name = data["name"].strip()
    if not clean_name:
        raise HttpError(400, "Der Anwendungsname darf nicht leer sein.")
    if Application.objects.filter(name__iexact=clean_name).exists():
        raise HttpError(409, f"Eine Anwendung mit dem Namen '{clean_name}' existiert bereits.")
    _reject_unusable_git_server(data.get("git_url"))
    raw_sim_url = (data.get("simulator_ha_url") or "").strip()
    command_changes = []
    if data.get("eap_build") is not None:
        command_changes.append(("eap_build", None, data["eap_build"]))
    if data.get("dummy_profile", Application.DummyProfile.NONE) != Application.DummyProfile.NONE:
        command_changes.append(("dummy_profile", Application.DummyProfile.NONE, data["dummy_profile"]))
    if raw_sim_url:
        command_changes.append(("simulator_ha_url", "", raw_sim_url))
    if command_changes:
        require_worker_command_admin(request, field_label="Build- und Prüfprofil der Anwendung")
    data["name"] = clean_name
    data["short_key"] = clean_short_key(data.get("short_key"))
    _validate_design_guide_id(data.get("design_guide_id"))
    _validate_implementation_template_id(data.get("implementation_template_id"))
    for str_field in ("business_owner", "technical_owner", "git_url", "repo_path", "handbook_url", "external_id", "simulator_ha_url"):
        data[str_field] = (data.get(str_field) or "").strip()
    data["simulator_ha_url"] = _validate_simulator_ha_url(data.get("simulator_ha_url", ""))
    data["repo_path"] = resolve_repo_path(clean_name, data.get("git_url"), data.get("repo_path"))
    app = Application.objects.create(**data)
    if command_changes:
        normalized_changes = [
            (field, old_val, app.simulator_ha_url if field == "simulator_ha_url" else new_val)
            for field, old_val, new_val in command_changes
        ]
        record_worker_command_changes(
            request,
            target_type="application",
            target_id=app.id,
            target_name=app.name,
            changes=normalized_changes,
            action="CREATE",
        )
    return 201, _serialize_application(app)


# Statische Unterpfade VOR /{application_id} registrieren, damit keine UUID-Kollision entsteht!
@applications_router.get("/dependencies", response=list[ApplicationDependencyOut])
def list_dependencies(request, status: Optional[str] = None):
    """Alle Abhängigkeiten des Katalogs in einem Abruf – Grundlage der Abhängigkeitskarte."""
    deps = ApplicationDependency.objects.select_related("source", "target")
    if status and status != "undefined":
        deps = deps.filter(status=status.strip().upper())
    return [_serialize_dependency(d) for d in deps.order_by("source__name", "target__name", "kind")]


@applications_router.post("/dependencies", response={201: ApplicationDependencyOut})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_dependency(request, payload: ApplicationDependencyIn):
    """Gerichtete Abhängigkeit zwischen zwei Anwendungen/Services anlegen."""
    if payload.source_id == payload.target_id:
        raise HttpError(400, "Eine Anwendung kann nicht von sich selbst abhängen.")
    source = get_object_or_404(Application, id=payload.source_id)
    target = get_object_or_404(Application, id=payload.target_id)
    if ApplicationDependency.objects.filter(source=source, target=target, kind=payload.kind).exists():
        raise HttpError(
            409,
            f"Abhängigkeit '{payload.kind}' von '{source.name}' nach '{target.name}' existiert bereits.",
        )
    try:
        dep = ApplicationDependency.objects.create(
            source=source,
            target=target,
            kind=payload.kind,
            embedded_version=(payload.embedded_version or "").strip() if payload.kind == "EMBEDS" else "",
            description=(payload.description or "").strip(),
            status=payload.status,
            origin=payload.origin,
            evidence=payload.evidence or [],
        )
    except IntegrityError as exc:
        raise HttpError(409, f"Abhängigkeit konnte nicht angelegt werden: {exc}")
    dep.source = source
    dep.target = target
    return 201, _serialize_dependency(dep)


@applications_router.patch("/dependencies/{dependency_id}", response=ApplicationDependencyOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_dependency_status(request, dependency_id: UUID, payload: ApplicationDependencyStatusIn):
    """Bestätigt oder verwirft eine vorgeschlagene Abhängigkeit."""
    dep = get_object_or_404(
        ApplicationDependency.objects.select_related("source", "target"),
        id=dependency_id,
    )
    dep.status = payload.status
    dep.save(update_fields=["status", "updated_at"])
    return _serialize_dependency(dep)


@applications_router.get("/project-links/{project_id}", response=list[ProjectApplicationLinkOut])
def get_project_application_links(request, project_id: UUID):
    """Liefert alle mit einem Projekt verknüpften Anwendungen (Hauptanwendung zuerst)."""
    project = get_object_or_404(Project, id=project_id)
    links = project.application_links.select_related("application").order_by("-is_primary", "application__name")
    return [
        ProjectApplicationLinkOut(
            id=lk.application_id,
            name=lk.application.name,
            lifecycle_status=lk.application.lifecycle_status,
            is_primary=lk.is_primary,
        )
        for lk in links
    ]


@applications_router.put("/project-links/{project_id}", response=list[ProjectApplicationLinkOut])
@allow_roles(ROLES_PO_ARCH_ADMIN)
def set_project_application_links(request, project_id: UUID, payload: ProjectApplicationLinksIn):
    """Ersetzt atomar die verknüpften Anwendungen eines Projekts inkl. optionaler Hauptanwendung."""
    project = get_object_or_404(Project, id=project_id)
    dedup_ids = list(dict.fromkeys(payload.application_ids))

    if payload.primary_id is not None and payload.primary_id not in dedup_ids:
        raise HttpError(400, "Die Hauptanwendung muss in den ausgewählten Anwendungen enthalten sein.")

    apps_by_id = {a.id: a for a in Application.objects.filter(id__in=dedup_ids)}
    if len(apps_by_id) != len(dedup_ids):
        raise HttpError(404, "Mindestens eine ausgewählte Anwendung wurde nicht gefunden.")

    with transaction.atomic():
        project.application_links.all().delete()
        for aid in dedup_ids:
            ProjectApplication.objects.create(
                project=project,
                application=apps_by_id[aid],
                is_primary=(payload.primary_id == aid),
            )

    return get_project_application_links(request, project_id)


@applications_router.post("/import-markdown", response=InventoryMarkdownImportOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def import_inventory_markdown_endpoint(request, payload: InventoryMarkdownImportIn):
    """Importiert ein Inventar-Markdown (z. B. INVENTAR.md) direkt über die Anwendung (optional als Dry-Run)."""
    from .inventory_import import apply_inventory, parse_inventory_markdown

    parsed = parse_inventory_markdown(payload.markdown_text)
    if payload.dry_run:
        existing_names = set(Application.objects.values_list("name", flat=True))
        would_create = sum(1 for a in parsed.applications if a["name"] not in existing_names)
        would_update = sum(1 for a in parsed.applications if a["name"] in existing_names)
        return InventoryMarkdownImportOut(
            created=would_create,
            updated=would_update,
            dependencies=len(parsed.dependencies),
            applications_found=len(parsed.applications),
            dry_run=True,
        )

    counts = apply_inventory(parsed)
    return InventoryMarkdownImportOut(
        created=counts["created"],
        updated=counts["updated"],
        dependencies=counts["dependencies"],
        applications_found=len(parsed.applications),
        dry_run=False,
    )


@applications_router.post("/sync-forgejo-inventory", response=ForgejoInventorySyncOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def sync_forgejo_inventory_endpoint(request, payload: ForgejoInventorySyncIn):
    """
    Ruft INVENTAR.md direkt per Forgejo-API aus dem konfigurierten Inventar-Repo ab
    und führt denselben idempotenten Katalog-Abgleich wie beim Datei-Import aus.
    """
    from apps.ai_assistant.inventory_context import InventoryError, fetch_raw
    from apps.system_settings.models import SystemSettings
    from .inventory_import import apply_inventory, parse_inventory_markdown

    cfg = SystemSettings.get_solo()
    git_url = (payload.git_url or "").strip() or (cfg.concept_inventory_git_url or "").strip()
    if not git_url:
        raise HttpError(
            400,
            "Kein Inventar-Repository konfiguriert. Bitte in den Einstellungen das Feld „Inventar-Repo (Git-URL auf Forgejo)“ setzen.",
        )

    file_path = (payload.file_path or "").strip() or (cfg.concept_inventory_file or "").strip() or "INVENTAR.md"
    try:
        markdown_text = fetch_raw(git_url, file_path)
    except InventoryError as exc:
        raise HttpError(400, f"Abruf aus Forgejo fehlgeschlagen: {exc}")

    parsed = parse_inventory_markdown(markdown_text)
    if payload.dry_run:
        existing_names = set(Application.objects.values_list("name", flat=True))
        would_create = sum(1 for a in parsed.applications if a["name"] not in existing_names)
        would_update = sum(1 for a in parsed.applications if a["name"] in existing_names)
        return ForgejoInventorySyncOut(
            created=would_create,
            updated=would_update,
            dependencies=len(parsed.dependencies),
            applications_found=len(parsed.applications),
            dry_run=True,
            source_git_url=git_url,
            source_file=file_path,
        )

    counts = apply_inventory(parsed)
    return ForgejoInventorySyncOut(
        created=counts["created"],
        updated=counts["updated"],
        dependencies=counts["dependencies"],
        applications_found=len(parsed.applications),
        dry_run=False,
        source_git_url=git_url,
        source_file=file_path,
    )


@applications_router.get("/{application_id}", response=ApplicationOut)
def get_application(request, application_id: UUID):
    """Einzelne Anwendung im Katalog abrufen."""
    app = get_object_or_404(
        Application.objects.select_related("design_guide", "implementation_template").annotate(
            project_count_val=Count("project_links", distinct=True)
        ),
        id=application_id,
    )
    return _serialize_application(app)


@applications_router.put("/{application_id}", response=ApplicationOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_application(request, application_id: UUID, payload: ApplicationUpdateIn):
    """Anwendung im Katalog aktualisieren (kein Löschen; Ausmustern über lifecycle_status=RETIRED)."""
    from apps.system_settings.worker_command_guard import (
        record_worker_command_changes,
        require_worker_command_admin,
        serialize_audit_value,
    )
    from .router import _reject_unusable_git_server

    app = get_object_or_404(Application.objects.select_related("design_guide", "implementation_template"), id=application_id)
    updates = payload.model_dump(exclude_unset=True)
    _reject_unusable_git_server(updates.get("git_url"), app.git_url)
    command_changes = []
    if "eap_build" in updates:
        new_eap = payload.eap_build.model_dump() if payload.eap_build else None
        if serialize_audit_value(app.eap_build) != serialize_audit_value(new_eap):
            command_changes.append(("eap_build", app.eap_build, new_eap))
    if "dummy_profile" in updates and updates["dummy_profile"] is not None:
        if updates["dummy_profile"] != app.dummy_profile:
            command_changes.append(("dummy_profile", app.dummy_profile, updates["dummy_profile"]))
    if "simulator_ha_url" in updates and updates["simulator_ha_url"] is not None:
        raw_sim_url = (updates["simulator_ha_url"] or "").strip().rstrip("/")
        old_sim_url = (app.simulator_ha_url or "").strip().rstrip("/")
        if raw_sim_url != old_sim_url:
            command_changes.append(("simulator_ha_url", app.simulator_ha_url or "", raw_sim_url))
    if command_changes:
        require_worker_command_admin(request, field_label="Build- und Prüfprofil der Anwendung")
    if "eap_build" in updates:
        app.eap_build = payload.eap_build.model_dump() if payload.eap_build else None
    if "name" in updates and updates["name"] is not None:
        clean_name = updates["name"].strip()
        if not clean_name:
            raise HttpError(400, "Der Anwendungsname darf nicht leer sein.")
        if Application.objects.exclude(id=app.id).filter(name__iexact=clean_name).exists():
            raise HttpError(409, f"Eine Anwendung mit dem Namen '{clean_name}' existiert bereits.")
        updates["name"] = clean_name
    if updates.get("short_key") is not None:
        updates["short_key"] = clean_short_key(updates["short_key"], app)
    if "design_guide_id" in updates:
        app.design_guide = _validate_design_guide_id(updates.pop("design_guide_id"))
    if "implementation_template_id" in updates:
        app.implementation_template = _validate_implementation_template_id(updates.pop("implementation_template_id"))
    if "simulator_ha_url" in updates and updates["simulator_ha_url"] is not None:
        updates["simulator_ha_url"] = _validate_simulator_ha_url(updates["simulator_ha_url"])
    old_path = app.repo_path
    for k, v in updates.items():
        if v is not None:
            setattr(app, k, v.strip() if isinstance(v, str) and k != "description" else v)
    app.repo_path = resolve_repo_path(
        app.name, app.git_url, app.repo_path, current=old_path, projects=Project.objects.filter(application_links__application=app),
    )
    if "repo_path" in updates or "git_url" in updates:
        app.eap_scan = {}
    app.save()
    if command_changes:
        normalized_changes = [
            (field, old_val, app.simulator_ha_url if field == "simulator_ha_url" else new_val)
            for field, old_val, new_val in command_changes
        ]
        record_worker_command_changes(
            request,
            target_type="application",
            target_id=app.id,
            target_name=app.name,
            changes=normalized_changes,
            action="UPDATE",
        )
    return _serialize_application(app)


def _scan_eap(application_id, repo_path, scan):
    from apps.ai_assistant.sandbox_service import TaskWorktreeService

    result = {"state": "FAILED", "message": "Worker oder Repo nicht verfügbar. Worker und Repo-Pfad prüfen."}
    try:
        health = TaskWorktreeService().repo_health(repo_path, detect_eap=True)
        config = health.get("eap_build")
        if config:
            # Unbekannte Serverversionen bleiben offen und müssen bestätigt werden.
            config = EapBuildSuggestion.model_validate(config).model_dump(exclude_unset=True, exclude_none=True)
            result = {"state": "DONE", "config": config}
        elif config == {}:
            result["message"] = "Keine build.gradle, build.gradle.kts oder pom.xml im Basiszweig gefunden."
    except Exception:
        result["message"] = "Build-Angaben konnten nicht ausgewertet werden. Bitte manuell prüfen."
    Application.objects.filter(pk=application_id, repo_path=repo_path, eap_scan=scan).update(eap_scan=result)


@applications_router.post("/{application_id}/eap-scan", response={202: dict})
@allow_roles(ROLES_PO_ARCH_ADMIN)
@transaction.atomic
def start_eap_scan(request, application_id: UUID):
    app = get_object_or_404(Application.objects.select_for_update(), pk=application_id)
    if not app.repo_path:
        raise HttpError(400, "Zuerst den Worker-Repo-Pfad speichern.")
    if app.eap_scan.get("state") == "RUNNING" and timezone.now().timestamp() - app.eap_scan["started"] < 120:
        return 202, app.eap_scan
    app.eap_scan = {"state": "RUNNING", "id": uuid4().hex, "started": timezone.now().timestamp()}
    app.save(update_fields=["eap_scan"])
    run_in_background(_scan_eap, app.pk, app.repo_path, app.eap_scan)
    return 202, app.eap_scan


@applications_router.get("/{application_id}/eap-scan")
def eap_scan_status(request, application_id: UUID):
    scan = get_object_or_404(Application, pk=application_id).eap_scan
    if scan.get("state") == "RUNNING" and timezone.now().timestamp() - scan["started"] >= 120:
        return {"state": "FAILED", "message": "Zeitüberschreitung. Erkennung erneut starten."}
    return scan


@applications_router.get("/{application_id}/template-suggestions", response=list[ImplementationTemplateSuggestionOut])
def get_application_template_suggestions(
    request,
    application_id: UUID,
    design_guide_id: Optional[UUID] = None,
    dummy_profile: Optional[str] = None,
    technology: Optional[str] = None,
):
    """Schlägt passende freigegebene Umsetzungsvorlagen für eine Anwendung anhand Guide und Profil vor."""
    from .design_router import suggest_implementation_templates

    app = get_object_or_404(Application, id=application_id)
    eff_guide_id = design_guide_id if design_guide_id is not None else app.design_guide_id
    eff_profile = dummy_profile if dummy_profile is not None else app.dummy_profile
    return suggest_implementation_templates(
        design_guide_id=eff_guide_id,
        dummy_profile=eff_profile,
        technology=technology,
    )


@applications_router.get("/{application_id}/dependencies", response=ApplicationDependenciesOut)
def get_application_dependencies(request, application_id: UUID):
    """Ausgehende und eingehende Abhängigkeiten einer Anwendung (inkl. Modul-Einbindungen) abrufen."""
    app = get_object_or_404(Application, id=application_id)
    outgoing = list(app.dependencies_out.select_related("source", "target").order_by("target__name", "kind"))
    incoming = list(app.dependencies_in.select_related("source", "target").order_by("source__name", "kind"))
    return ApplicationDependenciesOut(
        outgoing=[_serialize_dependency(d) for d in outgoing],
        incoming=[_serialize_dependency(d) for d in incoming],
    )


# ---------------------------------------------------------------------------
# Teil C: Stages, Releases (inkl. Patch-Releases ohne Projekt) & Lifecycle-Usage
# ---------------------------------------------------------------------------

def _primary_project_ids_for_app(app: Application) -> list[UUID]:
    return list(
        ProjectApplication.objects.filter(application=app, is_primary=True).values_list("project_id", flat=True)
    )


def _app_stages_qs(app: Application):
    p_ids = _primary_project_ids_for_app(app)
    q = Q(application=app)
    if p_ids:
        q = q | Q(project_id__in=p_ids, application__isnull=True)
    return ProjectStage.objects.filter(q).distinct().order_by("order", "name")


def _app_releases_qs(app: Application):
    p_ids = _primary_project_ids_for_app(app)
    q = Q(application=app)
    if p_ids:
        q = q | Q(project_id__in=p_ids, application__isnull=True)
    return ProjectRelease.objects.filter(q).distinct()


@applications_router.get("/{application_id}/stages", response=list[ProjectStageOut])
def list_application_stages(request, application_id: UUID):
    """Alle Deployment-Stages einer Anwendung abrufen."""
    app = get_object_or_404(Application, id=application_id)
    return list(_app_stages_qs(app))


@applications_router.post("/{application_id}/stages", response=ProjectStageOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_application_stage(request, application_id: UUID, payload: ProjectStageIn):
    """Neue Stage direkt an einer Anwendung anlegen."""
    from apps.system_settings.worker_command_guard import (
        record_worker_command_changes,
        require_worker_command_admin,
    )
    from .router import (
        _collect_stage_command_changes,
        _require_container_config_role,
        _save_stage_configuration,
    )

    app = get_object_or_404(Application, id=application_id)
    p_ids = _primary_project_ids_for_app(app)
    default_project = Project.objects.filter(id=p_ids[0]).first() if len(p_ids) == 1 else None
    stage = ProjectStage(
        application=app,
        project=default_project,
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


@applications_router.put("/{application_id}/stages/{stage_id}", response=ProjectStageOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_application_stage(request, application_id: UUID, stage_id: UUID, payload: ProjectStageIn):
    """Stage einer Anwendung aktualisieren."""
    from apps.system_settings.worker_command_guard import (
        record_worker_command_changes,
        require_worker_command_admin,
    )
    from .router import (
        _collect_stage_command_changes,
        _require_container_config_role,
        _save_stage_configuration,
    )

    app = get_object_or_404(Application, id=application_id)
    stage = get_object_or_404(_app_stages_qs(app), id=stage_id)
    _require_container_config_role(request, stage, payload.deploy_kind)
    old_kind = stage.deploy_kind or "docker"
    old_dir = (stage.apex_source_dir or "apex").strip() or "apex"
    old_active = bool(stage.is_active)
    for attr, value in payload.dict(exclude_unset=True, exclude_none=True).items():
        setattr(stage, attr, value)
    if stage.application_id is None:
        stage.application = app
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


@applications_router.post("/{application_id}/stages/{stage_id}/deploy", response=StageDeployOut)
@allow_roles(ROLES_PO_ADMIN, message="Stage-Deployments erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def deploy_application_stage(request, application_id: UUID, stage_id: UUID):
    """Deploy-Trigger einer Anwendungs-Stage über den gemeinsamen Deploy-Service auslösen."""
    from .router import execute_stage_deploy

    app = get_object_or_404(Application, id=application_id)
    stage = get_object_or_404(
        _app_stages_qs(app).select_related("project", "application"),
        id=stage_id,
    )
    return execute_stage_deploy(stage)


@applications_router.get("/{application_id}/releases", response=list[ProjectReleaseOut])
def list_application_releases(request, application_id: UUID):
    """Alle Releases einer Anwendung (inkl. Feature-, Patch- und Hotfix-Releases) abrufen."""
    from .router import _serialize_release

    app = get_object_or_404(Application, id=application_id)
    releases = (
        _app_releases_qs(app)
        .prefetch_related("tasks__thread__blocked_by", "stage_deployments__stage")
        .order_by(F("order").asc(nulls_last=True), F("target_date").asc(nulls_last=True), "-created_at")
    )
    return [_serialize_release(r) for r in releases]


@applications_router.post("/{application_id}/releases", response={201: ProjectReleaseOut})
@allow_roles(ROLES_PO_ARCH_ADMIN)
@transaction.atomic
def create_application_release(request, application_id: UUID, payload: ApplicationReleaseIn):
    """
    Legt ein Release (insbesondere Patch- oder Hotfix-Release, auch ohne Projekt!) an einer Anwendung an.
    """
    from .router import _next_draft_version_for_qs, _serialize_release

    app = get_object_or_404(Application, id=application_id)
    project_obj = None
    if payload.project_id is not None:
        project_obj = get_object_or_404(Project, id=payload.project_id)
    validate_base_release_id(payload.base_release_id)

    raw_version = (payload.version or "").strip()
    if not raw_version:
        version_val = _next_draft_version_for_qs(_app_releases_qs(app))
    else:
        version_val = raw_version
        if _app_releases_qs(app).filter(version=version_val).exists():
            raise HttpError(409, f"Version '{version_val}' existiert für '{app.name}' bereits.")
        release_numbers.check_new(_app_releases_qs(app), version_val, payload.release_kind)

    rel = ProjectRelease.objects.create(
        application=app,
        project=project_obj,
        version=version_val,
        title=payload.title.strip(),
        order=payload.order,
        target_date=payload.target_date,
        goal=payload.goal,
        target_date_kind=payload.target_date_kind,
        constraints=payload.constraints,
        target_structure=(payload.target_structure or "").strip(),
        target_branch=payload.target_branch,
        base_release_id=payload.base_release_id,
        release_kind=payload.release_kind,
        release_notes_user=(payload.release_notes_user or "").strip(),
        git_tag=(payload.git_tag or "").strip() or (version_val if not version_val.startswith("DRAFT-") else ""),
    )

    if payload.task_ids:
        assign_release_task_records(rel, ReleaseAssignTasksIn(task_ids=payload.task_ids))

    rel = ProjectRelease.objects.prefetch_related("tasks", "stage_deployments__stage").get(id=rel.id)
    return 201, _serialize_release(rel)


@applications_router.get("/{application_id}/releases/semver-preview", response=ReleaseSemverPreviewOut)
def get_application_semver_preview(
    request, application_id: UUID, release_id: Optional[UUID] = None, stage_id: Optional[UUID] = None,
):
    """Nächste Patch-, Minor- und Major-Version der Anwendung (wie am Projekt)."""
    releases = _app_releases_qs(get_object_or_404(Application, id=application_id))
    return release_numbers.preview(releases, get_object_or_404(releases, id=release_id) if release_id else None, stage_id)


@applications_router.post("/{application_id}/releases/{release_id}/assign-version", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def assign_application_release_version(request, application_id: UUID, release_id: UUID, payload: ReleaseAssignVersionIn):
    """Vergibt eine SemVer-Releasenummer für ein Anwendungs-Release (wie am Projekt)."""
    from .router import _serialize_release

    releases = _app_releases_qs(get_object_or_404(Application, id=application_id))
    rel = get_object_or_404(releases.prefetch_related("tasks"), id=release_id)
    release_numbers.assign(releases, rel, payload.bump_type, payload.custom_version)
    return _serialize_release(rel)


@applications_router.put("/{application_id}/releases/{release_id}", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_application_release(request, application_id: UUID, release_id: UUID, payload: ProjectReleaseUpdateIn):
    """Kernfelder, Status oder Enduser-Bericht eines Anwendungs-Releases aktualisieren (wie am Projekt)."""
    from .router import _serialize_release

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(_app_releases_qs(app), id=release_id)
    return _serialize_release(update_release_metadata(rel, payload, actor=actor_name(request)))


@applications_router.delete("/{application_id}/releases/{release_id}")
@allow_roles(ROLES_PO_ADMIN, message="Anwendungs-Releases dürfen nur PRODUCT_OWNER oder ADMIN löschen.")
def delete_application_release(request, application_id: UUID, release_id: UUID):
    """Löscht ein Anwendungs-Release und löst seine zulässig entfernbaren Task-Zuordnungen."""
    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(_app_releases_qs(app), id=release_id)
    delete_release_record(rel)
    return {"success": True}


@applications_router.post("/{application_id}/releases/{release_id}/tasks", response=ReleaseAssignTasksOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def assign_application_release_tasks(
    request,
    application_id: UUID,
    release_id: UUID,
    payload: ReleaseAssignTasksIn,
):
    """Ordnet einem Anwendungs- bzw. Patch-Release Tasks der Ziel-Anwendung zu."""
    from .router import apply_release_task_assignment

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(_app_releases_qs(app), id=release_id)

    return apply_release_task_assignment(rel, payload)


@applications_router.put("/{application_id}/releases/{release_id}/order", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_application_release_order(request, application_id: UUID, release_id: UUID, payload: ReleaseOrderIn):
    """TW-337: Gleiche Reihenfolge-API wie bei Projekt-Releases."""
    from .router import apply_release_order

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(_app_releases_qs(app), id=release_id)
    return apply_release_order(rel, payload)


@applications_router.post("/{application_id}/releases/{release_id}/release-notes-draft", response=ProjectReleaseOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def generate_application_release_notes_draft(request, application_id: UUID, release_id: UUID):
    """Erstellt einen Enduser-Änderungsbericht für ein Anwendungs- bzw. Patch-Release (auch ohne Projekt)."""
    from .router import _serialize_release

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(
        _app_releases_qs(app).select_related("project", "application").prefetch_related("tasks"),
        id=release_id,
    )
    save_user_release_notes_draft(rel)
    return _serialize_release(rel)


@applications_router.get("/{application_id}/releases/{release_id}/history-artifacts", response=dict)
def get_application_history_artifacts(request, application_id: UUID, release_id: UUID):
    """TW-418: Stand der KI-Erzeugung von Bericht und Diagramm eines Anwendungs-Releases."""
    from . import release_artifacts
    from .router import history_artifacts_response

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(_app_releases_qs(app), id=release_id)
    return history_artifacts_response(rel, release_artifacts.view(rel))


@applications_router.post("/{application_id}/releases/{release_id}/history-artifacts", response={202: dict})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def generate_application_history_artifacts(request, application_id: UUID, release_id: UUID, payload: ReleaseHistoryArtifactsIn):
    """TW-418: Bericht und Diagramm eines Anwendungs-Releases nachträglich per KI erzeugen."""
    from .router import start_history_artifacts

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(_app_releases_qs(app), id=release_id)
    return start_history_artifacts(request, rel, payload)


@applications_router.get("/{application_id}/releases/{release_id}/diagram-suggestion", response=dict)
def get_application_diagram_suggestion(request, application_id: UUID, release_id: UUID):
    """Stand des KI-Vorschlags für das Prozessdiagramm eines Anwendungs-Releases."""
    from . import diagram_suggestion

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(_app_releases_qs(app), id=release_id)
    return diagram_suggestion.view(rel)


@applications_router.post("/{application_id}/releases/{release_id}/diagram-suggestion", response={202: dict})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def start_application_diagram_suggestion(request, application_id: UUID, release_id: UUID):
    """Lässt die KI ein Prozessdiagramm für ein Anwendungs-Release vorschlagen."""
    from . import diagram_suggestion
    from .router import _diagram_guard

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(_app_releases_qs(app).select_related("project"), id=release_id)
    actor = actor_name(request)
    return 202, _diagram_guard(lambda: diagram_suggestion.start(rel, rel.project, actor))


@applications_router.delete("/{application_id}/releases/{release_id}/diagram-suggestion", response=dict)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def discard_application_diagram_suggestion(request, application_id: UUID, release_id: UUID):
    """Verwirft den KI-Vorschlag für das Prozessdiagramm eines Anwendungs-Releases."""
    from . import diagram_suggestion

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(_app_releases_qs(app), id=release_id)
    return diagram_suggestion.discard(rel)


@applications_router.get("/{application_id}/releases/{release_id}/urgent", response=dict)
def preview_application_urgent_change(request, application_id: UUID, release_id: UUID, task_id: UUID):
    from apps.tasks.models import Task
    from . import services_release_urgent as urgent

    app = get_object_or_404(Application, id=application_id)
    release = get_object_or_404(_app_releases_qs(app), id=release_id)
    task = get_object_or_404(Task, id=task_id)
    try:
        return urgent.preview(release, task)
    except urgent.UrgentChangeError as exc:
        raise HttpError(exc.status, str(exc))


@applications_router.post("/{application_id}/releases/{release_id}/urgent", response=dict)
@allow_roles(ROLES_PO_ADMIN, message="Dringende Release-Änderungen erfordern PRODUCT_OWNER oder ADMIN.")
def apply_application_urgent_change(request, application_id: UUID, release_id: UUID, payload: UrgentChangeIn):
    from apps.tasks.models import Task
    from . import services_release_urgent as urgent

    app = get_object_or_404(Application, id=application_id)
    release = get_object_or_404(_app_releases_qs(app), id=release_id)
    task = get_object_or_404(Task, id=payload.task_id)
    actor = actor_name(request)
    try:
        return urgent.apply(release, task, payload.action, version=payload.version, title=payload.title, actor=actor)
    except urgent.UrgentChangeError as exc:
        raise HttpError(exc.status, str(exc))


@applications_router.get("/{application_id}/releases/{release_id}/gate", response=ReleaseGateOut)
def get_application_release_gate(request, application_id: UUID, release_id: UUID):
    """Lage vor Merge und Promote eines Anwendungs-Releases (nur lesend)."""
    from .services_release_gate import release_gate

    app = get_object_or_404(Application, id=application_id)
    release = get_object_or_404(_app_releases_qs(app).select_related("project", "application"), id=release_id)
    return release_gate(release, list(_app_stages_qs(app).select_related("project", "application")))


@applications_router.post("/{application_id}/releases/{release_id}/merge", response=ReleaseMergeOut)
@allow_roles(ROLES_PO_ADMIN, message="Release-Merge erfordert die Rolle PRODUCT_OWNER oder ADMIN.")
@serialize_pr_operations
def approve_application_release_merge(request, application_id: UUID, release_id: UUID):
    """Gibt approbierte PRs eines aktiven Anwendungs-Releases zum Merge frei."""
    from .services_release_merge import merge_release

    app = get_object_or_404(Application, id=application_id)
    release = get_object_or_404(_app_releases_qs(app), id=release_id)
    return merge_release(release)


@applications_router.post("/{application_id}/releases/{release_id}/deploy", response=ReleaseDeployOut)
@allow_roles(ROLES_PO_ADMIN, message="Release-Deployments und Promote erfordern die Rolle PRODUCT_OWNER oder ADMIN.")
def deploy_application_release(
    request,
    application_id: UUID,
    release_id: UUID,
    payload: ReleaseDeployIn,
):
    """Rollt ein Anwendungs- bzw. Patch-Release auf eine Stage der Anwendung aus."""
    from .router import execute_release_deploy

    app = get_object_or_404(Application, id=application_id)
    rel = get_object_or_404(
        _app_releases_qs(app).select_related("project", "application").prefetch_related("tasks"),
        id=release_id,
    )
    stage = get_object_or_404(
        _app_stages_qs(app).select_related("project", "application"),
        id=payload.stage_id,
    )
    return execute_release_deploy(
        rel,
        stage,
        mark_tasks_done=payload.mark_tasks_done,
        close_tasks=payload.close_tasks,
        without_version=payload.without_version,
        actor=actor_name(request),
    )


@applications_router.get("/{application_id}/sbom/components", response=SbomComponentsOut)
def get_application_sbom_components(request, application_id: UUID):
    """TW-470: Gespeicherte SBOM-Komponentenliste der Anwendung (404 ohne Liste)."""
    from .sbom import serialize_snapshot

    return serialize_snapshot(get_object_or_404(Application, id=application_id), "application")


@applications_router.get("/{application_id}/sbom/download")
def download_application_sbom(request, application_id: UUID):
    """TW-470: SBOM der Anwendung als CycloneDX-JSON-Datei."""
    from .sbom import download_response

    return download_response(get_object_or_404(Application, id=application_id))


@applications_router.get("/{application_id}/usage", response=ApplicationLifecycleUsageOut)
def get_application_lifecycle_usage(
    request,
    application_id: UUID,
    from_date: Optional[date] = Query(default=None, alias="from"),
    to_date: Optional[date] = Query(default=None, alias="to"),
):
    """
    Task 11b: Aggregiert KI-Nutzung, Tokens, Kosten, Story Points, Releases, Tests/Coverage und SBOM
    über den gesamten Lebenszyklus einer Anwendung (alle Projekte mit dieser Hauptanwendung +
    Patch-Releases ohne Projekt; beteiligte Projekte ohne Hauptanwendungs-Rolle werden getrennt
    ausgewiesen, damit nichts doppelt summiert wird).
    """
    from apps.ai_assistant.models import AgentExecutionRun, PromptLog
    from apps.ai_assistant.router import _add_cost, _add_tokens, _token_sort_key
    from apps.tasks.models import Task

    app = get_object_or_404(Application, id=application_id)
    links = list(ProjectApplication.objects.filter(application=app).select_related("project"))
    primary_projects = [lk.project for lk in links if lk.is_primary]
    involved_only = [lk.project for lk in links if not lk.is_primary]
    primary_ids = [p.id for p in primary_projects]
    primary_by_id = {p.id: p for p in primary_projects}

    # Tasks der Hauptanwendungs-Projekte ODER direkt einem projektlosen Release dieser Anwendung zugeordnet
    task_q = Q(release__application_id=app.id, release__project__isnull=True)
    if primary_ids:
        task_q = task_q | Q(project_id__in=primary_ids)
    tasks_qs = Task.objects.filter(task_q).distinct()
    if from_date:
        tasks_qs = tasks_qs.filter(created_at__date__gte=from_date)
    if to_date:
        tasks_qs = tasks_qs.filter(created_at__date__lte=to_date)

    tasks_list = list(tasks_qs.values("id", "project_id", "story_points", "status"))
    total_sp = sum(int(t["story_points"] or 0) for t in tasks_list)
    done_sp = sum(int(t["story_points"] or 0) for t in tasks_list if t["status"] in ("DONE", "CLOSED"))

    prompt_q = Q(task__release__application_id=app.id, task__release__project__isnull=True)
    run_q = Q(task__release__application_id=app.id, task__release__project__isnull=True)
    if primary_ids:
        prompt_q = (
            prompt_q
            | Q(task__project_id__in=primary_ids)
            | Q(task__isnull=True, thread__project_id__in=primary_ids)
        )
        run_q = run_q | Q(task__project_id__in=primary_ids)

    prompt_qs = PromptLog.objects.filter(prompt_q).distinct()
    run_qs = AgentExecutionRun.objects.filter(run_q).distinct()
    if from_date:
        prompt_qs = prompt_qs.filter(created_at__date__gte=from_date)
        run_qs = run_qs.filter(created_at__date__gte=from_date)
    if to_date:
        prompt_qs = prompt_qs.filter(created_at__date__lte=to_date)
        run_qs = run_qs.filter(created_at__date__lte=to_date)

    prompts = list(
        prompt_qs.values(
            "id",
            "task_id",
            "task__project_id",
            "thread__project_id",
            "model_name",
            "prompt_purpose",
            "tokens_used",
            "duration_ms",
            "triggered_by",
            "created_at",
        )
    )
    runs = list(
        run_qs.values(
            "id",
            "task_id",
            "task__project_id",
            "model_name",
            "skill_used",
            "total_tokens",
            "total_duration_ms",
            "triggered_by",
            "created_at",
        )
    )

    person_map: dict[str, dict] = {}
    model_map: dict[str, dict] = {}
    purpose_map: dict[str, dict] = {}
    project_slices: dict[str, dict] = {}
    task_ids_with_ai = set()
    total_tokens: Optional[int] = 0
    total_duration_ms = 0
    total_cost: Optional[float] = 0.0
    last_activity = None

    def _slice_for(proj_id: Optional[UUID]) -> dict:
        key = str(proj_id) if proj_id and proj_id in primary_by_id else "__PATCH__"
        if key not in project_slices:
            p_name = primary_by_id[proj_id].name if proj_id and proj_id in primary_by_id else "Direkte Patch-Releases (ohne Projekt)"
            project_slices[key] = {
                "project_id": proj_id if proj_id and proj_id in primary_by_id else None,
                "project_name": p_name,
                "prompts_count": 0,
                "runs_count": 0,
                "tokens": 0,
                "duration_ms": 0,
                "estimated_cost_eur": 0.0,
                "story_points_total": 0,
                "story_points_done": 0,
            }
        return project_slices[key]

    for p in primary_projects:
        _slice_for(p.id)

    for t in tasks_list:
        sl = _slice_for(t["project_id"])
        sp = int(t["story_points"] or 0)
        sl["story_points_total"] += sp
        if t["status"] in ("DONE", "CLOSED"):
            sl["story_points_done"] += sp

    def _touch_person(name: str):
        key = (name or "").strip() or "Unbekannt / System"
        if key not in person_map:
            person_map[key] = {
                "person": key,
                "prompts_count": 0,
                "runs_count": 0,
                "total_count": 0,
                "tokens": 0,
                "duration_ms": 0,
                "estimated_cost_eur": 0.0,
            }
        return person_map[key]

    def _touch_model(name: str):
        key = (name or "").strip() or "Unbekannt"
        if key not in model_map:
            model_map[key] = {
                "model_name": key,
                "count": 0,
                "tokens": 0,
                "duration_ms": 0,
                "estimated_cost_eur": 0.0,
            }
        return model_map[key]

    def _touch_purpose(name: str):
        key = (name or "").strip() or "CUSTOM"
        if key not in purpose_map:
            purpose_map[key] = {
                "purpose": key,
                "count": 0,
                "tokens": 0,
                "duration_ms": 0,
            }
        return purpose_map[key]

    for p in prompts:
        if p["task_id"]:
            task_ids_with_ai.add(p["task_id"])
        tok = p["tokens_used"]
        dur = int(p["duration_ms"] or 0)
        total_tokens = _add_tokens(total_tokens, tok)
        total_duration_ms += dur
        total_cost = _add_cost(total_cost, tok, p["model_name"])
        if p["created_at"] and (last_activity is None or p["created_at"] > last_activity):
            last_activity = p["created_at"]

        pe = _touch_person(p["triggered_by"])
        pe["prompts_count"] += 1
        pe["total_count"] += 1
        pe["tokens"] = _add_tokens(pe["tokens"], tok)
        pe["duration_ms"] += dur
        pe["estimated_cost_eur"] = _add_cost(pe["estimated_cost_eur"], tok, p["model_name"])

        mo = _touch_model(p["model_name"])
        mo["count"] += 1
        mo["tokens"] = _add_tokens(mo["tokens"], tok)
        mo["duration_ms"] += dur
        mo["estimated_cost_eur"] = _add_cost(mo["estimated_cost_eur"], tok, p["model_name"])

        pu = _touch_purpose(p["prompt_purpose"])
        pu["count"] += 1
        pu["tokens"] = _add_tokens(pu["tokens"], tok)
        pu["duration_ms"] += dur

        sl = _slice_for(p["task__project_id"] or p["thread__project_id"])
        sl["prompts_count"] += 1
        sl["tokens"] = _add_tokens(sl["tokens"], tok)
        sl["duration_ms"] += dur
        sl["estimated_cost_eur"] = _add_cost(sl["estimated_cost_eur"], tok, p["model_name"])

    for r in runs:
        if r["task_id"]:
            task_ids_with_ai.add(r["task_id"])
        tok = r["total_tokens"]
        dur = int(r["total_duration_ms"] or 0)
        total_tokens = _add_tokens(total_tokens, tok)
        total_duration_ms += dur
        total_cost = _add_cost(total_cost, tok, r["model_name"])
        if r["created_at"] and (last_activity is None or r["created_at"] > last_activity):
            last_activity = r["created_at"]

        pe = _touch_person(r["triggered_by"])
        pe["runs_count"] += 1
        pe["total_count"] += 1
        pe["tokens"] = _add_tokens(pe["tokens"], tok)
        pe["duration_ms"] += dur
        pe["estimated_cost_eur"] = _add_cost(pe["estimated_cost_eur"], tok, r["model_name"])

        mo = _touch_model(r["model_name"])
        mo["count"] += 1
        mo["tokens"] = _add_tokens(mo["tokens"], tok)
        mo["duration_ms"] += dur
        mo["estimated_cost_eur"] = _add_cost(mo["estimated_cost_eur"], tok, r["model_name"])

        pu = _touch_purpose(f"RUN:{r['skill_used'] or 'none'}")
        pu["count"] += 1
        pu["tokens"] = _add_tokens(pu["tokens"], tok)
        pu["duration_ms"] += dur

        sl = _slice_for(r["task__project_id"])
        sl["runs_count"] += 1
        sl["tokens"] = _add_tokens(sl["tokens"], tok)
        sl["duration_ms"] += dur
        sl["estimated_cost_eur"] = _add_cost(sl["estimated_cost_eur"], tok, r["model_name"])

    total_events = len(prompts) + len(runs)
    avg_duration_ms = int(total_duration_ms / total_events) if total_events > 0 else 0

    all_releases = list(_app_releases_qs(app).values("id", "release_kind", "project_id"))
    releases_count = len(all_releases)
    patch_releases_count = sum(
        1 for rel in all_releases if rel["release_kind"] in ("PATCH", "HOTFIX") or rel["project_id"] is None
    )

    # Neueste Test-/Coverage-Kennzahlen aus den Hauptanwendungs-Projekten
    latest_test_proj = next(
        (
            p
            for p in sorted(
                primary_projects,
                key=lambda pr: pr.tests_updated_at.isoformat() if pr.tests_updated_at else "",
                reverse=True,
            )
            if p.backend_tests_total is not None or p.frontend_tests_total is not None
        ),
        None,
    )

    # SBOM bevorzugt von der Anwendung selbst, sonst neuestes Hauptanwendungs-Projekt
    sbom_source = app if app.sbom_components_total is not None or app.sbom_scanner else next(
        (p for p in primary_projects if p.sbom_components_total is not None or p.sbom_scanner),
        app,
    )
    from .models import SbomSnapshot

    sbom_source_kind = "application" if isinstance(sbom_source, Application) else "project"
    sbom_has_components = SbomSnapshot.objects.filter(**{sbom_source_kind: sbom_source}).exists()

    return ApplicationLifecycleUsageOut(
        application_id=app.id,
        application_name=app.name,
        from_date=from_date,
        to_date=to_date,
        total_prompts=len(prompts),
        total_runs=len(runs),
        total_tasks_with_ai=len(task_ids_with_ai),
        total_tokens=total_tokens,
        total_duration_ms=total_duration_ms,
        avg_duration_ms=avg_duration_ms,
        estimated_cost_eur=round(total_cost, 4) if total_cost is not None else None,
        last_activity_at=last_activity,
        total_story_points=total_sp,
        completed_story_points=done_sp,
        releases_count=releases_count,
        patch_releases_count=patch_releases_count,
        backend_tests_total=latest_test_proj.backend_tests_total if latest_test_proj else None,
        backend_tests_passed=latest_test_proj.backend_tests_passed if latest_test_proj else None,
        backend_coverage_percent=latest_test_proj.backend_coverage_percent if latest_test_proj else None,
        frontend_tests_total=latest_test_proj.frontend_tests_total if latest_test_proj else None,
        frontend_tests_passed=latest_test_proj.frontend_tests_passed if latest_test_proj else None,
        frontend_coverage_percent=latest_test_proj.frontend_coverage_percent if latest_test_proj else None,
        sbom_components_total=sbom_source.sbom_components_total,
        sbom_vuln_critical=sbom_source.sbom_vuln_critical,
        sbom_vuln_high=sbom_source.sbom_vuln_high,
        sbom_vuln_medium=sbom_source.sbom_vuln_medium,
        sbom_vuln_low=sbom_source.sbom_vuln_low,
        sbom_scanner=sbom_source.sbom_scanner or "",
        sbom_source_kind=sbom_source_kind if (sbom_source.sbom_components_total is not None or sbom_source.sbom_scanner) else "",
        sbom_source_id=sbom_source.id,
        sbom_has_components=sbom_has_components,
        by_person=sorted(person_map.values(), key=lambda x: (-x["total_count"], _token_sort_key(x["tokens"]))),
        by_model=sorted(model_map.values(), key=lambda x: (-x["count"], _token_sort_key(x["tokens"]))),
        by_purpose=sorted(purpose_map.values(), key=lambda x: (-x["count"], _token_sort_key(x["tokens"]))),
        by_project=[
            ApplicationProjectUsageSliceOut(**v)
            for v in project_slices.values()
        ],
        involved_projects=[
            ApplicationInvolvedProjectOut(project_id=p.id, project_name=p.name, status=p.status)
            for p in involved_only
        ],
    )

