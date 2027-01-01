import hashlib
import hmac
import ipaddress
import logging
import re
import threading
import time
import unicodedata
from functools import wraps
from typing import Callable, FrozenSet, Iterable, Optional, Tuple
from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import RequestDataTooBig
from django.http import JsonResponse
from ninja.errors import HttpError
from config import portal_headers, portal_roles, proxy_accounts
from config.actor import looks_like_token
from config.legacy_names import request_header
from config.profiles import ROLE_PRECEDENCE

logger = logging.getLogger(__name__)
_proxy_hint_times: dict[str, float] = {}
_proxy_denied_times: dict[tuple[str, str], float] = {}
_proxy_denied_lock = threading.Lock()

VALID_ROLES = set(ROLE_PRECEDENCE)
SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Zentrale Rollengruppen gemäß docs/bedienung/rollen.md (TW-567 / Befund S3)
ROLE_ADMIN: FrozenSet[str] = frozenset({"ADMIN"})
ROLES_PO_ADMIN: FrozenSet[str] = frozenset({"ADMIN", "PRODUCT_OWNER"})
ROLES_ARCH_ADMIN: FrozenSet[str] = frozenset({"ADMIN", "ARCHITECT"})
ROLES_PO_ARCH_ADMIN: FrozenSet[str] = frozenset({"ADMIN", "ARCHITECT", "PRODUCT_OWNER"})
ROLES_DEV_ARCH_ADMIN: FrozenSet[str] = frozenset({"ADMIN", "ARCHITECT", "DEVELOPER"})
ROLES_OPS_PO_ARCH_ADMIN: FrozenSet[str] = frozenset({"ADMIN", "ARCHITECT", "PRODUCT_OWNER", "OPERATOR"})
ROLES_SEC_PO_ARCH_ADMIN: FrozenSet[str] = frozenset({"ADMIN", "ARCHITECT", "PRODUCT_OWNER", "SECURITY"})
ROLES_SEC_OPS_ARCH_ADMIN: FrozenSet[str] = frozenset({"ADMIN", "ARCHITECT", "OPERATOR", "SECURITY"})
ROLES_SEC_ADMIN: FrozenSet[str] = frozenset({"ADMIN", "SECURITY"})
ROLES_ALL_WRITE: FrozenSet[str] = frozenset(ROLE_PRECEDENCE)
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


class ProxyAccessDenied(HttpError):
    """Der Proxy nennt einen Benutzer, der keinen Zugang hat. Andere Anmeldewege greifen dann nicht mehr."""

    code = "proxy_access_denied"

    def __init__(self, status_code: int, message: str, log_reason: str = "", no_role: bool = False) -> None:
        super().__init__(status_code, message)
        self.no_role = no_role  # Person ist geprüft, hat hier aber keine Rolle, vielleicht in einer anderen Installation
        self.log_reason = log_reason or message  # genauer Grund, nur für das Log


# Unsichtbare Zeichen, die Unicode nicht als Steuer- oder Formatzeichen führt (Füllzeichen, Variantenselektoren).
_INVISIBLE_CHARACTERS = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")

PROXY_ACCOUNT_LOCKED = "Dein Konto ist in KIKokon gesperrt. Bitte wende dich an die Administration."
PROXY_NO_ACCESS = "Für dein Konto ist kein Zugang zu KIKokon freigegeben. Bitte wende dich an die Administration."
PROXY_NOT_VERIFIED = "Die Anmeldung über den Proxy ist nicht vollständig eingerichtet. Bitte wende dich an die Administration."
PROXY_CITIZEN = "KIKokon ist nur für Konten der Organisation da. Bürgerinnen und Bürger können sich hier nicht anmelden."
PROXY_NOT_LINKED = (
    "Dein Benutzername gehört in KIKokon zu einem Konto, das nicht mit deiner Anmeldung verknüpft ist. "
    "Bitte wende dich an die Administration."
)
PROXY_SECRET_HEADER = "X-KIKokon-Proxy-Secret"
NGINX_SWITCH_HEADER = "X-KIKokon-Login-Proxy"
PROXY_HINT_INTERVAL_SECONDS = 60
PROXY_DENIED_LOG_LIMIT = 20  # verschiedene Ablehnungen je Minute, die einzeln im Log stehen
PROXY_CHECK_FAILED = "Dein Zugang kann gerade nicht geprüft werden. Bitte versuche es in einigen Minuten erneut."


class KIKokonAuth:
    """
    Mehrstufige Authentifizierung & Rollen-Auflösung für KIKokon:
    1. OpenShift OAuth-Proxy Header (X-Forwarded-User, optional X-Forwarded-Groups),
       ausschließlich von explizit in KIKOKON_TRUSTED_PROXIES eingetragenen Adressen und mit dem
       Geheimnis aus KIKOKON_PROXY_SECRET_FILE im Header X-KIKokon-Proxy-Secret (TW-794).
       X-Forwarded-Role wird grundsätzlich ignoriert; die Rolle kommt aus dem UserProfile
       bzw. einer konfigurierten Gruppenzuordnung (KIKOKON_PROXY_GROUP_ROLES), Vorrang nach
       KIKOKON_PROXY_ROLE_SOURCE. Gesperrte Konten und Benutzer ohne Rolle werden abgewiesen.
       Mit KIKOKON_PROXY_IDENTITY_HEADERS ordnet die Kennung aus X-Forwarded-Subject das Konto zu (TW-797).
    2. Bearer Token / X-API-Key Header gegen KIKOKON_API_TOKEN (mit konfigurierbarer
       Rolle KIKOKON_API_TOKEN_ROLE, Standard DEVELOPER) oder gegen einen in den
       Einstellungen erzeugten API-Token (mit fest am Token gespeicherter Rolle).
       X-KIKokon-Role und X-KIKokon-User werden bei Tokens ignoriert.
    3. Schreibschutz-Sitzung oder Django Session Auth: feste Rolle aus Sitzung bzw. UserProfile;
       X-KIKokon-Role und X-KIKokon-User werden ignoriert. Im Profil 'organisation' zählt keine Sitzung (TW-853).
    4. Komfort-Header im Heimnetz gelten ausschließlich für Schreibzugriffe,
       sofern das Betriebsprofil und der Schreibschutz sie zulassen.
    """

    def __call__(self, request) -> Optional[dict]:
        identity = self.authenticated_identity(request)
        if identity is not None:
            return identity
        if request.method in {"GET", "HEAD"}:
            return None

        from config.profiles import has_capability
        from config import write_protection

        if has_capability("strict_auth") or getattr(settings, "KIKOKON_API_TOKEN", ""):
            return None

        # Vor der Ersteinrichtung bleiben Schreibzugriffe auf Loopback beschränkt (TW-565).
        if write_protection.is_enabled() or (
            write_protection.is_setup_required() and not write_protection.is_loopback_request(request)
        ):
            if not write_protection.is_exempt(request):
                return None
            identity = {"username": "anonymous", "display_name": "Gast", "role": "DEVELOPER"}
            request.tw_user = identity
            request.tw_username = identity["username"]
            request.tw_role = identity["role"]
            request.tw_authenticated = ""
            return identity

        # Über den Anmelde-Proxy gilt nie der offene Betrieb. Fehlt dort der Benutzer, ist niemand angemeldet.
        if NGINX_SWITCH_HEADER in request.headers:
            return None

        # Komfort-Header nur für lokale Schreibzugriffe im offenen Betrieb.
        header_user = request_header(request, "User").strip()
        header_role = (
            self._normalize_role(request_header(request, "Role"), default="")
            if has_capability("allow_header_roles")
            else ""
        )
        try:
            identity = self._resolve_user_identity(
                header_user or DEFAULT_DEMO_USERNAME,
                fallback_role=header_role or "ARCHITECT",
            )
        except Exception as exc:
            logger.error("Benutzerprüfung fehlgeschlagen (Datenbank nicht lesbar): %s", type(exc).__name__)
            return None
        request.tw_user = identity
        request.tw_username = identity["username"]
        request.tw_role = identity["role"]
        request.tw_authenticated = ""
        return identity

    def authenticated_identity(self, request) -> Optional[dict]:
        """Gemeinsame Prüfung für die API und den Anmeldestatus ohne Komfort-Header."""
        from config.profiles import has_capability

        strict_auth = has_capability("strict_auth")
        configured_token = getattr(settings, "KIKOKON_API_TOKEN", "")

        # 1. OpenShift OAuth Proxy Header (nur von explizit vertrauten Proxy-Adressen)
        forwarded_user = self.forwarded_user(request)
        if forwarded_user:
            try:
                identity = self._resolve_proxy_identity(request, forwarded_user)
            except ProxyAccessDenied as exc:
                portal = self._portal_user(request)
                participant = portal.participant if portal else portal_headers.participant(
                    self._header_text(request, portal_headers.PARTICIPANT_HEADER)
                )
                origin = f" (Teilnehmer {participant})" if participant else ""
                self._log_proxy_denied(forwarded_user, exc.log_reason + origin)
                raise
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

        if token and configured_token and hmac.compare_digest(token.encode(), configured_token.encode()):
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
                request.tw_token_name = (entry.get("name") or "").strip()
                return identity

        # 2c. Anmeldung mit eigenem Benutzerkonto (Sitzung im Browser; Rolle & Sperrstatus stets aus der DB)
        session_user = write_protection.resolve_session_account(request) if home_lab else None
        if session_user is not None:
            request.tw_user = session_user
            request.tw_username = session_user["username"]
            request.tw_role = session_user["role"]
            request.tw_authenticated = "session"
            return session_user

        # 3. Django Session User (fail closed bei DB-Fehler), nie bei strikter Authentifizierung: /admin fragt nur nach dem Passwort
        if not home_lab:
            return None
        try:
            django_user = getattr(request, "user", None)
            if django_user and django_user.is_authenticated and django_user.is_active:
                identity = self._resolve_user_identity(
                    django_user.username,
                    fallback_role="ADMIN" if django_user.is_superuser else "DEVELOPER",
                    account_id=django_user.pk,
                )
                request.tw_user = identity
                request.tw_username = identity["username"]
                request.tw_role = identity["role"]
                request.tw_authenticated = "session"
                return identity
        except Exception as exc:
            logger.error("Django-Sitzungsprüfung fehlgeschlagen (Datenbank nicht lesbar): %s", type(exc).__name__)

        return None

    @classmethod
    def _portal_user(cls, request) -> Optional[portal_headers.PortalUser]:
        """Ungeprüfte Angaben aus X-PVP-*, nur mit KIKOKON_PROXY_INPUT=pvp (sonst None)."""
        if getattr(settings, "KIKOKON_PROXY_INPUT", "forwarded") != "pvp":
            return None
        return portal_headers.read(lambda name: cls._header_text(request, name))

    @classmethod
    def forwarded_user(cls, request) -> str:
        """Ungeprüfter Name aus X-Forwarded-User oder X-PVP-USERID, nur vom Proxy (sonst leer).

        Der Proxy ist erst mit Adresse und Geheimnis ausgewiesen. Stimmt nur eines davon, wird die Anfrage abgewiesen:
        Ein stiller Wechsel zu Sitzung, Token oder Komfort-Header ergäbe einen anderen Benutzer.
        """
        from_portal = getattr(settings, "KIKOKON_PROXY_INPUT", "forwarded") == "pvp"
        portal = cls._portal_user(request)
        if from_portal:
            username = (portal.username or "?") if portal else ""  # „?“: Angaben ohne Namen weist _resolve_proxy_identity ab
        else:
            username = cls._header_text(request, "X-Forwarded-User")
        if not username:
            return ""
        from config.profiles import active_profile

        trusted = cls._is_trusted_proxy(request)
        # Mit eingeschaltetem Proxy-Betrieb reicht nginx Header von jedem weiter, der es erreicht: nie ohne Geheimnis.
        through_nginx = NGINX_SWITCH_HEADER in request.headers
        needs_secret = from_portal or through_nginx
        if not getattr(settings, "KIKOKON_PROXY_SECRET", "") and not needs_secret and active_profile() != "organisation":
            return username if trusted else ""  # Übergang, siehe warn_if_proxy_secret_missing
        proven = cls._has_valid_proxy_secret(request)
        if trusted and proven:
            return username
        if trusted:
            cls._log_proxy_hint(
                "KIKOKON_PROXY_SECRET_FILE", f"das Geheimnis ist nicht eingerichtet oder {PROXY_SECRET_HEADER} passt nicht"
            )
        elif proven and getattr(settings, "KIKOKON_TRUSTED_PROXIES", None):
            cls._log_proxy_hint("KIKOKON_TRUSTED_PROXIES", "die Absenderadresse ist nicht eingetragen")
        else:
            return ""
        raise ProxyAccessDenied(403, PROXY_NOT_VERIFIED)

    @staticmethod
    def _has_valid_proxy_secret(request) -> bool:
        """Doppelte Header kommen mit Komma verbunden an und passen deshalb nie.

        Ohne lokale Variablen: Die Fehlerseite zeigt sie mit DEBUG=True an, auch trotz sensitive_variables.
        """
        return bool(getattr(settings, "KIKOKON_PROXY_SECRET", "")) and hmac.compare_digest(
            request.headers.get(PROXY_SECRET_HEADER, "").encode(), settings.KIKOKON_PROXY_SECRET.encode()
        )

    @staticmethod
    def _log_proxy_hint(setting: str, reason: str, section: int = 6) -> None:
        """Höchstens ein Hinweis je Minute und Ursache, damit gefälschte Anfragen das Log nicht füllen."""
        now = time.monotonic()
        last = _proxy_hint_times.get(setting)
        if last is not None and now - last < PROXY_HINT_INTERVAL_SECONDS:
            return
        _proxy_hint_times[setting] = now
        logger.warning(
            "Proxy-Anmeldung abgewiesen: %s (%s prüfen, docs/installation/organisation.md, Abschnitt %d).", reason, setting, section
        )

    @classmethod
    def _log_proxy_denied(cls, username: str, reason: str) -> None:
        """Name und Grund einer Ablehnung, je Fall höchstens einmal je Minute. Der Name kommt aus einem Header."""
        shown = username[: proxy_accounts.MAX_NAME_LENGTH]
        name = "".join(c if c.isprintable() and cls._has_only_plain_characters(c) else "?" for c in shown)
        name += "…" if len(username) > len(shown) else ""
        now = time.monotonic()
        key = (name.casefold(), reason)
        with _proxy_denied_lock:
            for old in [k for k, since in _proxy_denied_times.items() if now - since >= PROXY_HINT_INTERVAL_SECONDS]:
                del _proxy_denied_times[old]
            if key in _proxy_denied_times or len(_proxy_denied_times) > PROXY_DENIED_LOG_LIMIT:
                return
            _proxy_denied_times[key] = now
            full = len(_proxy_denied_times) > PROXY_DENIED_LOG_LIMIT
        if full:
            logger.warning(
                "Proxy-Anmeldung abgewiesen: mehr als %d verschiedene Fälle in einer Minute, weitere stehen nicht im Log.",
                PROXY_DENIED_LOG_LIMIT,
            )
        else:
            logger.warning("Proxy-Anmeldung abgewiesen: Benutzer „%s“, Grund: %s.", name, reason)

    @staticmethod
    def _header_text(request, name: str) -> str:
        """WSGI liefert Header als Latin-1; Proxys senden UTF-8. Sonst griffe eine Sperre bei Umlauten nicht."""
        value = request.headers.get(name, "")
        try:
            value = value.encode("latin-1").decode("utf-8")
        except UnicodeError:
            pass
        return value.strip(" \t")

    # Regel für Namen vom Proxy: beim Sperren weit vergleichen, beim Vergeben von Konto und Rolle eng.

    @staticmethod
    def _lock_key(username: str) -> str:
        """Weiter Schlüssel, nur für die Sperrprüfung (SQLite vergleicht mit iexact nur ASCII ohne Schreibweise)."""
        return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", username).casefold())

    @staticmethod
    def _same_account(stored: str, username: str) -> bool:
        """Enger Vergleich: nur Groß-/Kleinschreibung und zusammengesetzte Zeichen dürfen abweichen."""
        return KIKokonAuth._has_only_plain_characters(stored) and (
            unicodedata.normalize("NFC", stored).lower() == unicodedata.normalize("NFC", username).lower()
        )

    @staticmethod
    def _has_only_plain_characters(text: str) -> bool:
        """Keine Steuer-, Format- oder Kompatibilitätszeichen, als Leerraum nur das einfache Leerzeichen."""
        return not _INVISIBLE_CHARACTERS.search(text) and all(
            c == " "
            or not (c.isspace() or unicodedata.category(c)[0] == "C" or unicodedata.normalize("NFKC", c) != c)
            for c in text
        )

    @classmethod
    def _is_valid_proxy_username(cls, username: str) -> bool:
        # Ein Komma entsteht durch einen doppelt gesendeten Header. Länger als ein Kontoname darf der Name nicht sein.
        # Ein Name mit der Kennzeichnung eines Tokens stünde im Verlauf wie der Token einer anderen Person.
        return (
            len(username) <= proxy_accounts.MAX_NAME_LENGTH
            and "," not in username
            and "  " not in username
            and not looks_like_token(username)
            and cls._has_only_plain_characters(username)
        )

    @staticmethod
    def _find_accounts(username: str) -> list:
        return list(User.objects.select_related("profile").filter(username__iexact=username).order_by("pk"))

    @classmethod
    def _reads_identity_headers(cls, request) -> bool:
        """Kennung, Name und E-Mail zählen nur mit eigenem Schalter und nie allein wegen der Adresse.

        Ein Proxy, der diese Header nicht kennt, reichte sie sonst ungeprüft vom Browser durch.
        """
        return bool(getattr(settings, "KIKOKON_PROXY_IDENTITY_HEADERS", False)) and cls._has_valid_proxy_secret(request)

    @classmethod
    def _resolve_proxy_identity(cls, request, username: str) -> dict:
        """Prüft Konto und Rolle bei jeder Anfrage neu und weist im Zweifel ab."""
        portal = cls._portal_user(request)
        if portal_headers.is_citizen(username):
            raise ProxyAccessDenied(403, PROXY_CITIZEN, "der Name steht für Bürgerinnen und Bürger")
        if portal and portal.sent_twice:
            raise ProxyAccessDenied(403, PROXY_NOT_VERIFIED, "eine Angabe des Portals kam doppelt oder enthält ein Komma")
        if portal and not (portal.username and portal.subject):
            raise ProxyAccessDenied(403, PROXY_NOT_VERIFIED, "X-PVP-USERID oder X-PVP-GID fehlt")
        if not cls._is_valid_proxy_username(username):
            raise ProxyAccessDenied(
                403, PROXY_NO_ACCESS, "der Name ist zu lang, enthält unzulässige Zeichen oder sieht wie ein API-Token aus"
            )
        extended = cls._reads_identity_headers(request)
        subject = name = email = ""
        if extended:
            subject = portal.subject if portal else cls._header_text(request, proxy_accounts.SUBJECT_HEADER)
            if subject and not proxy_accounts.is_valid_subject(subject):
                cls._log_proxy_hint(proxy_accounts.SUBJECT_HEADER, "die Kennung ist zu lang oder enthält unzulässige Zeichen", 7)
                raise ProxyAccessDenied(403, PROXY_NOT_VERIFIED, "die Kennung ist unbrauchbar")
            if not subject:
                # Mit „Connection: X-Forwarded-Subject“ kann der Browser manche Proxys dazu bringen, die Kennung wegzulassen.
                cls._log_proxy_hint(proxy_accounts.SUBJECT_HEADER, "die Kennung fehlt", 7)
                raise ProxyAccessDenied(403, PROXY_NOT_VERIFIED, "die Kennung fehlt")
            # Vor- und Nachname aus zwei Angaben verbindet oauth2-proxy mit einem Komma ohne Leerzeichen.
            sent_name = portal.name if portal else re.sub(r",(?! )", " ", cls._header_text(request, proxy_accounts.NAME_HEADER)).strip()
            name = cls._clean_display_name(sent_name)
            email = proxy_accounts.clean_email(portal.email if portal else cls._header_text(request, proxy_accounts.EMAIL_HEADER))
            if not cls._has_only_plain_characters(email):
                email = ""
        group_role = cls._role_from_forwarded_groups(*cls._proxy_groups(request))
        try:
            account, role = cls._match_proxy_account(username, subject, group_role)
            if subject and account is None and getattr(settings, "KIKOKON_PROXY_CREATE_ACCOUNTS", False):
                account = proxy_accounts.create(unicodedata.normalize("NFC", username), subject, name, email)
                if account is None:
                    raise ProxyAccessDenied(403, PROXY_NOT_LINKED, "für diesen Namen ließ sich kein Konto anlegen")
        except ProxyAccessDenied:
            raise
        except Exception as exc:
            logger.error("Kontoprüfung der Proxy-Anmeldung fehlgeschlagen: %s", type(exc).__name__)
            raise ProxyAccessDenied(503, PROXY_CHECK_FAILED, "das Konto ist gerade nicht prüfbar") from None

        if subject and account:
            proxy_accounts.remember(account, name, email)
            email = email or account.email
        profile = getattr(account, "profile", None)
        own_name = account.username if account else unicodedata.normalize("NFC", username)
        return {
            "username": own_name,
            "display_name": name or (profile.display_name if profile else "") or own_name,
            "email": email,
            "role": role,
        }

    @classmethod
    def _match_proxy_account(cls, username: str, subject: str, group_role: str) -> tuple:
        """Liefert Konto (oder None) und Rolle. Eine Kennung hat immer Vorrang vor dem Namen."""
        from config.profiles import proxy_role_source

        key = cls._lock_key(username)
        names = User.objects.values_list("pk", "username")
        matches = [pk for pk, name in names.iterator() if cls._lock_key(name) == key]
        similar = list(User.objects.select_related("profile").filter(pk__in=matches)) if matches else []
        linked = proxy_accounts.find_by_subject(subject) if subject else None

        def is_someone_else(account) -> bool:
            """Zwei verschiedene Kennungen sind nachweislich zwei Personen."""
            return bool(subject) and proxy_accounts.subject_of(account) not in ("", subject)

        if (linked and not linked.is_active) or any(not a.is_active and not is_someone_else(a) for a in similar):
            raise ProxyAccessDenied(403, PROXY_ACCOUNT_LOCKED, "ein Konto mit diesem Namen oder dieser Kennung ist gesperrt")
        account = linked
        if account is None:
            accounts = [a for a in similar if a.username == username]
            accounts = accounts or [a for a in similar if cls._same_account(a.username, username)]
            if len(accounts) > 1:  # nur in der Schreibweise verschieden: nicht raten
                raise ProxyAccessDenied(403, PROXY_NO_ACCESS, "mehrere Konten unterscheiden sich nur in der Schreibweise")
            account = accounts[0] if accounts else None
            if account and is_someone_else(account):
                raise ProxyAccessDenied(403, PROXY_NOT_LINKED, "das Konto mit diesem Namen hat eine andere Kennung")

        profile = getattr(account, "profile", None)
        profile_role = cls._normalize_role(profile.role) if profile else ""
        if proxy_role_source() != "profile" and getattr(settings, "KIKOKON_PROXY_GROUP_ROLES", None):
            # Allein die Gruppe zählt. Sonst bliebe nach ihrem Entzug die Rolle aus dem Profil bestehen.
            role = group_role
        else:
            role = profile_role or group_role
        if not role:
            raise ProxyAccessDenied(403, PROXY_NO_ACCESS, "keine Rolle aus einer zugeordneten Gruppe oder dem Konto", no_role=True)
        if subject and account and linked is None:
            account = proxy_accounts.link_on_visit(account, subject, role, group_role)
            if account is None:
                raise ProxyAccessDenied(403, PROXY_NOT_LINKED, "das Konto mit diesem Namen ist nicht verknüpft")
        return account, role

    @classmethod
    def _clean_display_name(cls, name: str) -> str:
        """Leer, wenn der Name zu lang ist oder unsichtbare Zeichen enthält."""
        name = unicodedata.normalize("NFC", name)
        return name if len(name) <= proxy_accounts.MAX_NAME_LENGTH and cls._has_only_plain_characters(name) else ""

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

    @classmethod
    def _proxy_groups(cls, request) -> tuple[str, bool]:
        """Gruppen oder Rollen vom Proxy, unverändert, und ob sie vom Portal kommen."""
        portal = cls._portal_user(request)
        return (portal.roles, True) if portal else (cls._header_text(request, "X-Forwarded-Groups"), False)

    @classmethod
    def proxy_roles_with_parameters(cls, request) -> tuple[list[portal_roles.PortalRole], list[portal_roles.PortalRole]]:
        """Alle Rollen samt Zusatz, auch für andere Organisationen, und die Regeln der Zuordnung. Nur nach geprüfter Anmeldung."""
        text, from_portal = cls._proxy_groups(request)
        if getattr(settings, "KIKOKON_PROXY_GROUP_FORMAT", "plain") != "parameters":
            return [], []
        try:
            rules = [portal_roles.parse_rule(rule) for rule in cls._group_role_map(True)]
            return list(portal_roles.parse(text, not from_portal)), rules
        except portal_roles.UnreadableRoles:
            return [], []  # den Hinweis im Log schreibt _role_from_forwarded_groups

    @staticmethod
    def _group_role_map(with_parameters: bool) -> dict[str, str]:
        raw_map = getattr(settings, "KIKOKON_PROXY_GROUP_ROLES", None)
        return {
            # Bei Rollen mit Zusatz zählt die Schreibweise der Werte, den Namen vergleicht portal_roles selbst.
            str(group).strip() if with_parameters else str(group).strip().lower(): str(role).strip().upper()
            for group, role in (raw_map.items() if isinstance(raw_map, dict) else ())
            if str(group).strip() and str(role).strip().upper() in VALID_ROLES
        }

    @classmethod
    def _role_from_forwarded_groups(cls, header_value: str, from_portal: bool = False) -> str:
        """Leitet aus X-Forwarded-Groups oder X-PVP-ROLES über KIKOKON_PROXY_GROUP_ROLES eine zulässige Rolle ab."""
        with_parameters = getattr(settings, "KIKOKON_PROXY_GROUP_FORMAT", "plain") == "parameters"
        normalized_map = cls._group_role_map(with_parameters)
        if not normalized_map or not header_value:
            return ""
        if with_parameters:
            try:
                matched_roles = portal_roles.matching_roles(
                    header_value, normalized_map, getattr(settings, "KIKOKON_PROXY_ORGANISATIONS", ()),
                    comma_separates=not from_portal,
                )
            except portal_roles.UnreadableRoles as exc:
                cls._log_proxy_hint("X-PVP-ROLES" if from_portal else "X-Forwarded-Groups", f"die Rollen sind nicht lesbar, {exc}", 5)
                return ""
        else:
            # Nur das Komma trennt. Ein „;“ kann in einem Gruppennamen stehen und darf keine zweite Gruppe ergeben.
            groups = [g.strip().lower() for g in header_value.split(",") if g.strip()]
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
    def _resolve_user_identity(username: str, fallback_role: str = "DEVELOPER", account_id: Optional[int] = None) -> dict:
        """Mit ``account_id`` zählt nur dieses Konto, nie eines, dessen Name sich bloß in der Schreibweise unterscheidet."""
        clean_name = (username or DEFAULT_DEMO_USERNAME).strip() or DEFAULT_DEMO_USERNAME
        safe_fallback = KIKokonAuth._normalize_role(fallback_role, default="")
        # Datenbankfehler gehen an den Aufrufer, der den Zugang verweigert (keine Ersatzrolle).
        user_obj = next((a for a in KIKokonAuth._find_accounts(clean_name) if account_id in (None, a.pk)), None)
        if user_obj and hasattr(user_obj, "profile") and user_obj.profile:
            profile_role = KIKokonAuth._normalize_role(user_obj.profile.role, default="")
            return {
                "username": user_obj.username,
                "display_name": user_obj.profile.display_name or user_obj.username,
                "role": profile_role or safe_fallback or "DEVELOPER",
            }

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


def _format_allowed_roles(allowed_roles: Iterable[str]) -> str:
    allowed_set = set(allowed_roles)
    ordered = [r for r in ROLE_PRECEDENCE if r in allowed_set]
    return ", ".join(ordered)


def get_operation_role_meta(
    view_func: Callable,
) -> Tuple[Optional[FrozenSet[str]], Optional[str], Optional[str], bool]:
    """Liest Rollen-Metadaten (`allow_roles` / `role_exempt`) entlang der Decorator-Kette aus."""
    seen = set()
    curr = view_func
    while curr is not None and id(curr) not in seen:
        seen.add(id(curr))
        exempt = getattr(curr, "_kikokon_role_exempt", None)
        if exempt is not None:
            return None, str(exempt), None, False
        allowed = getattr(curr, "_kikokon_allowed_roles", None)
        if allowed is not None:
            return (
                frozenset(allowed),
                None,
                getattr(curr, "_kikokon_role_message", None),
                bool(getattr(curr, "_kikokon_require_authenticated", False)),
            )
        curr = getattr(curr, "__wrapped__", None)
    return None, None, None, False


def get_operation_role_policy(view_func: Callable) -> Tuple[Optional[FrozenSet[str]], Optional[str]]:
    """Liefert `(allowed_roles, exempt_reason)` für einen Endpunkt."""
    allowed, exempt, _, _ = get_operation_role_meta(view_func)
    return allowed, exempt


def allow_roles(
    roles: Iterable[str],
    *,
    message: Optional[str] = None,
    require_authenticated: bool = False,
) -> Callable:
    """Deklariert die erlaubten Rollen eines Endpunkts ausdrücklich (TW-567 / Befund S3)."""
    if isinstance(roles, str):
        raw_roles = [roles]
    else:
        raw_roles = list(roles)
    normalized = frozenset(KIKokonAuth._normalize_role(r, default="") for r in raw_roles) - {""}
    if not normalized or len(normalized) != len({str(r).strip().upper() for r in raw_roles if str(r).strip()}):
        raise ValueError(f"Ungültige oder leere Rollenangabe für @allow_roles: {raw_roles!r}")

    def decorator(func: Callable) -> Callable:
        if getattr(func, "_kikokon_role_exempt", None) is not None:
            raise ValueError(f"Endpunkt {func.__name__} kann nicht gleichzeitig @allow_roles und @role_exempt tragen.")
        func._kikokon_allowed_roles = normalized  # type: ignore[attr-defined]
        func._kikokon_role_message = message  # type: ignore[attr-defined]
        func._kikokon_require_authenticated = bool(require_authenticated)  # type: ignore[attr-defined]
        return func

    return decorator


def role_exempt(reason: str) -> Callable:
    """Nimmt einen Endpunkt begründet von der Rollenprüfung aus (z. B. Anmeldung, signierter Webhook)."""
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError("@role_exempt erfordert eine nicht-leere Begründung.")

    def decorator(func: Callable) -> Callable:
        if getattr(func, "_kikokon_allowed_roles", None) is not None:
            raise ValueError(f"Endpunkt {func.__name__} kann nicht gleichzeitig @role_exempt und @allow_roles tragen.")
        func._kikokon_role_exempt = clean_reason  # type: ignore[attr-defined]
        return func

    return decorator


def enforce_operation_roles(request, operation) -> None:
    """Prüft die Leseidentität und die deklarierten Rollen vor der Payload-Validierung."""
    allowed_roles, exempt_reason, message, require_authenticated = get_operation_role_meta(operation.view_func)
    op_methods = {m.upper() for m in (getattr(operation, "methods", None) or ())}
    req_method = (getattr(request, "method", "") or "").upper()
    is_write_op = bool(op_methods - SAFE_HTTP_METHODS) or (req_method not in SAFE_HTTP_METHODS)

    if exempt_reason is not None:
        return

    if (require_authenticated or req_method in {"GET", "HEAD"}) and not getattr(request, "tw_authenticated", ""):
        raise HttpError(401, message or "Für diese Aktion ist eine Anmeldung erforderlich.")

    if allowed_roles is not None:
        current_role = KIKokonAuth._normalize_role(getattr(request, "tw_role", ""), default="")
        err_msg = message or (
            f"Diese Aktion erfordert die Rolle {_format_allowed_roles(allowed_roles)} "
            f"(aktuell: {current_role or 'unbekannt'})."
        )
        require_roles(request, allowed_roles, err_msg)
        return

    if is_write_op:
        raise HttpError(403, "Schreibender Endpunkt hat keine erlaubten Rollen definiert.")


def is_webhook_secret_optional() -> bool:
    """True nur bei ausdrücklichem Entwicklungs-Schalter WEBHOOK_SECRET_OPTIONAL=true."""
    raw = getattr(settings, "WEBHOOK_SECRET_OPTIONAL", False)
    if isinstance(raw, str):
        return raw.strip().lower() in ("true", "1", "yes")
    return bool(raw)


def warn_if_secret_key_from_file() -> bool:
    """
    Weist beim Start darauf hin, dass der Django-Schlüssel aus dem Datenordner stammt.
    Der Wert selbst wird nie protokolliert. Gibt True zurück, wenn ein Hinweis ausgegeben wurde.
    """
    if not getattr(settings, "SECRET_KEY_FROM_FILE", False) or settings.DEBUG:
        return False
    logger.warning(
        "DJANGO_SECRET_KEY ist nicht gesetzt – KIKokon benutzt den Schlüssel aus der Datei .django_secret_key im "
        "Datenordner. Eigenen Schlüssel setzen: docs/installation.md, Abschnitt „Django-Schlüssel wechseln“."
    )
    return True


def warn_if_proxy_roles_incomplete() -> bool:
    """Meldet beim Start Lücken in der Gruppenzuordnung der Proxy-Anmeldung, ohne deren Inhalt zu nennen."""
    from config.profiles import proxy_role_source

    if not getattr(settings, "KIKOKON_TRUSTED_PROXIES", None):
        return False
    unusable = getattr(settings, "KIKOKON_PROXY_GROUP_ROLES_UNUSABLE", 0)
    if unusable:
        logger.warning(
            "KIKOKON_PROXY_GROUP_ROLES: %d Einträge ohne gültige Rolle werden nicht verwendet. Erlaubte Rollen: %s.",
            unusable,
            ", ".join(ROLE_PRECEDENCE),
        )
    missing = proxy_role_source() == "group" and not getattr(settings, "KIKOKON_PROXY_GROUP_ROLES", None)
    if missing:
        logger.warning(
            "KIKOKON_PROXY_GROUP_ROLES ist leer – bei der Proxy-Anmeldung entscheidet die Rolle im KIKokon-Konto, "
            "der Entzug einer Gruppe wirkt nicht (docs/installation/organisation.md, Abschnitt 5)."
        )
    return bool(unusable or missing)


def warn_if_proxy_secret_missing() -> bool:
    """Übergang (TW-794): Außerhalb des Profils „organisation“ genügt ohne Geheimnisdatei weiter die Adresse des Proxys."""
    if not getattr(settings, "KIKOKON_TRUSTED_PROXIES", None) or getattr(settings, "KIKOKON_PROXY_SECRET", ""):
        return False
    logger.warning(
        "KIKOKON_PROXY_SECRET_FILE ist nicht gesetzt – KIKokon erkennt den Anmelde-Proxy nur an seiner Adresse. Wer von einer "
        "Adresse aus KIKOKON_TRUSTED_PROXIES zugreift, kann sich als jeder Benutzer ausgeben. Geheimnis einrichten: "
        "docs/installation/organisation.md, Abschnitt 6."
    )
    return True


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


def _has_valid_webhook_signature(request, secret: str) -> bool:
    """Prüft X-Hub-Signature-256 („sha256=<hex>“, HMAC-SHA256 über den unveränderten Inhalt)."""
    provided = request.headers.get("X-Hub-Signature-256", "").strip()
    if not provided.startswith("sha256="):
        return False
    try:
        body = request.body
    except RequestDataTooBig as exc:
        raise HttpError(413, "Der Inhalt des Webhooks ist zu groß.") from exc
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided.encode("utf-8", "replace"), expected.encode())


def verify_webhook_secret(request, *, accept_signature: bool = False) -> None:
    """
    Prüft bei eingehenden Webhooks (Forgejo, CI/CD, Test-/SBOM-Metriken, Service-Desk/Ticketsysteme),
    dass WEBHOOK_SECRET gesetzt ist, und gleicht es konstant-zeit-sicher mit
    X-Webhook-Secret ab. Fehlt WEBHOOK_SECRET, wird mit HTTP 401 abgelehnt – außer
    WEBHOOK_SECRET_OPTIONAL=true ist für die lokale Entwicklung ausdrücklich gesetzt.
    Mit accept_signature genügt auch eine gültige Signatur in X-Hub-Signature-256. Dafür wird der
    Inhalt gelesen, Endpunkte mit eigener Größenprüfung lassen den Schalter deshalb aus.
    """
    expected = (getattr(settings, "WEBHOOK_SECRET", "") or "").strip()
    if not expected:
        if is_webhook_secret_optional():
            return
        raise HttpError(
            401,
            "Webhook-Secret ist nicht konfiguriert (WEBHOOK_SECRET setzen oder für lokale Entwicklung WEBHOOK_SECRET_OPTIONAL=true).",
        )
    provided = request.headers.get("X-Webhook-Secret", "").strip()
    if provided and hmac.compare_digest(provided.encode("utf-8", "replace"), expected.encode()):
        return
    if accept_signature and _has_valid_webhook_signature(request, expected):
        return
    raise HttpError(401, "Ungültiges oder fehlendes Webhook-Secret (X-Webhook-Secret).")


def accept_signed_webhook(run: Callable) -> Callable:
    """Für ``decorate_view``: prüft Secret oder Signatur, bevor Ninja den JSON-Inhalt liest."""

    @wraps(run)
    def wrapper(request, *args, **kwargs):
        try:
            verify_webhook_secret(request, accept_signature=True)
        except HttpError as exc:
            return JsonResponse(
                {"detail": str(exc)}, status=exc.status_code, content_type="application/json; charset=utf-8",
            )
        return run(request, *args, **kwargs)

    return wrapper
