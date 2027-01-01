"""TW-416: API unter /settings/notifications – Rollen, maskiertes Geheimnis, Test per Polling, Protokoll."""
import os
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from config.test_client import JsonTestClient

from apps.notifications import router as notif_router
from apps.notifications import service
from apps.notifications.models import NotificationChannel, NotificationDelivery, NotificationEvent
from apps.projects import secret_box
from apps.system_settings.models import SystemSettings
from config.api import api

KEY = "k" * 40
SECRET = "pw-" + "q" * 14  # zur Laufzeit gebaut (kein fester Geheimnistext fuer gitleaks)
BASE = "/settings/notifications"


def _sync(fn, *args):
    fn(*args)


def _mqtt(**extra):
    body = {
        "typ": "MQTT", "name": "Broker", "einstellungen": {"host": "broker.example.org", "benutzer": "kikokon"},
        "gruppen": ["entscheidung", "fehler"],
    }
    body.update(extra)
    return body


class NotificationApiTests(TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.admin = JsonTestClient.as_user(api, "admin-test", admin=True)
        self.dev = JsonTestClient.as_user(api)

    def _create(self, **extra):
        resp = self.admin.post(f"{BASE}/", json=_mqtt(**extra))
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.json()

    # -- Typen ----------------------------------------------------------------
    def test_types_only_registered_senders(self):
        typen = [t["typ"] for t in self.dev.get(f"{BASE}/types").json()]
        self.assertEqual(typen, ["MQTT", "EMAIL", "WEBHOOK", "WEBPUSH"])  # Web-Push seit TW-417
        with patch.dict(service.SENDERS):
            service.SENDERS.pop("WEBPUSH")
            typen = [t["typ"] for t in self.dev.get(f"{BASE}/types").json()]
        self.assertNotIn("WEBPUSH", typen)

    def test_unavailable_type_cannot_be_created(self):
        with patch.dict(service.SENDERS):
            service.SENDERS.pop("WEBPUSH")
            resp = self.admin.post(f"{BASE}/", json=_mqtt(typ="WEBPUSH"))
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(NotificationChannel.objects.exists())

    # -- Rollen ---------------------------------------------------------------
    def test_non_admin_cannot_write(self):
        self.assertEqual(self.dev.post(f"{BASE}/", json=_mqtt()).status_code, 403)
        channel = self._create()
        cid = channel["id"]
        self.assertEqual(self.dev.put(f"{BASE}/{cid}", json={"name": "X"}).status_code, 403)
        self.assertEqual(self.dev.delete(f"{BASE}/{cid}").status_code, 403)
        self.assertEqual(self.dev.post(f"{BASE}/{cid}/test").status_code, 403)
        self.assertEqual(self.dev.put(f"{BASE}/config", json={"notify_enabled": True}).status_code, 403)
        self.assertEqual(NotificationChannel.objects.get().name, "Broker")
        self.assertFalse(SystemSettings.get_solo().notify_enabled)

    def test_non_admin_can_read_shared_config_only(self):
        cid = self._create()["id"]
        self.assertEqual(self.dev.get(f"{BASE}/").status_code, 403)
        self.assertEqual(self.dev.get(f"{BASE}/{cid}/deliveries").status_code, 403)
        self.assertEqual(self.dev.get(f"{BASE}/config").status_code, 200)

    # -- Geheimnis ------------------------------------------------------------
    def test_secret_masked_and_encrypted(self):
        data = self._create(geheimnis=SECRET)
        self.assertTrue(data["has_geheimnis"])
        self.assertNotIn("geheimnis", data)
        listing = self.admin.get(f"{BASE}/")
        self.assertNotIn(SECRET, listing.content.decode())
        self.assertNotIn(NotificationChannel.objects.get().geheimnis, listing.content.decode())
        channel = NotificationChannel.objects.get()
        self.assertTrue(channel.geheimnis.startswith(secret_box.PREFIX))
        self.assertEqual(channel.get_geheimnis(), SECRET)

    def test_empty_secret_keeps_value_and_delete_flag_clears(self):
        cid = self._create(geheimnis=SECRET)["id"]
        resp = self.admin.put(f"{BASE}/{cid}", json={"name": "Broker 2", "geheimnis": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["has_geheimnis"])
        self.assertEqual(NotificationChannel.objects.get().get_geheimnis(), SECRET)
        resp = self.admin.put(f"{BASE}/{cid}", json={"geheimnis_loeschen": True})
        self.assertFalse(resp.json()["has_geheimnis"])

    def test_secret_keys_in_settings_are_dropped(self):
        data = self._create(einstellungen={"host": "broker.example.org", "passwort": SECRET})
        self.assertNotIn("passwort", data["einstellungen"])
        self.assertNotIn(SECRET, str(NotificationChannel.objects.get().einstellungen))

    def test_secret_without_key_is_rejected(self):
        with patch.dict(os.environ, {secret_box.KEY_ENV: ""}):
            resp = self.admin.post(f"{BASE}/", json=_mqtt(geheimnis=SECRET))
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(NotificationChannel.objects.exists())

    # -- Validierung ----------------------------------------------------------
    def test_invalid_settings_rejected_with_message(self):
        resp = self.admin.post(f"{BASE}/", json=_mqtt(einstellungen={"host": ""}))
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Host fehlt", resp.json()["detail"])
        resp = self.admin.post(f"{BASE}/", json=_mqtt(gruppen=["unbekannt"]))
        self.assertEqual(resp.status_code, 400)
        resp = self.admin.post(f"{BASE}/", json=_mqtt(ruhezeit_von="22:00"))
        self.assertEqual(resp.status_code, 400)

    def test_defaults_and_quiet_time(self):
        resp = self.admin.post(f"{BASE}/", json={
            "typ": "MQTT", "name": "Nacht", "einstellungen": {"host": "broker.example.org"},
            "ruhezeit_von": "22:00", "ruhezeit_bis": "06:30", "ruhezeit_modus": "morgens_sammeln",
        })
        data = resp.json()
        self.assertEqual(data["gruppen"], ["entscheidung", "fehler"])
        self.assertEqual((data["ruhezeit_von"], data["ruhezeit_bis"]), ("22:00", "06:30"))
        self.assertEqual(data["ruhezeit_modus"], "morgens_sammeln")
        resp = self.admin.put(f"{BASE}/{data['id']}", json={"ruhezeit_von": None, "ruhezeit_bis": None})
        self.assertIsNone(resp.json()["ruhezeit_von"])

    def test_webhook_can_be_saved_before_allowlist(self):
        resp = self.admin.post(f"{BASE}/", json={
            "typ": "WEBHOOK", "name": "ntfy", "einstellungen": {"url": "https://ntfy.example.org/kikokon"},
        })
        self.assertEqual(resp.status_code, 201, resp.content)
        resp = self.admin.post(f"{BASE}/", json={
            "typ": "WEBHOOK", "name": "kaputt", "einstellungen": {"url": "ftp://ntfy.example.org"},
        })
        self.assertEqual(resp.status_code, 400)

    def test_type_cannot_change(self):
        cid = self._create()["id"]
        self.assertEqual(self.admin.put(f"{BASE}/{cid}", json={"typ": "EMAIL"}).status_code, 400)

    def test_delete(self):
        cid = self._create()["id"]
        self.assertEqual(self.admin.delete(f"{BASE}/{cid}").json(), {"success": True})
        self.assertFalse(NotificationChannel.objects.exists())

    # -- Hauptschalter --------------------------------------------------------
    def test_config_update(self):
        resp = self.admin.put(f"{BASE}/config", json={
            "notify_enabled": True, "notify_base_url": "https://kikokon.example.org", "notify_instance_name": "Pi",
        })
        self.assertEqual(resp.status_code, 200)
        obj = SystemSettings.get_solo()
        self.assertEqual((obj.notify_enabled, obj.notify_base_url, obj.notify_instance_name),
                         (True, "https://kikokon.example.org", "Pi"))
        self.assertEqual(self.admin.put(f"{BASE}/config", json={"notify_base_url": "kein url"}).status_code, 422)

    # -- Testnachricht --------------------------------------------------------
    def test_test_runs_in_background_and_reports_result(self):
        cid = self._create(geheimnis=SECRET)["id"]
        with patch.object(service, "run_in_background") as bg:
            resp = self.admin.post(f"{BASE}/{cid}/test")
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.json()["status"], "RUNNING")
        bg.assert_called_once()
        self.assertEqual(self.admin.get(f"{BASE}/{cid}/test").json()["status"], "RUNNING")

        def boom(channel, payload):
            raise ConnectionError(f"login {SECRET} abgelehnt")

        with patch.dict(service.SENDERS, {"MQTT": boom}):
            fn, *args = bg.call_args.args
            fn(*args)
        state = self.admin.get(f"{BASE}/{cid}/test").json()
        self.assertEqual(state["status"], "FAILED")
        self.assertNotIn(SECRET, state["fehler"])
        self.assertIn("abgelehnt", state["fehler"])

    def test_test_success(self):
        cid = self._create()["id"]
        sent = []
        with patch.object(service, "run_in_background", side_effect=_sync), \
                patch.dict(service.SENDERS, {"MQTT": lambda ch, p: sent.append(p)}):
            resp = self.admin.post(f"{BASE}/{cid}/test")
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(self.admin.get(f"{BASE}/{cid}/test").json()["status"], "SENT")
        self.assertEqual(sent[0]["art"], "test")

    def test_stale_running_test_counts_as_failed(self):
        cid = self._create()["id"]
        NotificationChannel.objects.filter(pk=cid).update(
            test_status="RUNNING", test_gestartet_at=timezone.now() - notif_router.TEST_STALE_AFTER - timedelta(seconds=1),
        )
        state = self.admin.get(f"{BASE}/{cid}/test").json()
        self.assertEqual(state["status"], "FAILED")
        self.assertEqual(state["fehler"], notif_router.TEST_STALE_MESSAGE)

    # -- Zustellprotokoll -----------------------------------------------------
    def test_deliveries_last_50_newest_first(self):
        cid = self._create()["id"]
        channel = NotificationChannel.objects.get(pk=cid)
        other = NotificationChannel.objects.create(typ="MQTT", name="Anderer", einstellungen={"host": "x.example.org"})
        import uuid

        for i in range(55):
            event = NotificationEvent.objects.create(
                art="halt", gruppe="fehler", code="CI_FAILED", lauf_typ="task", lauf_id=uuid.uuid4(),
                payload={"titel": f"Halt {i}"}, dedupe_key=f"k{i}",
            )
            NotificationDelivery.objects.create(event=event, channel=channel, status="FAILED", letzter_fehler=f"F{i}")
            if i == 0:
                NotificationDelivery.objects.create(event=event, channel=other, status="SENT")
        rows = self.admin.get(f"{BASE}/{cid}/deliveries").json()
        self.assertEqual(len(rows), 50)
        self.assertEqual(rows[0]["titel"], "Halt 54")
        self.assertEqual(rows[0]["letzter_fehler"], "F54")
        self.assertTrue(all(r["status"] == "FAILED" for r in rows))
