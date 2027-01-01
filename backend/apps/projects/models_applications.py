import uuid
from pathlib import PurePosixPath

from django.db import models
from django.db.models import F, Q


class DesignGuide(models.Model):
    """Design Guide mit Penpot-Verweis und versioniertem Token-Export (JSON) für Klick-Dummies und Umsetzung."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150, unique=True, verbose_name="Name")
    description = models.TextField(blank=True, default="", verbose_name="Beschreibung")
    penpot_ref = models.CharField(max_length=500, blank=True, default="", verbose_name="Penpot-Verweis")
    tokens_version = models.CharField(max_length=64, blank=True, default="", verbose_name="Token-Version")
    tokens_json = models.JSONField(default=dict, blank=True, verbose_name="Token-Export (JSON)")
    tokens_filename = models.CharField(max_length=255, blank=True, default="")
    tokens_updated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Design Guide"
        verbose_name_plural = "Design Guides"

    def __str__(self) -> str:
        ver = f" (v{self.tokens_version})" if self.tokens_version else ""
        return f"{self.name}{ver}"


class Application(models.Model):
    """Dauerhafte Anwendung, Modul oder Infrastruktur-Komponente im Service-Inventar (TH-12 / TW-37)."""

    class DummyProfile(models.TextChoices):
        WEB_MOCK = "WEB_MOCK", "Web-Mock"
        APEX = "APEX", "Oracle APEX"
        DEVICE_SIM = "DEVICE_SIM", "Gerätesimulation"
        IMAGES = "IMAGES", "Bilder"
        NONE = "NONE", "Kein Klick-Dummy"

    SERVICE_TYPE_CHOICES = [
        ("APPLICATION", "Anwendung"),
        ("MODULE", "Wiederverwendbares Modul"),
        ("FIREWALL", "Firewall"),
        ("SERVER", "Server / Host"),
        ("NETWORK", "Netzwerk"),
        ("WAF", "Web Application Firewall"),
        ("IDP", "Identity Provider"),
        ("CERTIFICATE", "Zertifikat"),
        ("DATABASE", "Datenbank"),
        ("DEVICE", "Gerät / Platine"),
        ("OTHER", "Sonstiges"),
    ]

    LIFECYCLE_CHOICES = [
        ("IN_DEVELOPMENT", "In Entwicklung"),
        ("ON_TEST", "Im Test"),
        ("IN_OPERATION", "In Betrieb"),
        ("PHASE_OUT", "Auslaufend"),
        ("RETIRED", "Außer Betrieb"),
    ]

    CRITICALITY_CHOICES = [
        ("LOW", "Niedrig"),
        ("MEDIUM", "Mittel"),
        ("HIGH", "Hoch"),
        ("CRITICAL", "Kritisch"),
    ]

    ORIGIN_CHOICES = [
        ("MANUAL", "Manuell"),
        ("IMPORT", "Inventar-Import"),
        ("AI_LEARNED", "Von KI gelernt"),
        ("CMDB", "CMDB"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150, unique=True, verbose_name="Name")
    # Kurzlink /KASSE; später auch Task-Präfix (TW-494). Regeln: apps/projects/short_links.py
    short_key = models.CharField(max_length=10, blank=True, default="", db_default="", verbose_name="Kürzel")
    description = models.TextField(blank=True, default="", verbose_name="Beschreibung")
    dummy_profile = models.CharField(
        max_length=10, choices=DummyProfile.choices, default=DummyProfile.NONE, db_default="NONE",
    )
    simulator_ha_url = models.CharField(
        max_length=500,
        blank=True,
        default="",
        db_default="",
        verbose_name="Home-Assistant-Testinstanz (URL)",
    )
    design_guide = models.ForeignKey(
        DesignGuide,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="applications",
        verbose_name="Design Guide",
    )
    implementation_template = models.ForeignKey(
        "ImplementationTemplate",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="applications",
        verbose_name="Umsetzungsvorlage",
    )
    service_type = models.CharField(
        max_length=24,
        choices=SERVICE_TYPE_CHOICES,
        default="APPLICATION",
        db_index=True,
        verbose_name="Typ",
    )
    lifecycle_status = models.CharField(
        max_length=24,
        choices=LIFECYCLE_CHOICES,
        default="IN_DEVELOPMENT",
        db_index=True,
        verbose_name="Lebenszyklus-Status",
    )
    criticality = models.CharField(
        max_length=16,
        choices=CRITICALITY_CHOICES,
        default="MEDIUM",
        db_index=True,
        verbose_name="Kritikalität",
    )
    business_owner = models.CharField(max_length=150, blank=True, default="", verbose_name="Fachlich Verantwortliche(r)")
    technical_owner = models.CharField(max_length=150, blank=True, default="", verbose_name="Technisch Verantwortliche(r)")
    git_url = models.URLField(blank=True, default="", verbose_name="Git-Repository-URL")
    repo_path = models.CharField(max_length=500, blank=True, default="", verbose_name="Lokaler Repo-Pfad (Worker)")
    eap_build = models.JSONField(null=True, blank=True, default=None)
    eap_scan = models.JSONField(default=dict, db_default={}, blank=True)
    handbook_url = models.URLField(blank=True, default="", verbose_name="Betriebshandbuch-URL")
    external_id = models.CharField(max_length=120, blank=True, default="", verbose_name="Externe ID (CMDB)")
    origin = models.CharField(
        max_length=20,
        choices=ORIGIN_CHOICES,
        default="MANUAL",
        db_index=True,
        verbose_name="Herkunft",
    )
    sbom_components_total = models.IntegerField(null=True, blank=True)
    sbom_vuln_critical = models.IntegerField(null=True, blank=True)
    sbom_vuln_high = models.IntegerField(null=True, blank=True)
    sbom_vuln_medium = models.IntegerField(null=True, blank=True)
    sbom_vuln_low = models.IntegerField(null=True, blank=True)
    sbom_license_issues = models.IntegerField(null=True, blank=True)
    sbom_scanner = models.CharField(max_length=40, blank=True, default="")
    sbom_format = models.CharField(max_length=40, blank=True, default="")
    sbom_report_url = models.CharField(max_length=500, blank=True, default="")
    sbom_commit_sha = models.CharField(max_length=64, blank=True, default="")
    sbom_updated_at = models.DateTimeField(null=True, blank=True)
    # TW-479: Nur Anwendungen mit dieser Freigabe erscheinen in der öffentlichen Roadmap (ROADMAP.md)
    public_roadmap = models.BooleanField(default=False, verbose_name="Öffentliche Roadmap")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Anwendung / Service"
        verbose_name_plural = "Anwendungen & Services"
        constraints = [
            models.UniqueConstraint(fields=["short_key"], condition=~models.Q(short_key=""), name="unique_application_short_key"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.get_lifecycle_status_display()})"


class ImplementationTemplate(models.Model):
    """Umsetzungsvorlage (Guide, Profil/Technologie, Repo & Pfad, Skill, Komponentenbibliothek, fester Commit, Status)."""

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Entwurf"
        APPROVED = "APPROVED", "Freigegeben"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150, unique=True, verbose_name="Name")
    description = models.TextField(blank=True, default="", verbose_name="Beschreibung")
    design_guide = models.ForeignKey(
        DesignGuide,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="templates",
        verbose_name="Design Guide",
    )
    dummy_profile = models.CharField(
        max_length=10,
        choices=Application.DummyProfile.choices,
        default=Application.DummyProfile.WEB_MOCK,
        db_default="WEB_MOCK",
        verbose_name="Klick-Dummy-Profil",
    )
    technology = models.CharField(max_length=120, blank=True, default="", verbose_name="Technologie / Profil")
    git_url = models.CharField(max_length=500, blank=True, default="", verbose_name="Vorlagen-Repository (Git-URL)")
    repo_path = models.CharField(max_length=500, blank=True, default="", verbose_name="Lokaler Repo-Pfad (Worker)")
    template_path = models.CharField(max_length=500, blank=True, default="", verbose_name="Ordner/Pfad im Repository")
    skill_id = models.CharField(max_length=64, blank=True, default="none", verbose_name="KI-Skill")
    component_library = models.CharField(max_length=150, blank=True, default="", verbose_name="Komponentenbibliothek")
    pinned_commit = models.CharField(max_length=64, blank=True, default="", verbose_name="Fester Commit")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DRAFT,
        db_default="DRAFT",
        db_index=True,
        verbose_name="Status",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Umsetzungsvorlage"
        verbose_name_plural = "Umsetzungsvorlagen"

    def __str__(self) -> str:
        return f"{self.name} ({self.get_status_display()})"


class ProjectApplication(models.Model):
    """Zuordnung zwischen Projekt und betroffenen Anwendungen (genau eine optionale Hauptanwendung)."""

    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="application_links",
    )
    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="project_links",
    )
    is_primary = models.BooleanField(default=False, verbose_name="Hauptanwendung")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_primary", "application__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "application"],
                name="unique_project_application",
            ),
            models.UniqueConstraint(
                fields=["project"],
                condition=Q(is_primary=True),
                name="one_primary_application_per_project",
            ),
        ]
        verbose_name = "Projekt-Anwendungs-Verknüpfung"
        verbose_name_plural = "Projekt-Anwendungs-Verknüpfungen"

    def __str__(self) -> str:
        suffix = " [Hauptanwendung]" if self.is_primary else ""
        return f"{self.project.name} → {self.application.name}{suffix}"


class ApplicationDependency(models.Model):
    """Gerichtete Abhängigkeit zwischen zwei Anwendungen/Services inkl. Modul-Version und Bestätigungsstatus."""

    KIND_CHOICES = [
        ("USES", "Nutzt"),
        ("EMBEDS", "Bindet Modul ein"),
        ("RUNS_ON", "Läuft auf"),
        ("PROTECTED_BY", "Geschützt durch"),
        ("AUTHENTICATES_VIA", "Authentifiziert über"),
    ]

    STATUS_CHOICES = [
        ("PROPOSED", "Vorgeschlagen"),
        ("CONFIRMED", "Bestätigt"),
        ("REJECTED", "Verworfen"),
    ]

    ORIGIN_CHOICES = [
        ("MANUAL", "Manuell"),
        ("IMPORT", "Inventar-Import"),
        ("THREAD", "Aus Thread gelernt"),
        ("INCIDENT", "Aus Vorfall gelernt"),
        ("LOG", "Aus Logs gelernt"),
        ("CODE", "Aus Code gelernt"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="dependencies_out",
        verbose_name="Quelle",
    )
    target = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="dependencies_in",
        verbose_name="Ziel",
    )
    kind = models.CharField(max_length=24, choices=KIND_CHOICES, default="USES")
    embedded_version = models.CharField(
        max_length=50,
        blank=True,
        default="",
        verbose_name="Eingebundene Modul-Version",
    )
    description = models.TextField(blank=True, default="")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="CONFIRMED", db_index=True)
    origin = models.CharField(max_length=16, choices=ORIGIN_CHOICES, default="MANUAL")
    evidence = models.JSONField(default=list, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["source__name", "target__name", "kind"]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "target", "kind"],
                name="unique_application_dependency",
            ),
            models.CheckConstraint(
                condition=~Q(source=F("target")),
                name="application_dependency_no_self",
            ),
        ]
        verbose_name = "Anwendungs-Abhängigkeit"
        verbose_name_plural = "Anwendungs-Abhängigkeiten"

    def __str__(self) -> str:
        ver = f" ({self.embedded_version})" if self.embedded_version else ""
        return f"{self.source.name} --[{self.kind}{ver}]--> {self.target.name}"


def resolve_repo(project=None, application: Application | None = None) -> tuple[str, str]:
    """
    Löst `(git_url, repo_path)` auf: bevorzugt die übergebene `Application` bzw.
    `project.primary_application` und fällt pro Feld auf `project` zurück.
    """
    eff_app = application
    if eff_app is None and project is not None:
        eff_app = getattr(project, "primary_application", None)

    app_git = (getattr(eff_app, "git_url", "") or "").strip() if eff_app else ""
    app_repo = (getattr(eff_app, "repo_path", "") or "").strip() if eff_app else ""
    proj_git = (getattr(project, "git_url", "") or "").strip() if project else ""
    proj_repo = (getattr(project, "repo_path", "") or "").strip() if project else ""

    return (app_git or proj_git, app_repo or proj_repo)


def repo_path_hint(project) -> str:
    """Hinweis, wenn Projekt und Hauptanwendung verschiedene Repo-Pfade nennen."""
    app = project.primary_application
    own = (project.repo_path or "").strip()
    main = (app.repo_path or "").strip() if app else ""
    if not own or not main or PurePosixPath(own) == PurePosixPath(main):
        return ""
    return (
        f"Der Repo-Pfad des Projekts ({own}) weicht vom Pfad der Hauptanwendung „{app.name}“ ({main}) ab. "
        "Tasks arbeiten im Pfad der Hauptanwendung. Bitte beide Angaben angleichen."
    )


def is_self_application(project=None, application: Application | None = None) -> bool:
    """Gehört die effektive Ziel-Anwendung zur laufenden KIKokon-Instanz?"""
    if application is None and project is not None:
        application = project.primary_application
    if application is None:
        return bool(project and project.is_self)
    return ProjectApplication.objects.filter(
        application=application, project__is_self=True, is_primary=True,
    ).exists()


def adopt_projects_with_models(
    ProjectModel,
    ApplicationModel,
    ProjectApplicationModel,
    ProjectStageModel,
    ProjectReleaseModel,
) -> dict[str, int]:
    """
    Idempotente Übernahme bestehender Projekte (mit Repo, Stages oder Releases) als Hauptanwendung
    inkl. Zuordnung vorhandener Stages und Releases (Teil C / Task 9).
    """
    created_apps = 0
    stages_adopted = 0
    releases_adopted = 0

    lifecycle_map = {
        "OPERATION": "IN_OPERATION",
        "ARCHIVED": "RETIRED",
    }
    sbom_fields = (
        "sbom_components_total",
        "sbom_vuln_critical",
        "sbom_vuln_high",
        "sbom_vuln_medium",
        "sbom_vuln_low",
        "sbom_license_issues",
        "sbom_scanner",
        "sbom_format",
        "sbom_report_url",
        "sbom_commit_sha",
        "sbom_updated_at",
    )

    for proj in ProjectModel.objects.all().order_by("created_at", "id"):
        has_repo = bool((proj.git_url or "").strip() or (proj.repo_path or "").strip())
        has_stages = ProjectStageModel.objects.filter(project_id=proj.id).exists()
        has_releases = ProjectReleaseModel.objects.filter(project_id=proj.id).exists()
        if not (has_repo or has_stages or has_releases):
            continue

        primary_link = (
            ProjectApplicationModel.objects.filter(project_id=proj.id, is_primary=True)
            .select_related("application")
            .first()
        )
        if primary_link is None:
            base_name = (proj.name or "Anwendung").strip() or "Anwendung"
            cand_name = base_name[:150]
            if ApplicationModel.objects.filter(name=cand_name).exists():
                cand_name = f"{base_name[:138]} (Projekt)"
                seq = 2
                while ApplicationModel.objects.filter(name=cand_name).exists():
                    cand_name = f"{base_name[:132]} (Projekt {seq})"
                    seq += 1

            sbom_kwargs = {f: getattr(proj, f, None) for f in sbom_fields}
            for str_f in ("sbom_scanner", "sbom_format", "sbom_report_url", "sbom_commit_sha"):
                if sbom_kwargs.get(str_f) is None:
                    sbom_kwargs[str_f] = ""

            primary_app = ApplicationModel.objects.create(
                name=cand_name,
                description=proj.description or "",
                service_type="APPLICATION",
                lifecycle_status=lifecycle_map.get(proj.status, "IN_DEVELOPMENT"),
                origin="MANUAL",
                git_url=proj.git_url or "",
                repo_path=proj.repo_path or "",
                **sbom_kwargs,
            )
            ProjectApplicationModel.objects.create(
                project_id=proj.id,
                application_id=primary_app.id,
                is_primary=True,
            )
            created_apps += 1
        else:
            primary_app = primary_link.application

        stages_adopted += ProjectStageModel.objects.filter(
            project_id=proj.id,
            application__isnull=True,
        ).update(application_id=primary_app.id)

        existing_versions = set(
            ProjectReleaseModel.objects.filter(application_id=primary_app.id).values_list("version", flat=True)
        )
        for rel in ProjectReleaseModel.objects.filter(project_id=proj.id, application__isnull=True):
            if rel.version not in existing_versions:
                rel.application_id = primary_app.id
                rel.save(update_fields=["application_id"])
                existing_versions.add(rel.version)
                releases_adopted += 1

    return {
        "created_applications": created_apps,
        "stages_adopted": stages_adopted,
        "releases_adopted": releases_adopted,
    }


def adopt_existing_projects() -> dict[str, int]:
    """Direkter Aufruf mit den aktuellen Laufzeit-Modellen (z. B. für Tests und Admin-Tools)."""
    from .models import Project, ProjectRelease, ProjectStage

    return adopt_projects_with_models(
        Project,
        Application,
        ProjectApplication,
        ProjectStage,
        ProjectRelease,
    )




def task_repo(task) -> tuple[str, str]:
    """`(git_url, repo_path)` für einen Task: explizite Ziel-Anwendung am Task hat Vorrang vor dem Projekt."""
    if task is None:
        return "", ""
    app = getattr(task, "application", None)
    proj = getattr(task, "project", None)
    if app is not None:
        primary = getattr(proj, "primary_application", None) if proj is not None else None
        if primary is not None and primary.id == app.id:
            return resolve_repo(project=proj, application=app)
        return ((app.git_url or "").strip(), (app.repo_path or "").strip())
    return resolve_repo(project=proj, application=None)


def task_application(task) -> Application | None:
    """Effektive Anwendung für einen Task: explizite Ziel-Anwendung, sonst Hauptanwendung des Projekts."""
    if task is None:
        return None
    app = getattr(task, "application", None)
    if app is not None:
        return app
    proj = getattr(task, "project", None)
    return getattr(proj, "primary_application", None) if proj is not None else None
