from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_urlsafe
from threading import Barrier, Event
from unittest.mock import patch

from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.projects.models import Project, ProjectThread
from apps.tasks.models import Task
from . import router, worker_queue
from .models import AgentExecutionRun, PromptLog, Worker, WorkerQueueEntry


class QueueSetup:
    def setUp(self):
        self.enterContext(patch("apps.ai_assistant.router.close_old_connections"))
        self.worker = Worker.objects.create(name="A", address="https://example.org", max_parallel=1)
        self.background = self.enterContext(patch("apps.ai_assistant.router.run_in_background"))

    def enqueue(self, prompt, **options):
        defaults = dict(
            task=None, cli="agy", prompt=prompt, timeout_sec=90, auto_wake=False,
            use_repo_context=False, use_isolated_worktree=False, cwd=None, repo_override=None, actor="po-test",
        )
        return router.start_background_cli_run(**(defaults | options))


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class WorkerQueueTests(QueueSetup, TestCase):
    def test_orphaned_concepts_release_slot_before_next_run(self):
        project = Project.objects.create(name="P")
        for state in (WorkerQueueEntry.State.WAITING, WorkerQueueEntry.State.ASSIGNED):
            with self.subTest(state=state):
                stale = timezone.now() - timedelta(minutes=2, seconds=1)
                orphan = AgentExecutionRun.objects.create(
                    status="PENDING", phase="WARTET", poll_heartbeat_at=stale, worker=self.worker,
                )
                entry = WorkerQueueEntry.objects.create(run=orphan, project=project, state=state, worker=self.worker)
                WorkerQueueEntry.objects.filter(pk=entry.pk).update(arrived_at=stale)
                self.background.reset_mock()
                next_run = self.enqueue("Danach")
                orphan.refresh_from_db()
                self.assertEqual((orphan.status, orphan.cli_outcome), ("WARNING", "UNTERBROCHEN"))
                self.assertFalse(WorkerQueueEntry.objects.filter(run=orphan).exists())
                self.background.assert_called_once()
                self.assertEqual(self.background.call_args.args[1], next_run.pk)
                AgentExecutionRun.objects.filter(pk=next_run.pk).update(status="SUCCESS")

    def test_live_concept_renews_heartbeat_while_waiting(self):
        first = self.enqueue("Belegt")
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT",
        )
        now = timezone.now()
        with patch.object(timezone, "now", return_value=now) as clock:
            def wait(seconds):
                clock.return_value += timedelta(seconds=seconds)
                if clock.return_value >= now + timedelta(minutes=3):
                    AgentExecutionRun.objects.filter(pk=first.pk).update(status="SUCCESS")

            with patch.object(worker_queue.time, "sleep", side_effect=wait), \
                    patch.object(router.WorkerService, "execute_cli", return_value={"success": True}):
                result = worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        self.assertTrue(result["success"])
        self.assertGreaterEqual(clock.return_value, now + timedelta(minutes=3))

    def test_concept_retries_same_worker_after_one_poll_interval(self):
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT",
        )
        now = timezone.now()
        with patch.object(timezone, "now", return_value=now) as clock:
            def wait(seconds):
                clock.return_value += timedelta(seconds=seconds)
                self.assertLessEqual(clock.return_value, now + timedelta(seconds=worker_queue.JOB_POLL_SECONDS))

            def execute(**kwargs):
                if clock.return_value == now:
                    kwargs["on_busy"](True)
                    return {"busy": True}
                return {"success": True}

            with patch.object(worker_queue.time, "sleep", side_effect=wait), \
                    patch.object(router.WorkerService, "execute_cli", side_effect=execute):
                result = worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        self.assertTrue(result["success"])
        self.assertEqual(clock.return_value, now + timedelta(seconds=worker_queue.JOB_POLL_SECONDS))

    def test_only_first_run_gets_a_thread(self):
        first = self.enqueue("Eins")
        second = self.enqueue("Zwei")
        third = self.enqueue("Drei")
        self.assertEqual(WorkerQueueEntry.objects.get(run=second).state, WorkerQueueEntry.State.WAITING)
        self.background.assert_called_once()
        with patch("apps.ai_assistant.router.WorkerService.execute_cli", return_value={"success": True, "output": "OK"}):
            for run in (first, second, third):
                call = self.background.call_args
                fn, *args = call.args
                self.assertEqual(args[0], run.pk)
                self.background.reset_mock()
                fn(*args, **call.kwargs)
                run.refresh_from_db()
                self.assertEqual(run.status, "SUCCESS", run.summary)
        self.background.assert_not_called()
        self.assertFalse(WorkerQueueEntry.objects.exists())

    def test_expired_waiter_is_interrupted(self):
        self.enqueue("Eins")
        waiting = self.enqueue("Zwei")
        WorkerQueueEntry.objects.filter(run=waiting).update(arrived_at=timezone.now() - timedelta(minutes=181))
        worker_queue.dispatch()
        waiting.refresh_from_db()
        self.assertEqual((waiting.status, waiting.cli_outcome, waiting.phase), ("WARNING", "UNTERBROCHEN", ""))
        self.assertEqual(waiting.steps[-1]["type"], "INTERRUPTED")
        self.assertFalse(WorkerQueueEntry.objects.filter(run=waiting).exists())
        self.background.assert_called_once()

    def test_restart_restores_all_arguments_without_plaintext_secrets(self):
        first = self.enqueue("Eins")
        project = Project.objects.create(name="P")
        task = Task.objects.create(title="T", project=project)
        token = token_urlsafe()
        prompt = f"Prüfe die Datei. Token={token}"
        waiting = self.enqueue(
            prompt, task=task, cli="claude", timeout_sec=345, auto_wake=True, use_repo_context=True,
            use_isolated_worktree=True, cwd="repo/sub", repo_override="repo", actor="po-test",
            post_process="touch_surface", read_only_refinement=True, require_existing_worktree=True,
            project_id=project.pk, sync_base="main",
        )
        entry = WorkerQueueEntry.objects.get(run=waiting)
        self.assertNotIn(token, str(vars(entry)))
        self.assertNotIn(token, str(vars(AgentExecutionRun.objects.get(pk=waiting.pk))))
        self.assertNotIn(prompt, str(vars(entry)))
        self.background.reset_mock()
        AgentExecutionRun.objects.filter(pk=first.pk).update(status="SUCCESS")
        AgentExecutionRun.objects.filter(pk=waiting.pk).update(created_at=timezone.now() - timedelta(minutes=60))
        worker_queue.tick()
        self.background.assert_called_once_with(
            router._run_worker_async, waiting.pk, task.pk, "claude", prompt, 345, True, True, True,
            "repo/sub", "repo", "po-test", "touch_surface", True, require_existing_worktree=True,
            project_id=project.pk, sync_base="main",
        )
        waiting.refresh_from_db()
        self.assertEqual(waiting.worker_id, self.worker.pk)

    def test_restart_between_commit_and_thread_start(self):
        run = self.enqueue("Eins")
        self.background.reset_mock()
        AgentExecutionRun.objects.filter(pk=run.pk).update(
            poll_heartbeat_at=timezone.now() - timedelta(seconds=router.RESUME_AFTER_SECONDS + 1),
        )
        worker_queue.tick()
        worker_queue.tick()
        self.background.assert_called_once()
        self.assertEqual(self.background.call_args.args[1], run.pk)

    def test_interrupted_preparation_frees_slot_without_restart(self):
        first = self.enqueue("Eins")
        second = self.enqueue("Zwei")
        self.background.reset_mock()
        stale = timezone.now() - timedelta(seconds=router.RESUME_AFTER_SECONDS + 1)
        AgentExecutionRun.objects.filter(pk=first.pk).update(
            started_at=stale, poll_heartbeat_at=stale, phase="LAEUFT", resume_context={"start_tracked": True},
        )
        worker_queue.tick()
        worker_queue.tick()
        first.refresh_from_db()
        self.assertEqual((first.status, first.cli_outcome, first.phase), ("WARNING", "UNTERBROCHEN", ""))
        self.assertEqual(first.steps[-1]["type"], "INTERRUPTED")
        self.assertFalse(WorkerQueueEntry.objects.filter(run=first).exists())
        self.background.assert_called_once()
        self.assertEqual(self.background.call_args.args[1], second.pk)

    def test_renewed_preparation_is_excluded_before_cleanup(self):
        run = self.enqueue("Eins")
        now = timezone.now()
        stale = now - timedelta(seconds=router.RESUME_AFTER_SECONDS + 1)
        runs = AgentExecutionRun.objects.filter(pk=run.pk)
        runs.update(started_at=stale, poll_heartbeat_at=stale, resume_context={"start_tracked": True})
        candidates = router.stale_pending_runs(now)
        self.assertTrue(candidates.exists())
        runs.update(poll_heartbeat_at=now)
        self.assertFalse(candidates.exists())

    def test_busy_retries_reuse_prompt_log_and_started_step(self):
        run = self.enqueue("Eins")
        responses = [{"busy": True}, {"busy": True}, {"state": "SUCCESS", "success": True, "output": "OK"}]
        with patch.object(router.WorkerService, "_post_job", side_effect=responses) as post, \
                patch.object(router.WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(router.WorkerService, "resolve_cli_profile", return_value=(None, "agy", None)):
            for attempt in range(3):
                if attempt:
                    AgentExecutionRun.objects.filter(pk=run.pk).update(
                        poll_heartbeat_at=timezone.now() - timedelta(minutes=2),
                    )
                    worker_queue.tick()
                self.background.assert_called_once()
                call = self.background.call_args
                self.background.reset_mock()
                fn, *args = call.args
                fn(*args, **call.kwargs)
                run.refresh_from_db()
                if attempt == 0:
                    log = PromptLog.objects.get()
                self.assertEqual(PromptLog.objects.get().pk, log.pk)
                self.assertEqual([step["type"] for step in run.steps].count("STARTED"), 1)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(run.status, "SUCCESS", run.summary)
        log.refresh_from_db()
        self.assertEqual(log.response_text, "OK")

    def test_busy_worker_returns_slot_without_sleeping(self):
        run = self.enqueue("Eins")
        fn, *args = self.background.call_args.args
        with patch("apps.ai_assistant.worker_service.WorkerService._post_job", return_value={"busy": True}), \
                patch("apps.ai_assistant.worker_service.time.sleep") as sleep, \
                patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch("apps.ai_assistant.worker_service.WorkerService.resolve_cli_profile", return_value=(None, "agy", None)):
            sleep.side_effect = AssertionError("Ein wartender Lauf darf keinen Thread blockieren.")
            fn(*args, **self.background.call_args.kwargs)
            sleep.assert_not_called()
        run.refresh_from_db()
        self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"), run.summary)
        self.assertEqual(run.queue_entry.state, WorkerQueueEntry.State.WAITING)
        self.background.assert_called_once()
        AgentExecutionRun.objects.filter(pk=run.pk).update(poll_heartbeat_at=timezone.now() - timedelta(minutes=2))
        worker_queue.tick()
        self.assertEqual(self.background.call_count, 2)

    def test_cancelled_waiter_never_starts(self):
        first = self.enqueue("Eins")
        waiting = self.enqueue("Zwei")
        self.assertTrue(router.cancel_run(waiting, "po-test")["cancelled"])
        AgentExecutionRun.objects.filter(pk=first.pk).update(status="SUCCESS")
        worker_queue.tick()
        self.background.assert_called_once()
        self.assertFalse(WorkerQueueEntry.objects.exists())

    def test_only_admin_can_remove_waiter(self):
        self.enqueue("Eins")
        waiting = self.enqueue("Zwei")
        url = f"/api/v1/automation/overview/queue/{waiting.pk}/cancel"
        for role, expected in (("DEVELOPER", 403), ("PRODUCT_OWNER", 403), ("ADMIN", 200)):
            response = self.client.post(url, content_type="application/json", HTTP_X_KIKOKON_ROLE=role,
                                        HTTP_X_KIKOKON_USER="po-test")
            self.assertEqual(response.status_code, expected, response.content)
            self.assertEqual(WorkerQueueEntry.objects.filter(run=waiting).exists(), expected == 403)
        waiting.refresh_from_db()
        self.assertEqual((waiting.status, waiting.cli_outcome), ("FAILED", "ABGEBROCHEN"))
        self.background.assert_called_once()


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class ConcurrentQueueTests(QueueSetup, TransactionTestCase):
    def test_long_preparation_renews_heartbeat(self):
        self.assert_heartbeat_renewed()

    def test_long_start_request_renews_heartbeat(self):
        self.assert_heartbeat_renewed(lambda kwargs: worker_queue.note_start(kwargs["execution_run"], kwargs["job_id"]))

    def assert_heartbeat_renewed(self, before=lambda kwargs: None):
        first = self.enqueue("Eins", auto_wake=True)
        self.enqueue("Zwei")
        call = self.background.call_args
        self.background.reset_mock()
        renewed = Event()
        future = timezone.now() + timedelta(seconds=router.RESUME_AFTER_SECONDS + 1)

        def prepare(**kwargs):
            before(kwargs)
            with patch.object(timezone, "now", return_value=future):
                for _ in range(100):
                    if AgentExecutionRun.objects.get(pk=first.pk).poll_heartbeat_at == future:
                        renewed.set()
                        break
                    renewed.wait(0.01)
                worker_queue.tick()
                self.background.assert_not_called()
            return {"success": True, "output": "OK"}

        with patch.object(router, "HEARTBEAT_SECONDS", 0.05), \
                patch.object(router.WorkerService, "execute_cli", side_effect=prepare):
            fn, *args = call.args
            fn(*args, **call.kwargs)
        self.assertTrue(renewed.is_set())
        first.refresh_from_db()
        self.assertEqual(first.status, "SUCCESS", first.summary)

    def test_two_dispatchers_share_one_slot(self):
        first = self.enqueue("Eins")
        second = self.enqueue("Zwei")
        third = self.enqueue("Drei")
        AgentExecutionRun.objects.filter(pk=first.pk).update(status="SUCCESS")
        self.background.reset_mock()
        barrier = Barrier(2)

        def dispatch():
            try:
                barrier.wait(timeout=5)
                worker_queue.dispatch()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(dispatch) for _ in range(2)]
            for future in futures:
                future.result(timeout=10)
        self.background.assert_called_once()
        self.assertEqual(self.background.call_args.args[1], second.pk)
        self.assertEqual(WorkerQueueEntry.objects.get(run=third).state, WorkerQueueEntry.State.WAITING)
