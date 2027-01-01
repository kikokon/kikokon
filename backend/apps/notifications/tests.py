"""TW-412: Benachrichtigungen bei Halts – ohne Netz, mit Fake-Kanal."""
import os
from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation, concept_automation, release_automation
from apps.ai_assistant.models import (
    AgentExecutionRun,
    AutomationRun,
    ConceptAutomationRun,
    ReleaseAutomationRun,
)
from apps.ai_assistant.questions import record_question
from apps.notifications import service
from apps.notifications.models import NotificationChannel, NotificationDelivery, NotificationEvent
from apps.projects import secret_box
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

KEY = "k" * 40


class FakeSender:
    """Fake-Kanal: merkt Nutzlasten, wirft auf Wunsch die nächsten n Male."""

    def __init__(self):
        self.sent = []
        self.fail_times = 0

    def __call__(self, channel, payload):
        if self.fail_times:
            self.fail_times -= 1
            raise ConnectionError(f"Broker nicht erreichbar (password={channel.get_geheimnis()})")
        self.sent.append(payload)


def _sync(fn, *args):
    fn(*args)


@override_settings(TIME_ZONE="Europe/Vienna")
@patch("apps.notifications.service.run_in_background", side_effect=_sync)
@patch("apps.ai_assistant.automation.run_in_background")
class NotificationTests(TestCase):
    def setUp(self):
        self.fake = FakeSender()
        for patcher in (patch.dict(service.SENDERS, {"WEBHOOK": self.fake}), patch.dict(os.environ, {secret_box.KEY_ENV: KEY})):
            patcher.start()
            self.addCleanup(patcher.stop)
        settings_obj = SystemSettings.get_solo()
        settings_obj.notify_enabled = True
        settings_obj.notify_base_url = "https://kikokon.example.org/"
        settings_obj.notify_instance_name = "Test-Instanz"
        settings_obj.save()
        self.project = Project.objects.create(name="Demo")
        self.task = Task.objects.create(title="Login reparieren", project=self.project, status="IN_PROGRESS")
        self.run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="CI_WAIT")
        self.channel = NotificationChannel(typ="WEBHOOK", name="Handy", einstellungen={"url": "https://example.org/h"})
        self.channel.set_geheimnis("supergeheim-123")
        self.channel.save()

    def _halt(self, run=None, code="MERGE_READY", reason="PR #7 ist grün.", actions=("merge",)):
        run = run or AutomationRun.objects.get(pk=self.run.pk)
        return automation._halt(run, code, reason, list(actions))

    def _reactivate(self, model, run):
        model.objects.filter(pk=run.pk).update(state="ACTIVE", halt_code="", halt_actions=[])
        return model.objects.get(pk=run.pk)

    def test_links_keep_the_base_path(self, *_):
        from apps.ai_assistant.incidents import run_link

        for base in ("https://portal.example.org/org.example.kikokon-t", "https://portal.example.org/org.example.kikokon-t/"):
            SystemSettings.objects.update(notify_base_url=base)
            link = f"https://portal.example.org/org.example.kikokon-t/tasks?task={self.task.pk}"
            self.assertEqual(run_link(self.run), link)
            self.assertEqual(service.test_payload()["link"], "https://portal.example.org/org.example.kikokon-t/settings")
        self._halt()
        self.assertEqual(NotificationEvent.objects.latest("created_at").payload["link"], link)

    # -- Ereignisse -----------------------------------------------------------
    def test_halt_creates_exactly_one_event_and_sends_payload(self, *_):
        self._halt()
        self.assertEqual(NotificationEvent.objects.count(), 1)
        event = NotificationEvent.objects.get()
        self.assertEqual((event.art, event.gruppe, event.code, event.lauf_typ), ("halt", "entscheidung", "MERGE_READY", "task"))
        self.assertEqual(len(self.fake.sent), 1)
        payload = self.fake.sent[0]
        self.assertEqual(payload["v"], 1)
        self.assertEqual(payload["lauf"], {"typ": "task", "id": str(self.run.pk)})
        self.assertEqual(payload["aktionen"], ["merge", "cancel"])
        self.assertEqual(payload["titel"], f"{self.task.task_key} wartet auf „PR mergen“")
        self.assertEqual(payload["link"], f"https://kikokon.example.org/tasks?task={self.task.pk}")
        self.assertEqual(payload["instanz"], "Test-Instanz")
        self.assertEqual(payload["projekt"], "Demo")
        self.assertIn("+01:00", payload["zeit"])
        self.assertNotIn("supergeheim", str(payload))
        delivery = NotificationDelivery.objects.get()
        self.assertEqual((delivery.status, delivery.versuche), ("SENT", 1))
        self.assertEqual(AutomationRun.objects.get(pk=self.run.pk).state, "HALTED")

    def test_main_switch_off_creates_nothing(self, *_):
        SystemSettings.objects.filter(pk=1).update(notify_enabled=False)
        self._halt()
        self.assertFalse(NotificationEvent.objects.exists())

    def test_paused_is_never_reported(self, *_):
        self._halt(code="PAUSED", actions=("resume",))
        release = ProjectRelease.objects.create(project=self.project, version="DRAFT-3", title="R", order=1)
        rel_run = ReleaseAutomationRun.objects.create(release=release)
        release_automation._halt(rel_run, "PAUSE_REQUESTED", "Angehalten auf Wunsch.", ["resume"])
        self.assertFalse(NotificationEvent.objects.exists())

    def test_child_halts_create_no_event(self, *_):
        release = ProjectRelease.objects.create(project=self.project, version="DRAFT-23", title="R", order=1)
        rel_run = ReleaseAutomationRun.objects.create(release=release, current_task=self.task, current_run=self.run)
        release_automation._halt(rel_run, "MERGE_READY", "Task hält.", ["resume"], child=self.run)
        thread = ProjectThread.objects.create(project=self.project, title="K", thread_kind="CONCEPT")
        con_run = ConceptAutomationRun.objects.create(thread=thread, current_task=self.task, current_run=self.run)
        concept_automation._halt(con_run, "TASK", "Task hält.", ["resume", "skip_task"])
        self.assertFalse(NotificationEvent.objects.exists())

        rel_run = self._reactivate(ReleaseAutomationRun, rel_run)
        release_automation._halt(rel_run, "BUILD_FAILED", "Build rot.", ["resume"])
        event = NotificationEvent.objects.get()
        self.assertEqual((event.lauf_typ, event.gruppe), ("release", "fehler"))
        self.assertEqual(event.payload["release"], "DRAFT-23")
        self.assertEqual(event.payload["task"]["key"], self.task.task_key)

    @patch("apps.ai_assistant.release_automation._spawn")
    def test_build_failed_is_reported_again_after_resume(self, *_):
        release = ProjectRelease.objects.create(project=self.project, version="DRAFT-34", title="R", order=1)
        run = ReleaseAutomationRun.objects.create(release=release)
        release_automation._halt(run, "BUILD_FAILED", "Build rot.", ["resume"])
        run.refresh_from_db()  # wie die API: Die Aktion gilt dem gespeicherten Halt.
        run = release_automation.apply_action(run, "resume", actor="po")
        release_automation._halt(run, "BUILD_FAILED", "Build wieder rot.", ["resume"])

        events = list(NotificationEvent.objects.order_by("created_at"))
        self.assertEqual([event.art for event in events], ["halt", "halt_ende", "halt"])
        self.assertEqual([event.code for event in events], ["BUILD_FAILED"] * 3)
        for event in (events[0], events[2]):
            self.assertEqual(event.deliveries.get().status, "SENT")
        self.assertEqual([payload["art"] for payload in self.fake.sent], ["halt", "halt_ende", "halt"])

    def test_duplicate_build_failed_without_resume_is_suppressed(self, *_):
        self._halt(code="BUILD_FAILED", actions=("resume",))
        service.emit("halt", self.run, code="BUILD_FAILED")

        self.assertEqual(NotificationEvent.objects.get().code, "BUILD_FAILED")
        self.assertEqual(len(self.fake.sent), 1)

    def test_debounce_same_run_and_code_within_ten_minutes(self, *_):
        self._halt()
        run = self._reactivate(AutomationRun, self.run)
        self._halt(run)
        self.assertEqual(NotificationEvent.objects.filter(art="halt").count(), 1)
        NotificationEvent.objects.update(created_at=timezone.now() - timedelta(minutes=11))
        run = self._reactivate(AutomationRun, self.run)
        self._halt(run)
        self.assertEqual(NotificationEvent.objects.filter(art="halt").count(), 2)

    def test_groups_table_and_channel_filter(self, *_):
        self.assertEqual(service.group_for("QUOTA"), "kontingent")
        self.assertEqual(service.group_for("GANZ_NEU"), "fehler")
        self.assertIsNone(service.group_for("PAUSED"))
        self._halt(code="QUOTA", actions=("retry_run",))
        self.assertEqual(NotificationEvent.objects.get().gruppe, "kontingent")
        self.assertFalse(NotificationDelivery.objects.exists())  # kontingent ab Werk in keinem Kanal

    def test_halt_end_on_cancel_and_resume(self, *_):
        self._halt(code="CI_FAILED", actions=("restart_ci",))
        run = AutomationRun.objects.get(pk=self.run.pk)
        automation.apply_action(run, "cancel", actor="po")
        end = NotificationEvent.objects.get(art="halt_ende")
        self.assertEqual((end.code, end.gruppe), ("CI_FAILED", "fehler"))
        self.assertIn("abgebrochen", end.payload["titel"])
        self.assertEqual(len(self.fake.sent), 2)

    def test_no_halt_end_without_reported_halt(self, *_):
        self._halt(code="PAUSED", actions=("resume",))
        automation.apply_action(AutomationRun.objects.get(pk=self.run.pk), "cancel", actor="po")
        self.assertFalse(NotificationEvent.objects.exists())

    def test_release_done_is_info(self, *_):
        release = ProjectRelease.objects.create(project=self.project, version="DRAFT-5", title="R", order=1)
        rel_run = ReleaseAutomationRun.objects.create(release=release)
        release_automation._finish(rel_run, "Alle Tasks sind erledigt.")
        event = NotificationEvent.objects.get()
        self.assertEqual((event.art, event.gruppe), ("fertig", "info"))
        self.assertFalse(NotificationDelivery.objects.exists())  # info ab Werk aus

    def test_question_reports_once(self, *_):
        cli_run = AgentExecutionRun.objects.create(task=self.task, status="SUCCESS", title="Lauf")
        output = '```rueckfrage\n{"question": "Spalte behalten?", "options": ["Ja", "Nein"]}\n```'
        self.assertIsNotNone(record_question(self.task, cli_run, output))
        event = NotificationEvent.objects.get()
        self.assertEqual((event.art, event.code, event.lauf_id), ("frage", "QUESTION", self.run.pk))
        self._halt(code="QUESTION", reason="Spalte behalten?", actions=())
        self.assertEqual(NotificationEvent.objects.count(), 1)  # kein zweites Mal als Halt

    # -- Robustheit -----------------------------------------------------------
    def test_send_error_never_breaks_run_and_retries(self, *_):
        self.fake.fail_times = 10
        self.assertEqual(self._halt(), automation.STOP)
        self.assertEqual(AutomationRun.objects.get(pk=self.run.pk).state, "HALTED")
        delivery = NotificationDelivery.objects.get()
        self.assertEqual((delivery.status, delivery.versuche), ("PENDING", 1))
        self.assertNotIn("supergeheim", delivery.letzter_fehler)
        self.assertIn("***", delivery.letzter_fehler)
        expected = [5, 15, 15]
        for minutes in [1] + expected:
            self.assertAlmostEqual(
                (delivery.next_try_at - timezone.now()).total_seconds(), minutes * 60, delta=5,
            )
            self.assertEqual(service.deliver_due(now=delivery.next_try_at + timedelta(seconds=1)), 0)
            delivery.refresh_from_db()
            if delivery.status != "PENDING":
                break
        self.assertEqual((delivery.status, delivery.versuche), ("FAILED", 5))
        self.assertEqual(self.fake.sent, [])

    def test_retry_succeeds_and_stale_pending_is_picked_up(self, *_):
        self.fake.fail_times = 1
        self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual(delivery.status, "PENDING")
        # Neustart: liegengebliebene, fällige Zustellung wird nachgeholt
        NotificationDelivery.objects.update(next_try_at=timezone.now() - timedelta(minutes=30))
        self.assertEqual(service.deliver_due(), 1)
        delivery.refresh_from_db()
        self.assertEqual((delivery.status, delivery.versuche, delivery.letzter_fehler), ("SENT", 2, ""))

    def test_emit_exception_is_swallowed(self, *_):
        with patch("apps.notifications.service._emit", side_effect=RuntimeError("kaputt")):
            self.assertEqual(self._halt(), automation.STOP)
        self.assertEqual(AutomationRun.objects.get(pk=self.run.pk).state, "HALTED")

    def test_sender_exception_in_background_is_swallowed(self, *_):
        with patch("apps.notifications.service._deliver_one", side_effect=RuntimeError("kaputt")):
            self.assertEqual(self._halt(), automation.STOP)

    def test_unknown_channel_type_is_skipped(self, *_):
        NotificationChannel.objects.all().delete()
        NotificationChannel.objects.create(typ="WEBPUSH", name="Handy-Push")
        with patch.dict(service.SENDERS):
            service.SENDERS.pop("WEBPUSH")
            self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual(delivery.status, "SKIPPED")

    # -- Ruhezeit -------------------------------------------------------------
    def _quiet_now(self):
        tz = timezone.get_current_timezone()
        return timezone.make_aware(datetime(2026, 12, 20, 23, 30), tz)

    def test_quiet_hours_discard(self, *_):
        NotificationChannel.objects.filter(pk=self.channel.pk).update(
            ruhezeit_von=time(22, 0), ruhezeit_bis=time(7, 0), ruhezeit_modus="verwerfen",
        )
        with patch("apps.notifications.service.timezone.now", return_value=self._quiet_now()):
            self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual(delivery.status, "SKIPPED")
        self.assertEqual(self.fake.sent, [])

    def test_quiet_hours_collect_until_morning(self, *_):
        NotificationChannel.objects.filter(pk=self.channel.pk).update(
            ruhezeit_von=time(22, 0), ruhezeit_bis=time(7, 0), ruhezeit_modus="morgens_sammeln",
        )
        now = self._quiet_now()
        with patch("apps.notifications.service.timezone.now", return_value=now):
            self._halt()
        delivery = NotificationDelivery.objects.get()
        self.assertEqual(delivery.status, "PENDING")
        morning = timezone.localtime(delivery.next_try_at)
        self.assertEqual((morning.day, morning.hour, morning.minute), (21, 7, 0))
        self.assertEqual(service.deliver_due(now=now + timedelta(hours=1)), 0)
        self.assertEqual(service.deliver_due(now=delivery.next_try_at), 1)
        self.assertEqual(len(self.fake.sent), 1)

    # -- Geheimnis ------------------------------------------------------------
    def test_secret_is_encrypted_and_requires_key(self, *_):
        stored = NotificationChannel.objects.get(pk=self.channel.pk)
        self.assertTrue(stored.geheimnis.startswith(secret_box.PREFIX))
        self.assertNotIn("supergeheim", stored.geheimnis)
        self.assertEqual(stored.get_geheimnis(), "supergeheim-123")
        with patch("apps.projects.secret_box._load_keys", side_effect=secret_box.SecretsKeyMissing("kein Schlüssel")):
            channel = NotificationChannel(typ="EMAIL", name="Mail")
            with self.assertRaises(ValidationError):
                channel.set_geheimnis("passwort")
        with self.assertRaises(ValidationError):
            NotificationChannel(typ="EMAIL", name="Mail", geheimnis="klartext").save()

    def test_redact(self, *_):
        text = service.redact("https://u:pw@host/x token=abc Bearer abcdefghijkl geheim42", "geheim42")
        self.assertNotIn("pw@", text)
        self.assertNotIn("abc ", text)
        self.assertNotIn("abcdefghijkl", text)
        self.assertNotIn("geheim42", text)
