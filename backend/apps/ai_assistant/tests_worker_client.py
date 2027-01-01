import os
import secrets
from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from django.db import OperationalError
from django.db.models import QuerySet
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from config.test_client import ApiReader

from . import verify_runs
from .models import AgentExecutionRun, VerifyRun, Worker, WorkerQueueEntry
from .router import _resume_run_async, _run_worker_async, cancel_run
from .sandbox_service import TaskWorktreeService
from .worker_service import WorkerService


LEGACY = "http://example.org:8123"
OTHER = "https://other.example.org"


def response(status: int, **data: object) -> Mock:
    return Mock(status_code=status, json=Mock(return_value=data))


def full_status(**data: object) -> Mock:
    """Nur ein vollständiger Status zählt, wenn ein Token gespeichert ist (TW-857)."""
    return response(200, **{"is_awake": True, "host": "", "mac": "", "claude_installed": True, **data})


@override_settings(WORKER_HOST="example.org", WORKER_PORT=8123, WORKER_ALLOWED_URLS=[OTHER])
class WorkerClientTests(TestCase):
    client_class = ApiReader

    def setUp(self) -> None:
        self.enterContext(patch("apps.ai_assistant.router.close_old_connections"))
        self.legacy_token = secrets.token_urlsafe()
        self.enterContext(override_settings(WORKER_TOKEN=self.legacy_token))
        self.enterContext(patch.dict(os.environ, WORKER_HOST="", WORKER_PORT="", WORKER_TOKEN=""))
        self.enterContext(patch("apps.projects.secret_box._load_keys", return_value=[secrets.token_bytes(32)]))
        self.first = Worker.objects.create(name="A", address=LEGACY, position=1)
        self.client_for_worker = WorkerService(self.first)
        self.get = self.enterContext(patch("requests.get"))
        self.post = self.enterContext(patch("requests.post"))

    def test_single_worker_uses_legacy_address_and_token(self) -> None:
        self.get.side_effect = [full_status(capabilities=["jobs"]), response(200, state="DONE")]
        self.post.side_effect = [response(202, state="RUNNING"), response(200, outcome="CANCELLED")]
        worker = WorkerService()
        worker.get_status()
        worker.start_job({"job_id": "job-test"})
        worker.wait_for_job("job-test", 10)
        worker.cancel_job("job-test")
        for calls, paths in [(self.get, ["/status", "/jobs/job-test"]),
                             (self.post, ["/jobs", "/jobs/job-test/cancel"])]:
            self.assertEqual([call.args[0] for call in calls.call_args_list], [LEGACY + path for path in paths])
            for call in calls.call_args_list:
                self.assertEqual(call.kwargs["headers"]["Authorization"], f"Bearer {self.legacy_token}")
                self.assertFalse(call.kwargs["allow_redirects"])

    def test_legacy_alias_requires_first_worker_and_exact_approved_address(self) -> None:
        second = Worker.objects.create(name="B", address=LEGACY, position=0)
        with override_settings(WORKER_TOKEN=""), patch.dict(os.environ, IMAC_WORKER_TOKEN=self.legacy_token):
            self.assertEqual(self.client_for_worker.auth_headers()["Authorization"], f"Bearer {self.legacy_token}")
            self.assertNotIn("Authorization", WorkerService(second).auth_headers())
            self.first.address = OTHER
            self.first.save()
            self.assertNotIn("Authorization", WorkerService(self.first).auth_headers())

    def test_database_host_requires_approval_and_stored_token_wins(self) -> None:
        self.first.address = OTHER
        self.first.save()
        config, _ = SystemSettings.objects.update_or_create(pk=1, defaults={"worker_host": "other.example.org"})
        address = "http://other.example.org:8123"
        with override_settings(WORKER_ALLOWED_URLS=[address]):
            self.first.address = address
            self.first.save()
            client = WorkerService(self.first)
            self.assertNotIn("Authorization", client.auth_headers())
            config.approved_credential_targets = {"worker_host": address}
            config.save(update_fields=["approved_credential_targets"])
            self.assertEqual(client.auth_headers()["Authorization"], f"Bearer {self.legacy_token}")
            stored = secrets.token_urlsafe()
            self.first.set_token(stored)
            self.first.save()
            self.assertEqual(client.auth_headers()["Authorization"], f"Bearer {stored}")

    def test_status_only_caches_capabilities_and_model_fields(self) -> None:
        account = "po-test@example.org"
        self.get.return_value = full_status(
            capabilities=["jobs", "model"], claude_auth_info=account, account=account,
            models={"claude": [{"id": "test", "label": "Test", "account": account}]},
        )
        self.client_for_worker.get_status()
        self.first.refresh_from_db()
        self.assertTrue(self.first.reachable)
        self.assertIsNotNone(self.first.status_checked_at)
        self.assertEqual(self.first.capabilities, ["jobs", "model"])
        self.assertIn("test", str(self.first.cached_models))
        self.assertNotIn(account, str(self.first.cached_models))
        self.assertNotIn(account, str(self.first.capabilities))

    def test_model_endpoint_also_updates_worker_cache(self) -> None:
        self.get.side_effect = [
            full_status(capabilities=["model"]),
            response(200, models=[{"id": "test", "label": "Test"}], default="test", account="po-test"),
        ]
        self.client_for_worker.list_models("claude", refresh=True)
        self.first.refresh_from_db()
        self.assertIn("test", str(self.first.cached_models))
        self.assertNotIn("po-test", str(self.first.cached_models))

    @patch("apps.ai_assistant.worker_service.JOB_UNREACHABLE_GRACE_SECONDS", -1)
    def test_timeout_marks_worker_unreachable_without_losing_job(self) -> None:
        self.get.side_effect = requests.Timeout
        result = self.client_for_worker.wait_for_job("job-test", 30)
        self.first.refresh_from_db()
        self.assertFalse(self.first.reachable)
        self.assertEqual(result["outcome"], "UNREACHABLE")

    def test_only_job_lookup_404_means_lost(self) -> None:
        self.post.return_value = response(404)
        self.assertEqual(self.client_for_worker.cancel_job("job-test")["outcome"], "NOT_FOUND")
        self.assertNotEqual(self.client_for_worker.start_job({}).get("outcome"), "LOST")
        self.get.return_value = response(404)
        self.assertFalse(self.client_for_worker.get_status()["agent_reachable"])
        self.assertEqual(self.client_for_worker.wait_for_job("job-test", 30)["outcome"], "LOST")
        self.get.return_value = response(200, state="DONE", outcome="LOST")
        self.assertNotEqual(self.client_for_worker.wait_for_job("job-test", 30)["outcome"], "LOST")

    def test_conflict_stays_busy_until_successful_status(self) -> None:
        self.post.return_value = response(409, code="WORKER_BUSY")
        result = self.client_for_worker.start_job({"job_id": "job-test"})
        self.assertTrue(result["busy"])
        self.assertNotIn("error", result)
        self.get.side_effect = [requests.Timeout, response(503), full_status(capabilities=["jobs"])]
        for _ in range(3):
            self.first.refresh_from_db()
            self.assertTrue(self.first.busy_until_next_status)
            self.client_for_worker.get_status()
        self.first.refresh_from_db()
        self.assertFalse(self.first.busy_until_next_status)

    def test_assigned_worker_handles_job_and_cancel(self) -> None:
        second = Worker(name="B", address=OTHER)
        token = secrets.token_urlsafe()
        second.set_token(token)
        second.save()
        run = AgentExecutionRun.objects.create(status="PENDING", worker=second, worker_job_id="job-test")
        self.post.return_value = response(200, outcome="CANCELLED")
        cancel_run(run, "po-test")
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.args[0], OTHER + "/jobs/job-test/cancel")
        self.assertEqual(self.post.call_args.kwargs["headers"]["Authorization"], f"Bearer {token}")

    def test_resume_uses_worker_of_run(self) -> None:
        second = Worker.objects.create(name="B", address=OTHER)
        run = AgentExecutionRun.objects.create(
            status="PENDING", worker=second, worker_job_id="job-test", started_at=timezone.now(),
            resume_context={"cli": "claude", "timeout_sec": 60},
        )
        self.get.return_value = response(200, state="DONE", success=True, output="Test")
        _resume_run_async(run.id)
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS")
        self.get.assert_called_once()
        self.assertEqual(self.get.call_args.args[0], OTHER + "/jobs/job-test")
        self.assertNotIn("Authorization", self.get.call_args.kwargs["headers"])

    def test_revoked_address_is_offline_without_network(self) -> None:
        with override_settings(WORKER_HOST="other.example.org", WORKER_ALLOWED_URLS=[]):
            status = self.client.get("/api/v1/ai/worker/status")
            self.assertEqual(status.status_code, 200)
            self.assertFalse(status.json()["agent_reachable"])
            self.assertIn("freigegeben", status.json()["status_detail"])
            with patch("apps.doctor.health.connection.vendor", "sqlite"):
                health = self.client.get("/api/v1/health/operations")
            self.assertIs(health.json()["worker_online"], False)
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_failed_state_writes_do_not_interrupt_status_or_job(self) -> None:
        self.get.side_effect = [
            full_status(capabilities=["jobs"], models=["test"], host="example.org", mac=""),
            requests.Timeout,
            response(200, state="DONE", success=True),
        ]
        with patch.object(QuerySet, "update", side_effect=OperationalError(self.legacy_token)), \
                patch("apps.ai_assistant.worker_service.time.sleep"), self.assertLogs(level="WARNING") as logs:
            status = self.client.get("/api/v1/ai/worker/status")
            self.assertEqual(status.status_code, 200)
            self.assertTrue(status.json()["agent_reachable"])
            result = self.client_for_worker.wait_for_job("job-test", 60)
            self.assertTrue(result["success"])
        self.assertNotIn(self.legacy_token, str(logs.output))

    def _run_job(self) -> AgentExecutionRun:
        run = AgentExecutionRun.objects.create(status="PENDING")
        with patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "claude", None)):
            _run_worker_async(run.id, None, "claude", "Test", 60, False, False, False, "", "", "")
        run.refresh_from_db()
        return run

    def _verify_job(self) -> VerifyRun:
        run = VerifyRun.objects.create(task=Task.objects.create(title="Test"), job_id="job-test", commands="check")
        with patch("apps.projects.models_applications.task_repo", return_value=("", "repo")):
            verify_runs._execute(run.id)
        run.refresh_from_db()
        return run

    def test_conflicts_end_both_run_types_after_one_attempt(self) -> None:
        for field, message in (("error", "Protokollversion stimmt nicht überein."),
                               ("message", "Arbeitsordner wurde inzwischen entfernt.")):
            with self.subTest(message=message):
                self.post.reset_mock()
                self.post.return_value = response(409, **{field: message})
                self.get.return_value = full_status(capabilities=["jobs", "verify"])
                with patch("apps.ai_assistant.worker_service.time.sleep", side_effect=AssertionError):
                    run = self._run_job()
                    self.post.assert_called_once()
                    self.assertEqual(run.status, "FAILED")
                    self.assertIn(message, run.summary)
                    self.post.reset_mock()
                    check = self._verify_job()
                    self.post.assert_called_once()
                    self.assertEqual(check.state, "FAILED")
                    self.assertIn(message, check.error)
                self.first.refresh_from_db()
                self.assertFalse(self.first.busy_until_next_status)

    def test_busy_wait_expires_and_releases_slot_for_both_run_types(self) -> None:
        self.post.return_value = response(409, code="WORKER_BUSY")
        self.get.return_value = full_status(capabilities=["jobs", "verify"])
        for execute in (self._run_job, self._verify_job):
            with self.subTest(execute=execute):
                self.post.reset_mock()
                with patch("apps.ai_assistant.router.CLI_QUEUE_MAX_WAIT_MINUTES", 1), \
                        patch("apps.ai_assistant.worker_service.time") as clock:
                    clock.monotonic.side_effect = [10, 10, 15, 15, 15, 15, 70]
                    clock.sleep.side_effect = [None, None]
                    run = execute()
                self.assertEqual(self.post.call_count, 2)
                if isinstance(run, AgentExecutionRun):
                    self.assertEqual((run.status, run.phase), ("FAILED", ""))
                    self.assertIn("1 Minute", run.summary)
                else:
                    self.assertEqual(run.state, "FAILED")
                    self.assertIn("1 Minute", run.error)
                self.assertFalse(AgentExecutionRun.objects.filter(status="PENDING").exists())
                self.assertFalse(VerifyRun.objects.filter(state="RUNNING").exists())
                self.assertFalse(WorkerQueueEntry.objects.filter(state=WorkerQueueEntry.State.ASSIGNED).exists())

    def test_busy_run_can_be_cancelled_before_retry(self) -> None:
        run = AgentExecutionRun.objects.create(status="PENDING")
        self.post.return_value = response(409, code="WORKER_BUSY")
        self.get.side_effect = [full_status(capabilities=["jobs"]), full_status(capabilities=["jobs"])]

        def cancel_waiting_run(_seconds: float) -> None:
            run.refresh_from_db()
            self.assertTrue(cancel_run(run, "po-test")["cancelled"])

        with patch("apps.ai_assistant.worker_service.time.sleep", side_effect=cancel_waiting_run), \
                patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "claude", None)):
            _run_worker_async(run.id, None, "claude", "Test", 60, False, False, False, "", "", "")
        run.refresh_from_db()
        self.assertEqual(run.status, "CANCELLED")
        self.assertEqual(run.worker_id, self.first.pk)
        self.post.assert_called_once()

    def test_busy_run_waits_for_status_then_starts_on_assigned_worker(self) -> None:
        second = Worker.objects.create(name="B", address=OTHER)
        run = AgentExecutionRun.objects.create(status="PENDING", worker=second)

        def replies() -> Iterator[Mock]:
            yield full_status(capabilities=["jobs"])
            run.refresh_from_db()
            second.refresh_from_db()
            self.assertEqual(run.status, "PENDING")
            self.assertEqual(run.phase, "WARTET")
            self.assertTrue(second.busy_until_next_status)
            yield full_status(capabilities=["jobs"])
            yield response(200, state="DONE", success=True, output="Test")

        self.get.side_effect = replies()
        self.post.side_effect = [response(409, code="WORKER_BUSY"), response(202, state="RUNNING")]
        with patch("apps.ai_assistant.worker_service.time.sleep"), \
                patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "claude", None)):
            _run_worker_async(run.id, None, "claude", "Test", 60, False, False, False, "", "", "")
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS", run.summary)
        self.assertEqual(run.worker_id, second.pk)
        self.assertEqual(run.worker_job_id, run.id.hex)
        self.assertEqual([call.args[0] for call in self.post.call_args_list], [OTHER + "/jobs"] * 2)
        self.assertEqual(self.post.call_args_list[0].kwargs["json"], self.post.call_args_list[1].kwargs["json"])
        self.assertFalse(any(step["type"] == "ERROR" for step in run.steps))

    def test_worktree_calls_use_bound_worker(self) -> None:
        second = Worker.objects.create(name="B", address=OTHER)
        service = TaskWorktreeService(worker=second)
        task = SimpleNamespace(task_number=1)
        self.post.return_value = response(200, success=True, pushed=True)
        with patch.object(service, "_raw_repo_path", return_value="repo"), \
                patch.object(service, "_resolve_repo_path", return_value=None), \
                patch.object(service, "release_base_branch", return_value="main"), \
                patch("apps.projects.models_applications.task_application", return_value=None):
            service.sync_branch(task, "repo", "main")
            service.publish_branch(task)
            service.discard_worktree(task, merge_head="abc")
        self.assertEqual([call.args[0] for call in self.post.call_args_list],
                         [OTHER + "/worktree/" + action for action in ("sync", "publish", "cleanup-merged")])
        for call in self.post.call_args_list:
            self.assertNotIn("Authorization", call.kwargs["headers"])

    def test_publish_and_cleanup_follow_persisted_worktree_assignment(self) -> None:
        task = Task.objects.create(title="Test")
        second = Worker.objects.create(name="B", address=OTHER)
        AgentExecutionRun.objects.create(task=task, worker=second, worktree_path="worktree")
        AgentExecutionRun.objects.create(task=task, worker=self.first)
        self.post.return_value = response(200, success=True, pushed=True)
        with patch.object(TaskWorktreeService, "_raw_repo_path", return_value="repo"), \
                patch.object(TaskWorktreeService, "_resolve_repo_path", return_value=None):
            TaskWorktreeService().publish_branch(task)
            TaskWorktreeService().discard_worktree(task, merge_head="abc")
        self.assertEqual([call.args[0] for call in self.post.call_args_list],
                         [OTHER + "/worktree/publish", OTHER + "/worktree/cleanup-merged"])

    def test_status_endpoint_targets_requested_worker_and_preserves_disconnect(self) -> None:
        second = Worker.objects.create(name="B", address=OTHER)
        SystemSettings.objects.update_or_create(pk=1, defaults={"worker_disconnected": True})
        self.get.return_value = full_status(capabilities=["jobs"], host="example.org", mac="")
        result = self.client.get("/api/v1/ai/worker/status", {"worker_id": second.pk})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()["disconnected"])
        self.assertEqual(self.get.call_args.args[0], OTHER + "/status")
        self.assertNotIn("Authorization", self.get.call_args.kwargs["headers"])
