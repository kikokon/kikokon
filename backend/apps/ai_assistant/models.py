import uuid
from django.db import models


class PromptLog(models.Model):
    PURPOSE_CHOICES = [
        ('YAML_GEN', 'YAML Generierung'),
        ('CODE_REVIEW', 'Code Review / Optimierung'),
        ('BUG_ANALYSIS', 'Fehleranalyse'),
        ('TASK_BREAKDOWN', 'Task Aufschlüsselung'),
        ('SPRINT_PULSE', 'Sprint & Feedback Analyse'),
        ('CUSTOM', 'Freier Prompt'),
        ('CONCEPT', 'Konzept-Thread (Brainstorming)'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(
        'tasks.Task',
        related_name='prompt_logs',
        null=True,
        blank=True,
        on_delete=models.SET_NULL
    )
    thread = models.ForeignKey(
        'projects.ProjectThread',
        related_name='prompt_logs',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        help_text="Für KI-Aufrufe ohne Task, z. B. Konzept-Gespräche.",
    )
    model_name = models.CharField(max_length=100, default='llama3:latest')
    prompt_purpose = models.CharField(max_length=30, choices=PURPOSE_CHOICES, default='YAML_GEN')
    system_prompt = models.TextField(blank=True, default="")
    user_prompt = models.TextField()
    response_text = models.TextField()
    tokens_used = models.IntegerField(default=0)
    duration_ms = models.IntegerField(default=0)
    triggered_by = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Prompt Log"
        verbose_name_plural = "Prompt Logs"

    def __str__(self):
        task_info = f"Task {self.task_id}" if self.task else "Global"
        return f"[{self.model_name}] {self.prompt_purpose} ({task_info}) - {self.duration_ms}ms"


class AgentExecutionRun(models.Model):
    """
    Detailliertes Ausführungsprotokoll eines KI-Agenten-Auftrags (Execution Run).
    Enthält die chronologische Kette an Teilschritten (Timeline), Entscheidungen,
    validierte Diffs und Sicherheits-Audits.
    """

    STATUS_CHOICES = [
        ('PENDING', 'Wird ausgeführt'),
        ('SUCCESS', 'Erfolgreich abgeschlossen'),
        ('WARNING', 'Mit Warnungen abgeschlossen'),
        ('FAILED', 'Fehlgeschlagen'),
        ('CANCELLED', 'Abgebrochen'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(
        'tasks.Task',
        related_name='execution_runs',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        verbose_name="Zugeordneter Task"
    )
    title = models.CharField(max_length=255, default="KI-Auftragsausführung", verbose_name="Auftragstitel")
    model_name = models.CharField(max_length=100, default='local-llm', verbose_name="Verwendetes Modell")
    model = models.CharField(max_length=100, null=True, blank=True, default=None, verbose_name="Gemeldetes Modell")
    skill_used = models.CharField(max_length=50, default='none', verbose_name="Aktiver Superpowers-Skill")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='SUCCESS', db_index=True)
    summary = models.TextField(blank=True, default="", verbose_name="Zusammenfassung des Agenten")
    
    # Chronologische Einzelschritte:
    # [{ step_index: 1, type: "CONTEXT_LOAD", title: "...", detail: "...", timestamp: "..." }, ...]
    steps = models.JSONField(default=list, blank=True, verbose_name="Ausführungsschritte")
    
    input_tokens = models.IntegerField(null=True, blank=True, default=None, verbose_name="Eingabe-Tokens")
    output_tokens = models.IntegerField(null=True, blank=True, default=None, verbose_name="Ausgabe-Tokens")
    cache_read_tokens = models.IntegerField(null=True, blank=True, default=None, verbose_name="Cache-Lese-Tokens")
    cache_write_tokens = models.IntegerField(null=True, blank=True, default=None, verbose_name="Cache-Schreib-Tokens")
    total_tokens = models.IntegerField(null=True, blank=True, default=None, verbose_name="Tokens gesamt")
    duration_ms = models.IntegerField(null=True, blank=True, default=None, verbose_name="Gemeldete Dauer (ms)")
    total_duration_ms = models.IntegerField(default=0, verbose_name="Gesamtdauer (ms)")
    triggered_by = models.CharField(max_length=150, blank=True, default="", verbose_name="Ausgelöst von")
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="Start nach Warteschlange")
    # Wo der Lauf gerade steht, solange status = PENDING ist ("" bei abgeschlossenen und alten Läufen)
    PHASE_CHOICES = [
        ('', '–'),
        ('WARTET', 'Wartet in der Warteschlange'),
        ('LAEUFT', 'Läuft'),
        ('WARTET_AUF_ANTWORT', 'Wartet auf Antwort'),
    ]
    phase = models.CharField(max_length=20, choices=PHASE_CHOICES, blank=True, default="", verbose_name="Phase")
    # Klick-Dummy-Phase des Tasks zum Zeitpunkt dieses Laufs ("", "DUMMY", "UMSETZUNG"); None = bei save() vom Task übernehmen
    ui_phase = models.CharField(max_length=9, blank=True, null=True, default=None, verbose_name="UI-Phase des Tasks")
    # Ergebnis getrennt vom Status: Ausgang der CLI, Exit-Code und ob im Worktree etwas geändert ist
    cli_outcome = models.CharField(max_length=24, blank=True, default="", verbose_name="Ausgang der CLI")
    cli_exit_code = models.IntegerField(null=True, blank=True, verbose_name="Exit-Code der CLI")
    worktree_has_changes = models.BooleanField(null=True, blank=True, verbose_name="Änderungen im Worktree")
    # TW-513: Kommentare des Tasks gingen als Prompt-Kontext mit (None: Lauf von vor TW-513, unbekannt)
    include_comments = models.BooleanField(null=True, blank=True, default=False, verbose_name="Kommentare mitgegeben")
    changed_files_count = models.IntegerField(null=True, blank=True, verbose_name="Geänderte Dateien")
    test_evidence = models.CharField(max_length=300, blank=True, default="", verbose_name="Testnachweis")
    # Job auf dem Worker; damit nimmt das Backend einen Lauf nach einem Neustart wieder auf
    worker_job_id = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="Worker-Job")
    worker = models.ForeignKey(
        "ai_assistant.Worker", related_name="execution_runs", null=True, blank=True, on_delete=models.SET_NULL
    )
    worktree_path = models.CharField(max_length=500, null=True, blank=True)
    resume_context = models.JSONField(default=dict, blank=True, verbose_name="Angaben zur Wiederaufnahme")
    poll_heartbeat_at = models.DateTimeField(null=True, blank=True, verbose_name="Letzte Abfrage des Workers")
    # TW-507: Zwischenfälle (Abschnitt „Zwischenfälle“ im Ergebnis und Treffer des Schutzgeländers), gekürzt/maskiert
    incidents = models.JSONField(default=list, blank=True, verbose_name="Zwischenfälle")
    incidents_acknowledged_at = models.DateTimeField(null=True, blank=True, verbose_name="Zwischenfälle bestätigt am")
    incidents_acknowledged_by = models.CharField(max_length=150, blank=True, default="", verbose_name="Zwischenfälle bestätigt von")
    # TW-828: Auftrag und ausgewertetes Ergebnis eines Audits (None: kein Audit)
    audit = models.JSONField(null=True, blank=True, default=None, verbose_name="Audit")
    cancelled_at = models.DateTimeField(null=True, blank=True, verbose_name="Abgebrochen am")
    cancelled_by = models.CharField(max_length=150, blank=True, default="", verbose_name="Abgebrochen von")
    incident_followup_task = models.ForeignKey(
        'tasks.Task', related_name='+', null=True, blank=True, on_delete=models.SET_NULL,
        verbose_name="Folgetask zum Zwischenfall",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=["status", "started_at"], name="agent_run_status_started_idx")]
        verbose_name = "Agent Execution Run"
        verbose_name_plural = "Agent Execution Runs"

    @property
    def running_worker_name(self):
        if self.status == "PENDING" and self.worker_id and self.phase != "WARTET":
            return self.worker.name
        return ""

    def save(self, *args, **kwargs):
        if self.ui_phase is None:
            if self.task_id:
                from apps.tasks.models import Task

                ui_phase = (
                    self.task.ui_phase
                    if "task" in self.__dict__ and self.task is not None
                    else Task.objects.filter(pk=self.task_id).values_list("ui_phase", flat=True).first()
                )
                self.ui_phase = ui_phase or ""
            else:
                self.ui_phase = ""
        super().save(*args, **kwargs)

    def __str__(self):
        return f"[{self.status}] {self.title} ({self.model_name}) - {len(self.steps)} Schritte"


class AutomationRun(models.Model):
    """Automatiklauf für einen Task: serverseitige Pipeline mit gespeichertem Zustand.

    Release prüfen → Überschneidung → „In Bearbeitung“ → Umsetzung → Ergebnis prüfen →
    Freigeben (Push und Pull-Request) → CI abwarten → Halt vor „PR mergen“.
    Der Lauf mergt nie und stößt weder Test-Bereitstellung noch Prod-Promotion an.
    """

    STATE_CHOICES = [
        ('ACTIVE', 'Läuft'),
        ('HALTED', 'Hält an'),
        ('DONE', 'Abgeschlossen'),
        ('CANCELLED', 'Abgebrochen'),
    ]
    STEP_CHOICES = [
        ('RELEASE_CHECK', 'Release prüfen'),
        ('OVERLAP', 'Überschneidung prüfen'),
        ('START', 'In Bearbeitung setzen'),
        ('IMPLEMENT', 'Umsetzung'),
        ('EVALUATE', 'Ergebnis prüfen'),
        ('SYNC', 'Mit dem Zielbranch abgleichen'),
        ('PUBLISH', 'Freigeben (Push und Pull-Request)'),
        ('CI_WAIT', 'CI abwarten'),
        ('MERGE', 'PR mergen (Entscheidung des PO)'),
    ]
    OPEN_STATES = ('ACTIVE', 'HALTED')

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey('tasks.Task', related_name='automation_runs', on_delete=models.CASCADE)
    state = models.CharField(max_length=12, choices=STATE_CHOICES, default='ACTIVE', db_index=True)
    step = models.CharField(max_length=20, choices=STEP_CHOICES, default='RELEASE_CHECK')
    # KI-Lauf, auf den der Automatiklauf gerade wartet oder den er zuletzt bewertet hat
    execution_run = models.ForeignKey(
        AgentExecutionRun, related_name='automation_runs', null=True, blank=True, on_delete=models.SET_NULL
    )
    # Worker-Profil für die Umsetzung ("" = Route „Umsetzung“ aus den Einstellungen)
    profile_id = models.CharField(max_length=64, blank=True, default="")
    # Nur dieses Profil: gilt dann auch für die Überschneidungsanalyse, kein Ausweichen bei Kontingentpause
    only_profile = models.BooleanField(default=False)
    instruction = models.TextField(blank=True, default="")
    worktree_path = models.CharField(max_length=500, blank=True, default="")
    branch = models.CharField(max_length=200, blank=True, default="")
    base_branch = models.CharField(max_length=200, blank=True, default="")
    halt_code = models.CharField(max_length=32, blank=True, default="")
    halt_reason = models.TextField(blank=True, default="")
    halt_actions = models.JSONField(default=list, blank=True)
    # Merkzettel der Pipeline (IDs gestarteter Läufe, bestätigte Ausnahmen, Wartebeginn)
    context = models.JSONField(default=dict, blank=True)
    history = models.JSONField(default=list, blank=True)
    triggered_by = models.CharField(max_length=150, blank=True, default="")
    # Wer die Pipeline gerade treibt; ohne frisches Lebenszeichen wird der Lauf wieder aufgenommen
    driver_token = models.CharField(max_length=40, blank=True, default="")
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Automatiklauf"
        verbose_name_plural = "Automatikläufe"
        constraints = [
            models.UniqueConstraint(
                fields=['task'],
                condition=models.Q(state__in=('ACTIVE', 'HALTED')),
                name='one_open_automation_run_per_task',
            ),
        ]

    def __str__(self):
        return f"[{self.state}/{self.step}] Automatiklauf {self.task_id}"


class ConceptAutomationRun(models.Model):
    """Automatiklauf für ein Konzept: arbeitet die Tasks des Umsetzungsplans nacheinander ab.

    Für jeden Task startet er einen `AutomationRun` und hält an, sobald dieser anhält – spätestens
    vor „PR mergen“. Nach dem Merge durch den Menschen geht es mit dem nächsten Task weiter.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    thread = models.ForeignKey('projects.ProjectThread', related_name='automation_runs', on_delete=models.CASCADE)
    state = models.CharField(max_length=12, choices=AutomationRun.STATE_CHOICES, default='ACTIVE', db_index=True)
    profile_id = models.CharField(max_length=64, blank=True, default="")
    only_profile = models.BooleanField(default=False)
    current_task = models.ForeignKey(
        'tasks.Task', related_name='+', null=True, blank=True, on_delete=models.SET_NULL
    )
    current_run = models.ForeignKey(
        AutomationRun, related_name='concept_runs', null=True, blank=True, on_delete=models.SET_NULL
    )
    halt_code = models.CharField(max_length=32, blank=True, default="")
    halt_reason = models.TextField(blank=True, default="")
    halt_actions = models.JSONField(default=list, blank=True)
    # Merkzettel: übersprungene Tasks, Ergebnis je Task
    context = models.JSONField(default=dict, blank=True)
    history = models.JSONField(default=list, blank=True)
    triggered_by = models.CharField(max_length=150, blank=True, default="")
    driver_token = models.CharField(max_length=40, blank=True, default="")
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Automatiklauf (Konzept)"
        verbose_name_plural = "Automatikläufe (Konzept)"
        constraints = [
            models.UniqueConstraint(
                fields=['thread'],
                condition=models.Q(state__in=('ACTIVE', 'HALTED')),
                name='one_open_automation_run_per_concept',
            ),
        ]

    def __str__(self):
        return f"[{self.state}] Automatiklauf Konzept {self.thread_id}"


def automation_pause_reason(*, for_update=False):
    from apps.ai_assistant.worker_service import worker_start_block_reason
    from apps.system_settings.models import SystemSettings

    if for_update:
        paused = SystemSettings.get_solo(for_update=True).automation_paused
    else:
        paused = SystemSettings.automation_is_paused()
    if paused:
        return "Neue Automatikläufe sind global pausiert."
    return worker_start_block_reason(for_update=for_update)


def task_control_conflict(task, exclude=None):
    """Steuert schon ein offener Konzept- oder Release-Lauf diesen Task? Liefert dann den Grund.

    Zentrale Prüfung, damit Konzept- und Release-Automatiklauf denselben Task nie unabhängig
    voneinander steuern. `exclude` ist der Lauf, der gerade selbst prüft.
    """
    task_id = getattr(task, "pk", task)
    if task_id is None:
        return None
    open_states = AutomationRun.OPEN_STATES
    concepts = ConceptAutomationRun.objects.filter(current_task_id=task_id, state__in=open_states)
    releases = ReleaseAutomationRun.objects.filter(current_task_id=task_id, state__in=open_states)
    if isinstance(exclude, ConceptAutomationRun):
        concepts = concepts.exclude(pk=exclude.pk)
    elif isinstance(exclude, ReleaseAutomationRun):
        releases = releases.exclude(pk=exclude.pk)
    concept = concepts.select_related("thread").first()
    if concept is not None:
        key = getattr(concept.thread, "thread_key", "") or concept.thread.title
        return f"Der Task wird bereits vom Automatiklauf des Konzepts {key} gesteuert."
    release = releases.select_related("release").first()
    if release is not None:
        return f"Der Task wird bereits vom Automatiklauf des Releases {release.release.version} gesteuert."
    return None


class ReleaseAutomationRun(models.Model):
    """Automatiklauf für ein Release: arbeitet die Tasks in Release-Reihenfolge nacheinander ab.

    Wie `ConceptAutomationRun` startet er je Task einen `AutomationRun`. Die Merge-Regel steht
    standardmäßig auf manueller Prüfung durch den PO; Test- und Prod-Deployment löst er nie aus.
    """

    MERGE_RULE_CHOICES = [
        ('MANUAL', 'Manuelle Prüfung'),
        ('AUTO_AFTER_CI', 'Automatisch nach grüner CI'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    release = models.ForeignKey('projects.ProjectRelease', related_name='automation_runs', on_delete=models.CASCADE)
    state = models.CharField(max_length=12, choices=AutomationRun.STATE_CHOICES, default='ACTIVE', db_index=True)
    profile_id = models.CharField(max_length=64, blank=True, default="")
    only_profile = models.BooleanField(default=False)
    merge_rule = models.CharField(max_length=16, choices=MERGE_RULE_CHOICES, default='MANUAL')
    # Bis einschließlich zu diesem Task abarbeiten (leer = ganzes Release)
    target_task = models.ForeignKey(
        'tasks.Task', related_name='+', null=True, blank=True, on_delete=models.SET_NULL
    )
    # Der Mensch möchte anhalten: wird am nächsten sicheren Punkt (zwischen zwei Tasks) umgesetzt
    pause_requested = models.BooleanField(default=False)
    current_task = models.ForeignKey(
        'tasks.Task', related_name='+', null=True, blank=True, on_delete=models.SET_NULL
    )
    current_run = models.ForeignKey(
        AutomationRun, related_name='release_runs', null=True, blank=True, on_delete=models.SET_NULL
    )
    halt_code = models.CharField(max_length=32, blank=True, default="")
    halt_reason = models.TextField(blank=True, default="")
    halt_actions = models.JSONField(default=list, blank=True)
    # Fortschritt für die Anzeige, z. B. {"done": 2, "total": 5, "skipped": [...]}
    progress = models.JSONField(default=dict, blank=True)
    # Merkzettel der Orchestrierung
    context = models.JSONField(default=dict, blank=True)
    history = models.JSONField(default=list, blank=True)
    triggered_by = models.CharField(max_length=150, blank=True, default="")
    driver_token = models.CharField(max_length=40, blank=True, default="")
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Automatiklauf (Release)"
        verbose_name_plural = "Automatikläufe (Release)"
        constraints = [
            models.UniqueConstraint(
                fields=['release'],
                condition=models.Q(state__in=('ACTIVE', 'HALTED')),
                name='one_open_automation_run_per_release',
            ),
            models.UniqueConstraint(
                fields=['current_task'],
                condition=models.Q(state__in=('ACTIVE', 'HALTED'), current_task__isnull=False),
                name='one_open_release_run_per_task',
            ),
        ]

    def __str__(self):
        return f"[{self.state}] Automatiklauf Release {self.release_id}"

    @property
    def is_open(self) -> bool:
        return self.state in AutomationRun.OPEN_STATES

    def save(self, *args, **kwargs):
        if self.is_open and self.current_task_id:
            from django.core.exceptions import ValidationError

            conflict = task_control_conflict(self.current_task_id, exclude=self)
            if conflict:
                raise ValidationError(conflict)
        super().save(*args, **kwargs)

    @classmethod
    def open_run_for(cls, release):
        return cls.objects.filter(release=release, state__in=AutomationRun.OPEN_STATES).first()

    @classmethod
    def start_block_reason(cls, release, target_task=None):
        """Zentrale Startvalidierung: Grund, warum kein Lauf starten darf, sonst None."""
        from apps.tasks.plan_order import is_settled, release_tasks

        if reason := automation_pause_reason():
            return reason
        if cls.open_run_for(release) is not None:
            return "Für dieses Release läuft bereits ein Automatiklauf."
        if release.status == 'DEPLOYED_PROD':
            return "Das Release ist bereits auf Prod ausgeliefert."
        owner = release.project or release.application
        if getattr(owner, "is_paused", False):
            return "Projekt oder Anwendung ist pausiert (Not-Aus)."
        tasks = release_tasks(release)
        if not tasks:
            return "Diesem Release sind keine Tasks zugeordnet."
        if target_task is not None and target_task.pk not in {t.pk for t in tasks}:
            return "Der Zieltask gehört nicht zu diesem Release."
        if all(is_settled(t) for t in tasks):
            return "Alle Tasks dieses Releases sind bereits erledigt."
        return None


class AgentQuestion(models.Model):
    """Rückfrage der KI an den Menschen: Befund, Frage und Optionen aus einem beendeten KI-Lauf.

    Die Antwort gilt für genau diese Frage und startet höchstens einen neuen Lauf auf demselben Worktree.
    """

    STATUS_CHOICES = [
        ('OPEN', 'Wartet auf Antwort'),
        ('ANSWERED', 'Beantwortet'),
        ('WITHDRAWN', 'Zurückgezogen'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey('tasks.Task', related_name='agent_questions', on_delete=models.CASCADE)
    # Lauf, der die Frage gestellt hat
    execution_run = models.ForeignKey(
        AgentExecutionRun, related_name='questions', null=True, blank=True, on_delete=models.SET_NULL
    )
    # Worker-Profil des fragenden Laufs: Der Folgelauf nimmt dasselbe
    cli = models.CharField(max_length=64, blank=True, default="")
    skill = models.CharField(max_length=50, blank=True, default="none")
    question = models.TextField()
    finding = models.TextField(blank=True, default="")
    options = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='OPEN', db_index=True)
    answer = models.TextField(blank=True, default="")
    answered_by = models.CharField(max_length=150, blank=True, default="")
    answered_at = models.DateTimeField(null=True, blank=True)
    # Lauf, den die Antwort gestartet hat
    followup_run = models.ForeignKey(
        AgentExecutionRun, related_name='answered_questions', null=True, blank=True, on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "KI-Rückfrage"
        verbose_name_plural = "KI-Rückfragen"

    def __str__(self):
        return f"[{self.status}] {self.question[:60]}"


class VerifyRun(models.Model):
    """Prüflauf vor dem Merge bei Repos ohne CI (Phase 7.3).

    Der Worker führt die effektiven Prüfbefehle im Worktree des Tasks aus.
    Das Ergebnis ist der Nachweis für genau einen Stand (`head_sha`) des Pull-Requests.
    """

    STATE_CHOICES = [
        ('RUNNING', 'Läuft'),
        ('PASSED', 'Bestanden'),
        ('FAILED', 'Fehlgeschlagen'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey('tasks.Task', related_name='verify_runs', on_delete=models.CASCADE)
    execution_run = models.OneToOneField(
        AgentExecutionRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="verify_run",
    )
    head_sha = models.CharField(max_length=64, db_index=True)
    state = models.CharField(max_length=10, choices=STATE_CHOICES, default='RUNNING', db_index=True)
    commands = models.TextField(blank=True, default="")
    verification_context = models.JSONField(default=dict, blank=True)
    output = models.TextField(blank=True, default="")
    error = models.TextField(blank=True, default="")
    job_id = models.CharField(max_length=64, blank=True, default="")
    worktree_path = models.CharField(max_length=500, blank=True, default="")
    triggered_by = models.CharField(max_length=150, blank=True, default="")
    timeout_sec = models.PositiveIntegerField(default=1200)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Prüflauf {self.state} für {self.task_id} @ {self.head_sha[:10]}"


class BrainstormSession(models.Model):
    """Mehrstufiges Brainstorming für Tasks als gespeicherte Sitzung (TW-96).

    Der Verlauf liegt auf dem Server, mehrere Sitzungen laufen nebeneinander, und jede KI-Runde
    läuft im Hintergrund. So geht nichts verloren, wenn die Seite gewechselt oder geschlossen wird.
    """

    STATE_CHOICES = [
        ('IDLE', 'Bereit'),
        ('RUNNING', 'KI arbeitet'),
        ('FAILED', 'Letzte Runde fehlgeschlagen'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200, blank=True, default="")
    project = models.ForeignKey(
        'projects.Project', related_name='brainstorm_sessions', null=True, blank=True, on_delete=models.SET_NULL
    )
    thread = models.ForeignKey(
        'projects.ProjectThread', related_name='brainstorm_sessions', null=True, blank=True, on_delete=models.SET_NULL
    )
    # Verlauf: [{role: user|assistant, text, model, duration_ms, doc_names, image_names, at}]
    messages = models.JSONField(default=list, blank=True)
    state = models.CharField(max_length=10, choices=STATE_CHOICES, default='IDLE', db_index=True)
    error = models.TextField(blank=True, default="")
    # Wer die laufende Runde treibt; schützt vor doppelten Abschlüssen
    run_token = models.CharField(max_length=40, blank=True, default="")
    run_started_at = models.DateTimeField(null=True, blank=True)
    last_cli = models.CharField(max_length=64, blank=True, default="")
    created_by = models.CharField(max_length=150, blank=True, default="")
    is_archived = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return f"Brainstorming „{self.title or self.id}“ ({self.state})"


class AgentSkill(models.Model):
    """Pflegbarer KI-Skill (TW-11).

    Für eine eingebaute Kennung ist der Eintrag eine Anpassung von Name und Text; Phase und Rolle
    bleiben fest. Für jede andere Kennung ist er ein selbst angelegter oder importierter Skill.
    """

    PHASE_CHOICES = [
        ('REFINEMENT', 'Schärfung'),
        ('IMPLEMENTATION', 'Umsetzung'),
        ('REVIEW', 'Prüfung'),
        ('ANY', 'Jede Phase'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    skill_id = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=120, blank=True, default="")
    phase = models.CharField(max_length=20, choices=PHASE_CHOICES, default='ANY')
    instruction = models.TextField(blank=True, default="")
    is_enabled = models.BooleanField(default=True)
    # Herkunft, z. B. „Import: SKILL.md“ (nur zur Anzeige)
    source = models.CharField(max_length=200, blank=True, default="")
    updated_by = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['skill_id']

    def __str__(self):
        return f"Skill {self.skill_id}"


from .models_preview import PreviewFeedback, PreviewShare, PreviewSlot, PreviewWorker  # noqa: E402,F401
from .models_mockup import DesignMockup, DesignMockupPin  # noqa: E402,F401
from .models_workers import RetiredWorktree, TaskWorkerBinding, Worker, WorkerQueueEntry  # noqa: E402,F401
