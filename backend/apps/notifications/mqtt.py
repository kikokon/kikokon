"""Benachrichtigungen (TW-413): Kanaltyp MQTT über paho-mqtt 2.x (reines Python, ARM64 ohne C-Extensions).

Je Versand: verbinden, veröffentlichen, auf PUBACK warten (Zeitlimit 10 s gesamt), trennen. Kein Dauerprozess.

Topics (``<präfix>`` Standard ``kikokon/<instanz>``):
- ``<präfix>/ereignis/<gruppe>/<code>`` mit der Nutzlast, nicht retained.
- ``<präfix>/offen/<lauf-typ>/<lauf-id>`` retained mit der Nutzlast bei ``halt``; leere retained Nachricht
  bei ``halt_ende`` (löscht den Stand beim Broker).

Einstellungen im Kanal (``NotificationChannel.einstellungen``): host, port, tls, tls_ca_pruefen, ca_zertifikat,
benutzer, client_id, topic_praefix, qos. Das Passwort liegt nur verschlüsselt in ``NotificationChannel.geheimnis``
und erscheint nie in Fehlertexten oder Logs.
"""
from __future__ import annotations

import json
import re
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from .service import register_sender

TYP = "MQTT"
TIMEOUT_SECONDS = 10.0
DEFAULT_PORT = 1883
DEFAULT_TLS_PORT = 8883
DEFAULT_QOS = 1
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_TOPIC_FORBIDDEN = ("+", "#", "\x00")


@dataclass
class MqttConfig:
    host: str
    port: int
    tls: bool
    tls_ca_pruefen: bool
    ca_zertifikat: str
    benutzer: str
    client_id: str
    topic_praefix: str
    qos: int


def _slug(value: str) -> str:
    slug = _SLUG_RE.sub("-", (value or "").strip().lower()).strip("-")
    return slug or "instanz"


def _as_bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "ja", "an", "on", "yes")
    return bool(value)


def _topic_part(value: Any, fallback: str) -> str:
    """Ein Topic-Segment ohne ``/``, Platzhalter oder Leerraum."""
    text = re.sub(r"[/+#\s\x00]+", "_", str(value or "").strip())
    return text or fallback


def build_config(einstellungen: Optional[Dict[str, Any]], instanz: str = "") -> MqttConfig:
    """Prüft die Kanaleinstellungen und ergänzt Standardwerte. ValueError mit verständlichem Text."""
    data = einstellungen if isinstance(einstellungen, dict) else {}
    host = str(data.get("host") or "").strip()
    if not host:
        raise ValueError("MQTT: Host fehlt.")
    if any(c.isspace() for c in host) or "/" in host:
        raise ValueError("MQTT: Host ist ungültig (nur Name oder IP-Adresse, ohne Schema).")
    tls = _as_bool(data.get("tls"), False)
    raw_port = data.get("port")
    try:
        port = int(raw_port) if raw_port not in (None, "") else (DEFAULT_TLS_PORT if tls else DEFAULT_PORT)
    except (TypeError, ValueError):
        raise ValueError("MQTT: Port muss eine Zahl sein.") from None
    if not 1 <= port <= 65535:
        raise ValueError("MQTT: Port muss zwischen 1 und 65535 liegen.")
    raw_qos = data.get("qos")
    try:
        qos = int(raw_qos) if raw_qos not in (None, "") else DEFAULT_QOS
    except (TypeError, ValueError):
        raise ValueError("MQTT: QoS muss 0 oder 1 sein.") from None
    if qos not in (0, 1):
        raise ValueError("MQTT: QoS muss 0 oder 1 sein.")
    slug = _slug(instanz)
    client_id = str(data.get("client_id") or "").strip() or f"kikokon-{slug}"
    prefix = str(data.get("topic_praefix") or "").strip().strip("/") or f"kikokon/{slug}"
    if any(c in prefix for c in _TOPIC_FORBIDDEN) or "//" in prefix:
        raise ValueError("MQTT: Topic-Präfix darf weder +, # noch leere Ebenen enthalten.")
    return MqttConfig(
        host=host,
        port=port,
        tls=tls,
        tls_ca_pruefen=_as_bool(data.get("tls_ca_pruefen"), True),
        ca_zertifikat=str(data.get("ca_zertifikat") or "").strip(),
        benutzer=str(data.get("benutzer") or "").strip(),
        client_id=client_id[:128],
        topic_praefix=prefix,
        qos=qos,
    )


def messages_for(payload: Dict[str, Any], prefix: str) -> List[Tuple[str, bytes, bool]]:
    """(Topic, Nutzlast, retain) je zu veröffentlichender Nachricht."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    art = str(payload.get("art") or "")
    gruppe = _topic_part(payload.get("gruppe"), "info")
    code = _topic_part(payload.get("code"), art.upper() or "EREIGNIS")
    out = [(f"{prefix}/ereignis/{gruppe}/{code}", body, False)]
    lauf = payload.get("lauf") if isinstance(payload.get("lauf"), dict) else None
    if lauf and lauf.get("typ") and lauf.get("id") and art in ("halt", "halt_ende"):
        open_topic = f"{prefix}/offen/{_topic_part(lauf['typ'], 'lauf')}/{_topic_part(lauf['id'], 'id')}"
        out.append((open_topic, body if art == "halt" else b"", True))
    return out


def _tls_context(cfg: MqttConfig) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    if cfg.ca_zertifikat:
        try:
            ctx.load_verify_locations(cadata=cfg.ca_zertifikat)
        except (ssl.SSLError, ValueError) as exc:
            raise ValueError(f"MQTT: CA-Zertifikat ist ungültig ({type(exc).__name__}).") from None
    if not cfg.tls_ca_pruefen:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def publish(cfg: MqttConfig, password: str, messages: List[Tuple[str, bytes, bool]],
            timeout: Optional[float] = None) -> None:
    """Verbindet, veröffentlicht alle Nachrichten, wartet auf PUBACK und trennt. Wirft bei Fehler/Zeitlimit."""
    from paho.mqtt import client as mqtt_client

    timeout = TIMEOUT_SECONDS if timeout is None else timeout
    deadline = time.monotonic() + timeout
    connected = threading.Event()
    result: Dict[str, Any] = {}

    def on_connect(_client, _userdata, _flags, reason_code, _properties=None):
        result["rc"] = reason_code
        connected.set()

    client = mqtt_client.Client(
        mqtt_client.CallbackAPIVersion.VERSION2,
        client_id=cfg.client_id,
        protocol=mqtt_client.MQTTv311,
        reconnect_on_failure=False,
    )
    client.on_connect = on_connect
    client.connect_timeout = timeout
    if cfg.benutzer:
        client.username_pw_set(cfg.benutzer, password or None)
    if cfg.tls:
        client.tls_set_context(_tls_context(cfg))
    started = False
    try:
        client.connect(cfg.host, cfg.port, keepalive=max(int(timeout) * 3, 10))
        client.loop_start()
        started = True
        if not connected.wait(max(0.0, deadline - time.monotonic())):
            raise TimeoutError(f"MQTT: keine Antwort von {cfg.host}:{cfg.port} innerhalb von {timeout:g} s (CONNACK).")
        rc = result.get("rc")
        if getattr(rc, "is_failure", False):
            raise ConnectionError(f"MQTT: Broker lehnt die Verbindung ab ({rc}).")
        infos = [client.publish(topic, body, qos=cfg.qos, retain=retain) for topic, body, retain in messages]
        for info in infos:
            info.wait_for_publish(max(0.0, deadline - time.monotonic()))
            if not info.is_published():
                raise TimeoutError(f"MQTT: keine Bestätigung (PUBACK) innerhalb von {timeout:g} s.")
    finally:
        try:
            client.disconnect()
        except Exception:
            pass
        if started:
            try:
                client.loop_stop()
            except Exception:
                pass


def _instanz(payload: Dict[str, Any]) -> str:
    instanz = str(payload.get("instanz") or "").strip()
    if instanz:
        return instanz
    try:
        from .service import _settings

        settings_obj = _settings()
        return (settings_obj.notify_instance_name or "").strip() or getattr(settings_obj, "brand_product_name", "")
    except Exception:
        return ""


@register_sender(TYP)
def send(channel, payload: Dict[str, Any]) -> None:
    """Versender für die Registry: veröffentlicht die Nutzlast. Fehler werfen (Wiederholung über den Dienst)."""
    cfg = build_config(channel.einstellungen, _instanz(payload))
    password = channel.get_geheimnis() if cfg.benutzer else ""
    publish(cfg, password, messages_for(payload, cfg.topic_praefix))
