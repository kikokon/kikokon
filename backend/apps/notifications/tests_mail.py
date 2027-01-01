"""TW-414: Kanal E-Mail (SMTP) – mit locmem-Backend bzw. gemockter Connection, ohne Netz."""
import os
import smtplib
from datetime import timedelta
from unittest.mock import patch

from django.core import mail as django_mail
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.notifications import mail, service
from apps.notifications.models import NotificationChannel, NotificationDelivery
from apps.projects import secret_box
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

KEY = "k" * 40
PASSWORD = "smtp-" + "y" * 12  # zur Laufzeit gebaut (kein fester Geheimnistext fuer gitleaks)
LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


def _sync(fn, *args):
    fn(*args)


@override_settings(TIME_ZONE="Europe/Vienna", EMAIL_HOST="global.invalid", EMAIL_HOST_PASSWORD="global")
@patch("apps.notifications.service.run_in_background", side_effect=_sync)
@patch("apps.ai_assistant.automation.run_in_background")
class MailChannelTests(TestCase):
    def setUp(self):
        for patcher in (
            patch.object(mail, "BACKEND", LOCMEM),
            patch.dict(os.environ, {secret_box.KEY_ENV: KEY}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        django_mail.outbox = []
        settings_obj = SystemSettings.get_solo()
        settings_obj.notify_enabled = True
        settings_obj.notify_base_url = "https://kikokon.example.org"
        settings_obj.notify_instance_name = "Test Pi"
        settings_obj.save()
        self.project = Project.objects.create(name="Demo")
        self.task = Task.objects.create(title="Login reparieren", project=self.project, status="IN_PROGRESS")
        self.run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="CI_WAIT")
        self.channel = NotificationChannel(
            typ="EMAIL", name="Postfach",
            einstellungen={
                "smtp_host": "smtp.example.org", "sicherheit": "starttls", "benutzer": "kikokon",
                "absender": "KIKokon <kikokon@example.org>", "empfaenger": ["po@example.org", "ops@example.org"],
            },
        )
        self.channel.set_geheimnis(PASSWORD)
        self.channel.save()

    def _halt(self, code="MERGE_READY"):
        run = AutomationRun.objects.get(pk=self.run.pk)
        return automation._halt(run, code, "PR #7 ist grün.", ["merge", "cancel"])

    # -- Registry & Versand ------------------------------------------------------
    def test_registered_in_registry(self, *_):
        self.assertIs(service.SENDERS.get("EMAIL"), mail.send)

    def test_halt_sends_plain_text_mail(self, *_):
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual((delivery.status, delivery.versuche), ("SENT", 1))
        msg, = django_mail.outbox
        self.assertEqual(msg.from_email, "KIKokon <kikokon@example.org>")
        self.assertEqual(msg.to, ["po@example.org", "ops@example.org"])
        self.assertTrue(msg.subject.startswith("[KIKokon] "))
        self.assertIn("wartet auf", msg.subject)
        self.assertEqual(msg.content_subtype, "plain")
        self.assertIn("PR #7 ist grün.", msg.body)
        self.assertIn("Mögliche Aktionen:", msg.body)
        self.assertIn(f"https://kikokon.example.org/tasks?task={self.task.pk}", msg.body)
        self.assertIn("Installation: Test Pi", msg.body)
        self.assertNotIn(PASSWORD, msg.body + msg.subject)

    def test_connection_uses_channel_values_not_global(self, *_):
        with patch("django.core.mail.get_connection", wraps=django_mail.get_connection) as conn:
            self._halt()
        args, kwargs = conn.call_args
        self.assertEqual(args[0], LOCMEM)
        self.assertEqual(kwargs["host"], "smtp.example.org")
        self.assertEqual(kwargs["port"], 587)
        self.assertEqual((kwargs["username"], kwargs["password"]), ("kikokon", PASSWORD))
        self.assertEqual((kwargs["use_tls"], kwargs["use_ssl"]), (True, False))
        self.assertEqual(kwargs["timeout"], 20)
        self.assertFalse(kwargs["fail_silently"])

    def test_real_smtp_backend_gets_channel_settings(self, *_):
        cfg = mail.build_config({**self.channel.einstellungen, "sicherheit": "ssl"})
        with patch.object(mail, "BACKEND", "django.core.mail.backends.smtp.EmailBackend"):
            backend = mail.open_connection(cfg, PASSWORD)
        self.assertEqual((backend.host, backend.port, backend.timeout), ("smtp.example.org", 465, 20))
        self.assertEqual((backend.use_ssl, backend.use_tls), (True, False))
        self.assertEqual((backend.username, backend.password), ("kikokon", PASSWORD))

    def test_without_user_no_login(self, *_):
        cfg = mail.build_config({"smtp_host": "10.0.0.5", "sicherheit": "keine", "absender": "a@example.org",
                                 "empfaenger": "b@example.org"})
        with patch.object(mail, "BACKEND", "django.core.mail.backends.smtp.EmailBackend"):
            backend = mail.open_connection(cfg, PASSWORD)
        self.assertEqual((backend.port, backend.use_tls, backend.use_ssl), (25, False, False))
        self.assertEqual((backend.username, backend.password), ("", ""))

    def test_custom_prefix_and_empty_prefix(self, *_):
        self.channel.einstellungen = {**self.channel.einstellungen, "betreff_praefix": "[Test]"}
        self.channel.save()
        self._halt()
        self.assertTrue(django_mail.outbox[0].subject.startswith("[Test] "))
        cfg = mail.build_config({**self.channel.einstellungen, "betreff_praefix": ""})
        self.assertEqual(mail.subject_for({"titel": "X"}, cfg.betreff_praefix), "X")

    # -- Entwarnung --------------------------------------------------------------
    def test_halt_end_skipped_by_default(self, *_):
        self._halt()
        service.halt_ended(AutomationRun.objects.get(pk=self.run.pk), "fortgesetzt")
        self.assertEqual(len(django_mail.outbox), 1)
        end = NotificationDelivery.objects.get(event__art="halt_ende")
        self.assertEqual(end.status, "SKIPPED")
        self.assertIsNone(end.next_try_at)
        self.assertIn("Entwarnung", end.letzter_fehler)

    def test_halt_end_sent_when_enabled(self, *_):
        self.channel.einstellungen = {**self.channel.einstellungen, "entwarnung_senden": True}
        self.channel.save()
        self._halt()
        service.halt_ended(AutomationRun.objects.get(pk=self.run.pk), "fortgesetzt")
        self.assertEqual(len(django_mail.outbox), 2)
        self.assertIn("fortgesetzt", django_mail.outbox[1].subject)

    # -- Validierung -------------------------------------------------------------
    def test_recipient_parsing(self, *_):
        self.assertEqual(
            mail.parse_recipients("a@example.org, b@example.org;\nA@example.org"),
            ["a@example.org", "b@example.org"],
        )
        for value, msg in (
            ("", "Mindestens ein Empfänger"),
            ([], "Mindestens ein Empfänger"),
            (["a@example.org", "kaputt"], "kaputt"),
            ("a@example.org\r\nBcc: x@example.org", "Bcc:"),
            ([f"u{i}@example.org" for i in range(mail.MAX_RECIPIENTS + 1)], "Höchstens"),
        ):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, msg):
                mail.parse_recipients(value)

    def test_invalid_settings(self, *_):
        base = {"smtp_host": "smtp.example.org", "absender": "a@example.org", "empfaenger": ["b@example.org"]}
        for data, msg in (
            ({**base, "smtp_host": ""}, "SMTP-Host fehlt"),
            ({**base, "smtp_host": "smtp://x"}, "SMTP-Host ist ungültig"),
            ({**base, "sicherheit": "tls13"}, "Sicherheit"),
            ({**base, "port": "x"}, "Port"),
            ({**base, "port": 0}, "Port"),
            ({**base, "absender": ""}, "Absender fehlt"),
            ({**base, "absender": "kein-absender"}, "Absender ist keine"),
            ({**base, "absender": "a@example.org\nBcc: x@example.org"}, "Absender ist keine"),
            ({**base, "empfaenger": ["x"]}, "Empfänger"),
        ):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, msg):
                mail.build_config(data)
        cfg = mail.build_config(base)
        self.assertEqual((cfg.sicherheit, cfg.port, cfg.entwarnung_senden), ("starttls", 587, False))

    def test_invalid_settings_fail_delivery_without_crashing_run(self, *_):
        self.channel.einstellungen = {**self.channel.einstellungen, "empfaenger": []}
        self.channel.save()
        self.assertEqual(self._halt(), automation.STOP)
        self.assertEqual(AutomationRun.objects.get(pk=self.run.pk).state, "HALTED")
        delivery = NotificationDelivery.objects.get()
        self.assertEqual((delivery.status, delivery.versuche), ("PENDING", 1))
        self.assertIn("Empfänger", delivery.letzter_fehler)

    # -- Fehler ohne Passwort ------------------------------------------------------
    def test_smtp_error_retries_and_hides_password(self, *_):
        error = smtplib.SMTPAuthenticationError(535, f"auth failed for kikokon {PASSWORD}".encode())
        with patch("django.core.mail.EmailMessage.send", side_effect=error):
            self._halt()
            delivery = NotificationDelivery.objects.get()
            self.assertEqual((delivery.status, delivery.versuche), ("PENDING", 1))
            self.assertIn("SMTPAuthenticationError", delivery.letzter_fehler)
            self.assertNotIn(PASSWORD, delivery.letzter_fehler)
            for _ in range(service.MAX_ATTEMPTS - 1):
                service.deliver_due(now=delivery.next_try_at + timedelta(seconds=1))
                delivery.refresh_from_db()
        self.assertEqual((delivery.status, delivery.versuche), ("FAILED", service.MAX_ATTEMPTS))
        self.assertNotIn(PASSWORD, delivery.letzter_fehler)
        self.assertEqual(django_mail.outbox, [])

    def test_not_accepted_counts_as_error(self, *_):
        with patch("django.core.mail.EmailMessage.send", return_value=0):
            self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertIn("nicht angenommen", delivery.letzter_fehler)
        NotificationDelivery.objects.update(next_try_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(service.deliver_due(), 1)

    # -- Testnachricht ----------------------------------------------------------
    def test_send_test_message(self, *_):
        ok, error = service.send_test(self.channel)
        self.assertEqual((ok, error), (True, ""))
        msg, = django_mail.outbox
        self.assertEqual(msg.subject, "[KIKokon] Testnachricht")
        self.assertIn("Testnachricht von Test Pi.", msg.body)
        self.assertIn("https://kikokon.example.org/settings", msg.body)

    def test_send_test_message_reports_error_without_password(self, *_):
        with patch("django.core.mail.EmailMessage.send", side_effect=OSError(f"login kikokon:{PASSWORD} refused")):
            ok, error = service.send_test(self.channel)
        self.assertFalse(ok)
        self.assertIn("OSError", error)
        self.assertNotIn(PASSWORD, error)
