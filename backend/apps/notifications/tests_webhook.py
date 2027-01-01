"""TW-415: Kanal Webhook – gegen einen lokalen HTTP-Server auf 127.0.0.1 (kein externes Netz)."""
import json
import os
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import skipUnless
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.notifications import service, webhook
from apps.notifications.models import NotificationChannel, NotificationDelivery
from apps.projects import secret_box
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from config.test_sockets import sockets_available

KEY = "k" * 40
TOKEN = "Bearer tk_" + "z" * 16  # zur Laufzeit gebaut (kein fester Geheimnistext fuer gitleaks)


class _Handler(BaseHTTPRequestHandler):
    """Antwortet je Pfad: /ok 200, /fail 503, /deny 403, /redirect 302 -> /ziel, /slow 200 nach Pause."""

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.server.hits.append({"path": self.path, "headers": dict(self.headers), "body": body})
        status = {"/ok": 200, "/fail": 503, "/deny": 403, "/redirect": 302, "/ziel": 200, "/busy": 429}.get(self.path, 404)
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/ziel")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def _sync(fn, *args):
    fn(*args)


@skipUnless(sockets_available(), "Lokale TCP-Server in der Sandbox gesperrt")
@override_settings(TIME_ZONE="Europe/Vienna")
@patch("apps.notifications.service.run_in_background", side_effect=_sync)
@patch("apps.ai_assistant.automation.run_in_background")
class WebhookChannelTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.server.hits = []
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        super().tearDownClass()

    def setUp(self):
        patcher = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server.hits.clear()
        settings_obj = SystemSettings.get_solo()
        settings_obj.notify_enabled = True
        settings_obj.notify_base_url = "https://kikokon.example.org"
        settings_obj.notify_instance_name = "Test Pi"
        settings_obj.notify_webhook_allowed_hosts = "# Node-RED im LAN\nhttp://127.0.0.1\nntfy.example.org"
        settings_obj.save()
        self.project = Project.objects.create(name="Demo")
        self.task = Task.objects.create(title="Login reparieren", project=self.project, status="IN_PROGRESS")
        self.run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="CI_WAIT")
        self.channel = NotificationChannel(
            typ="WEBHOOK", name="Node-RED", einstellungen={"url": f"{self.base}/ok", "header_name": "X-Token"},
        )
        self.channel.set_geheimnis(TOKEN)
        self.channel.save()

    def _set_path(self, path):
        self.channel.einstellungen = {**self.channel.einstellungen, "url": f"{self.base}{path}"}
        self.channel.save()

    def _halt(self, code="MERGE_READY"):
        run = AutomationRun.objects.get(pk=self.run.pk)
        return automation._halt(run, code, "PR #7 ist grün.", ["merge", "cancel"])

    # -- Registry & Versand ------------------------------------------------------
    def test_registered_in_registry(self, *_):
        self.assertIs(service.SENDERS.get("WEBHOOK"), webhook.send)

    def test_halt_posts_payload_as_json_with_token_header(self, *_):
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual((delivery.status, delivery.versuche), ("SENT", 1))
        hit, = self.server.hits
        self.assertEqual(hit["path"], "/ok")
        self.assertTrue(hit["headers"]["Content-Type"].startswith("application/json"))
        self.assertEqual(hit["headers"]["X-Token"], TOKEN)
        payload = json.loads(hit["body"].decode("utf-8"))
        self.assertEqual(payload, delivery.event.payload)
        self.assertEqual((payload["v"], payload["art"], payload["code"]), (1, "halt", "MERGE_READY"))
        self.assertEqual(payload["instanz"], "Test Pi")
        self.assertNotIn(TOKEN, hit["body"].decode("utf-8"))

    def test_default_header_is_authorization(self, *_):
        self.channel.einstellungen = {"url": f"{self.base}/ok"}
        self.channel.save()
        self._halt()
        self.assertEqual(self.server.hits[0]["headers"]["Authorization"], TOKEN)

    def test_without_token_no_auth_header(self, *_):
        self.channel.einstellungen = {"url": f"{self.base}/ok"}
        self.channel.set_geheimnis("")
        self.channel.save()
        self._halt()
        self.assertNotIn("Authorization", self.server.hits[0]["headers"])
        self.assertEqual(NotificationDelivery.objects.get().status, "SENT")

    def test_request_uses_timeout_no_redirects_and_no_env(self, *_):
        cfg = webhook.build_config({"url": "https://ntfy.example.org/kikokon"})
        with patch("requests.Session.post") as post:
            post.return_value.status_code = 200
            webhook.post(cfg, b"{}", {})
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["timeout"], 10)
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(kwargs["stream"])
        session = webhook._session()
        self.assertFalse(session.trust_env)

    # -- Erlaubt-Liste -----------------------------------------------------------
    def test_parse_allowed_hosts(self, *_):
        parsed = webhook.parse_allowed_hosts("# Kommentar\nntfy.example.org, https://gotify.example.org/x\nhttp://NodeRed.example.org:1880\n")
        self.assertEqual(parsed["ntfy.example.org"], {"https"})
        self.assertEqual(parsed["gotify.example.org"], {"https"})
        self.assertEqual(parsed["nodered.example.org"], {"https", "http"})
        self.assertNotIn("kommentar", parsed)

    def test_empty_allow_list_fails_without_retry_and_without_request(self, *_):
        settings_obj = SystemSettings.get_solo()
        settings_obj.notify_webhook_allowed_hosts = ""
        settings_obj.save()
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual((delivery.status, delivery.versuche), ("FAILED", 1))
        self.assertIn("Keine Ziel-Hosts erlaubt", delivery.letzter_fehler)
        self.assertEqual(self.server.hits, [])

    def test_host_not_in_allow_list(self, *_):
        with self.assertRaisesMessage(webhook.WebhookConfigError, "steht nicht in"):
            webhook.build_config({"url": "https://evil.example.net/x"})
        with self.assertRaisesMessage(webhook.WebhookConfigError, "steht nicht in"):
            webhook.build_config({"url": "https://ntfy.example.org.evil.example.net/x"})
        self.assertEqual(webhook.build_config({"url": "https://NTFY.example.org./t"}).host, "ntfy.example.org")

    def test_http_only_with_http_entry(self, *_):
        with self.assertRaisesMessage(webhook.WebhookConfigError, "http ist für"):
            webhook.build_config({"url": "http://ntfy.example.org/t"})
        self.assertEqual(webhook.build_config({"url": f"{self.base}/ok"}).host, "127.0.0.1")

    def test_rejects_bad_urls_and_headers(self, *_):
        for url in ("", "ftp://ntfy.example.org/x", "https://user:pw@ntfy.example.org/x", "https:///x",
                    "https://ntfy.example.org:99999/x", "https://ntfy.example.org/a b"):
            with self.subTest(url=url), self.assertRaises(webhook.WebhookConfigError):
                webhook.build_config({"url": url})
        for name in ("Host", "Content-Type", "X Bad", "X:Y"):
            with self.subTest(name=name), self.assertRaisesMessage(webhook.WebhookConfigError, "Header-Name"):
                webhook.build_config({"url": "https://ntfy.example.org/x", "header_name": name})
        cfg = webhook.build_config({"url": "https://ntfy.example.org/x", "header_name": "X-Gotify-Key"})
        with self.assertRaisesMessage(webhook.WebhookConfigError, "kein Token"):
            webhook.build_headers(cfg, "")

    # -- Statuscodes -------------------------------------------------------------
    def test_redirect_is_not_followed(self, *_):
        self._set_path("/redirect")
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual([h["path"] for h in self.server.hits], ["/redirect"])
        self.assertEqual((delivery.status, delivery.versuche, delivery.next_try_at), ("FAILED", 1, None))
        self.assertIn("HTTP 302", delivery.letzter_fehler)

    def test_5xx_retries(self, *_):
        self._set_path("/fail")
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual((delivery.status, delivery.versuche), ("PENDING", 1))
        self.assertIn("HTTP 503", delivery.letzter_fehler)
        self.assertGreater(delivery.next_try_at, timezone.now())
        # Fällige Wiederholung bis zum letzten Versuch, dann FAILED
        for _ in range(service.MAX_ATTEMPTS - 1):
            service.deliver_due(now=timezone.now() + timedelta(hours=1))
        delivery.refresh_from_db()
        self.assertEqual((delivery.status, delivery.versuche), ("FAILED", service.MAX_ATTEMPTS))
        self.assertEqual(len(self.server.hits), service.MAX_ATTEMPTS)

    def test_429_retries(self, *_):
        self._set_path("/busy")
        self._halt()
        self.assertEqual(NotificationDelivery.objects.get().status, "PENDING")

    def test_4xx_fails_without_retry(self, *_):
        self._set_path("/deny")
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual((delivery.status, delivery.versuche, delivery.next_try_at), ("FAILED", 1, None))
        self.assertIn("HTTP 403", delivery.letzter_fehler)
        service.deliver_due(now=timezone.now() + timedelta(hours=1))
        self.assertEqual(len(self.server.hits), 1)

    def test_unreachable_host_retries_without_secret_in_error(self, *_):
        with patch("requests.Session.post", side_effect=__import__("requests").ConnectionError(f"boom {TOKEN}")):
            self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual(delivery.status, "PENDING")
        self.assertIn("nicht erreichbar", delivery.letzter_fehler)
        self.assertNotIn(TOKEN, delivery.letzter_fehler)

    def test_timeout_retries(self, *_):
        with patch("requests.Session.post", side_effect=__import__("requests").ReadTimeout("x")):
            self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual(delivery.status, "PENDING")
        self.assertIn("10 s", delivery.letzter_fehler)

    # -- Testnachricht -----------------------------------------------------------
    def test_send_test_ok(self, *_):
        ok, error = service.send_test(self.channel)
        self.assertEqual((ok, error), (True, ""))
        payload = json.loads(self.server.hits[0]["body"])
        self.assertEqual((payload["art"], payload["code"], payload["gruppe"]), ("test", "TEST", "info"))
        self.assertEqual(payload["link"], "https://kikokon.example.org/settings")

    def test_send_test_reports_clear_error(self, *_):
        self._set_path("/deny")
        ok, error = service.send_test(self.channel)
        self.assertFalse(ok)
        self.assertIn("HTTP 403", error)
        self.assertNotIn(TOKEN, error)

    def test_send_test_not_allowed_host(self, *_):
        self.channel.einstellungen = {"url": "https://evil.example.net/x"}
        ok, error = service.send_test(self.channel)
        self.assertFalse(ok)
        self.assertIn("Erlaubte Webhook-Hosts", error)
        self.assertEqual(self.server.hits, [])
