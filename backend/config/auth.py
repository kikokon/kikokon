import hmac
import ipaddress
import logging
import re
from typing import Iterable, Optional
from django.conf import settings
from django.contrib.auth.models import User
from ninja.errors import HttpError
from config.legacy_names import request_header

logger = logging.getLogger(__name__)

ROLE_PRECEDENCE = ("ADMIN", "ARCHITECT", "PRODUCT_OWNER", "SECURITY", "OPERATOR", "DEVELOPER")
VALID_ROLES = set(ROLE_PRECEDENCE)
DEFAULT_DEMO_USERNAME = "architekt"
DEFAULT_ROLE_MAP: dict[str, str] = {
    "admin": "ADMIN",
    "administrator": "ADMIN",
    "architekt": "ARCHITECT",
    "architect": "ARCHITECT",
    "product_owner": "PRODUCT_OWNER",
    "po": "PRODUCT_OWNER",
    "security": "SECURITY",
    "operator": "OPERATOR",
    "lead_dev": "DEVELOPER",
    "developer": "DEVELOPER",
    "entwickler": "DEVELOPER",
}


class KIKokonAuth:
    """
    Mehrstufige Authentifizierung & Rollen-Auflösung für KIKokon:
    1. OpenShift OAuth-Proxy Header (X-Forwarded-User, optional X-Forwarded-Groups),
       ausschließlich von explizit in KIKOKON_TRUSTED_PROXIES eingetragenen Adressen.
       X-Forwarded-Role wird grundsätzlich ignoriert; die Rolle kommt aus dem UserProfile
       bzw. einer konfigurierten Gruppenzuordnung (KIKOKON_PROXY_GROUP_ROLES).
    2. Bearer Token / X-API-Key Header gegen KIKOKON_API_TOKEN (mit konfigurierbarer
       Rolle KIKOKON_API_TOKEN_ROLE, Standard DEVELOPER) oder gegen einen in den
       Einstellungen erzeugten API-Token (mit fest am Token gespeicherter Rolle).
       X-KIKokon-Role und X-KIKokon-User werden bei Tokens ignoriert.
    3. Schreibschutz-Sitzung oder Django Session Auth: feste Rolle aus Sitzung bzw. UserProfile;
       X-KIKokon-Role und X-KIKokon-User werden ignoriert.
    4. Heimnetz-/Entwicklungsbetrieb (ohne STRICT_AUTH und ohne KIKOKON_API_TOKEN):
       Nur ohne eingeschalteten Schreibschutz bleiben X-KIKokon-User und X-KIKokon-Role
       als Komfort erlaubt. Bei eingeschaltetem Schreibschutz erhalten anonyme Leseaufrufe eine
       feste minimale Lese-Identität ohne Header-Auswertung.
       Bei aktivem STRICT_AUTH (z. B. Profil 'organisation') ist strikte Authentifizierung Pflicht.
    """

    def __call__(self, request) -> Optional[dict]:
        from config.profiles import has_capability

        strict_auth = has_capability("strict_auth")
        configured_token = getattr(settings, "KIKOKON_API_TOKEN", "")

        # 1. OpenShift OAuth Proxy Header (nur von explizit vertrauten Proxy-Adressen)
        if self._is_trusted_proxy(request):
            forwarded_user = request.headers.get("X-Forwarded-User", "").strip()
            if forwarded_user:
                group_role = self._role_from_forwarded_groups(request.headers.get("X-Forwarded-Groups", ""))
                identity = self._resolve_user_identity(forwarded_user, fallback_role=group_role or "DEVELOPER")
                request.tw_user = identity
                request.tw_username = identity["username"]
                request.tw_role = identity["role"]
                request.tw_authenticated = "proxy"
                return identity

        # 2. Bearer Token oder X-API-Key
        auth_header = request.headers.get("Authorization", "")
        api_key = request.headers.get("X-API-Key", "").strip()
        token = ""
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
        elif api_key:
            token = api_key

        if token and configured_token and hmac.compare_digest(token, configured_token):
            token_role = self._normalize_role(
                getattr(settings, "KIKOKON_API_TOKEN_ROLE", "DEVELOPER"),
                default="DEVELOPER",
            )
            token_user = (getattr(settings, "KIKOKON_API_TOKEN_USER", "") or "api-token").strip() or "api-token"
            identity = {
                "username": token_user,
                "display_name": token_user,
                "role": token_role,
            }
            request.tw_user = identity
            request.tw_username = identity["username"]
            request.tw_role = identity["role"]
            request.tw_authenticated = "token"
            return identity

        # 2b. In den Einstellungen erzeugter API-Token (Schreibschutz, Phase 7.1)
        from config import write_protection

        # Bei strikter Authentifizierung (Profil 'organisation') gilt allein Proxy-Anmeldung bzw. fester API-Token
        home_lab = not strict_auth
        if token and home_lab:
            entry = write_protection.match_token(token)
            if entry is not None:
                token_role = write_protection.token_role(entry)
                token_user = (
                    (entry.get("created_by") or "").strip()
                    or (entry.get("name") or "").strip()
                    or "api-token"
                )
                identity = {
                    "username": token_user,
                    "display_name": token_user,
                    "role": token_role,
                }
                request.tw_user = identity
                request.tw_username = identity["username"]
                request.tw_role = identity["role"]
                request.tw_authenticated = "token"
                return identity

        # 2c. Anmeldung mit dem Schreib-Passwort (Sitzung im Browser)
        session_user = write_protection.session_identity(request) if home_lab else None
        if session_user is not None:
            session_role = self._normalize_role(session_user.get("role"), default="")
            identity = self._resolve_user_identity(
                session_user["username"], fallback_role=session_role
            )
            request.tw_user = identity
            request.tw_username = identity["username"]
            request.tw_role = identity["role"]
            request.tw_authenticated = "session"
            return identity

        # 3. Django Session User
        if hasattr(request, "user") and request.user and request.user.is_authenticated:
            identity = self._resolve_user_identity(request.user.username, fallback_role="ADMIN" if request.user.is_superuser else "DEVELOPER")
            request.tw_user = identity
            request.tw_username = identity["username"]
            request.tw_role = identity["role"]
            request.tw_authenticated = "session"
            return identity

        # 4. Bei strikter Authentifizierung oder gesetztem KIKOKON_API_TOKEN: Strikt ablehnen!
        if strict_auth or configured_token:
            return None

        # 5. Heimnetz-/Entwicklungs-Komfortmodus (ohne STRICT_AUTH und ohne gesetzten KIKOKON_API_TOKEN)
        # Bei eingeschaltetem Schreibschutz brauchen Schreibzugriffe Anmeldung/Token; Lesezugriffe bleiben
        # anonym ohne Auswertung von X-KIKokon-User / X-KIKokon-Role.
        if write_protection.is_enabled():
            if write_protection.is_write(request) and not write_protection.is_exempt(request):
                return None
            identity = {
                "username": "anonymous",
                "display_name": "Gast (nur Lesen)",
                "role": "DEVELOPER",
            }
            request.tw_user = identity
            request.tw_username = identity["username"]
            request.tw_role = identity["role"]
            request.tw_authenticated = ""
            return identity

        # Offener Heimnetz-Modus ohne Schreibschutz: Header als Komfort erlaubt (sofern im Profil zulässig)
        header_user = request_header(request, "User").strip()
        header_role = (
            self._normalize_role(request_header(request, "Role"), default="")
            if has_capability("allow_header_roles")
            else ""
        )
        identity = self._resolve_user_identity(
            header_user or DEFAULT_DEMO_USERNAME,
            fallback_role=header_role or "ARCHITECT",
        )
        request.tw_user = identity
        request.tw_username = identity["username"]
        request.tw_role = identity["role"]
        return identity

    @staticmethod
    def _is_trusted_proxy(request) -> bool:
        """Prüft ausschließlich anhand von REMOTE_ADDR, ob die Anfrage von einem vertrauten Proxy kommt."""
        raw_trusted = getattr(settings, "KIKOKON_TRUSTED_PROXIES", None)
        if not raw_trusted:
            return False
        if isinstance(raw_trusted, str):
            entries = [item.strip() for item in raw_trusted.split(",") if item.strip()]
        else:
            entries = [str(item).strip() for item in raw_trusted if str(item).strip()]
        if not entries:
            return False

        remote_addr = (request.META.get("REMOTE_ADDR") or "").strip()
        if not remote_addr:
            return False
        try:
            client_ip = ipaddress.ip_address(remote_addr)
        except ValueError:
            return False
        if isinstance(client_ip, ipaddress.IPv6Address) and client_ip.ipv4_mapped:
            client_ip = client_ip.ipv4_mapped

        for entry in entries:
            try:
                network = ipaddress.ip_network(entry, strict=False)
            except ValueError:
                continue
            if client_ip.version == network.version and client_ip in network:
                return True
        return False

    @staticmethod
    def _role_from_forwarded_groups(header_value: str) -> str:
        """Leitet aus X-Forwarded-Groups über KIKOKON_PROXY_GROUP_ROLES eine zulässige Rolle ab."""
        raw_map = getattr(settings, "KIKOKON_PROXY_GROUP_ROLES", None)
        if not isinstance(raw_map, dict) or not raw_map or not header_value:
            return ""
        normalized_map = {
            str(group).strip().lower(): str(role).strip().upper()
            for group, role in raw_map.items()
            if str(group).strip() and str(role).strip().upper() in VALID_ROLES
        }
        if not normalized_map:
            return ""
        groups = [g.strip().lower() for g in re.split(r"[,;]", header_value) if g.strip()]
        matched_roles = {normalized_map[g] for g in groups if g in normalized_map}
        for role in ROLE_PRECEDENCE:
            if role in matched_roles:
                return role
        return ""

    @staticmethod
    def _normalize_role(role: Optional[str], default: str = "") -> str:
        cleaned = (role or "").strip().upper()
        if cleaned in VALID_ROLES:
            return cleaned
        return default

    @staticmethod
    def _resolve_user_identity(username: str, fallback_role: str = "DEVELOPER") -> dict:
        clean_name = (username or DEFAULT_DEMO_USERNAME).strip() or DEFAULT_DEMO_USERNAME
        safe_fallback = KIKokonAuth._normalize_role(fallback_role, default="")
        try:
            user_obj = User.objects.select_related("profile").filter(username__iexact=clean_name).first()
            if user_obj and hasattr(user_obj, "profile") and user_obj.profile:
                profile_role = KIKokonAuth._normalize_role(user_obj.profile.role, default="")
                return {
                    "username": user_obj.username,
                    "display_name": user_obj.profile.display_name or user_obj.username,
                    "role": profile_role or safe_fallback or "DEVELOPER",
                }
        except Exception:
            pass

        # Neutrale Demo-Rollenzuordnung ohne Landes- oder Personennamen
        resolved_role = safe_fallback or DEFAULT_ROLE_MAP.get(clean_name.lower(), "DEVELOPER")
        return {
            "username": clean_name,
            "display_name": clean_name,
            "role": resolved_role,
        }


def require_roles(request, allowed_roles: Iterable[str], message: str) -> str:
    """Prüft die fest aufgelöste Rolle (`request.tw_role`) gegen `allowed_roles` (sonst HTTP 403)."""
    allowed = {KIKokonAuth._normalize_role(role, default="") for role in allowed_roles} - {""}
    current_role = KIKokonAuth._normalize_role(getattr(request, "tw_role", ""), default="")
    if current_role not in allowed:
        raise HttpError(403, message)
    return current_role


def is_webhook_secret_optional() -> bool:
    """True nur bei ausdrücklichem Entwicklungs-Schalter WEBHOOK_SECRET_OPTIONAL=true."""
    raw = getattr(settings, "WEBHOOK_SECRET_OPTIONAL", False)
    if isinstance(raw, str):
        return raw.strip().lower() in ("true", "1", "yes")
    return bool(raw)


def warn_if_webhook_secret_missing() -> bool:
    """
    Protokolliert beim Start eine Warnung, wenn WEBHOOK_SECRET nicht gesetzt ist.
    Gibt True zurück, wenn eine Warnung ausgegeben wurde.
    """
    expected = (getattr(settings, "WEBHOOK_SECRET", "") or "").strip()
    if expected:
        return False
    if is_webhook_secret_optional():
        logger.warning(
            "WEBHOOK_SECRET ist nicht gesetzt, aber WEBHOOK_SECRET_OPTIONAL=true ist aktiv – "
            "eingehende Webhooks werden ohne Secret akzeptiert (nur für lokale Entwicklung verwenden)."
        )
    else:
        logger.warning(
            "WEBHOOK_SECRET ist nicht gesetzt – eingehende Webhooks werden mit HTTP 401 abgelehnt. "
            "Vor dem Ausrollen WEBHOOK_SECRET in Portainer und in den Forgejo-/CI-Aufrufen setzen "
            "(lokale Entwicklung: WEBHOOK_SECRET_OPTIONAL=true)."
        )
    return True


def verify_webhook_secret(request) -> None:
    """
    Prüft bei eingehenden Webhooks (Forgejo, CI/CD, Test-/SBOM-Metriken, Service-Desk/Ticketsysteme),
    dass WEBHOOK_SECRET gesetzt ist, und gleicht es konstant-zeit-sicher mit
    X-Webhook-Secret ab. Fehlt WEBHOOK_SECRET, wird mit HTTP 401 abgelehnt – außer
    WEBHOOK_SECRET_OPTIONAL=true ist für die lokale Entwicklung ausdrücklich gesetzt.
    """
    expected = (getattr(settings, "WEBHOOK_SECRET", "") or "").strip()
    if not expected:
        if is_webhook_secret_optional():
            return
        raise HttpError(
            401,
            "Webhook-Secret ist nicht konfiguriert (WEBHOOK_SECRET setzen oder für lokale Entwicklung WEBHOOK_SECRET_OPTIONAL=true).",
        )
    provided = (
        request.headers.get("X-Webhook-Secret", "")
        or request.headers.get("X-Hub-Signature-256", "")
    ).strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HttpError(401, "Ungültiges oder fehlendes Webhook-Secret (X-Webhook-Secret).")
