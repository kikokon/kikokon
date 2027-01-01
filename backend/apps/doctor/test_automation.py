import json
import os
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from apps.ai_assistant import automation, concept_automation, release_automation
from apps.ai_assistant.models import AutomationRun, ConceptAutomationRun, ReleaseAutomationRun
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task


class DoctorAutomationTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "doctor.jsonl"
        self.enterContext(patch.dict(os.environ, KIKOKON_DOCTOR_LOG=str(self.path)))

    def command(self, *args):
        output = StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command("doctor_automation", *args, stdout=output)
        return json.loads(output.getvalue())

    def test_expired_cli_start_cannot_change_automation(self):
        with patch.dict(os.environ, KIKOKON_DOCTOR_START_DEADLINE_NS="1"):
            with self.assertRaises(SystemExit) as stopped:
                self.command("pause")
        self.assertEqual(stopped.exception.code, 124)
        self.assertFalse(SystemSettings.automation_is_paused())

    def test_cli_signals_ready_before_command(self):
        with patch.dict(os.environ, KIKOKON_DOCTOR_START_DEADLINE_NS="9999999999999999999"):
            with patch("sys.stderr", new_callable=StringIO) as stderr:
                self.command("status")
        self.assertEqual(stderr.getvalue(), "KIKOKON_DOCTOR_READY\n")

    def test_status_is_read_only_even_without_settings(self):
        SystemSettings.objects.all().delete()
        with self.assertNoLogs("kikokon.api", level="INFO"):
            self.assertFalse(self.command("status")["paused"])
        self.assertFalse(SystemSettings.objects.exists())
        self.assertFalse(self.path.exists())

    def test_dry_run_only_reports_the_planned_state(self):
        with self.assertNoLogs("kikokon.api", level="INFO"):
            for action, paused in (("pause", False), ("resume", True)):
                SystemSettings.objects.update_or_create(pk=1, defaults={"automation_paused": paused})
                plan = self.command(action, "--dry-run")
                self.assertTrue(plan["dry_run"])
                self.assertIs(plan["paused"], paused)
                self.assertIs(plan["target"], not paused)
                self.assertIs(self.command("status")["paused"], paused)
        self.assertFalse(self.path.exists())

    def test_changes_are_logged_and_leave_active_runs_untouched(self):
        project = Project.objects.create(name="Test", is_paused=True)
        task = Task.objects.create(project=project, title="Test")
        run = AutomationRun.objects.create(task=task)
        for action, paused in (("pause", True), ("resume", False)):
            with self.assertLogs("kikokon.api", level="INFO") as logs:
                self.assertIs(self.command(action)["paused"], paused)
            audit, = [line for line in logs.output if "doctor_automation" in line]
            self.assertIn("[AUDIT] doctor_automation", audit)
            self.assertIn(f"action={action}", audit)
            self.assertIs(self.command("status")["paused"], paused)
            self.assertEqual(AutomationRun.objects.get(pk=run.pk).state, run.state)
        project.refresh_from_db()
        self.assertTrue(project.is_paused)
        entries = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual(len(entries), 2)
        for entry, action in zip(entries, ("pause", "resume")):
            self.assertEqual(entry["command"], "doctor_automation")
            self.assertIn(action, entry["message"])
            self.assertEqual(entry["result"], "ok")
            self.assertFalse(entry["dry_run"])

    def test_pause_accepts_new_runs_which_only_continue_after_resume(self):
        project = Project.objects.create(name="Test", repo_path="repo")
        concept = ProjectThread.objects.create(project=project, title="Konzept", thread_kind="CONCEPT")
        thread = ProjectThread.objects.create(project=project, title="Umsetzung", source_concept=concept)
        release = ProjectRelease.objects.create(project=project, title="Release", version="1.0")
        task = Task.objects.create(project=project, thread=thread, release=release, title="Test", status="TODO")
        starts = (
            (automation, task, AutomationRun),
            (concept_automation, concept, ConceptAutomationRun),
            (release_automation, release, ReleaseAutomationRun),
        )
        runs = []
        self.command("pause")
        for service, target, model in starts:
            with self.subTest(service=service.__name__), patch.object(service, "_spawn") as spawn:
                run = service.start_run(target, confirm_parallel=True)
                spawn.assert_called_once_with(run)
            runs.append((service, run))
            self.assertEqual(service.step(run), automation.WAIT)
            self.assertTrue(model.objects.filter(pk=run.pk, state="ACTIVE").exists())
            self.assertIn("Wartung", service.serialize(run)["wait_reason"])

        self.command("resume")
        for service, run in runs:
            with self.subTest(service=service.__name__):
                self.assertEqual(service.serialize(run)["wait_reason"], "")

    def test_pause_after_start_validation_lets_the_run_wait(self):
        project = Project.objects.create(name="Test", repo_path="repo")
        task = Task.objects.create(project=project, title="Test", status="TODO")
        validate = automation.validate_profile

        def pause_during_validation(*args):
            self.command("pause")
            return validate(*args)

        with patch.object(automation, "validate_profile", side_effect=pause_during_validation):
            with patch.object(automation, "_spawn"):
                run = automation.start_run(task)
        self.assertEqual(automation.advance(run.pk), automation.WAIT)
        run.refresh_from_db()
        self.assertEqual((run.state, run.step), ("ACTIVE", "RELEASE_CHECK"))
