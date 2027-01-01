import json
import os
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, ConceptAutomationRun, ReleaseAutomationRun
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task


class DoctorRunsTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "doctor.jsonl"
        self.enterContext(patch.dict(os.environ, KIKOKON_DOCTOR_LOG=str(self.path)))
        self.project = Project.objects.create(name="Testprojekt")
        self.task = Task.objects.create(project=self.project, title="Test", status="REVIEW", forgejo_pr_merged=True)
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0", title="Test")
        old = timezone.now() - timedelta(hours=2)
        self.execution = AgentExecutionRun.objects.create(task=self.task, status="PENDING", started_at=old)
        self.automation = AutomationRun.objects.create(
            task=self.task, execution_run=self.execution, step="EVALUATE", heartbeat_at=old,
        )

    def test_list_only_reads_stale_runs(self):
        thread = ProjectThread.objects.create(project=self.project, title="Test")
        concept = ConceptAutomationRun.objects.create(thread=thread)
        release = ReleaseAutomationRun.objects.create(release=self.release)
        live = AutomationRun.objects.create(task=self.task, state="DONE")
        fresh = ConceptAutomationRun.objects.create(
            thread=ProjectThread.objects.create(project=self.project, title="Aktiv"), heartbeat_at=timezone.now(),
        )
        polled = AgentExecutionRun.objects.create(
            status="PENDING", started_at=self.execution.started_at, poll_heartbeat_at=timezone.now(),
        )

        def only_reads(execute, sql, params, many, context):
            self.assertIn(sql.split()[0].upper(), {"SELECT", "PRAGMA"})
            return execute(sql, params, many, context)

        output = StringIO()
        with connection.execute_wrapper(only_reads), self.assertNoLogs("kikokon.api", level="INFO"):
            call_command("doctor_runs", stdout=output)
        ids = {row["id"] for row in json.loads(output.getvalue())["runs"]}
        self.assertEqual(ids, {str(run.pk) for run in (self.execution, self.automation, concept, release)})
        for run in (live, polled, fresh):
            self.assertNotIn(str(run.pk), ids)
        self.assertFalse(self.path.exists())

    def command(self, *args, exit_code=0):
        output = StringIO()
        if exit_code:
            with self.assertRaises(SystemExit) as error:
                call_command("doctor_runs", *args, stdout=output)
            self.assertEqual(error.exception.code, exit_code)
        else:
            call_command("doctor_runs", *args, stdout=output)
        return json.loads(output.getvalue())

    def assert_protocol(self, result, code=0, dry_run=False):
        line, = self.path.read_text().splitlines()
        entry = json.loads(line)
        self.assertEqual(entry["command"], "doctor_runs")
        self.assertEqual(entry["result"], result)
        self.assertEqual(entry["exit_code"], code)
        self.assertIs(entry["dry_run"], dry_run)

    def assert_governance(self):
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "REVIEW")
        self.assertTrue(self.task.forgejo_pr_merged)
        self.assertEqual(ProjectRelease.objects.get(pk=self.release.pk).status, self.release.status)

    def test_dry_run_shows_plan_without_prompt_or_change(self):
        with patch("builtins.input") as prompt, self.assertNoLogs("kikokon.api", level="INFO"):
            result = self.command("--reset", str(self.execution.pk), "--dry-run", "--yes")
        prompt.assert_not_called()
        self.assertEqual(result["target"], "WARNING")
        self.assertEqual(result["id"], str(self.execution.pk))
        self.execution.refresh_from_db()
        self.assertEqual(self.execution.status, "PENDING")
        self.assert_protocol("ok", dry_run=True)

    def test_only_exact_ja_confirms(self):
        with patch("builtins.input", return_value="JA") as prompt, self.assertNoLogs("kikokon.api", level="INFO"):
            result = self.command("--abort", str(self.execution.pk), exit_code=4)
        prompt.assert_called_once()
        self.assertEqual(result["result"], "abgebrochen")
        self.execution.refresh_from_db()
        self.assertEqual(self.execution.status, "PENDING")
        self.assert_protocol("abgebrochen", 4)

    def test_abort_execution_uses_existing_audit_and_halts_automation(self):
        with patch("builtins.input", return_value="ja"), self.assertLogs("kikokon.api", level="INFO") as logs:
            self.command("--abort", str(self.execution.pk))
        self.assert_audit(logs, self.execution)
        self.execution.refresh_from_db()
        self.assertEqual(self.execution.status, "CANCELLED")
        self.assertEqual(self.execution.cancelled_by, "doctor (Konsole)")
        self.automation.refresh_from_db()
        self.assertEqual(self.automation.state, "HALTED")
        self.assert_governance()

    def assert_audit(self, logs, run):
        entry, = [line for line in logs.output if "[AUDIT]" in line]
        self.assertIn("doctor (Konsole)", entry)
        self.assertIn(str(run.pk), entry)
        self.assert_protocol("ok")

    def test_reset_execution_resolves_only_selected_run(self):
        with patch("builtins.input") as prompt, self.assertLogs("kikokon.api", level="INFO") as logs:
            self.command("--reset", str(self.execution.pk), "--yes")
        prompt.assert_not_called()
        self.assert_audit(logs, self.execution)
        self.execution.refresh_from_db()
        self.assertEqual(self.execution.status, "WARNING")
        self.assertEqual(self.execution.steps[-1]["type"], "RESOLVED")
        self.automation.refresh_from_db()
        self.assertEqual(self.automation.state, "ACTIVE")
        self.assert_governance()

    def test_abort_and_reset_automation(self):
        thread = ProjectThread.objects.create(project=self.project, title="Test")
        concept = ConceptAutomationRun.objects.create(thread=thread)
        release = ReleaseAutomationRun.objects.create(release=self.release)
        for run, action, state in (
            (self.automation, "--abort", "CANCELLED"),
            (concept, "--reset", "HALTED"),
            (release, "--abort", "CANCELLED"),
        ):
            with self.subTest(action=action, model=type(run).__name__):
                with self.assertLogs("kikokon.api", level="INFO") as logs:
                    self.command(action, str(run.pk), "--yes")
                self.assert_audit(logs, run)
                self.path.unlink()
                run.refresh_from_db()
                self.assertEqual(run.state, state)
                self.assertIn("doctor (Konsole)", run.history[-1]["note"])
                self.assert_governance()

    def test_heartbeat_during_confirmation_prevents_abort(self):
        def confirm():
            AutomationRun.objects.filter(pk=self.automation.pk).update(heartbeat_at=timezone.now())
            return "ja"

        with patch("builtins.input", side_effect=confirm), self.assertNoLogs("kikokon.api", level="INFO"):
            self.command("--abort", str(self.automation.pk), exit_code=2)
        self.automation.refresh_from_db()
        self.assertEqual(self.automation.state, "ACTIVE")
        self.assert_protocol("fehler", 2)

    def test_missing_run(self):
        with self.assertNoLogs("kikokon.api", level="INFO"):
            self.command("--abort", str(uuid4()), "--yes", exit_code=2)
        self.assert_protocol("fehler", 2)

    def test_worker_job_is_cancelled_through_existing_service(self):
        self.execution.worker_job_id = "job-test"
        self.execution.save(update_fields=["worker_job_id"])
        with patch("apps.ai_assistant.router.WorkerService.cancel_job", return_value={"outcome": "CANCELLED"}) as cancel:
            with self.assertLogs("kikokon.api", level="INFO") as logs:
                self.command("--abort", str(self.execution.pk), "--yes")
        cancel.assert_called_once_with("job-test")
        self.assert_audit(logs, self.execution)
        self.execution.refresh_from_db()
        self.assertEqual(self.execution.status, "CANCELLED")
        self.assert_governance()

    def test_worker_failure_is_not_reported_as_success(self):
        self.execution.worker_job_id = "job-test"
        self.execution.save(update_fields=["worker_job_id"])
        with patch("apps.ai_assistant.router.WorkerService.cancel_job", return_value={"outcome": "UNREACHABLE"}):
            with self.assertNoLogs("kikokon.api", level="INFO"):
                self.command("--abort", str(self.execution.pk), "--yes", exit_code=2)
        self.assert_protocol("fehler", 2)
        self.execution.refresh_from_db()
        self.assertEqual(self.execution.status, "PENDING")
