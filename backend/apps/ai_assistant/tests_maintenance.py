"""Wartung für ganz KIKokon (TW-826): Nichts Neues beginnt, Laufendes endet, Wartendes bleibt erhalten."""
from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

from . import automation, router, verify_runs, worker_queue
from .models import AgentExecutionRun, AutomationRun, Worker, WorkerQueueEntry
from .models_workers import WorkerDirectRun
from .tests_worker_queue import QueueSetup
from .worker_service import WorkerService

WAITING, ASSIGNED = WorkerQueueEntry.State.WAITING, WorkerQueueEntry.State.ASSIGNED


def pause(on=True):
    """Nur der Schalter, wie ihn auch ein älterer `kikokon doctor` setzt."""
    SystemSettings.get_solo()
    SystemSettings.objects.filter(pk=1).update(automation_paused=on)


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class SwitchAloneTests(QueueSetup, TestCase):
    """Diese Regeln gelten schon allein durch den vorhandenen Schalter `automation_paused`."""

    def test_new_run_is_accepted_and_waits_with_a_visible_reason(self):
        pause()
        run = self.enqueue("Eins")
        self.assertEqual(run.queue_entry.state, WAITING)
        self.background.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        self.assertIn("Wartung", run.summary)

    def test_waiting_runs_continue_in_their_order(self):
        pause()
        first, second = self.enqueue("Eins"), self.enqueue("Zwei")
        pause(False)
        worker_queue.dispatch()
        self.assertEqual(WorkerQueueEntry.objects.get(run=first).state, ASSIGNED)
        self.assertEqual(WorkerQueueEntry.objects.get(run=second).state, WAITING)

    def test_maximum_wait_does_not_expire(self):
        pause()
        run = self.enqueue("Eins")
        WorkerQueueEntry.objects.update(arrived_at=timezone.now() - timedelta(days=3), held_at=None)
        AgentExecutionRun.objects.update(created_at=timezone.now() - timedelta(days=3))
        router.reconcile_worker_runs()
        router.reconcile_stale_pending_runs()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING", run.summary)
        self.assertTrue(WorkerQueueEntry.objects.filter(run=run).exists())

    def test_maximum_wait_does_not_expire_when_an_older_doctor_resumes(self):
        run = self.enqueue("Eins")
        pause()
        old = timezone.now() - timedelta(days=3)
        WorkerQueueEntry.objects.update(state=WAITING, arrived_at=old, held_at=None)
        worker_queue.dispatch()
        pause(False)  # Der Takt des Servers hat das Ende noch nicht bemerkt.
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual((run.status, run.queue_entry.state), ("PENDING", ASSIGNED))

    def test_waiting_concept_call_without_its_thread_keeps_its_place(self):
        run = AgentExecutionRun.objects.create(status="PENDING", phase="WARTET")
        WorkerQueueEntry.objects.create(run=run)
        old = timezone.now() - timedelta(hours=1)
        WorkerQueueEntry.objects.update(arrived_at=old)
        AgentExecutionRun.objects.update(poll_heartbeat_at=old)
        pause()
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual((run.status, WorkerQueueEntry.objects.count()), ("PENDING", 1))

    def test_direct_call_is_refused_and_sends_nothing(self):
        pause()
        with patch("requests.post") as post, patch("requests.get") as get:
            result = WorkerService().execute_cli(cli="agy", prompt="Frage")
        self.assertFalse(result["success"])
        self.assertIn("Wartung", result["error"])
        post.assert_not_called()
        get.assert_not_called()
        self.assertFalse(WorkerDirectRun.objects.exists())

    def test_worker_service_refuses_every_unknown_writing_path(self):
        pause()
        with patch("requests.post") as post:
            for path in ("/jobs", "/execute", "/repo/ensure", "/worktree/prepare", "/worktree/preview/start",
                         "/worktree/discard", "/spaeter/neu"):
                with self.subTest(path=path), self.assertRaises(HttpError) as refused:
                    WorkerService()._request(post, path, json={})
                self.assertEqual(refused.exception.status_code, 423)
            post.assert_not_called()

    def test_reading_and_stopping_stay_possible(self):
        pause()
        post = Mock(return_value=Mock(status_code=200, json=lambda: {}))
        for path in ("/jobs/abc/cancel", "/sleep", "/wake", "/repo/health", "/worktree/status", "/worktree/secret-scan",
                     "/worktree/preview/stop"):
            with self.subTest(path=path):
                self.assertEqual(WorkerService()._request(post, path, json={})[0], 200)

    def test_automation_start_is_accepted_and_does_nothing_yet(self):
        pause()
        project = Project.objects.create(name="P", repo_path="repo")
        task = Task.objects.create(project=project, title="Test", status="TODO")
        with patch.object(automation, "_spawn"):
            run = automation.start_run(task)
        with patch.dict(automation.STEP_FUNCTIONS, {run.step: Mock(side_effect=AssertionError("Schritt lief"))}):
            self.assertEqual(automation.advance(run.pk), automation.WAIT)
        run.refresh_from_db()
        self.assertEqual((run.state, run.step), ("ACTIVE", "RELEASE_CHECK"))

    def test_verify_run_is_accepted_and_waits(self):
        project = Project.objects.create(name="P", repo_path="repo", verify_commands="true")
        task = Task.objects.create(project=project, title="Test", status="IN_PROGRESS")
        pause()
        with patch.object(verify_runs, "run_in_background") as background:
            run = verify_runs.start(task, "a" * 40)
        background.assert_not_called()
        self.assertEqual(run.execution_run.queue_entry.state, WAITING)
        self.assertIn("Wartung", AgentExecutionRun.objects.get(pk=run.execution_run_id).summary)
