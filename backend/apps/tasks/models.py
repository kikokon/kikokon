import uuid
from django.db import models


def release_set_null(collector, field, sub_objs, using):
    """TW-336: Wird ein Release gelöscht, verlieren die Tasks Zuordnung und Release-Position."""
    models.SET_NULL(collector, field, sub_objs, using)
    collector.add_field_update(field.model._meta.get_field("release_position"), None, sub_objs)


class Task(models.Model):
    class UiPhase(models.TextChoices):
        NONE = "", "Keine Klick-Dummy-Phase"
        DUMMY = "DUMMY", "Klick-Dummy"
        UMSETZUNG = "UMSETZUNG", "Umsetzung"

    STATUS_CHOICES = [
        ('TODO', 'To Do'),
        ('REFINEMENT', 'Spezifikation / Schärfung'),
        ('IN_PROGRESS', 'In Bearbeitung'),
        ('REVIEW', 'Review / Prüfung'),
        ('APPROVED', 'Freigegeben (Rollout)'),
        ('BLOCKED', 'Blockiert'),
        ('DONE', 'Erledigt'),
        ('CLOSED', 'Geschlossen (in main)'),
        ('WONT_DO', 'Verworfen / Won\'t Do'),
    ]

    PRIORITY_CHOICES = [
        ('LOW', 'Niedrig'),
        ('MEDIUM', 'Mittel'),
        ('HIGH', 'Hoch'),
        ('CRITICAL', 'Kritisch'),
    ]

    CATEGORY_CHOICES = [
        # Enterprise Software & E-Government Categories
        ('FEATURE_FULLSTACK', 'Feature (Frontend & Backend)'),
        ('BUGFIX', 'Bugfix / Fehlerbehebung'),
        ('BACKEND_SERVICE', 'Backend Service & API'),
        ('FRONTEND_UI', 'Web UI & Frontend'),
        ('KUBERNETES_DEVOPS', 'OpenShift / K8s & CI/CD'),
        ('DATABASE_MIGRATION', 'Datenbank & Schnittstellen (GIS/SAP)'),
        ('SECURITY_COMPLIANCE', 'Sicherheit & DSGVO'),
        # SmartLab & IoT Fallback Categories
        ('HOME_ASSISTANT', 'Home Assistant'),
        ('ESPHOME', 'ESPHome'),
        ('NODE_RED', 'Node-RED'),
        ('HARDWARE', 'Hardware & Sensoren'),
        ('GENERAL', 'Allgemein'),
    ]

    SKILL_CHOICES = [
        ('none', 'Standard / Kein spezifischer Skill'),
        ('grill-me', 'Superpowers: Grill Me (Anforderungen schärfen)'),
        ('test-driven-development', 'Superpowers: Test-Driven Development (TDD)'),
        ('systematic-debugging', 'Superpowers: Systematisches Debugging'),
        ('verification-audit', 'Superpowers: Verifikation & Sicherheits-Audit'),
        ('brainstorming-design', 'Superpowers: Architektur & Brainstorming'),
        ('refactoring-clean-code', 'Superpowers: Refactoring & Clean Code'),
    ]

    KIND_CHOICES = [
        ('UMSETZUNG', 'Umsetzung'),
        ('PRUEFUNG', 'Prüfaufgabe (nur lesen, Ergebnis als Bericht)'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task_kind = models.CharField(
        max_length=20,
        choices=KIND_CHOICES,
        default='UMSETZUNG',
        db_index=True,
        verbose_name="Art",
        help_text="Prüfaufgaben laufen lesend ohne Worktree und lassen sich ohne Pull-Request abschließen.",
    )
    task_number = models.PositiveIntegerField(
        null=True,
        blank=True,
        unique=True,
        db_index=True,
        verbose_name="Task-Nummer",
    )
    title = models.CharField(max_length=255, verbose_name="Titel")
    description = models.TextField(blank=True, default="", verbose_name="Beschreibung")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='TODO', db_index=True)
    ui_phase = models.CharField(max_length=9, choices=UiPhase.choices, default=UiPhase.NONE, db_default="", blank=True)
    dummy_state = models.JSONField(
        default=dict,
        db_default={},
        blank=True,
        help_text="Klick-Dummy-Metadaten: archived_pr, dummy_release_id, switch_task_number, round, approved_by, approved_at.",
    )

    dummy_round_started_at = models.DateTimeField(null=True, blank=True)

    @property
    def archived_dummy_prs(self):
        entries = self.dummy_state.get("archived_prs")
        history = [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []
        legacy = self.dummy_state.get("archived_pr")
        if isinstance(legacy, dict) and legacy.get("number"):
            return [legacy, *history]
        return history

    def has_archived_dummy_pr(self, number):
        return bool(number) and any(pr.get("number") == number for pr in self.archived_dummy_prs)

    def initialized_dummy_state(self):
        state = self.dummy_state.copy()
        if type(state.get("round")) is not int or state["round"] < 1:
            state["round"] = 1
        state.setdefault("switch_task_number", self.task_number)
        return state

    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default='MEDIUM', db_index=True)
    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='HOME_ASSISTANT', db_index=True)
    required_skill = models.CharField(
        max_length=40,
        choices=SKILL_CHOICES,
        default='none',
        db_index=True,
        verbose_name="Erforderlicher KI-Skill",
        help_text="Steuert das minimale, token-optimierte Skillset für Claude und Ollama."
    )
    device_target = models.CharField(
        max_length=150, 
        blank=True, 
        default="", 
        verbose_name="Zielgerät",
        help_text="z. B. esp32-flur-multi, shelly-kueche, node-red-bridge"
    )
    tags = models.JSONField(default=list, blank=True)
    is_for_developer = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name="Für Entwickler reserviert (Developer Fun Factor)",
        help_text="Human-Challenge: Diese Aufgabe bleibt für menschliche Entwickler reserviert und wird nicht von der KI übernommen."
    )
    is_paused = models.BooleanField(
        default=False,
        verbose_name="Task pausiert / Not-Aus",
        help_text="Not-Aus auf Taskebene: Friert die automatische KI-Bearbeitung dieses Tasks ein."
    )
    story_points = models.PositiveSmallIntegerField(
        default=1,
        verbose_name="Story Points / Aufwand",
        help_text="Geschätzter Aufwand (z. B. Fibonacci: 1, 2, 3, 5, 8, 13) für Burndown- und Velocity-Berechnungen."
    )
    completed_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Erledigt am",
        help_text="Zeitstempel für historische Burndown- und Trend-Analysen."
    )
    project = models.ForeignKey(
        'projects.Project',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='tasks',
        verbose_name="Projekt",
        help_text="Optionale Zuordnung zu einem Projekt"
    )
    application = models.ForeignKey(
        'projects.Application',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='tasks',
        verbose_name="Anwendung",
        help_text="Optionale Zuordnung zu einer Anwendung – deren Repo hat bei der KI-Umsetzung Vorrang (Reparatur ohne Projekt)",
    )
    thread = models.ForeignKey(
        'projects.ProjectThread',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='tasks',
        verbose_name="Feature-Thread",
        help_text="Thematischer Stream / Epic, zu dem dieser Task gehört"
    )
    target_stage = models.ForeignKey(
        'projects.ProjectStage',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='tasks',
        verbose_name="Ziel-Stage",
        help_text="Für welche Stage ist dieser Task relevant?"
    )
    release = models.ForeignKey(
        'projects.ProjectRelease',
        null=True,
        blank=True,
        on_delete=release_set_null,
        related_name='tasks',
        verbose_name="Release-Paket",
        help_text="Optionales Release, in dem dieser Task gemeinsam ausgerollt wird"
    )
    forgejo_issue_number = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Forgejo Issue-Nummer"
    )
    forgejo_issue_url = models.URLField(
        blank=True,
        default="",
        verbose_name="Forgejo Issue-URL"
    )
    forgejo_pr_url = models.URLField(
        blank=True,
        default="",
        verbose_name="Forgejo PR-URL"
    )
    forgejo_pr_number = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Forgejo PR-Nummer",
    )
    forgejo_pr_merged = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name="Forgejo PR gemergt",
        help_text="Von Entwicklung gemergt; wartet auf PO-Release- & Stage-Freigabe."
    )
    forgejo_pr_approval = models.JSONField(default=dict, blank=True)
    sync_ci_required = models.BooleanField(default=False, db_default=False, help_text="Nach Abgleich ist grüne PR-CI erforderlich.")
    touch_surface = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Berührungsfläche",
        help_text="Voraussichtlich geänderte Dateien/Methoden (KI-Analyse) inkl. Analyse-Status.",
    )
    overlap_decision = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Entscheidung bei Überschneidung",
        help_text="Protokoll, wie der PO mit Überschneidungen zu anderen Tasks umgegangen ist.",
    )
    refined_at_commit = models.CharField(
        max_length=64,
        blank=True,
        default="",
        verbose_name="Geschärft auf Commit",
        help_text="origin/main-SHA zum Zeitpunkt des Schärfens bzw. Speicherns der Beschreibung.",
    )
    position = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Reihenfolge im Thread",
        help_text="Leer = keine feste Reihenfolge.",
    )
    release_position = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Reihenfolge im Release",
        help_text="Unabhängig von Thread-Position und Planschritt. Leer = nach Planschritt, Thread, Erstellung.",
    )
    plan_key = models.CharField(
        max_length=30,
        blank=True,
        default="",
        verbose_name="Plan-Schlüssel",
        help_text="Schlüssel aus dem Konzept-Umsetzungsplan (z. B. A1).",
    )
    plan_step = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Schritt im Umsetzungsplan",
        help_text="Reihenfolge über alle Tasks eines Konzepts (Abhängigkeiten zuerst). Leer = nicht aus einem Konzept.",
    )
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
        verbose_name = "Task"
        verbose_name_plural = "Tasks"

    @property
    def task_key(self) -> str:
        return f"TW-{self.task_number}" if self.task_number else ""

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        # Status beim Laden merken: save() erkennt daran den Wechsel nach „erledigt“
        instance._loaded_status = instance.__dict__.get('status')
        # TW-336: Release beim Laden merken, damit save() einen Wechsel erkennt
        instance._loaded_release_id = instance.__dict__.get('release_id')
        return instance

    def refresh_from_db(self, *args, **kwargs):
        super().refresh_from_db(*args, **kwargs)
        if 'status' in self.__dict__:
            self._loaded_status = self.__dict__.get('status')
        self._loaded_release_id = self.__dict__.get('release_id')

    def _sync_release_position(self, update_fields):
        """TW-336: Neue Zuordnung ans Release-Ende, Entfernen setzt die Position zurück."""
        if update_fields is not None and not {"release", "release_id"}.intersection(update_fields):
            return update_fields
        before = getattr(self, '_loaded_release_id', None)
        if self.release_id is None:
            self.release_position = None
        elif self.release_position is None if self._state.adding else self.release_id != before:
            from apps.tasks.plan_order import next_release_position

            self.release_position = next_release_position(self.release_id, exclude_ids=[self.pk])
        if update_fields is not None:
            update_fields = {*update_fields, "release_position"}
        return update_fields

    def save(self, *args, **kwargs):
        adding = self._state.adding
        if self.task_number is None:
            max_num = Task.objects.aggregate(m=models.Max('task_number'))['m'] or 0
            self.task_number = max_num + 1
        update_fields = kwargs.get("update_fields")
        if self.ui_phase == self.UiPhase.DUMMY and (
            update_fields is None or {"ui_phase", "dummy_state"}.intersection(update_fields)
        ):
            self.dummy_state = self.initialized_dummy_state()
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "dummy_state"}
        update_fields = self._sync_release_position(kwargs.get("update_fields"))
        if update_fields is not None:
            kwargs["update_fields"] = update_fields
        super().save(*args, **kwargs)
        self._loaded_release_id = self.release_id
        self._handle_status_change(kwargs.get('update_fields'), adding=adding)

    def _handle_status_change(self, update_fields, *, adding: bool) -> None:
        if update_fields is not None and 'status' not in update_fields:
            return  # der Status wurde nicht gespeichert
        previous = getattr(self, '_loaded_status', None)
        self._loaded_status = self.status
        self._close_forgejo_issue_when_finished(previous)
        if not adding and previous != self.status:
            self._finish_halted_automation_runs_when_finished()

    def _close_forgejo_issue_when_finished(self, previous) -> None:
        """Wechselt der Task nach „erledigt“, schließt KIKokon sein Forgejo-Issue (im Hintergrund, nie blockierend)."""
        if not self.forgejo_issue_number:
            return
        try:
            from apps.tasks.services_forgejo import ISSUE_CLOSING_STATUSES, close_task_issue_after_commit

            if self.status in ISSUE_CLOSING_STATUSES and previous not in ISSUE_CLOSING_STATUSES:
                close_task_issue_after_commit(self.pk)
        except Exception:  # der Abgleich mit Forgejo darf das Speichern nie stören
            pass

    def _finish_halted_automation_runs_when_finished(self) -> None:
        """TW-596: Wechselt ein Task nach DONE/CLOSED/WONT_DO, enden seine angehaltenen Task-Automatikläufe."""
        try:
            from apps.tasks.plan_order import FINISHED_STATUSES

            if self.status not in FINISHED_STATUSES:
                return
            from apps.ai_assistant.automation import finish_halted_runs_for_tasks

            finish_halted_runs_for_tasks([self.pk])
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "[%s] Angehaltene Automatikläufe konnten beim Abschließen nicht beendet werden", self.pk
            )

    def __str__(self):
        prefix = f"{self.task_key} " if self.task_number else ""
        return f"{prefix}[{self.category}] {self.title} ({self.get_status_display()})"


class CodeSnippet(models.Model):
    SNIPPET_TYPES = [
        # Enterprise Software Types
        ('BACKEND_CODE', 'Backend Code (Python / Go / Java)'),
        ('FRONTEND_CODE', 'Frontend Code (TypeScript / React)'),
        ('OPENAPI_SPEC', 'OpenAPI / REST Spezifikation'),
        ('K8S_MANIFEST', 'OpenShift / K8s Manifest (YAML)'),
        ('SQL_MIGRATION', 'SQL Migration / DB Skript'),
        # SmartLab & Generic Types
        ('HA_AUTOMATION', 'Home Assistant Automation'),
        ('HA_SCRIPT', 'Home Assistant Script'),
        ('ESPHOME_YAML', 'ESPHome Node Config'),
        ('MICROPYTHON', 'MicroPython Script'),
        ('NODE_RED_FLOW', 'Node-RED Flow JSON'),
        ('GENERIC_YAML', 'Generisches YAML / Konfiguration'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(Task, related_name='snippets', on_delete=models.CASCADE)
    snippet_type = models.CharField(max_length=30, choices=SNIPPET_TYPES, default='HA_AUTOMATION')
    title = models.CharField(max_length=200, verbose_name="Snippet-Titel")
    code_content = models.TextField(verbose_name="Code / YAML Inhalt")
    is_valid_yaml = models.BooleanField(default=True, verbose_name="Valides YAML")
    validation_errors = models.JSONField(default=list, blank=True, verbose_name="Validierungsfehler")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at']
        verbose_name = "Code Snippet"
        verbose_name_plural = "Code Snippets"

    def __str__(self):
        return f"{self.title} ({self.snippet_type}) - {'OK' if self.is_valid_yaml else 'ERR'}"


class TaskLink(models.Model):
    """Gerichtete Beziehung zwischen zwei Tasks (z. B. blockiert, hängt zusammen mit, dupliziert)."""

    LINK_TYPES = [
        ('BLOCKS', 'Blockiert'),
        ('RELATES_TO', 'Hängt zusammen mit'),
        ('DUPLICATES', 'Dupliziert'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source_task = models.ForeignKey(Task, related_name='outgoing_links', on_delete=models.CASCADE)
    target_task = models.ForeignKey(Task, related_name='incoming_links', on_delete=models.CASCADE)
    link_type = models.CharField(max_length=20, choices=LINK_TYPES, default='RELATES_TO')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']
        unique_together = ('source_task', 'target_task', 'link_type')
        verbose_name = "Task-Beziehung"
        verbose_name_plural = "Task-Beziehungen"

    def __str__(self):
        return f"{self.source_task_id} -[{self.link_type}]-> {self.target_task_id}"


class TaskAttachment(models.Model):
    """Bild-/Datei-Anhang für Tasks und Service-Desk-Tickets (gespeichert unter DATA_DIR/attachments)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(Task, related_name='attachments', null=True, blank=True, on_delete=models.CASCADE)
    thread = models.ForeignKey(
        'projects.ProjectThread',
        related_name='attachments',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
    )
    ticket = models.ForeignKey(
        'servicedesk.ServiceDeskTicket',
        related_name='attachments',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
    )
    filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100, default='image/png')
    stored_name = models.CharField(max_length=255)
    size_bytes = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']
        verbose_name = "Anhang"
        verbose_name_plural = "Anhänge"

    def __str__(self):
        return f"{self.filename} ({self.size_bytes} B)"


class BacklogGroomingSession(models.Model):
    """Geführtes Backlog-Grooming je Projekt (TW-165).

    Die KI schlägt Änderungen am offenen Backlog vor (zusammenlegen, verwerfen, schärfen, verknüpfen,
    einem Thread zuordnen). Jeder Vorschlag wird einzeln vom PO übernommen oder abgelehnt; ohne
    Bestätigung ändert sich nichts.
    """

    STATUS_CHOICES = [
        ('OPEN', 'Offen'),
        ('CLOSED', 'Abgeschlossen'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey('projects.Project', related_name='grooming_sessions', on_delete=models.CASCADE)
    # Optional nur die Tasks einer Ziel-Anwendung
    application = models.ForeignKey(
        'projects.Application', related_name='grooming_sessions', null=True, blank=True, on_delete=models.SET_NULL
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='OPEN', db_index=True)
    # Die betrachteten Tasks zum Zeitpunkt des Anlegens (IDs als Text)
    task_ids = models.JSONField(default=list, blank=True)
    # Verlauf: [{role: USER|ASSISTANT|SYSTEM, content, author, at}]
    messages = models.JSONField(default=list, blank=True)
    # Vorschläge: [{id, kind, state: OPEN|APPLIED|REJECTED|FAILED, rationale, …, result, decided_by, decided_at}]
    suggestions = models.JSONField(default=list, blank=True)
    # Laufende KI-Runde: {status: RUNNING|DONE|FAILED, started_at, finished_at, error}
    job = models.JSONField(default=dict, blank=True)
    created_by = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.status}] Backlog-Grooming {self.project_id} ({len(self.task_ids or [])} Tasks)"
