"""Allgemeine Ticketsystem-Schnittstelle für den KIKokon Service Desk (TW-426)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple
from uuid import UUID


class TicketAdapterError(Exception):
    """Basisfehler für Ticketsystem-Adapter."""


class InvalidTicketPayloadError(TicketAdapterError):
    """Eingehende Webhook-Nutzdaten entsprechen nicht dem Format des Adapters."""


class UnknownTicketAdapterError(TicketAdapterError):
    """Der angeforderte Ticketsystem-Adapter ist nicht registriert."""


TICKET_TYPE_MAP: Dict[str, str] = {
    "incident": "INCIDENT",
    "störung": "INCIDENT",
    "stoerung": "INCIDENT",
    "bug": "INCIDENT",
    "error": "INCIDENT",
    "problem": "PROBLEM",
    "root_cause": "PROBLEM",
    "change": "CHANGE_REQUEST",
    "change_request": "CHANGE_REQUEST",
    "cr": "CHANGE_REQUEST",
    "feature": "CHANGE_REQUEST",
    "faq": "FAQ_REQUEST",
    "faq_request": "FAQ_REQUEST",
    "question": "FAQ_REQUEST",
    "frage": "FAQ_REQUEST",
}

SEVERITY_MAP: Dict[str, str] = {
    "1_critical": "1_CRITICAL",
    "critical": "1_CRITICAL",
    "kritisch": "1_CRITICAL",
    "urgent": "1_CRITICAL",
    "blocker": "1_CRITICAL",
    "p1": "1_CRITICAL",
    "1": "1_CRITICAL",
    "2_high": "2_HIGH",
    "high": "2_HIGH",
    "hoch": "2_HIGH",
    "major": "2_HIGH",
    "p2": "2_HIGH",
    "2": "2_HIGH",
    "3_medium": "3_MEDIUM",
    "medium": "3_MEDIUM",
    "mittel": "3_MEDIUM",
    "normal": "3_MEDIUM",
    "p3": "3_MEDIUM",
    "3": "3_MEDIUM",
    "4_low": "4_LOW",
    "low": "4_LOW",
    "gering": "4_LOW",
    "minor": "4_LOW",
    "p4": "4_LOW",
    "4": "4_LOW",
}


def normalize_ticket_type(raw: Any, default: str = "INCIDENT") -> str:
    """Bildet systemabhängige Ticket-Typen auf die internen Service-Desk-Werte ab."""
    text = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not text:
        return default
    return TICKET_TYPE_MAP.get(text, default)


def normalize_severity(raw: Any, default: str = "3_MEDIUM") -> str:
    """Bildet systemabhängige Prioritäten/Schweregrade auf 1_CRITICAL..4_LOW ab."""
    text = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not text:
        return default
    return SEVERITY_MAP.get(text, default)


def parse_optional_uuid(raw: Any, field_name: str = "project_id") -> Optional[UUID]:
    """Parst eine optionale UUID aus eingehenden Webhook-Daten."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, UUID):
        return raw
    try:
        return UUID(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise InvalidTicketPayloadError(f"Ungültige UUID im Feld '{field_name}': {raw!r}.") from exc


def parse_optional_dict(raw: Any, field_name: str) -> Dict[str, Any]:
    """Prüft und kopiert ein optionales JSON-Objektfeld."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise InvalidTicketPayloadError(f"Feld '{field_name}' muss ein JSON-Objekt sein.")
    return dict(raw)


def parse_bool(raw: Any, default: bool = True) -> bool:
    """Parst ein boolesches Feld aus JSON-Werten oder typischen Zeichenketten."""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw).strip().lower()
    if text in ("true", "1", "yes", "ja"):
        return True
    if text in ("false", "0", "no", "nein"):
        return False
    return default


def extract_first_str(payload: Mapping[str, Any], *keys: str) -> str:
    """Liefert den ersten nicht-leeren String-Wert aus den angegebenen Schlüsseln."""
    for key in keys:
        val = payload.get(key)
        if val is None:
            continue
        text = str(val).strip()
        if text:
            return text
    return ""


def require_non_empty_str(
    payload: Mapping[str, Any],
    *keys: str,
    field_label: str,
) -> str:
    """Liest ein Pflichtfeld aus den angegebenen Schlüsseln oder meldet einen Validierungsfehler."""
    value = extract_first_str(payload, *keys)
    if not value:
        key_hint = "/".join(keys)
        raise InvalidTicketPayloadError(f"Pflichtfeld '{field_label}' ({key_hint}) fehlt oder ist leer.")
    return value


@dataclass(frozen=True)
class IncomingTicketData:
    """Normalisierte, herstellerneutrale Ticket-Daten aus einem externen Ticketsystem."""

    external_ticket_id: str
    title: str
    description: str
    submitter_email: str = ""
    ticket_type: str = "INCIDENT"
    severity: str = "3_MEDIUM"
    project_id: Optional[UUID] = None
    target_route: str = "/tasks"
    prefilled_state: Dict[str, Any] = field(default_factory=dict)
    auto_reproduce_with_ai: bool = True
    ai_profile_id: str = ""
    source_system: str = ""


class TicketSystemAdapter(ABC):
    """Abstrakte Schnittstelle für externe Ticketsysteme im Service Desk."""

    adapter_id: str
    display_name: str
    description: str
    aliases: Tuple[str, ...] = ()

    @abstractmethod
    def parse_webhook(
        self,
        payload: Mapping[str, Any],
        headers: Optional[Mapping[str, str]] = None,
    ) -> IncomingTicketData:
        """Wandelt rohe Webhook-Daten des externen Systems in normalisierte Ticket-Daten um."""

    def format_task_title(self, ticket: IncomingTicketData) -> str:
        """Erzeugt den Standard-Titel für einen aus dem Ticket angelegten Entwicklungs-Task."""
        return f"🎫 {ticket.external_ticket_id}: {ticket.title}"

    def format_task_tags(self, ticket: IncomingTicketData) -> List[str]:
        """Liefert die Standard-Tags für den angelegten Entwicklungs-Task."""
        return [
            self.adapter_id,
            ticket.ticket_type.lower(),
            ticket.external_ticket_id.lower(),
        ]

    def format_source_reference(self, ticket: IncomingTicketData) -> str:
        """Formatiert die Herkunftszeile für die Task-Beschreibung."""
        return f"Ticket `{ticket.external_ticket_id}` ({self.display_name})"

    def build_status_notification(
        self,
        external_ticket_id: str,
        status: str,
        resolution_note: str = "",
    ) -> Dict[str, Any]:
        """Erzeugt ein normalisiertes Rückmelde-Objekt für Statusänderungen ans Quellsystem."""
        return {
            "adapter": self.adapter_id,
            "external_ticket_id": external_ticket_id,
            "status": status,
            "resolution_note": resolution_note,
        }

    @abstractmethod
    def example_payload(self) -> Dict[str, Any]:
        """Liefert eine neutrale Beispiel-Nutzlast (nur example.org / Platzhalter)."""

    def webhook_path(self) -> str:
        """Kanonischer Webhook-Pfad dieses Adapters unter /api/v1."""
        return f"/api/v1/servicedesk/webhook/{self.adapter_id}"

    def describe(self) -> Dict[str, Any]:
        """Liefert Metadaten zur Anzeige in API, Dokumentation und Webhook-Simulator."""
        return {
            "id": self.adapter_id,
            "name": self.display_name,
            "description": self.description,
            "aliases": list(self.aliases),
            "webhook_path": self.webhook_path(),
            "example_payload": self.example_payload(),
        }
