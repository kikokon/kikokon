"""Schreibschutz der API (Phase 7.1).

Im Heimnetz bleibt Lesen offen. Ist der Schutz eingeschaltet, brauchen schreibende Aufrufe eine
Anmeldung (Sitzung im Browser) oder einen API-Token. Eingeschaltet wird er in den Einstellungen mit
einem Schreib-Passwort. Tokens werden nur als Prüfsumme gespeichert.

Notausgang, falls das Passwort verloren ist: `KIKOKON_WRITE_PROTECTION=off` in der Umgebung
oder `python manage.py write_protection --off`.
"""
import hashlib
import hmac
import secrets
import uuid
from typing import Any, Dict, List, Optional

from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from config.legacy_names import get_env

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
MIN_PASSWORD_LENGTH = 8
TOKEN_PREFIX = "tw_"
MAX_TOKENS = 20
DEFAULT_TOKEN_ROLE = "DEVELOPER"
LEGACY_TOKEN_ROLE = "ARCHITECT"
SESSION_USER = "tw_user"
SESSION_ROLE = "tw_role"
# Schreibende Aufrufe, die ohne Anmeldung bleiben: Sie ändern keine Fachdaten und würden sonst
# beim Anmelden selbst im Weg stehen (Fehlermeldungen des Browsers an das Server-Log).
EXEMPT_SUFFIXES = ("/settings/logs/client",)


def _settings():
    from apps.system_settings.models import SystemSettings

    return SystemSettings.get_solo()


def _read() -> Dict[str, Any]:
    """Liest die Schutz-Angaben, ohne die Einstellungen anzulegen (ein Aufruf darf sie nicht initialisieren)."""
    from apps.system_settings.models import SystemSettings

    row = (
        SystemSettings.objects.filter(pk=1)
        .values("write_protection_enabled", "write_password_hash", "api_tokens")
        .first()
    )
    return row or {"write_protection_enabled": False, "write_password_hash": "", "api_tokens": []}


def forced_off() -> bool:
    return get_env("KIKOKON_WRITE_PROTECTION").strip().lower() in ("off", "0", "false", "no")


def is_enabled() -> bool:
    if forced_off():
        return False
    try:
        cfg = _read()
    except Exception:  # Datenbank nicht erreichbar: lieber offen als ausgesperrt (Heimnetz)
        return False
    return bool(cfg["write_protection_enabled"] and cfg["write_password_hash"])


def is_write(request) -> bool:
    return request.method not in SAFE_METHODS


def is_exempt(request) -> bool:
    path = (getattr(request, "path", "") or "").rstrip("/")
    return any(path.endswith(suffix) for suffix in EXEMPT_SUFFIXES)


def verify_password(password: str) -> bool:
    stored = _read()["write_password_hash"]
    return bool(stored) and check_password(password or "", stored)


def set_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Das Schreib-Passwort braucht mindestens {MIN_PASSWORD_LENGTH} Zeichen.")
    cfg = _settings()
    cfg.write_password_hash = make_password(password)
    cfg.save(update_fields=["write_password_hash", "updated_at"])


def set_enabled(enabled: bool) -> None:
    cfg = _settings()
    if enabled and not cfg.write_password_hash:
        raise ValueError("Bitte zuerst ein Schreib-Passwort vergeben.")
    cfg.write_protection_enabled = bool(enabled)
    cfg.save(update_fields=["write_protection_enabled", "updated_at"])


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normalize_token_role(role: Optional[str], *, default: str = DEFAULT_TOKEN_ROLE, strict: bool = False) -> str:
    from config.auth import ROLE_PRECEDENCE, VALID_ROLES

    cleaned = (role or "").strip().upper()
    if not cleaned:
        return default
    if cleaned not in VALID_ROLES:
        if strict:
            allowed = ", ".join(ROLE_PRECEDENCE)
            raise ValueError(f"Ungültige Token-Rolle '{role}'. Erlaubt sind: {allowed}.")
        return default
    return cleaned


def token_role(entry: Dict[str, Any]) -> str:
    """Liest die fest gebundene Rolle eines Token-Eintrags (abwärtskompatibel: Alt-Tokens ohne Feld = ARCHITECT)."""
    return normalize_token_role(entry.get("role"), default=LEGACY_TOKEN_ROLE, strict=False)


def create_token(name: str, created_by: str = "", role: str = DEFAULT_TOKEN_ROLE) -> Dict[str, Any]:
    """Erzeugt einen Token mit fest gebundener Rolle. Der Klartext steht nur in dieser Antwort."""
    cfg = _settings()
    tokens = list(cfg.api_tokens or [])
    if len(tokens) >= MAX_TOKENS:
        raise ValueError(f"Es gibt bereits {MAX_TOKENS} Tokens. Bitte zuerst einen widerrufen.")
    name = (name or "").strip()[:80] or "Token"
    resolved_role = normalize_token_role(role, default=DEFAULT_TOKEN_ROLE, strict=True)
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    entry = {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "role": resolved_role,
        "hash": _digest(token),
        "created_at": timezone.now().isoformat(),
        "created_by": created_by,
    }
    cfg.api_tokens = tokens + [entry]
    cfg.save(update_fields=["api_tokens", "updated_at"])
    return {**public_token(entry), "token": token}


def public_token(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": entry.get("id", ""),
        "name": entry.get("name", ""),
        "role": token_role(entry),
        "created_at": entry.get("created_at", ""),
        "created_by": entry.get("created_by", ""),
    }


def list_tokens() -> List[Dict[str, Any]]:
    return [public_token(e) for e in (_read()["api_tokens"] or [])]


def revoke_token(token_id: str) -> bool:
    cfg = _settings()
    tokens = list(cfg.api_tokens or [])
    kept = [e for e in tokens if e.get("id") != token_id]
    if len(kept) == len(tokens):
        return False
    cfg.api_tokens = kept
    cfg.save(update_fields=["api_tokens", "updated_at"])
    return True


def match_token(token: str) -> Optional[Dict[str, Any]]:
    """Der zum Token gehörende Eintrag (None = unbekannt). Vergleich in konstanter Zeit je Eintrag."""
    if not token or not token.startswith(TOKEN_PREFIX):
        return None
    digest = _digest(token)
    try:
        entries = _read()["api_tokens"] or []
    except Exception:
        return None
    found = None
    for entry in entries:
        if hmac.compare_digest(str(entry.get("hash", "")), digest):
            found = entry
    return found


def session_identity(request) -> Optional[Dict[str, str]]:
    session = getattr(request, "session", None)
    if session is None:
        return None
    try:
        username = session.get(SESSION_USER)
    except Exception:
        return None
    if not username:
        return None
    return {"username": str(username), "role": str(session.get(SESSION_ROLE) or "")}


def start_session(request, username: str, role: str = "") -> None:
    from config.auth import DEFAULT_DEMO_USERNAME

    request.session.cycle_key()  # neue Sitzungs-ID nach der Anmeldung
    request.session[SESSION_USER] = (username or DEFAULT_DEMO_USERNAME).strip()[:150] or DEFAULT_DEMO_USERNAME
    request.session[SESSION_ROLE] = (role or "").strip().upper()[:32]


def end_session(request) -> None:
    session = getattr(request, "session", None)
    if session is not None:
        session.flush()
