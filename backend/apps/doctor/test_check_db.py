import json
import os
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import OperationalError, connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, VerifyRun
from apps.projects.models import Project, ProjectStage
from apps.projects.models_container import ContainerJob, MigrationLock
from apps.tasks.models import Task


@override_settings(KIKOKON_SECRETS_KEY_FILE="")
class CheckDbTests(TestCase):
    def setUp(self):
        self.key = os.urandom(32).hex()
        self.username = f"po-test-{uuid4().hex}"
        self.enterContext(patch.dict(os.environ, KIKOKON_SECRETS_KEY=self.key, KIKOKON_SECRETS_KEY_FILE=""))
        self.enterContext(patch("apps.ai_assistant.worker_service.is_cli_worker_enabled", return_value=True))
        self.enterContext(patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={
            "is_awake": True, "agent_reachable": True, "status_detail": self.username,
        }))

    def check_db(self, exit_code=0):
        stdout, stderr = StringIO(), StringIO()
        options = {"stdout": stdout, "stderr": stderr}
        if exit_code:
            with self.assertRaises(SystemExit) as exc:
                call_command("doctor_check_db", "--json", **options)
            self.assertEqual(exc.exception.code, exit_code)
        else:
            call_command("doctor_check_db", "--json", **options)
        output = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn(self.key, output)
        self.assertNotIn(self.username, output)
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["exit_code"], exit_code)
        self.assertEqual(report["stufe"], ["ok", "warnung", "fehler", "nicht_pruefbar"][exit_code])
        points = {point["id"]: point for point in report["punkte"]}
        self.assertEqual(len(points), len(report["punkte"]))
        self.assertEqual(set(points), {"datenbank", "migrationen", "secrets_key", "worker", "laeufe", "sperren"})
        return report, points

    def test_database_reachable(self):
        report, points = self.check_db()
        self.assertEqual(points["datenbank"]["stufe"], "ok")
        self.assertEqual(points["secrets_key"]["meldung"], "ja")
        self.assertTrue(all(point["stufe"] == "ok" for point in report["punkte"]))

    def test_schema_matches_example(self):
        root = Path(__file__).resolve().parents[3]
        example = json.loads((root / "contracts/doctor/check-output.example.json").read_text(encoding="utf-8"))
        runbook = (root / "docs/betrieb/runbook-kikokon-reagiert-nicht.md").read_text(encoding="utf-8")
        with patch("django.db.migrations.executor.MigrationExecutor.migration_plan", return_value=[object()]):
            report, _ = self.check_db(2)
        # Der Git-Server steht getrennt: Ein älterer doctor kennt nur genau sechs Punkte.
        self.assertEqual(report.keys() - {"zusatz"}, example.keys())
        self.assertEqual(report["version"], example["version"])
        for field in example:
            self.assertIs(type(report[field]), type(example[field]))
        schemas = {point["stufe"]: point for point in example["punkte"]}
        for point in report["punkte"]:
            sample = schemas[point["stufe"]]
            self.assertEqual(point.keys(), sample.keys())
            for field in sample:
                self.assertIs(type(point[field]), type(sample[field]))
            if "runbook" in point:
                self.assertIn(f'id="{point["runbook"]}"', runbook)

    def test_git_server_is_reported_separately_with_fixed_texts(self):
        contract = json.loads(
            (Path(__file__).resolve().parents[3] / "contracts/doctor/git-server.json").read_text(encoding="utf-8")
        )
        forgejo = {"FORGEJO_BASE_URL": "https://git.example.org", "FORGEJO_API_TOKEN": self.key}
        github = {"GITHUB_API_BASE_URL": "https://api.git.example.org", "GITHUB_API_TOKEN": self.key}
        cases = (
            ("", {"FORGEJO_BASE_URL": "", "FORGEJO_API_TOKEN": ""}, None),
            ("", forgejo, None),
            ("forgejo", forgejo, None),
            ("forgejo", {**forgejo, "FORGEJO_API_TOKEN": ""}, 0),
            ("forgejo", {**forgejo, "FORGEJO_BASE_URL": ""}, 1),
            ("github", {**github, "GITHUB_API_BASE_URL": ""}, 2),
            ("github", {**github, "GITHUB_API_TOKEN": ""}, 3),
            ("github", github, 4),
            (self.username, forgejo, 5),
            ("github", {**github, "GITHUB_API_BASE_URL": "http://api.git.example.org"}, 6),
        )
        self.assertEqual({index for *_, index in cases if index is not None}, set(range(len(contract["fehler"]))))
        for server, values, index in cases:
            with self.subTest(server=server, index=index), override_settings(GIT_SERVER=server, **values):
                report, _ = self.check_db()
                expected = {"id": "git_server", "stufe": "ok", "meldung": contract["ok"]}
                if index is not None:
                    expected.update(
                        stufe="fehler", meldung=contract["fehler"][index],
                        naechster_schritt=contract["naechster_schritt"], runbook=contract["runbook"],
                    )
                self.assertEqual(report["zusatz"], [expected])

    def test_pending_migrations_are_errors(self):
        with patch("django.db.migrations.executor.MigrationExecutor.migration_plan", return_value=[object()]):
            _, points = self.check_db(2)
        self.assertEqual(points["migrationen"]["stufe"], "fehler")
        self.assertEqual(points["migrationen"]["runbook"], "migrationen")

    def test_unreachable_database_returns_json_without_error_details(self):
        error = OperationalError(f"{self.username} {self.key}")
        with patch.object(connection, "cursor", side_effect=error):
            _, points = self.check_db(2)
        self.assertEqual(points["datenbank"]["stufe"], "fehler")
        self.assertEqual(points["migrationen"]["stufe"], "nicht_pruefbar")
        self.assertEqual(points["laeufe"]["stufe"], "nicht_pruefbar")
        self.assertEqual(points["sperren"]["stufe"], "nicht_pruefbar")

    def test_missing_key_and_sleeping_worker(self):
        with patch.dict(os.environ, clear=True), patch(
            "apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": False},
        ):
            _, points = self.check_db(1)
        self.assertEqual(points["secrets_key"]["meldung"], "nein")
        self.assertEqual(points["worker"]["stufe"], "nicht_pruefbar")

    def test_sleeping_worker_alone_returns_code_three(self):
        with patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": False}):
            _, points = self.check_db(3)
        self.assertEqual(points["worker"]["stufe"], "nicht_pruefbar")

    def test_missing_sqlite_file_is_not_created(self):
        if connection.vendor != "sqlite":
            self.skipTest("Nur SQLite legt beim Verbindungsaufbau eine Datei an.")
        directory = self.enterContext(tempfile.TemporaryDirectory())
        name = Path(directory) / "missing.sqlite3"
        with patch.dict(connection.settings_dict, NAME=name), patch.object(connection, "cursor") as cursor:
            _, points = self.check_db(2)
        cursor.assert_not_called()
        self.assertFalse(name.exists())
        self.assertEqual(points["datenbank"]["stufe"], "fehler")

    def test_overdue_verification_requires_stale_heartbeat(self):
        task = Task.objects.create(project=Project.objects.create(name="Test"), title="Test")
        now = timezone.now()
        run = VerifyRun.objects.create(task=task, head_sha="a" * 40, heartbeat_at=now)
        VerifyRun.objects.filter(pk=run.pk).update(created_at=now - timedelta(hours=2))
        self.check_db()
        VerifyRun.objects.filter(pk=run.pk).update(heartbeat_at=None)
        _, points = self.check_db(1)
        self.assertEqual(points["laeufe"]["stufe"], "warnung")

    def test_read_only_with_stale_runs_and_orphaned_locks(self):
        now = timezone.now()
        old = now - timedelta(hours=2)
        project = Project.objects.create(name=self.username)
        task = Task.objects.create(project=project, title=self.username)
        AutomationRun.objects.create(task=task, heartbeat_at=old, triggered_by=self.username)
        AgentExecutionRun.objects.create(status="PENDING", started_at=old, triggered_by=self.username)
        AgentExecutionRun.objects.create(status="PENDING", started_at=old, poll_heartbeat_at=now)
        stage = ProjectStage.objects.create(project=project, name=self.username)
        job = ContainerJob.objects.create(stage=stage, kind="DEPLOY")
        MigrationLock.objects.create(target=self.username, job_id=uuid4())
        MigrationLock.objects.create(target="test", job_id=job.pk)

        def only_reads(execute, sql, params, many, context):
            self.assertIn(sql.split()[0].upper(), {"SELECT", "PRAGMA"})
            return execute(sql, params, many, context)

        with connection.execute_wrapper(only_reads):
            _, points = self.check_db(1)
        self.assertEqual(points["laeufe"]["stufe"], "warnung")
        self.assertIn("2", points["laeufe"]["meldung"])
        self.assertEqual(points["sperren"]["stufe"], "warnung")
        self.assertIn("1", points["sperren"]["meldung"])
