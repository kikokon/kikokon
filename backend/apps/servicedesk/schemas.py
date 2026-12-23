from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from ninja import Schema


class HelixWebhookPayload(Schema):
    """Abwärtskompatibles Webhook-Schema für den BMC-Helix-Alias (/webhook/helix)."""

    helix_ticket_id: str
    title: str
    description: str
    submitter_email: str = ""
    ticket_type: str = "INCIDENT"
    severity: str = "3_MEDIUM"
    project_id: Optional[UUID] = None
    target_route: str = "/tasks"
    prefilled_state: Dict[str, Any] = {}
    auto_reproduce_with_ai: bool = True
    # Worker-Profil für die KI-Aufbereitung; leer = Route „Service-Desk-Analyse“ aus den Einstellungen
    ai_profile_id: str = ""


class TicketAdapterInfoOut(Schema):
    """Beschreibung eines registrierten Ticketsystem-Adapters."""

    id: str
    name: str
    description: str
    aliases: List[str] = []
    webhook_path: str
    example_payload: Dict[str, Any] = {}


class ServiceDeskTicketOut(Schema):
    id: UUID
    external_ticket_id: str
    # Abwärtskompatibler Alias auf external_ticket_id für bestehende Clients und Helix-Tests
    helix_ticket_id: str
    title: str
    description: str
    submitter_email: str
    ticket_type: str
    severity: str
    status: str
    project_id: Optional[UUID] = None
    project_name: Optional[str] = None
    created_task_id: Optional[UUID] = None
    created_task_key: Optional[str] = None
    created_task_title: Optional[str] = None
    created_task_status: Optional[str] = None
    is_archived: bool = False
    archived_at: Optional[datetime] = None
    ai_reproduction_analysis: str
    faq_solution_proposal: str
    deep_link_target_route: str
    deep_link_prefilled_state: Dict[str, Any]
    created_at: datetime
    updated_at: datetime


class TicketArchiveOut(Schema):
    id: UUID
    is_archived: bool
    archived_at: Optional[datetime] = None


class CreateTaskForTicketOut(Schema):
    ticket_id: UUID
    task_id: UUID
    task_key: Optional[str] = None
    task_title: str
    created: bool
    ticket: ServiceDeskTicketOut


class BackfillMissingTasksItem(Schema):
    ticket_id: UUID
    external_ticket_id: str
    helix_ticket_id: str
    title: str
    status: str
    task_id: Optional[UUID] = None
    task_key: Optional[str] = None


class BackfillMissingTasksOut(Schema):
    dry_run: bool
    missing_count: int
    created_count: int
    ticket_ids: List[UUID]
    items: List[BackfillMissingTasksItem]


class AssistantHelpRequest(Schema):
    user_query: str
    context_route: str = "/"


class AssistantHelpResponse(Schema):
    answer: str
    quick_tips: List[str] = []
    deep_link_route: Optional[str] = None
