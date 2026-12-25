"""Technische Bezeichner von KIKokon und verbliebene Übergänge.

TW-491 (Umbenennung auf KIKokon) ist mit TW-505 abgeschlossen: Umgebungsvariablen heißen nur
noch ``KIKOKON_*``, HTTP-Header nur noch ``X-KIKokon-*``, Images nur noch ``kikokon-*`` und
Prompts schreiben in ``.kikokon/``. Erhalten bleibt nur die Erkennung von Bestandsdaten
(siehe ``HISTORIC_*`` unten, Begründung in docs/TW-491_TECHNISCHE_BEZEICHNER.md Abschnitt 3).

TW-493 (Worker neutral benennen) gilt weiter:

- Umgebungsvariablen ``IMAC_WORKER_*``                       -> ``WORKER_*``
- Profil-/Anbieter-IDs ``imac-claude``/``-agy``/``-gemini``/``-codex`` -> ``worker-*``

Diese Aliase gelten bis ``WORKER_LEGACY_REMOVAL_DATE`` (Anleitung: docs/TW-493_WORKER_NEUTRAL.md).
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger("kikokon.config")

ENV_PREFIX = "KIKOKON_"

# TW-493-Übergang (entfernen ab 2027-06-30): Worker-Variablen hießen nach der Hardware des
# Heimaufbaus. Der neue Name gewinnt, der alte wird gelesen und einmal als veraltet gemeldet.
WORKER_LEGACY_REMOVAL_DATE = "2027-06-30"
WORKER_ENV_NAMES = (
    "WORKER_HOST", "WORKER_PORT", "WORKER_MAC", "WORKER_BROADCAST", "WORKER_TOKEN",
    "WORKER_TOKEN_FILE", "WORKER_BIND", "WORKER_ALLOWED_URLS", "WORKER_URL",
)
LEGACY_WORKER_ENV_PREFIX = "IMAC_"
LEGACY_WORKER_ENV_ALIASES: dict[str, tuple[str, ...]] = {
    name: (LEGACY_WORKER_ENV_PREFIX + name,) for name in WORKER_ENV_NAMES
}
# Alte Aliase je neuem Namen (Reihenfolge = Vorrang nach dem neuen Namen).
LEGACY_ENV_ALIASES: dict[str, tuple[str, ...]] = dict(LEGACY_WORKER_ENV_ALIASES)

# TW-493-Übergang (entfernen ab 2027-06-30): Standard-Profil- und Konzept-Anbieter-IDs.
# Die Datenmigration system_settings/0049 und projects/0063 stellt gespeicherte Werte um;
# Vergleiche laufen über canonical_profile_id(), damit alte IDs aus Läufen, Fragen,
# Brainstorm-Sitzungen, YAML-Importen und API-Aufrufen weiter funktionieren.
LEGACY_PROFILE_IDS: dict[str, str] = {
    "imac-claude": "worker-claude",
    "imac-agy": "worker-agy",
    "imac-gemini": "worker-gemini",
    "imac-codex": "worker-codex",
}

HEADER_PREFIX = "X-KIKokon-"

# Image-Namen der eigenen Anwendung: <präfix>-backend / <präfix>-frontend.
IMAGE_NAME_PREFIX = "kikokon"
# Erkennung von Bestandsdaten (dauerhaft): Builds, Releases und Rollback-Ziele vor DRAFT-31
# tragen Image-Tags unter diesem Namen. Sie bleiben in der Registry liegen und werden weiter als
# eigene Images erkannt (z. B. Teststage-Abgleich in apps/projects/dummy_stage.py). Gebaut und
# gepusht wird nur noch IMAGE_NAME_PREFIX.
HISTORIC_IMAGE_NAME_PREFIX = "ai-taskmanager"
SELF_IMAGE_NAME_PREFIXES = (IMAGE_NAME_PREFIX, HISTORIC_IMAGE_NAME_PREFIX)


def self_image_names(prefix: str | None = None) -> tuple[str, str]:
    """(Backend, Frontend) der eigenen Images für den konfigurierten Präfix.

    Seit TW-505 ist ``kikokon`` der einzige gültige Wert von ``KIKOKON_IMAGE_NAME_PREFIX``; andere
    Werte (auch der historische Name) fallen auf ``kikokon`` zurück, weil die CI nur noch diese
    Images baut und Promotion/Rollback sonst auf nicht vorhandene Tags zeigen würden.
    """
    if prefix is None:
        from django.conf import settings

        prefix = getattr(settings, "SELF_IMAGE_NAME_PREFIX", "") or IMAGE_NAME_PREFIX
    if prefix != IMAGE_NAME_PREFIX:
        if prefix not in _warned:
            _warned.add(prefix)
            logger.warning("KIKOKON_IMAGE_NAME_PREFIX=%s wird ignoriert; es gilt %s.", prefix, IMAGE_NAME_PREFIX)
        prefix = IMAGE_NAME_PREFIX
    return f"{prefix}-backend", f"{prefix}-frontend"


def is_self_image_reference(image: str) -> bool:
    """True, wenn eine Image-Referenz eines der eigenen Images ist (auch historische Tags)."""
    lowered = (image or "").lower()
    return any(f"{p}-backend" in lowered or f"{p}-frontend" in lowered for p in SELF_IMAGE_NAME_PREFIXES)


# Metadaten-Ordner in Anwendungs-Repos (Build-Profil, Gerätesimulator, entfernte Stories).
REPO_META_DIR = ".kikokon"
REPO_META_WRITE_DIR = REPO_META_DIR
# Erkennung von Bestandsdaten (dauerhaft, nur lesend): Anwendungs-Repos, die vor TW-491 aus der
# Jakarta-Vorlage entstanden sind, tragen ihr Build-Profil und Simulator-Szenarien noch unter
# diesem Ordner. Diese Repos liegen außerhalb von KIKokon; der neue Ordner hat immer Vorrang.
HISTORIC_REPO_META_DIR = ".threadweaver"
REPO_META_DIRS = (REPO_META_DIR, HISTORIC_REPO_META_DIR)


_warned: set[str] = set()


def _warn_once(old: str, new: str) -> None:
    if old in _warned:
        return
    _warned.add(old)
    logger.warning(
        "Veralteter Bezeichner %s ist gesetzt; bitte auf %s umstellen (Rückfall bis %s).",
        old,
        new,
        WORKER_LEGACY_REMOVAL_DATE,
    )


def canonical_profile_id(value: Any) -> str:
    """Profil-/Anbieter-ID in Kleinschreibung; alte ``imac-*``-IDs werden auf ``worker-*`` abgebildet."""
    text = str(value or "").strip().lower()
    new = LEGACY_PROFILE_IDS.get(text)
    if new:
        _warn_once(text, new)
        return new
    return text


def same_profile_id(left: Any, right: Any) -> bool:
    """True, wenn zwei Profil-IDs (alt oder neu) dasselbe Profil meinen."""
    a, b = canonical_profile_id(left), canonical_profile_id(right)
    return bool(a) and a == b


def worker_env(name: str, default: str = "", environ: Mapping[str, str] | None = None) -> str:
    """Liest ``WORKER_<name>`` aus der Umgebung, sonst den alten ``IMAC_WORKER_<name>`` (mit Warnung)."""
    import os

    env = os.environ if environ is None else environ
    key = name.upper()
    if not key.startswith("WORKER_"):
        key = "WORKER_" + key
    value = env.get(key)
    if _is_set(value):
        return str(value).strip()
    for old in LEGACY_WORKER_ENV_ALIASES.get(key, ()):
        old_value = env.get(old)
        if _is_set(old_value):
            _warn_once(old, key)
            return str(old_value).strip()
    return default


def legacy_names_for(key: str) -> tuple[str, ...]:
    """Alte Namen zu einem neuen ``KIKOKON_*``-Schlüssel (leer, wenn es keinen gibt)."""
    key = key.upper()
    return tuple(LEGACY_ENV_ALIASES.get(key, ()))


def _is_set(value: Any) -> bool:
    return value is not None and str(value).strip() != ""


def with_legacy_fallback(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """Liefert eine Kopie, in der fehlende Werte aus alten Namen (``LEGACY_ENV_ALIASES``) ergänzt sind.

    Gesetzte neue Namen gewinnen immer. Die alten Schlüssel bleiben in der Kopie erhalten,
    damit Prüfungen auf verbotene Werte (z. B. Secrets als Env) beide Schreibweisen sehen.
    """
    source = dict(data or {})
    result = dict(source)
    for new_key, aliases in LEGACY_ENV_ALIASES.items():
        if _is_set(result.get(new_key)):
            continue
        for alias in aliases:
            if _is_set(source.get(alias)):
                result[new_key] = source[alias]
                _warn_once(alias, new_key)
                break
    return result


def get_env(name: str, default: str = "", environ: Mapping[str, str] | None = None) -> str:
    """Liest ``KIKOKON_<name>`` (oder den vollen Namen) aus der Umgebung."""
    import os

    env = os.environ if environ is None else environ
    key = name.upper()
    if not key.startswith(ENV_PREFIX):
        key = ENV_PREFIX + key
    value = env.get(key)
    if _is_set(value):
        return str(value)
    for old in legacy_names_for(key):
        old_value = env.get(old)
        if _is_set(old_value):
            _warn_once(old, key)
            return str(old_value)
    return default


def request_header(request: Any, name: str, default: str = "") -> str:
    """Liest den Header ``X-KIKokon-<name>`` (TW-505: alte Header werden nicht mehr angenommen)."""
    headers = getattr(request, "headers", None) or {}
    value = headers.get(HEADER_PREFIX + name)
    if value:
        return str(value)
    return default


def request_user(request: Any) -> str:
    """Bequemer Zugriff auf den (nicht authentifizierten) Benutzer-Header, getrimmt."""
    return request_header(request, "User").strip()
