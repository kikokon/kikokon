"""TW-207: Flyway-Deploy-Schritt für die lokale Oracle-Testdatenbank – verbindliche DB-Vorprüfung per JDBC im
Testnetz, getrennter Migrationsbenutzer, Sperre je DB-Ziel, Schema-Version am Release. Oracle/SQLcl sind gemockt."""
import json
import re
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from config.test_client import ApiReader

from apps.projects import container, db_precheck, services_container
from apps.projects.container_runtime import RemoteResult
from apps.projects.models import ReleaseStageDeployment
from apps.projects.models_container import ContainerJob, MigrationLock
from apps.projects.tests_container_stage import DB_PASSWORD, REF1, REF2, SHA2, ContainerStageTests, FakeHost

MIG_PASSWORD = "Mig-Geheim-77"
TOOL = "container-registry.oracle.com/database/sqlcl@sha256:" + "a" * 64
FLYWAY = "/opt/flyway/flyway -locations=filesystem:/app/db/migration migrate"
_CONNECT = re.compile(r'^CONNECT (\w+)/"(.*)"@//([^:]+):(\d+)/(\S+)$', re.M)


class FakeOracleHost(FakeHost):
    """FakeHost plus lokale Oracle Free im Testnetz, erreichbar nur über SQLcl-Einmalcontainer (stdin-Skript)."""

    def __init__(self, runtime="docker"):
        super().__init__(runtime)
        self.users = {"PILOT_MIG": MIG_PASSWORD, "PILOT": MIG_PASSWORD}
        self.schemas = {"PILOT"}
        self.service, self.con_name, self.db_name = "freepdb1", "FREEPDB1", "FREE"
        self.privs = ["CREATE SESSION", "CREATE ANY TABLE", "ALTER ANY TABLE", "CREATE ANY INDEX", "CREATE ANY SEQUENCE",
                      "CREATE ANY VIEW", "CREATE ANY PROCEDURE", "SELECT ANY TABLE", "INSERT ANY TABLE",
                      "UPDATE ANY TABLE", "DELETE ANY TABLE", "LOCK ANY TABLE"]
        self.quota = "USERS|-1"
        self.version = "2"
        self.failed_version = ""
        self.tool_runs = []
        self.flyway_runs = 0

    def __call__(self, command, stdin=None, timeout=60):
        if " run --rm -i " in command:
            self.commands.append(command)
            self.tool_runs.append(command)
            return self._sql(stdin or "")
        if " run --rm " in command and "--entrypoint /opt/flyway/flyway" in command:
            self.commands.append(command)
            self.flyway_runs += 1
            if self.fail_flyway:
                self.failed_version = "3|add column"
                return RemoteResult(1, "ERROR: Migration V3__add_column.sql failed\nORA-00904: invalid identifier")
            self.version = "3"
            return RemoteResult(0, 'Successfully applied 1 migration to schema "PILOT", now at version v3')
        return super().__call__(command, stdin, timeout)

    def _sql(self, script):
        m = _CONNECT.search(script)
        user, password, host = m.group(1), m.group(2), m.group(3)
        if host != "oracle-test":
            return RemoteResult(4, "IO-01001: Netzwerkadapter konnte keine Verbindung herstellen")
        if self.users.get(user) != password:
            return RemoteResult(3, "ORA-01017: invalid username/password; logon denied")
        out = ["TW|CONNECTED|1"]
        if "TW|SCHEMA_VERSION|" in script:
            out.append(f"TW|SCHEMA_VERSION|{self.version}")
            if self.failed_version:
                out.append(f"TW|FAILED_VERSION|{self.failed_version}")
            return RemoteResult(0, "\n".join(out))
        schema = re.search(r"username = '(\w+)'", script).group(1)
        exists = schema in self.schemas
        out += [f"TW|DB_NAME|{self.db_name}", f"TW|SERVICE|{self.service}", f"TW|CON_NAME|{self.con_name}",
                f"TW|SESSION_USER|{user}", f"TW|SCHEMA_EXISTS|{1 if exists else 0}",
                f"TW|CURRENT_SCHEMA|{schema if exists else user}"]
        out += [f"TW|PRIV|{p}" for p in self.privs]
        out.append(f"TW|QUOTA|{self.quota}")
        return RemoteResult(0, "\n".join(out))


@override_settings(REGISTRY_ALLOWED_HOSTS=["container-registry.oracle.com", "registry"])
class FlywayStageTests(ContainerStageTests):
    client_class = ApiReader

    """Erbt Aufbau (Projekt, Test-/Prod-Stage, Release) von TW-205 – die TW-205-Tests laufen dort, nicht hier."""

    def setUp(self):
        super().setUp()
        self.host = FakeOracleHost()
        for stage in (self.test, self.prod):
            container.update_config(stage, {
                "migrate_command": FLYWAY, "db_migration_user": "pilot_mig", "db_expected_service": "FREEPDB1",
                "db_schema": "pilot", "db_tool_image": TOOL,
            })
            container.store_secrets(stage, migration_password=MIG_PASSWORD)

    # ------------------------------------------------------------------ erfolgreicher Testdeploy
    def test_precheck_passes_and_flyway_records_schema_version_at_release(self):
        job = self._deploy_test()
        self.assertEqual(job.status, "DONE", job.message)
        steps = {s["step"]: s for s in job.steps}
        self.assertEqual((steps["db_check"]["status"], steps["flyway"]["status"]), ("DONE", "DONE"))
        self.assertEqual((job.migration_status, job.schema_version), ("DONE", "3"))
        self.assertTrue(job.db_check["ok"])
        self.assertEqual({c["check"] for c in job.db_check["checks"]},
                         {"connect", "service", "user", "schema", "current_schema", "privileges", "quota"})
        # Vorprüfung und Versionsabfrage: SQLcl im internen Testnetz, Skript nur über stdin
        self.assertEqual(len(self.host.tool_runs), 2)
        for cmd in self.host.tool_runs:
            self.assertIn("--network tw-test", cmd)
            self.assertIn(TOOL, cmd)
        self.assertFalse(any(MIG_PASSWORD in c or DB_PASSWORD in c for c in self.host.commands))
        # Migrationsbenutzer nur im Flyway-Lauf, Laufzeitbenutzer nur im App-Container
        env_files = [s for s in self.host.stdin if s.startswith("APP_MODE=")]
        flyway_env = next(e for e in env_files if "FLYWAY_USER=" in e)
        app_env = next(e for e in env_files if "APP_DB_USER=" in e)
        self.assertIn("FLYWAY_USER=PILOT_MIG", flyway_env)
        self.assertIn(f"FLYWAY_PASSWORD={MIG_PASSWORD}", flyway_env)
        self.assertIn("FLYWAY_DEFAULT_SCHEMA=PILOT", flyway_env)
        self.assertNotIn(DB_PASSWORD, flyway_env)
        self.assertNotIn(MIG_PASSWORD, app_env)
        self.assertNotIn(MIG_PASSWORD, json.dumps(services_container.serialize(job), default=str))
        # Release-Nachweis und Stand der Stage
        dep = ReleaseStageDeployment.objects.get(stage=self.test)
        self.assertEqual((dep.image_refs["migration"], dep.image_refs["schema-version"]), ("DONE", "3"))
        self.assertEqual(container.get_config(self.test).db_schema_version, "3")
        self.assertFalse(MigrationLock.objects.exists())
        res = self.client.get(f"/api/v1/container/releases/{self.rel.id}/jobs")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()[0]["schema_version"], "3")

    def test_check_job_runs_readonly_precheck_without_migration(self):
        services_container.start(self.test, "CHECK")
        job = self._run()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertEqual([s["step"] for s in job.steps], ["connect", "db_check"])
        self.assertEqual(self.host.flyway_runs, 0)
        script = self.host.stdin[-1] if self.host.stdin else ""
        self.assertNotIn("migrate", script.lower())

    def test_only_approved_digest_pinned_tool_images_can_be_configured(self):
        url = f"/api/v1/container/stages/{self.test.id}"
        for image in (
            TOOL.replace("container-registry.oracle.com", "evil.example.org"),
            TOOL.replace("container-registry.oracle.com", "container-registry.oracle.com.evil.example.org"),
            TOOL.replace("container-registry.oracle.com", "container-registry.oracle.com:8443"),
            TOOL.replace("container-registry.oracle.com", "registry"),
            TOOL.split("@")[0] + ":latest",
            TOOL.split("@")[0],
        ):
            with self.subTest(image=image):
                res = self.client.put(url, data=json.dumps({"db_tool_image": image}), content_type="application/json")
                self.assertEqual(res.status_code, 400)
                self.assertEqual(container.get_config(self.test).db_tool_image, TOOL)
        res = self.client.put(url, data=json.dumps({"db_tool_image": TOOL}), content_type="application/json")
        self.assertEqual(res.status_code, 200)

    def test_existing_unapproved_tool_image_is_blocked_in_check_and_deploy(self):
        config = container.get_config(self.test)
        config.db_tool_image = TOOL.replace("container-registry.oracle.com", "evil.example.org")
        config.save(update_fields=["db_tool_image"])
        services_container.start(self.test, "CHECK")
        check = self._run()
        self.assertEqual((check.status, check.failed_step), ("FAILED", "db_check"))
        job = self._deploy_test()
        self.assertEqual((job.status, job.failed_step, job.migration_status), ("FAILED", "db_check", "BLOCKED"))
        self.assertEqual((self.host.tool_runs, self.host.flyway_runs), ([], 0))
        self.assertFalse(any(MIG_PASSWORD in s for s in self.host.stdin))

    def test_revoked_tool_registry_is_blocked_at_execution(self):
        services_container.start(self.test, "CHECK")
        with override_settings(REGISTRY_ALLOWED_HOSTS=[]):
            job = self._run()
        self.assertEqual((job.status, job.failed_step), ("FAILED", "db_check"))
        self.assertEqual(self.host.tool_runs, [])

    def test_unapproved_migration_image_never_receives_credentials(self):
        ref = "evil.example.org/org/app@" + REF1.split("@")[1]
        job = self._deploy_test(ref=ref)
        self.assertEqual(job.status, "FAILED")
        self.assertIn("freigegeben", job.message)
        self.assertEqual(self.host.flyway_runs, 0)
        self.assertFalse(any("FLYWAY_PASSWORD=" in s for s in self.host.stdin))

    # ------------------------------------------------------------------ Abnahme: abweichendes Schema stoppt vor Flyway
    def test_wrong_expected_schema_stops_before_flyway_and_keeps_running_container(self):
        first = self._deploy_test()
        self.assertEqual(first.status, "DONE", first.message)
        self.host.flyway_runs = 0
        container.update_config(self.test, {"db_schema": "PILOT_ANDERS"})
        with patch("apps.projects.services_apex.tasks_for_commit", return_value=[self._task()]):
            job = self._deploy_test(ref=REF2, commit=SHA2)
        self.assertEqual((job.status, job.failed_step, job.migration_status), ("FAILED", "db_check", "BLOCKED"))
        self.assertEqual(job.db_check["failed"], "schema")
        self.assertIn("PILOT_ANDERS", job.message)
        self.assertEqual(self.host.flyway_runs, 0)
        self.assertEqual(self.host.running_image("jakarta-test"), REF1)
        self.assertFalse(job.restored_previous)
        self.assertEqual(container.get_config(self.test).current_image_ref, REF1)
        self.assertEqual(job.diagnosis["db_check_failed"], "schema")
        from apps.collaboration.models import Comment

        comment = Comment.objects.get(agent_name="container")
        self.assertIn("DB-Vorprüfung", comment.content)
        self.assertIn("✗ Schema vorhanden", comment.content)
        self.assertNotIn(MIG_PASSWORD, comment.content)

    def test_wrong_target_service_is_rejected(self):
        self.host.service, self.host.con_name = "apextest_tp", "APEXTEST"
        job = self._deploy_test()
        self.assertEqual(job.db_check["failed"], "service")
        self.assertIn("Falsches Ziel", job.message)
        self.assertEqual(self.host.flyway_runs, 0)

    def test_missing_privilege_and_quota_are_reported(self):
        self.host.privs.remove("CREATE ANY TABLE")
        job = self._deploy_test()
        self.assertEqual(job.db_check["failed"], "privileges")
        self.assertIn("CREATE ANY TABLE", job.message)
        self.host.privs.append("CREATE ANY TABLE")
        self.host.quota = "USERS|0"
        job = self._deploy_test()
        self.assertEqual(job.db_check["failed"], "quota")
        self.assertEqual(self.host.flyway_runs, 0)

    def test_wrong_password_reports_sanitized_ora_error(self):
        self.host.users["PILOT_MIG"] = "anders"
        job = self._deploy_test()
        self.assertEqual(job.db_check["failed"], "connect")
        self.assertIn("ORA-01017", job.message)
        self.assertNotIn(MIG_PASSWORD, json.dumps(services_container.serialize(job), default=str))

    def test_missing_targets_and_shared_user_block_before_db_contact(self):
        container.update_config(self.test, {"db_migration_user": "PILOT_APP", "db_expected_service": ""})
        self.assertIn("erwarteter DB-Service", container.stage_status(self.test)["db_check_missing"])
        job = self._deploy_test()
        self.assertEqual((job.failed_step, job.db_check["failed"]), ("db_check", "settings"))
        self.assertIn("≠ Laufzeitbenutzer", job.message)
        self.assertEqual(self.host.tool_runs, [])

    # ------------------------------------------------------------------ Fehlerhafte Migration
    def test_failed_migration_halts_switch_and_is_visible_at_release(self):
        first = self._deploy_test()
        self.assertEqual(first.status, "DONE", first.message)
        self.host.fail_flyway = True
        job = self._deploy_test(ref=REF2, commit=SHA2)
        self.assertEqual((job.status, job.failed_step, job.migration_status), ("FAILED", "flyway", "FAILED"))
        self.assertEqual(job.schema_version, "3")
        self.assertIn("3 – add column", job.message)
        self.assertIn("Image-Rollback", job.message)
        self.assertEqual(self.host.running_image("jakarta-test"), REF1)
        self.assertFalse(any(REF2 in c for c in self.host.commands if " run --detach" in c))
        self.assertIn("ORA-00904", job.diagnosis["log_excerpt"])
        res = self.client.get(f"/api/v1/container/releases/{self.rel.id}/jobs")
        latest = res.json()[0]
        self.assertEqual((latest["migration_status"], latest["failed_step"]), ("FAILED", "flyway"))
        self.assertIn("nicht grün", services_container.tested_image(self.rel)["reason"])

    def test_rollback_skips_migration(self):
        self._deploy_test()
        self._deploy_test(ref=REF2, commit=SHA2)
        self.host.flyway_runs = 0
        services_container.start(self.test, "ROLLBACK")
        job = self._run()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertEqual((job.migration_status, self.host.flyway_runs), ("SKIPPED", 0))

    # ------------------------------------------------------------------ Sperre je DB-Ziel
    def test_parallel_migration_on_same_target_is_blocked(self):
        other = ContainerJob.objects.create(stage=self.prod, kind="DEPLOY", status="RUNNING")
        target = "oracle-test:1521/freepdb1/pilot"
        MigrationLock.objects.create(target=target, job_id=other.id, stage_name="worker-prod")
        job = self._deploy_test()
        self.assertEqual(job.db_check["failed"], "lock")
        self.assertIn("worker-prod", job.message)
        self.assertEqual((self.host.tool_runs, self.host.flyway_runs), ([], 0))
        # Lauf beendet → verwaiste Sperre fällt weg
        ContainerJob.objects.filter(pk=other.pk).update(status="FAILED")
        job = self._deploy_test()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertFalse(MigrationLock.objects.exists())

    def test_validation_of_db_targets(self):
        url = f"/api/v1/container/stages/{self.test.id}"
        for payload in ({"db_schema": "PILOT'; DROP USER X"}, {"db_migration_user": "a b"},
                        {"db_required_privileges": ["CREATE TABLE; --"]}, {"db_tool_image": "sqlcl; rm -rf /"},
                        {"env_vars": {"FLYWAY_PASSWORD": "x"}}):
            res = self.client.put(url, data=json.dumps(payload), content_type="application/json")
            self.assertEqual(res.status_code, 400, payload)
        res = self.client.post(f"/api/v1/container/stages/{self.test.id}/secrets", data={"migration_password": 'a"b'})
        self.assertEqual(res.status_code, 400)
        res = self.client.get(url)
        data = res.json()
        self.assertTrue(data["db_migration_password_set"])
        self.assertEqual((data["db_schema"], data["db_migration_user"], data["db_check_missing"]), ("PILOT", "PILOT_MIG", ""))
        self.assertIn("CREATE ANY TABLE", data["db_required_privileges_effective"])
        self.assertNotIn(MIG_PASSWORD, res.content.decode())


# Die geerbten TW-205-Tests laufen bereits in tests_container_stage; hier nur die TW-207-Fälle ausführen.
for _name in [n for n in dir(ContainerStageTests) if n.startswith("test_")]:
    if _name not in FlywayStageTests.__dict__:
        setattr(FlywayStageTests, _name, None)


class PrecheckUnitTests(SimpleTestCase):
    EXPECTED = {"host": "oracle-test", "port": 1521, "url_service": "FREEPDB1", "service": "FREEPDB1",
                "user": "PILOT_MIG", "schema": "PILOT", "privileges": ["CREATE SESSION"]}

    def _out(self, quota):
        return "\n".join(["TW|CONNECTED|1", "TW|SERVICE|FREEPDB1", "TW|SESSION_USER|PILOT_MIG", "TW|SCHEMA_EXISTS|1",
                          "TW|CURRENT_SCHEMA|PILOT", "TW|PRIV|CREATE SESSION", f"TW|QUOTA|{quota}"])

    def test_quota_variants(self):
        self.assertTrue(db_precheck.evaluate(self._out("USERS|-1"), 0, self.EXPECTED)["ok"])
        self.assertTrue(db_precheck.evaluate(self._out("USERS|104857600"), 0, self.EXPECTED)["ok"])
        res = db_precheck.evaluate(self._out("?|ERR"), 0, self.EXPECTED)
        self.assertEqual(res["failed"], "quota")
        self.assertIn("DBA_TS_QUOTAS", res["checks"][-1]["detail"])

    def test_owner_with_unlimited_tablespace(self):
        expected = {**self.EXPECTED, "user": "PILOT"}
        out = self._out("USERS|0").replace("SESSION_USER|PILOT_MIG", "SESSION_USER|PILOT") + "\nTW|PRIV|UNLIMITED TABLESPACE"
        self.assertTrue(db_precheck.evaluate(out, 0, expected)["ok"])

    def test_scripts_are_readonly_and_reject_quotes(self):
        script = db_precheck.precheck_script(self.EXPECTED, "pw")
        for word in ("GRANT ", "REVOKE ", "CREATE ", "DROP ", "INSERT ", "UPDATE ", "DELETE "):
            self.assertNotIn(word, script.upper())
        self.assertIn('CONNECT PILOT_MIG/"pw"@//oracle-test:1521/FREEPDB1', script)
        with self.assertRaises(ValueError):
            db_precheck.precheck_script(self.EXPECTED, 'p"w')
        self.assertIn('PILOT."flyway_schema_history"', db_precheck.version_script(self.EXPECTED, "pw"))

    def test_version_from_flyway_output(self):
        self.assertEqual(db_precheck.version_from_flyway_output('applied 2 migrations to schema "P", now at version v1.4'), "1.4")
        self.assertEqual(db_precheck.version_from_flyway_output('Current version of schema "PILOT": 7'), "7")
        self.assertEqual(db_precheck.version_from_flyway_output('{"targetSchemaVersion": "12", "success": true}'), "12")
        self.assertEqual(db_precheck.version_from_flyway_output("nichts"), "")

    def test_lock_target(self):
        self.assertEqual(db_precheck.lock_target(self.EXPECTED), "oracle-test:1521/freepdb1/pilot")
