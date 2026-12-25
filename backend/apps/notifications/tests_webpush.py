"""TW-417: Web-Push – Geräte-API, Erlaubt-Liste, 410 löscht Abo, Gruppen-/Ruhezeit-Filter, echte Verschlüsselung."""
import base64
import json
import os
from datetime import datetime, time
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.test import TestCase
from django.utils import timezone
from ninja.testing import TestClient

from apps.notifications import service, webpush
from apps.notifications.models import NotificationChannel, NotificationDelivery, NotificationEvent, WebPushSubscription
from apps.projects import secret_box
from apps.system_settings.models import SystemSettings
from config.api import api

KEY = "k" * 40
BASE = "/settings/notifications"
FCM = "https://fcm.googleapis.com/fcm/send/abc123"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _device_keys():
    """Schlüssel wie im Browser: P-256-Paar (p256dh) und 16 Byte auth."""
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    return key, {"p256dh": _b64(public), "auth": _b64(auth)}, auth


def _sync(fn, *args):
    fn(*args)


class _Resp:
    def __init__(self, status=201, reason="Created"):
        self.status_code, self.reason, self.text, self.headers = status, reason, "", {}


class FakeSession:
    """Ersetzt die requests-Session: merkt Aufrufe, antwortet je Endpoint mit einem Statuscode."""

    def __init__(self, status=None):
        self.status = status or {}
        self.calls = []

    def post(self, url, timeout=None, data=None, headers=None, **kwargs):
        self.calls.append({"url": url, "timeout": timeout, "data": data, "headers": dict(headers or {})})
        status = self.status.get(url, 201)
        if isinstance(status, Exception):
            raise status
        return _Resp(status, "Gone" if status == 410 else "X")

    def close(self):
        pass


def _payload(**extra):
    payload = {
        "v": 1, "id": "e1", "art": "halt", "gruppe": "entscheidung", "code": "MERGE_READY",
        "lauf": {"typ": "task", "id": "11111111-1111-1111-1111-111111111111"}, "task": None, "release": None,
        "projekt": "P", "titel": "TW-1 wartet auf „PR mergen“", "text": "Haltegrund", "aktionen": ["merge"],
        "link": "https://kikokon.example.org/tasks?task=1", "zeit": "2026-12-23T10:00:00+01:00", "instanz": "Test",
    }
    payload.update(extra)
    return payload


class WebPushBase(TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        SystemSettings.get_solo()
        SystemSettings.objects.filter(pk=1).update(notify_enabled=True, notify_webpush_contact="mailto:ops@example.org")
        self.admin = TestClient(api, headers={"X-KIKokon-Role": "ADMIN", "X-KIKokon-User": "admin"})
        self.anna = TestClient(api, headers={"X-KIKokon-Role": "DEVELOPER", "X-KIKokon-User": "anna"})
        self.bert = TestClient(api, headers={"X-KIKokon-Role": "DEVELOPER", "X-KIKokon-User": "bert"})

    def _channel(self, **einstellungen):
        resp = self.admin.post(f"{BASE}/", json={
            "typ": "WEBPUSH", "name": "Handy", "einstellungen": einstellungen,
            "gruppen": ["entscheidung", "fehler", "info"],
        })
        self.assertEqual(resp.status_code, 201, resp.content)
        return NotificationChannel.objects.get(pk=resp.json()["id"])

    def _subscribe(self, client=None, endpoint=FCM, **extra):
        _, keys, _ = _device_keys()
        body = {"endpoint": endpoint, "keys": keys, "geraetename": "Handy"}
        body.update(extra)
        return (client or self.anna).post(f"{BASE}/webpush/devices", json=body)


class VapidAndChannelTests(WebPushBase):
    def test_types_list_webpush_without_secret(self):
        typen = {t["typ"]: t for t in self.anna.get(f"{BASE}/types").json()}
        self.assertIn("WEBPUSH", typen)
        self.assertEqual(typen["WEBPUSH"]["geheimnis_label"], "")
        self.assertEqual(typen["WEBPUSH"]["felder"], ["entwarnung"])

    def test_first_channel_generates_encrypted_vapid_pair_once(self):
        self.assertEqual(SystemSettings.get_solo().notify_webpush_vapid_public, "")
        self._channel()
        settings_obj = SystemSettings.get_solo()
        public, private = settings_obj.notify_webpush_vapid_public, settings_obj.notify_webpush_vapid_private
        self.assertEqual(len(base64.urlsafe_b64decode(public + "==")), 65)
        self.assertTrue(private.startswith(secret_box.PREFIX))
        self.assertEqual(len(base64.urlsafe_b64decode(secret_box.decrypt_text(private) + "==")), 32)
        self._channel()
        self.assertEqual(SystemSettings.get_solo().notify_webpush_vapid_public, public)
        config = self.anna.get(f"{BASE}/webpush/config").json()
        self.assertEqual(config, {"verfuegbar": True, "public_key": public, "hinweis": ""})
        # Privater Schlüssel verlässt das Backend nie
        for path in (f"{BASE}/config", f"{BASE}/webpush/config", "/settings/"):
            self.assertNotIn(secret_box.decrypt_text(private), self.admin.get(path).content.decode())
            self.assertNotIn(private, self.admin.get(path).content.decode())

    def test_channel_without_secrets_key_is_rejected(self):
        with patch("apps.projects.secret_box._load_keys", side_effect=secret_box.SecretsKeyMissing("kein Schlüssel")):
            resp = self.admin.post(f"{BASE}/", json={"typ": "WEBPUSH", "name": "Handy"})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(NotificationChannel.objects.exists())
        self.assertEqual(SystemSettings.get_solo().notify_webpush_vapid_private, "")

    def test_channel_rejects_secret_and_bad_entwarnung(self):
        resp = self.admin.post(f"{BASE}/", json={"typ": "WEBPUSH", "name": "H", "geheimnis": "x" * 8})
        self.assertEqual(resp.status_code, 400)
        resp = self.admin.post(f"{BASE}/", json={"typ": "WEBPUSH", "name": "H", "einstellungen": {"entwarnung": "laut"}})
        self.assertEqual(resp.status_code, 400)

    def test_config_contact_and_hosts(self):
        cfg = self.admin.get(f"{BASE}/config").json()
        self.assertIn("fcm.googleapis.com", cfg["notify_webpush_allowed_hosts"])
        self.assertIn("*.notify.windows.com", cfg["notify_webpush_allowed_hosts"])
        self.assertEqual(self.admin.put(f"{BASE}/config", json={"notify_webpush_contact": "ops"}).status_code, 400)
        resp = self.admin.put(f"{BASE}/config", json={"notify_webpush_contact": "https://kikokon.example.org/kontakt"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.anna.put(f"{BASE}/config", json={"notify_webpush_contact": "mailto:a@b.de"}).status_code, 403)

    def test_config_not_available_without_channel(self):
        config = self.anna.get(f"{BASE}/webpush/config").json()
        self.assertFalse(config["verfuegbar"])
        self.assertEqual(self._subscribe().status_code, 400)


class DeviceApiTests(WebPushBase):
    def setUp(self):
        super().setUp()
        self.channel = self._channel()

    def test_subscribe_update_and_delete_own_device(self):
        resp = self._subscribe(gruppen=["fehler"], ruhezeit_von="22:00", ruhezeit_bis="07:00")
        self.assertEqual(resp.status_code, 201, resp.content)
        device = resp.json()
        self.assertEqual((device["gruppen"], device["ruhezeit_von"], device["ruhezeit_bis"]), (["fehler"], "22:00", "07:00"))
        sub = WebPushSubscription.objects.get()
        self.assertEqual((sub.benutzer, sub.geraetename), ("anna", "Handy"))
        # gleicher Endpoint = aktualisieren statt doppelt
        self.assertEqual(self._subscribe(geraetename="Tablet").status_code, 200)
        self.assertEqual(WebPushSubscription.objects.get().geraetename, "Tablet")
        did = device["id"]
        resp = self.anna.put(f"{BASE}/webpush/devices/{did}", json={"gruppen": ["entscheidung", "info"], "ruhezeit_von": None, "ruhezeit_bis": None})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["gruppen"], ["entscheidung", "info"])
        self.assertIsNone(resp.json()["ruhezeit_von"])
        self.assertEqual(self.anna.put(f"{BASE}/webpush/devices/{did}", json={"ruhezeit_von": "22:00"}).status_code, 400)
        self.assertEqual(self.anna.put(f"{BASE}/webpush/devices/{did}", json={"gruppen": ["alles"]}).status_code, 400)
        # Fremde sehen und löschen das Gerät nicht
        self.assertEqual(self.bert.get(f"{BASE}/webpush/devices").json(), [])
        self.assertEqual(self.bert.delete(f"{BASE}/webpush/devices/{did}").status_code, 404)
        self.assertEqual(self.anna.delete(f"{BASE}/webpush/devices/{did}").status_code, 200)
        self.assertFalse(WebPushSubscription.objects.exists())

    def test_allow_list(self):
        for endpoint in (
            "https://evil.example.org/push",
            "http://fcm.googleapis.com/fcm/send/x",
            "https://fcm.googleapis.com:8443/fcm/send/x",
            "https://user:pw@fcm.googleapis.com/x",
            "https://notify.windows.com/x",
            "https://fcm.googleapis.com.evil.org/x",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self._subscribe(endpoint=endpoint).status_code, 400)
        for endpoint in (
            "https://wns2-par02p.notify.windows.com/w/?token=x",
            "https://web.push.apple.com/QGx",
            "https://updates.push.services.mozilla.com/wpush/v2/x",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self._subscribe(endpoint=endpoint).status_code, 201)
        SystemSettings.objects.filter(pk=1).update(notify_webpush_allowed_hosts="push.example.org")
        self.assertEqual(self._subscribe(endpoint="https://push.example.org/x").status_code, 201)
        self.assertEqual(self._subscribe(endpoint="https://fcm.googleapis.com/fcm/send/neu").status_code, 400)

    def test_invalid_keys_rejected(self):
        body = {"endpoint": FCM, "keys": {"p256dh": "abc", "auth": "def"}}
        self.assertEqual(self.anna.post(f"{BASE}/webpush/devices", json=body).status_code, 400)

    def test_max_20_devices_per_user(self):
        for i in range(webpush.MAX_PER_USER):
            self.assertEqual(self._subscribe(endpoint=f"{FCM}{i}").status_code, 201)
        resp = self._subscribe(endpoint=f"{FCM}-zuviel")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("20", resp.json()["detail"])
        self.assertEqual(self._subscribe(endpoint=f"{FCM}0").status_code, 200)  # bestehendes Gerät aktualisieren geht
        self.assertEqual(self._subscribe(client=self.bert, endpoint=f"{FCM}-bert").status_code, 201)

    @patch("apps.notifications.service.run_in_background", side_effect=_sync)
    def test_device_test_message(self, _):
        did = self._subscribe().json()["id"]
        fake = FakeSession()
        with patch("apps.notifications.webpush._session", return_value=fake):
            resp = self.anna.post(f"{BASE}/webpush/devices/{did}/test")
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(len(fake.calls), 1)
        device = self.anna.get(f"{BASE}/webpush/devices/{did}").json()
        self.assertEqual(device["test_status"], "SENT")
        self.assertIsNotNone(device["zuletzt"])
        self.assertEqual(self.bert.post(f"{BASE}/webpush/devices/{did}/test").status_code, 404)

    @patch("apps.notifications.service.run_in_background", side_effect=_sync)
    def test_device_test_410_removes_device(self, _):
        did = self._subscribe().json()["id"]
        with patch("apps.notifications.webpush._session", return_value=FakeSession({FCM: 410})):
            self.assertEqual(self.anna.post(f"{BASE}/webpush/devices/{did}/test").status_code, 202)
        self.assertFalse(WebPushSubscription.objects.exists())
        self.assertEqual(self.anna.get(f"{BASE}/webpush/devices/{did}").status_code, 404)


class SenderTests(WebPushBase):
    def setUp(self):
        super().setUp()
        self.channel = self._channel()

    def _sub(self, endpoint=FCM, user="anna", **fields):
        key, keys, auth = _device_keys()
        sub = WebPushSubscription.objects.create(endpoint=endpoint, benutzer=user, **keys, **fields)
        return sub, key, auth

    def _send(self, payload, status=None):
        fake = FakeSession(status)
        with patch("apps.notifications.webpush._session", return_value=fake):
            webpush.send(NotificationChannel.objects.get(pk=self.channel.pk), payload)
        return fake

    def test_real_encryption_ttl_urgency_and_vapid(self):
        import http_ece

        _, key, auth = self._sub()
        fake = self._send(_payload())
        call = fake.calls[0]
        headers = {k.lower(): v for k, v in call["headers"].items()}
        self.assertEqual(call["url"], FCM)
        self.assertEqual(call["timeout"], webpush.TIMEOUT_SECONDS)
        self.assertEqual(headers["ttl"], str(12 * 3600))
        self.assertEqual(headers["urgency"], "high")
        self.assertEqual(headers["content-encoding"], "aes128gcm")
        self.assertTrue(headers["authorization"].startswith("vapid t="))
        self.assertIn(SystemSettings.get_solo().notify_webpush_vapid_public, headers["authorization"])
        plain = http_ece.decrypt(call["data"], private_key=key, auth_secret=auth, version="aes128gcm")
        self.assertEqual(json.loads(plain), _payload())
        sub = WebPushSubscription.objects.get()
        self.assertIsNotNone(sub.zuletzt)
        # info -> normal (Geräte haben ab Werk nur Entscheidung und Fehler)
        WebPushSubscription.objects.update(gruppen=["info"])
        fake = self._send(_payload(gruppe="info"))
        self.assertEqual({k.lower(): v for k, v in fake.calls[0]["headers"].items()}["urgency"], "normal")

    def test_gone_deletes_only_that_device(self):
        self._sub()
        self._sub(endpoint=FCM + "x")
        fake = self._send(_payload(), status={FCM: 410})
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(list(WebPushSubscription.objects.values_list("endpoint", flat=True)), [FCM + "x"])

    def test_404_deletes_and_all_gone_is_permanent(self):
        self._sub()
        with self.assertRaises(service.PermanentFailure):
            self._send(_payload(), status={FCM: 404})
        self.assertFalse(WebPushSubscription.objects.exists())

    def test_server_error_retries_and_keeps_device(self):
        self._sub()
        with self.assertRaises(ConnectionError) as ctx:
            self._send(_payload(), status={FCM: 503})
        self.assertNotIsInstance(ctx.exception, service.PermanentFailure)
        sub = WebPushSubscription.objects.get()
        self.assertIn("503", sub.letzter_fehler)
        self.assertNotIn("abc123", sub.letzter_fehler)  # kein Endpoint-Pfad im Fehlertext

    def test_partial_success_counts_as_sent(self):
        self._sub()
        self._sub(endpoint=FCM + "x")
        self._send(_payload(), status={FCM + "x": 503})
        self.assertIn("503", WebPushSubscription.objects.get(endpoint=FCM + "x").letzter_fehler)

    def test_group_filter_per_device(self):
        self._sub(gruppen=["fehler"])
        self._sub(endpoint=FCM + "x", gruppen=["entscheidung"])
        fake = self._send(_payload(gruppe="entscheidung"))
        self.assertEqual([c["url"] for c in fake.calls], [FCM + "x"])
        with self.assertRaises(service.SkipDelivery):
            self._send(_payload(gruppe="kontingent"))

    def test_quiet_hours_per_device(self):
        self._sub(ruhezeit_von=time(22, 0), ruhezeit_bis=time(7, 0))
        self._sub(endpoint=FCM + "x")
        night = timezone.make_aware(datetime(2026, 12, 20, 23, 30), timezone.get_current_timezone())
        with patch("apps.notifications.webpush.timezone.now", return_value=night):
            fake = self._send(_payload())
        self.assertEqual([c["url"] for c in fake.calls], [FCM + "x"])
        morning = timezone.make_aware(datetime(2026, 12, 21, 8, 0), timezone.get_current_timezone())
        with patch("apps.notifications.webpush.timezone.now", return_value=morning):
            fake = self._send(_payload())
        self.assertEqual(len(fake.calls), 2)

    def test_test_message_ignores_device_filters(self):
        self._sub(gruppen=[])
        fake = self._send(service.test_payload())
        self.assertEqual(len(fake.calls), 1)

    def test_halt_ende_still_or_none(self):
        self._sub()
        fake = self._send(_payload(art="halt_ende"))  # Standard: still ersetzen
        self.assertEqual(len(fake.calls), 1)
        NotificationChannel.objects.filter(pk=self.channel.pk).update(einstellungen={"entwarnung": "keine"})
        with self.assertRaises(service.SkipDelivery):
            self._send(_payload(art="halt_ende"))

    def test_missing_contact_is_permanent(self):
        self._sub()
        SystemSettings.objects.filter(pk=1).update(notify_webpush_contact="")
        with self.assertRaises(service.PermanentFailure):
            self._send(_payload())

    def test_host_removed_from_allow_list_is_not_contacted(self):
        self._sub()
        SystemSettings.objects.filter(pk=1).update(notify_webpush_allowed_hosts="web.push.apple.com")
        with self.assertRaises(service.PermanentFailure):
            fake = FakeSession()
            with patch("apps.notifications.webpush._session", return_value=fake):
                webpush.send(NotificationChannel.objects.get(pk=self.channel.pk), _payload())
        self.assertEqual(fake.calls, [])
        self.assertTrue(WebPushSubscription.objects.exists())

    def test_session_does_not_follow_redirects_or_env(self):
        session = webpush._session()
        self.assertFalse(session.trust_env)
        with patch("requests.Session.request", return_value=_Resp(301)) as req:
            session.post(FCM, data=b"x")
        self.assertIs(req.call_args.kwargs["allow_redirects"], False)

    def test_delivery_through_service_records_status(self):
        self._sub()
        event = NotificationEvent.objects.create(
            art="halt", gruppe="entscheidung", code="MERGE_READY", lauf_typ="task",
            lauf_id="11111111-1111-1111-1111-111111111111", payload=_payload(), dedupe_key="k",
        )
        delivery = NotificationDelivery.objects.create(event=event, channel=self.channel, next_try_at=timezone.now())
        with patch("apps.notifications.webpush._session", return_value=FakeSession({FCM: 410})):
            service.deliver_due()
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, "FAILED")
        self.assertFalse(WebPushSubscription.objects.exists())

    def test_host_matching(self):
        patterns = webpush.parse_allowed_hosts("fcm.googleapis.com\n*.notify.windows.com, # x\nhttps://web.push.apple.com/")
        self.assertEqual(patterns, ["fcm.googleapis.com", "*.notify.windows.com", "web.push.apple.com"])
        self.assertTrue(webpush.host_allowed("a.b.notify.windows.com", patterns))
        self.assertFalse(webpush.host_allowed("notify.windows.com", patterns))
        self.assertFalse(webpush.host_allowed("xnotify.windows.com", patterns))
        self.assertTrue(webpush.host_allowed("web.push.apple.com", patterns))
