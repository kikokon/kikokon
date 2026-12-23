"""Anmeldung und Schreibschutz der API (Phase 7.1)."""
import hmac
import logging
import time
from typing import List, Optional

from django.conf import settings
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from config import write_protection
from config.auth import DEFAULT_DEMO_USERNAME, ROLE_PRECEDENCE, VALID_ROLES, KIKokonAuth, require_roles

logger = logging.getLogger("kikokon.api")
router = Router(tags=["Anmeldung & Schreibschutz"])
FAILED_LOGIN_DELAY_SECONDS = 1.0
ALLOWED_AUTH_MANAGEMENT_ROLES = frozenset({"ADMIN", "ARCHITECT"})


def _require_auth_management_role(request, action: str) -> str:
    """Erlaubt Token- und Schreibschutz-Verwaltung nur für die Rollen ADMIN und ARCHITECT."""
    current_role = KIKokonAuth._normalize_role(getattr(request, "tw_role", ""), default="")
    return require_roles(
        request,
        ALLOWED_AUTH_MANAGEMENT_ROLES,
        f"Nur Administrator oder Architekt dürfen {action} (aktuell: {current_role or 'unbekannt'}).",
    )


class AuthStatusOut(Schema):
    write_protection: bool
    # Notausgang über die Umgebung aktiv (KIKOKON_WRITE_PROTECTION=off)
    forced_off: bool = False
    strict_auth: bool = False
    password_set: bool = False
    authenticated: bool = False
    username: str = ""
    role: str = ""
    via: str = ""


class LoginIn(Schema):
    username: str = Field("", max_length=150)
    role: str = Field("", max_length=32)
    password: str = Field(..., max_length=200)


class ProtectionIn(Schema):
    enabled: bool
    # Neues Schreib-Passwort; beim ersten Einschalten Pflicht
    password: Optional[str] = Field(None, max_length=200)


class TokenIn(Schema):
    name: str = Field("", max_length=80)
    role: str = Field(write_protection.DEFAULT_TOKEN_ROLE, max_length=32)


class TokenOut(Schema):
    id: str
    name: str
    role: str = write_protection.LEGACY_TOKEN_ROLE
    created_at: str = ""
    created_by: str = ""
    # Klartext nur direkt nach dem Erzeugen
    token: Optional[str] = None


def _status(request) -> dict:
    stored = write_protection._read()
    session = write_protection.session_identity(request)
    via, username, role = "", "", ""
    if session is not None:
        identity = KIKokonAuth._resolve_user_identity(
            session["username"],
            fallback_role=KIKokonAuth._normalize_role(session.get("role"), default=""),
        )
        via, username, role = "session", identity["username"], identity["role"]
    else:
        header = request.headers.get("Authorization", "")
        api_key = request.headers.get("X-API-Key", "").strip()
        raw_token = header[7:].strip() if header.startswith("Bearer ") else api_key
        configured_token = getattr(settings, "KIKOKON_API_TOKEN", "")
        if raw_token and configured_token and hmac.compare_digest(raw_token, configured_token):
            via = "token"
            username = (getattr(settings, "KIKOKON_API_TOKEN_USER", "") or "api-token").strip() or "api-token"
            role = KIKokonAuth._normalize_role(
                getattr(settings, "KIKOKON_API_TOKEN_ROLE", "DEVELOPER"),
                default="DEVELOPER",
            )
        elif raw_token:
            entry = write_protection.match_token(raw_token)
            if entry is not None:
                via = "token"
                username = (
                    (entry.get("created_by") or "").strip()
                    or (entry.get("name") or "").strip()
                    or "api-token"
                )
                role = write_protection.token_role(entry)
    from config.profiles import has_capability

    return {
        "write_protection": write_protection.is_enabled(),
        "forced_off": write_protection.forced_off(),
        "strict_auth": has_capability("strict_auth"),
        "password_set": bool(stored["write_password_hash"]),
        "authenticated": bool(via),
        "username": username,
        "role": role,
        "via": via,
    }


@router.get("/status", auth=None, response=AuthStatusOut)
def auth_status(request):
    """Ist der Schreibschutz an, und ist dieser Aufrufer angemeldet? (Ohne Anmeldung lesbar.)"""
    return _status(request)


@router.post("/login", auth=None, response=AuthStatusOut)
def login(request, payload: LoginIn):
    """Meldet den im Umschalter gewählten Benutzer mit dem Schreib-Passwort an (Sitzung im Browser)."""
    if not write_protection.verify_password(payload.password):
        time.sleep(FAILED_LOGIN_DELAY_SECONDS)  # bremst das Durchprobieren
        logger.warning("Fehlgeschlagene Anmeldung für %s", (payload.username or "?")[:60])
        raise HttpError(401, "Das Schreib-Passwort stimmt nicht.")
    requested_role = (payload.role or "").strip().upper()
    if requested_role and requested_role not in VALID_ROLES:
        allowed = ", ".join(ROLE_PRECEDENCE)
        raise HttpError(400, f"Ungültige Rolle '{payload.role}'. Erlaubt sind: {allowed}.")
    identity = KIKokonAuth._resolve_user_identity(
        payload.username,
        fallback_role=requested_role,
    )
    write_protection.start_session(request, identity["username"], identity["role"])
    return _status(request)


@router.post("/logout", auth=None, response=AuthStatusOut)
def logout(request):
    write_protection.end_session(request)
    return _status(request)


@router.post("/protection", response=AuthStatusOut)
def set_protection(request, payload: ProtectionIn):
    """Schaltet den Schreibschutz ein oder aus und setzt bei Bedarf das Schreib-Passwort (nur ADMIN oder ARCHITECT).

    Ist der Schutz schon an, braucht dieser Aufruf selbst eine Anmeldung oder einen Token mit Rolle ADMIN oder ARCHITECT.
    """
    from config.profiles import has_capability

    current_role = _require_auth_management_role(request, "den Schreibschutz verwalten")
    if has_capability("strict_auth"):
        raise HttpError(
            403,
            "Pflichtanmeldung ist durch das Betriebsprofil festgelegt und kann hier nicht gelockert werden.",
        )
    try:
        if payload.password:
            write_protection.set_password(payload.password)
        write_protection.set_enabled(payload.enabled)
    except ValueError as exc:
        raise HttpError(400, str(exc))
    if payload.enabled and write_protection.session_identity(request) is None:
        # Wer einschaltet, ist danach angemeldet – sonst stünde er vor der eigenen Tür
        write_protection.start_session(
            request,
            getattr(request, "tw_username", "") or DEFAULT_DEMO_USERNAME,
            current_role,
        )
    logger.warning(
        "Schreibschutz %s von %s", "eingeschaltet" if payload.enabled else "ausgeschaltet",
        getattr(request, "tw_username", "?"),
    )
    return _status(request)


@router.get("/tokens", response=List[TokenOut])
def list_tokens(request):
    """API-Tokens (ohne Klartext)."""
    return write_protection.list_tokens()


@router.post("/tokens", response=TokenOut)
def create_token(request, payload: TokenIn):
    """Erzeugt einen API-Token mit fest gebundener Rolle für Skripte und KI-Sitzungen (nur ADMIN oder ARCHITECT)."""
    _require_auth_management_role(request, "API-Tokens anlegen")
    try:
        return write_protection.create_token(
            payload.name,
            created_by=getattr(request, "tw_username", ""),
            role=payload.role,
        )
    except ValueError as exc:
        raise HttpError(400, str(exc))


@router.delete("/tokens/{token_id}")
def revoke_token(request, token_id: str):
    """Widerruft einen bestehenden API-Token (nur ADMIN oder ARCHITECT)."""
    _require_auth_management_role(request, "API-Tokens widerrufen")
    if not write_protection.revoke_token(token_id):
        raise HttpError(404, "Diesen Token gibt es nicht.")
    return {"success": True}
