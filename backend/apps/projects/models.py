import uuid
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Project(models.Model):
    """Ein verwaltetes Projekt (z. B. ESPHome Fleet, Home Assistant Automations)."""

    STATUS_CHOICES = [
        ('IDEA', 'Idee / Intake'),
        ('PLANNING', 'In Planung / Freigabe'),
        ('ACTIVE', 'In Umsetzung'),
        ('OPERATION', 'In Betrieb / Live'),
        ('ARCHIVED', 'Archiviert'),
    ]

    PORTFOLIO_PRIO_CHOICES = [
        ('LOW', 'Niedrig'),
        ('MEDIUM', 'Mittel'),
        ('HIGH', 'Hoch'),
        ('STRATEGIC', 'Strategisch / Prio 1'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200, verbose_name="Projektname")
    # Kurzlink /KASSE; später auch Task-Präfix (TW-494). Regeln: apps/projects/short_links.py
    short_key = models.CharField(max_length=10, blank=True, default="", db_default="", verbose_name="Kürzel")
    description = models.TextField(blank=True, default="", verbose_name="Beschreibung")
    git_url = models.URLField(blank=True, default="", verbose_name="Git Repository URL")
    repo_path = models.CharField(max_length=500, blank=True, default="", verbose_name="Lokaler Repo-Pfad (Worker)")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ACTIVE', db_index=True)
    portfolio_prio = models.CharField(max_length=20, choices=PORTFOLIO_PRIO_CHOICES, default='MEDIUM', db_index=True, verbose_name="Portfolio-Priorität")
    
    # F-03: Ressourcen- & Budget-Governance (PRM)
    allocated_budget_sp = models.PositiveIntegerField(
        default=50,
        verbose_name="Freigegebenes Budget (Story Points)",
        help_text="Maximales Aufwandsbudget in Story Points."
    )
    budget_threshold_warned = models.BooleanField(
        default=False,
        verbose_name="80% Budget-Warnung ausgelöst"
    )
    budget_reapproval_required = models.BooleanField(
        default=False,
        verbose_name="Re-Budgetierung erforderlich (>100%)"
    )

    # F-01: Vorhaben-Intake Metadaten
    intake_customer_name = models.CharField(max_length=150, blank=True, default="", verbose_name="Auftraggeber / Kunde")
    intake_needs_summary = models.TextField(blank=True, default="", verbose_name="Bedürfnisse / Ausgangssituation")
    intake_dialog_transcript = models.JSONField(default=list, blank=True, verbose_name="KI-Intake Dialogverlauf")

    target_objective = models.TextField(
        blank=True,
        default="",
        verbose_name="Projekt-Ziel für KI",
        help_text="Primäres Ziel und Leitplanken, an die sich die KI bei der Bearbeitung aller Tickets dieses Projekts halten muss."
    )
    architectural_rules = models.TextField(
        blank=True,
        default="",
        verbose_name="Architektur- & Code-Regeln",
        help_text="Konkrete technische Regeln (z. B. 'Strict TypeScript, Type Hints, keine Passwörter im Klartext, Pytest vor Commit')."
    )
    verify_commands = models.TextField(
        blank=True,
        default="",
        verbose_name="Prüfbefehle",
        help_text="Befehle, mit denen ein Stand dieses Projekts geprüft wird (ein Befehl pro Zeile). Leer = keine automatischen Prüfungen hinterlegt.",
    )
    test_scopes = models.JSONField(
        default=dict,
        db_default={},
        blank=True,
        verbose_name="Prüfbereiche nach Pfaden",
        help_text="Optionale Zuordnung von Pfadmustern zu Prüfbefehlen, neutralen Dateien und Querbezügen im KI-Lauf. Leer = immer alle Prüfbefehle.",
    )
    is_self = models.BooleanField(
        default=False,
        verbose_name="Ist KIKokon selbst",
        help_text="Schutzflag: KIKokon-eigenes Projekt darf nicht gelöscht werden."
    )
    is_paused = models.BooleanField(
        default=False,
        verbose_name="Projekt pausiert / Not-Aus",
        help_text="Not-Aus auf Projektebene: Stoppt alle automatischen KI-Agenten und Hintergrund-Runs für dieses Projekt."
    )
    backend_tests_total = models.IntegerField(null=True, blank=True)
    backend_tests_passed = models.IntegerField(null=True, blank=True)
    backend_coverage_percent = models.FloatField(null=True, blank=True)
    frontend_tests_total = models.IntegerField(null=True, blank=True)
    frontend_tests_passed = models.IntegerField(null=True, blank=True)
    frontend_coverage_percent = models.FloatField(null=True, blank=True)
    coverage_target_percent = models.FloatField(default=80.0)
    tests_commit_sha = models.CharField(max_length=64, blank=True, default="")
    tests_updated_at = models.DateTimeField(null=True, blank=True)
    # SBOM & Supply-Chain-Kennzahlen (anbieterneutral: Trivy/Grype im Homelab, JFrog Xray im Fork)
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
    code_map_cache = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Gecachter Repo-Grundriss",
        help_text="Gecachter Dateibaum des Projekt-Repositorys für die Floorplan-Code-Karte.",
    )
    applications = models.ManyToManyField(
        "projects.Application",
        through="projects.ProjectApplication",
        related_name="projects",
        blank=True,
        verbose_name="Betroffene Anwendungen",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Projekt"
        verbose_name_plural = "Projekte"
        constraints = [
            models.UniqueConstraint(fields=["short_key"], condition=~models.Q(short_key=""), name="unique_project_short_key"),
        ]

    def __str__(self):
        return f"{self.name} ({self.get_status_display()})"

    @property
    def primary_application(self):
        cache = getattr(self, "_prefetched_objects_cache", None)
        if cache and "application_links" in cache:
            for lk in cache["application_links"]:
                if lk.is_primary:
                    return lk.application
            return None
        link = self.application_links.select_related("application").filter(is_primary=True).first()
        return link.application if link else None


class ProjectThread(models.Model):
    """
    Ein Feature-Thread / Epic / Context-Stream innerhalb eines Projekts.
    Bündelt thematisch zusammenhängende Tasks, User Stories und Agenten-Ziele.
    """

    PHASE_CHOICES = [
        ('SPECIFICATION', '1. PO Spezifikation & Story'),
        ('IN_DEVELOPMENT', '2. KI-Entwicklung & Coden'),
        ('ARCH_APPROVAL', '3. Architektur-Gate (Wartet auf Architekt)'),
        ('PEER_REVIEW', '4. Peer-Review (Wartet auf Entwickler)'),
        ('DOCS_READY', '5. Dokumentation & Betriebshandbuch'),
        ('COMPLETED', '6. Bereit für Deployment & Fertig'),
    ]

    STATUS_CHOICES = [
        ('PLANNING', 'In Planung'),
        ('ACTIVE', 'Aktiv / In Bearbeitung'),
        ('IN_REVIEW', 'In Prüfung / Test'),
        ('COMPLETED', 'Abgeschlossen'),
    ]

    PRIORITY_CHOICES = [
        ('LOW', 'Niedrig'),
        ('MEDIUM', 'Mittel'),
        ('HIGH', 'Hoch'),
        ('CRITICAL', 'Kritisch'),
    ]

    THREAD_KIND_CHOICES = [
        ('FEATURE', 'Feature-Thread'),
        ('CONCEPT', 'Konzept / Brainstorming'),
    ]

    AI_PROVIDER_CHOICES = [
        ('', 'Keiner'),
        ('worker-claude', 'Claude Code CLI (Worker)'),
        ('worker-agy', 'Google Antigravity CLI (Worker)'),
        ('worker-codex', 'Codex CLI (Worker)'),
        ('litellm', 'LiteLLM-Gateway (API-Token)'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    thread_number = models.PositiveIntegerField(
        null=True,
        blank=True,
        unique=True,
        db_index=True,
        verbose_name="Thread-Nummer",
    )
    project = models.ForeignKey(Project, related_name='threads', on_delete=models.CASCADE)
    title = models.CharField(max_length=200, verbose_name="Thread-Titel / Feature")
    description = models.TextField(blank=True, default="", verbose_name="Beschreibung / Problemstellung")
    objective = models.TextField(
        blank=True,
        default="",
        verbose_name="Thread-Ziel / User Story",
        help_text="Das konkrete Ziel für diesen Feature-Stream (wird an alle untergeordneten Tasks vererbt)."
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ACTIVE', db_index=True)
    phase = models.CharField(max_length=30, choices=PHASE_CHOICES, default='SPECIFICATION', db_index=True, verbose_name="Entwicklungsphase")
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default='MEDIUM', db_index=True)
    tags = models.JSONField(default=list, blank=True)
    is_paused = models.BooleanField(
        default=False,
        verbose_name="Thread pausiert / Not-Aus",
        help_text="Not-Aus auf Feature-Thread-Ebene: Friert die KI-Bearbeitung dieses Threads sofort ein."
    )

    # Freigabe-Gates (Human-in-the-Loop)
    arch_approved_by = models.CharField(max_length=150, blank=True, default="", verbose_name="Architektur freigegeben von")
    arch_approved_at = models.DateTimeField(null=True, blank=True, verbose_name="Architektur freigegeben am")
    peer_reviewed_by = models.CharField(max_length=150, blank=True, default="", verbose_name="Code-Review freigegeben von")
    peer_reviewed_at = models.DateTimeField(null=True, blank=True, verbose_name="Code-Review freigegeben am")

    # Living Documentation & Betriebshandbuch (Confluence-Ersatz)
    documentation_markdown = models.TextField(
        blank=True,
        default="",
        verbose_name="Technische Dokumentation & ADR",
        help_text="Architektur-Entscheidungen, Komponentenaufbau und Schnittstellen (automatisch KI-generiert)."
    )
    runbook_markdown = models.TextField(
        blank=True,
        default="",
        verbose_name="Betriebshandbuch & Runbook",
        help_text="Deployment-Anleitung, Rollback-Schritte, GPIOs, Portbelegung und Troubleshooting."
    )
    training_markdown = models.TextField(
        blank=True,
        default="",
        verbose_name="Schulungsunterlagen & Anwenderleitfaden",
        help_text="Praxisnahe Schritt-für-Schritt-Anleitung, Übungsszenarien und FAQ für Anwender & Support."
    )
    docs_generation_status = models.CharField(
        max_length=20,
        blank=True,
        default="IDLE",
        verbose_name="Doku-Generierungsstatus",
    )
    docs_generation_error = models.TextField(
        blank=True,
        default="",
        verbose_name="Doku-Generierungsfehler",
    )

    # Konzept-Threads (Brainstorming → Umsetzungsplan)
    thread_kind = models.CharField(
        max_length=20,
        choices=THREAD_KIND_CHOICES,
        default='FEATURE',
        db_index=True,
        verbose_name="Thread-Art",
    )
    position = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Reihenfolge im Projekt",
        help_text="Leer = keine feste Reihenfolge (Sortierung wie bisher nach letzter Änderung).",
    )
    ai_provider = models.CharField(
        max_length=20,
        choices=AI_PROVIDER_CHOICES,
        blank=True,
        default="",
        verbose_name="KI-Anbieter (Konzept)",
    )
    ai_model = models.CharField(
        max_length=160,
        blank=True,
        default="",
        verbose_name="Angefordertes Modell (fest für die Brainstorming-Phase)",
    )
    ai_model_resolved = models.CharField(
        max_length=160,
        blank=True,
        default="",
        verbose_name="Tatsächlich antwortendes Modell",
    )
    conversation_summary = models.TextField(
        blank=True,
        default="",
        verbose_name="Zusammenfassung älterer Gesprächsrunden",
    )
    plan_draft = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Entwurf des Umsetzungsplans",
    )
    concept_job = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Laufende oder fehlgeschlagene KI-Runde (Hintergrund)",
    )
    concept_use_repo_context = models.BooleanField(
        default=True,
        verbose_name="Repo-Kontext einbeziehen (Konzept)",
        help_text="KI-Runden und „Plan ableiten“ lesen das Projekt-Repo (read-only), sofern am Projekt ein Repo-Pfad steht.",
    )
    concept_related_application_ids = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Verwandte Anwendungen (Konzept)",
        help_text="Anwendungen aus dem Inventar, deren Repos die KI im Konzept lesend einbeziehen darf.",
    )
    concept_context_paths = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Mitgegebene Dateien und Ordner (Konzept)",
        help_text="Von Hand gewählte Pfade im Projekt-Repo, die in jeder KI-Runde mit Vorrang mitgehen. Ordner enden mit /.",
    )
    situation_enabled = models.BooleanField(
        default=False,
        verbose_name="Lagebild mitsenden (Lage-Thread)",
        help_text="Bei jeder KI-Runde gehen Tasks, PRs, Worker-Klon und Stages des Projekts mit; die KI darf Aktionen als Knöpfe vorschlagen.",
    )
    target_structure = models.TextField(
        blank=True,
        default="",
        verbose_name="Ziel-Struktur (Konzept)",
        help_text="Ordner, App-Grenzen, Wiederverwenden oder Kopieren. Geht in den Prompt jedes Tasks, der aus diesem Konzept stammt.",
    )
    # TW-510: Optionaler Text für den Roadmap-Entwurf (docs/roadmap.md). Die Beschreibung geht nie in den Entwurf.
    public_summary = models.TextField(
        blank=True,
        default="",
        verbose_name="Öffentliche Kurzbeschreibung",
        help_text="1–2 Sätze zum Nutzen für die öffentliche Roadmap; leer = nur der Titel erscheint.",
    )
    public_handbook = models.BooleanField(default=False, verbose_name="Im öffentlichen Handbuch")
    source_concept = models.ForeignKey(
        'self',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='derived_threads',
        verbose_name="Abgeleitet aus Konzept-Thread",
    )
    blocked_by = models.ManyToManyField(
        'self',
        symmetrical=False,
        blank=True,
        related_name='blocking',
        verbose_name="Wird blockiert von",
    )

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [models.F('position').asc(nulls_last=True), '-updated_at']
        verbose_name = "Projekt-Thread"
        verbose_name_plural = "Projekt-Threads"

    @property
    def thread_key(self) -> str:
        return f"TH-{self.thread_number}" if self.thread_number else ""

    def save(self, *args, **kwargs):
        if self.thread_number is None:
            max_num = ProjectThread.objects.aggregate(m=models.Max('thread_number'))['m'] or 0
            self.thread_number = max_num + 1
        super().save(*args, **kwargs)

    def __str__(self):
        prefix = f"{self.thread_key} " if self.thread_number else ""
        return f"{prefix}[{self.project.name}] 🧵 {self.title} ({self.get_status_display()})"


class ThreadConversationMessage(models.Model):
    """Eine Runde im Gespräch eines Konzept-Threads (Verlauf liegt serverseitig, nicht im Browser)."""

    ROLE_CHOICES = [
        ('USER', 'Mensch'),
        ('ASSISTANT', 'KI'),
        ('SYSTEM', 'System-Hinweis'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    thread = models.ForeignKey(ProjectThread, related_name='conversation', on_delete=models.CASCADE)
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    author_name = models.CharField(max_length=150, blank=True, default="")
    content = models.TextField()
    model_name = models.CharField(max_length=160, blank=True, default="")
    duration_ms = models.IntegerField(default=0)
    summarized = models.BooleanField(
        default=False,
        help_text="In die Zusammenfassung des Threads eingeflossen; wird nicht mehr wörtlich mitgeschickt.",
    )
    executed_actions = models.JSONField(
        default=list,
        blank=True,
        help_text="Lage-Thread: bereits ausgeführte Aktionsvorschläge dieser Antwort ({index, ok, message, actor, at}).",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['created_at']
        verbose_name = "Konzept-Gesprächsnachricht"
        verbose_name_plural = "Konzept-Gesprächsnachrichten"

    def __str__(self):
        return f"{self.thread_id} {self.role}: {self.content[:40]}"


class ProjectStage(models.Model):
    """Eine Deployment-Stage innerhalb eines Projekts (z. B. dev, staging, production)."""

    class DummyMode(models.TextChoices):
        OFF = "off", "Aus"
        ALL = "all", "Alle Tasks"
        LIST = "list", "Ausgewählte Tasks"

    STAGE_TYPE_CHOICES = [
        ('dev', 'Development'),
        ('staging', 'Staging'),
        ('production', 'Production'),
        ('custom', 'Benutzerdefiniert'),
    ]
    ROLE_CHOICES = [('TEST', 'Test'), ('PROD', 'Produktion')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, related_name='stages', null=True, blank=True, on_delete=models.CASCADE)
    application = models.ForeignKey(
        'projects.Application',
        related_name='stages',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        verbose_name="Anwendung",
    )
    name = models.CharField(max_length=100, verbose_name="Stage-Name", help_text="z. B. 'local-pc', 'raspberry-pi', 'cloud'")
    stage_type = models.CharField(max_length=20, choices=STAGE_TYPE_CHOICES, default='dev')
    role = models.CharField(max_length=8, choices=ROLE_CHOICES, default='TEST', db_index=True)
    dummy_mode = models.CharField(max_length=4, choices=DummyMode.choices, default=DummyMode.OFF, db_default="off")
    dummy_task_numbers = models.JSONField(
        default=list, db_default=[], blank=True, help_text="TW-Nummern für den Klick-Dummy-Modus list.",
    )
    deployed_image = models.CharField(max_length=255, blank=True, default='', verbose_name="Ausgerolltes Image")
    target_url = models.URLField(blank=True, default="", verbose_name="Ziel-URL", help_text="URL der laufenden Anwendung in dieser Stage")
    docker_image = models.CharField(max_length=255, blank=True, default="", verbose_name="Docker Image", help_text="z. B. registry.example.org/org/app-backend:latest")
    portainer_webhook_url = models.URLField(blank=True, default="", verbose_name="Portainer Webhook URL")
    current_release_version = models.CharField(
        max_length=50,
        blank=True,
        default="",
        verbose_name="Aktuelle Release-Version",
        help_text="Zuletzt auf dieser Stage ausgerollte Release-Version (z. B. v1.4.0)."
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    is_current = models.BooleanField(default=False, verbose_name="Aktuelle Stage", help_text="Markiert die Stage, auf der die App aktuell läuft")
    order = models.PositiveSmallIntegerField(default=0, help_text="Reihenfolge der Stages (0 = erste/niedrigste)")

    # Deploy-Art (TW-177): 'docker' = bisheriger Image-Weg, 'apex' = Oracle-APEX-App per SQLcl auf dem Worker,
    # 'container' (TW-205) = Anwendungsimage per Digest über SSH unter Docker oder Rootless Podman.
    DEPLOY_KIND_CHOICES = [('docker', 'Docker-Image'), ('apex', 'Oracle APEX'), ('container', 'Container (Docker/Podman)')]
    deploy_kind = models.CharField(max_length=10, choices=DEPLOY_KIND_CHOICES, default='docker', verbose_name="Deploy-Art")
    apex_tns_alias = models.CharField(max_length=100, blank=True, default='', verbose_name="TNS-Alias", help_text="z. B. apextest_low")
    apex_db_user = models.CharField(max_length=128, blank=True, default='', verbose_name="DB-Benutzer")
    apex_workspace = models.CharField(max_length=128, blank=True, default='', verbose_name="APEX-Workspace")
    apex_app_id = models.PositiveIntegerField(null=True, blank=True, verbose_name="APEX-App-ID")
    apex_parsing_schema = models.CharField(max_length=128, blank=True, default='', verbose_name="Parsing-Schema")
    apex_source_dir = models.CharField(max_length=255, blank=True, default='apex', verbose_name="APEXlang-Ordner im Repo")
    # Zugangsdaten nur verschlüsselt (apps.projects.secret_box); nie im API-Output.
    apex_password_enc = models.TextField(blank=True, default='', editable=False)
    apex_wallet_enc = models.TextField(blank=True, default='', editable=False)
    apex_wallet_password_enc = models.TextField(blank=True, default='', editable=False)
    apex_wallet_filename = models.CharField(max_length=255, blank=True, default='')
    apex_wallet_aliases = models.JSONField(blank=True, default=list)
    apex_credentials_updated_at = models.DateTimeField(null=True, blank=True)
    # TW-200: Testbenutzer der App für den Smoke-Test nach dem Einspielen (Passwort nur verschlüsselt)
    apex_test_user = models.CharField(max_length=128, blank=True, default='')
    apex_test_password_enc = models.TextField(blank=True, default='', editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'name']
        unique_together = [('project', 'name')]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(dummy_mode="off") | ~(models.Q(role="PROD") | models.Q(stage_type="production")),
                name="projects_stage_prod_dummy_off",
            ),
        ]
        verbose_name = "Projekt-Stage"
        verbose_name_plural = "Projekt-Stages"

    @property
    def owner_name(self) -> str:
        if self.project_id and self.project:
            return self.project.name
        if self.application_id and self.application:
            return self.application.name
        return "Anwendung"

    def __str__(self):
        return f"{self.owner_name} → {self.name} ({self.stage_type})"

    def __init__(self, *args, **kwargs):
        self._explicit_role = "role" in kwargs and kwargs["role"] is not None
        super().__init__(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.dummy_mode != self.DummyMode.OFF and (self.role == "PROD" or self.stage_type == "production"):
            raise ValidationError({"dummy_mode": "Für Produktions-Stages ist nur Klick-Dummy-Modus off erlaubt."})

    def save(self, *args, **kwargs):
        if (
            self._state.adding
            and not getattr(self, "_explicit_role", False)
            and self.stage_type == "production"
            and self.role == "TEST"
        ):
            self.role = "PROD"
        if self.apex_app_id == 0:
            self.apex_app_id = None
        super().save(*args, **kwargs)

    @property
    def is_apex(self) -> bool:
        return self.deploy_kind == "apex"


class ProjectRelease(models.Model):
    """Ein PO-Releasepaket, das mehrere Tasks für gemeinsame Stage-Deployments und User-Infos bündelt."""

    STATUS_CHOICES = [
        ('PLANNED', 'Geplant'),
        ('READY', 'Bereit für Release'),
        ('DEPLOYED_TEST', 'Auf Test deployed'),
        ('DEPLOYED_PROD', 'Auf Prod deployed'),
    ]

    KIND_CHOICES = [
        ('FEATURE', 'Feature-Release'),
        ('PATCH', 'Patch-Release'),
        ('HOTFIX', 'Hotfix'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, related_name='releases', null=True, blank=True, on_delete=models.PROTECT)
    application = models.ForeignKey(
        'projects.Application',
        related_name='releases',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        verbose_name="Anwendung",
    )
    release_kind = models.CharField(
        max_length=16,
        choices=KIND_CHOICES,
        default='FEATURE',
        db_index=True,
        verbose_name="Release-Art",
    )
    version = models.CharField(max_length=50, verbose_name="Release-Version", help_text="z. B. v1.4.0 oder 2026-KW47")
    # Früherer Entwurfsname (DRAFT-13), damit alte Kurzlinks nach der Versionsvergabe weiter funktionieren
    draft_version = models.CharField(max_length=50, blank=True, default="", db_default="", verbose_name="Früherer Entwurfsname")
    title = models.CharField(max_length=200, verbose_name="Release-Titel")
    order = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Reihenfolge",
        help_text="Optionale feste Release-Reihenfolge (kleinere Zahl = früheres Release).",
    )
    target_date = models.DateField(null=True, blank=True, verbose_name="Geplantes Zieldatum")
    goal = models.CharField(max_length=500, blank=True, default="", verbose_name="Release-Ziel")
    target_date_kind = models.CharField(max_length=8, choices=[('FIXED', 'Fix'), ('SOFT', 'Unverbindlich')], default='FIXED')
    constraints = models.TextField(blank=True, default="", verbose_name="Einschränkungen")
    # Ordner, App-Grenzen, Wiederverwenden statt Kopieren – geht in den Prompt der Tasks dieses Releases,
    # die aus keinem Konzept mit eigener Ziel-Struktur stammen
    target_structure = models.TextField(blank=True, default="", verbose_name="Ziel-Struktur")
    # Prozessdiagramm des Releases als Mermaid-Text (TW-111). Leer = automatisch aus Tasks und Abhängigkeiten.
    process_diagram = models.TextField(blank=True, default="", verbose_name="Prozessdiagramm")
    # Vorschlag der KI für das Prozessdiagramm: Verweis auf den KI-Lauf, später Ergebnis oder Fehler.
    # Ins Diagramm kommt er erst, wenn ihn jemand übernimmt.
    diagram_suggestion = models.JSONField(default=dict, blank=True, verbose_name="KI-Vorschlag Prozessdiagramm")
    target_branch = models.CharField(max_length=255, blank=True, default="main")
    base_release = models.ForeignKey('self', null=True, blank=True, related_name='derived_releases', on_delete=models.SET_NULL)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PLANNED', db_index=True)
    release_notes_user = models.TextField(
        blank=True,
        default="",
        verbose_name="Enduser-Änderungsbericht",
        help_text="Leicht lesbarer Änderungsbericht für Fachabteilung und Anwender."
    )
    # TW-418: wer den Bericht zuletzt wann geändert hat (von Hand oder per KI-Erzeugung)
    release_notes_updated_by = models.CharField(max_length=150, blank=True, default="", verbose_name="Bericht geändert von")
    release_notes_updated_at = models.DateTimeField(null=True, blank=True, verbose_name="Bericht geändert am")
    # TW-418: Prozessdiagramm (Mermaid), wie es beim Prod-Promote galt, oder nachträglich per KI erzeugt
    history_diagram = models.TextField(blank=True, default="", verbose_name="Prozessdiagramm zum Release")
    history_captured_at = models.DateTimeField(null=True, blank=True, verbose_name="Artefakte beim Promote gesichert")
    # TW-418: nachträgliche KI-Erzeugung von Bericht und Diagramm (Verweis auf den KI-Lauf, später Ergebnis oder Fehler)
    history_generation = models.JSONField(default=dict, blank=True, verbose_name="KI-Erzeugung Release-Artefakte")
    git_tag = models.CharField(max_length=100, blank=True, default="", verbose_name="Git-Tag")
    unnumbered_promote_by = models.CharField(
        max_length=150, blank=True, default="", db_default="", verbose_name="Promote ohne Versionsnummer bestätigt von")
    forgejo_milestone_id = models.PositiveIntegerField(null=True, blank=True, verbose_name="Forgejo Milestone-ID")
    deployed_test_at = models.DateTimeField(null=True, blank=True)
    deployed_prod_at = models.DateTimeField(null=True, blank=True)
    # Commit, der mit diesem Release auf Prod läuft: Davon zweigt ein Hotfix ab (TW-125).
    # Wird beim Prod-Promote mitgeschrieben; bei älteren Releases einmal von Hand nachtragen.
    prod_commit_sha = models.CharField(max_length=64, blank=True, default="", verbose_name="Prod-Commit")
    # Rückführung eines Hotfix nach main (TW-127): {state: OPEN|MERGED|ERROR, number, url, conflict, message, checked_at}
    backmerge = models.JSONField(default=dict, blank=True, verbose_name="Rückführung nach main")
    # TW-176: letzter Rücksprung auf dieses Release (Zeitpunkt, vorher laufender Commit, wer, Image-Tag)
    rollback = models.JSONField(default=dict, blank=True, verbose_name="Rücksprung auf dieses Release")
    # TW-479: Öffentliche Roadmap. Erscheint nur mit freigegebenem Text und nur bei Anwendungen mit Freigabe.
    is_public = models.BooleanField(default=False, verbose_name="Öffentlich")
    public_title = models.CharField(max_length=200, blank=True, default="", verbose_name="Öffentlicher Titel")
    public_summary = models.TextField(blank=True, default="", verbose_name="Öffentliche Kurzbeschreibung")
    # Vorschlag der KI für Titel und Kurztext: Verweis auf den KI-Lauf, später Ergebnis oder Fehler
    public_suggestion = models.JSONField(default=dict, blank=True, verbose_name="KI-Vorschlag öffentlicher Text")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        unique_together = [('project', 'version')]
        constraints = [
            models.UniqueConstraint(
                fields=['application', 'version'],
                condition=models.Q(application__isnull=False),
                name='unique_application_release_version',
            ),
        ]
        verbose_name = "Projekt-Release"
        verbose_name_plural = "Projekt-Releases"

    @property
    def owner_name(self) -> str:
        if self.project_id and self.project:
            return self.project.name
        if self.application_id and self.application:
            return self.application.name
        return "Anwendung"

    def __str__(self):
        return f"{self.owner_name} {self.version} ({self.get_status_display()})"


class ReleaseStageDeployment(models.Model):
    class Status(models.TextChoices):
        UNVERIFIED = "UNVERIFIED", "Unbestätigt"
        PENDING = "PENDING", "Ausstehend"
        CONFIRMED = "CONFIRMED", "Bestätigt"

    release = models.ForeignKey(ProjectRelease, related_name='stage_deployments', on_delete=models.PROTECT)
    stage = models.ForeignKey(ProjectStage, related_name='release_deployments', on_delete=models.PROTECT)
    stage_role = models.CharField(max_length=8, blank=True, default='')
    source_image_refs = models.JSONField(default=dict, blank=True)
    image_refs = models.JSONField(default=dict, blank=True)
    deploy_url = models.TextField(blank=True, default='')
    mark_tasks_done = models.BooleanField(default=False)
    close_tasks = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.UNVERIFIED)
    deployed_image = models.CharField(max_length=255, blank=True, default='')
    deployed_at = models.DateTimeField(default=timezone.now)
    # TW-409: Task-IDs, die im ausgerollten Stand belegt enthalten sind (None = Altdaten vor TW-409)
    covered_task_ids = models.JSONField(default=None, null=True, blank=True)
    worker_update = models.JSONField(default=dict, db_default={}, blank=True)

    class Meta:
        ordering = ['-deployed_at']


from .models_applications import (  # noqa: E402,F401
    Application,
    ApplicationDependency,
    DesignGuide,
    ImplementationTemplate,
    ProjectApplication,
)
from .models_planning import ReleasePlanningSession  # noqa: E402,F401
from .models_sbom import SbomSnapshot  # noqa: E402,F401
from .models_apex import ApexJob, ApexPreview  # noqa: E402,F401
from .models_container import ContainerJob, ContainerStageConfig, MigrationLock  # noqa: E402,F401
