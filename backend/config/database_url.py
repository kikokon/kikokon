"""Auswertung von DATABASE_URL (TW-763), einzige Stelle dafür.

Fehlermeldungen nennen höchstens den Schlüssel einer Zusatzangabe, nie Adresse, Benutzer, Passwort oder Werte.
Sie entstehen außerhalb von ``except``-Blöcken, damit auch die Ausnahmekette nichts davon enthält.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote_to_bytes, urlsplit

from django.core.exceptions import ImproperlyConfigured

_SSL_MODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")
_OPTION_KEYS = ("sslmode", "sslrootcert", "connect_timeout")


def _decode(value: str) -> str:
    """Übersetzt %XX nur, wenn der ganze Wert gültig kodiert ist, sonst bleibt er unverändert.

    So gilt ein Passwort mit einem einzelnen Prozentzeichen im Klartext weiter. Gültig heißt: Auf jedes %
    folgen zwei Hex-Ziffern, und das Ergebnis ist UTF-8 ohne Steuerzeichen.
    """
    if re.search(r"%(?![0-9A-Fa-f]{2})", value):
        return value
    try:
        decoded = unquote_to_bytes(value).decode("utf-8")
    except UnicodeError:  # auch Umgebungswerte, die kein gültiges UTF-8 sind
        return value
    return value if re.search(r"[\x00-\x1f\x7f]", decoded) else decoded


def _split(url: str) -> tuple[Any, int | None] | None:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:  # Der Text der Ausnahme kann Teile des Passworts enthalten.
        return None
    # Ein unkodiertes ? oder # im Passwort verschiebt den Rest der URL in Zusatzangaben oder Fragment.
    return None if parts.fragment or "@" in parts.query else (parts, port)


def _options(query: str) -> dict[str, str | int]:
    options: dict[str, str | int] = {}
    for item in filter(None, query.split("&")):
        raw_key, _, raw_value = item.partition("=")
        key, value = _decode(raw_key), _decode(raw_value.strip())
        if key != "sslrootcert" or not value.strip():
            value = value.strip()  # Ein Dateipfad darf mit einem kodierten Leerzeichen beginnen oder enden.
        if key not in _OPTION_KEYS:
            name = f"'{key}'" if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key) else "mit ungültigem Namen"
            raise ImproperlyConfigured(
                f"DATABASE_URL: unbekannte Zusatzangabe {name}. Erlaubt: {', '.join(_OPTION_KEYS)}."
            )
        if key in options:
            raise ImproperlyConfigured(f"DATABASE_URL: Zusatzangabe '{key}' ist doppelt vorhanden.")
        if not value:
            raise ImproperlyConfigured(f"DATABASE_URL: Zusatzangabe '{key}' ist leer.")
        if key == "sslmode" and value not in _SSL_MODES:
            raise ImproperlyConfigured(f"DATABASE_URL: ungültiger Wert für 'sslmode'. Erlaubt: {', '.join(_SSL_MODES)}.")
        if key == "connect_timeout":
            if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
                raise ImproperlyConfigured("DATABASE_URL: 'connect_timeout' muss eine positive ganze Zahl (Sekunden) sein.")
            options[key] = int(value)
        else:
            options[key] = value
    return options


def database_config(url: str, sqlite_file: Path) -> dict[str, Any]:
    """Liefert den Eintrag für ``DATABASES``; leer oder ``sqlite:`` bedeutet die SQLite-Datei im Datenverzeichnis."""
    if not url or url.lower().startswith("sqlite:"):
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": sqlite_file}
    if not url.startswith(("postgres://", "postgresql://")):
        raise ImproperlyConfigured(
            "DATABASE_URL muss mit postgresql:// oder postgres:// beginnen. Für SQLite den Wert leer lassen."
        )
    split = _split(url)
    if split is None:
        raise ImproperlyConfigured(
            "DATABASE_URL ist keine gültige Adresse. Port prüfen und Sonderzeichen in Benutzer, Passwort und "
            "Zusatzangaben in URL-Schreibweise angeben, zum Beispiel %23 statt #."
        )
    parts, port = split
    config: dict[str, Any] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": parts.path.lstrip("/"),
        "USER": _decode(parts.username or ""),
        "PASSWORD": _decode(parts.password or ""),
        "HOST": parts.hostname or "localhost",
        "PORT": str(port or 5432),
    }
    options = _options(parts.query)
    if options:
        config["OPTIONS"] = options
    return config
