"""Optionale Ticketsystem-Adapter (TW-508).

KIKokon spricht mit jedem Ticketsystem über ``POST /api/v1/servicedesk/webhook/{adapter}``;
der generische JSON-Adapter (``generic``) ist der dokumentierte Standard. Zusätzliche,
produktspezifische Adapter können als Modul in diesem Paket abgelegt werden. Jedes Modul
stellt ``ADAPTERS`` (Liste von ``TicketSystemAdapter``-Instanzen) bereit und wird beim
Start automatisch registriert. Module, deren Name mit ``_`` oder ``tests`` beginnt, werden
nicht geladen. Fehlt ein Modul (z. B. im öffentlichen Export), bleibt nur der generische
Adapter aktiv; ein fehlerhaftes Modul wird protokolliert und verhindert den Start nicht.
"""
from __future__ import annotations

import importlib
import logging
import pkgutil
import sys
from types import ModuleType
from typing import List, Optional

from ..base import TicketSystemAdapter

logger = logging.getLogger(__name__)


def discover_optional_adapters(package: Optional[ModuleType] = None) -> List[TicketSystemAdapter]:
    """Lädt alle Adapter aus den Modulen des Pakets in stabiler (alphabetischer) Reihenfolge."""
    package = package or sys.modules[__name__]
    found: List[TicketSystemAdapter] = []
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda item: item.name):
        if info.name.startswith(("_", "tests")):
            continue
        try:
            module = importlib.import_module(f"{package.__name__}.{info.name}")
            adapters = list(getattr(module, "ADAPTERS", ()))
        except Exception:  # noqa: BLE001 - ein optionaler Adapter darf den Start nie verhindern
            logger.exception("Optionaler Ticketsystem-Adapter '%s' konnte nicht geladen werden.", info.name)
            continue
        for adapter in adapters:
            if isinstance(adapter, TicketSystemAdapter):
                found.append(adapter)
            else:
                logger.error("Optionales Modul '%s' liefert keinen TicketSystemAdapter: %r", info.name, adapter)
    return found


__all__ = ["discover_optional_adapters"]
