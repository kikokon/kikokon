import json
import os
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.ai_assistant import automation, router, verify_runs
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, VerifyRun
from apps.ai_assistant.worker_service import WorkerService
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task


@override_settings(CLI_WORKER_ENABLED=True)
class DoctorWorkerTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(override_settings(DATA_DIR=directory.name))
        self.path = Path(directory.name) / "doctor.jsonl"
        self.enterContext(patch.dict(os.environ, KIKOKON_DOCTOR_LOG=str(self.path)))

    def command(self, *args):
        output = StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command("doctor_worker", *args, stdout=output)
        return json.loads(output.getvalue())

    def enqueue(self):
        return router.start_background_cli_run(
            task=None, cli="agy", prompt="Test", timeout_sec=10, auto_wake=False,
            use_repo_context=False, use_isolated_worktree=False, cwd=None, repo_override=None, actor="po-test",
        )

    @patch("apps.ai_assistant.router.run_in_background")
    def test_disconnect_blocks_new_runs_and_reconnect_allows_them(self, background):
        self.command("disconnect")
        with self.assertRaisesRegex(HttpError, "getrennt"):
            self.enqueue()
        background.assert_not_called()
        self.assertFalse(AgentExecutionRun.objects.exists())
        self.command("reconnect")
        self.enqueue()
        background.assert_called_once()

    @patch("apps.ai_assistant.router.run_in_background")
    def test_waiting_run_cannot_start_after_disconnect(self, background):
        run = self.enqueue()
        execute, *args = background.call_args.args
        self.command("disconnect")
        with patch.object(WorkerService, "execute_cli") as execute_cli:
            execute(*args, **background.call_args.kwargs)
            execute_cli.assert_not_called()
        run.refresh_from_db()
        self.assertIsNone(run.started_at)
        self.assertEqual(run.status, "FAILED")
        self.assertIn("getrennt", run.summary)

    def test_disconnect_blocks_direct_cli_automation_and_verification(self):
        project = Project.objects.create(name="Test", repo_path="repo", verify_commands="check")
        task = Task.objects.create(project=project, title="Test", status="TODO")
        self.command("disconnect")
        with patch.object(WorkerService, "get_status") as status:
            result = WorkerService().execute_cli(cli="agy", prompt="Test")
            self.assertFalse(result["success"])
            self.assertIn("getrennt", result["error"])
            status.assert_not_called()
        with patch.object(automation, "_spawn") as spawn:
            with self.assertRaisesRegex(automation.AutomationError, "getrennt"):
                automation.start_run(task)
            spawn.assert_not_called()
        with patch.object(verify_runs, "run_in_background") as background:
            with self.assertRaisesRegex(verify_runs.VerifyError, "getrennt"):
                verify_runs.start(task, "a" * 40)
            background.assert_not_called()
        self.assertFalse(AutomationRun.objects.exists())
        self.assertFalse(VerifyRun.objects.exists())

    def test_disconnect_before_dispatch_blocks_new_jobs_but_allows_polling(self):
        worker = WorkerService()
        self.command("disconnect")
        with patch("apps.ai_assistant.worker_service.requests.post") as post:
            result = worker.start_job({"cli": "verify", "job_id": "job-test"})
            self.assertIn("getrennt", result["error"])
            post.assert_not_called()
        with patch("apps.ai_assistant.worker_service.requests.get") as get:
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"state": "DONE", "success": True}
            result = worker.wait_for_job("job-test", timeout_sec=10)
            self.assertEqual(result["state"], "DONE")
            get.assert_called_once()

    def test_disconnect_during_preparation_blocks_legacy_execute(self):
        worker = WorkerService()

        def status(**kwargs):
            self.command("disconnect")
            return {"is_awake": True, "agent_reachable": True, "capabilities": []}

        with patch.object(worker, "get_status", side_effect=status), patch(
            "apps.ai_assistant.worker_service.requests.post"
        ) as post:
            result = worker.execute_cli(cli="agy", prompt="Test")
            post.assert_not_called()
        self.assertIn("getrennt", result["error"])

    def test_doctor_runs_can_still_find_stale_run(self):
        active = AgentExecutionRun.objects.create(
            title="Test", status="PENDING", started_at=timezone.now() - timedelta(hours=2),
        )
        self.command("disconnect")
        output = StringIO()
        call_command("doctor_runs", stdout=output)
        self.assertIn(str(active.pk), [run["id"] for run in json.loads(output.getvalue())["runs"]])

    def test_changes_are_logged_and_preserve_active_run_and_automation_pause(self):
        active = AgentExecutionRun.objects.create(
            title="Test", status="PENDING", started_at=timezone.now(), worker_job_id="job-test",
        )
        original = AgentExecutionRun.objects.values().get(pk=active.pk)
        SystemSettings.objects.update_or_create(pk=1, defaults={"automation_paused": True})
        for action, disconnected in (("disconnect", True), ("reconnect", False)):
            with self.assertLogs("kikokon.api", level="INFO") as logs:
                self.assertIs(self.command(action)["disconnected"], disconnected)
            self.assertIn(f"[AUDIT] doctor_worker | action={action}", logs.output[0])
            self.assertIs(self.command("status")["disconnected"], disconnected)
            self.assertTrue(SystemSettings.automation_is_paused())
            self.assertEqual(AgentExecutionRun.objects.values().get(pk=active.pk), original)
        entries = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual(len(entries), 2)
        for entry, action in zip(entries, ("disconnect", "reconnect")):
            self.assertEqual(entry["command"], "doctor_worker")
            self.assertIn(action, entry["message"])
            self.assertEqual(entry["result"], "ok")
            self.assertFalse(entry["dry_run"])

    def test_status_and_dry_run_are_read_only(self):
        SystemSettings.objects.all().delete()
        with self.assertNoLogs("kikokon.api", level="INFO"):
            self.assertFalse(self.command("status")["disconnected"])
            plan = self.command("disconnect", "--dry-run")
            self.assertFalse(plan["disconnected"])
            self.assertTrue(plan["target"])
            self.assertFalse(SystemSettings.objects.exists())
            SystemSettings.objects.create(pk=1, worker_disconnected=True)
            self.assertFalse(self.command("reconnect", "--dry-run")["target"])
            self.assertTrue(self.command("status")["disconnected"])
        self.assertFalse(self.path.exists())

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_disabled_profile_reports_no_worker_for_all_actions(self):
        SystemSettings.objects.all().delete()
        with self.assertNoLogs("kikokon.api", level="INFO"):
            for action in ("status", "disconnect", "reconnect"):
                report = self.command(action)
                self.assertEqual(report["message"], "kein Worker konfiguriert")
                self.assertEqual(report["exit_code"], 0)
        self.assertFalse(SystemSettings.objects.exists())
        self.assertFalse(self.path.exists())
