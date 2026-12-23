"""TW-269: Container-Stage – DB-Vorprüfung/Flyway mit Wallet (TNS-Alias), Port nur auf 127.0.0.1, Registry je Stage.
SSH, Podman/Docker, SQLcl und Registry sind gemockt; Zugangsdaten sind Testplatzhalter."""
import json
import re
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from apps.cicd.release_images import resolve_release_images
from apps.projects import container, container_fields, db_precheck, services_container
from apps.projects.container_runtime import ContainerRuntime, RemoteResult
from apps.projects.models_container import ContainerJob, ContainerStageConfig
from apps.projects.services_release_deploy import deploy_release
from apps.projects.tests_apex_stage import make_wallet
from apps.projects.tests_container_stage import DIGEST1, REF1, ContainerStageTests
from apps.projects.tests_flyway_stage import FLYWAY, MIG_PASSWORD, TOOL, FakeOracleHost

TNS_URL = "jdbc:oracle:thin:@pilot_low?TNS_ADMIN=/opt/tw-wallet"
_CONNECT_TNS = re.compile(r'^CONNECT (\w+)/"(.*)"@([A-Za-z][\w.\-]*)$', re.M)
REGISTRY_TOKEN = "registry-platzhalter-123"


class FakeAtpHost(FakeOracleHost):
    """ATP hinter Wallet: Anmeldung nur über TNS-Alias und nur, wenn das Wallet im Prüfcontainer unter TNS_ADMIN liegt."""

    def __init__(self):
        super().__init__("podman")
        self.service, self.con_name, self.db_name = "pilot_low.adb.oraclecloud.com", "PILOTDB", "PILOTDB"

    def _sql(self, script):
        cmd = self.tool_runs[-1]
        m = _CONNECT_TNS.search(script)
        if not m:
            return RemoteResult(4, "TNS-12154: Bezeichner konnte nicht aufgelöst werden")
        if "--env TNS_ADMIN=/opt/tw-wallet" not in cmd or not re.search(r"--volume \S+-wallet:/opt/tw-wallet:ro", cmd):
            return RemoteResult(4, "TNS-12154: TNS_ADMIN/Wallet fehlt")
        if m.group(3) != "pilot_low":
            return RemoteResult(4, "TNS-12154: Alias unbekannt")
        return super()._sql(script.replace(m.group(0), f'CONNECT {m.group(1)}/"{m.group(2)}"@//oracle-test:1521/x'))


@override_settings(REGISTRY_ALLOWED_HOSTS=["container-registry.oracle.com"])
class WalletPrecheckTests(ContainerStageTests):
    """Punkt 1: DB-Vorprüfung und Flyway mit TNS-Alias und eingebundenem Wallet; Sollwert-Vergleich unverändert."""

    def setUp(self):
        super().setUp()
        self.host = FakeAtpHost()
        container.update_config(self.test, {
            "runtime": "podman", "db_jdbc_url": TNS_URL, "migrate_command": FLYWAY, "db_migration_user": "pilot_mig",
            "db_expected_service": "pilot_low.adb.oraclecloud.com", "db_schema": "pilot", "db_tool_image": TOOL,
        })
        container.store_secrets(self.test, migration_password=MIG_PASSWORD, wallet_bytes=make_wallet(), wallet_filename="Wallet_PILOT.zip")

    def test_expected_values_accept_tns_alias_with_wallet(self):
        expected = db_precheck.expected_values(container.get_config(self.test))
        self.assertEqual((expected["tns_alias"], expected["host"], expected["url_service"]), ("pilot_low", "", ""))
        self.assertEqual(db_precheck.lock_target(expected), "tns:pilot_low/pilot_low.adb.oraclecloud.com/pilot")
        self.assertIn('CONNECT PILOT_MIG/"pw"@pilot_low\n', db_precheck.precheck_script(expected, "pw"))
        self.assertEqual(container.stage_status(self.test)["db_check_missing"], "")

    def test_deploy_with_wallet_runs_precheck_and_flyway(self):
        job = self._deploy_test()
        self.assertEqual(job.status, "DONE", job.message)
        steps = {s["step"]: s for s in job.steps}
        self.assertEqual((steps["db_check"]["status"], steps["flyway"]["status"]), ("DONE", "DONE"))
        self.assertIn("TNS-Alias pilot_low (Wallet)", steps["db_check"]["message"])
        self.assertTrue(job.db_check["ok"])
        self.assertEqual((job.migration_status, job.schema_version), ("DONE", "3"))
        # Prüf- und Versionscontainer: Wallet read-only, TNS_ADMIN gesetzt, Passwort nur über stdin
        self.assertEqual(len(self.host.tool_runs), 2)
        for cmd in self.host.tool_runs:
            self.assertIn("jakarta-test-wallet:/opt/tw-wallet:ro", cmd)
            self.assertNotIn(MIG_PASSWORD, cmd)
        flyway = next(c for c in self.host.commands if "--entrypoint /opt/flyway/flyway" in c)
        self.assertIn("jakarta-test-wallet:/opt/tw-wallet:ro", flyway)
        flyway_env = next(e for e in self.host.stdin if "FLYWAY_USER=" in e)
        self.assertIn(f"FLYWAY_URL={TNS_URL}", flyway_env)
        self.assertIn("TNS_ADMIN=/opt/tw-wallet", flyway_env)
        self.assertNotIn(MIG_PASSWORD, json.dumps(services_container.serialize(job), default=str))

    def test_check_uses_own_wallet_dir_and_keeps_running_container_wallet(self):
        services_container.start(self.test, "CHECK")
        job = self._run()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertEqual(self.host.flyway_runs, 0)
        self.assertIn("jakarta-test-dbcheck-wallet:/opt/tw-wallet:ro", self.host.tool_runs[-1])
        writes = [c for c in self.host.commands if c.startswith("umask 077") and "wallet" in c]
        self.assertTrue(writes and all("jakarta-test-dbcheck-wallet" in c for c in writes))

    def test_wrong_service_behind_alias_is_still_rejected(self):
        self.host.service, self.host.con_name, self.host.db_name = "other_tp", "OTHER", "OTHER"
        job = self._deploy_test()
        self.assertEqual((job.status, job.db_check["failed"]), ("FAILED", "service"))
        self.assertEqual(self.host.flyway_runs, 0)

    def test_alias_without_wallet_or_foreign_tns_admin_blocks_before_db_contact(self):
        container.update_config(self.test, {"db_jdbc_url": "jdbc:oracle:thin:@pilot_low?TNS_ADMIN=/etc/wallet"})
        self.assertIn("TNS_ADMIN=/opt/tw-wallet", container.stage_status(self.test)["db_check_missing"])
        job = self._deploy_test()
        self.assertEqual((job.failed_step, job.db_check["failed"]), ("db_check", "settings"))
        cfg = container.get_config(self.test)
        cfg.db_wallet_enc = ""
        cfg.db_jdbc_url = "jdbc:oracle:thin:@pilot_low"
        cfg.save()
        self.assertIn("Wallet zum TNS-Alias pilot_low", container.stage_status(self.test)["db_check_missing"])
        self.assertEqual(self.host.tool_runs, [])


class LocalhostBindTests(ContainerStageTests):
    """Punkt 2: Option „Port nur auf 127.0.0.1 veröffentlichen“ je Stage."""

    def _publish(self):
        start = next(c for c in reversed(self.host.commands) if " run --detach" in c)
        return start.split("--publish ", 1)[1].split(" ", 1)[0]

    def test_default_publishes_on_all_interfaces(self):
        self.assertEqual(self._deploy_test().status, "DONE")
        self.assertEqual(self._publish(), "8090:8080")

    def test_localhost_only_binds_to_loopback_and_health_still_works(self):
        res = self.client.put(f"/api/v1/container/stages/{self.test.id}", data=json.dumps({"publish_localhost_only": True}),
                              content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["publish_localhost_only"])
        job = self._deploy_test()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertEqual(self._publish(), "127.0.0.1:8090:8080")
        self.assertTrue(any("http://127.0.0.1:8090/api/health" in c for c in self.host.commands))
        # Prod-Stage bleibt unberührt
        self.assertFalse(container.get_config(self.prod).publish_localhost_only)

    def test_runtime_quotes_loopback_publish(self):
        run = MagicMock(return_value=RemoteResult(0, "cid"))
        ContainerRuntime("podman", run).start("app", REF1, host_port=8080, container_port=8080, bind_localhost=True)
        self.assertIn("--publish 127.0.0.1:8080:8080", run.call_args[0][0])


@override_settings(REGISTRY_ALLOWED_HOSTS=["fra.ocir.io"])
class StageRegistryTests(ContainerStageTests):
    """Punkt 3: Registry-Basis je Stage (Allowlist), Digest-Prüfung unverändert, globale Zugangsdaten bleiben intern."""

    def test_validation_and_allowlist(self):
        url = f"/api/v1/container/stages/{self.test.id}"
        for value in ("ftp://fra.ocir.io", "https://fra.ocir.io/pfad", "https://user@fra.ocir.io", "https://evil.example.com",
                      "http://fra.ocir.io", "https://fra.ocir.io:8443", "https://192.0.2.221:3030", "http://192.0.2.221:3031"):
            res = self.client.put(url, data=json.dumps({"registry_base_url": value}), content_type="application/json")
            self.assertEqual(res.status_code, 400, value)
        res = self.client.put(url, data=json.dumps({"registry_base_url": "https://FRA.ocir.io/", "registry_username": "ns/twdeploy"}),
                              content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual((res.json()["registry_base_url"], res.json()["registry_effective"]), ("https://fra.ocir.io", "https://fra.ocir.io"))
        res = self.client.post(f"{url}/secrets", data={"registry_token": REGISTRY_TOKEN})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["registry_token_set"])
        self.assertNotIn(REGISTRY_TOKEN, res.content.decode())
        # leer = globale Registry
        res = self.client.put(url, data=json.dumps({"registry_base_url": ""}), content_type="application/json")
        self.assertEqual(res.json()["registry_effective"], "http://192.0.2.221:3030")
        with override_settings(REGISTRY_ALLOWED_HOSTS=[]):
            container.get_config(self.test).__class__.objects.filter(stage=self.test).update(registry_base_url="https://fra.ocir.io")
            self.assertIn("Registry-Origin in REGISTRY_ALLOWED_HOSTS", container.stage_status(self.test)["missing"])

    def test_resolve_uses_stage_registry_and_stage_credentials(self):
        container.update_config(self.test, {"registry_base_url": "https://fra.ocir.io", "registry_username": "ns/twdeploy"})
        container.store_secrets(self.test, registry_token=REGISTRY_TOKEN)
        with patch("apps.cicd.release_images.resolve_release_images",
                   return_value=({"app": "s"}, {"app": "fra.ocir.io/team/jakarta-pilot@" + DIGEST1})) as resolve:
            out = services_container.resolve_image(container.get_config(self.test), "c" * 40)
        self.assertEqual(out["image"], "fra.ocir.io/team/jakarta-pilot@" + DIGEST1)
        kwargs = resolve.call_args.kwargs
        self.assertEqual((kwargs["registry_base"], kwargs["credentials"]), ("https://fra.ocir.io", ("ns/twdeploy", REGISTRY_TOKEN)))
        self.assertIsNone(container.registry_credentials(container.get_config(self.prod)))  # global: globale Zugangsdaten
        self.assertTrue(services_container._tls_verify(container.get_config(self.test)))
        self.assertFalse(services_container._tls_verify(container.get_config(self.prod)))
        self.assertIn(REGISTRY_TOKEN, container.secret_values(container.get_config(self.test)))
        container.clear_secrets(self.test)
        self.assertEqual(container.get_config(self.test).registry_token_enc, "")

    def test_preexisting_stage_credentials_cannot_bypass_origin_allowlist(self):
        config = container.update_config(self.test, {"registry_base_url": "https://fra.ocir.io", "registry_username": "ns/twdeploy"})
        config = container.store_secrets(self.test, registry_token=REGISTRY_TOKEN)
        for base in ("http://fra.ocir.io:443", "https://fra.ocir.io:8443", "https://192.0.2.221:3030", "http://192.0.2.221:3031"):
            with self.subTest(base=base):
                # Vor TW-458 konnte ein ADMIN auch diese Ziele bestätigen.
                config.registry_base_url = config.registry_token_target = base
                self.assertEqual(container.registry_credentials(config), ("", ""))
                with patch("apps.cicd.release_images.resolve_release_images") as resolve:
                    with self.assertRaises(services_container.ContainerJobError):
                        services_container.resolve_image(config, "c" * 40)
                    resolve.assert_not_called()
                with override_settings(REGISTRY_ALLOWED_HOSTS=[base]):
                    self.assertEqual(container.registry_credentials(config), ("ns/twdeploy", REGISTRY_TOKEN))

    def test_podman_pulls_stage_registry_with_tls_and_checks_digest(self):
        ref = "fra.ocir.io/team/jakarta-pilot@" + DIGEST1
        container.update_config(self.test, {"runtime": "podman", "registry_base_url": "https://fra.ocir.io"})
        self.host.bin = "podman"
        job = self._deploy_test(ref=ref)
        self.assertEqual(job.status, "DONE", job.message)
        pull = next(c for c in self.host.commands if " pull " in c)
        self.assertNotIn("--tls-verify=false", pull)
        self.assertTrue(any(" image inspect " in c and ref in c for c in self.host.commands))
        self.host.containers.clear()
        original = self.host.__class__.__call__

        def wrong_digest(host, command, stdin=None, timeout=60):  # Mirror liefert anderen Inhalt → Abbruch
            if " image inspect " in command:
                return RemoteResult(0, json.dumps(["fra.ocir.io/team/jakarta-pilot@sha256:" + "9" * 64]))
            return original(host, command, stdin, timeout)

        with patch.object(self.host.__class__, "__call__", wrong_digest):
            job = self._deploy_test(ref=ref)
        self.assertEqual((job.status, job.failed_step), ("FAILED", "pull"))

    def test_prod_with_mirror_registry_deploys_same_tested_digest(self):
        self.assertEqual(self._deploy_test().status, "DONE")
        container.update_config(self.prod, {"registry_base_url": "https://fra.ocir.io", "image_repository": "frxyz/jakarta-pilot"})
        with patch.object(services_container, "resolve_image", side_effect=AssertionError("kein neuer Tag")):
            out = deploy_release(self.rel, self.prod)
        self.assertTrue(out.success, out.message)
        job = self._run()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertEqual(job.image_ref, f"fra.ocir.io/frxyz/jakarta-pilot@{DIGEST1}")
        self.assertEqual(job.running_digest, DIGEST1)
        self.assertEqual(ContainerJob.objects.filter(stage=self.prod).count(), 1)

    def test_prod_without_own_registry_still_requires_same_repository(self):
        self.assertEqual(self._deploy_test().status, "DONE")
        container.update_config(self.prod, {"image_repository": "team/anderes"})
        out = deploy_release(self.rel, self.prod)
        self.assertFalse(out.success)
        self.assertIn("anderes Image-Repository", out.message)


# Geerbte TW-205-Tests laufen bereits in tests_container_stage.
for _cls in (WalletPrecheckTests, LocalhostBindTests, StageRegistryTests):
    for _name in [n for n in dir(ContainerStageTests) if n.startswith("test_")]:
        if _name not in _cls.__dict__:
            setattr(_cls, _name, None)


@override_settings(REGISTRY_BASE_URL="http://192.0.2.221:3030", REGISTRY_TOKEN="global-platzhalter",
                   REGISTRY_USERNAME="team", FORGEJO_API_TOKEN="")
class ResolveReleaseImagesRegistryTests(SimpleTestCase):
    MANIFEST = json.dumps({"schemaVersion": 2, "config": {}, "layers": []}).encode()

    def _response(self):
        import hashlib

        resp = MagicMock(status_code=200, content=self.MANIFEST)
        resp.headers = {"Content-Type": "application/vnd.oci.image.manifest.v1+json",
                        "Docker-Content-Digest": "sha256:" + hashlib.sha256(self.MANIFEST).hexdigest()}
        resp.json.return_value = json.loads(self.MANIFEST)
        return resp

    def test_foreign_registry_never_gets_global_token(self):
        with patch("apps.cicd.release_images.requests.get", return_value=self._response()) as get:
            _, images = resolve_release_images({"app": "ns/app:v1"}, "linux/arm64", registry_base="https://fra.ocir.io",
                                               credentials=("", ""))
        self.assertTrue(images["app"].startswith("fra.ocir.io/ns/app@sha256:"))
        for call in get.call_args_list:
            self.assertTrue(call.args[0].startswith("https://fra.ocir.io/v2/"))
            self.assertIsNone(call.kwargs.get("auth"))
            self.assertNotIn("global-platzhalter", json.dumps(call.kwargs, default=str))

    def test_default_registry_unchanged(self):
        with patch("apps.cicd.release_images.requests.get", return_value=self._response()) as get:
            _, images = resolve_release_images({"app": "team/app:v1"}, "linux/arm64")
        self.assertTrue(images["app"].startswith("192.0.2.221:3030/team/app@sha256:"))
        self.assertEqual(get.call_args_list[0].kwargs["auth"], ("team", "global-platzhalter"))

    @override_settings(REGISTRY_BASE_URL="registry.example.org")
    def test_global_credentials_use_normalized_origin(self):
        for base in ("https://REGISTRY.example.org:443/", "registry.example.org"):
            with self.subTest(base=base):
                self.assertIsNone(container.registry_credentials(ContainerStageConfig(registry_base_url=base)))
                with patch("apps.cicd.release_images.requests.get", return_value=self._response()) as get:
                    resolve_release_images({"app": "ns/app:v1"}, "linux/arm64", registry_base=base)
                self.assertTrue(get.call_args_list[0].args[0].lower().startswith("https://registry.example.org"))
                self.assertEqual(get.call_args_list[0].kwargs["auth"], ("team", "global-platzhalter"))

    @override_settings(REGISTRY_BASE_URL="https://registry.example.org",
                       REGISTRY_ALLOWED_HOSTS=["http://registry.example.org:443", "registry.example.org:8443"])
    def test_explicit_alternate_origin_never_gets_global_credentials(self):
        for base in ("http://registry.example.org:443", "https://registry.example.org:8443"):
            with self.subTest(base=base):
                self.assertTrue(container.allowed_registry(base))
                self.assertEqual(container.registry_credentials(ContainerStageConfig(registry_base_url=base)), ("", ""))
                with patch("apps.cicd.release_images.requests.get", return_value=self._response()) as get:
                    resolve_release_images({"app": "ns/app:v1"}, "linux/arm64", registry_base=base)
                self.assertTrue(all(call.kwargs.get("auth") is None for call in get.call_args_list))

    @override_settings(REGISTRY_BASE_URL="http://registry.example.org",
                       REGISTRY_ALLOWED_HOSTS=["mirror.example.org", "https://other.example.org:8443"])
    def test_allowlist_normalizes_origins_and_defaults_to_https(self):
        for base in ("http://REGISTRY.example.org:80/", "https://mirror.example.org:443",
                     "mirror.example.org", "https://OTHER.example.org:8443/"):
            with self.subTest(base=base):
                self.assertTrue(container.allowed_registry(base))
        for base in ("https://registry.example.org:80", "http://registry.example.org:81",
                     "http://mirror.example.org:443", "https://mirror.example.org:444", "https://other.example.org",
                     "http://other.example.org:8443", "https://mirror.example.org:0",
                     "https://mirror.example.org:65536", "https://mirror.example.org/path", "https://user@mirror.example.org"):
            with self.subTest(base=base):
                self.assertFalse(container.allowed_registry(base))


class Tw269FieldTests(SimpleTestCase):
    def test_tns_helpers(self):
        self.assertEqual(container_fields.jdbc_tns_alias(TNS_URL), "pilot_low")
        self.assertEqual(container_fields.jdbc_tns_admin(TNS_URL), "/opt/tw-wallet")
        self.assertEqual(container_fields.jdbc_tns_alias("jdbc:oracle:thin:@//oracle-test:1521/FREEPDB1"), "")
        self.assertEqual(container_fields.jdbc_tns_admin("jdbc:oracle:thin:@pilot_tp"), "")

    def test_registry_url(self):
        self.assertEqual(container_fields.validate_registry_url(" https://fra.ocir.io/ "), "https://fra.ocir.io")
        self.assertEqual(container_fields.validate_registry_url("http://192.0.2.221:3030"), "http://192.0.2.221:3030")
        self.assertEqual(container_fields.registry_netloc("http://192.0.2.221:3030"), "192.0.2.221:3030")
        self.assertEqual(container_fields.validate_registry_url("fra.ocir.io"), "https://fra.ocir.io")
        for bad in ("https://fra.ocir.io:99999", "https://a b", "https://fra.ocir.io?x=1"):
            with self.assertRaises(ValueError):
                container_fields.validate_registry_url(bad)
