"""TW-413: Kanal MQTT – mit gemocktem paho-Client, ohne Netz."""
import json
import os
import ssl
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.notifications import mqtt, service
from apps.notifications.models import NotificationChannel, NotificationDelivery
from apps.projects import secret_box
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

KEY = "k" * 40
PASSWORD = "mqtt-" + "x" * 12  # zur Laufzeit gebaut (kein fester Geheimnistext fuer gitleaks)


class FakeReason:
    def __init__(self, failure=False, text="Success"):
        self.is_failure = failure
        self.text = text

    def __str__(self):
        return self.text


class FakeInfo:
    def __init__(self, published=True):
        self.published = published
        self.waited = None

    def wait_for_publish(self, timeout=None):
        self.waited = timeout

    def is_published(self):
        return self.published


class FakeClient:
    """Nachbau der genutzten paho-2.x-Schnittstelle; merkt sich alle Aufrufe."""

    instances = []
    connack = True          # False = Broker antwortet nicht (Zeitlimit)
    reason = FakeReason()
    published = True        # False = kein PUBACK
    connect_error = None

    def __init__(self, callback_api_version, client_id="", protocol=None, reconnect_on_failure=True, **_):
        self.callback_api_version = callback_api_version
        self.client_id = client_id
        self.reconnect_on_failure = reconnect_on_failure
        self.on_connect = None
        self.connect_timeout = None
        self.credentials = None
        self.tls_context = None
        self.connected_to = None
        self.published_msgs = []
        self.infos = []
        self.disconnected = False
        self.loop_stopped = False
        FakeClient.instances.append(self)

    def username_pw_set(self, username, password=None):
        self.credentials = (username, password)

    def tls_set_context(self, context):
        self.tls_context = context

    def connect(self, host, port=1883, keepalive=60):
        if FakeClient.connect_error:
            raise FakeClient.connect_error
        self.connected_to = (host, port)

    def loop_start(self):
        if FakeClient.connack:
            self.on_connect(self, None, {}, FakeClient.reason, None)

    def loop_stop(self):
        self.loop_stopped = True

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.published_msgs.append((topic, payload, qos, retain))
        info = FakeInfo(FakeClient.published)
        self.infos.append(info)
        return info

    def disconnect(self):
        self.disconnected = True


def _sync(fn, *args):
    fn(*args)


@override_settings(TIME_ZONE="Europe/Vienna")
@patch("apps.notifications.service.run_in_background", side_effect=_sync)
@patch("apps.ai_assistant.automation.run_in_background")
class MqttChannelTests(TestCase):
    def setUp(self):
        FakeClient.instances = []
        FakeClient.connack = True
        FakeClient.reason = FakeReason()
        FakeClient.published = True
        FakeClient.connect_error = None
        for patcher in (
            patch("paho.mqtt.client.Client", FakeClient),
            patch.dict(os.environ, {secret_box.KEY_ENV: KEY}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        settings_obj = SystemSettings.get_solo()
        settings_obj.notify_enabled = True
        settings_obj.notify_base_url = "https://kikokon.example.org"
        settings_obj.notify_instance_name = "Test Pi"
        settings_obj.save()
        self.project = Project.objects.create(name="Demo")
        self.task = Task.objects.create(title="Login reparieren", project=self.project, status="IN_PROGRESS")
        self.run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="CI_WAIT")
        self.channel = NotificationChannel(
            typ="MQTT", name="Mosquitto",
            einstellungen={"host": "broker.example.org", "benutzer": "kikokon"},
        )
        self.channel.set_geheimnis(PASSWORD)
        self.channel.save()

    def _halt(self, code="MERGE_READY"):
        run = AutomationRun.objects.get(pk=self.run.pk)
        return automation._halt(run, code, "PR #7 ist grün.", ["merge"])

    def _all_msgs(self):
        return [m for c in FakeClient.instances for m in c.published_msgs]

    # -- Registry & Topics ---------------------------------------------------
    def test_registered_in_registry(self, *_):
        self.assertIs(service.SENDERS.get("MQTT"), mqtt.send)

    def test_halt_publishes_event_and_retained_open_state(self, *_):
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual((delivery.status, delivery.versuche), ("SENT", 1))
        client = FakeClient.instances[0]
        self.assertEqual(client.connected_to, ("broker.example.org", 1883))
        self.assertEqual(client.client_id, "kikokon-test-pi")
        self.assertEqual(client.credentials, ("kikokon", PASSWORD))
        self.assertFalse(client.reconnect_on_failure)
        self.assertIsNone(client.tls_context)
        self.assertTrue(client.disconnected and client.loop_stopped)
        (t1, body1, qos1, retain1), (t2, body2, qos2, retain2) = client.published_msgs
        self.assertEqual(t1, "kikokon/test-pi/ereignis/entscheidung/MERGE_READY")
        self.assertFalse(retain1)
        self.assertEqual(t2, f"kikokon/test-pi/offen/task/{self.run.pk}")
        self.assertTrue(retain2)
        self.assertEqual((qos1, qos2), (1, 1))
        payload = json.loads(body1.decode("utf-8"))
        self.assertEqual(payload["art"], "halt")
        self.assertEqual(payload["instanz"], "Test Pi")
        self.assertEqual(body1, body2)
        self.assertNotIn(PASSWORD, body1.decode("utf-8"))
        for info in client.infos:
            self.assertIsNotNone(info.waited)
            self.assertLessEqual(info.waited, mqtt.TIMEOUT_SECONDS)

    def test_halt_end_clears_retained_state(self, *_):
        self._halt()
        run = AutomationRun.objects.get(pk=self.run.pk)
        service.halt_ended(run, "fortgesetzt")
        (t1, _b, _q, retain1), (t2, body2, _q2, retain2) = FakeClient.instances[1].published_msgs
        self.assertEqual(t1, "kikokon/test-pi/ereignis/entscheidung/MERGE_READY")
        self.assertFalse(retain1)
        self.assertEqual(t2, f"kikokon/test-pi/offen/task/{self.run.pk}")
        self.assertEqual((body2, retain2), (b"", True))

    def test_other_arts_only_publish_event_topic(self, *_):
        msgs = mqtt.messages_for(
            {"art": "fertig", "gruppe": "info", "code": "DONE", "lauf": {"typ": "release", "id": "abc"}}, "p",
        )
        self.assertEqual([(t, r) for t, _b, r in msgs], [("p/ereignis/info/DONE", False)])

    def test_custom_prefix_client_id_qos(self, *_):
        self.channel.einstellungen = {
            "host": "10.0.0.5", "port": "1884", "topic_praefix": "/team/kikokon/", "client_id": "kk-1", "qos": 0,
        }
        self.channel.save()
        self._halt()
        client = FakeClient.instances[0]
        self.assertEqual(client.connected_to, ("10.0.0.5", 1884))
        self.assertEqual(client.client_id, "kk-1")
        self.assertIsNone(client.credentials)  # ohne Benutzer kein Login
        self.assertEqual(client.published_msgs[0][0], "team/kikokon/ereignis/entscheidung/MERGE_READY")
        self.assertEqual(client.published_msgs[0][2], 0)

    # -- TLS -------------------------------------------------------------------
    def test_tls_defaults_verify_and_port_8883(self, *_):
        cfg = mqtt.build_config({"host": "b.example.org", "tls": True}, "x")
        self.assertEqual((cfg.port, cfg.tls, cfg.tls_ca_pruefen), (8883, True, True))
        self.channel.einstellungen = {"host": "b.example.org", "tls": True}
        self.channel.save()
        self._halt()
        client = FakeClient.instances[0]
        self.assertEqual(client.connected_to, ("b.example.org", 8883))
        self.assertIsInstance(client.tls_context, ssl.SSLContext)
        self.assertEqual(client.tls_context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(client.tls_context.check_hostname)

    def test_tls_without_ca_check(self, *_):
        self.channel.einstellungen = {"host": "b.example.org", "tls": True, "tls_ca_pruefen": False}
        self.channel.save()
        self._halt()
        ctx = FakeClient.instances[0].tls_context
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertFalse(ctx.check_hostname)

    def test_tls_custom_ca_text(self, *_):
        cfg = mqtt.build_config({"host": "b", "tls": True, "ca_zertifikat": "-----BEGIN CERTIFICATE-----\nkaputt"}, "x")
        with self.assertRaisesRegex(ValueError, "CA-Zertifikat"):
            mqtt._tls_context(cfg)
        cfg.ca_zertifikat = "PEM"
        with patch("ssl.SSLContext.load_verify_locations") as load:
            mqtt._tls_context(cfg)
        load.assert_called_once_with(cadata="PEM")

    def test_invalid_settings(self, *_):
        for data, msg in (
            ({}, "Host fehlt"),
            ({"host": "mqtt://b"}, "Host ist ungültig"),
            ({"host": "b", "port": "x"}, "Port"),
            ({"host": "b", "port": 70000}, "Port"),
            ({"host": "b", "qos": 2}, "QoS"),
            ({"host": "b", "topic_praefix": "a/#"}, "Präfix"),
        ):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, msg):
                mqtt.build_config(data, "x")

    # -- Fehler, Zeitlimit, Wiederholung ---------------------------------------
    def test_timeout_fails_with_retry_and_without_password(self, *_):
        FakeClient.connack = False
        with patch.object(mqtt, "TIMEOUT_SECONDS", 0.05):
            self.assertEqual(self._halt(), automation.STOP)
            self.assertEqual(AutomationRun.objects.get(pk=self.run.pk).state, "HALTED")
            delivery = NotificationDelivery.objects.get()
            self.assertEqual((delivery.status, delivery.versuche), ("PENDING", 1))
            self.assertIn("TimeoutError", delivery.letzter_fehler)
            self.assertIsNotNone(delivery.next_try_at)
            for _ in range(service.MAX_ATTEMPTS - 1):
                service.deliver_due(now=delivery.next_try_at + timedelta(seconds=1))
                delivery.refresh_from_db()
        self.assertEqual((delivery.status, delivery.versuche), ("FAILED", service.MAX_ATTEMPTS))
        self.assertNotIn(PASSWORD, delivery.letzter_fehler)
        self.assertTrue(all(c.disconnected for c in FakeClient.instances))
        self.assertEqual(self._all_msgs(), [])

    def test_missing_puback_is_timeout(self, *_):
        FakeClient.published = False
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual(delivery.status, "PENDING")
        self.assertIn("PUBACK", delivery.letzter_fehler)
        # Wiederholung klappt, sobald der Broker bestätigt
        FakeClient.published = True
        NotificationDelivery.objects.update(next_try_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(service.deliver_due(), 1)

    def test_refused_connection_and_error_without_password(self, *_):
        FakeClient.reason = FakeReason(failure=True, text="Not authorized")
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertIn("Not authorized", delivery.letzter_fehler)
        FakeClient.connect_error = OSError(f"connect failed for kikokon:{PASSWORD}@broker")
        NotificationDelivery.objects.update(next_try_at=timezone.now() - timedelta(seconds=1))
        service.deliver_due()
        delivery.refresh_from_db()
        self.assertEqual(delivery.versuche, 2)
        self.assertNotIn(PASSWORD, delivery.letzter_fehler)

    # -- Testnachricht ----------------------------------------------------------
    def test_send_test_message(self, *_):
        ok, error = service.send_test(self.channel)
        self.assertEqual((ok, error), (True, ""))
        (topic, body, _qos, retain), = FakeClient.instances[0].published_msgs
        self.assertEqual(topic, "kikokon/test-pi/ereignis/info/TEST")
        self.assertFalse(retain)
        payload = json.loads(body)
        self.assertEqual((payload["art"], payload["gruppe"], payload["v"]), ("test", "info", 1))
        self.assertEqual(payload["link"], "https://kikokon.example.org/settings")

    def test_send_test_message_reports_error(self, *_):
        FakeClient.connect_error = ConnectionRefusedError(f"refused password={PASSWORD}")
        ok, error = service.send_test(self.channel)
        self.assertFalse(ok)
        self.assertIn("ConnectionRefusedError", error)
        self.assertNotIn(PASSWORD, error)
