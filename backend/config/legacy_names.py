"""Übergang von alten technischen Bezeichnern auf KIKokon (TW-491).

Neue Namen haben immer Vorrang. Alte Namen werden für mindestens ein Release weiter
akzeptiert und beim ersten Gebrauch einmal als veraltet protokolliert:

- Umgebungsvariablen und YAML-Schlüssel ``THREADWEAVER_*``  -> ``KIKOKON_*``
- Instanzmodus ``THREADWEAVER_INSTANCE_MODE`` / ``ANTIGRAVITY_INSTANCE_MODE`` -> ``KIKOKON_INSTANCE_MODE``
- HTTP-Header ``X-ThreadWeaver-*``                          -> ``X-KIKokon-*``

TW-491-Übergang: Die alten Namen werden frühestens am ``LEGACY_REMOVAL_DATE`` in einem
eigenen Task entfernt (Anleitung: docs/TW-491_TECHNISCHE_BEZEICHNER.md).

TW-493 (Worker neutral benennen) ergänzt:

- Umgebungsvariablen ``IMAC_WORKER_*``                       -> ``WORKER_*``
- Profil-/Anbieter-IDs ``imac-claude``/``-agy``/``-gemini``/``-codex`` -> ``worker-*``

Diese Aliase gelten bis ``WORKER_LEGACY_REMOVAL_DATE`` (Anleitung: docs/TW-493_WORKER_NEUTRAL.md).
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger("kikokon.config")

LEGACY_REMOVAL_DATE = "2027-03-31"

ENV_PREFIX = "KIKOKON_"
# TW-491-Übergang (entfernen ab 2027-03-31): alter Präfix als Rückfall.
LEGACY_ENV_PREFIX = "THREADWEAVER_"
# Alte Aliase ohne gemeinsamen Präfix (Reihenfolge = Vorrang nach dem neuen Namen).
# TW-491-Übergang (entfernen ab 2027-03-31).
LEGACY_ENV_ALIASES: dict[str, tuple[str, ...]] = {
    "KIKOKON_INSTANCE_MODE": ("THREADWEAVER_INSTANCE_MODE", "ANTIGRAVITY_INSTANCE_MODE"),
}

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
LEGACY_ENV_ALIASES.update(LEGACY_WORKER_ENV_ALIASES)
_REMOVAL_DATES: dict[str, str] = {name: WORKER_LEGACY_REMOVAL_DATE for name in WORKER_ENV_NAMES}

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
_REMOVAL_DATES.update({new: WORKER_LEGACY_REMOVAL_DATE for new in LEGACY_PROFILE_IDS.values()})

HEADER_PREFIX = "X-KIKokon-"
# TW-491-Übergang (entfernen ab 2027-03-31): alter Header wird angenommen, nie mehr gesendet
# (Ausnahme: Backend -> Worker sendet beide, solange ältere Worker-Agenten laufen können).
LEGACY_HEADER_PREFIX = "X-ThreadWeaver-"

# Image-Namen der eigenen Anwendung: <präfix>-backend / <präfix>-frontend.
IMAGE_NAME_PREFIX = "kikokon"
# TW-491-Übergang (entfernen ab 2027-03-31): Die CI pusht beide Namen parallel. Laufende Stacks
# verwenden den alten Namen, bis der PO den Portainer-Stack umstellt und dabei
# KIKOKON_IMAGE_NAME_PREFIX=kikokon setzt (Anleitung in docs/TW-491_TECHNISCHE_BEZEICHNER.md).
LEGACY_IMAGE_NAME_PREFIX = "ai-taskmanager"
IMAGE_NAME_PREFIXES = (IMAGE_NAME_PREFIX, LEGACY_IMAGE_NAME_PREFIX)


def self_image_names(prefix: str | None = None) -> tuple[str, str]:
    """(Backend, Frontend) der eigenen Images für den konfigurierten Präfix."""
    if prefix is None:
        from django.conf import settings

        prefix = getattr(settings, "SELF_IMAGE_NAME_PREFIX", "") or LEGACY_IMAGE_NAME_PREFIX
    if prefix not in IMAGE_NAME_PREFIXES:
        prefix = LEGACY_IMAGE_NAME_PREFIX
    return f"{prefix}-backend", f"{prefix}-frontend"


def is_self_image_reference(image: str) -> bool:
    """True, wenn eine Image-Referenz eines der eigenen Images (alter oder neuer Name) ist."""
    lowered = (image or "").lower()
    return any(f"{p}-backend" in lowered or f"{p}-frontend" in lowered for p in IMAGE_NAME_PREFIXES)


# Metadaten-Ordner in Anwendungs-Repos (Build-Profil, Gerätesimulator, entfernte Stories).
# Gelesen werden beide Ordner, der neue hat Vorrang.
REPO_META_DIR = ".kikokon"
# TW-491-Übergang (entfernen ab 2027-03-31): Prompts und Vorlagen schreiben weiter in den alten
# Ordner, bis alle Worker-Agenten den neuen lesen; danach auf REPO_META_DIR umstellen.
LEGACY_REPO_META_DIR = ".threadweaver"
REPO_META_DIRS = (REPO_META_DIR, LEGACY_REPO_META_DIR)
REPO_META_WRITE_DIR = LEGACY_REPO_META_DIR


_warned: set[str] = set()


def _warn_once(old: str, new: str) -> None:
    if old in _warned:
        return
    _warned.add(old)
    logger.warning(
        "Veralteter Bezeichner %s ist gesetzt; bitte auf %s umstellen (Rückfall bis %s).",
        old,
        new,
        _REMOVAL_DATES.get(new, LEGACY_REMOVAL_DATE),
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
    names: list[str] = []
    if key.startswith(ENV_PREFIX):
        names.append(LEGACY_ENV_PREFIX + key[len(ENV_PREFIX):])
    names.extend(LEGACY_ENV_ALIASES.get(key, ()))
    return tuple(names)


def _is_set(value: Any) -> bool:
    return value is not None and str(value).strip() != ""


def with_legacy_fallback(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """Liefert eine Kopie, in der fehlende ``KIKOKON_*``-Werte aus alten Namen ergänzt sind.

    Gesetzte neue Namen gewinnen immer. Die alten Schlüssel bleiben in der Kopie erhalten,
    damit Prüfungen auf verbotene Werte (z. B. Secrets als Env) beide Schreibweisen sehen.
    """
    source = dict(data or {})
    result = dict(source)
    for raw_key, value in source.items():
        key = str(raw_key)
        if not key.upper().startswith(LEGACY_ENV_PREFIX) or not _is_set(value):
            continue
        new_key = ENV_PREFIX + key[len(LEGACY_ENV_PREFIX):].upper()
        if not _is_set(result.get(new_key)):
            result[new_key] = value
            _warn_once(key, new_key)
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
    """Liest ``KIKOKON_<name>`` (oder vollen neuen Namen) mit Rückfall auf den alten Namen."""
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
    """Liest ``X-KIKokon-<name>`` und fällt auf ``X-ThreadWeaver-<name>`` zurück."""
    headers = getattr(request, "headers", None) or {}
    value = headers.get(HEADER_PREFIX + name)
    if value:
        return str(value)
    legacy = headers.get(LEGACY_HEADER_PREFIX + name)
    if legacy:
        _warn_once(LEGACY_HEADER_PREFIX + name, HEADER_PREFIX + name)
        return str(legacy)
    return default


def request_user(request: Any) -> str:
    """Bequemer Zugriff auf den (nicht authentifizierten) Benutzer-Header, getrimmt."""
    return request_header(request, "User").strip()
