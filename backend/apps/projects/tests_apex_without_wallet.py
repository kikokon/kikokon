"""APEX-Stage ohne Wallet (z. B. lokale Oracle Free auf dem Worker) und Smoke-Test über http im LAN."""
import base64
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from apps.projects import apex, secret_box
from apps.projects.apex_fields import is_ezconnect, validate_tns_alias
from apps.projects.models import Project, ProjectStage
from apps.projects.tests_apex_stage import KEY, make_wallet

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


def _load(name: str, filename: str, modules=None):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules or {}):
        spec.loader.exec_module(mod)
    return mod


class EzconnectFieldTests(SimpleTestCase):
    def test_accepts_host_port_service_and_tns_alias(self):
        for value in ("127.0.0.1:1522/FREEPDB1", "//localhost:1521/freepdb1", "apextest_low"):
            with self.subTest(value=value):
                self.assertEqual(validate_tns_alias(value), value)
        self.assertTrue(is_ezconnect("127.0.0.1:1522/FREEPDB1"))
        self.assertFalse(is_ezconnect("apextest_low"))

    def test_rejects_injection_and_bad_ports(self):
        for value in ("127.0.0.1:0/FREEPDB1", "127.0.0.1:99999/FREEPDB1", "host:1521/svc;drop", "a b:1/x",
                      "127.0.0.1:1522/FREE PDB1", 'h:1521/"x"'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_tns_alias(value)


@patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
class StageWithoutWalletTests(TestCase):
    def setUp(self):
        project = Project.objects.create(name="Demo-App")
        self.stage = ProjectStage.objects.create(
            project=project, name="apexdev", role="TEST", deploy_kind="apex", apex_tns_alias="127.0.0.1:1522/FREEPDB1",
            apex_db_user="TW_DEV", apex_app_id=100, apex_workspace="TW_DEV", apex_parsing_schema="TW_DEV",
        )

    def test_wallet_is_not_required_and_not_sent(self):
        self.assertEqual(apex.missing_settings(self.stage), ["DB-Passwort"])
        apex.store_credentials(self.stage, db_password="Pw-Geheim-1")
        self.assertEqual(apex.missing_settings(self.stage), [])
        status = apex.stage_status(self.stage)
        self.assertTrue(status["ready"])
        self.assertTrue(status["without_wallet"])
        payload = apex.connection_payload(self.stage)
        self.assertEqual(payload, {"tns_alias": "127.0.0.1:1522/FREEPDB1", "db_user": "TW_DEV", "db_password": "Pw-Geheim-1"})

    def test_cloud_stage_still_needs_wallet(self):
        self.stage.apex_tns_alias = "apextest_low"
        self.stage.save()
        self.assertIn("Wallet", apex.missing_settings(self.stage))
        apex.store_credentials(self.stage, db_password="Pw-Geheim-1", wallet_bytes=make_wallet(), wallet_filename="w.zip")
        self.assertIn("wallet_zip_b64", apex.connection_payload(self.stage))

    def test_wallet_upload_keeps_ezconnect(self):
        apex.store_credentials(self.stage, db_password="Pw-Geheim-1", wallet_bytes=make_wallet(), wallet_filename="w.zip")
        self.stage.refresh_from_db()
        self.assertEqual(self.stage.apex_tns_alias, "127.0.0.1:1522/FREEPDB1")


class WorkerConnectionWithoutWalletTests(SimpleTestCase):
    def setUp(self):
        self.mod = _load("imac_worker_apex_routes_nowallet", "imac_worker_apex_routes.py")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _conn(self, alias, **extra):
        return {"connection": {"tns_alias": alias, "db_user": "TW_DEV", "db_password": "Pw-Geheim-1", **extra}}

    def test_local_host_connects_without_cloudconfig(self):
        with patch.dict(os.environ, {"TW_APEX_DB_HOSTS": ""}):
            conn = self.mod._connection(self._conn("127.0.0.1:1522/FREEPDB1"))
        lines = self.mod._connect_lines(conn, Path(self.tmp.name))
        self.assertFalse(any("cloudconfig" in line for line in lines))
        self.assertIn('connect TW_DEV/"Pw-Geheim-1"@//127.0.0.1:1522/FREEPDB1', lines)
        self.assertFalse((Path(self.tmp.name) / "wallet.zip").exists())

    def test_foreign_host_needs_local_approval(self):
        with patch.dict(os.environ, {"TW_APEX_DB_HOSTS": ""}):
            with self.assertRaises(self.mod.ApexInputError):
                self.mod._connection(self._conn("db.example.org:1521/FREEPDB1"))
        with patch.dict(os.environ, {"TW_APEX_DB_HOSTS": "db.example.org"}):
            self.assertEqual(self.mod._connection(self._conn("db.example.org:1521/FREEPDB1"))["alias"],
                             "//db.example.org:1521/FREEPDB1")

    def test_wallet_alias_still_requires_wallet(self):
        with self.assertRaises(self.mod.ApexInputError):
            self.mod._connection(self._conn("apextest_low"))
        conn = self.mod._connection(self._conn("apextest_low", wallet_zip_b64=base64.b64encode(make_wallet()).decode()))
        lines = self.mod._connect_lines(conn, Path(self.tmp.name))
        self.assertTrue(any(line.startswith("set cloudconfig") for line in lines))


class SmokeHttpHostTests(SimpleTestCase):
    def _smoke(self, env):
        with patch.dict(os.environ, env):
            destinations = _load("imac_worker_destinations", "imac_worker_destinations.py")
            smoke = _load("apex_smoke_http_test", "imac_worker_apex_smoke.py", {"imac_worker_destinations": destinations})
        return smoke

    def test_http_only_for_listed_and_allowed_hosts(self):
        base = "http://192.0.2.183:8181/ords/r/tw_dev/demo-app/"
        env = {"TW_SMOKE_ALLOWED_HOSTS": "192.0.2.183", "TW_SMOKE_HTTP_HOSTS": "192.0.2.183", "FORGEJO_BASE_URL": ""}
        smoke = self._smoke(env)
        with patch.dict(os.environ, env):
            self.assertEqual(smoke.Session(base).origin, "http://192.0.2.183:8181")
        for other in ({**env, "TW_SMOKE_HTTP_HOSTS": ""}, {**env, "TW_SMOKE_ALLOWED_HOSTS": "other.example.org"}):
            with self.subTest(env=other), patch.dict(os.environ, other):
                with self.assertRaises(smoke.SmokeError):
                    smoke.Session(base)

    def test_https_unchanged(self):
        env = {"TW_SMOKE_ALLOWED_HOSTS": "stage.example.org", "TW_SMOKE_HTTP_HOSTS": "", "FORGEJO_BASE_URL": ""}
        smoke = self._smoke(env)
        with patch.dict(os.environ, env):
            self.assertEqual(smoke.Session("https://stage.example.org/ords/r/ws/app/").origin, "https://stage.example.org")
            with self.assertRaises(smoke.SmokeError):
                smoke.Session("http://stage.example.org/ords/r/ws/app/")
