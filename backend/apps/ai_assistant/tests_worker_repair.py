from datetime import timedelta
from unittest.mock import patch

import requests
from django.db import DatabaseError, OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.projects.models import Project, ProjectThread
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

from . import automation_overview, router, verify_runs, worker_queue, worker_repair, worker_selection
from .freshness import add_freshness_check
from .models import AgentExecutionRun, PromptLog, RetiredWorktree, VerifyRun, Worker, WorkerQueueEntry
from .sandbox_service import TaskWorktreeService
from .worker_service import WorkerService


class Crash(BaseException):
    """Das Backend endet mitten im Lauf. Kein except Exception fängt das ab."""


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class WorkerRepairTests(TestCase):
    def setUp(self):
        self.worker = Worker.objects.create(name="A", address="https://example.org", reachable=True)
        self.background = self.enterContext(patch.object(router, "run_in_background"))
        self.enterContext(patch.object(router, "close_old_connections"))
        self.enterContext(patch.object(worker_repair, "restart", side_effect=AssertionError))
        self.enterContext(patch.object(TaskWorktreeService, "discard_worktree", side_effect=AssertionError))
        self.enterContext(patch.object(WorkerService, "_request", side_effect=requests.Timeout()))
        self.stale = timezone.now() - timedelta(seconds=router.RESUME_AFTER_SECONDS + 1)

    def enqueue(self, task=None, **options):
        defaults = dict(
            task=task, cli="agy", prompt="Prüfen", timeout_sec=90, auto_wake=False,
            use_repo_context=False, use_isolated_worktree=False, cwd=None, repo_override=None, actor="po-test",
        )
        return router.start_background_cli_run(**(defaults | options))

    def orphan(self):
        run = self.enqueue()
        AgentExecutionRun.objects.filter(pk=run.pk).update(
            started_at=self.stale, poll_heartbeat_at=self.stale, worker_job_id=run.pk.hex,
            resume_context={"cli": "agy", "timeout_sec": 90},
        )
        self.background.reset_mock()
        return run

    def repair(self, run, reply):
        with patch.object(WorkerService, "get_job", side_effect=[reply]) as get_job, \
                patch.object(WorkerService, "start_job", side_effect=AssertionError) as start:
            worker_queue.tick()
            fn, *args = self.background.call_args.args
            self.assertEqual((fn, args[0]), (router._resume_run_async, run.pk))
            fn(*args, **self.background.call_args.kwargs)
        self.assertEqual(get_job.call_args.args[0], run.pk.hex)
        start.assert_not_called()
        run.refresh_from_db()

    def test_waiter_records_only_status_changes(self):
        Worker.objects.filter(pk=self.worker.pk).update(reachable=False)
        run = self.enqueue()
        before = len(run.steps)
        for _ in range(60):
            worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(len(run.steps), before + 1)
        with patch.object(WorkerService, "_request", return_value=(200, {"capabilities": []})):
            worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(len(run.steps), before + 2)
        self.assertIn("ist erreichbar", run.steps[-1]["detail"])

    def test_repeated_wake_records_one_attempt_per_outage(self):
        run = self.orphan()
        before = len(run.steps)
        with patch.object(WorkerService, "can_wake", return_value=True), patch.object(WorkerService, "wake"):
            for _ in range(60):
                router._resume_run_async(run.pk)
            run.refresh_from_db()
            self.assertEqual(len(run.steps), before + 1)
            self.assertEqual(sum("Weck" in step["title"] for step in run.steps), 1)
            with patch.object(WorkerService, "get_job", return_value=(200, {"state": "RUNNING"})), \
                    patch.object(WorkerService, "wait_for_job", return_value={
                        "unconfirmed": True, "success": False, "error": "Zeitüberschreitung",
                    }):
                router._resume_run_async(run.pk)
            run.refresh_from_db()
            self.assertEqual(len(run.steps), before + 2)
            Worker.objects.update(last_wake_at=None)  # Der Weckabstand ist vorbei.
            router._resume_run_async(run.pk)
        run.refresh_from_db()
        self.assertEqual(sum("Weck" in step["title"] for step in run.steps), 2)

    def test_running_job_is_followed_with_live_progress_until_done(self):
        run = self.orphan()
        replies = [
            (200, {"state": "RUNNING", "events": [{"seq": 1, "text": "Datei gelesen"}]}),
            (200, {"state": "DONE", "success": True, "output": "Fertig"}),
        ]
        with patch.object(WorkerService, "get_job", side_effect=replies), \
                patch.object(WorkerService, "start_job", side_effect=AssertionError):
            router._resume_run_async(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS")
        self.assertTrue(any(step["type"] == "RESUMED" for step in run.steps))
        self.assertTrue(any(step["title"] == "Datei gelesen" for step in run.steps))
        self.assertFalse(WorkerQueueEntry.objects.filter(run=run).exists())

    def test_repeated_running_job_keeps_slot_without_repeated_steps(self):
        run = self.orphan()
        before = len(run.steps)

        def timeout(job_id, remaining, on_progress):
            return {
                "state": "DONE", "outcome": "TIMEOUT", "unconfirmed": True, "success": False,
                "error": f"Zeitüberschreitung nach {remaining}s (keine Abschlussmeldung des Workers).",
            }

        with patch.object(WorkerService, "get_job", return_value=(200, {"state": "RUNNING"})), \
                patch.object(WorkerService, "wait_for_job", side_effect=timeout) as wait:
            for tick in range(60):
                with patch.object(timezone, "now", return_value=self.stale + timedelta(seconds=tick + 1)):
                    router._resume_run_async(run.pk)
        self.assertEqual(wait.call_count, 60)
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)
        self.assertEqual(sum(step["type"] == "RESUMED" for step in run.steps), 1)
        self.assertEqual(len(run.steps), before + 1)

    def test_latest_throttles_open_and_unreachable_verifications(self):
        Worker.objects.filter(pk=self.worker.pk).update(max_parallel=2)
        for reply in ((200, {"state": "RUNNING"}), requests.Timeout()):
            with self.subTest(reply=reply):
                run = self.orphan()
                verify = VerifyRun.objects.create(
                    task=Task.objects.create(title="Prüfung"), execution_run=run, job_id=run.pk.hex,
                    head_sha="a" * 40, heartbeat_at=self.stale, timeout_sec=90,
                )
                with patch.object(WorkerService, "get_job", side_effect=[reply] * 20) as get_job:
                    for _ in range(20):
                        self.assertEqual(verify_runs.latest(verify.task, verify.head_sha).state, "RUNNING")
                get_job.assert_called_once()
                verify.refresh_from_db()
                self.assertGreater(verify.heartbeat_at, self.stale)

    def test_only_authorized_manual_cancel_after_timeout_and_reserve(self):
        for role, outcome in (("PRODUCT_OWNER", "UNREACHABLE"), ("ADMIN", "UNAUTHORIZED"), ("ADMIN", "ERROR")):
            with self.subTest(role=role, outcome=outcome):
                run = self.orphan()
                url = f"/api/v1/ai/runs/{run.pk}/cancel"
                headers = {
                    "HTTP_X_KIKOKON_ROLE": role, "HTTP_X_KIKOKON_USER": "po-test",
                    "content_type": "application/json",
                }
                with patch.object(WorkerService, "cancel_job", return_value={"outcome": outcome}) as cancel:
                    AgentExecutionRun.objects.filter(pk=run.pk).update(
                        started_at=timezone.now() - timedelta(seconds=91), worktree_path="arbeitsbaum",
                    )
                    self.assertEqual(self.client.post(url, **headers).status_code, 502)
                    run.refresh_from_db()
                    self.assertEqual(run.status, "PENDING")
                    AgentExecutionRun.objects.filter(pk=run.pk).update(
                        started_at=timezone.now() - timedelta(seconds=391), poll_heartbeat_at=timezone.now(),
                    )
                    denied = self.client.post(url, **{**headers, "HTTP_X_KIKOKON_ROLE": "DEVELOPER"})
                    self.assertEqual(denied.status_code, 403)
                    cancel.assert_called_once()
                    response = self.client.post(url, **headers)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertIn("noch laufen", response.json()["message"])
                self.assertIn("Worktree", response.json()["message"])
                run.refresh_from_db()
                self.assertEqual((run.status, run.worktree_path), ("CANCELLED", "arbeitsbaum"))
                self.assertIn("noch laufen", run.steps[-1]["detail"])
                self.assertFalse(WorkerQueueEntry.objects.filter(run=run).exists())

    def test_concept_prompt_log_is_completed_after_resume(self):
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT",
        )
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "agy", None)):
            result = worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        self.assertTrue(result["unconfirmed"])
        run = AgentExecutionRun.objects.get()
        log = PromptLog.objects.get(thread=thread)
        self.assertEqual(run.resume_context.get("prompt_log_id"), str(log.pk))
        self.assertEqual(log.response_text, "")
        with patch.object(WorkerService, "get_job", return_value=(200, {
            "state": "DONE", "success": True, "output": "Antwort",
        })):
            router._resume_run_async(run.pk)
        log.refresh_from_db()
        self.assertEqual(log.response_text, "Antwort")

    def test_unconfirmed_cli_without_run_completes_prompt_log(self):
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "agy", None)):
            result = WorkerService(self.worker).execute_cli(cli="agy", prompt="Frage")
        self.assertTrue(result["unconfirmed"])
        self.assertEqual(PromptLog.objects.get().response_text, result["error"])

    def test_only_404_or_done_releases_slot(self):
        run = self.orphan()
        waiting = self.enqueue()
        for reply in (requests.Timeout(), (401, {}), (503, {}), (200, {"state": "RUNNING"})):
            with self.subTest(reply=reply):
                self.repair(run, reply)
                self.assertEqual(run.status, "PENDING")
                self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)
                self.assertEqual(WorkerQueueEntry.objects.get(run=waiting).state, WorkerQueueEntry.State.WAITING)
                if isinstance(reply, requests.Timeout):
                    self.worker.refresh_from_db()
                    self.assertIs(self.worker.reachable, False)
                    self.assertIn("nicht erreichbar", run.steps[-1]["detail"])
                self.assertEqual(run.steps[-1].get("code"), "WORKER_REPAIR")
                AgentExecutionRun.objects.filter(pk=run.pk).update(poll_heartbeat_at=self.stale)
                self.background.reset_mock()
        self.repair(run, (404, {}))
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(run.cli_outcome, "UNTERBROCHEN")
        self.assertEqual(self.background.call_args.args[1], waiting.pk)
        self.assertTrue(any("404" in step["detail"] for step in run.steps))

    def test_worker_done_releases_slot_even_for_worker_timeout(self):
        run = self.orphan()
        self.repair(run, (200, {"state": "DONE", "outcome": "TIMEOUT", "success": False}))
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 1)
        self.assertFalse(WorkerQueueEntry.objects.filter(run=run).exists())
        self.assertTrue(any(step.get("code") == "WORKER_REPAIR" for step in run.steps))

    def test_stalled_assignment_keeps_arrival_and_worktree(self):
        task = Task.objects.create(title="Aufgabe", project=Project.objects.create(name="P"))
        run = self.enqueue(task)
        entry = run.queue_entry
        AgentExecutionRun.objects.filter(pk=run.pk).update(poll_heartbeat_at=self.stale, worktree_path="arbeitsbaum")
        self.background.reset_mock()
        worker_queue.tick()
        worker_queue.tick()
        self.background.assert_called_once()
        self.assertEqual(self.background.call_args.args[1], run.pk)
        run.refresh_from_db()
        self.assertEqual((run.queue_entry.pk, run.queue_entry.arrived_at), (entry.pk, entry.arrived_at))
        self.assertEqual((run.worker_id, run.worktree_path), (self.worker.pk, "arbeitsbaum"))
        self.assertEqual(run.steps[-1].get("code"), "WORKER_REPAIR")
        self.assertFalse(RetiredWorktree.objects.exists())

    def test_offline_status_and_recovery_are_recorded_on_waiter(self):
        Worker.objects.filter(pk=self.worker.pk).update(reachable=False)
        run = self.enqueue()
        with patch.object(WorkerService, "_request", side_effect=[requests.Timeout(), (200, {"capabilities": []})]):
            worker_queue.tick()
            worker_queue.tick()
        run.refresh_from_db()
        events = [step["detail"] for step in run.steps if step.get("code") == "WORKER_REPAIR"]
        self.assertEqual(len(events), 2)
        self.assertIn("nicht erreichbar", events[0])
        self.assertEqual(run.queue_entry.state, WorkerQueueEntry.State.ASSIGNED)

    def test_local_polling_timeout_keeps_slot(self):
        run = self.orphan()
        with patch.object(WorkerService, "get_job", return_value=(200, {"state": "RUNNING"})), \
                patch("apps.ai_assistant.worker_service.JOB_RESULT_GRACE_SECONDS", -1000):
            client = WorkerService(self.worker)
            result = client.job_result(client.wait_for_job(run.pk.hex, 90), "agy")
            router._finish_worker_run(run.pk, result, {})
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        self.assertEqual(run.steps[-1].get("code"), "WORKER_REPAIR")
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_start_request_timeout_keeps_job_id_for_lookup(self):
        run = self.enqueue()
        fn, *args = self.background.call_args.args
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "_request", side_effect=requests.Timeout()), \
                patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "agy", None)):
            fn(*args, **self.background.call_args.kwargs)
        run.refresh_from_db()
        self.assertEqual((run.status, run.worker_job_id), ("PENDING", run.pk.hex))
        self.assertEqual(run.steps[-1].get("code"), "WORKER_REPAIR")

    def start_unconfirmed(self, run):
        fn, *args = self.background.call_args.args
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "agy", None)):
            fn(*args, **self.background.call_args.kwargs)
        run.refresh_from_db()
        self.assertEqual((run.status, run.worker_job_id), ("PENDING", run.pk.hex), run.summary)

    def resume_at(self, run, when, reply):
        with patch.object(timezone, "now", return_value=when), \
                patch.object(WorkerService, "get_job", side_effect=[reply]):
            router._resume_run_async(run.pk)
        run.refresh_from_db()

    def test_404_after_unconfirmed_start_waits_for_grace(self):
        run = self.enqueue()
        started = timezone.now()
        with patch.object(timezone, "now", return_value=started):
            self.start_unconfirmed(run)
        waiting = self.enqueue()
        self.resume_at(run, started + timedelta(seconds=179), (404, {}))
        self.assertEqual(run.status, "PENDING")
        self.assertIn("kennt den Job noch nicht", run.steps[-1]["detail"])
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)
        self.assertEqual(WorkerQueueEntry.objects.get(run=waiting).state, WorkerQueueEntry.State.WAITING)
        self.resume_at(run, started + timedelta(seconds=180), (404, {}))
        self.assertEqual((run.status, run.cli_outcome), ("FAILED", "UNTERBROCHEN"))
        self.assertEqual(WorkerQueueEntry.objects.get(run=waiting).state, WorkerQueueEntry.State.ASSIGNED)

    def test_confirmed_job_has_no_grace_on_later_404(self):
        run = self.enqueue()
        self.start_unconfirmed(run)
        with patch.object(WorkerService, "wait_for_job", return_value={
            "state": "DONE", "unconfirmed": True, "success": False, "error": "Zeitüberschreitung",
        }):
            self.resume_at(run, timezone.now() + timedelta(seconds=61), (200, {"state": "RUNNING"}))
        self.assertEqual(run.status, "PENDING")
        self.resume_at(run, timezone.now() + timedelta(seconds=62), (404, {}))
        self.assertEqual(run.status, "FAILED")

    def test_unconfirmed_verify_start_waits_for_grace(self):
        run = self.enqueue()
        verify = VerifyRun.objects.create(
            task=Task.objects.create(title="Prüfung"), execution_run=run, job_id="job-test", worktree_path="arbeitsbaum",
            commands="npm test", heartbeat_at=timezone.now(), timeout_sec=90,
        )
        with patch.object(worker_queue, "ready_for_start", return_value={
            "is_awake": True, "capabilities": ["verify"],
        }), \
                patch("apps.ai_assistant.worker_service.worker_repo_path", return_value="repo"), \
                patch("apps.ai_assistant.worker_service.validate_worker_paths"):
            started = timezone.now()
            with patch.object(timezone, "now", return_value=started):
                verify_runs._execute(verify.pk)
        VerifyRun.objects.filter(pk=verify.pk).update(heartbeat_at=self.stale)
        AgentExecutionRun.objects.filter(pk=verify.execution_run_id).update(started_at=self.stale)
        with patch.object(WorkerService, "get_job", return_value=(404, {})) as get_job:
            with patch.object(timezone, "now", return_value=started + timedelta(seconds=179)):
                verify_runs.reconcile(VerifyRun.objects.get(pk=verify.pk))
            get_job.assert_called_once_with("job-test", timeout=5)
            verify.refresh_from_db()
            self.assertEqual(verify.state, "RUNNING")
            VerifyRun.objects.filter(pk=verify.pk).update(heartbeat_at=self.stale)
            with patch.object(timezone, "now", return_value=started + timedelta(seconds=180)):
                verify_runs.reconcile(VerifyRun.objects.get(pk=verify.pk))
        verify.refresh_from_db()
        self.assertEqual(verify.state, "FAILED")

    def test_database_error_while_following_a_job_keeps_it_open(self):
        client = WorkerService(self.worker)
        done = {"state": "DONE", "success": True}
        with patch.object(client, "get_job", side_effect=[OperationalError("Verbindung getrennt"), (200, done)]), \
                patch("apps.ai_assistant.worker_service.time.sleep"):
            self.assertEqual(client.wait_for_job("job-test", 60), done)

    def test_error_while_closing_an_open_job_keeps_slot(self):
        run = self.enqueue()
        with patch.object(router, "_finish_worker_run", side_effect=OperationalError("Verbindung getrennt")):
            self.start_unconfirmed(run)
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_ambiguous_start_replies_stay_open(self):
        client = WorkerService(self.worker)
        for status, data, open_job in (
            (502, {}, True), (504, {}, True), (202, [], True), (500, {"error": "Fehler"}, False), (400, {}, False),
        ):
            with self.subTest(status=status), patch.object(client, "_request", return_value=(status, data)):
                self.assertEqual(bool(client._post_job({}).get("unconfirmed")), open_job)

    def crash(self, run, method="_post_job"):
        """Bricht den Start in der genannten Worker-Methode ab und lässt danach das Lebenszeichen veralten."""
        fn, *args = self.background.call_args.args
        status = {"return_value": {"is_awake": True, "capabilities": ["jobs"]}}
        with patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "agy", None)), \
                patch.object(WorkerService, "get_status", **status), \
                patch.object(WorkerService, method, side_effect=Crash), self.assertRaises(Crash):
            fn(*args, **self.background.call_args.kwargs)
        self.background.reset_mock()
        run.refresh_from_db()
        AgentExecutionRun.objects.filter(pk=run.pk).update(poll_heartbeat_at=self.stale)

    def assert_slot(self, run, waiting, *, held):
        run.refresh_from_db()
        self.assertEqual(run.status == "PENDING", held, run.summary)
        state = WorkerQueueEntry.State.WAITING if held else WorkerQueueEntry.State.ASSIGNED
        self.assertEqual(WorkerQueueEntry.objects.get(run=waiting).state, state)

    def test_crash_after_accepted_start_follows_same_job(self):
        run = self.enqueue()
        waiting = self.enqueue()
        self.crash(run)
        self.assertEqual((run.worker_job_id, run.worker_id), (run.pk.hex, self.worker.pk))
        with patch.object(WorkerService, "wait_for_job", return_value={
            "state": "DONE", "unconfirmed": True, "success": False, "error": "Zeitüberschreitung",
        }):
            self.repair(run, (200, {"state": "RUNNING"}))
        self.assert_slot(run, waiting, held=True)
        self.assertTrue(any(step["type"] == "RESUMED" for step in run.steps))
        AgentExecutionRun.objects.filter(pk=run.pk).update(poll_heartbeat_at=self.stale)
        self.repair(run, (200, {"state": "DONE", "success": True, "output": "Fertig"}))
        self.assertEqual((run.status, run.summary), ("SUCCESS", "Fertig"))
        self.assert_slot(run, waiting, held=False)

    def test_crash_before_post_ends_as_not_started(self):
        run = self.enqueue()
        waiting = self.enqueue()
        self.crash(run)
        self.repair(run, (404, {}))
        self.assert_slot(run, waiting, held=True)
        self.resume_at(run, timezone.now() + timedelta(seconds=181), (404, {}))
        self.assertEqual((run.status, run.cli_outcome), ("FAILED", "UNTERBROCHEN"))
        self.assertIn("nicht gestartet", run.summary)
        self.assert_slot(run, waiting, held=False)

    def test_crash_during_preparation_ends_as_not_started_without_worker(self):
        run = self.enqueue()
        waiting = self.enqueue()
        self.crash(run, "get_status")
        self.assertEqual(run.worker_job_id, "")
        with patch.object(WorkerService, "get_job", side_effect=AssertionError):
            worker_queue.tick()
        self.assert_slot(run, waiting, held=False)
        self.assertIn("nicht gestartet", run.summary)

    def test_unreachable_worker_after_crash_holds_slot_until_deadline(self):
        run = self.enqueue()
        waiting = self.enqueue()
        self.crash(run)
        self.repair(run, requests.Timeout())
        self.assert_slot(run, waiting, held=True)
        limit = 90 + router.STALE_RUN_RESERVE_MINUTES * 60
        self.resume_at(run, timezone.now() + timedelta(seconds=limit - 10), requests.Timeout())
        self.assert_slot(run, waiting, held=True)
        self.resume_at(run, timezone.now() + timedelta(seconds=limit + 10), requests.Timeout())
        self.assertEqual((run.status, run.cli_outcome), ("FAILED", "UNTERBROCHEN"))
        self.assertIn("nicht bestätigt", run.summary)
        self.assertFalse(WorkerQueueEntry.objects.filter(run=run).exists())

    def test_worker_back_before_deadline_finishes_the_same_job(self):
        run = self.enqueue()
        waiting = self.enqueue()
        self.crash(run)
        self.repair(run, requests.Timeout())
        self.assert_slot(run, waiting, held=True)
        self.resume_at(run, timezone.now() + timedelta(seconds=120), (200, {
            "state": "DONE", "success": True, "output": "Fertig",
        }))
        self.assertEqual((run.status, run.summary), ("SUCCESS", "Fertig"))
        self.assert_slot(run, waiting, held=False)

    def test_answers_without_job_state_do_not_extend_the_deadline(self):
        for reply in ({}, {"state": "DONE", "unconfirmed": True}):
            with self.subTest(reply=reply):
                self.background.reset_mock()
                run = self.enqueue()
                self.crash(run)
                self.resume_at(run, timezone.now() + timedelta(seconds=300), (200, reply))
                self.assertEqual(run.status, "PENDING")
                self.resume_at(run, timezone.now() + timedelta(seconds=400), (200, reply))
                self.assertEqual(run.status, "FAILED")
                self.assertIn("nicht bestätigt", run.summary)
                self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 1)

    def test_binding_survives_second_interruption(self):
        done = (200, {"state": "DONE", "success": True, "output": "Fertig"})
        for error in (Crash, DatabaseError):
            with self.subTest(error=error.__name__):
                task = Task.objects.create(title="Aufgabe", project=Project.objects.create(name=error.__name__))
                run = self.orphan()
                AgentExecutionRun.objects.filter(pk=run.pk).update(task=task, resume_context={
                    "cli": "agy", "timeout_sec": 90, "start_open_since": self.stale.isoformat(),
                })
                with patch.object(worker_queue, "bind_task", side_effect=error), \
                        patch.object(WorkerService, "get_job", side_effect=[done]):
                    if error is Crash:
                        with self.assertRaises(Crash):
                            router._resume_run_async(run.pk)
                    else:
                        router._resume_run_async(run.pk)
                run.refresh_from_db()
                self.assertEqual(run.status, "PENDING")
                self.resume_at(run, timezone.now(), done)
                self.assertEqual(run.status, "SUCCESS")
                self.assertEqual(Task.objects.get(pk=task.pk).worker_binding.worker_id, self.worker.pk)

    def test_concept_run_of_previous_version_keeps_its_own_time_limit(self):
        for minutes in (5, 60):
            with self.subTest(minutes=minutes):
                SystemSettings.objects.update_or_create(pk=1, defaults={"automation_run_timeout_minutes": minutes})
                run = AgentExecutionRun.objects.create(
                    status="PENDING", worker=self.worker, started_at=self.stale, poll_heartbeat_at=self.stale,
                )
                WorkerQueueEntry.objects.create(
                    run=run, project=Project.objects.create(name=f"P{minutes}"), worker=self.worker,
                    state=WorkerQueueEntry.State.ASSIGNED,
                )
                router.resume_orphaned_job_runs()
                self.resume_at(run, self.stale + timedelta(seconds=890), requests.Timeout())
                self.assertEqual(run.status, "PENDING")
                self.resume_at(run, self.stale + timedelta(seconds=901), requests.Timeout())
                self.assertEqual(run.status, "FAILED")

    def test_worker_answer_after_deadline_still_counts(self):
        run = self.enqueue()
        self.crash(run)
        self.resume_at(run, timezone.now() + timedelta(hours=3), (200, {
            "state": "DONE", "success": True, "output": "Fertig",
        }))
        self.assertEqual((run.status, run.summary), ("SUCCESS", "Fertig"))

    def test_confirmed_job_has_no_deadline(self):
        run = self.orphan()
        self.resume_at(run, timezone.now() + timedelta(hours=3), requests.Timeout())
        self.assertEqual(run.status, "PENDING")

    def legacy(self, task=None, **options):
        """Lauf der vorigen Version: gestartet, aber ohne vorgemerkte Job-ID."""
        run = self.enqueue(task, **options)
        AgentExecutionRun.objects.filter(pk=run.pk).update(started_at=self.stale, poll_heartbeat_at=self.stale)
        self.background.reset_mock()
        return run

    def test_run_of_previous_version_asks_worker_before_release(self):
        run = self.legacy()
        waiting = self.enqueue()
        self.assertFalse(router.stale_pending_runs(timezone.now()).exists())
        with patch.object(WorkerService, "wait_for_job", return_value={
            "state": "DONE", "success": True, "output": "Fertig",
        }):
            self.repair(run, (200, {"state": "RUNNING"}))
        self.assertEqual(run.status, "SUCCESS", run.summary)
        self.assert_slot(run, waiting, held=False)

    def test_run_of_previous_version_unknown_to_worker_is_released(self):
        run = self.legacy()
        waiting = self.enqueue()
        self.repair(run, (404, {}))
        self.assert_slot(run, waiting, held=True)
        self.resume_at(run, timezone.now() + timedelta(seconds=180), (404, {}))
        self.assertIn("nicht gestartet", run.summary)
        self.assert_slot(run, waiting, held=False)

    def analysis(self):
        """Überschneidungsanalyse der vorigen Version samt der erfolgreichen Antwort des Workers."""
        task = Task.objects.create(title="Aufgabe", project=Project.objects.create(name="P"))
        run = self.legacy(task, post_process="touch_surface")
        Task.objects.filter(pk=task.pk).update(touch_surface={"status": "RUNNING", "run_id": str(run.pk)})
        return task, run, (200, {"state": "DONE", "success": True, "output": '{"files": ["a.py"]}'})

    def test_run_of_previous_version_is_processed_after_success(self):
        task, run, done = self.analysis()
        self.repair(run, done)
        self.assertEqual(run.status, "SUCCESS", run.summary)
        task.refresh_from_db()
        self.assertEqual((task.touch_surface["status"], task.touch_surface["files"]), ("DONE", ["a.py"]))

    def test_run_of_previous_version_without_task_is_processed(self):
        for reply, success in (
            ((200, {"state": "DONE", "success": True, "output": "Fertig"}), True),
            ((200, {"state": "DONE", "success": False, "error": "Abbruch"}), False),
        ):
            with self.subTest(success=success):
                run, processed = self.legacy(post_process="zaehlen"), []
                with patch.dict(router.RUN_POST_PROCESSORS, {
                    "zaehlen": lambda run, result: processed.append((run.pk, result["success"])),
                }):
                    self.repair(run, reply)
                self.assertEqual(processed, [(run.pk, success)])

    def test_run_of_previous_version_gets_the_context_of_a_regular_start(self):
        """Fehlt hier ein neues Feld des Starts, geht es beim Update verloren."""
        project = Project.objects.create(name="P", repo_path="/repos/p", git_url="https://example.org/team/p.git")
        worktree = {"supported": True, "exists": True, "has_changes": True, "worktree_path": "/worktrees/p"}
        repo = {"use_repo_context": True, "repo_override": "/repos/p"}
        isolated = {**repo, "use_isolated_worktree": True}
        cases = {
            "ohne Repo": {},
            "Ticket": {**repo, "post_process": "servicedesk_ticket"},
            "Umsetzung": {**isolated, "prompt": add_freshness_check("Bauen")},
            "Schärfung": {**isolated, "read_only_refinement": True},
            "Abschluss": {**isolated, "require_existing_worktree": True},
        }
        # Der Prüfkontext wird vor dem Senden mit allen übrigen Angaben gespeichert und fehlt deshalb nie allein.
        ignored = {"start_tracked", "start_open_since", "prompt_log_id", "retry_busy", "verification_context"}
        for name, options in cases.items():
            with self.subTest(name), \
                    patch.object(router, "_ensure_task_ready_for_ai_implementation"), \
                    patch.object(TaskWorktreeService, "prepare_worktree", return_value=worktree), \
                    patch.object(TaskWorktreeService, "get_worktree_status", return_value=worktree):
                AgentExecutionRun.objects.all().delete()
                task = Task.objects.create(title=name, project=project)
                self.background.reset_mock()
                run = self.enqueue(task, **options)
                fn, *args = self.background.call_args.args
                started = []

                def execute(**kwargs):
                    started.append(dict(kwargs["execution_run"].resume_context))
                    return {"busy": True}

                with patch.object(WorkerService, "execute_cli", side_effect=execute):
                    fn(*args, **self.background.call_args.kwargs)
                run.refresh_from_db()
                AgentExecutionRun.objects.filter(pk=run.pk).update(
                    started_at=self.stale, poll_heartbeat_at=self.stale, worker_job_id="", resume_context={"timeout_sec": 90},
                )
                router.resume_orphaned_job_runs()
                run.refresh_from_db()
                self.assertEqual(run.worker_job_id, run.pk.hex)
                expected, context = ({k: v for k, v in values.items() if k not in ignored}
                                     for values in (started[0], run.resume_context))
                self.assertEqual(context, expected)

    def test_check_task_of_previous_version_needs_its_commit_even_without_a_path(self):
        project = Project.objects.create(name="P", repo_path="/repos/p", git_url="https://example.org/team/p.git")
        run = self.legacy(Task.objects.create(title="Prüfen", project=project, task_kind="PRUEFUNG"), use_repo_context=True)
        for effect in ({"return_value": "/repos/p"}, {"side_effect": ValueError("Pfad")}):
            with self.subTest(effect), patch("apps.ai_assistant.worker_queue.worker_repo_path", **effect):
                self.assertIs(worker_queue.recover_context(run)["check_checkout"], True)

    def test_unreadable_start_parameters_never_end_as_success(self):
        task, run, done = self.analysis()
        WorkerQueueEntry.objects.filter(run=run).update(start_parameters_enc="kaputt")
        self.repair(run, done)
        self.assertEqual(run.status, "WARNING")
        self.assertIn("nicht lesbar", run.summary)
        self.assertIn("a.py", run.summary)  # Die Antwort bleibt erhalten.
        self.assertEqual(run.resume_context["task_id"], str(task.pk))
        self.assertFalse(WorkerQueueEntry.objects.filter(run=run).exists())

    def test_saved_context_needs_no_start_parameters(self):
        run = self.legacy()
        WorkerQueueEntry.objects.filter(run=run).update(start_parameters_enc="kaputt")
        AgentExecutionRun.objects.filter(pk=run.pk).update(
            resume_context={"cli": "agy", "timeout_sec": 90, "task_id": None, "post_process": None},
        )
        self.repair(run, (200, {"state": "DONE", "success": True, "output": "Fertig"}))
        self.assertEqual((run.status, run.summary), ("SUCCESS", "Fertig"))

    def bound_task(self):
        """Ein schon gebundener Task an einem Worker mit zwei Plätzen."""
        Worker.objects.filter(pk=self.worker.pk).update(max_parallel=2)
        task = Task.objects.create(title="Aufgabe", project=Project.objects.create(name="P"))
        worker_queue.bind_task(task, self.worker)
        return task

    def awake(self):
        return patch.object(WorkerService, "get_status", return_value={
            "is_awake": True, "agent_reachable": True, "capabilities": ["jobs", "verify"],
        })

    def state(self, run):
        return WorkerQueueEntry.objects.get(run=run).state

    def test_unconfirmed_start_holds_bound_task(self):
        task = self.bound_task()
        first = self.enqueue(task, read_only_refinement=True)
        self.crash(first)
        second, other = self.enqueue(task, read_only_refinement=True), self.enqueue()
        self.assertEqual(self.state(second), WorkerQueueEntry.State.WAITING)
        self.assertEqual(self.state(other), WorkerQueueEntry.State.ASSIGNED)  # Der Platz selbst ist frei.
        self.assertIn("startet gerade", automation_overview._wait_reason(
            WorkerQueueEntry.objects.get(run=second), [self.worker], {self.worker.pk: 1}, {}, timezone.now(),
        ))
        AgentExecutionRun.objects.filter(pk=other.pk).update(status="SUCCESS")
        self.resume_at(first, timezone.now(), requests.Timeout())
        worker_queue.dispatch()
        self.assertEqual(self.state(second), WorkerQueueEntry.State.WAITING)
        # Nach der Bestätigung dürfen beide Läufe wie bisher nebeneinander laufen.
        with patch.object(WorkerService, "wait_for_job", return_value={
            "state": "DONE", "unconfirmed": True, "success": False, "error": "Zeitüberschreitung",
        }):
            self.resume_at(first, timezone.now(), (200, {"state": "RUNNING"}))
        self.assertEqual(first.status, "PENDING")
        worker_queue.dispatch()
        self.assertEqual(self.state(second), WorkerQueueEntry.State.ASSIGNED)

    def test_second_assigned_run_of_bound_task_waits_for_the_first_start(self):
        task = self.bound_task()
        first = self.enqueue(task, read_only_refinement=True)
        scheduled = self.background.call_args
        second = self.enqueue(task, read_only_refinement=True)
        later = self.background.call_args
        # Zugeteilte Läufe blockieren sich nicht gegenseitig.
        self.assertEqual({self.state(first), self.state(second)}, {WorkerQueueEntry.State.ASSIGNED})
        self.background.call_args = scheduled
        self.crash(first)
        with self.awake(), patch.object(WorkerService, "execute_cli", side_effect=AssertionError) as execute:
            later.args[0](*later.args[1:], **later.kwargs)
        execute.assert_not_called()
        second.refresh_from_db()
        self.assertEqual((second.status, second.started_at), ("PENDING", None))
        entry = WorkerQueueEntry.objects.get(run=second)
        self.assertEqual((entry.state, entry.worker_id, entry.worker_bound),
                         (WorkerQueueEntry.State.WAITING, self.worker.pk, True))
        # Kennt der Worker den ersten Job nicht, kommt der zweite an die Reihe.
        self.resume_at(first, timezone.now() + timedelta(seconds=181), (404, {}))
        self.assertEqual(first.status, "FAILED")
        self.assertEqual(self.state(second), WorkerQueueEntry.State.ASSIGNED)

    def test_verification_waits_for_unconfirmed_start_of_bound_task(self):
        task = self.bound_task()
        first = self.enqueue(task, read_only_refinement=True)
        scheduled = self.background.call_args
        execution = AgentExecutionRun.objects.create(task=task, status="PENDING", phase="WARTET")
        verify = VerifyRun.objects.create(
            task=task, execution_run=execution, job_id="job-test", commands="npm test", heartbeat_at=timezone.now(),
        )
        with patch.object(verify_runs, "run_in_background"):
            worker_queue.enqueue(execution, project_id=task.project_id, cli="verify", worker=self.worker)
        self.assertEqual(self.state(execution), WorkerQueueEntry.State.ASSIGNED)
        self.background.call_args = scheduled
        self.crash(first)
        with self.awake(), patch.object(verify_runs, "_verify_worktree", side_effect=AssertionError) as prepare:
            verify_runs._execute(verify.pk)
        prepare.assert_not_called()
        execution.refresh_from_db()
        verify.refresh_from_db()
        self.assertEqual((execution.status, execution.started_at, verify.state), ("PENDING", None, "RUNNING"))
        self.assertEqual(self.state(execution), WorkerQueueEntry.State.WAITING)
        with patch.object(verify_runs, "run_in_background") as background:
            self.resume_at(first, timezone.now() + timedelta(seconds=181), (404, {}))
        background.assert_called_once_with(verify_runs._execute, verify.pk)

    def test_run_outside_the_queue_does_not_hold_bound_task(self):
        task = self.bound_task()
        AgentExecutionRun.objects.create(task=task, status="PENDING", started_at=timezone.now())
        run = self.enqueue(task, read_only_refinement=True)
        self.assertEqual(self.state(run), WorkerQueueEntry.State.ASSIGNED)
        fn, *args = self.background.call_args.args
        with self.awake(), patch.object(WorkerService, "execute_cli", return_value={"success": True, "output": "Fertig"}):
            fn(*args, **self.background.call_args.kwargs)
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS")

    def verification(self, **fields):
        run = self.enqueue()
        AgentExecutionRun.objects.filter(pk=run.pk).update(started_at=self.stale, poll_heartbeat_at=self.stale, **fields)
        verify = VerifyRun.objects.create(
            task=Task.objects.create(title="Prüfung"), execution_run=run, job_id="job-test", commands="npm test",
            heartbeat_at=self.stale, timeout_sec=90,
        )
        return run, verify

    def reconcile_at(self, verify, when, reply):
        with patch.object(timezone, "now", return_value=when), \
                patch.object(WorkerService, "get_job", side_effect=[reply]):
            verify_runs.reconcile(VerifyRun.objects.get(pk=verify.pk))
        verify.refresh_from_db()

    def test_unreachable_worker_holds_noted_verification_until_deadline(self):
        now = timezone.now()
        run, verify = self.verification(
            worker_job_id="job-test", resume_context={"timeout_sec": 90, "start_open_since": now.isoformat()},
        )
        limit = 90 + router.STALE_RUN_RESERVE_MINUTES * 60
        self.reconcile_at(verify, now + timedelta(seconds=limit - 1), requests.Timeout())
        self.assertEqual(verify.state, "RUNNING")
        self.reconcile_at(verify, now + timedelta(seconds=limit + 60), requests.Timeout())
        self.assertEqual(verify.state, "FAILED")
        self.assertIn("nicht bestätigt", verify.error)
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 1)

    def test_verification_of_previous_version_is_tracked_without_watchdog(self):
        now = timezone.now()
        old = now - timedelta(seconds=90 + 240)
        for name, reply in (("nicht erreichbar", requests.Timeout()), ("läuft", (200, {"state": "RUNNING"}))):
            with self.subTest(name):
                AgentExecutionRun.objects.all().delete()
                VerifyRun.objects.all().delete()
                run, verify = self.verification()
                AgentExecutionRun.objects.filter(pk=run.pk).update(started_at=old, poll_heartbeat_at=old)
                VerifyRun.objects.filter(pk=verify.pk).update(created_at=old, heartbeat_at=old)
                self.reconcile_at(verify, now, reply)
                run.refresh_from_db()
                self.assertEqual((run.status, run.worker_job_id, verify.state), ("PENDING", "job-test", "RUNNING"))
                self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_verification_of_previous_version_asks_worker_before_release(self):
        run, verify = self.verification()
        self.assertFalse(router.stale_pending_runs(timezone.now()).exists())
        with patch.object(WorkerService, "get_job", return_value=(200, {"state": "RUNNING"})):
            worker_queue.tick()
            worker_queue.tick()
        run.refresh_from_db()
        verify.refresh_from_db()
        self.assertEqual((run.status, run.worker_job_id, verify.state), ("PENDING", "job-test", "RUNNING"))

    def test_resumed_start_binds_task_to_worker(self):
        task = Task.objects.create(title="Aufgabe", project=Project.objects.create(name="P"))
        run = self.orphan()
        AgentExecutionRun.objects.filter(pk=run.pk).update(task=task, resume_context={
            "cli": "agy", "timeout_sec": 90, "start_open_since": self.stale.isoformat(),
        })
        self.repair(run, (200, {"state": "DONE", "success": True, "output": "Fertig"}))
        self.assertEqual(task.worker_binding.worker_id, self.worker.pk)

    def test_run_cancelled_before_sending_never_reaches_worker(self):
        run = self.enqueue()
        fn, *args = self.background.call_args.args

        def status(*args, **kwargs):
            AgentExecutionRun.objects.filter(pk=run.pk).update(status="CANCELLED")
            return {"is_awake": True, "capabilities": ["jobs"]}

        with patch.object(WorkerService, "get_status", side_effect=status), \
                patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "agy", None)), \
                patch.object(WorkerService, "_post_job") as post:
            fn(*args, **self.background.call_args.kwargs)
        post.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, "CANCELLED")

    def test_busy_worker_clears_noted_start(self):
        run = self.enqueue()
        fn, *args = self.background.call_args.args
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "agy", None)), \
                patch.object(WorkerService, "_post_job", return_value={"busy": True}):
            fn(*args, **self.background.call_args.kwargs)
        run.refresh_from_db()
        self.assertEqual((run.status, run.phase, run.worker_job_id), ("PENDING", "WARTET", ""))
        self.assertNotIn("start_open_since", run.resume_context)
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 1)

    def test_crash_during_concept_start_keeps_slot_for_lookup(self):
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT",
        )
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "agy", None)), \
                patch.object(WorkerService, "_post_job", side_effect=Crash), self.assertRaises(Crash):
            worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        run = AgentExecutionRun.objects.get()
        self.assertEqual((run.status, run.worker_job_id), ("PENDING", run.pk.hex))
        self.assertEqual((run.resume_context["cli"], run.resume_context["timeout_sec"]), ("agy", 600))
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_revoked_worker_address_keeps_slot(self):
        run = self.orphan()
        with override_settings(WORKER_ALLOWED_URLS=[]), patch.object(WorkerService, "get_job") as get_job:
            router._resume_run_async(run.pk)
        get_job.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        self.assertEqual(run.steps[-1].get("code"), "WORKER_REPAIR")

    def test_concept_timeout_keeps_slot_for_later_lookup(self):
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT",
        )
        with patch.object(WorkerService, "execute_cli", return_value={
            "success": False, "unconfirmed": True, "error": "Zeitüberschreitung",
        }) as execute:
            worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        run = AgentExecutionRun.objects.get()
        self.assertEqual((run.status, run.worker_job_id), ("PENDING", execute.call_args.kwargs["job_id"]))
        self.assertEqual(run.steps[-1].get("code"), "WORKER_REPAIR")
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_disconnect_blocks_wake(self):
        run = self.orphan()
        SystemSettings.objects.update_or_create(pk=1, defaults={"worker_disconnected": True})
        with patch.object(WorkerService, "can_wake", return_value=True), patch.object(WorkerService, "wake") as wake:
            self.repair(run, requests.Timeout())
        wake.assert_not_called()
        self.assertEqual(run.status, "PENDING")

    def test_foreign_job_response_cannot_release_slot(self):
        run = self.orphan()
        self.repair(run, (200, {"job_id": "anderer-job", "state": "DONE", "success": True}))
        self.assertEqual(run.status, "PENDING")
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_job_without_worker_binding_does_not_query_another_worker(self):
        run = self.orphan()
        AgentExecutionRun.objects.filter(pk=run.pk).update(worker=None)
        WorkerQueueEntry.objects.filter(run=run).update(worker=None)
        with patch.object(WorkerService, "get_job", return_value=(404, {})) as get_job:
            router._resume_run_async(run.pk)
        get_job.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")

    @override_settings(WOL_ENABLED=True)
    def test_wake_uses_existing_path_and_records_attempt(self):
        run = self.orphan()
        with patch.object(WorkerService, "can_wake", return_value=True), \
                patch.object(WorkerService, "wake", return_value={"success": False, "wake_attempted": True}) as wake:
            self.repair(run, requests.Timeout())
        wake.assert_called_once_with(wait_for_online=False)
        self.assertTrue(any("Weck" in step["title"] for step in run.steps))

    def test_new_heartbeat_during_lookup_prevents_stale_release(self):
        run = self.orphan()

        def renewed(*args, **kwargs):
            AgentExecutionRun.objects.filter(pk=run.pk).update(poll_heartbeat_at=timezone.now())
            return 404, {}

        with patch.object(WorkerService, "get_job", side_effect=renewed):
            router._resume_run_async(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_overdue_verify_job_keeps_slot_until_confirmed(self):
        run = self.orphan()
        verify = VerifyRun.objects.create(
            task=Task.objects.create(title="Prüfung"), execution_run=run, job_id=run.pk.hex,
            heartbeat_at=self.stale, timeout_sec=1,
        )
        old = timezone.now() - timedelta(hours=2)
        AgentExecutionRun.objects.filter(pk=run.pk).update(started_at=old, poll_heartbeat_at=old)
        VerifyRun.objects.filter(pk=verify.pk).update(heartbeat_at=old)
        with patch.object(WorkerService, "get_job", side_effect=[requests.Timeout(), (404, {})]):
            worker_queue.tick()
            run.refresh_from_db()
            self.assertEqual(run.status, "PENDING")
            self.assertEqual(run.steps[-1].get("code"), "WORKER_REPAIR")
            AgentExecutionRun.objects.filter(pk=run.pk).update(poll_heartbeat_at=old)
            VerifyRun.objects.filter(pk=verify.pk).update(heartbeat_at=old)
            worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 1)
