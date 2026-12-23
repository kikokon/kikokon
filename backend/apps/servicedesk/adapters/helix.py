"""BMC-Helix-Adapter für die allgemeine Ticketsystem-Schnittstelle (TW-426)."""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from .base import (
    IncomingTicketData,
    InvalidTicketPayloadError,
    TicketSystemAdapter,
    extract_first_str,
    normalize_severity,
    normalize_ticket_type,
    parse_bool,
    parse_optional_dict,
    parse_optional_uuid,
    require_non_empty_str,
)


class HelixTicketAdapter(TicketSystemAdapter):
    """Adapter für BMC Helix ITSM Webhooks inkl. Abwärtskompatibilität zum bisherigen Format."""

    adapter_id = "helix"
    display_name = "BMC Helix ITSM"
    description = "Adapter für eingehende Störungen und Incidents aus BMC Helix ITSM."
    aliases = ("bmc-helix", "bmc_helix")

    def parse_webhook(
        self,
        payload: Mapping[str, Any],
        headers: Optional[Mapping[str, str]] = None,
    ) -> IncomingTicketData:
        if not isinstance(payload, Mapping):
            raise InvalidTicketPayloadError("Webhook-Nutzdaten müssen ein JSON-Objekt sein.")

        external_ticket_id = require_non_empty_str(
            payload,
            "helix_ticket_id",
            "external_ticket_id",
            "incident_number",
            field_label="helix_ticket_id",
        )
        title = require_non_empty_str(payload, "title", "summary", field_label="title")
        description = payload.get("description")
        if description is None:
            raise InvalidTicketPayloadError("Pflichtfeld 'description' fehlt.")

        target_route = extract_first_str(payload, "target_route", "deep_link_target_route") or "/tasks"
        return IncomingTicketData(
            external_ticket_id=external_ticket_id,
            title=title,
            description=str(description),
            submitter_email=extract_first_str(payload, "submitter_email"),
            ticket_type=normalize_ticket_type(payload.get("ticket_type"), default="INCIDENT"),
            severity=normalize_severity(payload.get("severity"), default="3_MEDIUM"),
            project_id=parse_optional_uuid(payload.get("project_id"), field_name="project_id"),
            target_route=target_route,
            prefilled_state=parse_optional_dict(payload.get("prefilled_state"), field_name="prefilled_state"),
            auto_reproduce_with_ai=parse_bool(payload.get("auto_reproduce_with_ai"), default=True),
            ai_profile_id=extract_first_str(payload, "ai_profile_id"),
            source_system=self.adapter_id,
        )

    def format_task_title(self, ticket: IncomingTicketData) -> str:
        return f"🐞 BMC {ticket.external_ticket_id}: {ticket.title}"

    def format_task_tags(self, ticket: IncomingTicketData) -> List[str]:
        return ["bmc-helix", "incident", ticket.external_ticket_id.lower()]

    def format_source_reference(self, ticket: IncomingTicketData) -> str:
        return f"BMC Helix Incident `{ticket.external_ticket_id}`"

    def build_status_notification(
        self,
        external_ticket_id: str,
        status: str,
        resolution_note: str = "",
    ) -> Dict[str, Any]:
        return {
            "adapter": self.adapter_id,
            "helix_ticket_id": external_ticket_id,
            "external_ticket_id": external_ticket_id,
            "status": status,
            "resolution_note": resolution_note,
        }

    def example_payload(self) -> Dict[str, Any]:
        return {
            "helix_ticket_id": "INC00001048291",
            "title": "Anmeldung meldet sporadisch HTTP 502",
            "description": "Nach einem Gateway-Timeout schlägt die Anmeldung fehl.",
            "submitter_email": "support@example.org",
            "ticket_type": "INCIDENT",
            "severity": "2_HIGH",
            "target_route": "/tasks",
            "prefilled_state": {},
            "auto_reproduce_with_ai": False,
        }
