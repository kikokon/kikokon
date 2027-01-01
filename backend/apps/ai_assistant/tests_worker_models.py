import secrets
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from apps.projects.models import Project
from apps.system_settings.models import SystemSettings

from .models import AgentExecutionRun, Worker, WorkerQueueEntry


class WorkerModelTests(TestCase):
    def test_queue_without_project_or_required_capability(self):
        run = AgentExecutionRun.objects.create(status="PENDING")
        entry = WorkerQueueEntry(run=run, project=None, required_capability="")
        entry.full_clean()
        entry.save()
        entry.refresh_from_db()
        self.assertIsNone(entry.project)
        self.assertEqual(entry.required_capability, "")
        self.assertEqual(entry.state, WorkerQueueEntry.State.WAITING)

    def test_worker_address_validation(self):
        for address in ("http://rust-worker:8099", "https://example.org"):
            with self.subTest(address=address):
                Worker(name="A", address=address).full_clean()
        for address in ("example.org", "ftp://example.org", "https://example.org?test"):
            with self.subTest(address=address):
                with self.assertRaises(ValidationError) as error:
                    Worker(name="A", address=address).full_clean()
                self.assertIn("address", error.exception.message_dict)

    def test_empty_wol_broadcast_is_stored_as_null(self):
        worker = Worker.objects.create(name="B", address="http://rust-worker:8099", wol_broadcast="")
        worker.refresh_from_db()
        self.assertIsNone(worker.wol_broadcast)

    def test_whitespace_wol_broadcast_is_normalized_on_clean_and_save(self):
        worker = Worker(name="A", address="https://example.org", wol_broadcast="  ")
        worker.full_clean()
        self.assertIsNone(worker.wol_broadcast)
        worker.wol_broadcast = "  "
        worker.save()
        worker.refresh_from_db()
        self.assertIsNone(worker.wol_broadcast)

    def test_capacity_defaults_to_one_and_rejects_zero(self):
        worker = Worker.objects.create(name="A", address="https://example.org")
        self.assertEqual(worker.max_parallel, 1)
        worker.max_parallel = 0
        with self.assertRaises(ValidationError):
            worker.full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            worker.save()

    def test_name_is_unique(self):
        Worker.objects.create(name="A", address="https://example.org")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Worker.objects.create(name="A", address="https://example.org:8099")

    def test_run_without_worker_or_worktree(self):
        run = AgentExecutionRun(status="PENDING")
        run.full_clean()
        run.save()
        run.refresh_from_db()
        self.assertIsNone(run.worker)
        self.assertIsNone(run.worktree_path)

    def test_queue_assignment_and_project_membership(self):
        project = Project.objects.create(name="Test")
        worker = Worker.objects.create(name="A", address="https://example.org")
        worker.projects.add(project)
        run = AgentExecutionRun.objects.create(status="PENDING")
        entry = WorkerQueueEntry.objects.create(project=project, run=run, required_capability="jobs")
        self.assertIsNone(entry.worker)
        self.assertEqual(entry.state, WorkerQueueEntry.State.WAITING)
        self.assertIsNotNone(entry.arrived_at)
        entry.worker = worker
        entry.state = WorkerQueueEntry.State.ASSIGNED
        entry.save()
        run.worker = worker
        run.worktree_path = "worktrees/test"
        run.save()
        entry.refresh_from_db()
        run.refresh_from_db()
        self.assertEqual(entry.worker, run.worker)
        self.assertEqual(entry.project, worker.projects.get())
        self.assertEqual(run.worktree_path, "worktrees/test")

    def test_token_is_encrypted_and_timestamped(self):
        token = secrets.token_urlsafe()
        worker = Worker(name="A", address="https://example.org")
        with patch("apps.projects.secret_box._load_keys", return_value=[secrets.token_bytes(32)]):
            worker.set_token(token)
            worker.save()
            worker.refresh_from_db()
            self.assertNotIn(token, worker.token_enc)
            self.assertIsNotNone(worker.token_set_at)
            self.assertEqual(worker.get_token(), token)


class WorkerMigrationTests(TransactionTestCase):
    before = [("ai_assistant", "0030_agent_run_status_started_idx")]
    after = [("ai_assistant", "0031_worker_models")]

    def columns(self, table):
        with connection.cursor() as cursor:
            return {
                column.name: column
                for column in connection.introspection.get_table_description(cursor, table)
            }

    def test_database_defaults(self):
        for model, fields in (
            (Worker, ("token_enc", "max_parallel", "position", "repo_root", "wol_mac", "busy_until_next_status")),
            (WorkerQueueEntry, ("required_capability", "state")),
        ):
            columns = self.columns(model._meta.db_table)
            for field in fields:
                with self.subTest(model=model.__name__, field=field):
                    self.assertIsNotNone(columns[field].default)

    def test_additive_upgrade(self):
        self.addCleanup(self.restore_schema)
        for populated in (False, True):
            with self.subTest(populated=populated):
                executor = MigrationExecutor(connection)
                executor.migrate(self.before)
                apps = executor.loader.project_state(self.before).apps
                run_model = apps.get_model("ai_assistant", "AgentExecutionRun")
                if populated:
                    old_run = run_model.objects.create(status="PENDING", worker_job_id="job-test")
                    SystemSettings.objects.update_or_create(pk=1, defaults={"worker_host": "example.org"})
                else:
                    run_model.objects.all().delete()
                    SystemSettings.objects.all().delete()

                run_table = run_model._meta.db_table
                settings_table = SystemSettings._meta.db_table
                old_columns = self.columns(run_table)
                settings_columns = self.columns(settings_table)
                MigrationExecutor(connection).migrate(self.after)
                new_columns = self.columns(run_table)
                self.assertEqual(set(new_columns) - set(old_columns), {"worker_id", "worktree_path"})
                self.assertEqual({name: new_columns[name] for name in old_columns}, old_columns)
                self.assertEqual(self.columns(settings_table), settings_columns)
                self.assertFalse(Worker.objects.exists())
                self.assertFalse(WorkerQueueEntry.objects.exists())
                if populated:
                    run = AgentExecutionRun.objects.defer("audit").get(pk=old_run.pk)  # Spalte aus 0046
                    self.assertEqual(run.status, "PENDING")
                    self.assertEqual(run.worker_job_id, "job-test")
                    self.assertIsNone(run.worker_id)
                    self.assertIsNone(run.worktree_path)
                    self.assertEqual(SystemSettings.objects.get(pk=1).worker_host, "example.org")

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
