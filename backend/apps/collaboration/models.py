import uuid
from django.db import models
from django.contrib.auth.models import User


class UserProfile(models.Model):
    """Erweitertes Benutzerprofil für KIKokon Team-Mitglieder."""

    ROLE_CHOICES = [
        ('ADMIN', 'Administrator / Lead'),
        ('DEVELOPER', 'Entwickler'),
        ('ARCHITECT', 'Architekt'),
        ('OPERATOR', 'DevOps / Operator'),
        ('PRODUCT_OWNER', 'Product Owner'),
        ('SECURITY', 'Security / Schwachstellen'),
    ]

    user = models.OneToOneField(User, related_name='profile', on_delete=models.CASCADE)
    display_name = models.CharField(max_length=150, blank=True, default="")
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='DEVELOPER')
    avatar_color = models.CharField(max_length=20, default="#0d9488")  # Teal standard
    # Gleichbleibende Kennung aus der Proxy-Anmeldung (TW-797). NULL = nicht verknüpft; ältere Versionen lassen sie leer.
    proxy_subject = models.CharField(max_length=255, unique=True, null=True, blank=True)

    def __str__(self):
        return self.display_name or self.user.username


class Comment(models.Model):
    """
    Kollaborativer Diskussions- und Feedback-Eintrag in einem Task oder Thread.
    Unterstützt @mentions von Team-Mitgliedern sowie KI-Agenten (@claude, @ollama).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(
        'tasks.Task',
        related_name='comments',
        null=True,
        blank=True,
        on_delete=models.CASCADE
    )
    thread = models.ForeignKey(
        'projects.ProjectThread',
        related_name='comments',
        null=True,
        blank=True,
        on_delete=models.CASCADE
    )
    author = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='comments'
    )
    author_name = models.CharField(max_length=150, default="Anonym")
    is_ai_agent = models.BooleanField(default=False, verbose_name="Ist Agenten-Antwort")
    agent_name = models.CharField(max_length=150, blank=True, default="")
    content = models.TextField(verbose_name="Kommentartext")
    # Nur bei der Erstellung durch eine authentifizierte menschliche Identität gesetzt.
    author_authenticated = models.BooleanField(default=False)
    # Nur autorisierte menschliche Anweisungen sind verbindlich.
    KIND_HINT = "HINWEIS"
    KIND_INSTRUCTION = "ANWEISUNG"
    KIND_PRECHECK = "VORPRUEFUNG"
    KIND_CHOICES = [
        (KIND_HINT, "Hinweis"),
        (KIND_INSTRUCTION, "Anweisung"),
        (KIND_PRECHECK, "Vorprüfung"),
    ]
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=KIND_HINT, verbose_name="Art")
    mentioned_usernames = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at']
        verbose_name = "Kommentar"
        verbose_name_plural = "Kommentare"

    def save(self, *args, **kwargs):
        # Modell- und Profilnamen stammen aus Einstellungen. PostgreSQL lehnt zu lange Werte ab, die Antwort ginge verloren.
        if self.is_ai_agent:
            for name in ("author_name", "agent_name"):
                value, limit = getattr(self, name), self._meta.get_field(name).max_length
                if isinstance(value, str) and len(value) > limit:
                    setattr(self, name, value[:limit - 1] + "…")
        super().save(*args, **kwargs)

    def __str__(self):
        target = f"Task {self.task_id}" if self.task else f"Thread {self.thread_id}"
        return f"{self.author_name} zu {target}: {self.content[:40]}..."


class Notification(models.Model):
    """In-App Benachrichtigung bei @mentions oder Zuweisungen."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recipient = models.ForeignKey(User, related_name='notifications', on_delete=models.CASCADE)
    actor_name = models.CharField(max_length=150, default="System")
    title = models.CharField(max_length=255)
    message = models.TextField()
    link_url = models.CharField(max_length=255, blank=True, default="")
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Benachrichtigung"
        verbose_name_plural = "Benachrichtigungen"

    def __str__(self):
        return f"[{'READ' if self.is_read else 'NEW'}] Für {self.recipient.username}: {self.title}"


# ==============================================================================
# F-08: Interaktive Kollaborations-Widgets (Todo, Entscheidungsbaum, Flow)
# ==============================================================================

class CollaborationWidget(models.Model):
    """
    Interaktives Widget innerhalb eines Threads oder Tasks.
    Unterstützt interaktive Checklisten, Entscheidungsbäume, Ja/Nein-Entscheidungen
    und Mermaid-Prozessdiagramme.
    """
    WIDGET_TYPE_CHOICES = [
        ('CHECKLIST', 'Interaktive To-Do Checkliste'),
        ('DECISION_TREE', 'Entscheidungsbaum & Ja/Nein-Votum'),
        ('MERMAID_FLOW', 'Prozessdarstellung (Mermaid Flowchart)'),
        ('ARCHITECTURE_NOTE', 'Architektur-Notiz / Leitplanke'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    thread = models.ForeignKey(
        'projects.ProjectThread',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='widgets',
        verbose_name="Feature-Thread"
    )
    task = models.ForeignKey(
        'tasks.Task',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='widgets',
        verbose_name="Task"
    )
    widget_type = models.CharField(max_length=30, choices=WIDGET_TYPE_CHOICES, default='CHECKLIST')
    title = models.CharField(max_length=200, verbose_name="Widget-Titel")
    content_data = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Widget Payload / Struktur",
        help_text="Z. B. Checklist items mit checked-status, Entscheidungsoptionen mit Votes oder Mermaid-Code."
    )
    author_name = models.CharField(max_length=150, default="System")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at']
        verbose_name = "Kollaborations-Widget"
        verbose_name_plural = "Kollaborations-Widgets"

    def __str__(self):
        return f"[{self.widget_type}] {self.title}"


# ==============================================================================
# F-09 & F-10: Rollenspezifische Dokumentations-Pools & Schnittstellen-Mockups
# ==============================================================================

class RoleDocPool(models.Model):
    """
    F-10: Zentrale Dokumentations- und Vorgabenbereiche für Rollen:
    - Solution Architect
    - Software Architect
    - Entwicklungsleiter
    - Lead Product Owner
    - Schnittstellenverantwortliche
    Können in Projekten referenziert werden oder gelten global als Standard.
    """
    ROLE_POOL_CHOICES = [
        ('SOLUTION_ARCHITECT', 'Solution Architect'),
        ('SOFTWARE_ARCHITECT', 'Software Architect'),
        ('DEV_LEAD', 'Entwicklungsleiter'),
        ('LEAD_PO', 'Leitender Product Owner'),
        ('INTERFACE_LEAD', 'Schnittstellenverantwortlicher'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    role_type = models.CharField(max_length=40, choices=ROLE_POOL_CHOICES, db_index=True)
    title = models.CharField(max_length=200, verbose_name="Vorgaben-Titel")
    guidelines_markdown = models.TextField(verbose_name="Vorgaben, Standards & Best Practices (Markdown)")
    is_global_default = models.BooleanField(
        default=True,
        verbose_name="Global wirksam",
        help_text="Wenn aktiv, werden diese Regeln standardmäßig in alle KI-Prompts injiziert."
    )
    version = models.CharField(max_length=20, default="1.0.0")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['role_type', 'title']
        verbose_name = "Rollen-Dokumentations-Vorgabe"
        verbose_name_plural = "Rollen-Dokumentations-Pool"

    def __str__(self):
        return f"[{self.role_type}] {self.title} (v{self.version})"


class SharedInterfaceMockup(models.Model):
    """
    F-09: Gemeinsam zu verwendende Schnittstellen-Mockups (REST / JSON / GraphQL).
    Stehen Projekten und KI-Agenten als standardisierte Schnittstellen-Simulation zur Verfügung.
    """
    HTTP_METHOD_CHOICES = [
        ('GET', 'GET'),
        ('POST', 'POST'),
        ('PUT', 'PUT'),
        ('DELETE', 'DELETE'),
        ('PATCH', 'PATCH'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200, verbose_name="Schnittstellen-Name")
    endpoint_path = models.CharField(max_length=255, verbose_name="Endpunkt-Pfad", help_text="z. B. '/api/v1/inverter/telemetry'")
    http_method = models.CharField(max_length=10, choices=HTTP_METHOD_CHOICES, default='GET')
    description = models.TextField(blank=True, default="", verbose_name="Beschreibung der Schnittstelle")
    request_schema_sample = models.JSONField(default=dict, blank=True, verbose_name="Request Payload Beispiel")
    mock_response_data = models.JSONField(default=dict, blank=True, verbose_name="Mock Response Payload (JSON)")
    response_status_code = models.PositiveSmallIntegerField(default=200, verbose_name="HTTP Statuscode")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv / Verfügbar")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['endpoint_path']
        verbose_name = "Gemeinsames Schnittstellen-Mockup"
        verbose_name_plural = "Gemeinsame Schnittstellen-Mockups"

    def __str__(self):
        return f"{self.http_method} {self.endpoint_path} ({self.name})"


class InboxTriageState(models.Model):
    """
    Persistiert den Kanban-Triage-Status und die Optimistic-Locking-Version
    für Posteingangs-Einträge (/inbox) über alle Teammitglieder hinweg.
    """

    TRIAGE_STATUS_CHOICES = [
        ('NEW', 'Neu / Ungeprüft'),
        ('WAITING', 'Rückfrage / Wartend'),
        ('READY_FOR_REVIEW', 'Bereit zur Freigabe (Review)'),
        ('DONE', 'Erledigt / Archiviert'),
    ]

    item_key = models.CharField(max_length=120, primary_key=True)
    triage_status = models.CharField(
        max_length=30,
        choices=TRIAGE_STATUS_CHOICES,
        default='NEW',
        db_index=True,
    )
    assignee_username = models.CharField(max_length=150, blank=True, default="")
    version = models.PositiveIntegerField(default=1)
    updated_by = models.CharField(max_length=150, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = "Posteingang Triage-Status"
        verbose_name_plural = "Posteingang Triage-Status"

    def __str__(self):
        return f"{self.item_key} [{self.triage_status}] v{self.version}"


# ==============================================================================
# TW-108: Whiteboard (eine Person zeichnet, die Runde schaut zu)
# ==============================================================================

class Whiteboard(models.Model):
    """
    Eine Zeichenfläche zu einem Projekt, wahlweise an einem Release oder einem Feature-Thread.

    Die Szene (Elemente, Ansicht, eingebettete Bilder) liegt als JSON-Text in der Datenbank, damit sie
    mit jedem Backup der SQLite-Datei mitgesichert wird. Listen laden sie nicht mit (``defer``).
    ``version`` zählt jedes Speichern; wer mit einer veralteten Version speichert, bekommt einen Konflikt.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey('projects.Project', on_delete=models.CASCADE, related_name='whiteboards')
    release = models.ForeignKey(
        'projects.ProjectRelease', null=True, blank=True, on_delete=models.SET_NULL, related_name='whiteboards'
    )
    thread = models.ForeignKey(
        'projects.ProjectThread', null=True, blank=True, on_delete=models.SET_NULL, related_name='whiteboards'
    )
    title = models.CharField(max_length=200)
    scene = models.TextField(blank=True, default='')
    version = models.PositiveIntegerField(default=0)
    size_bytes = models.PositiveIntegerField(default=0)
    element_count = models.PositiveIntegerField(default=0)
    created_by = models.CharField(max_length=150, blank=True, default='')
    updated_by = models.CharField(max_length=150, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return self.title
