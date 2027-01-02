from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.projects.models import Project, ProjectThread
from apps.tasks import auto_start, overlap
from apps.tasks.models import Task
from . import router, verify_runs, worker_queue
from .models import AgentExecutionRun, Worker, WorkerQueueEntry
from .sandbox_service import TaskWorktreeService, worker_for_worktree
from .worker_service import WorkerService


@override_settings(WORKER_ALLOWED_URLS=["https://example.org", "https://other.example.org"], FORGEJO_BASE_URL="https://example.org")
class TaskWorkerTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(router, "close_old_connections"))
        self.background = self.enterContext(patch.object(router, "run_in_background"))
        self.first = Worker.objects.create(name="A", address="https://example.org", reachable=False)
        self.second = Worker.objects.create(
            name="B", address="https://other.example.org", position=1, reachable=True,
            capabilities=["jobs", "verify"], repo_root="/data",
        )
        self.project = Project.objects.create(
            name="P", repo_path="/data/repo", git_url="https://example.org/team/repo.git", verify_commands="check",
        )
        self.task = Task.objects.create(title="T", project=self.project, status="IN_PROGRESS")
        self.status = {"is_awake": True, "capabilities": ["jobs", "verify"]}
        self.enterContext(patch.object(WorkerService, "get_status", return_value=self.status))
        self.enterContext(patch.object(router, "_ensure_task_ready_for_ai_implementation"))

    def enqueue(self, **options):
        params = dict(
            task=self.task, cli="agy", prompt="Aufgabe", timeout_sec=90, auto_wake=False,
            use_repo_context=False, use_isolated_worktree=False, cwd=None, repo_override=None, actor="po-test",
        )
        return router.start_background_cli_run(**(params | options))

    def implement(self, *, queue_followup=False):
        run = self.enqueue()
        self.assertEqual(run.worker_id, self.second.pk)
        call = self.background.call_args
        if queue_followup:
            waiting = self.enqueue()
            self.assertEqual(waiting.queue_entry.state, WorkerQueueEntry.State.WAITING)
            Worker.objects.filter(pk=self.first.pk).update(reachable=True)
        fn, *args = call.args
        with patch.object(WorkerService, "_post_job", return_value={"state": "DONE", "success": True, "output": "OK"}):
            fn(*args, **call.kwargs)
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS", run.summary)
        Worker.objects.filter(pk=self.first.pk).update(reachable=True)
        self.background.reset_mock()
        if queue_followup:
            waiting.refresh_from_db()
            self.assertEqual(waiting.worker_id, self.second.pk)

    def test_waiting_step_inherits_first_start(self):
        self.implement(queue_followup=True)

    def test_auto_analysis_and_publish_use_bound_worker(self):
        self.implement()
        Worker.objects.update(capabilities=["jobs", "verify", "read_only"])  # Eine Analyse liest nur.
        with patch.object(auto_start, "auto_start_enabled", return_value=True), \
                patch.object(overlap, "overlap_state", return_value={
                    "enabled": True, "needs_analysis": True, "surface": {"status": "MISSING"},
                }), patch.object(overlap, "resolve_analysis_profile", return_value={"id": "agy"}):
            self.assertTrue(auto_start.defer_start(self.task))
        analysis = AgentExecutionRun.objects.get(status="PENDING")
        self.assertEqual(analysis.worker_id, self.second.pk)
        AgentExecutionRun.objects.filter(pk=analysis.pk).update(status="SUCCESS")
        with patch.object(WorkerService, "post_json", autospec=True, return_value=(200, {
            "success": True, "pushed": True,
        })) as post:
            self.assertTrue(TaskWorktreeService().publish_branch(self.task)["pushed"])
        self.assertEqual(post.call_args.args[0].worker_id, self.second.pk)

    def test_start_rechecks_binding_after_parallel_assignment(self):
        first = self.enqueue()
        Worker.objects.filter(pk=self.first.pk).update(reachable=True)
        followup = self.enqueue()
        call = self.background.call_args
        self.assertEqual(followup.worker_id, self.first.pk)
        worker_queue.bind_task(self.task, self.second, run=first)
        fn, *args = call.args
        with patch.object(WorkerService, "execute_cli") as execute:
            fn(*args, **call.kwargs)
        execute.assert_not_called()
        followup.refresh_from_db()
        self.assertEqual(followup.queue_entry.state, WorkerQueueEntry.State.WAITING)
        self.assertEqual(followup.queue_entry.worker_id, self.second.pk)

    def test_followup_and_verify_use_implementation_worker(self):
        self.implement()
        followup = self.enqueue(use_isolated_worktree=True)
        self.assertEqual(followup.worker_id, self.second.pk)
        AgentExecutionRun.objects.filter(pk=followup.pk).update(status="SUCCESS")
        with patch.object(TaskWorktreeService, "get_worktree_status", return_value={
            "supported": True, "exists": True, "worktree_path": "/data/repo/work",
        }), patch.object(verify_runs, "run_in_background"), \
                patch.object(WorkerService, "start_job", autospec=True, return_value={"state": "DONE"}) as start:
            run = verify_runs.start(self.task, "a" * 40)
            verify_runs._execute(run.pk)
        self.assertEqual(start.call_args.args[0].worker_id, self.second.pk)

    def test_verify_waits_for_bound_worker(self):
        self.implement()
        occupied = self.enqueue()
        with patch.object(TaskWorktreeService, "get_worktree_status", return_value={
            "supported": True, "exists": True, "worktree_path": "/data/repo/work",
        }), patch.object(verify_runs, "run_in_background") as background:
            run = verify_runs.start(self.task, "a" * 40)
            background.assert_not_called()
            AgentExecutionRun.objects.filter(pk=occupied.pk).update(status="SUCCESS")
            worker_queue.finish(occupied.pk)
            background.assert_called_once_with(verify_runs._execute, run.pk)

    def test_full_worker_keeps_task_waiting(self):
        self.implement()
        occupied = self.enqueue()
        waiting = self.enqueue()
        entry = waiting.queue_entry
        self.assertEqual((entry.state, entry.worker_id), (WorkerQueueEntry.State.WAITING, self.second.pk))
        self.background.assert_called_once()
        AgentExecutionRun.objects.filter(pk=occupied.pk).update(status="SUCCESS")
        worker_queue.finish(occupied.pk)
        waiting.refresh_from_db()
        self.assertEqual(waiting.worker_id, self.second.pk)

    def test_cancel_uses_run_worker(self):
        run = AgentExecutionRun.objects.create(task=self.task, status="PENDING", worker=self.second, worker_job_id="job-test")
        with patch.object(WorkerService, "cancel_job", autospec=True, return_value={"outcome": "CANCELLED"}) as cancel:
            router.cancel_run(run, "po-test")
        cancel.assert_called_once()
        self.assertEqual(cancel.call_args.args[1], "job-test")
        self.assertEqual(cancel.call_args.args[0].worker_id, self.second.pk)

    def test_concept_does_not_bind_task(self):
        thread = ProjectThread.objects.create(project=self.project, title="Konzept", thread_kind="CONCEPT")
        with patch.object(WorkerService, "_post_job", return_value={"state": "DONE", "success": True, "output": "OK"}):
            result = worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        self.assertTrue(result["success"])
        self.assertIsNone(worker_for_worktree(self.task))
        self.assertIsNone(AgentExecutionRun.objects.get().task_id)

    def test_missing_repository_does_not_bind_task(self):
        run = self.enqueue(use_repo_context=True, use_isolated_worktree=True, repo_override=self.project.repo_path)
        call = self.background.call_args
        fn, *args = call.args
        with patch.object(TaskWorktreeService, "prepare_worktree", return_value={
            "supported": True, "worktree_path": "/data/repo/work",
        }), patch.object(WorkerService, "_post_job", return_value={"error": "Dort liegt kein Git-Repository, und git_url fehlt."}) as post:
            fn(*args, **call.kwargs)
        post.assert_called_once()
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")
        self.assertIsNone(worker_for_worktree(self.task))
