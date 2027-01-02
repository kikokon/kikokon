from datetime import timedelta
from importlib import import_module
from secrets import token_urlsafe
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.collaboration.models import Comment
from apps.projects.models import Project
from apps.projects.models_applications import Application
from apps.tasks.models import Task
from apps.tasks.services_forgejo import ForgejoSyncError
from config.test_client import ApiReader
from . import automation, router, verify_runs, worker_queue
from .models import AutomationRun, VerifyRun, Worker, WorkerQueueEntry
from .sandbox_service import TaskWorktreeService, worker_for_worktree
from .worker_service import WorkerService


HEAD = "a" * 40
MAC = "00:00:5e:00:53:01"


@override_settings(WORKER_ALLOWED_URLS=["https://example.org", "https://other.example.org"],
                   FORGEJO_BASE_URL="https://example.org", WOL_ENABLED=True, WORKER_MAC="")
class WorkerFallbackTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.background = self.enterContext(patch.object(router, "run_in_background"))
        self.enterContext(patch.object(router, "close_old_connections"))
        self.enterContext(patch.object(router, "_ensure_task_ready_for_ai_implementation"))
        self.old = Worker.objects.create(name="A", address="https://example.org", reachable=False)
        self.other = Worker.objects.create(
            name="B", address="https://other.example.org", reachable=True, repo_root="/data",
            capabilities=["jobs", "read_only"],
        )
        self.project = Project.objects.create(
            name="P", repo_path="/data/repo", git_url="https://example.org/team/repo.git",
        )
        self.task = Task.objects.create(title="T", project=self.project, status="IN_PROGRESS")
        self.request = self.enterContext(patch.object(WorkerService, "_request", return_value=(503, {})))
        self.wake = self.enterContext(patch.object(WorkerService, "wake", autospec=True))

    def enqueue(self, task=None, **options):
        return router.start_background_cli_run(
            task=task, cli="agy", prompt="Aufgabe", timeout_sec=90, auto_wake=True,
            use_repo_context=True, use_isolated_worktree=bool(task and task.task_kind != "PRUEFUNG"),
            cwd=None, repo_override=self.project.repo_path, actor="po-test", **options,
        )

    def execute(self):
        call = self.background.call_args
        self.background.reset_mock()
        fn, *args = call.args
        fn(*args, **call.kwargs)

    def test_bound_waits_without_wake_even_after_timeout_new_task_uses_other(self):
        worker_queue.bind_task(self.task, self.old)
        run = self.enqueue(self.task)
        WorkerQueueEntry.objects.filter(run=run).update(arrived_at=timezone.now() - timedelta(days=1))
        worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"))
        self.assertEqual(run.queue_entry.worker_id, self.old.pk)
        self.background.assert_not_called()
        self.wake.assert_not_called()
        other_task = Task.objects.create(project=self.project, title="Neu")
        self.assertEqual(self.enqueue(other_task).worker_id, self.other.pk)

    def test_bound_worker_wakes_with_own_configuration_and_waits_if_unreachable(self):
        worker_queue.bind_task(self.task, self.old)
        Worker.objects.filter(pk=self.old.pk).update(wol_mac=MAC)
        self.wake.return_value = {"is_awake": False}
        run = self.enqueue(self.task)
        self.execute()
        self.wake.assert_called_once()
        client = self.wake.call_args.args[0]
        self.assertEqual((client.worker_id, client.mac, client.base_url), (self.old.pk, MAC, self.old.address))
        run.refresh_from_db()
        self.assertEqual((run.phase, run.queue_entry.worker_id), ("WARTET", self.old.pk))
        self.background.assert_not_called()

    def test_worker_lost_during_preparation_keeps_binding(self):
        Worker.objects.filter(pk=self.old.pk).update(reachable=True)
        worker_queue.bind_task(self.task, self.old)
        run = self.enqueue(self.task)
        self.request.return_value = (200, {"capabilities": ["jobs"]})
        def lost(*args, **kwargs):
            Worker.objects.filter(pk=self.old.pk).update(reachable=False)
            return {"supported": False, "message": "Worker nicht erreichbar."}

        with patch.object(TaskWorktreeService, "prepare_worktree", side_effect=lost):
            self.execute()
        run.refresh_from_db()
        self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"))
        self.assertEqual(run.queue_entry.worker_id, self.old.pk)
        self.background.assert_not_called()

    def test_preparation_failure_allows_first_wake(self):
        worker_queue.bind_task(self.task, self.old)
        Worker.objects.filter(pk=self.old.pk).update(reachable=True, wol_mac=MAC)
        run = self.enqueue(self.task)
        self.request.return_value = (200, {"capabilities": ["jobs"]})

        def lose_worker(*args, **kwargs):
            Worker.objects.filter(pk=self.old.pk).update(reachable=False)
            return {"supported": False}

        with patch.object(TaskWorktreeService, "prepare_worktree", side_effect=lose_worker):
            self.execute()
        run.refresh_from_db()
        self.assertFalse(run.resume_context.get("wake_attempted"))
        self.request.return_value = (503, {})
        self.wake.return_value = {"is_awake": False}
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(seconds=10)):
            worker_queue.tick()
        self.background.assert_called_once()
        self.execute()
        self.wake.assert_called_once()

    def test_failed_wake_before_the_worktree_is_recorded_for_an_unbound_run(self):
        self.other.delete()
        Worker.objects.filter(pk=self.old.pk).update(
            wol_mac=MAC, capabilities=["jobs"], repo_root="/data", status_checked_at=timezone.now(),
        )
        self.wake.return_value = {"is_awake": False}
        run = self.enqueue(self.task)
        self.execute()
        run.refresh_from_db()
        self.assertEqual((run.status, run.phase, run.worker_id), ("PENDING", "WARTET", self.old.pk))
        self.assertFalse(run.queue_entry.worker_bound)
        self.assertTrue(run.resume_context.get("wake_attempted"))
        worker_queue.tick()
        self.background.assert_not_called()
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(minutes=2)):
            worker_queue.tick()
        self.background.assert_called_once()

    def test_failed_wake_retries_with_delay(self):
        worker_queue.bind_task(self.task, self.old)
        Worker.objects.filter(pk=self.old.pk).update(wol_mac=MAC)
        self.wake.return_value = {"is_awake": False}
        run = self.enqueue(self.task)
        self.execute()
        run.refresh_from_db()
        self.assertTrue(run.resume_context["wake_attempted"])
        worker_queue.tick()
        self.background.assert_not_called()
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(minutes=2)):
            worker_queue.tick()
            self.background.assert_called_once()
            self.execute()
        self.assertEqual(self.wake.call_count, 2)
        self.background.assert_not_called()

    def test_sync_after_failed_wake_runs_git_once_without_cli(self):
        worker_queue.bind_task(self.task, self.old)
        Worker.objects.filter(pk=self.old.pk).update(wol_mac=MAC)
        self.wake.return_value = {"is_awake": False}
        run, _ = router.start_sync_run(self.task, self.project.repo_path, "main")
        with patch.object(TaskWorktreeService, "sync_branch", return_value={"success": True, "head_sha": HEAD}) as sync, \
                patch.object(TaskWorktreeService, "prepare_worktree", return_value={
                    "supported": True, "worktree_path": "/data/repo/work",
                }), patch.object(WorkerService, "execute_cli") as cli:
            self.execute()
            self.wake.assert_called_once()
            sync.assert_not_called()
            self.request.return_value = (200, {"capabilities": ["jobs", "sync"]})
            with patch.object(timezone, "now", return_value=timezone.now() + timedelta(minutes=2)):
                worker_queue.tick()
            self.execute()
            sync.assert_called_once_with(self.task, self.project.repo_path, "main")
            cli.assert_not_called()
        run.refresh_from_db()
        self.assertEqual((run.status, run.model_name), ("SUCCESS", "Git"))

    def test_restart_after_first_prepared_worktree_before_job(self):
        Worker.objects.filter(pk=self.old.pk).update(reachable=True)
        run = self.enqueue(self.task)
        with patch.object(TaskWorktreeService, "prepare_worktree", return_value={
            "supported": True, "worktree_path": "/data/repo/work",
        }):
            self.execute()
        run.refresh_from_db()
        self.assertTrue(run.queue_entry.worker_bound)
        waiting = self.client.get("/api/v1/automation/overview", role="PRODUCT_OWNER").json()["queue"]["waiting"]
        self.assertTrue(waiting[0]["can_restart"])
        with patch("apps.tasks.services_forgejo.get_branch_head", return_value=HEAD):
            response = self.post(f"/api/v1/ai/runs/{run.pk}/restart-on-worker")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(worker_for_worktree(self.task), self.other)
        self.background.assert_called_once()

    def test_restart_on_another_worker_stays_reading(self):
        Worker.objects.update(capabilities=["jobs", "read_only"])
        worker_queue.bind_task(self.task, self.old)
        run = self.enqueue(self.task, read_only=True)
        with patch("apps.tasks.services_forgejo.get_branch_head", return_value=HEAD):
            response = self.post(f"/api/v1/ai/runs/{run.pk}/restart-on-worker")
        self.assertEqual(response.status_code, 200, response.content)
        run.refresh_from_db()
        self.assertIs(run.resume_context["read_only"], True)

    def test_loss_before_job_without_wake_allows_later_wake(self):
        worker_queue.bind_task(self.task, self.old)
        Worker.objects.filter(pk=self.old.pk).update(reachable=True, wol_mac=MAC)
        run = self.enqueue(self.task)
        self.request.side_effect = [(200, {"capabilities": ["jobs"]}), (503, {})]
        with patch.object(TaskWorktreeService, "prepare_worktree", return_value={
            "supported": True, "worktree_path": "/data/repo/work",
        }):
            self.execute()
        self.wake.assert_not_called()
        run.refresh_from_db()
        self.assertFalse(run.resume_context.get("wake_attempted"))
        self.request.side_effect = None
        self.wake.return_value = {"is_awake": False}
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(seconds=10)):
            worker_queue.tick()
        self.background.assert_called_once()
        self.execute()
        self.wake.assert_called_once()

    def test_legacy_failed_status_does_not_count_as_capability_report(self):
        self.other.delete()
        Worker.objects.filter(pk=self.old.pk).update(wol_mac=MAC, status_checked_at=timezone.now())
        migration = import_module("apps.ai_assistant.migrations.0036_worker_fallback")
        migration.reset_ambiguous_status(apps, SimpleNamespace(connection=connection))
        self.old.refresh_from_db()
        self.assertIsNone(self.old.status_checked_at)
        self.task.task_kind = "PRUEFUNG"
        self.task.save(update_fields=["task_kind"])
        run = self.enqueue(self.task)
        self.background.assert_called_once()
        self.wake.return_value = {"is_awake": True}
        self.request.side_effect = [(503, {}), (200, {"capabilities": []})]
        self.execute()
        self.wake.assert_called_once()
        run.refresh_from_db()
        self.old.refresh_from_db()
        self.assertIsNotNone(self.old.status_checked_at)
        self.assertIn("read_only", run.summary)
        self.assertEqual(run.phase, "WARTET")
        self.request.side_effect = None
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(minutes=2)):
            worker_queue.tick()
        self.background.assert_not_called()

    def test_stale_reachability_queues_verify_for_wake(self):
        worker_queue.bind_task(self.task, self.old)
        self.project.verify_commands = "check"
        self.project.save(update_fields=["verify_commands"])
        self.wake.return_value = {"is_awake": False}
        with patch.object(verify_runs, "run_in_background") as background:
            for reachable in (True, None):
                with self.subTest(reachable=reachable):
                    Worker.objects.filter(pk=self.old.pk).update(reachable=reachable, wol_mac=MAC)
                    run = verify_runs.start(self.task, HEAD)
                    background.assert_called_once()
                    background.reset_mock()
                    verify_runs._execute(run.pk)
                    self.wake.assert_called_once()
                    self.wake.reset_mock()
                    run.execution_run.refresh_from_db()
                    self.assertEqual(run.execution_run.phase, "WARTET")
                    router.cancel_run(run.execution_run, "po-test")
                    run.refresh_from_db()
                    verify_runs.reconcile(run)

    def test_cancel_waiting_verify_records_comment_without_context(self):
        worker_queue.bind_task(self.task, self.old)
        self.project.verify_commands = "check"
        self.project.save(update_fields=["verify_commands"])
        run = verify_runs.start(self.task, HEAD)
        router.cancel_run(run.execution_run, "po-test")
        run.refresh_from_db()
        verify_runs.reconcile(run)
        self.assertTrue(Comment.objects.filter(task=self.task, content__contains="Prüflauf").exists())

    def test_cancel_previously_queued_verify_with_partial_context(self):
        worker_queue.bind_task(self.task, self.old)
        self.project.verify_commands = "check"
        self.project.save(update_fields=["verify_commands"])
        run = verify_runs.start(self.task, HEAD)
        run.verification_context = {"commands": []}
        run.save(update_fields=["verification_context"])
        router.cancel_run(run.execution_run, "po-test")
        run.refresh_from_db()
        verify_runs.reconcile(run)
        self.assertTrue(Comment.objects.filter(task=self.task, content__contains="abgebrochen").exists())

    def test_application_commit_mismatch_stops_automation_after_one_verify_run(self):
        self.task.application = Application.objects.create(name="App", repo_path="/data/app")
        self.task.save(update_fields=["application"])
        worker_queue.bind_task(self.task, self.old)
        Worker.objects.filter(pk=self.old.pk).update(reachable=True)
        self.request.return_value = (200, {"capabilities": ["jobs", "verify"]})
        worktree = {
            "supported": True, "exists": True, "worktree_path": "/data/app/work",
            "build_profile": "jakarta-angular", "head_sha": "b" * 40,
        }
        auto = AutomationRun.objects.create(task=self.task, profile_id="claude", state="ACTIVE")
        with patch.object(TaskWorktreeService, "get_worktree_status", return_value=worktree), \
                patch.object(verify_runs, "is_required", return_value=True), \
                patch.object(verify_runs, "run_in_background") as background:
            self.assertEqual(automation._verify_without_ci(auto, self.task, 12, HEAD), automation.WAIT)
            run = VerifyRun.objects.get(task=self.task)
            verify_runs._execute(run.pk)
            run.refresh_from_db()
            self.assertEqual((run.state, run.verification_context), ("FAILED", {}))
            self.assertIn("anderen Commit", run.error)
            evidence = verify_runs.evidence_state(self.task, HEAD)
            self.assertEqual(evidence["state"], "failed")
            self.assertIn(run.error, evidence["message"])
            self.assertEqual(automation._verify_without_ci(auto, self.task, 12, HEAD), automation.STOP)
            self.assertEqual(auto.halt_code, "VERIFY_FAILED")
            self.assertIn(run.error, auto.halt_reason)
            background.assert_called_once()
            self.assertEqual(VerifyRun.objects.filter(task=self.task).count(), 1)

    def test_verify_after_wake_loads_worktree_and_starts_job(self):
        worker_queue.bind_task(self.task, self.old)
        Worker.objects.filter(pk=self.old.pk).update(reachable=True, wol_mac=MAC)
        self.project.verify_commands = "check"
        self.project.save(update_fields=["verify_commands"])
        self.wake.return_value = {"is_awake": True}
        self.request.side_effect = [(503, {}), (200, {"capabilities": ["jobs", "verify"]}), (200, {
            "supported": True, "exists": True, "worktree_path": "/data/repo/work",
        })]
        with patch.object(verify_runs, "run_in_background"), patch.object(WorkerService, "start_job", return_value={
            "state": "DONE", "success": True, "output": f"TW_VERIFY_HEAD={HEAD}\nTW_VERIFY_DIRTY=0\nTW_VERIFY_OK",
        }) as start:
            run = verify_runs.start(self.task, HEAD)
            verify_runs._execute(run.pk)
        self.wake.assert_called_once()
        self.assertEqual(start.call_args.args[0]["commands"], ["check"])
        run.refresh_from_db()
        self.assertEqual(run.state, "PASSED", run.error)

    def test_missing_pushed_branch_prevents_rebinding(self):
        worker_queue.bind_task(self.task, self.old)
        run = self.enqueue(self.task)
        with patch("apps.tasks.services_forgejo.get_branch_head", side_effect=ForgejoSyncError("Kein Branch")):
            response = self.post(f"/api/v1/ai/runs/{run.pk}/restart-on-worker")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(worker_for_worktree(self.task), self.old)
        self.background.assert_not_called()

    def check_after_wake(self, capabilities):
        self.other.delete()
        Worker.objects.update(wol_mac=MAC)
        self.task.task_kind = "PRUEFUNG"
        self.task.save(update_fields=["task_kind"])
        WorkerService(self.old).get_status()
        run = self.enqueue(self.task)
        self.background.assert_called_once()
        self.wake.return_value = {"is_awake": True}
        online = (200, {"capabilities": capabilities})
        self.request.side_effect = [(503, {}), online, online]
        with patch.object(WorkerService, "_post_job", return_value={
            "state": "DONE", "success": True, "output": "OK", "check_commit": "a" * 40,
        }) as start:
            self.execute()
        self.wake.assert_called_once()
        run.refresh_from_db()
        return run, start

    def test_unknown_capabilities_after_wake_allow_check(self):
        run, start = self.check_after_wake(["jobs", "read_only", "check_checkout"])
        self.assertEqual(run.status, "SUCCESS", run.summary)
        start.assert_called_once()

    def test_missing_capability_after_wake_waits_without_wake_loop(self):
        run, start = self.check_after_wake([])
        start.assert_not_called()
        self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"))
        self.assertIn("read_only", run.summary)
        self.request.side_effect = None
        worker_queue.tick()
        worker_queue.tick()
        self.background.assert_not_called()
        self.wake.assert_called_once()
        self.request.return_value = (200, {"capabilities": ["jobs", "read_only", "check_checkout"]})
        worker_queue.tick()
        self.background.assert_called_once()
        self.wake.assert_called_once()

    def test_verify_waits_for_bound_worker_before_worktree_query(self):
        worker_queue.bind_task(self.task, self.old)
        self.project.verify_commands = "check"
        self.project.save(update_fields=["verify_commands"])
        with patch.object(verify_runs, "run_in_background") as background:
            run = verify_runs.start(self.task, HEAD)
            self.wake.assert_not_called()
            background.assert_not_called()
            self.assertEqual(run.execution_run.queue_entry.worker_id, self.old.pk)
            Worker.objects.filter(pk=self.old.pk).update(wol_mac=MAC)
            worker_queue.dispatch()
            self.wake.return_value = {"is_awake": True}
            self.request.side_effect = [(503, {}), (200, {"capabilities": ["jobs"]})]
            with patch.object(WorkerService, "start_job") as start:
                verify_runs._execute(run.pk)
            start.assert_not_called()
            run.execution_run.refresh_from_db()
            self.assertEqual(run.execution_run.phase, "WARTET")
            self.assertIn("verify", run.execution_run.summary)
            self.wake.assert_called_once()

    def test_no_eligible_worker_keeps_original_binding(self):
        worker_queue.bind_task(self.task, self.old)
        self.old.projects.add(self.project)
        run = self.enqueue(self.task)
        with patch("apps.tasks.services_forgejo.get_branch_head", return_value=HEAD):
            response = self.post(f"/api/v1/ai/runs/{run.pk}/restart-on-worker")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(worker_for_worktree(self.task), self.old)
        self.background.assert_not_called()

    def post(self, url, role="PRODUCT_OWNER", **data):
        return self.client.post(url, data, content_type="application/json",
                                HTTP_X_KIKOKON_ROLE=role, HTTP_X_KIKOKON_USER="po-test")

    def restart(self, role="PRODUCT_OWNER"):
        worker_queue.bind_task(self.task, self.old)
        run = self.enqueue(self.task)
        overview = "/api/v1/automation/overview"
        data = self.client.get(overview, role=role).json()
        self.assertTrue(data["can_repair"])
        self.assertTrue(data["queue"]["waiting"][0]["can_restart"])
        url = f"/api/v1/ai/runs/{run.pk}/restart-on-worker"
        self.assertEqual(self.post(url, "DEVELOPER").status_code, 403)
        self.assertEqual(worker_for_worktree(self.task), self.old)
        branch = TaskWorktreeService()._branch_name(self.task)
        with override_settings(FORGEJO_API_TOKEN=token_urlsafe()), \
                patch("apps.tasks.services_forgejo.forgejo_request") as request:
            request.return_value.status_code = 200
            request.return_value.json.return_value = {"name": branch, "commit": {"id": HEAD}}
            response = self.post(url, role)
            self.assertTrue(request.call_args.args[1].endswith(f"/branches/{branch.replace('/', '%2F')}"))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(worker_for_worktree(self.task), self.other)
        self.background.assert_called_once()
        data = self.client.get(overview, role=role).json()
        self.assertEqual(data["queue"]["retired"][0]["id"], response.json()["cleanup_id"])
        data = self.client.get(overview, role="DEVELOPER").json()
        self.assertFalse(data["can_repair"])
        self.assertEqual(data["queue"]["retired"], [])
        return response.json()["cleanup_id"]

    def test_po_restarts_only_from_pushed_head(self):
        self.restart()
        self.request.return_value = (200, {"capabilities": ["jobs"]})
        with patch.object(TaskWorktreeService, "prepare_worktree", return_value={
            "supported": True, "worktree_path": "/data/repo/work", "head_sha": HEAD, "uncommitted_files": [],
        }), patch.object(WorkerService, "execute_cli", autospec=True, return_value={"success": True}) as start:
            self.execute()
        self.assertEqual(start.call_args.args[0].worker_id, self.other.pk)

    def test_admin_restart_rejects_stale_worktree(self):
        self.restart("ADMIN")
        self.request.return_value = (200, {"capabilities": ["jobs"]})
        with patch.object(TaskWorktreeService, "prepare_worktree", return_value={
            "supported": True, "worktree_path": "/data/repo/work", "head_sha": "b" * 40, "uncommitted_files": [],
        }) as prepare, patch.object(WorkerService, "execute_cli") as start:
            self.execute()
        prepare.assert_called_once()
        start.assert_not_called()

    def test_cleanup_requires_reachable_old_worker_and_confirmation(self):
        cleanup_id = self.restart()
        url = f"/api/v1/ai/worker/worktree/cleanup/{cleanup_id}"
        with patch.object(TaskWorktreeService, "_call_remote_worktree", autospec=True, return_value={
            "success": True,
        }) as discard:
            self.assertEqual(self.post(url).status_code, 409)
            discard.assert_not_called()
            self.request.return_value = (200, {"capabilities": ["jobs"]})
            response = self.post(url)
            self.assertEqual(response.status_code, 200, response.content)
            confirmation = response.json()["confirmation"]
            discard.assert_not_called()
            self.assertEqual(self.post(url, "DEVELOPER", confirmation=confirmation).status_code, 403)
            self.assertEqual(self.post(url, confirmation="falsch").status_code, 409)
            discard.assert_not_called()
            self.request.return_value = (503, {})
            self.assertEqual(self.post(url, confirmation=confirmation).status_code, 409)
            discard.assert_not_called()
            self.request.return_value = (200, {"capabilities": ["jobs"]})
            self.assertEqual(self.post(url, confirmation=confirmation).status_code, 200)
            self.assertEqual(discard.call_args.args[0].worker, self.old)
            self.assertEqual(worker_for_worktree(self.task), self.other)
