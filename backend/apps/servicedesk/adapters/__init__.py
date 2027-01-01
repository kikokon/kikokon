"""Registry für Ticketsystem-Adapter im Service Desk (TW-426)."""
from __future__ import annotations

from typing import Dict, List

from .base import (
    IncomingTicketData,
    InvalidTicketPayloadError,
    TicketAdapterError,
    TicketSystemAdapter,
    UnknownTicketAdapterError,
    normalize_severity,
    normalize_ticket_type,
)
from .generic_json import GenericJsonTicketAdapter

_CANONICAL_ADAPTERS: Dict[str, TicketSystemAdapter] = {}
_LOOKUP_TABLE: Dict[str, TicketSystemAdapter] = {}


def register_ticket_adapter(adapter: TicketSystemAdapter) -> None:
    """Registriert einen Ticketsystem-Adapter unter seiner kanonischen ID und allen Aliasen."""
    canonical = adapter.adapter_id.strip().lower()
    if not canonical:
        raise ValueError("adapter_id darf nicht leer sein.")
    _CANONICAL_ADAPTERS[canonical] = adapter
    _LOOKUP_TABLE[canonical] = adapter
    for alias in adapter.aliases:
        norm_alias = alias.strip().lower()
        if norm_alias:
            _LOOKUP_TABLE[norm_alias] = adapter


def get_ticket_adapter(adapter_id: str) -> TicketSystemAdapter:
    """Löst einen Ticketsystem-Adapter anhand seiner ID oder eines Alias auf."""
    key = (adapter_id or "").strip().lower()
    adapter = _LOOKUP_TABLE.get(key)
    if adapter is None:
        known = ", ".join(sorted(_CANONICAL_ADAPTERS.keys()))
        raise UnknownTicketAdapterError(
            f"Unbekannter Ticketsystem-Adapter '{adapter_id}'. Verfügbar: {known}."
        )
    return adapter


def list_ticket_adapters() -> List[TicketSystemAdapter]:
    """Liefert alle registrierten Ticketsystem-Adapter in stabiler Reihenfolge."""
    return list(_CANONICAL_ADAPTERS.values())


# Standard: generischer JSON-Adapter für beliebige Ticketsysteme. Optionale,
# produktspezifische Adapter liegen im Unterpaket ``optional`` (TW-508).
register_ticket_adapter(GenericJsonTicketAdapter())


def _register_optional_adapters() -> None:
    from .optional import discover_optional_adapters

    for optional_adapter in discover_optional_adapters():
        register_ticket_adapter(optional_adapter)


_register_optional_adapters()


__all__ = [
    "GenericJsonTicketAdapter",
    "IncomingTicketData",
    "InvalidTicketPayloadError",
    "TicketAdapterError",
    "TicketSystemAdapter",
    "UnknownTicketAdapterError",
    "get_ticket_adapter",
    "list_ticket_adapters",
    "normalize_severity",
    "normalize_ticket_type",
    "register_ticket_adapter",
]
