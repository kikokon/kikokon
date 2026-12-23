from __future__ import annotations

import uuid
from typing import Any, Dict, MutableMapping

from django.db import models


def _translate_legacy_ticket_key(key: str) -> str:
    if key == "helix_ticket_id":
        return "external_ticket_id"
    if key.startswith("helix_ticket_id__"):
        return f"external_ticket_id__{key[len('helix_ticket_id__'):]}"
    return key


def _translate_legacy_kwargs(kwargs: MutableMapping[str, Any]) -> Dict[str, Any]:
    return {_translate_legacy_ticket_key(k): v for k, v in kwargs.items()}


class ServiceDeskTicketQuerySet(models.QuerySet):
    """QuerySet mit Abwärtskompatibilität für das alte Feld ``helix_ticket_id``."""

    def _filter_or_exclude(self, negate, args, kwargs):
        return super()._filter_or_exclude(negate, args, _translate_legacy_kwargs(kwargs))

    def create(self, **kwargs):
        return super().create(**_translate_legacy_kwargs(kwargs))

    def get_or_create(self, defaults=None, **kwargs):
        translated_defaults = _translate_legacy_kwargs(defaults) if defaults is not None else None
        return super().get_or_create(defaults=translated_defaults, **_translate_legacy_kwargs(kwargs))

    def update_or_create(self, defaults=None, create_defaults=None, **kwargs):
        translated_defaults = _translate_legacy_kwargs(defaults) if defaults is not None else None
        translated_create = _translate_legacy_kwargs(create_defaults) if create_defaults is not None else None
        return super().update_or_create(
            defaults=translated_defaults,
            create_defaults=translated_create,
            **_translate_legacy_kwargs(kwargs),
        )

    def update(self, **kwargs):
        return super().update(**_translate_legacy_kwargs(kwargs))


class ServiceDeskTicket(models.Model):
    """
    F-16 & F-18: Allgemeine Ticketsystem-Integration & Deep-Linking (TW-426).
    Empfängt Vorfälle / Incidents aus externen Ticketsystemen (z. B. BMC Helix oder
    generisches JSON) über Adapter per Webhook/REST, leitet automatisch Bug-Tasks,
    FAQs oder Change Requests ab und speichert Navigationspfad + Formularstate.
    """

    TICKET_TYPE_CHOICES = [
        ('INCIDENT', 'Störung / Incident'),
        ('PROBLEM', 'Problem / Ursachenanalyse'),
        ('CHANGE_REQUEST', 'Change Request (CR)'),
        ('FAQ_REQUEST', 'Wissensdatenbank / FAQ'),
    ]

    STATUS_CHOICES = [
        ('NEW', 'Neu eingegangen'),
        ('IN_ANALYSIS', 'KI-Fehlerreplikation läuft'),
        ('TASK_CREATED', 'In Entwicklungs-Task überführt'),
        ('RESOLVED', 'Behoben / Gelöst'),
        ('CLOSED', 'Geschlossen'),
    ]

    SEVERITY_CHOICES = [
        ('1_CRITICAL', '1 - Kritisch (Ausfall)'),
        ('2_HIGH', '2 - Hoch'),
        ('3_MEDIUM', '3 - Mittel'),
        ('4_LOW', '4 - Gering'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    external_ticket_id = models.CharField(
        max_length=50,
        unique=True,
        db_column="helix_ticket_id",
        verbose_name="Externe Ticket-ID",
        help_text="z. B. INC00001048291 oder TICKET-42",
    )
    title = models.CharField(max_length=255, verbose_name="Ticket-Titel / Kurzbeschreibung")
    description = models.TextField(verbose_name="Detaillierte Fehlerbeschreibung")
    submitter_email = models.EmailField(blank=True, default="", verbose_name="Melder E-Mail")
    ticket_type = models.CharField(max_length=30, choices=TICKET_TYPE_CHOICES, default='INCIDENT')
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default='3_MEDIUM')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='NEW', db_index=True)

    project = models.ForeignKey(
        'projects.Project',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='service_desk_tickets',
        verbose_name="Zugeordnetes Projekt",
    )

    created_task = models.ForeignKey(
        'tasks.Task',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='origin_tickets',
        verbose_name="Erstellter Entwicklungs-Task",
    )

    # F-17: KI-Support-Engineer Fehlerreplikation & FAQ-Vorschlag
    ai_reproduction_analysis = models.TextField(
        blank=True,
        default="",
        verbose_name="KI-Support-Analyse & Reproduktionsschritte",
        help_text="Automatisch generierte Diagnose, wie der Fehler im Entwicklungssystem nachgestellt werden kann.",
    )
    faq_solution_proposal = models.TextField(
        blank=True,
        default="",
        verbose_name="Vorgeschlagener FAQ- / Lösungsartikel",
        help_text="Schnellhilfe für Support-Engineers.",
    )

    # F-18: Bidirektionales Deep-Linking mit vorbefülltem Navigationspfad
    deep_link_target_route = models.CharField(
        max_length=255,
        default="/tasks",
        verbose_name="Ziel-Route in Anwendung",
        help_text="z. B. '/tasks', '/projects', '/devices/esp32-flur'",
    )
    deep_link_prefilled_state = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Vorbefüllte Formulardaten / Kontext",
        help_text="JSON-Objekt mit Werten, die in der Zielmaske bereits vorbefüllt sein sollen.",
    )

    is_archived = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name="Archiviert",
    )
    archived_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Archiviert am",
    )

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ServiceDeskTicketQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Service-Desk-Ticket"
        verbose_name_plural = "Service-Desk-Tickets"

    @property
    def helix_ticket_id(self) -> str:
        """Abwärtskompatibler Alias auf ``external_ticket_id``."""
        return self.external_ticket_id

    @helix_ticket_id.setter
    def helix_ticket_id(self, value: str) -> None:
        self.external_ticket_id = value

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = [
                "external_ticket_id" if field == "helix_ticket_id" else field
                for field in update_fields
            ]
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"[{self.external_ticket_id}] {self.title} ({self.get_status_display()})"
