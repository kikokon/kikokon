"""Wartung für ganz KIKokon (TW-826). Ob sie an ist, sagt allein `SystemSettings.automation_paused`."""
import uuid

from django.db import models


class Maintenance(models.Model):
    """Eine Wartung mit Grund, Person und Dauer. Der Schalter gilt auch ohne diese Zeile (älterer Doctor)."""

    class Source(models.TextChoices):
        APP = "APP", "Oberfläche oder API"
        DOCTOR = "DOCTOR", "kikokon doctor"

    class Promote(models.TextChoices):
        NONE = "", "Kein Promote"
        STARTED = "STARTED", "Neue Version noch nicht bestätigt"
        FAILED = "FAILED", "Fehlgeschlagen"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reason = models.CharField(max_length=300, blank=True, default="")
    actor = models.CharField(max_length=150, blank=True, default="")
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.APP)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True, db_index=True)
    ended_by = models.CharField(max_length=150, blank=True, default="")
    # Stand des letzten Promotes von KIKokon während dieser Wartung
    promote_state = models.CharField(max_length=10, choices=Promote.choices, blank=True, default="")
    promote_commit = models.CharField(max_length=64, blank=True, default="")
    promoted_from = models.CharField(max_length=64, blank=True, default="")  # Commit, der beim Promote lief
    reminded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]


class ActiveWork(models.Model):
    """Arbeit, die gerade läuft und in keiner anderen Tabelle steht. Nach einem Absturz endet sie mit der Frist."""

    label = models.CharField(max_length=200)
    worker = models.ForeignKey("ai_assistant.Worker", null=True, blank=True, on_delete=models.SET_NULL)
    started_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)


class PostponedPreview(models.Model):
    """Vorschau-Stage, deren Aktualisierung in der Wartung ruhte. Die Zeile bleibt, bis sie nachgeholt ist."""

    # Kein Fremdschlüssel: Nach einem Rückweg muss eine ältere Version die Stage löschen können.
    stage_id = models.UUIDField(unique=True)
    claimed_until = models.DateTimeField(null=True, blank=True)  # So lange gehört das Nachholen einem Thread.
    attempts = models.PositiveSmallIntegerField(default=0, db_default=0)  # fehlgeschlagene Versuche


class MaintenanceCheck(models.Model):
    """Antwort eines Workers während der Wartung. Ohne Worker: der Worker aus den Umgebungsvariablen."""

    maintenance = models.ForeignKey(Maintenance, on_delete=models.CASCADE, related_name="checks")
    worker = models.ForeignKey("ai_assistant.Worker", null=True, blank=True, on_delete=models.CASCADE)
    asked_at = models.DateTimeField(null=True, blank=True)
    reachable = models.BooleanField(null=True, blank=True)
    # Zuletzt geantwortet, als in KIKokon nichts mehr lief. Danach beginnt bis zum Ende der Wartung nichts.
    answered_at = models.DateTimeField(null=True, blank=True)
    # Vom Worker gemeldete Zahl laufender Jobs (leer = meldet er nicht)
    active_jobs = models.PositiveIntegerField(null=True, blank=True)
    wake_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["maintenance", "worker"], name="maintenance_check_worker")]
