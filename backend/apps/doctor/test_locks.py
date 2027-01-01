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
from apps.projects.models import Project, ProjectRelease, ProjectStage, ProjectThread
from apps.projects.models_container import ContainerJob, MigrationLock
from apps.tasks.models import Task
from apps.tasks.services_forgejo import serialize_pr_operations


class DoctorLocksTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)
        self.enterContext(self.settings(DATA_DIR=self.data))
        self.log = self.data / "doctor.jsonl"
        self.enterContext(patch.dict(os.environ, KIKOKON_DOCTOR_LOG=str(self.log)))
        self.project = Project.objects.create(name="po-test")
        self.task = Task.objects.create(project=self.project, title="po-test", status="REVIEW", forgejo_pr_merged=True)
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0", title="po-test")
        self.thread = ProjectThread.objects.create(project=self.project, title="po-test")
        self.stage = ProjectStage.objects.create(project=self.project, name="po-test")
        self.job = ContainerJob.objects.create(stage=self.stage, kind="DEPLOY")
        self.old = timezone.now() - timedelta(hours=2)

    def command(self, *args, exit_code=0):
        output = StringIO()
        self.stderr = StringIO()
        if exit_code:
            with self.assertRaises(SystemExit) as error:
                call_command("doctor_locks", *args, stdout=output, stderr=self.stderr)
            self.assertEqual(error.exception.code, exit_code)
        else:
            call_command("doctor_locks", *args, stdout=output, stderr=self.stderr)
        return json.loads(output.getvalue())

    def release_lock(self, kind, lock, *flags, exit_code=0):
        return self.command("--release", f"{kind}:{lock.pk}", *flags, exit_code=exit_code)

    def test_worktree_reservation_uses_poll_heartbeat_and_hides_personal_data(self):
        now = timezone.now()
        old = now - timedelta(hours=2)
        run = AgentExecutionRun.objects.create(status="PENDING", started_at=old, triggered_by="po-test")
        live = AgentExecutionRun.objects.create(status="PENDING", started_at=old, poll_heartbeat_at=now)
        report = self.command()
        self.assertNotIn("po-test", json.dumps(report))
        rows = {row["id"]: row for row in report["locks"]}
        self.assertEqual(rows[str(run.pk)]["kind"], "worktree")
        self.assertGreaterEqual(rows[str(run.pk)]["age_seconds"], 7200)
        self.assertTrue(rows[str(run.pk)]["orphaned"])
        self.assertFalse(rows[str(live.pk)]["orphaned"])

    def test_list_includes_open_reservations_and_migrations_without_personal_data(self):
        task = AutomationRun.objects.create(task=self.task, heartbeat_at=self.old, triggered_by="po-test")
        concept = ConceptAutomationRun.objects.create(thread=self.thread, state="HALTED")
        release = ReleaseAutomationRun.objects.create(release=self.release, heartbeat_at=timezone.now())
        orphan = MigrationLock.objects.create(target="po-test", job_id=uuid4(), stage_name="po-test")
        live = MigrationLock.objects.create(target="example.org", job_id=self.job.pk)
        AgentExecutionRun.objects.create(status="CANCELLED")

        def only_reads(execute, sql, params, many, context):
            self.assertIn(sql.split()[0].upper(), {"SELECT", "PRAGMA"})
            return execute(sql, params, many, context)

        with connection.execute_wrapper(only_reads), self.assertNoLogs("kikokon.api", level="INFO"):
            report = self.command()
        self.assertNotIn("po-test", json.dumps(report))
        self.assertNotIn("example.org", json.dumps(report))
        self.assertEqual(list(self.data.iterdir()), [])
        self.assertEqual(
            {(row["kind"], row["id"], row["orphaned"]) for row in report["locks"]},
            {
                ("automatik", str(task.pk), True),
                ("automatik", str(concept.pk), False),
                ("release", str(release.pk), False),
                ("migration", str(orphan.pk), True),
                ("migration", str(live.pk), False),
            },
        )
        for row in report["locks"]:
            self.assertGreaterEqual(row["age_seconds"], 0)

    def test_os_locks_are_read_only_even_with_force(self):
        @serialize_pr_operations
        def inspect():
            rows = self.command()["locks"]
            self.assertEqual({(row["kind"], row["id"]) for row in rows}, {("forgejo", "pr")})
            for row in rows:
                self.assertTrue(row["held"])
                self.assertFalse(row["orphaned"])
                self.assertGreaterEqual(row["age_seconds"], 0)
                with patch("builtins.input") as prompt:
                    self.command("--release", f'{row["kind"]}:{row["id"]}', "--force", exit_code=2)
                prompt.assert_not_called()
            self.assertTrue(all(row["held"] for row in self.command()["locks"]))

        inspect()
        self.assertFalse(any(row["held"] for row in self.command()["locks"]))

    def test_dry_run_and_rejected_confirmation_leave_lock_untouched(self):
        lock = MigrationLock.objects.create(target="po-test", job_id=uuid4())
        with patch("builtins.input", return_value="JA") as prompt, self.assertNoLogs("kikokon.api", level="INFO"):
            plan = self.release_lock("migration", lock, "--dry-run")
            self.assertTrue(plan["dry_run"])
            prompt.assert_not_called()
            self.assertFalse(self.log.exists())
            self.release_lock("migration", lock, exit_code=4)
            prompt.assert_called_once()
        lock.refresh_from_db()

    def test_each_release_uses_existing_services_and_records_one_audit_and_line(self):
        cases = [
            ("worktree", AgentExecutionRun.objects.create(status="PENDING", started_at=self.old)),
            ("automatik", AutomationRun.objects.create(task=self.task, heartbeat_at=self.old)),
            ("automatik", ConceptAutomationRun.objects.create(thread=self.thread)),
            ("release", ReleaseAutomationRun.objects.create(release=self.release)),
            ("migration", MigrationLock.objects.create(target="po-test", job_id=uuid4())),
        ]
        for kind, lock in cases:
            with self.subTest(kind=kind), patch("builtins.input", return_value="ja") as prompt:
                with self.assertLogs("kikokon.api", level="INFO") as logs:
                    self.release_lock(kind, lock)
                prompt.assert_called_once()
                entry, = [line for line in logs.output if "[AUDIT]" in line]
                self.assertIn(str(lock.pk), entry)
                self.assertIn("doctor (Konsole)", entry)
                line, = self.log.read_text().splitlines()
                self.assertEqual(json.loads(line)["command"], "doctor_locks")
                self.assertEqual(json.loads(line)["result"], "ok")
                self.log.unlink()
                if kind == "migration":
                    self.assertFalse(MigrationLock.objects.filter(pk=lock.pk).exists())
                else:
                    lock.refresh_from_db()
                    self.assertEqual(lock.status if kind == "worktree" else lock.state, "CANCELLED")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "REVIEW")
        self.assertTrue(self.task.forgejo_pr_merged)

    def test_live_lock_requires_force_and_explicit_warning_and_confirmation(self):
        lock = MigrationLock.objects.create(target="po-test", job_id=self.job.pk)
        with patch("builtins.input", return_value="ja") as prompt:
            result = self.release_lock("migration", lock, exit_code=2)
            self.assertIn("--force", result["message"])
            prompt.assert_not_called()
            lock.refresh_from_db()
            self.release_lock("migration", lock, "--force")
            self.assertIn("--force", self.stderr.getvalue())
            self.assertIn("aktiv", self.stderr.getvalue())
            prompt.assert_called_once()
        self.assertFalse(MigrationLock.objects.filter(pk=lock.pk).exists())

    def test_new_heartbeat_during_confirmation_prevents_release(self):
        run = AutomationRun.objects.create(task=self.task, heartbeat_at=self.old)

        def confirm():
            AutomationRun.objects.filter(pk=run.pk).update(heartbeat_at=timezone.now())
            return "ja"

        with patch("builtins.input", side_effect=confirm), self.assertNoLogs("kikokon.api", level="INFO"):
            self.release_lock("automatik", run, exit_code=2)
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")

    def test_force_does_not_apply_to_a_renewed_reservation(self):
        run = ReleaseAutomationRun.objects.create(release=self.release, heartbeat_at=timezone.now())

        def confirm():
            ReleaseAutomationRun.objects.filter(pk=run.pk).update(heartbeat_at=timezone.now())
            return "ja"

        with patch("builtins.input", side_effect=confirm), self.assertNoLogs("kikokon.api", level="INFO"):
            self.release_lock("release", run, "--force", exit_code=2)
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")

    def test_worker_failure_keeps_reservation_and_hides_details(self):
        run = AgentExecutionRun.objects.create(status="PENDING", started_at=self.old, worker_job_id="job-test")
        with patch("builtins.input", return_value="ja"), self.assertNoLogs("kikokon.api", level="INFO"):
            with patch("apps.ai_assistant.router.WorkerService.cancel_job",
                       return_value={"outcome": "UNREACHABLE", "error": "po-test"}) as cancel:
                report = self.release_lock("worktree", run, exit_code=2)
        cancel.assert_called_once_with("job-test")
        self.assertNotIn("po-test", json.dumps(report))
        self.assertEqual(json.loads(self.log.read_text())["result"], "fehler")
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")

    def test_aged_migration_lock_of_running_job_uses_database_check_cutoff(self):
        lock = MigrationLock.objects.create(target="example.org", job_id=self.job.pk)
        MigrationLock.objects.filter(pk=lock.pk).update(created_at=timezone.now() - timedelta(days=2))
        row, = self.command()["locks"]
        self.assertTrue(row["orphaned"])
        with patch("builtins.input", return_value="ja"):
            self.release_lock("migration", lock)
        self.assertFalse(MigrationLock.objects.filter(pk=lock.pk).exists())
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, "RUNNING")

    def test_wrong_kind_and_invalid_id_cannot_release_another_lock(self):
        run = ReleaseAutomationRun.objects.create(release=self.release)
        with patch("builtins.input") as prompt:
            self.release_lock("automatik", run, "--force", exit_code=2)
            result = self.command("--release", "migration:po-test", "--force", exit_code=2)
            self.assertNotIn("po-test", json.dumps(result))
            prompt.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")
