"""TW-278: Smoke-Zugang an der Container-Stage – angemeldeter Smoke-Test (e2e/smoke.sh) nach dem Routen-Test."""
import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings

from apps.projects import container, services_container
from apps.projects import tests_container_stage as base

USER = "smoke"
PASSWORD = "Smoke-Geheim-77"


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", REGISTRY_BASE_URL="http://192.0.2.221:3030",
                   DEPLOY_ALLOWED_HOSTS=["192.0.2.183"])
class SmokeLoginStageTests(TestCase):
    _configure = base.ContainerStageTests._configure
    _run = base.ContainerStageTests._run
    _deploy_test = base.ContainerStageTests._deploy_test

    def setUp(self):
        self.login_reply = {"success": True, "message": "Smoke-Test mit Anmeldung grün"}
        self.routes = []
        base.ContainerStageTests.setUp(self)
        self.url = f"/api/v1/container/stages/{self.test.id}"

    def _smoke_post(self, route, payload, timeout, worker=None):
        self.routes.append(route)
        self.smoke_calls.append(payload)
        return dict(self.login_reply if route == "/container/e2e" else self.smoke_reply)

    def _access(self):
        container.store_secrets(self.test, smoke_user=USER, smoke_password=PASSWORD)

    # ------------------------------------------------------------------ Speichern
    def test_access_is_stored_encrypted_and_password_never_returned(self):
        res = self.client.post(f"{self.url}/secrets", data={"smoke_user": USER, "smoke_password": PASSWORD})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual((res.json()["smoke_user"], res.json()["smoke_password_set"]), (USER, True))
        self.assertNotIn(PASSWORD, res.content.decode())
        self.assertNotIn(PASSWORD, container.get_config(self.test).smoke_password_enc)

    def test_access_needs_user_and_password(self):
        for data in ({"smoke_user": USER}, {"smoke_password": PASSWORD}, {"smoke_user": USER, "smoke_password": "abc"},
                     {"smoke_user": "a\nb", "smoke_password": PASSWORD}):
            self.assertEqual(self.client.post(f"{self.url}/secrets", data=data).status_code, 400, data)
        self._access()
        res = self.client.post(f"{self.url}/secrets", data={"smoke_user": "anderer"})
        self.assertEqual((res.status_code, res.json()["smoke_user"], res.json()["smoke_password_set"]), (200, "anderer", True))

    def test_access_can_be_removed_without_touching_other_secrets(self):
        self._access()
        res = self.client.post(f"{self.url}/secrets", data={"smoke_clear": "true"})
        data = res.json()
        self.assertEqual((data["smoke_user"], data["smoke_password_set"]), ("", False))
        self.assertTrue(data["private_key_set"] and data["db_password_set"])
        self._access()
        self.client.delete(f"{self.url}/secrets")
        self.assertFalse(container.get_config(self.test).smoke_password_enc)

    # ------------------------------------------------------------------ Deploy
    def test_without_access_the_flow_is_unchanged(self):
        job = self._deploy_test()
        self.assertEqual((job.smoke_status, self.routes), ("PASSED", ["/container/smoke"]))

    def test_login_smoke_runs_for_the_deployed_commit(self):
        self._access()
        job = self._deploy_test()
        self.assertEqual((job.status, job.smoke_status), ("DONE", "PASSED"), job.message)
        self.assertEqual([s["step"] for s in job.steps][-2:], ["smoke", "smoke_login"])
        self.assertEqual(self.smoke_calls[-1], {
            "base_url": self.test.target_url, "username": USER, "password": PASSWORD, "commit": base.SHA,
            "repo_path": "/home/runner/repos/jakarta-pilot", "expected_digest": base.DIGEST1,
        })
        self.assertNotIn(PASSWORD, json.dumps(services_container.serialize(job), default=str))

    def test_red_login_smoke_blocks_prod_and_redacts_password(self):
        self._access()
        self.login_reply = {"success": False, "message": f"fill({PASSWORD}) fehlgeschlagen",
                            "findings": [{"route": "e2e", "kind": "e2e", "detail": f"Passwort {PASSWORD}"}]}
        job = self._deploy_test()
        self.assertEqual((job.status, job.failed_step, job.smoke_status), ("FAILED", "smoke_login", "FAILED"))
        self.assertNotIn(PASSWORD, json.dumps(services_container.serialize(job), default=str))
        self.assertIn("gesperrt", services_container.tested_image(self.rel)["reason"])

    def test_login_smoke_that_did_not_run_blocks_prod(self):
        self._access()
        self.login_reply = {"success": False, "not_run": True, "message": "e2e/smoke.sh fehlt"}
        job = self._deploy_test()
        self.assertEqual((job.status, job.smoke_status), ("FAILED", "SKIPPED"))
        self.assertIn("gesperrt", services_container.tested_image(self.rel)["reason"])

    def test_red_route_smoke_stops_before_login(self):
        self._access()
        self.smoke_reply = {"success": False, "message": "rot"}
        self.assertEqual(self._deploy_test().failed_step, "smoke")
        self.assertEqual(self.routes, ["/container/smoke"])

    def test_missing_repo_path_is_reported_as_not_run(self):
        self._access()
        self.project.repo_path = ""
        self.project.save()
        job = self._deploy_test()
        self.assertEqual((job.failed_step, job.smoke_status), ("smoke_login", "SKIPPED"))
        self.assertIn("Repo-Pfad", job.message)
        self.assertNotIn("/container/e2e", self.routes)

    def test_rollback_tests_the_commit_of_the_restored_image(self):
        self._deploy_test()
        self._deploy_test(ref=base.REF2, commit=base.SHA2)
        self._access()
        services_container.start(self.test, "ROLLBACK")
        self.assertEqual(self._run().status, "DONE")
        self.assertEqual(self.smoke_calls[-1]["commit"], base.SHA)


class E2eRouteTests(SimpleTestCase):
    """Worker-Route mit echtem Git-Repo; npm wird ersetzt, e2e/smoke.sh läuft wirklich."""

    def setUp(self):
        self.mod = base.ContainerSmokeRouteTests._module(self)
        env = patch.dict(os.environ, {"TW_SMOKE_ALLOWED_HOSTS": "192.0.2.183"})
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repos" / "pilot"
        (self.repo / "e2e").mkdir(parents=True)
        work = self.root / "work"
        for name, value in (("REPO_ROOTS", [self.root / "repos"]), ("E2E_WORK_DIR", str(work)), ("NPM_CMD", ["git", "--version"])):
            p = patch.object(self.mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.work = work
        self._git("init", "-q")

    def _git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false", *args], cwd=self.repo,
                              check=True, capture_output=True, text=True).stdout.strip()

    def _commit(self, script):
        (self.repo / "e2e" / "smoke.sh").write_text(script, encoding="utf-8", newline="\n")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "x")
        return self._git("rev-parse", "HEAD")

    def _call(self, commit, extra=None):
        return self.mod.run_e2e({"base_url": "http://192.0.2.183:8081", "username": USER, "password": PASSWORD,
                                 "repo_path": str(self.repo), "commit": commit, **(extra or {})})

    def test_runs_the_script_of_the_given_commit_with_credentials_in_env(self):
        check = ('#!/usr/bin/env bash\n[ "$KIV_BASE_URL" = http://192.0.2.183:8081 ] && [ "$KIV_TEST_USER" = smoke ] '
                 f'&& [ "$KIV_TEST_PASSWORD" = {PASSWORD} ] && [ $# = 0 ]\n')
        commit = self._commit(check)
        self._commit("exit 1\n")
        status, data = self._call(commit)
        self.assertEqual((status, data["success"]), (200, True), data)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_red_run_returns_redacted_output(self):
        commit = self._commit('echo "Fehler bei $KIV_TEST_PASSWORD-falsch"; exit 1\n')
        _, data = self._call(commit)
        self.assertFalse(data["success"])
        self.assertNotIn("not_run", data)
        self.assertIn("Fehler bei ***-falsch", data["findings"][0]["detail"])
        self.assertNotIn(PASSWORD, json.dumps(data))

    def test_prefers_docker_unless_the_runtime_is_configured(self):
        commit = self._commit('[ "$TW_CONTAINER_RUNTIME" = "$KIV_TEST_USER" ]\n')
        for installed, configured, expected in (("/usr/bin/docker", None, "docker"), (None, None, ""), ("/usr/bin/docker", "podman", "podman")):
            env = {k: v for k, v in os.environ.items() if k != "TW_CONTAINER_RUNTIME"}
            if configured:
                env["TW_CONTAINER_RUNTIME"] = configured
            with patch.dict(os.environ, env, clear=True), patch.object(self.mod.shutil, "which", return_value=installed):
                _, data = self._call(commit, {"username": expected or "keine"})
            self.assertEqual(data["success"], bool(expected), (expected, data))

    def test_container_runtime_error_counts_as_not_run(self):
        commit = self._commit('echo "Error: lookup init binary $KIV_TEST_PASSWORD" >&2; exit 125\n')
        _, data = self._call(commit)
        self.assertEqual((data["success"], data.get("not_run")), (False, True))
        self.assertIn("lookup init binary", data["message"])
        self.assertNotIn(PASSWORD, json.dumps(data))

    def test_missing_script_or_commit_counts_as_not_run(self):
        (self.repo / "README.md").write_text("x")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "x")
        for commit in (self._git("rev-parse", "HEAD"), "f" * 40):
            _, data = self._call(commit)
            self.assertEqual((data["success"], data["not_run"]), (False, True), data)

    def test_rejects_foreign_paths_and_bad_input(self):
        for extra in ({"repo_path": str(self.root)}, {"commit": "main"}, {"password": ""}, {"base_url": "file:///etc"}):
            status, data = self._call("a" * 40, extra)
            self.assertEqual((status, data["not_run"]), (400, True), extra)
