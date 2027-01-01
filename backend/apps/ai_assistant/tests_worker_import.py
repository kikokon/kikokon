import os
import secrets
from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from apps.projects import secret_box
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings

from .models import Worker
from .worker_service import get_worker_token


@override_settings(
    WORKER_HOST="example.org", WORKER_PORT=8123, WORKER_BROADCAST="", WOL_ENABLED=True,
    SECRETS_KEY_FILE_ONLY=False, KIKOKON_SECRETS_KEY_FILE="",
)
class WorkerImportTests(TransactionTestCase):
    def setUp(self):
        self.token = secrets.token_urlsafe()
        self.mac = secrets.token_bytes(6).hex(":")
        self.enterContext(override_settings(WORKER_TOKEN=self.token, WORKER_MAC=self.mac))
        self.enterContext(patch.dict(os.environ, {"KIKOKON_SECRETS_KEY": secrets.token_urlsafe()}, clear=True))

    def migrate(self):
        migration = import_module("apps.ai_assistant.migrations.0032_import_legacy_worker")
        with connection.schema_editor() as editor:
            migration.import_legacy_worker(apps, editor)

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_import_preserves_legacy_configuration(self):
        self.addCleanup(self.restore_schema)
        MigrationExecutor(connection).migrate([("ai_assistant", "0031_worker_models")])
        host = "worker.example.org"
        SystemSettings.objects.update_or_create(pk=1, defaults={"worker_host": host})
        project = Project.objects.create(name="Test", repo_path="repos/test")

        MigrationExecutor(connection).migrate([("ai_assistant", "0032_import_legacy_worker")])

        historical = MigrationExecutor(connection).loader.project_state([("ai_assistant", "0032_import_legacy_worker")])
        worker = historical.apps.get_model("ai_assistant", "Worker").objects.get()
        self.assertEqual(worker.position, 1)
        self.assertEqual(worker.address, f"http://{host}:8123")
        self.assertEqual(secret_box.decrypt_text(worker.token_enc), self.token)
        self.assertNotIn(self.token, worker.token_enc)
        self.assertIsNotNone(worker.token_set_at)
        self.assertEqual(worker.wol_mac, self.mac)
        self.assertIsNone(worker.wol_broadcast)
        self.assertEqual(worker.repo_root, "")
        project.refresh_from_db()
        self.assertEqual(project.repo_path, "repos/test")
        self.assertEqual(SystemSettings.objects.get(pk=1).worker_host, host)
        self.assertEqual(get_worker_token(), self.token)

    def test_second_run_preserves_first_worker(self):
        SystemSettings.objects.all().delete()
        with patch.dict(os.environ, WORKER_HOST="worker.example.org"):
            self.migrate()
        first = Worker.objects.get()
        self.assertEqual(first.address, "http://worker.example.org:8123")

        with override_settings(WORKER_TOKEN=secrets.token_urlsafe()):
            self.migrate()

        worker = Worker.objects.get()
        self.assertEqual(worker.pk, first.pk)
        self.assertEqual(worker.token_enc, first.token_enc)
        self.assertEqual(worker.address, first.address)

    @override_settings(WORKER_HOST="")
    def test_no_host_skips_import(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"worker_host": "  "})
        self.migrate()
        self.assertFalse(Worker.objects.exists())

    def test_missing_or_short_key_preserves_legacy_token(self):
        for key in ("", secrets.token_hex(8)):
            with self.subTest(key_length=len(key)), patch.dict(os.environ, KIKOKON_SECRETS_KEY=key):
                with self.assertLogs("kikokon.migrations", level="WARNING") as logs:
                    self.migrate()

                worker = Worker.objects.get()
                self.assertEqual(worker.address, "http://example.org:8123")
                self.assertEqual(worker.token_enc, "")
                self.assertIsNone(worker.token_set_at)
                self.assertEqual(get_worker_token(), self.token)
                self.assertIn("WORKER_TOKEN", logs.output[0])
                self.assertNotIn(self.token, "\n".join(logs.output))
                worker.delete()

    def test_invalid_broadcast_skips_only_broadcast(self):
        broadcast = "broadcast.example.org"
        with patch.dict(os.environ, WORKER_BROADCAST=broadcast):
            with self.assertLogs("kikokon.migrations", level="WARNING") as logs:
                self.migrate()

        worker = Worker.objects.get()
        self.assertIsNone(worker.wol_broadcast)
        self.assertEqual(worker.address, "http://example.org:8123")
        self.assertEqual(worker.get_token(), self.token)
        self.assertIn("WORKER_BROADCAST", logs.output[0])
        self.assertNotIn(broadcast, logs.output[0])

    def test_invalid_mac_skips_only_mac(self):
        for mac in (self.mac + ":00", "zz" + self.mac[2:], self.mac.replace(":", "-", 1)):
            with self.subTest(mac=mac), patch.dict(os.environ, WORKER_MAC=mac):
                with self.assertLogs("kikokon.migrations", level="WARNING") as logs:
                    self.migrate()

                worker = Worker.objects.get()
                self.assertEqual(worker.wol_mac, "")
                self.assertIn("WORKER_MAC", logs.output[0])
                self.assertNotIn(mac, logs.output[0])
                worker.delete()

    def test_host_with_port_skips_import(self):
        host = "worker.example.org:9000"
        settings, _ = SystemSettings.objects.update_or_create(pk=1, defaults={"worker_host": host})
        with self.assertLogs("kikokon.migrations", level="WARNING") as logs:
            self.migrate()

        self.assertFalse(Worker.objects.exists())
        settings.refresh_from_db()
        self.assertEqual(settings.worker_host, host)
        self.assertIn("worker_host", logs.output[0])
        self.assertNotIn(host, logs.output[0])

    def test_environment_token_fallback_and_hyphenated_mac(self):
        mac = self.mac.replace(":", "-")
        with override_settings(WORKER_TOKEN=" "), patch.dict(os.environ, WORKER_TOKEN=self.token, WORKER_MAC=mac):
            self.migrate()

        worker = Worker.objects.get()
        self.assertEqual(worker.get_token(), self.token)
        self.assertEqual(worker.wol_mac, mac)
