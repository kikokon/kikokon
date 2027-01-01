"""Schreibschutz der API und Konten-Authentifizierung (Phase 7.1 / TW-565 / TW-566).

Im Heimnetz bleibt Lesen offen. Ist der Schutz eingeschaltet, brauchen schreibende Aufrufe eine
Anmeldung mit eigenem Benutzerkonto (Name + eigenes gehashtes Passwort; feste Rolle aus dem
Konto) oder einen API-Token. Tokens werden nur als Prüfsumme gespeichert.

Ist die Datenbank nicht lesbar, sperrt KIKokon schreibende Aufrufe vorsorglich ab (fail closed).
Notausgang: `KIKOKON_WRITE_PROTECTION=off` in der Umgebung (schreibt eine deutliche Warnung ins
Log) oder lokal im Container `python manage.py write_protection --off` / `--unlock <benutzername>`.
"""
import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import uuid
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.contrib.auth.hashers import UNUSABLE_PASSWORD_PREFIX, check_password, make_password
from django.db import transaction
from django.db.models import Q
from django.middleware.csrf import rotate_token
from django.utils import timezone

from config.legacy_names import get_env

logger = logging.getLogger(__name__)

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
MIN_PASSWORD_LENGTH = 8
TOKEN_PREFIX = "tw_"
MAX_TOKENS = 20
DEFAULT_TOKEN_ROLE = "DEVELOPER"
LEGACY_TOKEN_ROLE = "ARCHITECT"
SESSION_USER = "tw_user"
SESSION_ROLE = "tw_role"
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@+-]{2,150}$")
# Schreibende Aufrufe, die ohne Anmeldung bleiben: Sie ändern keine Fachdaten und würden sonst
# beim Anmelden selbst im Weg stehen (Fehlermeldungen des Browsers an das Server-Log).
EXEMPT_SUFFIXES = ("/settings/logs/client",)
DEFAULT_AVATAR_BY_ROLE = {
    "ADMIN": "#4b5563",
    "ARCHITECT": "#dc2626",
    "PRODUCT_OWNER": "#0d9488",
    "DEVELOPER": "#16a34a",
    "OPERATOR": "#d97706",
    "SECURITY": "#9333ea",
}
_DUMMY_PASSWORD_HASH = make_password(secrets.token_urlsafe(24))


class SetupAlreadyCompletedError(ValueError):
    """Wird geworfen, wenn die Ersteinrichtung bereits abgeschlossen wurde."""


class AccountConflictError(ValueError):
    """Wird geworfen, wenn ein Benutzername bereits vergeben ist."""


def _settings():
    from apps.system_settings.models import SystemSettings

    return SystemSettings.get_solo()


def _read() -> Dict[str, Any]:
    """Liest die Schutz-Angaben, ohne die Einstellungen anzulegen (ein Aufruf darf sie nicht initialisieren)."""
    from apps.system_settings.models import SystemSettings

    row = (
        SystemSettings.objects.filter(pk=1)
        .values(
            "write_protection_enabled",
            "write_password_hash",
            "api_tokens",
            "admin_username",
            "setup_code_hash",
        )
        .first()
    )
    return row or {
        "write_protection_enabled": True,
        "write_password_hash": "",
        "api_tokens": [],
        "admin_username": "",
        "setup_code_hash": "",
    }


def _parse_ip(raw_ip: str):
    cleaned = (raw_ip or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("[") and "]" in cleaned:
        cleaned = cleaned[1:cleaned.index("]")]
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip


def is_loopback_request(request) -> bool:
    """True nur, wenn REMOTE_ADDR Loopback (127.0.0.1/::1) ist und keine fremde Proxy-Client-IP vorliegt."""
    meta = getattr(request, "META", None) or {}
    remote_ip = _parse_ip(meta.get("REMOTE_ADDR") or "")
    if remote_ip is None or not remote_ip.is_loopback:
        return False

    headers = getattr(request, "headers", None) or {}
    forwarded_for = (headers.get("X-Forwarded-For") or meta.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if forwarded_for:
        parts = [part.strip() for part in forwarded_for.split(",") if part.strip()]
        if not parts:
            return False
        for part in parts:
            ip = _parse_ip(part)
            if ip is None or not ip.is_loopback:
                return False

    real_ip = (headers.get("X-Real-IP") or meta.get("HTTP_X_REAL_IP") or "").strip()
    if real_ip:
        ip = _parse_ip(real_ip)
        if ip is None or not ip.is_loopback:
            return False

    return True


def _log_forced_off_warning() -> None:
    logger.warning(
        "SICHERHEITSHINWEIS: KIKOKON_WRITE_PROTECTION=off ist aktiv – der API-Schreibschutz ist per "
        "Umgebungsvariable abgeschaltet. Nur vorübergehend als Notausgang verwenden und danach sofort entfernen."
    )


def forced_off(*, log_warning: bool = True) -> bool:
    is_off = get_env("KIKOKON_WRITE_PROTECTION").strip().lower() in ("off", "0", "false", "no")
    if is_off and log_warning:
        _log_forced_off_warning()
    return is_off


def warn_if_forced_off() -> bool:
    """Protokolliert beim Start eine deutliche Warnung, falls KIKOKON_WRITE_PROTECTION=off gesetzt ist."""
    return forced_off(log_warning=True)


def _account_role(user) -> str:
    from config.auth import KIKokonAuth

    profile = getattr(user, "profile", None)
    if profile is not None:
        role = KIKokonAuth._normalize_role(getattr(profile, "role", ""), default="")
        if role:
            return role
    return "ADMIN" if getattr(user, "is_superuser", False) else "DEVELOPER"


def _account_display_name(user) -> str:
    profile = getattr(user, "profile", None)
    if profile is not None and (profile.display_name or "").strip():
        return profile.display_name.strip()
    return user.username


def _serialize_account(user) -> Dict[str, Any]:
    profile = getattr(user, "profile", None)
    role = _account_role(user)
    avatar_color = (
        (profile.avatar_color or "").strip()
        if profile is not None and (profile.avatar_color or "").strip()
        else DEFAULT_AVATAR_BY_ROLE.get(role, "#0d9488")
    )
    # Nur im Betrieb hinter einem Anmelde-Proxy (TW-797). Ohne ihn bleibt die Antwort der API unverändert.
    proxy_fields = (
        {"proxy_subject": getattr(profile, "proxy_subject", None) or "", "email": user.email}
        if getattr(settings, "KIKOKON_TRUSTED_PROXIES", None)
        else {}
    )
    return {
        **proxy_fields,
        "id": user.id,
        "username": user.username,
        "display_name": _account_display_name(user),
        "role": role,
        "is_active": bool(user.is_active),
        "has_password": bool(user.has_usable_password()),
        "avatar_color": avatar_color,
        "last_login": user.last_login.isoformat() if user.last_login else None,
        "date_joined": user.date_joined.isoformat() if user.date_joined else None,
    }


def _active_admin_users_qs():
    from django.contrib.auth.models import User

    return (
        User.objects.select_related("profile")
        .filter(is_active=True)
        .exclude(password="")
        .exclude(password__startswith=UNUSABLE_PASSWORD_PREFIX)
        .filter(Q(profile__role="ADMIN") | (Q(profile__isnull=True) & Q(is_superuser=True)))
    )


def has_admin_account() -> bool:
    """True, sobald mindestens ein aktives Admin-Konto mit nutzbarem Passwort existiert."""
    return _active_admin_users_qs().exists()


def count_active_admin_accounts(*, exclude_user_id: Optional[int] = None) -> int:
    qs = _active_admin_users_qs()
    if exclude_user_id is not None:
        qs = qs.exclude(pk=exclude_user_id)
    return qs.count()


def is_setup_complete() -> bool:
    try:
        _read()
        return has_admin_account()
    except Exception:
        logger.error(
            "Ersteinrichtungs-Prüfung fehlgeschlagen (Datenbank nicht lesbar) – Einrichtung bleibt vorsorglich gesperrt (fail closed).",
            exc_info=True,
        )
        return True


def is_setup_required() -> bool:
    """True, solange lokal noch kein aktives Admin-Konto mit Passwort eingerichtet ist (ohne STRICT_AUTH / festen API-Token)."""
    if forced_off(log_warning=False):
        return False
    from config.profiles import has_capability

    if has_capability("strict_auth") or getattr(settings, "KIKOKON_API_TOKEN", ""):
        return False
    return not is_setup_complete()


def is_enabled() -> bool:
    if forced_off(log_warning=True):
        return False
    try:
        cfg = _read()
        if not cfg["write_protection_enabled"]:
            return False
        return has_admin_account()
    except Exception:
        logger.error(
            "Schreibschutz-Prüfung fehlgeschlagen (Datenbank nicht lesbar) – schreibende Aufrufe werden vorsorglich gesperrt (fail closed).",
            exc_info=True,
        )
        return True


def is_write(request) -> bool:
    return request.method not in SAFE_METHODS


def is_exempt(request) -> bool:
    path = (getattr(request, "path", "") or "").rstrip("/")
    return any(path.endswith(suffix) for suffix in EXEMPT_SUFFIXES)


def authenticate_account(username: str, password: str) -> Optional[Dict[str, Any]]:
    """Prüft Benutzername und eigenes gehashtes Passwort eines aktiven Kontos. Die Rolle kommt fest aus dem Konto."""
    clean_username = (username or "").strip()
    raw_password = password or ""
    if not clean_username or not raw_password:
        check_password(raw_password, _DUMMY_PASSWORD_HASH)
        return None

    from django.contrib.auth.models import User

    user = User.objects.select_related("profile").filter(username__iexact=clean_username).first()
    if user is None or not user.is_active or not user.has_usable_password():
        check_password(raw_password, _DUMMY_PASSWORD_HASH)
        return None
    if not user.check_password(raw_password):
        return None

    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])
    return {
        "id": user.id,
        "username": user.username,
        "display_name": _account_display_name(user),
        "role": _account_role(user),
    }


def list_accounts() -> List[Dict[str, Any]]:
    from django.contrib.auth.models import User

    return [_serialize_account(user) for user in User.objects.select_related("profile").order_by("username")]


def create_account(
    username: str,
    password: str,
    *,
    role: str = DEFAULT_TOKEN_ROLE,
    display_name: str = "",
    is_active: bool = True,
    avatar_color: str = "",
) -> Dict[str, Any]:
    """Legt ein neues Benutzerkonto mit gehashtem Passwort und fester Rolle an."""
    clean_username = (username or "").strip()
    if not USERNAME_RE.match(clean_username):
        raise ValueError(
            "Bitte einen gültigen Benutzernamen angeben (2–150 Zeichen, nur Buchstaben, Ziffern und . _ @ + -)."
        )
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Das Passwort braucht mindestens {MIN_PASSWORD_LENGTH} Zeichen.")
    resolved_role = normalize_token_role(role, default=DEFAULT_TOKEN_ROLE, strict=True)
    clean_display = (display_name or "").strip()[:150] or clean_username
    resolved_color = (avatar_color or "").strip()[:20] or DEFAULT_AVATAR_BY_ROLE.get(resolved_role, "#0d9488")

    from django.contrib.auth.models import User
    from apps.collaboration.models import UserProfile

    with transaction.atomic():
        if User.objects.filter(username__iexact=clean_username).exists():
            raise AccountConflictError(f"Ein Konto mit dem Benutzernamen „{clean_username}“ existiert bereits.")
        is_admin = resolved_role == "ADMIN"
        user = User(
            username=clean_username,
            is_active=bool(is_active),
            is_staff=is_admin,
            is_superuser=is_admin,
        )
        user.set_password(password)
        user.save()
        UserProfile.objects.create(
            user=user,
            display_name=clean_display,
            role=resolved_role,
            avatar_color=resolved_color,
        )
        user = User.objects.select_related("profile").get(pk=user.pk)
    return _serialize_account(user)


def update_account(
    account_id: int,
    *,
    role: Optional[str] = None,
    is_active: Optional[bool] = None,
    display_name: Optional[str] = None,
    password: Optional[str] = None,
) -> Dict[str, Any]:
    """Ändert Rolle, Sperrstatus, Anzeigename oder Passwort eines Kontos (schützt das letzte aktive Admin-Konto)."""
    from django.contrib.auth.models import User
    from apps.collaboration.models import UserProfile

    resolved_role: Optional[str] = None
    if role is not None:
        resolved_role = normalize_token_role(role, default="", strict=True)
    if password is not None and password != "":
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Das Passwort braucht mindestens {MIN_PASSWORD_LENGTH} Zeichen.")

    with transaction.atomic():
        user = User.objects.select_related("profile").filter(pk=account_id).first()
        if user is None:
            raise LookupError("Dieses Benutzerkonto gibt es nicht.")

        current_role = _account_role(user)
        current_is_active_admin = bool(user.is_active and user.has_usable_password() and current_role == "ADMIN")

        target_role = resolved_role if resolved_role is not None else current_role
        target_active = bool(is_active) if is_active is not None else bool(user.is_active)
        target_has_password = bool(user.has_usable_password() or (password is not None and password != ""))
        target_is_active_admin = bool(target_active and target_has_password and target_role == "ADMIN")

        if current_is_active_admin and not target_is_active_admin:
            if count_active_admin_accounts(exclude_user_id=user.pk) == 0:
                raise ValueError("Das letzte aktive Admin-Konto kann nicht gesperrt oder herabgestuft werden.")

        user_fields: List[str] = []
        if is_active is not None and user.is_active != target_active:
            user.is_active = target_active
            user_fields.append("is_active")
        if password is not None and password != "":
            user.set_password(password)
            user_fields.append("password")
        if resolved_role is not None:
            is_admin = resolved_role == "ADMIN"
            if user.is_staff != is_admin:
                user.is_staff = is_admin
                user_fields.append("is_staff")
            if user.is_superuser != is_admin:
                user.is_superuser = is_admin
                user_fields.append("is_superuser")
        if user_fields:
            user.save(update_fields=user_fields)

        profile, created = UserProfile.objects.get_or_create(
            user=user,
            defaults={
                "display_name": (display_name or "").strip()[:150] or user.username,
                "role": target_role,
                "avatar_color": DEFAULT_AVATAR_BY_ROLE.get(target_role, "#0d9488"),
            },
        )
        if not created:
            profile_fields: List[str] = []
            if resolved_role is not None and profile.role != resolved_role:
                profile.role = resolved_role
                profile_fields.append("role")
            if display_name is not None:
                clean_display = display_name.strip()[:150] or user.username
                if profile.display_name != clean_display:
                    profile.display_name = clean_display
                    profile_fields.append("display_name")
            if profile_fields:
                profile.save(update_fields=profile_fields)

        user = User.objects.select_related("profile").get(pk=user.pk)
    return _serialize_account(user)


def unlock_account(username: str) -> Dict[str, Any]:
    """Entsperrt ein bestehendes Benutzerkonto anhand des Benutzernamens (Notausgang per CLI)."""
    clean_username = (username or "").strip()
    if not clean_username:
        raise ValueError("Bitte einen Benutzernamen zum Entsperren angeben.")
    from django.contrib.auth.models import User

    user = User.objects.select_related("profile").filter(username__iexact=clean_username).first()
    if user is None:
        raise LookupError(f"Benutzerkonto „{clean_username}“ wurde nicht gefunden.")
    if not user.is_active:
        user.is_active = True
        user.save(update_fields=["is_active"])
    return _serialize_account(user)


def set_enabled(enabled: bool) -> None:
    cfg = _settings()
    if enabled and not has_admin_account():
        raise ValueError("Bitte zuerst ein aktives Admin-Konto mit Passwort einrichten.")
    cfg.write_protection_enabled = bool(enabled)
    cfg.save(update_fields=["write_protection_enabled", "updated_at"])


def ensure_setup_code(*, rotate: bool = False, stream=None) -> Optional[str]:
    """Erzeugt einen einmaligen Einrichtungscode für die Ersteinrichtung und schreibt ihn nur in `stream` (nie ins Logfile)."""
    if not is_setup_required():
        return None
    cfg = _settings()
    if has_admin_account():
        return None
    if not rotate and cfg.setup_code_hash:
        return None
    code = secrets.token_urlsafe(18)
    cfg.setup_code_hash = _digest(code)
    cfg.save(update_fields=["setup_code_hash", "updated_at"])
    if stream is not None:
        stream.write(
            "\n"
            "======================================================================\n"
            " [KIKokon Ersteinrichtung] Noch kein Admin-Konto eingerichtet.\n"
            f" Einrichtungscode: {code}\n"
            " Einmalig verwendbar fuer die Einrichtung ueber Proxy/Netzwerk.\n"
            "======================================================================\n"
        )
        if hasattr(stream, "flush"):
            stream.flush()
    return code


def verify_setup_code(code: str) -> bool:
    cleaned = (code or "").strip()
    if not cleaned:
        return False
    stored_hash = (_read().get("setup_code_hash") or "").strip()
    if not stored_hash:
        return False
    return hmac.compare_digest(stored_hash, _digest(cleaned))


def complete_initial_setup(username: str, password: str) -> Dict[str, Any]:
    """Legt das erste Admin-Konto mit eigenem Passwort an, aktiviert den Schreibschutz (Standard ein) und entwertet den Einrichtungscode."""
    clean_username = (username or "").strip()
    if not USERNAME_RE.match(clean_username):
        raise ValueError(
            "Bitte einen gültigen Admin-Benutzernamen angeben (2–150 Zeichen, nur Buchstaben, Ziffern und . _ @ + -)."
        )
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Das Passwort braucht mindestens {MIN_PASSWORD_LENGTH} Zeichen.")

    from django.contrib.auth.models import User
    from apps.collaboration.models import UserProfile
    from apps.system_settings.models import SystemSettings

    SystemSettings.get_solo()
    with transaction.atomic():
        cfg = SystemSettings.objects.select_for_update().get(pk=1)
        if has_admin_account():
            raise SetupAlreadyCompletedError("Die Ersteinrichtung wurde bereits abgeschlossen.")

        user = User.objects.filter(username__iexact=clean_username).first()
        if user is None:
            user = User(username=clean_username, is_staff=True, is_superuser=True, is_active=True)
        else:
            user.is_staff = True
            user.is_superuser = True
            user.is_active = True
        user.set_password(password)
        user.save()

        profile, created = UserProfile.objects.get_or_create(
            user=user,
            defaults={
                "display_name": user.username,
                "role": "ADMIN",
                "avatar_color": "#4b5563",
            },
        )
        if not created:
            update_fields = []
            if profile.role != "ADMIN":
                profile.role = "ADMIN"
                update_fields.append("role")
            if not (profile.display_name or "").strip():
                profile.display_name = user.username
                update_fields.append("display_name")
            if profile.proxy_subject:
                # Sonst wäre die bisher verknüpfte Person über den Proxy Administrator (TW-797)
                profile.proxy_subject = None
                update_fields.append("proxy_subject")
            if update_fields:
                profile.save(update_fields=update_fields)

        cfg.write_password_hash = ""
        cfg.write_protection_enabled = True
        cfg.admin_username = user.username
        cfg.setup_code_hash = ""
        cfg.save(
            update_fields=[
                "write_password_hash",
                "write_protection_enabled",
                "admin_username",
                "setup_code_hash",
                "updated_at",
            ]
        )
    return {"id": user.id, "username": user.username, "role": "ADMIN"}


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
            raise ValueError(f"Ungültige Rolle '{role}'. Erlaubt sind: {allowed}.")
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
        logger.error("API-Token-Prüfung fehlgeschlagen (Datenbank nicht lesbar).", exc_info=True)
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
        logger.error("Sitzungsprüfung fehlgeschlagen (Sitzungsspeicher nicht lesbar).", exc_info=True)
        return None
    if not username:
        return None
    return {"username": str(username), "role": str(session.get(SESSION_ROLE) or "")}


def resolve_session_account(request) -> Optional[Dict[str, str]]:
    """Löst eine aktive Browser-Sitzung stets frisch gegen das Benutzerkonto in der Datenbank auf (fail closed)."""
    raw = session_identity(request)
    if raw is None:
        return None
    from django.contrib.auth.models import User

    try:
        user = User.objects.select_related("profile").filter(username__iexact=raw["username"]).first()
    except Exception:
        logger.error("Kontoprüfung der Browser-Sitzung fehlgeschlagen (Datenbank nicht lesbar).", exc_info=True)
        return None
    if user is None or not user.is_active or not user.has_usable_password():
        return None
    return {
        "username": user.username,
        "display_name": _account_display_name(user),
        "role": _account_role(user),
    }


def start_session(request, username: str, role: str = "") -> None:
    request.session.cycle_key()  # neue Sitzungs-ID nach der Anmeldung
    rotate_token(request)
    request.session[SESSION_USER] = (username or "").strip()[:150]
    request.session[SESSION_ROLE] = (role or "").strip().upper()[:32]


def end_session(request) -> None:
    session = getattr(request, "session", None)
    if session is not None:
        session.flush()
