"""Anmeldung, Ersteinrichtung, Benutzerkonten und Schreibschutz der API (Phase 7.1 / TW-565 / TW-566)."""
import logging
import sys
from typing import List, Optional

from django.conf import settings
from django.contrib.auth.models import User
from django.db import DatabaseError, transaction
from django.http import HttpResponse, JsonResponse
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from config import proxy_accounts, write_protection
from config.log_text import one_line
from config.actor import actor_identity, actor_name
from config.auth import KIKokonAuth, PROXY_CHECK_FAILED, ProxyAccessDenied, ROLE_ADMIN, allow_roles, require_roles, role_exempt
from django.middleware.csrf import get_token
from . import installations, login_limit
from .models import SystemSettings

logger = logging.getLogger("kikokon.api")
router = Router(tags=["Anmeldung & Schreibschutz"])
ALLOWED_AUTH_MANAGEMENT_ROLES = ROLE_ADMIN
ADMIN_ONLY_ROLES = ROLE_ADMIN


def _require_auth_management_role(request, action: str) -> str:
    """Erlaubt Token- und Schreibschutz-Verwaltung ausschließlich für die Rolle ADMIN (TW-567)."""
    current_role = KIKokonAuth._normalize_role(getattr(request, "tw_role", ""), default="")
    return require_roles(
        request,
        ALLOWED_AUTH_MANAGEMENT_ROLES,
        f"Nur Administrator (ADMIN) darf {action} (aktuell: {current_role or 'unbekannt'}).",
    )


def _require_admin_account_manager(request, action: str) -> str:
    """Erlaubt die Kontoverwaltung ausschließlich angemeldeten Administratoren (Rolle ADMIN)."""
    if not getattr(request, "tw_authenticated", ""):
        raise HttpError(401, f"Nur ein angemeldetes Admin-Konto darf {action}.")
    current_role = KIKokonAuth._normalize_role(getattr(request, "tw_role", ""), default="")
    return require_roles(
        request,
        ADMIN_ONLY_ROLES,
        f"Nur Administrator (ADMIN) darf {action} (aktuell: {current_role or 'unbekannt'}).",
    )


class InstallationOut(Schema):
    name: str
    url: str


class AuthStatusOut(Schema):
    write_protection: bool
    # Notausgang über die Umgebung aktiv (KIKOKON_WRITE_PROTECTION=off)
    forced_off: bool = False
    strict_auth: bool = False
    # Mindestens ein aktives Admin-Konto mit Passwort vorhanden
    password_set: bool = False
    # TW-565: Ersteinrichtung (Admin-Konto anlegen) noch offen
    setup_required: bool = False
    # True, wenn die Anfrage nicht direkt von 127.0.0.1/::1 kommt und daher den Einrichtungscode braucht
    setup_code_required: bool = False
    admin_username: str = ""
    brand_product_name: str = ""
    brand_logo_data_url: str = ""
    authenticated: bool = False
    username: str = ""
    role: str = ""
    via: str = ""
    # Verständlicher Grund, wenn der Proxy einen Benutzer ohne Zugang meldet
    access_denied: str = ""
    # Nur bei Anmeldung über den Proxy (TW-797), sonst fehlen die Felder in der Antwort
    display_name: Optional[str] = None
    email: Optional[str] = None
    logout_url: Optional[str] = None
    # TW-831: Name der eigenen Organisation und nur jene anderen Installationen, für die die Person berechtigt ist
    organisation: Optional[str] = None
    other_installations: Optional[List[InstallationOut]] = None


class SetupIn(Schema):
    username: str = Field(..., min_length=1, max_length=150)
    password: str = Field(..., min_length=1, max_length=200)
    setup_code: Optional[str] = Field(None, max_length=200)


class LoginIn(Schema):
    """Anmeldung mit eigenem Konto (TW-566). Eine eventuell mitgesendete Rolle wird ignoriert."""

    username: str = Field(..., min_length=1, max_length=150)
    password: str = Field(..., min_length=1, max_length=200)


class ProtectionIn(Schema):
    enabled: bool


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


class AccountOut(Schema):
    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    has_password: bool
    avatar_color: str = "#0d9488"
    last_login: Optional[str] = None
    date_joined: Optional[str] = None
    # Nur im Betrieb hinter einem Anmelde-Proxy (TW-797), sonst fehlen die Felder in der Antwort
    proxy_subject: str = ""
    email: str = ""


class AccountCreateIn(Schema):
    username: str = Field(..., min_length=2, max_length=150)
    password: str = Field(..., min_length=1, max_length=200)
    role: str = Field(write_protection.DEFAULT_TOKEN_ROLE, max_length=32)
    display_name: str = Field("", max_length=150)
    is_active: bool = True


class AccountUpdateIn(Schema):
    role: Optional[str] = Field(None, max_length=32)
    is_active: Optional[bool] = None
    display_name: Optional[str] = Field(None, max_length=150)
    password: Optional[str] = Field(None, max_length=200)
    # Kennung aus der Proxy-Anmeldung, leer löst die Verknüpfung
    proxy_subject: Optional[str] = Field(None, max_length=300)


def _status(request) -> dict:
    from config.profiles import has_capability

    strict_auth = has_capability("strict_auth")
    forced_off = write_protection.forced_off(log_warning=False)

    try:
        stored = write_protection._read()
        has_admin = write_protection.has_admin_account()
        branding = SystemSettings.objects.filter(pk=1).values(
            "brand_product_name", "brand_logo_data_url", "organisation_name", "other_installations",
        ).first() or {}
        organisation_name, other_entries = branding.pop("organisation_name", ""), branding.pop("other_installations", [])
    except Exception as exc:
        logger.error("Auth-Status-Abfrage fehlgeschlagen (Datenbank nicht lesbar – fail closed): %s", type(exc).__name__)
        try:
            named_by_proxy = bool(KIKokonAuth.forwarded_user(request))
        except ProxyAccessDenied:
            named_by_proxy = True
        if named_by_proxy:
            raise ProxyAccessDenied(503, PROXY_CHECK_FAILED) from None
        return {
            "write_protection": not forced_off,
            "forced_off": forced_off,
            "strict_auth": strict_auth,
            "password_set": False,
            "setup_required": False,
            "setup_code_required": False,
            "admin_username": "",
            "authenticated": False,
            "username": "",
            "role": "",
            "via": "",
            "access_denied": "",
        }

    access_denied, elsewhere = "", False
    try:
        identity = KIKokonAuth().authenticated_identity(request)
    except ProxyAccessDenied as exc:
        if exc.status_code == 503:  # vorübergehend: Die Oberfläche behält ihren bisherigen Stand
            raise
        identity = None
        access_denied, elsewhere = str(exc), exc.no_role
    via = request.tw_authenticated if identity else ""
    setup_required = write_protection.is_setup_required()
    setup_code_required = bool(setup_required and not write_protection.is_loopback_request(request))
    if setup_code_required and not stored.get("setup_code_hash"):
        # Falls ohne entrypoint.sh gestartet wurde: einmaligen Einrichtungscode nur auf stderr (Container-Log) ausgeben
        write_protection.ensure_setup_code(rotate=False, stream=sys.stderr)

    proxy_fields, own = {}, getattr(settings, "KIKOKON_PROXY_ORGANISATIONS", ())
    if via == "proxy":
        proxy_fields = {
            "display_name": identity["display_name"],
            "email": identity["email"] or None,
            "logout_url": getattr(settings, "KIKOKON_PROXY_LOGOUT_URL", "") or None,
            "organisation": installations.own_name(organisation_name, own) or None,
        }
    if via == "proxy" or elsewhere:
        roles, rules = KIKokonAuth.proxy_roles_with_parameters(request)
        proxy_fields["other_installations"] = installations.entitled(other_entries, roles, rules, own) or None
    return {
        **proxy_fields,
        "write_protection": write_protection.is_enabled(),
        "forced_off": forced_off,
        "strict_auth": strict_auth,
        "password_set": has_admin,
        "setup_required": setup_required,
        "setup_code_required": setup_code_required,
        "admin_username": stored.get("admin_username", "") if identity and identity["role"] == "ADMIN" else "",
        **branding,
        "authenticated": bool(identity),
        "username": identity["username"] if identity else "",
        "role": identity["role"] if identity else "",
        "via": via,
        "access_denied": access_denied,
    }


@router.get("/status", auth=None, response=AuthStatusOut, exclude_none=True)
@role_exempt("Anmeldestatus, CSRF-Cookie und Erscheinungsbild für Anmeldung und Ersteinrichtung.")
def auth_status(request):
    """Ist der Schreibschutz an, und ist dieser Aufrufer angemeldet? (Ohne Anmeldung lesbar.)"""
    get_token(request)
    return _status(request)


@router.post("/setup", auth=None, response=AuthStatusOut, exclude_none=True)
@role_exempt("Einmalige Ersteinrichtung des Admin-Kontos (Loopback oder Einmal-Code aus Container-Log).")
def initial_setup(request, payload: SetupIn, response: HttpResponse):
    """Ersteinrichtung (TW-565): Admin-Konto mit Passwort anlegen und Schreibschutz aktivieren.

    Lokal (127.0.0.1/::1 ohne fremden Proxy) direkt nutzbar; über Proxy/Netz nur mit dem einmaligen
    Einrichtungscode aus dem Backend-Container-Log. Kann nach Abschluss nicht erneut aufgerufen werden.
    """
    from config.profiles import has_capability

    if has_capability("strict_auth") or getattr(settings, "KIKOKON_API_TOKEN", ""):
        raise HttpError(
            403,
            "Die lokale Ersteinrichtung ist im strikten Anmeldemodus deaktiviert.",
        )
    if write_protection.is_setup_complete():
        raise HttpError(409, "Die Ersteinrichtung wurde bereits abgeschlossen.")

    provided_code = (
        (payload.setup_code or "").strip()
        or request.headers.get("X-KIKokon-Setup-Code", "").strip()
    )
    try:
        if provided_code or not write_protection.is_loopback_request(request):
            reservation = login_limit.reserve(request)
            if isinstance(reservation, JsonResponse):
                return reservation
            if not provided_code:
                logger.warning("Fehlgeschlagene Ersteinrichtung von nicht-lokaler Adresse ohne Einrichtungscode.")
                raise HttpError(
                    403,
                    "Einrichtungscode fehlt. Den einmaligen Code aus dem Backend-Container-Log (docker logs kikokon-backend) angeben.",
                )
            if not write_protection.verify_setup_code(provided_code):
                logger.warning("Fehlgeschlagene Ersteinrichtung: ungültiger Einrichtungscode.")
                raise HttpError(
                    403,
                    "Einrichtungscode ungültig. Den einmaligen Code aus dem Backend-Container-Log verwenden.",
                )
            login_limit.release(reservation)
        created = write_protection.complete_initial_setup(payload.username, payload.password)
        write_protection.start_session(request, created["username"], created["role"])
    except DatabaseError:
        raise HttpError(503, "Ersteinrichtung derzeit nicht möglich. Bitte später erneut versuchen.")
    except write_protection.SetupAlreadyCompletedError as exc:
        raise HttpError(409, str(exc))
    except ValueError as exc:
        raise HttpError(400, str(exc))

    login_limit.remember_device(response, created["id"])
    logger.warning(
        "Ersteinrichtung abgeschlossen: Admin-Konto %s angelegt, Schreibschutz aktiviert.",
        created["username"],
    )
    return _status(request)


@router.post("/login", auth=None, response=AuthStatusOut, exclude_none=True)
@role_exempt("Anmeldung mit eigenem Benutzerkonto und Passwort ohne vorherige Sitzung.")
def login(request, payload: LoginIn, response: HttpResponse):
    """Meldet ein aktives Benutzerkonto mit eigenem Passwort an. Die Rolle kommt fest aus dem Konto."""
    from config.profiles import has_capability

    if has_capability("strict_auth"):  # Die Sitzung zählte ohnehin nicht. So lassen sich hier auch keine Passwörter durchprobieren.
        raise HttpError(403, "Hier gilt nur die Anmeldung über den Anmeldedienst deiner Organisation.")
    try:
        reservation = login_limit.reserve(request, payload.username)
        if isinstance(reservation, JsonResponse):
            return reservation
        account = write_protection.authenticate_account(payload.username, payload.password)
        if account is not None:
            login_limit.release(reservation)
            write_protection.start_session(request, account["username"], account["role"])
    except Exception:
        logger.error("Anmeldung fehlgeschlagen (Datenbank nicht lesbar – fail closed).", exc_info=True)
        raise HttpError(503, "Anmeldung derzeit nicht möglich (Datenbank nicht lesbar).")
    if account is None:
        logger.warning("Fehlgeschlagene Anmeldung für %s", one_line(payload.username, 60) or "?")
        raise HttpError(401, "Benutzername oder Passwort stimmt nicht, oder das Konto ist gesperrt.")
    login_limit.remember_device(response, account["id"])
    return _status(request)


@router.post("/logout", auth=None, response=AuthStatusOut, exclude_none=True)
@role_exempt("Abmeldung zum Beenden einer Browser-Sitzung.")
def logout(request):
    write_protection.end_session(request)
    return _status(request)


@router.post("/protection", response=AuthStatusOut, exclude_none=True)
@allow_roles(ROLE_ADMIN, message="Nur Administrator (ADMIN) darf den Schreibschutz verwalten.")
def set_protection(request, payload: ProtectionIn):
    """Schaltet den Schreibschutz ein oder aus (nur ADMIN; erfordert mindestens ein Admin-Konto)."""
    from config.profiles import has_capability

    _require_auth_management_role(request, "den Schreibschutz verwalten")
    if has_capability("strict_auth"):
        raise HttpError(
            403,
            "Pflichtanmeldung ist durch das Betriebsprofil festgelegt und kann hier nicht gelockert werden.",
        )
    try:
        write_protection.set_enabled(payload.enabled)
    except ValueError as exc:
        raise HttpError(400, str(exc))
    logger.warning(
        "Schreibschutz %s von %s",
        "eingeschaltet" if payload.enabled else "ausgeschaltet",
        actor_name(request) or "?",
    )
    return _status(request)


@router.get("/accounts", response=List[AccountOut], exclude_unset=True)
@allow_roles(ROLE_ADMIN, require_authenticated=True, message="Nur ein angemeldetes Admin-Konto darf Benutzerkonten einsehen.")
def list_accounts(request):
    """Listet alle Benutzerkonten ohne Passwort-Hashes auf (nur angemeldete ADMINs)."""
    _require_admin_account_manager(request, "Benutzerkonten einsehen")
    return write_protection.list_accounts()


@router.post("/accounts", response=AccountOut, exclude_unset=True)
@allow_roles(ROLE_ADMIN, require_authenticated=True, message="Nur ein angemeldetes Admin-Konto darf Benutzerkonten anlegen.")
def create_account(request, payload: AccountCreateIn):
    """Legt ein neues Benutzerkonto mit eigenem gehashtem Passwort und fester Rolle an (nur angemeldete ADMINs)."""
    _require_admin_account_manager(request, "Benutzerkonten anlegen")
    try:
        created = write_protection.create_account(
            payload.username,
            payload.password,
            role=payload.role,
            display_name=payload.display_name,
            is_active=payload.is_active,
        )
    except write_protection.AccountConflictError as exc:
        raise HttpError(409, str(exc))
    except ValueError as exc:
        raise HttpError(400, str(exc))
    logger.warning(
        "Benutzerkonto %s (Rolle %s) angelegt von %s",
        created["username"],
        created["role"],
        actor_name(request) or "?",
    )
    return created


def _link_account(request, account_id: int, subject: str) -> None:
    """Verknüpft ein Konto mit der Kennung aus der Proxy-Anmeldung oder löst die Verknüpfung (TW-797)."""
    user = User.objects.filter(pk=account_id).first()
    if user is None:
        raise LookupError("Dieses Benutzerkonto gibt es nicht.")
    active = getattr(settings, "KIKOKON_PROXY_IDENTITY_HEADERS", False) and request.tw_authenticated == "proxy"
    if active and user.username == actor_identity(request):
        raise ValueError("Die Verknüpfung des eigenen Kontos lässt sich nicht ändern, solange du darüber angemeldet bist.")
    proxy_accounts.set_subject(user, subject)
    logger.warning(
        "Proxy-Kennung von Konto %s %s durch %s", user.username, "gesetzt" if subject.strip() else "entfernt", actor_name(request) or "?"
    )


@router.patch("/accounts/{account_id}", response=AccountOut, exclude_unset=True)
@allow_roles(ROLE_ADMIN, require_authenticated=True, message="Nur ein angemeldetes Admin-Konto darf Benutzerkonten ändern oder sperren.")
def update_account(request, account_id: int, payload: AccountUpdateIn):
    """Ändert Rolle, Sperrstatus, Anzeigename oder Passwort eines Kontos (nur angemeldete ADMINs)."""
    _require_admin_account_manager(request, "Benutzerkonten ändern oder sperren")
    try:
        with transaction.atomic():
            if payload.proxy_subject is not None:
                _link_account(request, account_id, payload.proxy_subject)
            updated = write_protection.update_account(
                account_id,
                role=payload.role,
                is_active=payload.is_active,
                display_name=payload.display_name,
                password=payload.password,
            )
    except LookupError as exc:
        raise HttpError(404, str(exc))
    except proxy_accounts.SubjectConflictError as exc:
        raise HttpError(409, str(exc))
    except ValueError as exc:
        raise HttpError(400, str(exc))
    logger.warning(
        "Benutzerkonto %s (Rolle=%s, aktiv=%s) geändert von %s",
        updated["username"],
        updated["role"],
        updated["is_active"],
        actor_name(request) or "?",
    )
    return updated


@router.get("/tokens", response=List[TokenOut])
@allow_roles(ROLE_ADMIN)
def list_tokens(request):
    """API-Tokens (ohne Klartext)."""
    return write_protection.list_tokens()


@router.post("/tokens", response=TokenOut)
@allow_roles(ROLE_ADMIN, require_authenticated=True, message="Nur ein angemeldetes Admin-Konto darf API-Tokens anlegen.")
def create_token(request, payload: TokenIn):
    """Erzeugt einen API-Token mit fest gebundener Rolle für Skripte und KI-Sitzungen (nie anonym; nur ADMIN)."""
    if not getattr(request, "tw_authenticated", ""):
        raise HttpError(401, "API-Tokens können nur angemeldet angelegt werden.")
    _require_auth_management_role(request, "API-Tokens anlegen")
    try:
        return write_protection.create_token(
            payload.name,
            created_by=actor_identity(request),
            role=payload.role,
        )
    except ValueError as exc:
        raise HttpError(400, str(exc))


@router.delete("/tokens/{token_id}")
@allow_roles(ROLE_ADMIN, require_authenticated=True, message="Nur ein angemeldetes Admin-Konto darf API-Tokens widerrufen.")
def revoke_token(request, token_id: str):
    """Widerruft einen bestehenden API-Token (nie anonym; nur ADMIN)."""
    if not getattr(request, "tw_authenticated", ""):
        raise HttpError(401, "API-Tokens können nur angemeldet widerrufen werden.")
    _require_auth_management_role(request, "API-Tokens widerrufen")
    if not write_protection.revoke_token(token_id):
        raise HttpError(404, "Diesen Token gibt es nicht.")
    return {"success": True}
