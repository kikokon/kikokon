from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.projects.models import Project, ProjectThread
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

from . import automation_overview, concept_service, router, worker_queue, worker_selection
from .models import AgentExecutionRun, PromptLog, Worker, WorkerQueueEntry
from .worker_service import WorkerService


@override_settings(WORKER_ALLOWED_URLS=["https://example.org", "https://other.example.org"])
class WorkerSelectionTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(router, "close_old_connections"))
        self.background = self.enterContext(patch.object(router, "run_in_background"))
        self.second = Worker.objects.create(
            name="A", position=2, address="https://other.example.org", reachable=True, capabilities=["jobs"],
        )
        self.first = Worker.objects.create(
            name="B", position=1, address="https://example.org", reachable=True, capabilities=["jobs"],
        )
        self.project = Project.objects.create(name="Projekt")

    def enqueue(self, **options):
        params = dict(
            task=None, cli="agy", prompt="Prüfen", timeout_sec=90, auto_wake=False,
            use_repo_context=False, use_isolated_worktree=False, cwd=None, repo_override=None, actor="po-test",
        )
        run = router.start_background_cli_run(**(params | options))
        run.refresh_from_db()
        return run

    @override_settings(WOL_ENABLED=True, WORKER_MAC="")
    def test_sleeping_worker_is_dispatched_after_status_probe_only_with_wake_path(self):
        self.second.delete()
        Worker.objects.filter(pk=self.first.pk).update(reachable=False)
        run = self.enqueue(auto_wake=True)
        awake = {"is_awake": True, "capabilities": ["jobs"]}
        with patch.object(WorkerService, "_request", return_value=(503, {})) as request, \
                patch.object(WorkerService, "wake", return_value={"status": awake}) as wake:
            worker_queue.tick()
            self.assertEqual(run.queue_entry.state, WorkerQueueEntry.State.WAITING)
            self.background.assert_not_called()
            Worker.objects.filter(pk=self.first.pk).update(wol_mac="00:00:5e:00:53:01")
            worker_queue.tick()
            wake.assert_not_called()
            self.background.assert_called_once()
            request.side_effect = [(503, {}), (202, {"state": "DONE", "success": True, "output": "OK"})]
            fn, *args = self.background.call_args.args
            fn(*args, **self.background.call_args.kwargs)
            wake.assert_called_once()
        run.refresh_from_db()
        self.assertEqual(run.worker_id, self.first.pk)
        self.assertEqual(run.status, "SUCCESS", run.summary)

    @override_settings(WOL_ENABLED=True)
    def test_reachable_worker_precedes_sleeping_worker_and_blocks_wake_when_full(self):
        Worker.objects.filter(pk=self.first.pk).update(reachable=False, wol_mac="00:00:5e:00:53:01")
        self.assertEqual(self.enqueue(auto_wake=True).worker_id, self.second.pk)
        self.assertEqual(self.enqueue(auto_wake=True).queue_entry.state, WorkerQueueEntry.State.WAITING)
        self.background.assert_called_once()

    @override_settings(WOL_ENABLED=True)
    def test_first_wakeable_worker_when_both_sleep(self):
        Worker.objects.update(reachable=False, wol_mac="00:00:5e:00:53:01")
        self.assertEqual(self.enqueue(auto_wake=True).worker_id, self.first.pk)
        with override_settings(WOL_ENABLED=False):
            self.assertEqual(self.enqueue(auto_wake=True).queue_entry.state, WorkerQueueEntry.State.WAITING)

    @override_settings(WOL_ENABLED=True, WORKER_HOST="example.org", WORKER_PORT=8123, WORKER_MAC="00:00:5e:00:53:01")
    def test_imported_single_worker_uses_legacy_wake_path(self):
        self.second.delete()
        Worker.objects.update(reachable=False, address="http://example.org:8123")
        self.first.refresh_from_db()
        self.assertEqual(self.enqueue(auto_wake=True).worker_id, self.first.pk)
        self.assertEqual(WorkerService(self.first).mac, "00:00:5e:00:53:01")

    def test_restart_and_busy_preserve_only_original_worktree_binding(self):
        task = Task.objects.create(title="Aufgabe", project=self.project)
        AgentExecutionRun.objects.create(task=task, worker=self.second, worktree_path="arbeitsbaum")
        bound = self.enqueue(task=task, use_isolated_worktree=True)
        Worker.objects.filter(pk=self.first.pk).update(reachable=False)
        self.second.max_parallel = 2
        self.second.save(update_fields=["max_parallel"])
        free = self.enqueue()
        self.assertEqual((bound.worker_id, free.worker_id), (self.second.pk, self.second.pk))
        Worker.objects.filter(pk=self.first.pk).update(reachable=True)
        AgentExecutionRun.objects.filter(pk__in=[bound.pk, free.pk]).update(
            poll_heartbeat_at=timezone.now() - timedelta(seconds=router.RESUME_AFTER_SECONDS + 1),
        )
        worker_queue.dispatch()
        bound.refresh_from_db()
        free.refresh_from_db()
        self.assertEqual((bound.worker_id, free.worker_id), (self.second.pk, self.first.pk))
        worker_queue.defer_busy(bound.pk)
        worker_queue.defer_busy(free.pk)
        self.assertEqual(bound.queue_entry.worker_id, self.second.pk)
        self.assertIsNone(free.queue_entry.worker_id)

    def test_first_free_worker_in_position_order(self):
        self.first.max_parallel = 2
        self.first.save(update_fields=["max_parallel"])
        for expected in (self.first, self.first, self.second):
            run = self.enqueue()
            self.assertEqual(run.worker_id, expected.pk)
            self.assertEqual(run.queue_entry.worker_id, expected.pk)

    def test_project_restricts_candidates_only_when_assigned(self):
        task = Task.objects.create(title="Aufgabe", project=self.project)
        self.second.projects.add(self.project)
        self.assertEqual(self.enqueue(task=task).worker_id, self.second.pk)
        self.second.projects.remove(self.project)
        self.assertEqual(self.enqueue(task=task).worker_id, self.first.pk)

    def test_concept_run_uses_project_without_task(self):
        self.second.projects.add(self.project)
        other_log = PromptLog.objects.create(model_name="test", user_prompt="Andere Anfrage")
        thread = ProjectThread.objects.create(
            project=self.project, title="Konzept", thread_kind="CONCEPT", ai_provider="worker-agy",
        )
        with patch.object(WorkerService, "execute_cli", autospec=True,
                          return_value={"success": True, "output": "Antwort"}) as execute:
            result = concept_service.call_model(thread, "System", "Frage")
        self.assertEqual(result["text"], "Antwort")
        self.assertEqual(execute.call_args.args[0].worker_id, self.second.pk)
        self.assertIsNone(execute.call_args.kwargs["task"])
        other_log.refresh_from_db()
        self.assertIsNone(other_log.thread_id)

    def test_concept_retries_after_conflict_and_releases_slot(self):
        thread = ProjectThread.objects.create(
            project=self.project, title="Konzept", thread_kind="CONCEPT", ai_provider="worker-agy",
        )
        replies = [(409, {"code": "WORKER_BUSY"}), (202, {"state": "DONE", "success": True, "output": "Antwort"})]
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "_request", autospec=True, side_effect=replies) as request, \
                patch("apps.ai_assistant.worker_service.time.sleep", side_effect=AssertionError):
            result = concept_service.call_model(thread, "System", "Frage")
        self.assertEqual(result["text"], "Antwort")
        self.assertEqual([call.args[0].worker_id for call in request.call_args_list], [self.first.pk, self.second.pk])
        self.assertFalse(WorkerQueueEntry.objects.exists())
        self.assertEqual(PromptLog.objects.get().thread_id, thread.pk)

    def test_queued_conflict_without_busy_code_uses_next_worker(self):
        run = self.enqueue()
        fn, *args = self.background.call_args.args
        kwargs = self.background.call_args.kwargs
        self.background.reset_mock()
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "_request", return_value=(409, {"error": "Konflikt"})):
            fn(*args, **kwargs)
        run.refresh_from_db()
        self.assertEqual((run.status, run.worker_id), ("PENDING", self.second.pk))
        self.background.assert_called_once()

    def test_busy_without_alternative_waits_until_new_status(self):
        self.first.projects.add(self.project)
        run = self.enqueue(project_id=self.project.pk)
        fn, *args = self.background.call_args.args
        kwargs = self.background.call_args.kwargs
        self.background.reset_mock()
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "_request", return_value=(409, {"code": "WORKER_BUSY"})):
            fn(*args, **kwargs)
        run.refresh_from_db()
        self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"))
        self.assertEqual(run.queue_entry.state, WorkerQueueEntry.State.WAITING)
        self.background.assert_not_called()
        WorkerService(self.first)._record_status({"capabilities": ["jobs"]})
        worker_queue.dispatch()
        self.background.assert_called_once()

    def test_new_worker_without_status_does_not_preempt_reachable_worker(self):
        Worker.objects.filter(pk=self.first.pk).update(reachable=None)
        self.assertEqual(self.enqueue().worker_id, self.second.pk)

    def test_watchdog_refreshes_busy_worker_before_retry(self):
        Worker.objects.filter(pk=self.first.pk).update(busy_until_next_status=True)
        self.first.projects.add(self.project)
        run = self.enqueue(project_id=self.project.pk)
        self.background.assert_not_called()
        with patch.object(WorkerService, "_request", return_value=(200, {"capabilities": ["jobs"]})):
            worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(run.worker_id, self.first.pk)
        self.background.assert_called_once()

    def configure_opencode(self):
        settings = SystemSettings.get_solo()
        settings.ai_worker_profiles = [
            {"id": "test", "kind": "CLI", "enabled": True, "adapter": "opencode"},
        ]
        settings.save(update_fields=["ai_worker_profiles"])

    def test_check_with_profile_requires_both_adapter_and_read_only(self):
        self.configure_opencode()
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["jobs", "opencode"])
        Worker.objects.filter(pk=self.second.pk).update(capabilities=["jobs", "opencode", "read_only", "check_checkout"])
        task = Task.objects.create(title="Prüfung", project=self.project, task_kind="PRUEFUNG")
        run = self.enqueue(cli="test", task=task)
        self.assertEqual(run.queue_entry.required_capability, "opencode")
        self.assertEqual(run.worker_id, self.second.pk)

    def test_existing_worktree_stays_on_its_worker(self):
        task = Task.objects.create(title="Aufgabe", project=self.project)
        AgentExecutionRun.objects.create(task=task, worker=self.second, worktree_path="arbeitsbaum")
        run = self.enqueue(task=task, use_isolated_worktree=True)
        self.assertEqual(run.worker_id, self.second.pk)
        Worker.objects.filter(pk=self.second.pk).update(reachable=False)
        waiting = self.enqueue(task=task, use_isolated_worktree=True)
        self.assertEqual(waiting.queue_entry.state, WorkerQueueEntry.State.WAITING)

    def test_skips_workers_without_capability_or_reachability_or_marked_busy(self):
        self.second.capabilities = ["jobs", "opencode"]
        self.second.save(update_fields=["capabilities"])
        run = self.enqueue(cli="opencode")
        self.assertEqual(run.queue_entry.required_capability, "opencode")
        self.assertEqual(run.worker_id, self.second.pk)
        for fields in ({"reachable": False}, {"reachable": True, "busy_until_next_status": True}):
            with self.subTest(fields=fields):
                Worker.objects.filter(pk=self.first.pk).update(**fields)
                self.second.max_parallel += 1
                self.second.save(update_fields=["max_parallel"])
                self.assertEqual(self.enqueue().worker_id, self.second.pk)

    def test_no_match_stays_visible_until_a_worker_qualifies(self):
        self.second.projects.add(self.project)
        Worker.objects.filter(pk=self.second.pk).update(reachable=False)
        run = self.enqueue(project_id=self.project.pk)
        self.background.assert_not_called()
        self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"))
        self.assertEqual(run.queue_entry.state, WorkerQueueEntry.State.WAITING)
        self.assertIsNone(run.worker_id)
        self.assertEqual(run.steps[0]["title"], "In Warteschlange")
        self.assertIn("Warteschlange", run.summary)
        waiting = automation_overview.queue_view()["waiting"]
        self.assertEqual([item["id"] for item in waiting], [run.pk])
        self.assertEqual(waiting[0]["project_id"], self.project.pk)
        Worker.objects.filter(pk=self.second.pk).update(reachable=True)
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.worker_id, self.second.pk)

    def test_check_without_worktree_requires_read_only(self):
        task = Task.objects.create(title="Prüfung", project=self.project, task_kind="PRUEFUNG")
        Worker.objects.filter(pk=self.second.pk).update(capabilities=["jobs", "read_only", "check_checkout"])
        self.assertEqual(self.enqueue(task=task).worker_id, self.second.pk)

    def test_check_never_goes_to_a_worker_that_would_read_an_old_state(self):
        """Ohne check_checkout läse die Prüfaufgabe den Stand vom ersten Klonen."""
        task = Task.objects.create(title="Prüfung", project=self.project, task_kind="PRUEFUNG")
        Worker.objects.update(capabilities=["jobs", "read_only"], status_checked_at=timezone.now())
        run = self.enqueue(task=task)
        self.background.assert_not_called()
        self.assertEqual(run.queue_entry.state, WorkerQueueEntry.State.WAITING)
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertIn("check_checkout", run.summary)
        with self.assertRaisesRegex(worker_selection.NoSuitableWorker, "check_checkout"):
            worker_queue.worker_for_new_run(self.project, start=True, ai=True, cli="claude", task=task)
        Worker.objects.filter(pk=self.second.pk).update(capabilities=["jobs", "read_only", "check_checkout"])
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.worker_id, self.second.pk)

    def test_409_retries_on_next_worker_without_error_or_duplicate_log(self):
        run = self.enqueue()
        replies = [(409, {"code": "WORKER_BUSY"}), (202, {"state": "DONE", "success": True, "output": "OK"})]
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(WorkerService, "_request", autospec=True, side_effect=replies) as request:
            for expected in (self.first, self.second):
                self.background.assert_called_once()
                fn, *args = self.background.call_args.args
                kwargs = self.background.call_args.kwargs
                self.background.reset_mock()
                fn(*args, **kwargs)
                self.assertEqual(request.call_args.args[0].worker_id, expected.pk)
        run.refresh_from_db()
        self.assertEqual((run.status, run.worker_id), ("SUCCESS", self.second.pk))
        self.assertEqual(PromptLog.objects.count(), 1)
        self.assertFalse(any(step["type"] == "ERROR" for step in run.steps))
        self.assertFalse(WorkerQueueEntry.objects.filter(run=run).exists())
        self.assertTrue(Worker.objects.get(pk=self.first.pk).busy_until_next_status)

    def test_running_jobs_count_against_local_limit(self):
        AgentExecutionRun.objects.create(status="PENDING", worker=self.first, worker_job_id="job-test")
        self.assertEqual(self.enqueue().worker_id, self.second.pk)

    def test_worker_reported_limit_does_not_override_local_capacity(self):
        WorkerService(self.first)._record_status({"capabilities": ["jobs"], "max_parallel": 8})
        self.assertEqual(self.enqueue().worker_id, self.first.pk)
        self.assertEqual(self.enqueue().worker_id, self.second.pk)

    def test_lost_capability_before_job_start_returns_run_to_selection(self):
        self.configure_opencode()
        Worker.objects.update(capabilities=["jobs", "opencode"])
        run = self.enqueue(cli="test")
        fn, *args = self.background.call_args.args
        kwargs = self.background.call_args.kwargs
        self.background.reset_mock()
        with patch.object(WorkerService, "_request", return_value=(200, {"capabilities": ["jobs"]})) as request:
            fn(*args, **kwargs)
        request.assert_called_once()
        run.refresh_from_db()
        self.assertEqual((run.status, run.worker_id), ("PENDING", self.second.pk))
        self.background.assert_called_once()

    def test_watchdog_rechecks_worker_missing_required_capability(self):
        run = self.enqueue(cli="opencode")
        self.background.assert_not_called()
        with patch.object(WorkerService, "_request", return_value=(200, {"capabilities": ["jobs", "opencode"]})):
            worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(run.worker_id, self.first.pk)
