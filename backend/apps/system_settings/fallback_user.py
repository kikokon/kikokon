"""Ersatz-Benutzer, wenn eine Anfrage keine Identität mitbringt (TW-439).

Der Wert kommt aus `SystemSettings.default_username` (Einstellungen → Standard-Benutzer)
statt aus einem fest eingetragenen Namen im Code.
"""
from __future__ import annotations

NEUTRAL_DEFAULT_USERNAME = "admin"


def fallback_display_name() -> str:
    """Anzeigename des Standard-Benutzers aus den Systemeinstellungen."""
    try:
        from .models import SystemSettings

        name = (SystemSettings.get_solo().default_username or "").strip()
    except Exception:  # Datenbank noch nicht migriert o. Ä.: neutral weiterarbeiten
        name = ""
    return name or NEUTRAL_DEFAULT_USERNAME


def fallback_username() -> str:
    """Benutzername (klein geschrieben) des Standard-Benutzers für Abgleiche mit `User.username`."""
    return fallback_display_name().lower()
