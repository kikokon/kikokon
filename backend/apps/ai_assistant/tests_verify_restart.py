"""TW-744: Prüflauf aus dem Halt neu starten, Frist und Ersatz für wartende Prüfläufe."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation, router, verify_runs, worker_queue
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, VerifyRun, Worker, WorkerQueueEntry
from apps.ai_assistant.worker_service import WorkerService
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.system_settings.schemas import SystemSettingsIn
from apps.tasks.models import Task

HEAD, NEWER = "a" * 40, "b" * 40


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"], WORKER_MAC="")
class VerifyRestartTests(TestCase):
    def setUp(self):
        for name in ("run_in_background", "close_old_connections"):
            self.enterContext(patch.object(router, name))
        self.enterContext(patch.object(automation, "run_in_background"))
        self.background = self.enterContext(patch.object(verify_runs, "run_in_background"))
        self.enterContext(patch.object(WorkerService, "_request", return_value=(503, {})))
        SystemSettings.get_solo()
        self.worker = Worker.objects.create(name="A", address="https://example.org", reachable=True)
        self.project = Project.objects.create(
            name="P", repo_path="/data/repo", git_url="https://example.org/team/repo.git", verify_commands="check",
        )
        self.task = Task.objects.create(
            title="T", project=self.project, status="APPROVED", forgejo_pr_number=12,
        )
        worker_queue.bind_task(self.task, self.worker)
        self.auto = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="CI_WAIT", triggered_by="po-test")
        self.head = HEAD
        self.enterContext(patch.object(automation, "_ci_wait_elapsed", return_value=100))
        self.enterContext(patch("apps.tasks.services_forgejo.get_pr", side_effect=lambda _task, **_kwargs: {
            "number": 12, "state": "open", "merged": False, "mergeable": True, "head_sha": self.head,
        }))
        self.enterContext(patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": "none"}))

    def advance(self):
        outcome = automation.advance(self.auto.pk)
        self.auto.refresh_from_db()
        return outcome

    def finish_failed(self, run, text="Test gebrochen"):
        run.refresh_from_db()
        verify_runs._fail(run, text)

    def halted(self, text="Test gebrochen"):
        self.advance()
        self.fail_latest(text)
        self.assertEqual(self.advance(), automation.STOP)
        self.assertEqual((self.auto.state, self.auto.halt_code), ("HALTED", "VERIFY_FAILED"))

    def fail_latest(self, text):
        self.finish_failed(VerifyRun.objects.filter(task=self.task).latest("created_at"), text)

    def resume(self):
        automation.apply_action(self.auto, "resume", actor="po-test")
        self.auto.refresh_from_db()

    def waiting(self, head=HEAD):
        """Ein Prüflauf auf einem Worker, der nicht antwortet und keinen Weckweg hat."""
        Worker.objects.update(reachable=False)
        run = verify_runs.start(self.task, head)
        run.execution_run.refresh_from_db()
        self.assertEqual(run.execution_run.queue_entry.state, WorkerQueueEntry.State.WAITING)
        return run

    def age(self, run, minutes):
        WorkerQueueEntry.objects.filter(run=run.execution_run).update(
            arrived_at=timezone.now() - timedelta(minutes=minutes),
        )

    # -- Knopf --------------------------------------------------------------------------------

    def test_resume_starts_exactly_one_new_run_and_halts_again_when_it_fails(self):
        self.halted()
        self.resume()
        self.assertEqual(self.advance(), automation.WAIT)
        self.assertEqual(VerifyRun.objects.count(), 2)
        self.assertEqual(VerifyRun.objects.latest("created_at").head_sha, HEAD)
        self.assertEqual(self.advance(), automation.WAIT)
        self.assertEqual(VerifyRun.objects.count(), 2)
        self.fail_latest("Zweiter Fehler")
        for _ in range(3):
            self.assertEqual(self.advance(), automation.STOP)
        self.assertEqual((self.auto.state, self.auto.halt_code), ("HALTED", "VERIFY_FAILED"))
        self.assertIn("Zweiter Fehler", self.auto.halt_reason)
        self.assertEqual(VerifyRun.objects.count(), 2)
        self.resume()
        self.advance()
        self.assertEqual(VerifyRun.objects.count(), 3)

    def test_resume_counts_a_run_that_is_already_there_or_a_newer_commit(self):
        for newer in (False, True):
            with self.subTest(newer=newer):
                VerifyRun.objects.all().delete()
                AutomationRun.objects.filter(pk=self.auto.pk).update(state="ACTIVE", step="CI_WAIT", context={})
                self.head = HEAD
                self.halted()
                self.resume()
                if newer:
                    self.head = NEWER
                else:
                    verify_runs.start(self.task, HEAD)
                self.assertEqual(self.advance(), automation.WAIT)
                self.assertEqual(VerifyRun.objects.count(), 2)
                self.assertEqual(VerifyRun.objects.latest("created_at").head_sha, self.head)
                self.fail_latest("Wieder gebrochen")
                self.assertEqual(self.advance(), automation.STOP)
                self.assertEqual(VerifyRun.objects.count(), 2)

    def test_resume_uses_the_failure_of_the_returned_commit(self):
        for self.head in (HEAD, NEWER):
            self.advance()
            self.fail_latest("Fehler")
        self.head = HEAD
        self.assertEqual(self.advance(), automation.STOP)
        self.resume()
        self.assertEqual(self.advance(), automation.WAIT)
        self.assertEqual(VerifyRun.objects.get(state="RUNNING").head_sha, HEAD)

    def both_failed(self):
        """Erst scheitert HEAD, dann NEWER. Danach steht der Pull-Request wieder auf HEAD, und der Lauf hält."""
        for self.head in (HEAD, NEWER):
            self.advance()
            self.fail_latest("Fehler")
        self.head = HEAD
        self.assertEqual(self.advance(), automation.STOP)

    def test_halt_of_an_older_version_restarts_the_current_commit_once(self):
        self.both_failed()
        self.auto.context.pop("failed_verify")
        self.auto.save(update_fields=["context"])
        self.resume()
        self.assertEqual(self.advance(), automation.WAIT)
        self.assertEqual(VerifyRun.objects.get(state="RUNNING").head_sha, HEAD)
        self.fail_latest("Wieder gebrochen")
        for _ in range(2):
            self.assertEqual(self.advance(), automation.STOP)
        self.assertEqual(VerifyRun.objects.count(), 3)

    def test_halt_of_an_older_version_counts_a_run_that_is_already_there(self):
        for head in (HEAD, NEWER):
            with self.subTest(newer=head == NEWER):
                VerifyRun.objects.all().delete()
                AutomationRun.objects.filter(pk=self.auto.pk).update(state="ACTIVE", step="CI_WAIT", context={})
                self.head = HEAD
                self.halted()
                self.auto.context.pop("failed_verify")
                self.auto.save(update_fields=["context"])
                self.resume()
                self.head = head
                if head == HEAD:
                    verify_runs.start(self.task, HEAD)
                self.assertEqual(self.advance(), automation.WAIT)
                self.fail_latest("Wieder gebrochen")
                self.assertEqual(self.advance(), automation.STOP)
                self.assertEqual(VerifyRun.objects.count(), 2)

    def test_a_rejected_restart_keeps_the_failure_for_the_next_click(self):
        self.both_failed()
        self.resume()
        with patch.object(verify_runs, "start", side_effect=verify_runs.VerifyError("Der Worker ist nicht erreichbar.")):
            self.assertEqual(self.advance(), automation.STOP)
        self.assertEqual(self.auto.halt_code, "VERIFY_FAILED")
        self.resume()
        self.assertEqual(self.advance(), automation.WAIT)
        self.assertEqual(VerifyRun.objects.get(state="RUNNING").head_sha, HEAD)

    def test_two_drivers_start_only_one_run_per_click(self):
        self.halted()
        self.resume()
        first, second = automation._load(self.auto.pk), automation._load(self.auto.pk)
        automation.step(first)
        self.fail_latest("Sofort gebrochen")
        automation.step(second)
        self.assertEqual(VerifyRun.objects.count(), 2)

    def test_a_second_driver_never_halts_with_the_old_failure_while_the_new_run_starts(self):
        self.halted()
        self.resume()
        second = automation._load(self.auto.pk)
        evidence = verify_runs.evidence_state(self.task, HEAD)
        real = verify_runs.start
        started = []

        def start(*args, **kwargs):
            # Der zweite Treiber hat den Stand vor dem Klick gelesen, ein dritter liest ihn genau jetzt.
            if not started:
                started.append(None)
                with patch.object(verify_runs, "evidence_state", return_value=evidence):
                    outcomes.append(automation.step(second))
                outcomes.append(automation.step(automation._load(self.auto.pk)))
            return real(*args, **kwargs)

        outcomes = []
        with patch.object(verify_runs, "start", side_effect=start):
            outcomes.append(self.advance())
        self.assertEqual(outcomes, [automation.WAIT] * 3)
        self.assertEqual((self.auto.state, self.auto.halt_code), ("ACTIVE", ""))
        self.assertEqual(VerifyRun.objects.count(), 2)

    def test_a_driver_with_old_evidence_starts_no_third_run(self):
        self.halted()
        self.resume()
        second = automation._load(self.auto.pk)
        evidence = verify_runs.evidence_state(self.task, HEAD)
        self.advance()
        self.fail_latest("Sofort gebrochen")
        with patch.object(verify_runs, "evidence_state", return_value=evidence):
            automation.step(second)
        self.assertEqual(VerifyRun.objects.count(), 2)
        self.assertEqual(self.advance(), automation.STOP)
        self.assertIn("Sofort gebrochen", self.auto.halt_reason)

    def test_old_evidence_keeps_the_waiting_successor_of_another_commit(self):
        self.halted()
        failed = str(VerifyRun.objects.get().pk)
        self.resume()
        Worker.objects.update(reachable=False)
        self.advance()
        successor = VerifyRun.objects.latest("created_at")
        self.head = NEWER
        new = self.waiting(NEWER)
        self.assertEqual(verify_runs.start(self.task, HEAD, replaces=failed).pk, successor.pk)
        new.refresh_from_db()
        self.assertEqual((new.state, new.execution_run.status), ("RUNNING", "PENDING"))
        self.assertEqual(new.execution_run.queue_entry.state, WorkerQueueEntry.State.WAITING)

    def test_a_backend_stop_during_the_start_keeps_the_click(self):
        self.halted()
        self.resume()
        with patch.object(verify_runs, "start", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.advance()
        self.assertEqual(self.advance(), automation.WAIT)
        self.assertEqual(VerifyRun.objects.count(), 2)

    def test_a_refused_start_halts_with_its_reason(self):
        self.halted()
        self.resume()
        with patch.object(verify_runs, "start", side_effect=verify_runs.VerifyError("Worker geschlossen")):
            self.assertEqual(self.advance(), automation.STOP)
        self.assertEqual(self.auto.halt_code, "VERIFY_FAILED")
        self.assertIn("Worker geschlossen", self.auto.halt_reason)

    # -- Frist --------------------------------------------------------------------------------

    def test_waiting_run_ends_after_the_configured_time(self):
        SystemSettings.objects.update(verify_run_wait_minutes=30)
        run = self.waiting()
        self.age(run, 29)
        worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(run.state, "RUNNING")
        self.age(run, 31)
        worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(run.state, "FAILED")
        self.assertIn("30 Minuten", run.error)
        self.assertIn("nicht erreichbar", run.error)
        self.assertEqual(run.execution_run.status, "FAILED")
        self.assertFalse(WorkerQueueEntry.objects.exists())
        self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "failed")

    def test_the_time_limit_also_applies_without_the_background_check(self):
        run = self.waiting()
        self.age(run, 181)
        self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "failed")

    def test_dispatch_without_tick_cannot_start_an_overdue_run(self):
        run = self.waiting()
        self.age(run, 181)
        Worker.objects.update(reachable=True)
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.execution_run.queue_entry.state, WorkerQueueEntry.State.ASSIGNED)
        self.assertFalse(worker_queue.start_assigned(run.execution_run))
        run.refresh_from_db()
        self.assertIsNone(run.execution_run.started_at)
        self.assertEqual((run.state, run.execution_run.status), ("FAILED", "FAILED"))
        self.assertIn("180 Minuten", run.error)

    def test_a_started_run_is_not_ended_by_the_waiting_time(self):
        run = verify_runs.start(self.task, HEAD)
        self.assertTrue(worker_queue.start_assigned(run.execution_run))
        self.age(run, 5000)
        worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(run.state, "RUNNING")
        # Auch wenn der Lauf erst zwischen Prüfung und Abschluss startet, gilt der Start.
        run.execution_run.started_at = None
        self.assertFalse(verify_runs._end_waiting(run, "zu spät"))
        self.assertEqual(AgentExecutionRun.objects.get().status, "PENDING")

    def test_ending_a_waiting_run_is_all_or_nothing(self):
        run = self.waiting()
        self.age(run, 181)
        with patch.object(verify_runs, "_finish", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            verify_runs.end_overdue_waits(timezone.now())
        run.refresh_from_db()
        self.assertEqual((run.state, run.execution_run.status), ("RUNNING", "PENDING"))
        self.assertTrue(WorkerQueueEntry.objects.exists())
        verify_runs.end_overdue_waits(timezone.now())
        run.refresh_from_db()
        self.assertEqual((run.state, run.execution_run.status), ("FAILED", "FAILED"))

    def test_a_run_and_its_slot_end_together(self):
        run = verify_runs.start(self.task, HEAD)
        self.assertTrue(worker_queue.start_assigned(run.execution_run))
        real = AgentExecutionRun.objects.filter

        def crash(*args, **kwargs):
            if kwargs.get("status") == "PENDING":
                raise KeyboardInterrupt
            return real(*args, **kwargs)

        with patch.object(AgentExecutionRun.objects, "filter", side_effect=crash), \
                self.assertRaises(KeyboardInterrupt):
            verify_runs._finish(run, "PASSED", "", "ok")
        run.refresh_from_db()
        self.assertEqual((run.state, run.execution_run.status), ("RUNNING", "PENDING"))

    def test_the_time_limit_is_a_setting(self):
        self.assertEqual(SystemSettings.get_solo().verify_run_wait_minutes, 180)
        self.assertEqual(SystemSettings.default_values()["verify_run_wait_minutes"], 180)
        self.assertEqual(SystemSettingsIn(verify_run_wait_minutes=5).verify_run_wait_minutes, 5)
        with self.assertRaises(ValueError):
            SystemSettingsIn(verify_run_wait_minutes=4)

    # -- Neuerer Stand ------------------------------------------------------------------------

    def test_stale_start_keeps_the_current_commit(self):
        self.head = NEWER
        new = self.waiting(NEWER)
        with self.assertRaises(verify_runs.VerifyError):
            verify_runs.start(self.task, HEAD)
        new.refresh_from_db()
        self.assertEqual(new.state, "RUNNING")

    def test_newer_commit_replaces_a_waiting_run(self):
        old = self.waiting()
        self.head = NEWER
        new = verify_runs.start(self.task, NEWER)
        old.refresh_from_db()
        self.assertEqual((old.state, new.state, new.head_sha), ("FAILED", "RUNNING", NEWER))
        self.assertIn(NEWER[:10], old.error)
        self.assertEqual(list(WorkerQueueEntry.objects.values_list("run_id", flat=True)), [new.execution_run_id])
        self.assertEqual(verify_runs.start(self.task, NEWER).pk, new.pk)

    def test_newer_commit_does_not_stop_a_started_run(self):
        old = verify_runs.start(self.task, HEAD)
        self.assertTrue(worker_queue.start_assigned(old.execution_run))
        with self.assertRaises(verify_runs.VerifyError):
            verify_runs.start(self.task, NEWER)
        old.refresh_from_db()
        self.assertEqual((old.state, VerifyRun.objects.count()), ("RUNNING", 1))

    def test_a_refused_start_keeps_the_waiting_run(self):
        old = self.waiting()
        SystemSettings.objects.update(worker_disconnected=True)
        with self.assertRaises(verify_runs.VerifyError):
            verify_runs.start(self.task, NEWER)
        old.refresh_from_db()
        self.assertEqual(old.state, "RUNNING")

    # -- Merge-Regeln -------------------------------------------------------------------------

    def test_only_a_passed_run_for_exactly_this_commit_is_evidence(self):
        self.waiting()
        self.head = NEWER
        run = verify_runs.start(self.task, NEWER)
        self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "failed")
        verify_runs._finish(run, "PASSED", "", "ok")
        self.assertEqual(verify_runs.evidence_state(self.task, NEWER)["state"], "passed")
        self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "failed")
