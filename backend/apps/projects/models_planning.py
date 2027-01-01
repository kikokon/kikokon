"""Planungssitzung für Releases (TH-30, TW-121): Auswahl, Verlauf und Vorschlag – angelegt wird erst nach Bestätigung."""
import uuid

from django.db import models


class ReleasePlanningSession(models.Model):
    STATUS_CHOICES = [
        ('OPEN', 'Offen'),
        ('CONFIRMED', 'Bestätigt'),
        ('CANCELLED', 'Abgebrochen'),
    ]
    SELECTION_CHOICES = [
        ('STATUS', 'Nach Status'),
        ('TQL', 'TQL-Abfrage'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey('projects.Project', related_name='planning_sessions', on_delete=models.CASCADE)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='OPEN', db_index=True)
    selection_mode = models.CharField(max_length=8, choices=SELECTION_CHOICES, default='STATUS')
    # Bei Auswahl nach Status: die gewählten Status (TODO, REFINEMENT)
    selection_statuses = models.JSONField(default=list, blank=True)
    # Bei Auswahl per TQL: die Abfrage, wie der PO sie eingegeben hat (ausgewertet wird sie im Browser)
    tql_query = models.TextField(blank=True, default="")
    # Die ausgewählten Tasks zum Zeitpunkt des Anlegens (IDs als Text)
    task_ids = models.JSONField(default=list, blank=True)
    # Verlauf: [{role: USER|ASSISTANT|SYSTEM, content, author, at}]
    messages = models.JSONField(default=list, blank=True)
    # Strukturierter Vorschlag der KI bzw. die vom PO geänderte Fassung
    proposal = models.JSONField(default=dict, blank=True)
    # Laufende KI-Runde: {status: RUNNING|DONE|FAILED, started_at, finished_at, error}
    job = models.JSONField(default=dict, blank=True)
    created_by = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Planungssitzung"
        verbose_name_plural = "Planungssitzungen"

    def __str__(self):
        return f"[{self.status}] Planungssitzung {self.project_id} ({len(self.task_ids or [])} Tasks)"
