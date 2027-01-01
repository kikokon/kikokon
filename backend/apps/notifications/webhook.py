"""Benachrichtigungen (TW-415): Kanaltyp WEBHOOK – POST der Nutzlast als JSON an eine URL.

Für ntfy, Gotify, Teams-Workflows, Node-RED, Home Assistant u. a. Reines Python (``requests``).

Einstellungen im Kanal (``NotificationChannel.einstellungen``): ``url``, ``header_name`` (optional).
Das Token liegt nur verschlüsselt in ``NotificationChannel.geheimnis`` und wird als Wert des Headers
gesendet (ohne Header-Name: ``Authorization``). Es erscheint nie in Nutzlast, Fehlertexten oder Logs.

SSRF-Schutz:
- Der Ziel-Host muss in ``SystemSettings.notify_webhook_allowed_hosts`` stehen (leer = Kanal nicht nutzbar).
- Nur https; http nur, wenn der Host in der Erlaubt-Liste mit ``http://`` eingetragen ist.
- Keine Weiterleitungen (3xx = Fehler), keine Umgebungs-Proxys oder ``.netrc``, Zeitlimit 10 s,
  ausgewertet wird nur der Statuscode (der Antwortinhalt wird nicht gelesen).

Statuscodes: 2xx = gesendet; 408, 429 und 5xx = Wiederholung; 3xx und übrige 4xx = sofort FAILED.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional, Set, Tuple
from urllib.parse import urlsplit

from .service import PermanentFailure, register_sender

TYP = "WEBHOOK"
TIMEOUT_SECONDS = 10
DEFAULT_HEADER = "Authorization"
USER_AGENT = "kikokon-notify/1"
RETRY_STATUS = frozenset({408, 429})
_HEADER_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")
# Diese Header setzt der Versand selbst; ein Kanal darf sie nicht überschreiben
_RESERVED_HEADERS = frozenset({
    "host", "content-type", "content-length", "transfer-encoding", "connection", "user-agent", "cookie",
})
_SPLIT_RE = re.compile(r"[,;\s]+")


class WebhookConfigError(PermanentFailure, ValueError):
    """Ungültige Kanal- oder Systemeinstellung: Wiederholen hilft nicht."""


@dataclass
class WebhookConfig:
    url: str
    host: str
    header_name: str


def parse_allowed_hosts(value: Any) -> Dict[str, Set[str]]:
    """Erlaubt-Liste (je Zeile, Komma oder Leerzeichen ein Eintrag) -> {host: {erlaubte Schemata}}.

    ``host`` oder ``https://host`` erlaubt nur https, ``http://host`` erlaubt zusätzlich http.
    Ports und Pfade in Einträgen werden ignoriert. Zeilen mit ``#`` am Anfang sind Kommentare.
    """
    out: Dict[str, Set[str]] = {}
    for line in str(value or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for item in _SPLIT_RE.split(line):
            item = item.strip()
            if not item:
                continue
            scheme = "https"
            lowered = item.lower()
            if lowered.startswith("http://"):
                scheme = "http"
            elif not lowered.startswith("https://"):
                item = f"https://{item}"
            try:
                host = (urlsplit(item).hostname or "").lower().rstrip(".")
            except ValueError:
                continue
            if host:
                out.setdefault(host, set()).update({"https", scheme})
    return out


def _allowed_hosts() -> Dict[str, Set[str]]:
    from .service import _settings

    return parse_allowed_hosts(getattr(_settings(), "notify_webhook_allowed_hosts", ""))


def _split_url(url: str) -> Tuple[str, str]:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        parts.port  # noqa: B018 – wirft bei ungültigem Port
    except ValueError:
        raise WebhookConfigError("Webhook: URL ist ungültig.") from None
    if parts.username is not None or parts.password is not None:
        raise WebhookConfigError("Webhook: Zugangsdaten gehören nicht in die URL, sondern in Header und Token.")
    return parts.scheme.lower(), host


def build_config(einstellungen: Optional[Dict[str, Any]], allowed: Optional[Dict[str, Set[str]]] = None) -> WebhookConfig:
    """Prüft URL, Erlaubt-Liste und Header-Name. ``WebhookConfigError`` mit verständlichem Text."""
    data = einstellungen if isinstance(einstellungen, dict) else {}
    url = str(data.get("url") or "").strip()
    if not url:
        raise WebhookConfigError("Webhook: URL fehlt.")
    if any(c.isspace() for c in url) or len(url) > 2000:
        raise WebhookConfigError("Webhook: URL ist ungültig.")
    scheme, host = _split_url(url)
    if scheme not in ("https", "http") or not host:
        raise WebhookConfigError("Webhook: URL muss mit https:// beginnen und einen Host enthalten.")
    allowed = _allowed_hosts() if allowed is None else allowed
    if not allowed:
        raise WebhookConfigError(
            "Webhook: Keine Ziel-Hosts erlaubt. Bitte unter Einstellungen > Benachrichtigungen "
            "„Erlaubte Webhook-Hosts“ eintragen."
        )
    schemes = allowed.get(host)
    if schemes is None:
        raise WebhookConfigError(
            f"Webhook: Host „{host[:100]}“ steht nicht in „Erlaubte Webhook-Hosts“ (Einstellungen > Benachrichtigungen)."
        )
    if scheme not in schemes:
        raise WebhookConfigError(
            f"Webhook: http ist für „{host[:100]}“ nicht erlaubt. https verwenden oder den Host mit http:// "
            "in „Erlaubte Webhook-Hosts“ eintragen."
        )
    header_name = str(data.get("header_name") or "").strip()
    if header_name and (not _HEADER_RE.match(header_name) or header_name.lower() in _RESERVED_HEADERS):
        raise WebhookConfigError("Webhook: Header-Name ist ungültig.")
    return WebhookConfig(url=url, host=host, header_name=header_name)


def build_headers(cfg: WebhookConfig, token: str) -> Dict[str, str]:
    headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": USER_AGENT}
    token = (token or "").strip()
    if cfg.header_name and not token:
        raise WebhookConfigError("Webhook: Header-Name ist gesetzt, aber kein Token hinterlegt.")
    if token:
        if "\r" in token or "\n" in token:
            raise WebhookConfigError("Webhook: Token enthält einen Zeilenumbruch.")
        headers[cfg.header_name or DEFAULT_HEADER] = token
    return headers


def _session():
    import requests

    session = requests.Session()
    # Keine Proxys aus der Umgebung und keine Zugangsdaten aus ~/.netrc an das Ziel
    session.trust_env = False
    return session


def post(cfg: WebhookConfig, body: bytes, headers: Dict[str, str]) -> int:
    """Sendet einmal, folgt keiner Weiterleitung und liefert nur den Statuscode."""
    import requests

    session = _session()
    try:
        response = session.post(
            cfg.url, data=body, headers=headers, timeout=TIMEOUT_SECONDS, allow_redirects=False, stream=True,
        )
        try:
            return int(response.status_code)
        finally:
            response.close()  # Antwortinhalt wird nicht gelesen
    except requests.Timeout:
        raise TimeoutError(f"Webhook: {cfg.host} hat nicht innerhalb von {TIMEOUT_SECONDS} s geantwortet.") from None
    except requests.RequestException as exc:
        # Ohne Originaltext: der könnte die vollständige URL (mit Query) enthalten
        raise ConnectionError(f"Webhook: {cfg.host} nicht erreichbar ({type(exc).__name__}).") from None
    finally:
        session.close()


@register_sender(TYP)
def send(channel, payload: Dict[str, Any]) -> None:
    """Versender für die Registry: 2xx ok, 408/429/5xx Wiederholung, sonst PermanentFailure."""
    cfg = build_config(channel.einstellungen)
    headers = build_headers(cfg, channel.get_geheimnis() if channel.has_geheimnis else "")
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    status = post(cfg, body, headers)
    if 200 <= status < 300:
        return
    if 300 <= status < 400:
        raise PermanentFailure(f"Webhook: {cfg.host} antwortet mit Weiterleitung (HTTP {status}); Weiterleitungen werden nicht gefolgt.")
    if status >= 500 or status in RETRY_STATUS:
        raise ConnectionError(f"Webhook: {cfg.host} antwortet mit HTTP {status}.")
    raise PermanentFailure(f"Webhook: {cfg.host} lehnt ab (HTTP {status}).")
