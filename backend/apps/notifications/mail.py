"""Benachrichtigungen (TW-414): Kanaltyp EMAIL über SMTP mit Djangos ``get_connection`` (reines Python).

Je Versand eine eigene SMTP-Verbindung mit den Werten des Kanals (nicht die globalen ``EMAIL_*``),
Zeitlimit 20 s. Betreff = Präfix + Titel, Text = Haltegrund + Aktionen + Link (nur Text, kein HTML).

Einstellungen im Kanal (``NotificationChannel.einstellungen``): smtp_host, port, sicherheit
(``keine`` | ``starttls`` | ``ssl``), benutzer, absender, empfaenger (Liste), betreff_praefix,
entwarnung_senden. Das Passwort liegt nur verschlüsselt in ``NotificationChannel.geheimnis`` und erscheint
nie in Fehlertexten oder Logs.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from email.utils import parseaddr
from typing import Any, Dict, List, Optional

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from .service import SkipDelivery, register_sender

TYP = "EMAIL"
TIMEOUT_SECONDS = 20
# In Tests auf das locmem-Backend umstellbar
BACKEND = "django.core.mail.backends.smtp.EmailBackend"
SECURITY_PORTS = {"keine": 25, "starttls": 587, "ssl": 465}
MAX_RECIPIENTS = 20
_SPLIT_RE = re.compile(r"[,;\s]+")


@dataclass
class MailConfig:
    smtp_host: str
    port: int
    sicherheit: str
    benutzer: str
    absender: str
    empfaenger: List[str]
    betreff_praefix: str
    entwarnung_senden: bool


def _as_bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "ja", "an", "on", "yes")
    return bool(value)


def _valid_address(value: str) -> bool:
    try:
        validate_email(value)
    except ValidationError:
        return False
    return True


def parse_recipients(value: Any) -> List[str]:
    """Empfängerliste aus Liste oder Text (Komma, Semikolon, Zeilenumbruch). ValueError bei ungültiger Adresse."""
    items = value if isinstance(value, (list, tuple)) else _SPLIT_RE.split(str(value or ""))
    out: List[str] = []
    for item in items:
        address = str(item or "").strip()
        if not address:
            continue
        if not _valid_address(address):
            raise ValueError(f"E-Mail: Empfänger „{address[:80]}“ ist keine gültige Adresse.")
        if address.lower() not in (a.lower() for a in out):
            out.append(address)
    if not out:
        raise ValueError("E-Mail: Mindestens ein Empfänger ist nötig.")
    if len(out) > MAX_RECIPIENTS:
        raise ValueError(f"E-Mail: Höchstens {MAX_RECIPIENTS} Empfänger je Kanal.")
    return out


def _default_prefix() -> str:
    try:
        from .service import _settings

        name = (getattr(_settings(), "brand_product_name", "") or "").strip()
    except Exception:
        name = ""
    return f"[{name}]" if name else ""


def build_config(einstellungen: Optional[Dict[str, Any]]) -> MailConfig:
    """Prüft die Kanaleinstellungen und ergänzt Standardwerte. ValueError mit verständlichem Text."""
    data = einstellungen if isinstance(einstellungen, dict) else {}
    host = str(data.get("smtp_host") or "").strip()
    if not host:
        raise ValueError("E-Mail: SMTP-Host fehlt.")
    if any(c.isspace() for c in host) or "/" in host:
        raise ValueError("E-Mail: SMTP-Host ist ungültig (nur Name oder IP-Adresse, ohne Schema).")
    sicherheit = str(data.get("sicherheit") or "starttls").strip().lower()
    if sicherheit not in SECURITY_PORTS:
        raise ValueError("E-Mail: Sicherheit muss keine, starttls oder ssl sein.")
    raw_port = data.get("port")
    try:
        port = int(raw_port) if raw_port not in (None, "") else SECURITY_PORTS[sicherheit]
    except (TypeError, ValueError):
        raise ValueError("E-Mail: Port muss eine Zahl sein.") from None
    if not 1 <= port <= 65535:
        raise ValueError("E-Mail: Port muss zwischen 1 und 65535 liegen.")
    absender = str(data.get("absender") or "").strip()
    if not absender:
        raise ValueError("E-Mail: Absender fehlt.")
    if "\n" in absender or "\r" in absender or not _valid_address(parseaddr(absender)[1]):
        raise ValueError("E-Mail: Absender ist keine gültige Adresse.")
    raw_prefix = data.get("betreff_praefix")
    prefix = _default_prefix() if raw_prefix is None else str(raw_prefix)
    prefix = " ".join(prefix.split())[:60]
    return MailConfig(
        smtp_host=host,
        port=port,
        sicherheit=sicherheit,
        benutzer=str(data.get("benutzer") or "").strip(),
        absender=absender,
        empfaenger=parse_recipients(data.get("empfaenger")),
        betreff_praefix=prefix,
        entwarnung_senden=_as_bool(data.get("entwarnung_senden"), False),
    )


def subject_for(payload: Dict[str, Any], prefix: str) -> str:
    titel = " ".join(str(payload.get("titel") or "Benachrichtigung").split())
    return f"{prefix} {titel}".strip()[:250]


def body_for(payload: Dict[str, Any]) -> str:
    """Reiner Text: Haltegrund, Aktionen (mit Bezeichnung), Link und Kontext."""
    from .service import _action_labels

    lines: List[str] = []
    text = str(payload.get("text") or "").strip()
    if text:
        lines += [text, ""]
    aktionen = [a for a in (payload.get("aktionen") or []) if isinstance(a, str)]
    if aktionen:
        lauf = payload.get("lauf") if isinstance(payload.get("lauf"), dict) else {}
        labels = _action_labels(str(lauf.get("typ") or "task"))
        lines.append("Mögliche Aktionen:")
        lines += [f"- {labels.get(a, a)}" for a in aktionen]
        lines.append("")
    link = str(payload.get("link") or "").strip()
    if link:
        lines += [f"Öffnen: {link}", ""]
    context = [
        ("Projekt", payload.get("projekt")),
        ("Release", payload.get("release")),
        ("Code", payload.get("code")),
        ("Zeit", payload.get("zeit")),
        ("Installation", payload.get("instanz")),
    ]
    lines += [f"{label}: {value}" for label, value in context if value]
    return "\n".join(lines).strip() + "\n"


def open_connection(cfg: MailConfig, password: str):
    from django.core.mail import get_connection

    return get_connection(
        BACKEND,
        fail_silently=False,
        host=cfg.smtp_host,
        port=cfg.port,
        # Immer Strings übergeben: None würde auf die globalen EMAIL_HOST_USER/-PASSWORD zurückfallen
        username=cfg.benutzer,
        password=(password or "") if cfg.benutzer else "",
        use_tls=cfg.sicherheit == "starttls",
        use_ssl=cfg.sicherheit == "ssl",
        timeout=TIMEOUT_SECONDS,
    )


@register_sender(TYP)
def send(channel, payload: Dict[str, Any]) -> None:
    """Versender für die Registry. Fehler werfen (Wiederholung über den Dienst)."""
    from django.core.mail import EmailMessage

    cfg = build_config(channel.einstellungen)
    if payload.get("art") == "halt_ende" and not cfg.entwarnung_senden:
        raise SkipDelivery("Entwarnung ist für diesen E-Mail-Kanal aus.")
    password = channel.get_geheimnis() if cfg.benutzer else ""
    message = EmailMessage(
        subject=subject_for(payload, cfg.betreff_praefix),
        body=body_for(payload),
        from_email=cfg.absender,
        to=cfg.empfaenger,
        connection=open_connection(cfg, password),
    )
    if message.send() != 1:
        raise ConnectionError(f"E-Mail: Server {cfg.smtp_host}:{cfg.port} hat die Nachricht nicht angenommen.")
