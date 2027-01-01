"""Benachrichtigungen (TW-416): Einstellungen, Kanäle, Testnachricht und Zustellprotokoll.

Gemountet unter ``/api/v1/settings/notifications``. Lesen darf jede Rolle, schreiben (anlegen, ändern,
löschen, Test senden, Hauptschalter) nur ADMIN. Ausnahme Web-Push (TW-417): unter ``/webpush/…`` meldet jeder
angemeldete Benutzer seine eigenen Geräte an und ab und sieht nur diese. Das Geheimnis eines Kanals verlässt das Backend nie:
Ausgaben nennen nur ``has_geheimnis``; ein leeres Geheimnis-Feld beim Speichern lässt es unverändert.
"""

import logging
from datetime import datetime, time, timedelta
from typing import Any, Callable, Dict, List, Literal, Optional
from urllib.parse import urlsplit
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from config.actor import actor_identity
from config.auth import ROLE_ADMIN, ROLES_ALL_WRITE, allow_roles, require_roles

from . import service
from . import webpush
from .models import GROUPS, NotificationChannel, NotificationDelivery, WebPushSubscription

logger = logging.getLogger(__name__)

router = Router(tags=["Benachrichtigungen"])

ADMIN_ROLES = {"ADMIN"}
ADMIN_REQUIRED = "Benachrichtigungen dürfen nur Administratoren ändern."
DELIVERY_LIMIT = 50
# Ein Test hängt nie länger als das Zeitlimit des Kanals (max. 20 s); danach gilt er als abgebrochen
TEST_STALE_AFTER = timedelta(minutes=2)
TEST_STALE_MESSAGE = "Test wurde nicht beendet (z. B. Neustart). Bitte erneut senden."

TYPE_LABELS = dict(NotificationChannel.TYPE_CHOICES)

# Erlaubte Schlüssel in ``einstellungen`` je Typ (alles andere wird verworfen, Geheimnisse nie hier)
CHANNEL_FIELDS: Dict[str, tuple] = {
    "MQTT": ("host", "port", "tls", "tls_ca_pruefen", "ca_zertifikat", "benutzer", "client_id", "topic_praefix", "qos"),
    "EMAIL": ("smtp_host", "port", "sicherheit", "benutzer", "absender", "empfaenger", "betreff_praefix",
              "entwarnung_senden"),
    "WEBHOOK": ("url", "header_name"),
    "WEBPUSH": ("entwarnung",),
}
# Leeres Label = der Typ hat kein Geheimnis (Web-Push: VAPID-Schlüssel erzeugt die App selbst)
SECRET_LABELS = {"MQTT": "Passwort", "EMAIL": "SMTP-Passwort", "WEBHOOK": "Token (Header-Wert)", "WEBPUSH": ""}


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class NotifyConfigOut(Schema):
    notify_enabled: bool
    notify_base_url: str
    notify_instance_name: str
    notify_webhook_allowed_hosts: str
    notify_webpush_contact: str
    notify_webpush_allowed_hosts: str


class NotifyConfigIn(Schema):
    notify_enabled: Optional[bool] = None
    notify_base_url: Optional[str] = Field(None, max_length=300, pattern=r'^(https?://[^\s]+)?$')
    notify_instance_name: Optional[str] = Field(None, max_length=80)
    notify_webhook_allowed_hosts: Optional[str] = Field(None, max_length=4000)
    notify_webpush_contact: Optional[str] = Field(None, max_length=200)
    notify_webpush_allowed_hosts: Optional[str] = Field(None, max_length=4000)


class ChannelTypeOut(Schema):
    typ: str
    label: str
    felder: List[str]
    geheimnis_label: str


class ChannelOut(Schema):
    id: UUID
    typ: str
    name: str
    aktiv: bool
    einstellungen: Dict[str, Any]
    has_geheimnis: bool
    gruppen: List[str]
    ruhezeit_von: Optional[str]
    ruhezeit_bis: Optional[str]
    ruhezeit_modus: str
    verfuegbar: bool
    created_at: datetime
    updated_at: datetime


class ChannelIn(Schema):
    typ: Optional[str] = Field(None, max_length=16)
    name: Optional[str] = Field(None, max_length=120)
    aktiv: Optional[bool] = None
    einstellungen: Optional[Dict[str, Any]] = None
    # Leer oder fehlend = unverändert; zum Entfernen ``geheimnis_loeschen`` setzen
    geheimnis: Optional[str] = Field(None, max_length=4000)
    geheimnis_loeschen: bool = False
    gruppen: Optional[List[str]] = None
    ruhezeit_von: Optional[time] = None
    ruhezeit_bis: Optional[time] = None
    ruhezeit_modus: Optional[Literal["verwerfen", "morgens_sammeln"]] = None


class TestStateOut(Schema):
    status: str  # '' | RUNNING | SENT | FAILED
    fehler: str
    gestartet_at: Optional[datetime]
    beendet_at: Optional[datetime]


class DeliveryOut(Schema):
    id: int
    status: str
    versuche: int
    letzter_fehler: str
    created_at: datetime
    sent_at: Optional[datetime]
    next_try_at: Optional[datetime]
    art: str
    gruppe: str
    code: str
    titel: str


# ---------------------------------------------------------------------------
# Hilfen
# ---------------------------------------------------------------------------

def _available_types() -> List[str]:
    """Kanaltypen, deren Versender gemeldet ist (nicht umgesetzte Typen wie Web-Push bleiben aus)."""
    return [typ for typ, _ in NotificationChannel.TYPE_CHOICES if typ in service.SENDERS]


def _hhmm(value: Optional[time]) -> Optional[str]:
    return value.strftime("%H:%M") if value is not None else None


def _channel_out(channel: NotificationChannel) -> Dict[str, Any]:
    return {
        "id": channel.id,
        "typ": channel.typ,
        "name": channel.name,
        "aktiv": channel.aktiv,
        "einstellungen": dict(channel.einstellungen or {}),
        "has_geheimnis": channel.has_geheimnis,
        "gruppen": list(channel.gruppen or []),
        "ruhezeit_von": _hhmm(channel.ruhezeit_von),
        "ruhezeit_bis": _hhmm(channel.ruhezeit_bis),
        "ruhezeit_modus": channel.ruhezeit_modus,
        "verfuegbar": channel.typ in service.SENDERS,
        "created_at": channel.created_at,
        "updated_at": channel.updated_at,
    }


def _validate_mqtt(data: Dict[str, Any]) -> None:
    from .mqtt import build_config

    build_config(data, "instanz")


def _validate_email(data: Dict[str, Any]) -> None:
    from .mail import build_config

    build_config(data)


def _validate_webhook(data: Dict[str, Any]) -> None:
    from .webhook import build_config

    # Die Erlaubt-Liste prüft erst der Versand (Testnachricht zeigt den Hinweis); gespeichert werden darf vorher
    try:
        host = (urlsplit(str(data.get("url") or "").strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        host = ""
    build_config(data, allowed={host: {"https", "http"}} if host else {"": set()})


VALIDATORS: Dict[str, Callable[[Dict[str, Any]], None]] = {
    "MQTT": _validate_mqtt,
    "EMAIL": _validate_email,
    "WEBHOOK": _validate_webhook,
    "WEBPUSH": webpush.validate_settings,
}


def _clean_settings(typ: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    allowed = CHANNEL_FIELDS.get(typ, ())
    out: Dict[str, Any] = {}
    for key in allowed:
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, str):
            value = value.strip()
        if value is None or value == "":
            continue
        if not isinstance(value, (str, int, float, bool, list)):
            raise HttpError(400, f"Einstellung „{key}“ hat einen ungültigen Wert.")
        out[key] = value
    validator = VALIDATORS.get(typ)
    if validator is not None:
        try:
            validator(out)
        except ValueError as exc:  # PermanentFailure der Kanäle ist ebenfalls ein ValueError
            raise HttpError(400, str(exc)) from None
    return out


def _validation_message(exc: ValidationError) -> str:
    if hasattr(exc, "message_dict"):
        return " ".join(str(m) for msgs in exc.message_dict.values() for m in msgs)
    return " ".join(str(m) for m in exc.messages)


def _apply(channel: NotificationChannel, payload: ChannelIn, *, creating: bool) -> None:
    data = payload.model_dump(exclude_unset=True)
    if creating:
        typ = str(data.get("typ") or "").strip().upper()
        if typ not in _available_types():
            raise HttpError(400, "Dieser Kanaltyp ist in dieser Installation nicht verfügbar.")
        channel.typ = typ
    elif "typ" in data and str(data["typ"] or "").strip().upper() not in ("", channel.typ):
        raise HttpError(400, "Der Typ eines Kanals lässt sich nicht ändern. Bitte einen neuen Kanal anlegen.")
    if "name" in data or creating:
        name = " ".join(str(data.get("name") or "").split())
        if not name:
            raise HttpError(400, "Name fehlt.")
        channel.name = name
    if data.get("aktiv") is not None:
        channel.aktiv = bool(data["aktiv"])
    if "einstellungen" in data or creating:
        channel.einstellungen = _clean_settings(channel.typ, data.get("einstellungen") or {})
    if data.get("gruppen") is not None:
        groups = [g for g in GROUPS if g in set(data["gruppen"])]
        unknown = [g for g in data["gruppen"] if g not in GROUPS]
        if unknown:
            raise HttpError(400, f"Erlaubte Gruppen: {', '.join(GROUPS)}.")
        channel.gruppen = groups
    if "ruhezeit_von" in data:
        channel.ruhezeit_von = data["ruhezeit_von"]
    if "ruhezeit_bis" in data:
        channel.ruhezeit_bis = data["ruhezeit_bis"]
    for field in ("ruhezeit_von", "ruhezeit_bis"):
        value = getattr(channel, field)
        if value is not None:
            setattr(channel, field, value.replace(second=0, microsecond=0, tzinfo=None))
    if data.get("ruhezeit_modus"):
        channel.ruhezeit_modus = data["ruhezeit_modus"]
    if channel.typ == webpush.TYP and str(data.get("geheimnis") or "").strip():
        raise HttpError(400, "Web-Push braucht kein Geheimnis; den Schlüssel erzeugt die App selbst.")
    try:
        if data.get("geheimnis_loeschen"):
            channel.geheimnis = ''
        elif str(data.get("geheimnis") or "").strip():
            channel.set_geheimnis(data["geheimnis"])
        channel.clean()
        # Beim ersten Einschalten eines Web-Push-Kanals das VAPID-Schlüsselpaar erzeugen
        if channel.typ == webpush.TYP and channel.aktiv:
            webpush.ensure_vapid()
    except ValidationError as exc:
        raise HttpError(400, _validation_message(exc)) from None


def _test_state(channel: NotificationChannel) -> Dict[str, Any]:
    status, fehler = channel.test_status, channel.test_fehler
    if status == "RUNNING" and (
        channel.test_gestartet_at is None or channel.test_gestartet_at < timezone.now() - TEST_STALE_AFTER
    ):
        status, fehler = "FAILED", TEST_STALE_MESSAGE
    return {
        "status": status,
        "fehler": fehler,
        "gestartet_at": channel.test_gestartet_at,
        "beendet_at": channel.test_beendet_at,
    }


def _run_test(channel_id) -> None:
    """Hintergrund: Testnachricht senden und Ergebnis am Kanal ablegen. Wirft nie."""
    try:
        channel = NotificationChannel.objects.filter(pk=channel_id).first()
        if channel is None:
            return
        ok, error = service.send_test(channel)
        NotificationChannel.objects.filter(pk=channel_id).update(
            test_status="SENT" if ok else "FAILED",
            test_fehler="" if ok else error,
            test_beendet_at=timezone.now(),
        )
    except Exception:
        logger.exception("Testnachricht konnte nicht ausgewertet werden")
        NotificationChannel.objects.filter(pk=channel_id).update(
            test_status="FAILED", test_fehler="Interner Fehler beim Test.", test_beendet_at=timezone.now(),
        )


# ---------------------------------------------------------------------------
# Endpunkte
# ---------------------------------------------------------------------------

@router.get("/config", response=NotifyConfigOut)
def get_config(request):
    """Hauptschalter, Basis-URL, Instanzname und erlaubte Webhook-Hosts."""
    return service._settings()


@router.put("/config", response=NotifyConfigOut)
@allow_roles(ROLE_ADMIN, message="Benachrichtigungen dürfen nur Administratoren ändern.")
@transaction.atomic
def update_config(request, payload: NotifyConfigIn):
    require_roles(request, ADMIN_ROLES, ADMIN_REQUIRED)
    from apps.system_settings.models import SystemSettings

    SystemSettings.get_solo()
    settings_obj = SystemSettings.objects.select_for_update().get(pk=1)
    updates = payload.model_dump(exclude_unset=True)
    if updates.get("notify_webpush_contact") is not None:
        try:
            webpush.check_contact(updates["notify_webpush_contact"])
        except ValueError as exc:
            raise HttpError(400, str(exc)) from None
    for field, value in updates.items():
        if value is None:
            continue
        setattr(settings_obj, field, value.strip() if isinstance(value, str) else value)
    settings_obj.save()
    return settings_obj


@router.get("/types", response=List[ChannelTypeOut])
def list_types(request):
    """Verfügbare Kanaltypen (nur Typen mit gemeldetem Versender)."""
    return [
        {"typ": typ, "label": TYPE_LABELS.get(typ, typ), "felder": list(CHANNEL_FIELDS.get(typ, ())),
         "geheimnis_label": SECRET_LABELS.get(typ, "Geheimnis")}
        for typ in _available_types()
    ]


# ---------------------------------------------------------------------------
# Web-Push: eigene Geräte (TW-417) – für jeden angemeldeten Benutzer, nicht nur ADMIN
# ---------------------------------------------------------------------------

class WebPushConfigOut(Schema):
    verfuegbar: bool
    public_key: str
    hinweis: str


class WebPushKeys(Schema):
    p256dh: str = Field(..., max_length=200)
    auth: str = Field(..., max_length=100)


class WebPushSubscribeIn(Schema):
    endpoint: str = Field(..., max_length=1000)
    keys: WebPushKeys
    geraetename: Optional[str] = Field(None, max_length=80)
    gruppen: Optional[List[str]] = None
    ruhezeit_von: Optional[time] = None
    ruhezeit_bis: Optional[time] = None


class WebPushDeviceIn(Schema):
    geraetename: Optional[str] = Field(None, max_length=80)
    gruppen: Optional[List[str]] = None
    ruhezeit_von: Optional[time] = None
    ruhezeit_bis: Optional[time] = None


class WebPushDeviceOut(Schema):
    id: UUID
    endpoint: str
    geraetename: str
    gruppen: List[str]
    ruhezeit_von: Optional[str]
    ruhezeit_bis: Optional[str]
    angelegt: datetime
    zuletzt: Optional[datetime]
    letzter_fehler: str
    test_status: str


def _username(request) -> str:
    name = actor_identity(request)
    if not name:
        raise HttpError(401, "Bitte anmelden.")
    return name


def _device_out(sub: WebPushSubscription) -> Dict[str, Any]:
    status = sub.test_status
    if status == "RUNNING" and (sub.test_gestartet_at is None or sub.test_gestartet_at < timezone.now() - TEST_STALE_AFTER):
        status = "FAILED"
    return {
        "id": sub.id,
        "endpoint": sub.endpoint,
        "geraetename": sub.geraetename,
        "gruppen": list(sub.gruppen or []),
        "ruhezeit_von": _hhmm(sub.ruhezeit_von),
        "ruhezeit_bis": _hhmm(sub.ruhezeit_bis),
        "angelegt": sub.angelegt,
        "zuletzt": sub.zuletzt,
        "letzter_fehler": sub.letzter_fehler,
        "test_status": status,
    }


def _own_device(request, device_id: UUID, *, lock: bool = False) -> WebPushSubscription:
    qs = WebPushSubscription.objects.select_for_update() if lock else WebPushSubscription.objects
    return get_object_or_404(qs, pk=device_id, benutzer=_username(request))


def _apply_device(sub: WebPushSubscription, data: Dict[str, Any]) -> None:
    if "geraetename" in data and data["geraetename"] is not None:
        sub.geraetename = " ".join(str(data["geraetename"]).split())[:80]
    if data.get("gruppen") is not None:
        unknown = [g for g in data["gruppen"] if g not in GROUPS]
        if unknown:
            raise HttpError(400, f"Erlaubte Gruppen: {', '.join(GROUPS)}.")
        sub.gruppen = [g for g in GROUPS if g in set(data["gruppen"])]
    for field in ("ruhezeit_von", "ruhezeit_bis"):
        if field in data:
            value = data[field]
            setattr(sub, field, value.replace(second=0, microsecond=0, tzinfo=None) if value is not None else None)
    if (sub.ruhezeit_von is None) != (sub.ruhezeit_bis is None):
        raise HttpError(400, "Ruhezeit braucht Beginn und Ende.")


def _webpush_ready() -> tuple:
    """(verfügbar, öffentlicher Schlüssel, Hinweis) für die Geräte-Anmeldung."""
    settings_obj = service._settings()
    if not NotificationChannel.objects.filter(typ=webpush.TYP, aktiv=True).exists():
        return False, "", "Web-Push ist in dieser Installation nicht eingeschaltet (Kanal „Web-Push“ fehlt)."
    if not settings_obj.notify_webpush_vapid_public or not settings_obj.notify_webpush_vapid_private:
        return False, "", "Web-Push hat noch keinen Schlüssel. Ein Administrator speichert den Web-Push-Kanal einmal."
    if not (settings_obj.notify_webpush_contact or "").strip():
        return False, settings_obj.notify_webpush_vapid_public, "Kontakt für Web-Push fehlt (Administrator)."
    return True, settings_obj.notify_webpush_vapid_public, ""


@router.get("/webpush/config", response=WebPushConfigOut)
def webpush_config(request):
    """Öffentlicher VAPID-Schlüssel für ``pushManager.subscribe`` und ob Web-Push nutzbar ist."""
    verfuegbar, public_key, hinweis = _webpush_ready()
    return {"verfuegbar": verfuegbar, "public_key": public_key, "hinweis": hinweis}


@router.get("/webpush/devices", response=List[WebPushDeviceOut])
def list_devices(request):
    """Nur die eigenen Geräte des angemeldeten Benutzers."""
    return [_device_out(s) for s in WebPushSubscription.objects.filter(benutzer=_username(request))]


@router.post("/webpush/devices", response={200: WebPushDeviceOut, 201: WebPushDeviceOut})
@allow_roles(ROLES_ALL_WRITE)
@transaction.atomic
def subscribe_device(request, payload: WebPushSubscribeIn):
    """Meldet dieses Gerät an (gleicher Endpoint = aktualisieren). Höchstens 20 Geräte je Benutzer."""
    user = _username(request)
    verfuegbar, _, hinweis = _webpush_ready()
    if not verfuegbar:
        raise HttpError(400, hinweis)
    endpoint = payload.endpoint.strip()
    try:
        webpush.check_endpoint(endpoint, service._settings().notify_webpush_allowed_hosts)
        webpush.check_keys(payload.keys.p256dh, payload.keys.auth)
    except ValueError as exc:
        raise HttpError(400, str(exc)) from None
    sub = WebPushSubscription.objects.select_for_update().filter(endpoint=endpoint).first()
    created = sub is None
    if created or sub.benutzer != user:
        if WebPushSubscription.objects.filter(benutzer=user).count() >= webpush.MAX_PER_USER:
            raise HttpError(400, f"Höchstens {webpush.MAX_PER_USER} Geräte je Benutzer. Bitte ein altes Gerät abmelden.")
    if created:
        sub = WebPushSubscription(endpoint=endpoint)
    # Ein Browser gehört dem, der darin gerade angemeldet ist
    sub.benutzer = user
    sub.p256dh, sub.auth = payload.keys.p256dh.strip(), payload.keys.auth.strip()
    sub.letzter_fehler = ""
    _apply_device(sub, payload.model_dump(exclude_unset=True, exclude={"endpoint", "keys"}))
    sub.save()
    return (201 if created else 200), _device_out(sub)


@router.get("/webpush/devices/{device_id}", response=WebPushDeviceOut)
def get_device(request, device_id: UUID):
    return _device_out(_own_device(request, device_id))


@router.put("/webpush/devices/{device_id}", response=WebPushDeviceOut)
@allow_roles(ROLES_ALL_WRITE)
@transaction.atomic
def update_device(request, device_id: UUID, payload: WebPushDeviceIn):
    sub = _own_device(request, device_id, lock=True)
    _apply_device(sub, payload.model_dump(exclude_unset=True))
    sub.save()
    return _device_out(sub)


@router.delete("/webpush/devices/{device_id}")
@allow_roles(ROLES_ALL_WRITE)
@transaction.atomic
def delete_device(request, device_id: UUID):
    _own_device(request, device_id).delete()
    return {"success": True}


@router.post("/webpush/devices/{device_id}/test", response={202: WebPushDeviceOut})
@allow_roles(ROLES_ALL_WRITE)
@transaction.atomic
def test_device(request, device_id: UUID):
    """Testnachricht an dieses Gerät im Hintergrund; Ergebnis per GET …/devices/{id} (Polling)."""
    sub = _own_device(request, device_id, lock=True)
    if _device_out(sub)["test_status"] == "RUNNING":
        return 202, _device_out(sub)
    verfuegbar, _, hinweis = _webpush_ready()
    if not verfuegbar:
        raise HttpError(400, hinweis)
    sub.test_status, sub.test_gestartet_at = "RUNNING", timezone.now()
    sub.save(update_fields=["test_status", "test_gestartet_at"])
    service.run_in_background(webpush.send_device_test, sub.id)
    return 202, _device_out(sub)


@router.get("/", response=List[ChannelOut])
@allow_roles(ROLE_ADMIN)
def list_channels(request):
    return [_channel_out(c) for c in NotificationChannel.objects.all()]


@router.post("/", response={201: ChannelOut})
@allow_roles(ROLE_ADMIN, message="Benachrichtigungen dürfen nur Administratoren ändern.")
@transaction.atomic
def create_channel(request, payload: ChannelIn):
    require_roles(request, ADMIN_ROLES, ADMIN_REQUIRED)
    channel = NotificationChannel()
    _apply(channel, payload, creating=True)
    channel.save()
    return 201, _channel_out(channel)


@router.get("/{channel_id}", response=ChannelOut)
@allow_roles(ROLE_ADMIN)
def get_channel(request, channel_id: UUID):
    return _channel_out(get_object_or_404(NotificationChannel, pk=channel_id))


@router.put("/{channel_id}", response=ChannelOut)
@allow_roles(ROLE_ADMIN, message="Benachrichtigungen dürfen nur Administratoren ändern.")
@transaction.atomic
def update_channel(request, channel_id: UUID, payload: ChannelIn):
    require_roles(request, ADMIN_ROLES, ADMIN_REQUIRED)
    channel = get_object_or_404(NotificationChannel.objects.select_for_update(), pk=channel_id)
    _apply(channel, payload, creating=False)
    channel.save()
    return _channel_out(channel)


@router.delete("/{channel_id}")
@allow_roles(ROLE_ADMIN, message="Benachrichtigungen dürfen nur Administratoren ändern.")
@transaction.atomic
def delete_channel(request, channel_id: UUID):
    """Löscht den Kanal samt Zustellprotokoll."""
    require_roles(request, ADMIN_ROLES, ADMIN_REQUIRED)
    get_object_or_404(NotificationChannel, pk=channel_id).delete()
    return {"success": True}


@router.post("/{channel_id}/test", response={202: TestStateOut})
@allow_roles(ROLE_ADMIN, message="Benachrichtigungen dürfen nur Administratoren ändern.")
@transaction.atomic
def start_test(request, channel_id: UUID):
    """Startet eine Testnachricht im Hintergrund; das Ergebnis liefert GET …/test (Polling)."""
    require_roles(request, ADMIN_ROLES, ADMIN_REQUIRED)
    channel = get_object_or_404(NotificationChannel.objects.select_for_update(), pk=channel_id)
    if _test_state(channel)["status"] == "RUNNING":
        return 202, _test_state(channel)
    if channel.typ not in service.SENDERS:
        raise HttpError(400, f"Kanaltyp {channel.typ} ist noch nicht verfügbar.")
    now = timezone.now()
    channel.test_status, channel.test_fehler = "RUNNING", ""
    channel.test_gestartet_at, channel.test_beendet_at = now, None
    channel.save(update_fields=["test_status", "test_fehler", "test_gestartet_at", "test_beendet_at"])
    service.run_in_background(_run_test, channel.id)
    return 202, _test_state(channel)


@router.get("/{channel_id}/test", response=TestStateOut)
@allow_roles(ROLE_ADMIN)
def get_test(request, channel_id: UUID):
    return _test_state(get_object_or_404(NotificationChannel, pk=channel_id))


@router.get("/{channel_id}/deliveries", response=List[DeliveryOut])
@allow_roles(ROLE_ADMIN)
def list_deliveries(request, channel_id: UUID):
    """Die letzten 50 Zustellungen des Kanals (neueste zuerst)."""
    channel = get_object_or_404(NotificationChannel, pk=channel_id)
    rows = (
        NotificationDelivery.objects.filter(channel=channel).select_related("event")
        .order_by("-created_at", "-id")[:DELIVERY_LIMIT]
    )
    return [
        {
            "id": d.id,
            "status": d.status,
            "versuche": d.versuche,
            "letzter_fehler": d.letzter_fehler,
            "created_at": d.created_at,
            "sent_at": d.sent_at,
            "next_try_at": d.next_try_at,
            "art": d.event.art,
            "gruppe": d.event.gruppe,
            "code": d.event.code,
            "titel": str((d.event.payload or {}).get("titel") or "")[:200],
        }
        for d in rows
    ]
