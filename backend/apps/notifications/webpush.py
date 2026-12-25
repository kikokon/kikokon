"""Benachrichtigungen (TW-417): Kanaltyp WEBPUSH – Meldung direkt aus der App aufs Handy (Web Push).

Bibliothek ``pywebpush`` (VAPID + aes128gcm). Alle Abhängigkeiten gibt es als fertige Wheels auch
für arm64 (cryptography abi3, cffi, aiohttp …); im Image wird nichts kompiliert. Importiert wird sie erst
beim Versand bzw. beim Erzeugen des Schlüssels, der Serverstart bleibt davon unberührt.

- Das VAPID-Schlüsselpaar erzeugt die App beim ersten Einschalten eines Web-Push-Kanals selbst
  (``ensure_vapid``). Der private Schlüssel liegt nur verschlüsselt (``secret_box``) in
  ``SystemSettings.notify_webpush_vapid_private``; der öffentliche Schlüssel geht an die Browser.
- Kontakt für die Push-Dienste (``mailto:`` oder ``https://``): ``SystemSettings.notify_webpush_contact``.
- Geräte (``WebPushSubscription``) gehören je einem Benutzer. Der Kanal sendet an alle Geräte, deren
  Gruppen das Ereignis enthalten und die gerade keine Ruhezeit haben (verwerfen).
- Endpoint-Hosts nur aus ``SystemSettings.notify_webpush_allowed_hosts`` (``*.domain`` = Unterdomains),
  nur https, keine Weiterleitungen, keine Umgebungs-Proxys oder ``.netrc``, Zeitlimit 10 s.
- HTTP 404/410 = Abo abgelaufen: das Gerät wird gelöscht. 429/5xx/Netzfehler = später erneut.
- TTL 12 h; ``Urgency: high`` bei entscheidung/fehler, sonst ``normal``.
- ``halt_ende``: Einstellung ``entwarnung`` des Kanals: ``still`` (Standard, die alte Meldung wird mit
  gleichem Tag still ersetzt) oder ``keine`` (keine Meldung).
- Fehlertexte nennen nur Statuscode und Grund, nie Antwortinhalt, Schlüssel oder Endpoint-Pfad.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

from django.db import transaction
from django.utils import timezone

from .service import PermanentFailure, SkipDelivery, register_sender

logger = logging.getLogger(__name__)

TYP = "WEBPUSH"
TTL_SECONDS = 12 * 60 * 60
TIMEOUT_SECONDS = 10
MAX_PER_USER = 20
URGENT_GROUPS = frozenset({"entscheidung", "fehler"})
ENTWARNUNG_CHOICES = ("still", "keine")
DEFAULT_ENTWARNUNG = "still"
GONE_STATUS = frozenset({404, 410})
RETRY_STATUS = frozenset({408, 429})
# Push-Dienste nehmen höchstens 4096 Byte verschlüsselt an; Klartext daher deutlich darunter halten
MAX_PAYLOAD_BYTES = 3000
_SPLIT_RE = re.compile(r"[,;\s]+")
_CONTACT_RE = re.compile(r"^(mailto:[^\s@]+@[^\s@]+\.[^\s@]+|https://[^\s/]+(/\S*)?)$")


class WebPushConfigError(PermanentFailure, ValueError):
    """Ungültige Kanal-, Geräte- oder Systemeinstellung: Wiederholen hilft nicht."""


# ---------------------------------------------------------------------------
# Erlaubt-Liste und Prüfungen
# ---------------------------------------------------------------------------

def parse_allowed_hosts(value: Any) -> List[str]:
    """Erlaubt-Liste (je Zeile, Komma oder Leerzeichen) -> Host-Muster in Kleinbuchstaben."""
    out: List[str] = []
    for line in str(value or "").splitlines():
        line = line.split("#", 1)[0].strip()  # "# …" = Kommentar
        if not line:
            continue
        for item in _SPLIT_RE.split(line):
            item = item.strip().lower().rstrip(".")
            if item.startswith("https://"):
                item = item[len("https://"):].split("/", 1)[0]
            if item and item not in out:
                out.append(item)
    return out


def host_allowed(host: str, patterns: Iterable[str]) -> bool:
    host = (host or "").lower().rstrip(".")
    if not host:
        return False
    for pattern in patterns:
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]) and len(host) > len(pattern) - 1:
                return True
        elif host == pattern:
            return True
    return False


def check_endpoint(endpoint: str, allowed: Any) -> str:
    """Prüft einen Push-Endpoint (https, Host in Erlaubt-Liste). Rückgabe: Host. Sonst WebPushConfigError."""
    endpoint = str(endpoint or "").strip()
    if not endpoint or len(endpoint) > 1000:
        raise WebPushConfigError("Push-Adresse fehlt oder ist zu lang.")
    try:
        parts = urlsplit(endpoint)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        raise WebPushConfigError("Push-Adresse ist ungültig.") from None
    if parts.scheme != "https" or not host or parts.username or parts.password or port not in (None, 443):
        raise WebPushConfigError("Push-Adresse muss https ohne Zugangsdaten und Sonder-Port sein.")
    patterns = allowed if isinstance(allowed, list) else parse_allowed_hosts(allowed)
    if not host_allowed(host, patterns):
        raise WebPushConfigError(
            f"Push-Dienst {host} ist nicht erlaubt (Einstellungen > Benachrichtigungen > erlaubte Push-Dienste)."
        )
    return host


def _b64url_decode(value: str) -> bytes:
    value = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]+={0,2}", value):
        raise ValueError("kein base64url")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def check_keys(p256dh: str, auth: str) -> None:
    """Schlüssel eines Abos: p256dh = unkomprimierter P-256-Punkt (65 Byte), auth = 16 Byte."""
    try:
        point = _b64url_decode(p256dh)
        secret = _b64url_decode(auth)
    except (ValueError, binascii.Error):
        raise WebPushConfigError("Schlüssel des Geräts sind ungültig.") from None
    if len(point) != 65 or point[0] != 4 or len(secret) != 16:
        raise WebPushConfigError("Schlüssel des Geräts sind ungültig.")


def check_contact(value: str) -> str:
    value = str(value or "").strip()
    if value and not _CONTACT_RE.match(value):
        raise WebPushConfigError("Kontakt für Web-Push muss mailto:adresse oder https://… sein.")
    return value


def _clean_entwarnung(value: Any) -> str:
    value = str(value or "").strip().lower() or DEFAULT_ENTWARNUNG
    if value not in ENTWARNUNG_CHOICES:
        raise WebPushConfigError("Entwarnung: erlaubt sind „still“ oder „keine“.")
    return value


def validate_settings(data: Dict[str, Any]) -> None:
    """Prüft ``NotificationChannel.einstellungen`` eines Web-Push-Kanals."""
    if "entwarnung" in data:
        _clean_entwarnung(data["entwarnung"])


# ---------------------------------------------------------------------------
# VAPID-Schlüssel
# ---------------------------------------------------------------------------

def _settings():
    from apps.system_settings.models import SystemSettings

    return SystemSettings.get_solo()


def ensure_vapid() -> str:
    """Erzeugt bei Bedarf das VAPID-Schlüsselpaar und liefert den öffentlichen Schlüssel (base64url).

    Ohne Geheimnisschlüssel der Installation (secret_box): ``ValidationError``, nichts wird gespeichert.
    """
    from django.core.exceptions import ValidationError

    from apps.projects import secret_box
    from apps.system_settings.models import SystemSettings

    current = _settings()
    if current.notify_webpush_vapid_public and current.notify_webpush_vapid_private:
        return current.notify_webpush_vapid_public
    with transaction.atomic():
        row = SystemSettings.objects.select_for_update().get(pk=current.pk)
        if row.notify_webpush_vapid_public and row.notify_webpush_vapid_private:
            return row.notify_webpush_vapid_public
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        key = ec.generate_private_key(ec.SECP256R1())
        private_raw = key.private_numbers().private_value.to_bytes(32, "big")
        public_raw = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
        )
        try:
            row.notify_webpush_vapid_private = secret_box.encrypt_text(_b64url(private_raw))
        except secret_box.SecretsKeyMissing as exc:
            raise ValidationError(str(exc) or secret_box.MISSING_KEY_MESSAGE) from exc
        row.notify_webpush_vapid_public = _b64url(public_raw)
        row.save(update_fields=["notify_webpush_vapid_private", "notify_webpush_vapid_public", "updated_at"])
        logger.info("Web-Push: neues VAPID-Schlüsselpaar erzeugt")
        return row.notify_webpush_vapid_public


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _load_vapid(settings_obj):
    from py_vapid import Vapid

    from apps.projects import secret_box

    if not settings_obj.notify_webpush_vapid_private or not settings_obj.notify_webpush_vapid_public:
        raise WebPushConfigError("Web-Push hat noch keinen Schlüssel. Bitte den Web-Push-Kanal einmal speichern.")
    try:
        private = secret_box.decrypt_text(settings_obj.notify_webpush_vapid_private)
    except Exception:
        raise WebPushConfigError("Schlüssel für Web-Push ist nicht lesbar (Geheimnisschlüssel der Installation).") from None
    return Vapid.from_raw(private.encode("ascii"))


# ---------------------------------------------------------------------------
# Versand
# ---------------------------------------------------------------------------

def _session():
    import requests

    class _NoRedirectSession(requests.Session):
        def request(self, *args, **kwargs):  # noqa: D401 - Weiterleitungen nie folgen
            kwargs["allow_redirects"] = False
            return super().request(*args, **kwargs)

    session = _NoRedirectSession()
    session.trust_env = False  # keine Umgebungs-Proxys, keine .netrc-Zugangsdaten
    session.headers["User-Agent"] = "kikokon-notify/1"
    return session


def in_quiet(sub, local_now: datetime) -> bool:
    start, end = sub.ruhezeit_von, sub.ruhezeit_bis
    if start is None or end is None or start == end:
        return False
    t = local_now.time()
    if start < end:
        return start <= t < end
    return t >= start or t < end


def wants(sub, gruppe: str, local_now: datetime) -> bool:
    """Gruppen- und Ruhezeit-Filter je Gerät."""
    groups = sub.gruppen if isinstance(sub.gruppen, list) else []
    return gruppe in groups and not in_quiet(sub, local_now)


def _data(payload: Dict[str, Any]) -> bytes:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_PAYLOAD_BYTES:
        trimmed = dict(payload)
        trimmed["text"] = ""
        data = json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return data


def push(sub, payload: Dict[str, Any], vapid, contact: str, allowed, session=None) -> Tuple[str, str]:
    """Sendet an ein Gerät. Rückgabe ``(ergebnis, fehler)`` mit ergebnis ok|gone|retry|fail. Wirft nie."""
    try:
        check_endpoint(sub.endpoint, allowed)
        check_keys(sub.p256dh, sub.auth)
    except WebPushConfigError as exc:
        return "fail", str(exc)
    try:
        from pywebpush import WebPushException, webpush

        webpush(
            subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
            data=_data(payload),
            vapid_private_key=vapid,
            vapid_claims={"sub": contact},
            ttl=TTL_SECONDS,
            headers={"Urgency": "high" if payload.get("gruppe") in URGENT_GROUPS else "normal"},
            timeout=TIMEOUT_SECONDS,
            requests_session=session,
        )
    except Exception as exc:  # WebPushException, Netzfehler, Verschlüsselung
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        if status is None:
            if type(exc).__name__ == "WebPushException":
                return "fail", "Web-Push abgelehnt."
            return "retry", f"Push-Dienst nicht erreichbar ({type(exc).__name__})."
        reason = str(getattr(response, "reason", "") or "")[:60]
        text = f"Push-Dienst antwortet HTTP {status} {reason}".strip()
        if status in GONE_STATUS:
            return "gone", text
        if status in RETRY_STATUS or status >= 500:
            return "retry", text
        return "fail", text
    return "ok", ""


def _context():
    """Kontakt, Erlaubt-Liste und VAPID-Schlüssel aus den Einstellungen (sonst WebPushConfigError)."""
    settings_obj = _settings()
    contact = check_contact(settings_obj.notify_webpush_contact)
    if not contact:
        raise WebPushConfigError("Kontakt für Web-Push fehlt (Einstellungen > Benachrichtigungen).")
    allowed = parse_allowed_hosts(settings_obj.notify_webpush_allowed_hosts)
    if not allowed:
        raise WebPushConfigError("Keine erlaubten Push-Dienste eingetragen.")
    return contact, allowed, _load_vapid(settings_obj)


def _record(sub, result: str, error: str) -> None:
    from .models import WebPushSubscription

    now = timezone.now()
    qs = WebPushSubscription.objects.filter(pk=sub.pk)
    if result == "gone":
        qs.delete()
        logger.info("Web-Push: abgelaufenes Gerät %s entfernt", sub.pk)
    elif result == "ok":
        qs.update(zuletzt=now, letzter_fehler="")
    else:
        qs.update(letzter_fehler=error[:500])


@register_sender(TYP)
def send(channel, payload: Dict[str, Any]) -> None:
    """Versand an alle passenden Geräte. Mindestens ein Gerät erreicht = gesendet (kein Doppelversand)."""
    from .models import WebPushSubscription

    settings_data = channel.einstellungen if isinstance(channel.einstellungen, dict) else {}
    art = payload.get("art")
    if art == "halt_ende" and _clean_entwarnung(settings_data.get("entwarnung")) == "keine":
        raise SkipDelivery("Entwarnung ist für diesen Kanal abgeschaltet.")
    contact, allowed, vapid = _context()
    local_now = timezone.localtime(timezone.now())
    is_test = art == "test"
    gruppe = str(payload.get("gruppe") or "")
    subs = [s for s in WebPushSubscription.objects.all() if is_test or wants(s, gruppe, local_now)]
    if not subs:
        raise SkipDelivery("Kein passendes Gerät angemeldet (Gruppe oder Ruhezeit der Geräte).")
    session = _session()
    counts = {"ok": 0, "gone": 0, "retry": 0, "fail": 0}
    last_error = ""
    try:
        for sub in subs:
            result, error = push(sub, payload, vapid, contact, allowed, session=session)
            counts[result] += 1
            if error:
                last_error = error
            try:
                _record(sub, result, error)
            except Exception:
                logger.exception("Web-Push: Ergebnis für Gerät %s nicht gespeichert", sub.pk)
    finally:
        session.close()
    if counts["ok"]:
        return
    summary = (
        f"Kein Gerät erreicht ({counts['retry']} später erneut, {counts['fail']} abgelehnt, "
        f"{counts['gone']} abgelaufen und entfernt). {last_error}"
    ).strip()
    if counts["retry"]:
        raise ConnectionError(summary)
    raise PermanentFailure(summary)


def send_device_test(sub_id) -> None:
    """Hintergrund: Testnachricht an genau ein Gerät (ohne Gruppen-/Ruhezeit-Filter). Wirft nie."""
    from .models import WebPushSubscription
    from .service import test_payload

    sub = WebPushSubscription.objects.filter(pk=sub_id).first()
    if sub is None:
        return
    try:
        contact, allowed, vapid = _context()
        session = _session()
        try:
            result, error = push(sub, test_payload(), vapid, contact, allowed, session=session)
        finally:
            session.close()
    except WebPushConfigError as exc:
        result, error = "fail", str(exc)
    except Exception as exc:
        logger.exception("Web-Push-Test für Gerät %s fehlgeschlagen", sub_id)
        result, error = "fail", f"Interner Fehler ({type(exc).__name__})."
    _record(sub, result, error)
    WebPushSubscription.objects.filter(pk=sub_id).update(test_status="SENT" if result == "ok" else "FAILED")
