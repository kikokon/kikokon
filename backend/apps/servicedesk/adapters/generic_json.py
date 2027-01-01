"""Generischer JSON-Beispiel-Adapter für beliebige Ticketsysteme (TW-426)."""
from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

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


class GenericJsonTicketAdapter(TicketSystemAdapter):
    """Herstellerneutraler JSON-Webhook-Adapter als Referenzimplementierung der Schnittstelle."""

    adapter_id = "generic"
    display_name = "Generisches JSON"
    description = (
        "Allgemeiner JSON-Webhook-Adapter für beliebige Ticketsysteme "
        "(z. B. eigene Formulare, Zammad, OTRS, Jira-Webhooks oder Automatisierungsskripte)."
    )
    aliases = ("generic-json", "generic_json", "json")

    def parse_webhook(
        self,
        payload: Mapping[str, Any],
        headers: Optional[Mapping[str, str]] = None,
    ) -> IncomingTicketData:
        if not isinstance(payload, Mapping):
            raise InvalidTicketPayloadError("Webhook-Nutzdaten müssen ein JSON-Objekt sein.")

        external_ticket_id = require_non_empty_str(
            payload,
            "external_ticket_id",
            "ticket_id",
            "id",
            field_label="external_ticket_id",
        )
        title = require_non_empty_str(
            payload,
            "title",
            "subject",
            "summary",
            field_label="title",
        )
        description = require_non_empty_str(
            payload,
            "description",
            "body",
            "message",
            field_label="description",
        )

        submitter_email = extract_first_str(payload, "submitter_email", "reporter_email")
        if not submitter_email and isinstance(payload.get("reporter"), Mapping):
            submitter_email = extract_first_str(payload["reporter"], "email", "mail")

        raw_type = payload.get("ticket_type") or payload.get("type") or payload.get("category")
        raw_severity = payload.get("severity") or payload.get("priority")
        target_route = (
            extract_first_str(payload, "target_route", "deep_link_target_route", "url")
            or "/tasks"
        )
        raw_state = (
            payload.get("prefilled_state")
            if payload.get("prefilled_state") is not None
            else payload.get("metadata")
            if payload.get("metadata") is not None
            else payload.get("context")
        )

        return IncomingTicketData(
            external_ticket_id=external_ticket_id,
            title=title,
            description=description,
            submitter_email=submitter_email,
            ticket_type=normalize_ticket_type(raw_type, default="INCIDENT"),
            severity=normalize_severity(raw_severity, default="3_MEDIUM"),
            project_id=parse_optional_uuid(payload.get("project_id"), field_name="project_id"),
            target_route=target_route,
            prefilled_state=parse_optional_dict(raw_state, field_name="prefilled_state"),
            auto_reproduce_with_ai=parse_bool(payload.get("auto_reproduce_with_ai"), default=True),
            ai_profile_id=extract_first_str(payload, "ai_profile_id"),
            source_system=self.adapter_id,
        )

    def example_payload(self) -> Dict[str, Any]:
        return {
            "external_ticket_id": "TICKET-2026-0042",
            "title": "Export schlägt bei Umlauten fehl",
            "description": "Beim CSV-Export eines Projekts mit Umlauten bricht der Download mit HTTP 500 ab.",
            "reporter": {"email": "melder@example.org"},
            "type": "incident",
            "priority": "high",
            "target_route": "/tasks",
            "metadata": {"source": "portal"},
            "auto_reproduce_with_ai": False,
        }
