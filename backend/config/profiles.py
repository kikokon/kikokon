"""Betriebsprofile und Konfigurationsauflösung mit Vorrangregel (TW-420).

Vorrangregel (höchste zuerst):
    Umgebung (os.environ) > Datei (KIKOKON_CONFIG_FILE, YAML) > Profil > neutraler Standard.

Ohne gesetztes ``KIKOKON_PROFILE`` wird der alte Instanzmodus
(``KIKOKON_INSTANCE_MODE`` / ``INSTANCE_MODE``) zugeordnet:
    - ``local-pc``     -> ``entwicklung``
    - ``raspberry-pi`` -> ``heimserver``
    - ``openshift``    -> ``organisation``

Alte Worker-Schlüssel ``IMAC_WORKER_*`` gelten bis 2027-06-30 als Rückfall für ``WORKER_*``,
siehe ``config.legacy_names`` (TW-493). Die TW-491-Rückfälle sind mit TW-505 entfernt.

Alle Werte in diesem Modul sind strikt neutral (keine privaten IPs, Konten oder Landesinhalte).
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from django.core.exceptions import ImproperlyConfigured

from config import portal_roles

from config.legacy_names import with_legacy_fallback
from config.outbound_http import valid_url

MIN_ORG_SECRET_LENGTH: int = 32
_LOCAL_ONLY_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1", "testserver"})
_INSECURE_SECRET_MARKERS: tuple[str, ...] = (
    "antigravity-dev-insecure-key",  # TW-491-Übergang (entfernen ab 2027-03-31): alter Dev-Schlüssel bleibt unsicher
    "change-me",
    "bitte-durch",
    "django-insecure",
    "placeholder",
    "insecure-key",
    "example-secret",
)

# Bekannte unsichere Standard-Schlüssel früherer Vorlagen; werden nie als DJANGO_SECRET_KEY übernommen.
KNOWN_INSECURE_SECRET_KEYS: frozenset[str] = frozenset({
    "antigravity-dev-insecure-key-for-home-lab-pi-2026",  # TW-491-Übergang (entfernen ab 2027-03-31)
    "change-me-in-production-vault-secret",
    "dev-key-for-local-pc",
})

VALID_PROFILES: tuple[str, ...] = ("entwicklung", "heimserver", "organisation")
DEFAULT_PROFILE: str = "entwicklung"

PROFILE_LABELS: dict[str, str] = {
    "entwicklung": "Entwicklung",
    "heimserver": "Heimserver",
    "organisation": "Organisation",
}

VALID_STAGES: tuple[str, ...] = ("test", "staging", "produktion")
DEFAULT_STAGE: str = "test"

STAGE_LABELS: dict[str, str] = {
    "test": "Test",
    "staging": "Staging",
    "produktion": "Produktion",
}

PROFILE_LOCKED_REASON: str = "durch Profil festgelegt"

INSTANCE_MODE_TO_PROFILE: dict[str, str] = {
    "local-pc": "entwicklung",
    "raspberry-pi": "heimserver",
    "openshift": "organisation",
}

PROFILE_TO_INSTANCE_MODE: dict[str, str] = {
    "entwicklung": "local-pc",
    "heimserver": "raspberry-pi",
    "organisation": "openshift",
}

DEFAULT_INSTANCE_MODE: str = PROFILE_TO_INSTANCE_MODE[DEFAULT_PROFILE]

INSTANCE_MODE_TO_STAGE: dict[str, str] = {
    "local-pc": "test",
    "preview-stage": "test",
    "staging": "staging",
    "raspberry-pi": "produktion",
    "openshift": "produktion",
}

PROFILE_DEFAULT_STAGE: dict[str, str] = {
    "entwicklung": "test",
    "heimserver": "produktion",
    "organisation": "produktion",
}

ROLE_PRECEDENCE = ("ADMIN", "ARCHITECT", "PRODUCT_OWNER", "SECURITY", "OPERATOR", "DEVELOPER")
PROXY_ROLE_SOURCES = ("group", "profile")
PROXY_GROUP_FORMATS = ("plain", "parameters")
PROXY_INPUTS = ("forwarded", "pvp")

# Ebene 4 (niedrigste): Neutrale Standardwerte ohne private Hosts, IPs oder Konten.
NEUTRAL_DEFAULTS: dict[str, Any] = {
    "KIKOKON_STAGE": DEFAULT_STAGE,
    "DJANGO_DEBUG": False,
    "DJANGO_SECRET_KEY": "",
    "REQUIRE_SECRET_KEY": False,
    "STRICT_AUTH": False,
    "ALLOW_HEADER_ROLES": False,
    "SESSION_COOKIE_SECURE": False,
    "CSRF_COOKIE_SECURE": False,
    "CSRF_TRUSTED_ORIGINS": [],
    "SECURE_HSTS_SECONDS": 0,
    "SECURE_HSTS_INCLUDE_SUBDOMAINS": False,
    "SECURE_HSTS_PRELOAD": False,
    "SECURE_PROXY_SSL_HEADER_ENABLED": False,
    "AUTO_MERGE_ENABLED": False,
    "CLI_WORKER_ENABLED": False,
    # Erlaubt Worker im Profil "organisation" (TW-760), in anderen Profilen ohne Wirkung.
    "ORGANISATION_WORKER_ENABLED": False,
    "WOL_ENABLED": False,
    "SECRETS_KEY_FILE_ONLY": False,
    "KIKOKON_SECRETS_KEY_FILE": "",
    "SELF_PROD_TRACKING": False,
    "DJANGO_ALLOWED_HOSTS": ["localhost", "127.0.0.1", "testserver"],
    "DATABASE_URL": "",
    "LANGUAGE_CODE": "de-at",
    "TIME_ZONE": "Europe/Vienna",
    "CORS_ALLOW_ALL_ORIGINS": False,
    "CORS_ALLOWED_ORIGINS": [],
    "KIKOKON_API_TOKEN": "",
    "KIKOKON_API_TOKEN_ROLE": "DEVELOPER",
    "KIKOKON_API_TOKEN_USER": "api-token",
    "KIKOKON_METRICS_TOKEN": "",
    "KIKOKON_SCALING_TOKEN": "",
    "KIKOKON_TRUSTED_PROXIES": [],
    # Datei mit dem Geheimnis, mit dem sich der Anmelde-Proxy zusätzlich zur Adresse ausweist (TW-794)
    "KIKOKON_PROXY_SECRET_FILE": "",
    "KIKOKON_PROXY_GROUP_ROLES": {},
    "KIKOKON_PROXY_ROLE_SOURCE": "profile",
    # Kopfzeilen mit dem Benutzer: X-Forwarded-* oder X-PVP-* eines Portals im R-Profil (TW-830)
    "KIKOKON_PROXY_INPUT": "forwarded",
    # Rollen mit Zusatz in Klammern und die Organisationen, für die diese Installation da ist (TW-829)
    "KIKOKON_PROXY_GROUP_FORMAT": "plain",
    "KIKOKON_PROXY_ORGANISATIONS": "",
    # Der Proxy setzt X-Forwarded-Subject, -Name und -Email selbst und verwirft sie aus dem Browser (TW-797)
    "KIKOKON_PROXY_IDENTITY_HEADERS": False,
    "KIKOKON_PROXY_CREATE_ACCOUNTS": False,
    "KIKOKON_PROXY_LOGOUT_URL": "",
    "KIKOKON_IMAGE_NAME_PREFIX": "kikokon",
    "WEBHOOK_SECRET": "",
    "WEBHOOK_SECRET_OPTIONAL": False,
    "WORKER_HOST": "",
    "WORKER_PORT": 8099,
    "WORKER_MAC": "",
    "WORKER_BROADCAST": "",
    "WORKER_TOKEN": "",
    "WORKER_ALLOWED_URLS": [],
    "LITELLM_BASE_URL": "http://litellm:4000/v1",
    "LITELLM_ALLOWED_URLS": [],
    "LITELLM_DEFAULT_MODEL": "bedrock/anthropic.claude-3-5-sonnet",
    "LITELLM_AUDIT_MODEL": "",
    "CONCEPT_INVENTORY_GIT_URL": "",
    "OLLAMA_BASE_URL": "",
    "OLLAMA_DEFAULT_MODEL": "llama3:latest",
    "WATCHTOWER_API_URL": "",
    "WATCHTOWER_API_TOKEN": "",
    "WATCHTOWER_IMAGES": [],
    "DEPLOY_ALLOWED_HOSTS": [],
    "PI_DIAGNOSE_URL": "",
    "PI_DIAGNOSE_TOKEN": "",
    "RELEASE_DEPLOY_TARGETS": "{}",
    "RELEASE_DEPLOY_TOKEN": "",
    "TEST_DEPLOY_TRIGGER_URLS": [],
    "DEPLOY_TRIGGER_WAIT_SECONDS": 4.0,
    # Leer = forgejo. Prüfung in apps.git_server.config, ein Fehler stoppt den Start nicht.
    "GIT_SERVER": "",
    "GITHUB_API_BASE_URL": "",
    "GITHUB_API_TOKEN": "",
    "FORGEJO_BASE_URL": "",
    "FORGEJO_API_TOKEN": "",
    "REGISTRY_BASE_URL": "",
    "REGISTRY_NAMESPACE": "",
    "REGISTRY_USERNAME": "",
    "REGISTRY_TOKEN": "",
    "REGISTRY_ALLOWED_HOSTS": [],
}

# Ebene 3: Die drei Betriebsprofile als reine Daten (nur neutrale Profilwerte).
PROFILES: dict[str, dict[str, Any]] = {
    "entwicklung": {
        "KIKOKON_STAGE": "test",
        "DJANGO_ALLOWED_HOSTS": ["localhost", "127.0.0.1", "testserver"],
        "CORS_ALLOWED_ORIGINS": [
            "http://localhost:3000",
            "http://localhost:5173",
            "http://127.0.0.1:3000",
        ],
        "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
        "DEPLOY_ALLOWED_HOSTS": ["localhost", "127.0.0.1"],
        "REQUIRE_SECRET_KEY": False,
        "STRICT_AUTH": False,
        "ALLOW_HEADER_ROLES": True,
        "SESSION_COOKIE_SECURE": False,
        "CSRF_COOKIE_SECURE": False,
        "SECURE_HSTS_SECONDS": 0,
        "SECURE_HSTS_INCLUDE_SUBDOMAINS": False,
        "SECURE_PROXY_SSL_HEADER_ENABLED": False,
        "AUTO_MERGE_ENABLED": True,
        "CLI_WORKER_ENABLED": True,
        "WOL_ENABLED": True,
        "SECRETS_KEY_FILE_ONLY": False,
        "SELF_PROD_TRACKING": False,
    },
    "heimserver": {
        "KIKOKON_STAGE": "produktion",
        "DJANGO_ALLOWED_HOSTS": ["localhost", "127.0.0.1", "testserver"],
        "CORS_ALLOWED_ORIGINS": [
            "http://localhost:3000",
            "http://localhost:5173",
            "http://127.0.0.1:3000",
        ],
        "DEPLOY_ALLOWED_HOSTS": ["watchtower"],
        "REQUIRE_SECRET_KEY": False,
        "STRICT_AUTH": False,
        "ALLOW_HEADER_ROLES": True,
        "SESSION_COOKIE_SECURE": False,
        "CSRF_COOKIE_SECURE": False,
        "SECURE_HSTS_SECONDS": 0,
        "SECURE_HSTS_INCLUDE_SUBDOMAINS": False,
        "SECURE_PROXY_SSL_HEADER_ENABLED": False,
        "AUTO_MERGE_ENABLED": True,
        "CLI_WORKER_ENABLED": True,
        "WOL_ENABLED": True,
        "SECRETS_KEY_FILE_ONLY": False,
        "SELF_PROD_TRACKING": True,
    },
    "organisation": {
        "KIKOKON_STAGE": "produktion",
        "DJANGO_ALLOWED_HOSTS": [],
        "CORS_ALLOWED_ORIGINS": [],
        "OLLAMA_BASE_URL": "",
        "DEPLOY_ALLOWED_HOSTS": [],
        "REQUIRE_SECRET_KEY": True,
        "STRICT_AUTH": True,
        "KIKOKON_PROXY_ROLE_SOURCE": "group",
        "ALLOW_HEADER_ROLES": False,
        "SESSION_COOKIE_SECURE": True,
        "CSRF_COOKIE_SECURE": True,
        # HSTS gilt für den ganzen Host und lässt sich im Browser kaum zurücknehmen. Hinter einem Portal gehört er nicht KIKokon.
        "SECURE_HSTS_SECONDS": 0,
        "SECURE_HSTS_INCLUDE_SUBDOMAINS": False,
        "SECURE_PROXY_SSL_HEADER_ENABLED": True,
        "AUTO_MERGE_ENABLED": False,
        "CLI_WORKER_ENABLED": False,
        "WOL_ENABLED": False,
        "SECRETS_KEY_FILE_ONLY": True,
        "SELF_PROD_TRACKING": False,
    },
}


def _legacy_instance_mode(env: Mapping[str, str]) -> str:
    env = with_legacy_fallback(env)
    for key in ("KIKOKON_INSTANCE_MODE", "INSTANCE_MODE"):
        val = (env.get(key) or "").strip()
        if val:
            return val
    return ""


def load_config_file(path: str | Path | None) -> dict[str, Any]:
    """Lädt eine private YAML-Konfigurationsdatei ausschließlich mit ``yaml.safe_load``."""
    raw_path = str(path or "").strip()
    if not raw_path:
        return {}

    file_path = Path(raw_path)
    if not file_path.is_file():
        raise ImproperlyConfigured(
            f"Konfigurationsdatei KIKOKON_CONFIG_FILE nicht gefunden: {raw_path}"
        )

    try:
        content = file_path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(content)
    except (OSError, yaml.YAMLError) as exc:
        raise ImproperlyConfigured(
            f"Konfigurationsdatei KIKOKON_CONFIG_FILE konnte nicht sicher geladen werden: {exc}"
        ) from exc

    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ImproperlyConfigured(
            "Konfigurationsdatei KIKOKON_CONFIG_FILE muss ein YAML-Mapping (Schlüssel: Wert) enthalten."
        )

    normalized: dict[str, Any] = {}
    for key, value in parsed.items():
        norm_key = str(key).strip().upper()
        if norm_key and value is not None:
            normalized[norm_key] = value
    return with_legacy_fallback(normalized)


def _validate_profile(name: str) -> str:
    profile = name.strip().lower()
    if profile not in PROFILES:
        allowed = ", ".join(VALID_PROFILES)
        raise ImproperlyConfigured(
            f"Unbekanntes Betriebsprofil KIKOKON_PROFILE={name!r}. Erlaubt: {allowed}."
        )
    return profile


def resolve_profile(
    environ: Mapping[str, str] | None = None,
    file_data: Mapping[str, Any] | None = None,
) -> str:
    """Bestimmt das aktive Profil (Umgebung > Datei > alter Instanzmodus > Standard)."""
    env = with_legacy_fallback(os.environ if environ is None else environ)
    raw_env_profile = (env.get("KIKOKON_PROFILE") or "").strip()
    if raw_env_profile:
        return _validate_profile(raw_env_profile)

    file_data = with_legacy_fallback(file_data) if file_data else file_data
    if file_data:
        raw_file_profile = file_data.get("KIKOKON_PROFILE") or file_data.get("PROFILE")
        if raw_file_profile is not None and str(raw_file_profile).strip():
            return _validate_profile(str(raw_file_profile))

    legacy_mode = _legacy_instance_mode(env).lower()
    if legacy_mode in INSTANCE_MODE_TO_PROFILE:
        return INSTANCE_MODE_TO_PROFILE[legacy_mode]

    return DEFAULT_PROFILE


def _validate_stage(name: str) -> str:
    stage = name.strip().lower()
    if stage not in VALID_STAGES:
        allowed = ", ".join(VALID_STAGES)
        raise ImproperlyConfigured(
            f"Unbekannte Stufe KIKOKON_STAGE={name!r}. Erlaubt: {allowed}."
        )
    return stage


def resolve_stage(
    environ: Mapping[str, str] | None = None,
    file_data: Mapping[str, Any] | None = None,
    *,
    profile: str | None = None,
    explicit_profile: bool = False,
) -> str:
    """Bestimmt die aktive Stufe (Umgebung > Datei > alter Instanzmodus > Profil > Standard)."""
    env = with_legacy_fallback(os.environ if environ is None else environ)
    raw_env_stage = (env.get("KIKOKON_STAGE") or "").strip()
    if raw_env_stage:
        return _validate_stage(raw_env_stage)

    file_data = with_legacy_fallback(file_data) if file_data else file_data
    if file_data:
        raw_file_stage = file_data.get("KIKOKON_STAGE") or file_data.get("STAGE")
        if raw_file_stage is not None and str(raw_file_stage).strip():
            return _validate_stage(str(raw_file_stage))

    legacy_mode = _legacy_instance_mode(env).lower()
    if legacy_mode in INSTANCE_MODE_TO_STAGE:
        if not explicit_profile or legacy_mode not in INSTANCE_MODE_TO_PROFILE:
            return INSTANCE_MODE_TO_STAGE[legacy_mode]

    effective_profile = profile or resolve_profile(environ=env, file_data=file_data)
    return PROFILE_DEFAULT_STAGE.get(effective_profile, DEFAULT_STAGE)


class ResolvedConfig:
    """Aufgelöste Konfiguration mit Vorrangregel: Umgebung > Datei > Profil > neutraler Standard."""

    def __init__(
        self,
        *,
        profile: str,
        stage: str = DEFAULT_STAGE,
        instance_mode: str,
        environ: Mapping[str, str],
        file_data: Mapping[str, Any],
        explicit_profile: bool = False,
    ) -> None:
        self.profile = profile
        self.stage = stage
        self.instance_mode = instance_mode
        self.explicit_profile = explicit_profile
        self._env = {str(k).strip().upper(): v for k, v in environ.items()}
        self._file_data = dict(file_data)
        self._profile_data = PROFILES[profile]

    def has_capability(self, capability: str) -> bool:
        """Prüft eine boolesche Profilfähigkeit nach Vorrangregel."""
        return self.get_bool(capability.strip().upper(), False)

    def _resolve(self, key: str, default: Any = None) -> tuple[str | None, Any]:
        norm_key = key.strip().upper()

        # 1. Umgebung (leere/Whitespace-Werte gelten als nicht gesetzt, z. B. ${VAR:-} in Compose)
        if norm_key in self._env:
            env_val = self._env[norm_key]
            if env_val is not None and str(env_val).strip() != "":
                return "env", env_val

        # 2. Private YAML-Datei
        if norm_key in self._file_data and self._file_data[norm_key] is not None:
            return "file", deepcopy(self._file_data[norm_key])

        # 3. Betriebsprofil; der Schalter für Worker in Organisationen ändert nur diese eine Vorgabe (TW-760)
        if (
            norm_key == "CLI_WORKER_ENABLED"
            and self.profile == "organisation"
            and self.get_bool("ORGANISATION_WORKER_ENABLED")
        ):
            return "profile", True
        if norm_key in self._profile_data and self._profile_data[norm_key] is not None:
            return "profile", deepcopy(self._profile_data[norm_key])

        # 4. Neutraler Standard
        if norm_key in NEUTRAL_DEFAULTS:
            return "default", deepcopy(NEUTRAL_DEFAULTS[norm_key])

        return None, default

    def source_of(self, key: str) -> str | None:
        """Liefert die wirksame Ebene ('env' | 'file' | 'profile' | 'default' | None)."""
        source, _ = self._resolve(key)
        return source

    def get(self, key: str, default: Any = None) -> Any:
        _, value = self._resolve(key, default=default)
        return value

    def get_str(self, key: str, default: str = "") -> str:
        val = self.get(key, default)
        if val is None:
            return default
        return str(val).strip()

    def get_bool(self, key: str, default: bool = False) -> bool:
        val = self.get(key, default)
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        if isinstance(val, str):
            return val.strip().lower() in ("true", "1", "yes")
        return bool(val)

    def get_float(self, key: str, default: float = 0.0) -> float:
        val = self.get(key, default)
        if val is None or val == "":
            return default
        return float(val)

    def get_int(self, key: str, default: int = 0) -> int:
        val = self.get(key, default)
        if val is None or val == "":
            return default
        return int(val)

    def get_list(self, key: str, default: list[str] | None = None, *, lowercase: bool = False) -> list[str]:
        val = self.get(key, default if default is not None else [])
        if val is None:
            items: list[str] = []
        elif isinstance(val, (list, tuple)):
            items = [str(item).strip() for item in val if str(item).strip()]
        else:
            items = [item.strip() for item in str(val).split(",") if item.strip()]
        if lowercase:
            return [item.lower() for item in items]
        return items

    def get_json_str(self, key: str, default: str = "{}") -> str:
        val = self.get(key, default)
        if isinstance(val, (dict, list)):
            return json.dumps(val)
        if val is None or str(val).strip() == "":
            return default
        return str(val)


def load_config(
    environ: Mapping[str, str] | None = None,
    config_file: str | Path | None = None,
) -> ResolvedConfig:
    """Lädt Betriebsprofil, optionale YAML-Datei und Umgebungsvariablen nach Vorrangregel."""
    env = with_legacy_fallback(os.environ if environ is None else environ)
    effective_file = config_file if config_file is not None else env.get("KIKOKON_CONFIG_FILE", "")
    file_data = load_config_file(effective_file)

    explicit_profile = bool(
        (env.get("KIKOKON_PROFILE") or "").strip()
        or str(file_data.get("KIKOKON_PROFILE") or file_data.get("PROFILE") or "").strip()
    )
    profile = resolve_profile(environ=env, file_data=file_data)
    stage = resolve_stage(
        environ=env,
        file_data=file_data,
        profile=profile,
        explicit_profile=explicit_profile,
    )

    if explicit_profile:
        instance_mode = PROFILE_TO_INSTANCE_MODE[profile]
    else:
        instance_mode = _legacy_instance_mode(env) or PROFILE_TO_INSTANCE_MODE[profile]

    return ResolvedConfig(
        profile=profile,
        stage=stage,
        instance_mode=instance_mode,
        environ=env,
        file_data=file_data,
        explicit_profile=explicit_profile,
    )


def _overridden_setting_keys(settings_obj: Any) -> set[str]:
    from django.conf import UserSettingsHolder

    keys: set[str] = set()
    current = getattr(settings_obj, "_wrapped", settings_obj)
    while isinstance(current, UserSettingsHolder):
        keys.update(k for k in current.__dict__ if k.isupper())
        current = current.default_settings
    return keys


def active_profile(settings_obj: Any = None) -> str:
    """Liefert das aktuell wirksame Betriebsprofil (inkl. Legacy-Override-Kompatibilität)."""
    from django.conf import settings as django_settings

    s = django_settings if settings_obj is None else settings_obj
    overridden = _overridden_setting_keys(s)

    if "KIKOKON_PROFILE" in overridden:
        raw = str(getattr(s, "KIKOKON_PROFILE", DEFAULT_PROFILE) or "").strip().lower()
        return raw if raw in PROFILES else DEFAULT_PROFILE

    if "INSTANCE_MODE" in overridden:
        legacy = str(getattr(s, "INSTANCE_MODE", "") or "").strip().lower()
        if legacy in INSTANCE_MODE_TO_PROFILE:
            return INSTANCE_MODE_TO_PROFILE[legacy]
        return DEFAULT_PROFILE

    raw = str(getattr(s, "KIKOKON_PROFILE", DEFAULT_PROFILE) or "").strip().lower()
    return raw if raw in PROFILES else DEFAULT_PROFILE


def active_stage(settings_obj: Any = None) -> str:
    """Liefert die aktuell wirksame Stufe ('test' | 'staging' | 'produktion')."""
    from django.conf import settings as django_settings

    s = django_settings if settings_obj is None else settings_obj
    overridden = _overridden_setting_keys(s)

    if "KIKOKON_STAGE" in overridden:
        raw = str(getattr(s, "KIKOKON_STAGE", DEFAULT_STAGE) or "").strip().lower()
        return raw if raw in VALID_STAGES else DEFAULT_STAGE

    if "KIKOKON_PROFILE" in overridden:
        return PROFILE_DEFAULT_STAGE.get(active_profile(s), DEFAULT_STAGE)

    if "INSTANCE_MODE" in overridden:
        legacy = str(getattr(s, "INSTANCE_MODE", "") or "").strip().lower()
        if legacy in INSTANCE_MODE_TO_STAGE:
            return INSTANCE_MODE_TO_STAGE[legacy]
        return DEFAULT_STAGE

    raw = str(getattr(s, "KIKOKON_STAGE", DEFAULT_STAGE) or "").strip().lower()
    return raw if raw in VALID_STAGES else DEFAULT_STAGE


def profile_instance_mode(settings_obj: Any = None) -> str:
    """Liefert den abgeleiteten Legacy-Instanzmodus für Statusantworten."""
    return PROFILE_TO_INSTANCE_MODE.get(active_profile(settings_obj), DEFAULT_INSTANCE_MODE)


def is_production_stage(settings_obj: Any = None) -> bool:
    """True, wenn die aktive Stufe 'produktion' ist."""
    return active_stage(settings_obj) == "produktion"


def has_capability(capability: str, *, settings_obj: Any = None) -> bool:
    """Prüft eine Profilfähigkeit (z. B. 'strict_auth', 'self_prod_tracking', 'require_secret_key')."""
    from django.conf import settings as django_settings

    s = django_settings if settings_obj is None else settings_obj
    key = capability.strip().upper()
    overridden = _overridden_setting_keys(s)

    if key in overridden:
        return bool(getattr(s, key, False))

    if "KIKOKON_PROFILE" in overridden or "INSTANCE_MODE" in overridden:
        profile = active_profile(s)
        profile_val = PROFILES.get(profile, {}).get(key)
        if profile_val is not None:
            return bool(profile_val)
        return bool(NEUTRAL_DEFAULTS.get(key, False))

    if hasattr(s, key):
        return bool(getattr(s, key))

    profile = active_profile(s)
    profile_val = PROFILES.get(profile, {}).get(key)
    if profile_val is not None:
        return bool(profile_val)
    return bool(NEUTRAL_DEFAULTS.get(key, False))


def parse_proxy_group_roles(raw: object, group_format: str = "plain") -> tuple[dict[str, str], int]:
    """Liest die Zuordnung Gruppe -> Rolle (YAML, JSON oder "gruppe=ROLLE,...") und zählt unbrauchbare Einträge."""
    text = "" if raw is None else str(raw).strip()
    if isinstance(raw, dict):
        pairs = list(raw.items())
    elif text.startswith("{"):
        try:
            pairs = list(json.loads(text).items())
        except ValueError:
            return {}, 1
    elif group_format == "parameters":
        pairs = portal_roles.split_short_form(text)
    else:
        pairs = [entry.partition("=")[::2] for entry in text.split(",") if entry.strip()]

    mapping: dict[str, str] = {}
    unusable = 0
    for group, role in pairs:
        group, role = str(group).strip(), str(role).strip().upper()
        if group and role in ROLE_PRECEDENCE and (group_format != "parameters" or _is_readable_rule(group)):
            mapping[group] = role
        else:
            unusable += 1
    return mapping, unusable


def _is_readable_rule(group: str) -> bool:
    try:
        portal_roles.parse_rule(group)
    except portal_roles.UnreadableRoles:
        return False
    return True


def resolve_proxy_group_format(config: ResolvedConfig) -> str:
    """Schreibweise der Gruppen: ``plain`` (ganzer Text) oder ``parameters`` (Rolle mit Zusatz in Klammern)."""
    group_format = config.get_str("KIKOKON_PROXY_GROUP_FORMAT").strip().lower() or "plain"
    if group_format in PROXY_GROUP_FORMATS:
        return group_format
    if not config.get_list("KIKOKON_TRUSTED_PROXIES"):
        return "plain"  # ohne Proxy wirkungslos
    raise ImproperlyConfigured("KIKOKON_PROXY_GROUP_FORMAT muss 'plain' oder 'parameters' sein.")


def resolve_proxy_organisations(config: ResolvedConfig) -> tuple[tuple[str, str], ...]:
    """Organisationen, für die Rollen mit Zusatz hier gelten. Fehlende Angaben brechen den Start ab, statt alle zuzulassen."""
    if not config.get_list("KIKOKON_TRUSTED_PROXIES"):
        return ()  # ohne Proxy wirkungslos
    group_format = resolve_proxy_group_format(config)
    name = "KIKOKON_PROXY_ORGANISATIONS"
    try:
        organisations = portal_roles.parse_organisations(config.get(name))
    except portal_roles.UnreadableRoles:
        raise ImproperlyConfigured(
            f"{name} ist nicht lesbar (erwartet: SCHLUESSEL=WERT, mehrere durch Komma getrennt). {portal_roles.STAR_HINT}"
        ) from None
    if group_format != "parameters":
        if organisations:
            raise ImproperlyConfigured(f"{name} wirkt nur mit KIKOKON_PROXY_GROUP_FORMAT=parameters.")
        return ()
    if not organisations:
        raise ImproperlyConfigured(f"KIKOKON_PROXY_GROUP_FORMAT=parameters braucht {name}, z. B. OKZ=TEST-01.")
    if not parse_proxy_group_roles(config.get("KIKOKON_PROXY_GROUP_ROLES"), group_format)[0]:
        raise ImproperlyConfigured("KIKOKON_PROXY_GROUP_FORMAT=parameters braucht eine gültige Rolle in KIKOKON_PROXY_GROUP_ROLES.")
    if resolve_proxy_role_source(config) != "group":
        raise ImproperlyConfigured("KIKOKON_PROXY_GROUP_FORMAT=parameters braucht KIKOKON_PROXY_ROLE_SOURCE=group.")
    return organisations


def resolve_proxy_role_source(config: ResolvedConfig) -> str:
    """Liest den Vorrang der Rolle bei Proxy-Anmeldung. Unklare Angaben brechen den Start nur mit Proxy ab."""
    source = config.get_str("KIKOKON_PROXY_ROLE_SOURCE").lower()
    if not config.get_list("KIKOKON_TRUSTED_PROXIES"):
        return source if source in PROXY_ROLE_SOURCES else "group"  # ohne Proxy wirkungslos
    if source not in PROXY_ROLE_SOURCES:
        raise ImproperlyConfigured("KIKOKON_PROXY_ROLE_SOURCE muss 'group' oder 'profile' sein.")
    roles, unusable = parse_proxy_group_roles(config.get("KIKOKON_PROXY_GROUP_ROLES"), resolve_proxy_group_format(config))
    # Eine unbrauchbare Zuordnung darf nicht still dazu führen, dass wieder das Profil entscheidet.
    if source == "group" and unusable and not roles:
        raise ImproperlyConfigured(
            "KIKOKON_PROXY_GROUP_ROLES enthält keine gültige Rolle (erwartet: JSON oder \"gruppe=ROLLE,...\"; "
            f"Rollen: {', '.join(ROLE_PRECEDENCE)})."
        )
    return source


def _read_proxy_secret(config: ResolvedConfig) -> tuple[str, str]:
    """Liefert Geheimnis und Fehlertext. Der Text nennt nur die Variable, nie Inhalt oder Pfad."""
    if not config.get_list("KIKOKON_TRUSTED_PROXIES"):
        return "", ""  # ohne Proxy wirkungslos
    name = "KIKOKON_PROXY_SECRET_FILE"
    path = config.get_str(name)
    if not path:
        if config.profile != "organisation":
            return "", ""  # Übergang: nur die Adresse zählt, dazu eine Warnung beim Start
        return "", (
            f"{name} fehlt: Mit KIKOKON_TRUSTED_PROXIES muss sich der Anmelde-Proxy im Profil 'organisation' zusätzlich mit "
            "einem Geheimnis aus einer Datei ausweisen (docs/installation/organisation.md, Abschnitt 6). "
            "Ohne Anmelde-Proxy KIKOKON_TRUSTED_PROXIES leeren."
        )
    try:
        secret = Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return "", f"{name} verweist auf keine lesbare Textdatei."
    # Ein Komma verbände zwei gleiche Header, Leerraum ginge auf dem Weg verloren.
    usable = re.fullmatch(r"[!-+\--~]+", secret) and not (secret.startswith("<") and secret.endswith(">"))
    if not usable or _is_weak_or_placeholder_secret(secret):
        return "", (
            f"{name}: Die Datei braucht genau eine Zeile mit mindestens {MIN_ORG_SECRET_LENGTH} zufälligen Zeichen, "
            "ohne Leerzeichen, Komma, Umlaute oder Platzhalter."
        )
    return secret, ""


def resolve_proxy_secret(config: ResolvedConfig) -> str:
    """Liest das Geheimnis des Anmelde-Proxys. Ein unbrauchbares bricht den Start ab, statt nur die Adresse zu prüfen."""
    secret, error = _read_proxy_secret(config)
    if error:
        raise ImproperlyConfigured(error)
    return secret


def resolve_proxy_input(config: ResolvedConfig, secret: str) -> str:
    """Welche Kopfzeilen den Benutzer nennen. ``pvp`` verlangt immer Geheimnis und Rollen mit Zusatz."""
    if not config.get_list("KIKOKON_TRUSTED_PROXIES"):
        return "forwarded"  # ohne Proxy wirkungslos
    source = config.get_str("KIKOKON_PROXY_INPUT").strip().lower() or "forwarded"
    if source not in PROXY_INPUTS:
        raise ImproperlyConfigured("KIKOKON_PROXY_INPUT muss 'forwarded' oder 'pvp' sein.")
    if source == "pvp" and not secret:
        raise ImproperlyConfigured("KIKOKON_PROXY_INPUT=pvp braucht das Geheimnis der Brücke aus KIKOKON_PROXY_SECRET_FILE.")
    if source == "pvp" and resolve_proxy_group_format(config) != "parameters":
        raise ImproperlyConfigured("KIKOKON_PROXY_INPUT=pvp braucht KIKOKON_PROXY_GROUP_FORMAT=parameters.")
    return source


def resolve_proxy_identity_headers(config: ResolvedConfig, secret: str, source: str = "forwarded") -> bool:
    """Schalter für Kennung, Name und E-Mail. Ohne Geheimnis könnte sie jeder von einer eingetragenen Adresse vorgeben."""
    if source == "pvp":
        return True  # Das Portal nennt die Kennung immer, resolve_proxy_input hat das Geheimnis geprüft
    if not config.get_list("KIKOKON_TRUSTED_PROXIES"):
        return False
    if config.get_str("KIKOKON_PROXY_IDENTITY_HEADERS").lower() not in ("", "true", "1", "yes", "false", "0", "no", "off"):
        # Ein Tippfehler schaltete die Prüfung der Kennung sonst still ab.
        raise ImproperlyConfigured("KIKOKON_PROXY_IDENTITY_HEADERS muss true oder false sein.")
    if not config.get_bool("KIKOKON_PROXY_IDENTITY_HEADERS"):
        return False
    if not secret:
        raise ImproperlyConfigured("KIKOKON_PROXY_IDENTITY_HEADERS braucht das Geheimnis des Proxys aus KIKOKON_PROXY_SECRET_FILE.")
    return True


def _is_safe_logout_url(url: str) -> bool:
    if url.startswith("/"):
        return bool(_PLAIN_URL.fullmatch(url)) and not url.startswith("//")
    return is_safe_address(url, ("localhost", "127.0.0.1", "::1"))


_PLAIN_URL = re.compile(r"[!-\[\]-~]+")  # sichtbares ASCII ohne umgekehrten Schrägstrich


def is_safe_address(url: str, http_hosts: tuple[str, ...] = ("localhost",)) -> bool:
    """Vollständige Adresse ohne Zugangsdaten: ``https://``, ``http://`` nur für ``http_hosts``."""
    if not _PLAIN_URL.fullmatch(url):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - löst bei einem ungültigen Port ValueError aus
    except ValueError:
        return False
    if not host or "@" in parts.netloc:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and host in http_hosts)


def resolve_proxy_logout_url(config: ResolvedConfig) -> str:
    """Abmeldeadresse des Proxys. Sie kommt nur aus der Konfiguration, nie aus einer Anfrage."""
    url = config.get_str("KIKOKON_PROXY_LOGOUT_URL").strip()
    if not url or not config.get_list("KIKOKON_TRUSTED_PROXIES"):
        return ""  # ohne Proxy wirkungslos
    if not _is_safe_logout_url(url):
        raise ImproperlyConfigured(
            "KIKOKON_PROXY_LOGOUT_URL muss mit https:// oder einem einzelnen / beginnen (http:// nur für localhost) und darf "
            "weder Zugangsdaten noch Leerzeichen enthalten."
        )
    return url


def proxy_role_source(settings_obj: Any = None) -> str:
    """Wirksamer Vorrang der Rolle bei Proxy-Anmeldung: 'group' oder 'profile'."""
    from django.conf import settings as django_settings

    s = django_settings if settings_obj is None else settings_obj
    key = "KIKOKON_PROXY_ROLE_SOURCE"
    overridden = _overridden_setting_keys(s)
    if key not in overridden and ("KIKOKON_PROFILE" in overridden or "INSTANCE_MODE" in overridden):
        return PROFILES[active_profile(s)].get(key, NEUTRAL_DEFAULTS[key])
    return getattr(s, key, NEUTRAL_DEFAULTS[key])


def organisation_hint(variable: str) -> str:
    """Zusatz für Fehlermeldungen: nennt im Profil „organisation“ die zu prüfende Variable, nie ihren Wert."""
    return f" Bitte {variable} prüfen." if active_profile() == "organisation" else ""


def _is_weak_or_placeholder_secret(value: str, *, min_length: int = MIN_ORG_SECRET_LENGTH) -> bool:
    cleaned = (value or "").strip()
    if len(cleaned) < min_length:
        return True
    lowered = cleaned.lower()
    return any(marker in lowered for marker in _INSECURE_SECRET_MARKERS)


def _validate_secrets_key_file_for_organisation(config: ResolvedConfig, env: Mapping[str, str], errors: list[str]) -> None:
    env_secret = str(env.get("KIKOKON_SECRETS_KEY") or "").strip()
    file_secret = str(config._file_data.get("KIKOKON_SECRETS_KEY") or "").strip()
    if env_secret or file_secret:
        errors.append(
            "KIKOKON_SECRETS_KEY darf im Profil 'organisation' nicht als Umgebungsvariable oder in der YAML-Konfiguration gesetzt sein; "
            "bitte ausschließlich KIKOKON_SECRETS_KEY_FILE (eingebundenes Secret oder Vault-Agent) verwenden."
        )

    if not config.get_bool("SECRETS_KEY_FILE_ONLY"):
        errors.append("SECRETS_KEY_FILE_ONLY muss im Profil 'organisation' aktiviert (True) bleiben.")

    key_file_raw = config.get_str("KIKOKON_SECRETS_KEY_FILE")
    if not key_file_raw:
        errors.append(
            f"KIKOKON_SECRETS_KEY_FILE fehlt: im Profil 'organisation' muss der Pfad zu einer Schlüsseldatei "
            f"(mind. {MIN_ORG_SECRET_LENGTH} Zeichen) angegeben werden."
        )
        return

    key_path = Path(key_file_raw)
    if not key_path.is_file():
        errors.append(
            f"KIKOKON_SECRETS_KEY_FILE verweist auf keine lesbare Datei: {key_file_raw}"
        )
        return

    try:
        content = key_path.read_text(encoding="utf-8")
    except OSError as exc:
        errors.append(f"KIKOKON_SECRETS_KEY_FILE konnte nicht gelesen werden ({key_file_raw}): {exc}")
        return

    keys = [line.strip() for line in content.splitlines() if line.strip()]
    if not keys:
        errors.append(
            f"KIKOKON_SECRETS_KEY_FILE ({key_file_raw}) ist leer; erwartet wird mindestens ein Schlüssel "
            f"mit mindestens {MIN_ORG_SECRET_LENGTH} Zeichen."
        )
        return

    for idx, key in enumerate(keys, start=1):
        if _is_weak_or_placeholder_secret(key, min_length=MIN_ORG_SECRET_LENGTH):
            errors.append(
                f"KIKOKON_SECRETS_KEY_FILE ({key_file_raw}, Zeile {idx}) enthält einen zu kurzen oder unsicheren Platzhalter-Schlüssel "
                f"(mindestens {MIN_ORG_SECRET_LENGTH} zufällige Zeichen erforderlich)."
            )


def _validate_workers_for_organisation(config: ResolvedConfig, errors: list[str]) -> None:
    """Worker nur mit Schalter, Token und freigegebenen Adressen. Die Meldungen enthalten nie einen Wert."""
    if config.get_str("ORGANISATION_WORKER_ENABLED").lower() not in ("true", "1", "yes", "false", "0", "no"):
        errors.append("ORGANISATION_WORKER_ENABLED enthält einen unbekannten Wert (erlaubt: True oder False).")
        return
    if not config.get_bool("CLI_WORKER_ENABLED"):
        return
    if not config.get_bool("ORGANISATION_WORKER_ENABLED"):
        errors.append(
            "CLI_WORKER_ENABLED muss im Profil 'organisation' deaktiviert (False) sein. "
            "Worker lassen sich nur mit ORGANISATION_WORKER_ENABLED=True bewusst einschalten."
        )
        return
    token = config.get_str("WORKER_TOKEN")
    if _is_weak_or_placeholder_secret(token) or (token.startswith("<") and token.endswith(">")):
        errors.append(
            f"WORKER_TOKEN fehlt oder ist unsicher (mindestens {MIN_ORG_SECRET_LENGTH} zufällige Zeichen, kein Platzhalter)."
        )
    addresses = config.get_list("WORKER_ALLOWED_URLS")
    if not addresses:
        errors.append("WORKER_ALLOWED_URLS fehlt: mindestens eine freigegebene Worker-Adresse muss konfiguriert sein.")
    elif not all(valid_url(address) for address in addresses):
        errors.append(
            "WORKER_ALLOWED_URLS enthält eine ungültige Adresse "
            "(erwartet: http:// oder https:// mit Host, ohne Zugangsdaten)."
        )


def validate_startup_config(
    config: ResolvedConfig,
    *,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Prüft beim Start alle Pflichtwerte und Sicherheitsvorgaben im Profil „organisation“.

    Bricht mit ``ImproperlyConfigured`` und klarer Meldung ab, sobald ein Pflichtwert fehlt
    oder unsicher konfiguriert ist. Für die Profile ``entwicklung`` und ``heimserver`` greift
    diese strenge Startprüfung nicht.
    """
    if config.profile != "organisation":
        return

    env = config._env if environ is None else with_legacy_fallback({str(k).strip().upper(): v for k, v in environ.items()})
    errors: list[str] = []

    # 1. Debug-Modus muss aus sein
    if config.get_bool("DJANGO_DEBUG"):
        errors.append("DJANGO_DEBUG muss im Profil 'organisation' deaktiviert (False) sein.")

    # 2. Django Secret Key
    secret_key = config.get_str("DJANGO_SECRET_KEY")
    if _is_weak_or_placeholder_secret(secret_key, min_length=MIN_ORG_SECRET_LENGTH):
        errors.append(
            f"DJANGO_SECRET_KEY fehlt oder ist unsicher (mindestens {MIN_ORG_SECRET_LENGTH} zufällige Zeichen, kein Platzhalter)."
        )

    # 3. Erlaubte Hosts (explizit, kein '*', nicht nur localhost)
    allowed_hosts = config.get_list("DJANGO_ALLOWED_HOSTS", lowercase=True)
    if not allowed_hosts:
        errors.append("DJANGO_ALLOWED_HOSTS fehlt: mindestens ein expliziter Hostname muss konfiguriert sein.")
    elif "*" in allowed_hosts or "lan" in allowed_hosts:
        errors.append("DJANGO_ALLOWED_HOSTS darf im Profil 'organisation' keinen Platzhalter ('*' oder 'lan') enthalten.")
    elif all(host in _LOCAL_ONLY_HOSTS for host in allowed_hosts):
        errors.append(
            "DJANGO_ALLOWED_HOSTS darf im Profil 'organisation' nicht nur lokale Adressen (localhost/127.0.0.1/testserver) enthalten."
        )

    # 4. Pflichtanmeldung & keine Rollen aus Headern
    if not config.get_bool("STRICT_AUTH"):
        errors.append("STRICT_AUTH muss im Profil 'organisation' aktiviert (True) sein.")
    if config.get_bool("ALLOW_HEADER_ROLES"):
        errors.append("ALLOW_HEADER_ROLES muss im Profil 'organisation' deaktiviert (False) sein.")

    trusted_proxies = config.get_list("KIKOKON_TRUSTED_PROXIES")
    api_token = config.get_str("KIKOKON_API_TOKEN")
    if not trusted_proxies and not api_token:
        errors.append(
            "Authentifizierungsquelle fehlt: im Profil 'organisation' muss mindestens KIKOKON_TRUSTED_PROXIES "
            "oder KIKOKON_API_TOKEN sicher konfiguriert sein."
        )
    for entry in trusted_proxies:
        try:
            net = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            errors.append(f"KIKOKON_TRUSTED_PROXIES enthält eine ungültige IP/CIDR-Angabe: {entry!r}.")
            continue
        if net.prefixlen == 0:
            errors.append(
                f"KIKOKON_TRUSTED_PROXIES darf im Profil 'organisation' kein offenes Netz ({entry!r}) enthalten."
            )
    _, proxy_secret_error = _read_proxy_secret(config)
    if proxy_secret_error:
        errors.append(proxy_secret_error)
    if api_token and _is_weak_or_placeholder_secret(api_token, min_length=MIN_ORG_SECRET_LENGTH):
        errors.append(
            f"KIKOKON_API_TOKEN ist zu kurz oder ein Platzhalter (mindestens {MIN_ORG_SECRET_LENGTH} zufällige Zeichen)."
        )
    token_role = config.get_str("KIKOKON_API_TOKEN_ROLE").strip().upper()
    if token_role and token_role not in ROLE_PRECEDENCE:
        errors.append(f"KIKOKON_API_TOKEN_ROLE enthält keine bekannte Rolle (möglich: {', '.join(ROLE_PRECEDENCE)}).")

    # 5. Sichere Cookies & HSTS
    if not config.get_bool("SESSION_COOKIE_SECURE"):
        errors.append("SESSION_COOKIE_SECURE muss im Profil 'organisation' aktiviert (True) sein.")
    if not config.get_bool("CSRF_COOKIE_SECURE"):
        errors.append("CSRF_COOKIE_SECURE muss im Profil 'organisation' aktiviert (True) sein.")
    try:
        hsts_seconds = config.get_int("SECURE_HSTS_SECONDS", 0)
    except (TypeError, ValueError):
        hsts_seconds = -1
    if hsts_seconds < 0:
        errors.append("SECURE_HSTS_SECONDS muss eine Dauer in Sekunden sein (0 = aus).")

    # 6. CORS
    if config.get_bool("CORS_ALLOW_ALL_ORIGINS"):
        errors.append("CORS_ALLOW_ALL_ORIGINS muss im Profil 'organisation' deaktiviert (False) sein.")
    for key in ("CORS_ALLOWED_ORIGINS", "CSRF_TRUSTED_ORIGINS"):
        for origin in config.get_list(key):
            if not origin.lower().startswith("https://"):
                errors.append(f"{key} darf im Profil 'organisation' nur HTTPS-Origins enthalten (gefunden: {origin!r}).")

    # 7. Webhook-Secret
    if config.get_bool("WEBHOOK_SECRET_OPTIONAL"):
        errors.append("WEBHOOK_SECRET_OPTIONAL muss im Profil 'organisation' deaktiviert (False) sein.")
    webhook_secret = config.get_str("WEBHOOK_SECRET")
    if _is_weak_or_placeholder_secret(webhook_secret, min_length=MIN_ORG_SECRET_LENGTH):
        errors.append(
            f"WEBHOOK_SECRET fehlt oder ist unsicher (mindestens {MIN_ORG_SECRET_LENGTH} zufällige Zeichen, kein Platzhalter)."
        )

    # 8. Automatischer Merge und Wake-on-LAN müssen aus sein, Worker nur bewusst eingeschaltet
    if config.get_bool("AUTO_MERGE_ENABLED"):
        errors.append("AUTO_MERGE_ENABLED muss im Profil 'organisation' deaktiviert (False) sein.")
    _validate_workers_for_organisation(config, errors)
    if config.get_bool("WOL_ENABLED"):
        errors.append("WOL_ENABLED muss im Profil 'organisation' deaktiviert (False) sein.")

    # 9. Schlüssel für gespeicherte Zugangsdaten ausschließlich aus Datei
    _validate_secrets_key_file_for_organisation(config, env, errors)

    if errors:
        bullet_list = "\n- ".join(errors)
        raise ImproperlyConfigured(
            "Start im Betriebsprofil 'organisation' abgebrochen – fehlende oder unsichere Konfiguration:\n"
            f"- {bullet_list}"
        )


def tracks_running_prod_commit(settings_obj: Any = None) -> bool:
    """True, wenn das Profil Selbst-Prod-Tracking unterstützt und die Stufe 'produktion' aktiv ist."""
    return has_capability("SELF_PROD_TRACKING", settings_obj=settings_obj) and is_production_stage(settings_obj)


def profile_settings_info(settings_obj: Any = None) -> dict[str, Any]:
    """Liefert eine geheimnisfreie Zusammenfassung von Profil, Stufe und gesperrten Werten (TW-425)."""
    from django.conf import settings as django_settings

    s = django_settings if settings_obj is None else settings_obj
    profile = active_profile(s)
    stage = active_stage(s)
    locked_settings: list[dict[str, Any]] = []
    locked_fields: dict[str, str] = {}

    def _add_lock(key: str, label: str, value: str, setting_field: str | None = None) -> None:
        locked_settings.append(
            {
                "key": key,
                "label": label,
                "value": value,
                "reason": PROFILE_LOCKED_REASON,
                "setting_field": setting_field,
            }
        )

    strict_auth = has_capability("strict_auth", settings_obj=s)
    auto_merge_allowed = has_capability("auto_merge_enabled", settings_obj=s)
    cli_worker_allowed = has_capability("cli_worker_enabled", settings_obj=s)
    wol_allowed = has_capability("wol_enabled", settings_obj=s)

    if profile == "organisation":
        _add_lock("DJANGO_DEBUG", "Debug-Modus", "Deaktiviert")
        _add_lock("STRICT_AUTH", "Pflichtanmeldung", "Aktiv (nur vertrauter Proxy oder API-Token)", "write_protection")
        _add_lock("ALLOW_HEADER_ROLES", "Rollen aus HTTP-Headern", "Deaktiviert")
        _add_lock(
            "AUTO_MERGE_ENABLED",
            "Automatischer Merge im Release-Lauf",
            "Deaktiviert (nur manuelle Prüfung)",
            "release_auto_merge_enabled",
        )
        if not cli_worker_allowed:
            _add_lock("CLI_WORKER_ENABLED", "Entfernte CLI-Worker", "Deaktiviert", "worker_host")
        _add_lock("WOL_ENABLED", "Wake-on-LAN", "Deaktiviert")
        _add_lock("SECRETS_KEY_FILE_ONLY", "Schlüssel für Zugangsdaten", "Nur aus Schlüsseldatei")
        _add_lock("SESSION_COOKIE_SECURE", "Sichere Session- und CSRF-Cookies", "Aktiv (HTTPS)")
        _add_lock("CORS_ALLOW_ALL_ORIGINS", "CORS-Freigabe", "Nur explizite HTTPS-Origins")
        _add_lock("WEBHOOK_SECRET_OPTIONAL", "Webhook-Signatur", "Verpflichtend")
    else:
        if strict_auth:
            _add_lock("STRICT_AUTH", "Pflichtanmeldung", "Aktiv", "write_protection")
        if not auto_merge_allowed:
            _add_lock(
                "AUTO_MERGE_ENABLED",
                "Automatischer Merge im Release-Lauf",
                "Deaktiviert",
                "release_auto_merge_enabled",
            )
        if not cli_worker_allowed:
            _add_lock("CLI_WORKER_ENABLED", "Entfernte CLI-Worker", "Deaktiviert", "worker_host")
        if not wol_allowed:
            _add_lock("WOL_ENABLED", "Wake-on-LAN", "Deaktiviert")

    if not auto_merge_allowed:
        locked_fields["release_auto_merge_enabled"] = PROFILE_LOCKED_REASON
    if not cli_worker_allowed:
        locked_fields["worker_host"] = PROFILE_LOCKED_REASON
        locked_fields["worker_idle_threshold_minutes"] = PROFILE_LOCKED_REASON
        locked_fields["ai_worker_profiles"] = PROFILE_LOCKED_REASON
        locked_fields["ai_worker_routes"] = PROFILE_LOCKED_REASON
    if strict_auth:
        locked_fields["write_protection"] = PROFILE_LOCKED_REASON

    return {
        "profile": profile,
        "profile_label": PROFILE_LABELS.get(profile, profile),
        "stage": stage,
        "stage_label": STAGE_LABELS.get(stage, stage),
        "locked_settings": locked_settings,
        "locked_fields": locked_fields,
    }
