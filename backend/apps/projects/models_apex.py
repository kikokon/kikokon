"""TW-177: Aufträge an den Worker für APEX-Stages (Verbindung testen, prüfen, einspielen, exportieren).

Jeder Auftrag läuft im Hintergrund (nie im HTTP-Request): Status RUNNING → DONE/FAILED mit Meldung und
gekürzter Ausgabe. Verwaiste RUNNING-Einträge (Neustart) gelten nach einer Frist als fehlgeschlagen.
Zugangsdaten stehen hier nie drin.
"""
import uuid

from django.db import models


class ApexJob(models.Model):
    KIND_CHOICES = [
        ("PING", "Verbindung testen"),
        ("VALIDATE", "APEXlang prüfen"),
        ("IMPORT", "App einspielen"),
        ("EXPORT", "Stand aus der DB holen"),
        ("DBSCRIPTS", "DB-Skripte einspielen"),
        ("PREPARE", "Schema vorbereiten"),
        ("SMOKE", "Smoke-Test"),
    ]
    STATUS_CHOICES = [("RUNNING", "Läuft"), ("DONE", "Fertig"), ("FAILED", "Fehlgeschlagen")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    stage = models.ForeignKey("projects.ProjectStage", related_name="apex_jobs", on_delete=models.CASCADE)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="RUNNING", db_index=True)
    commit_sha = models.CharField(max_length=64, blank=True, default="")
    message = models.TextField(blank=True, default="")
    output = models.TextField(blank=True, default="")
    result = models.JSONField(blank=True, default=dict)
    triggered_by = models.CharField(max_length=150, blank=True, default="")
    # TW-177 PR 3: Einspielen eines Releases (Nachweis in ReleaseStageDeployment)
    release = models.ForeignKey("projects.ProjectRelease", null=True, blank=True, related_name="apex_jobs", on_delete=models.SET_NULL)
    deployment = models.ForeignKey("projects.ReleaseStageDeployment", null=True, blank=True, related_name="apex_jobs", on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "APEX-Auftrag"
        verbose_name_plural = "APEX-Aufträge"

    def __str__(self):
        return f"{self.kind} {self.stage_id} {self.status}"


class ApexPreview(models.Model):
    """Reserviert eine der vier App-IDs bis zur bestätigten Löschung auf apextest."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slot = models.PositiveSmallIntegerField(unique=True)
    app_id = models.PositiveIntegerField(unique=True)
    stage = models.ForeignKey("projects.ProjectStage", on_delete=models.PROTECT)
    task = models.ForeignKey("tasks.Task", null=True, on_delete=models.SET_NULL)
    repo = models.CharField(max_length=400)
    pr_number = models.PositiveIntegerField()
    commit_sha = models.CharField(max_length=40)
    workspace = models.CharField(max_length=128)
    tns_alias = models.CharField(max_length=100)
    status = models.CharField(max_length=10, default="queued")
    cleanup_requested = models.BooleanField(default=False)
    next_attempt_at = models.DateTimeField()
    message = models.TextField(blank=True, default="")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(slot__gte=0, slot__lt=4), name="apex_preview_four_slots"),
            models.UniqueConstraint(fields=["repo", "pr_number"], name="apex_preview_repo_pr"),
        ]
