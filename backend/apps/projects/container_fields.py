"""Prüfungen für Container-Stage-Angaben (TW-205).

Die Werte landen in Kommandos, die per SSH auf dem Ziel laufen. Deshalb nur einfache, eng
umrissene Formate zulassen; alle Kommandoteile werden zusätzlich mit `shlex.quote` gequotet.
"""
import re
import shlex
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?$")
_USER = re.compile(r"^[a-z_][a-z0-9_\-]{0,31}$")
_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.\-]{0,62}$")
_REPO = re.compile(r"^[a-z0-9]+(?:[._\-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._\-][a-z0-9]+)*){1,3}$")
_PLATFORM = re.compile(r"^linux/(amd64|arm64|arm/v7|ppc64le|s390x)$")
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_PATH = re.compile(r"^/[A-Za-z0-9._~\-/]*(\?[A-Za-z0-9._~\-=&%]*)?$")
_HOST_KEY_LINE = re.compile(
    r"^(?:\[[^\]\s]+\]:\d+|[^\s,]+)(?:,[^\s,]+)*\s+"
    r"(ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|ssh-rsa|rsa-sha2-(256|512))\s+[A-Za-z0-9+/=]{40,}$"
)
_JDBC_THIN = re.compile(r"^jdbc:oracle:thin:@(?://)?(?P<host>[A-Za-z0-9.\-]+):(?P<port>\d{1,5})[/:](?P<service>[A-Za-z0-9_.\-]+)$")
_JDBC_TNS = re.compile(r"^jdbc:oracle:thin:@(?P<alias>[A-Za-z][A-Za-z0-9_.\-]{0,99})(\?TNS_ADMIN=(?P<admin>/[A-Za-z0-9_./\-]+))?$")
_REGISTRY_URL = re.compile(r"^https?://(?P<host>[a-z0-9](?:[a-z0-9.\-]*[a-z0-9])?)(?::(?P<port>\d{1,5}))?$")
# Umgebungsvariablen, die KIKokon selbst aus der DB-Konfiguration setzt
RESERVED_ENV = {"APP_DB_URL", "APP_DB_USER", "APP_DB_PASSWORD", "TNS_ADMIN",
                "FLYWAY_URL", "FLYWAY_USER", "FLYWAY_PASSWORD", "FLYWAY_DEFAULT_SCHEMA", "FLYWAY_SCHEMAS"}
# TW-207: Oracle-Bezeichner (Schema, Benutzer), Service-Sollwert und Systemprivilegien – landen unquotiert in SQL
_ORA_IDENT = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
_ORA_SERVICE = re.compile(r"^[A-Za-z][A-Za-z0-9_.\-]{0,127}$")
_ORA_PRIV = re.compile(r"^[A-Z][A-Z ]{2,39}[A-Z]$")
_TOOL_IMAGE = re.compile(
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?/"
    r"[a-z0-9._\-/]{1,255}(?::[A-Za-z0-9._\-]{1,128})?@sha256:[0-9a-f]{64}"
)
MAX_ENV = 50
MAX_ROUTES = 20
PRIVATE_KEY_MAX = 16 * 1024


def validate_host(value: str) -> str:
    value = (value or "").strip().lower()
    if value and not _HOST.match(value):
        raise ValueError("SSH-Host: nur Hostname oder IPv4-Adresse (z. B. deploy.example.org).")
    return value


def validate_user(value: str) -> str:
    value = (value or "").strip()
    if value and not _USER.match(value):
        raise ValueError("SSH-Benutzer: Linux-Benutzername (z. B. runner).")
    return value


def validate_name(value: str, label: str) -> str:
    value = (value or "").strip()
    if value and not _NAME.match(value):
        raise ValueError(f"{label}: nur Buchstaben, Ziffern, _ . - (höchstens 63 Zeichen).")
    return value


def validate_repository(value: str) -> str:
    value = (value or "").strip().strip("/")
    if value and not _REPO.match(value):
        raise ValueError("Image-Repository: <owner>/<name> in Kleinbuchstaben (z. B. org/beispiel-app).")
    return value


def validate_platform(value: str) -> str:
    value = (value or "").strip() or "linux/amd64"
    if not _PLATFORM.match(value):
        raise ValueError("Plattform: z. B. linux/amd64 (Worker) oder linux/arm64.")
    return value


def validate_port(value: int, label: str) -> int:
    if not 1 <= int(value) <= 65535:
        raise ValueError(f"{label}: 1–65535.")
    return int(value)


def validate_path(value: str, label: str, allow_empty: bool = False) -> str:
    value = (value or "").strip()
    if not value and allow_empty:
        return ""
    if not _PATH.match(value) or ".." in value:
        raise ValueError(f"{label}: Pfad beginnend mit / (z. B. /api/health).")
    return value


def validate_host_key(value: str) -> str:
    """known_hosts-Zeilen (eine je Schlüsseltyp). Kommentare und Leerzeilen fallen weg."""
    lines = [ln.strip() for ln in (value or "").replace("\r", "").split("\n") if ln.strip() and not ln.strip().startswith("#")]
    if len(lines) > 5:
        raise ValueError("Hostschlüssel: höchstens 5 known_hosts-Zeilen.")
    for line in lines:
        if line.startswith("|") or not _HOST_KEY_LINE.match(line):
            raise ValueError("Hostschlüssel: known_hosts-Zeile im Format „<host> ssh-ed25519 AAAA…“ (ohne Hashing, z. B. aus ssh-keyscan).")
    return "\n".join(lines)


def host_key_covers(host_key: str, host: str, port: int) -> bool:
    """Gilt mindestens eine Zeile für genau diesen Host (bei Port ≠ 22 als [host]:port)?"""
    wanted = host if port == 22 else f"[{host}]:{port}"
    for line in (host_key or "").splitlines():
        names = line.split(None, 1)[0].lower().split(",") if line.strip() else []
        if wanted.lower() in names:
            return True
    return False


def validate_env(values: Optional[Dict[str, str]], label: str = "Umgebungsvariablen") -> Dict[str, str]:
    values = values or {}
    if not isinstance(values, dict) or len(values) > MAX_ENV:
        raise ValueError(f"{label}: höchstens {MAX_ENV} Einträge.")
    out = {}
    for key, val in values.items():
        key = str(key).strip()
        val = "" if val is None else str(val)
        if not _ENV_KEY.match(key):
            raise ValueError(f"{label}: ungültiger Name „{key[:40]}“ (A–Z, 0–9, _).")
        if key.upper() in RESERVED_ENV:
            raise ValueError(f"{label}: {key} setzt KIKokon aus der DB-Konfiguration.")
        if len(val) > 2000 or any(c in val for c in "\r\n\x00"):
            raise ValueError(f"{label}: Wert von {key} ist zu lang oder enthält Zeilenumbrüche.")
        out[key] = val
    return out


def validate_routes(values: Optional[List[str]]) -> List[str]:
    values = [str(v).strip() for v in (values or []) if str(v).strip()]
    if len(values) > MAX_ROUTES:
        raise ValueError(f"Smoke-Routen: höchstens {MAX_ROUTES}.")
    return [validate_path(v, "Smoke-Route") for v in values] or ["/"]


def parse_jdbc(value: str) -> Tuple[str, int]:
    """(host, port) für die TCP-Vorprüfung; ("", 0) bei TNS-Alias (Wallet)."""
    m = _JDBC_THIN.match(value or "")
    if m:
        return m.group("host"), int(m.group("port"))
    return "", 0


def jdbc_service(value: str) -> str:
    """Service bzw. SID aus einer Thin-URL (host:port/service); "" bei TNS-Alias."""
    m = _JDBC_THIN.match(value or "")
    return m.group("service") if m else ""


def jdbc_tns_alias(value: str) -> str:
    """TW-269: TNS-Alias aus jdbc:oracle:thin:@<alias>[?TNS_ADMIN=…]; "" bei Thin-URL."""
    m = _JDBC_TNS.match(value or "")
    return m.group("alias") if m else ""


def jdbc_tns_admin(value: str) -> str:
    """TNS_ADMIN-Pfad aus einer TNS-Alias-URL ("" = nicht angegeben)."""
    m = _JDBC_TNS.match(value or "")
    return (m.group("admin") or "") if m else ""


def normalize_registry_url(value: str) -> str:
    """Registry-Basis ohne Schema verwendet HTTPS."""
    value = (value or "").strip().rstrip("/")
    if value and "://" not in value:
        return "https://" + value
    return value


def registry_origin(value: str) -> Optional[Tuple[str, str, int]]:
    """TW-458: Schema, Host und effektiver Port einer gültigen Registry-Basis."""
    base = normalize_registry_url(value)
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "\\?#" for c in base):
        return None
    try:
        parts = urlsplit(base)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme not in ("http", "https") or not parts.hostname or port == 0
        or parts.path or parts.username is not None
        or not re.fullmatch(r"(?:\[[^\]]+\]|[^:\[\]]+)(?::[0-9]+)?", parts.netloc)
    ):
        return None
    return parts.scheme, parts.hostname, port if port is not None else (443 if parts.scheme == "https" else 80)


def registry_token(registry_url: str, token: str, forgejo_url: str, forgejo_token: str) -> str:
    """Ohne eigenes Token gilt das von Forgejo, aber nur für dessen eigene Registry. An fremde Server geht es nie."""
    if token or not registry_url:
        return token or forgejo_token
    origin = registry_origin(registry_url)
    return forgejo_token if origin and origin == registry_origin(forgejo_url) else ""


def validate_registry_url(value: str) -> str:
    """TW-269: Registry-Basis je Stage – nur Schema, Host und Port (ohne Pfad, Benutzer, Query)."""
    value = normalize_registry_url(value).lower()
    if not value:
        return ""
    m = _REGISTRY_URL.match(value)
    if not m or (m.group("port") and not 1 <= int(m.group("port")) <= 65535):
        raise ValueError("Registry-Basis: http(s)://<host>[:port] ohne Pfad (z. B. https://fra.ocir.io), leer = globale Registry.")
    return value


def registry_netloc(value: str) -> str:
    """host[:port] einer Registry-Basis – Präfix der Image-Referenz."""
    return (value or "").strip().rstrip("/").split("://", 1)[-1].lower()


def validate_ora_ident(value: str, label: str) -> str:
    value = (value or "").strip().upper()
    if value and not _ORA_IDENT.match(value):
        raise ValueError(f"{label}: Oracle-Name aus A–Z, 0–9 und _ (z. B. PILOT).")
    return value


def validate_ora_service(value: str) -> str:
    value = (value or "").strip()
    if value and not _ORA_SERVICE.match(value):
        raise ValueError("Erwarteter DB-Service: Servicename bzw. PDB (z. B. FREEPDB1).")
    return value


def validate_privileges(values: Optional[List[str]]) -> List[str]:
    out: List[str] = []
    for raw in values or []:
        v = " ".join(str(raw).upper().split())
        if not v:
            continue
        if not _ORA_PRIV.match(v):
            raise ValueError(f"Berechtigung „{v[:40]}“: Systemprivileg wie CREATE TABLE.")
        if v not in out:
            out.append(v)
    if len(out) > 30:
        raise ValueError("Berechtigungen: höchstens 30.")
    return out


def validate_tool_image(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    registry = value.split("/", 1)[0].lower()
    if not _TOOL_IMAGE.fullmatch(value) or not ("." in registry or ":" in registry or registry == "localhost"):
        raise ValueError("DB-Prüf- und Migrationsimage: vollständige Registry und Image-Digest (…@sha256:…) erforderlich.")
    return value


def validate_jdbc(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if _JDBC_THIN.match(value):
        if not 1 <= parse_jdbc(value)[1] <= 65535:
            raise ValueError("JDBC-URL: ungültiger Port.")
        return value
    if _JDBC_TNS.match(value):
        return value
    raise ValueError("JDBC-URL: jdbc:oracle:thin:@//<host>:<port>/<service> oder jdbc:oracle:thin:@<tns_alias> (mit Wallet).")


def validate_migrate_command(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if len(value) > 500 or any(c in value for c in "\r\n\x00;&|`$<>"):
        raise ValueError("Flyway-Aufruf: ein einzelnes Kommando ohne ; & | ` $ < > (z. B. /opt/flyway/flyway migrate).")
    try:
        parts = shlex.split(value)
    except ValueError as exc:
        raise ValueError("Flyway-Aufruf: Anführungszeichen stimmen nicht.") from exc
    if not parts:
        raise ValueError("Flyway-Aufruf ist leer.")
    return value


def validate_private_key(value: str) -> str:
    value = (value or "").replace("\r\n", "\n").strip() + "\n"
    if len(value) > PRIVATE_KEY_MAX or not re.match(r"^-----BEGIN (OPENSSH|RSA|EC) PRIVATE KEY-----\n", value) \
            or "-----END " not in value:
        raise ValueError("SSH-Schlüssel: privater Schlüssel im OpenSSH-/PEM-Format (ohne Passphrase).")
    if "ENCRYPTED" in value:
        raise ValueError("SSH-Schlüssel mit Passphrase wird nicht unterstützt (eigener Deploy-Schlüssel ohne Passphrase).")
    return value
