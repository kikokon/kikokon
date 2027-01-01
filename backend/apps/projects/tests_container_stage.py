"""TW-205: Container-Stage (Docker/Rootless Podman per SSH) – Konfiguration, Secrets, Deploy per Digest,
Health/Smoke-Pflicht, Wiederherstellen, Promotion-Sperre und Rückmeldung an Tasks. SSH/Podman sind gemockt."""
import importlib.util
import json
import os
import shlex
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase, override_settings
from config.test_client import ApiReader

from apps.projects import container, container_fields, secret_box, services_container
from apps.projects.container_runtime import HOST_KEY_FAILED, ContainerRuntime, RemoteError, RemoteResult, SshTarget, ssh_argv, ssh_runner
from apps.projects.models import Project, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.models_container import ContainerJob, ContainerStageConfig
from apps.projects.services_release_deploy import deploy_release, execute_stage_deploy
from apps.projects.services_release_gate import _stage_gate
from apps.projects.tests_apex_jobs import FakeWorker
from apps.projects.tests_apex_stage import KEY

SHA = "c" * 40
SHA2 = "d" * 40
REPO = "192.0.2.221:3030/team/jakarta-pilot"
DIGEST1 = "sha256:" + "1" * 64
DIGEST2 = "sha256:" + "2" * 64
REF1 = f"{REPO}@{DIGEST1}"
REF2 = f"{REPO}@{DIGEST2}"
HOST_KEY = "192.0.2.183 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
PRIVATE_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n-----END OPENSSH PRIVATE KEY-----\n"
DB_PASSWORD = "Oracle-Geheim-42"
SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


class FakeHost:
    """Simuliert docker/podman auf dem Stage-Host – so, wie die Befehle per SSH ankommen."""

    def __init__(self, runtime="docker"):
        self.bin = runtime
        self.containers = {}
        self.commands = []
        self.stdin = []
        self.health = {}
        self.crash_images = set()
        self.fail_db = False
        self.fail_flyway = False
        self.rootless = "true"

    def __call__(self, command, stdin=None, timeout=60):
        self.commands.append(command)
        if stdin:
            self.stdin.append(stdin)
        if command.startswith("umask 077") or command.startswith('rm -f "'):
            return RemoteResult(0)
        if command.startswith("python3 -c"):
            url = shlex.split(command)[-1]
            path = url.split("://", 1)[1].split("/", 1)[1]
            status = self.health.get("/" + path, 200)
            running = [c for c in self.containers.values() if c["running"]]
            return RemoteResult(0, str(status if running else 0))
        if " network inspect " in command:  # network inspect || create
            return RemoteResult(0)
        args = shlex.split(command.replace(" 2>&1", "").replace(" >/dev/null || true", ""))
        assert args[0] == self.bin, command
        sub = args[1:]
        if sub[0] == "version":
            return RemoteResult(0, json.dumps({"Client": {"Version": "5.0"}, "Server": {"Version": "26.1.4"}}))
        if sub[0] == "info":
            return RemoteResult(0, self.rootless)
        if sub[0] == "pull":
            return RemoteResult(0, "pulled")
        if sub[:2] == ["image", "inspect"]:
            ref = sub[-1].removeprefix("img:")
            return RemoteResult(0, json.dumps([ref]) if "@" in ref else "[]")
        if sub[:2] == ["container", "inspect"]:
            name, fmt = sub[-1], sub[3]
            c = self.containers.get(name)
            if c is None:
                return RemoteResult(1, "", "no such container")
            value = {"{{.Id}}": "id", "{{.State.Running}}": "true" if c["running"] else "false", "{{.Image}}": "img:" + c["image"]}[fmt]
            return RemoteResult(0, value)
        if sub[0] == "stop":
            self.containers[sub[-1]]["running"] = False
            return RemoteResult(0)
        if sub[0] == "start":
            self.containers[sub[-1]]["running"] = True
            return RemoteResult(0)
        if sub[0] == "rename":
            self.containers[sub[2]] = self.containers.pop(sub[1])
            return RemoteResult(0)
        if sub[0] == "rm":
            self.containers.pop(sub[-1], None)
            return RemoteResult(0)
        if sub[0] == "logs":
            return RemoteResult(0, f"WildFly startet\nERROR APP_DB_PASSWORD={DB_PASSWORD} abgelehnt\nFehler beim Deploy")
        if sub[:2] == ["run", "--rm"]:
            if "TW_DB_HOST=oracle-test" in sub:
                return RemoteResult(1 if self.fail_db else 0, "Connection refused" if self.fail_db else "")
            return RemoteResult(1 if self.fail_flyway else 0, "Flyway: migrated 2")
        if sub[:2] == ["run", "--detach"]:
            name = sub[sub.index("--name") + 1]
            image = sub[-1]
            self.containers[name] = {"image": image, "running": image not in self.crash_images}
            return RemoteResult(0, "cid")
        raise AssertionError(f"unerwarteter Befehl: {command}")

    def running_image(self, name):
        c = self.containers.get(name)
        return c["image"] if c and c["running"] else ""


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="",
    REGISTRY_BASE_URL="http://192.0.2.221:3030",
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183", "watchtower"],
)
class ContainerStageTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "ADMIN"
        env = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        env.start()
        self.addCleanup(env.stop)
        self.started = []
        bg = patch.object(services_container, "run_in_background", lambda fn, *args: self.started.append(args))
        bg.start()
        self.addCleanup(bg.stop)
        self.clock = [0.0]
        for name, fake in (("sleep", lambda s: self.clock.__setitem__(0, self.clock[0] + s)), ("monotonic", lambda: self.clock[0])):
            p = patch.object(services_container, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.host = FakeHost()
        mr = patch.object(services_container, "make_runner", lambda target: self.host)
        mr.start()
        self.addCleanup(mr.stop)
        self.smoke_reply = {"success": True, "message": "Smoke-Test grün: 2 Route(n)"}
        self.smoke_calls = []
        wp = patch.object(services_container, "_worker_post", side_effect=self._smoke_post)
        wp.start()
        self.addCleanup(wp.stop)
        self.project = Project.objects.create(name="Jakarta-Pilot", git_url="http://192.0.2.221:3030/team/jakarta-pilot.git",
                                              repo_path="/home/runner/repos/jakarta-pilot")
        self.test = ProjectStage.objects.create(project=self.project, name="worker-test", stage_type="staging", role="TEST",
                                                deploy_kind="container", target_url="http://192.0.2.183:8090/")
        self.prod = ProjectStage.objects.create(project=self.project, name="worker-prod", stage_type="production", role="PROD",
                                                deploy_kind="container")
        for st, name, port in ((self.test, "jakarta-test", 8090), (self.prod, "jakarta-prod", 8091)):
            self._configure(st, name, port)
        self.rel = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Pilot", status="READY")

    def _smoke_post(self, route, payload, timeout, worker=None):
        self.smoke_calls.append(payload)
        return dict(self.smoke_reply)

    def _configure(self, stage, name, port):
        container.update_config(stage, {
            "runtime": "docker", "ssh_host": "192.0.2.183", "ssh_user": "runner", "ssh_host_key": HOST_KEY,
            "image_repository": "team/jakarta-pilot", "container_name": name, "network": "tw-test",
            "host_port": port, "container_port": 8080, "env_vars": {"APP_MODE": "test"},
            "db_jdbc_url": "jdbc:oracle:thin:@//oracle-test:1521/FREEPDB1", "db_user": "PILOT_APP",
            "smoke_routes": ["/", "/aufgaben"],
        })
        container.store_secrets(stage, private_key=PRIVATE_KEY, db_password=DB_PASSWORD,
                                secret_env={"API_SECRET": "ganz-geheim-99"})

    def _run(self):
        (job_id,) = self.started.pop()
        return services_container.run_job(job_id, worker=FakeWorker())

    def _deploy_test(self, ref=REF1, commit=SHA, *, mark_tasks_done=False):
        with patch.object(services_container, "green_commit", return_value=commit), \
             patch.object(services_container, "resolve_image", return_value={"image": ref, "source": f"{REPO}@{ref[-71:]}"}):
            out = deploy_release(self.rel, self.test, mark_tasks_done=mark_tasks_done)
        self.assertTrue(out.success, out.message)
        return self._run()

    # ------------------------------------------------------------------ Konfiguration & Secrets
    def test_status_never_exposes_secrets_and_is_ready(self):
        res = self.client.get(f"/api/v1/container/stages/{self.test.id}")
        self.assertEqual(res.status_code, 200, res.content[:300])
        body = res.content.decode()
        for secret in (DB_PASSWORD, "ganz-geheim-99", "b3BlbnNzaC1rZXkt"):
            self.assertNotIn(secret, body)
        data = res.json()
        self.assertTrue(data["ready"], data["missing"])
        self.assertTrue(data["private_key_set"] and data["db_password_set"])
        self.assertEqual(data["secret_env_keys"], ["API_SECRET"])
        cfg = container.get_config(self.test)
        self.assertTrue(cfg.db_password_enc.startswith(secret_box.PREFIX))
        self.assertNotIn(DB_PASSWORD, cfg.db_password_enc)

    def test_put_validates_values(self):
        url = f"/api/v1/container/stages/{self.test.id}"
        for payload in ({"runtime": "lxc"}, {"container_name": "a b"}, {"migrate_command": "flyway migrate; rm -rf /"},
                        {"env_vars": {"APP_DB_PASSWORD": "x"}}, {"ssh_host_key": "|1|gehasht ssh-ed25519 AAAA"},
                        {"db_jdbc_url": "jdbc:mysql://x"}):
            res = self.client.put(url, data=json.dumps(payload), content_type="application/json")
            self.assertEqual(res.status_code, 400, payload)
        res = self.client.put(url, data=json.dumps({"runtime": "podman", "health_path": "/health"}), content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.json()["runtime"], res.json()["health_path"]), ("podman", "/health"))

    def test_missing_settings_block_and_host_must_be_allowed(self):
        container.update_config(self.test, {"ssh_host": "10.9.9.9"})
        missing = container.missing_settings(self.test, container.get_config(self.test))
        self.assertIn("SSH-Host in DEPLOY_ALLOWED_HOSTS", missing)
        self.assertIn("Hostschlüssel für genau diesen Host/Port", missing)
        with self.assertRaises(services_container.ContainerJobError):
            services_container.start(self.test, "CHECK")

    def test_secrets_need_key(self):
        with patch.dict(os.environ, {secret_box.KEY_ENV: ""}):
            res = self.client.post(f"/api/v1/container/stages/{self.test.id}/secrets", data={"db_password": "x"})
        self.assertEqual(res.status_code, 409)

    # ------------------------------------------------------------------ Deploy per Digest
    def test_successful_test_deploy_records_steps_digest_health_and_smoke(self):
        job = self._deploy_test()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertEqual([s["step"] for s in job.steps], ["pull", "db_check", "flyway", "start", "health", "smoke"])
        self.assertEqual([s["status"] for s in job.steps], ["DONE", "DONE", "SKIPPED", "DONE", "DONE", "DONE"])
        self.assertEqual((job.running_digest, job.health_status, job.smoke_status), (DIGEST1, "UP", "PASSED"))
        self.assertEqual(self.host.running_image("jakarta-test"), REF1)
        self.assertEqual(self.smoke_calls[-1]["expected_digest"], DIGEST1)
        self.assertEqual(self.smoke_calls[-1]["routes"], ["/", "/aufgaben"])
        # Secrets nur über stdin (Env-Datei), nie auf der Kommandozeile oder im Protokoll
        self.assertTrue(any(f"APP_DB_PASSWORD={DB_PASSWORD}" in s for s in self.host.stdin))
        self.assertFalse(any(DB_PASSWORD in c or "ganz-geheim" in c for c in self.host.commands))
        self.assertNotIn(DB_PASSWORD, json.dumps(services_container.serialize(job), default=str))
        run_cmd = next(c for c in self.host.commands if " run --detach" in c)
        self.assertIn(f"{REPO}@{DIGEST1}", run_cmd)
        self.assertIn("--network tw-test", run_cmd)
        dep = ReleaseStageDeployment.objects.get(stage=self.test)
        self.assertEqual(dep.status, "CONFIRMED")
        self.assertEqual(dep.covered_task_ids, [])
        self.assertEqual((dep.image_refs["app"], dep.image_refs["health"], dep.image_refs["smoke"]), (REF1, "UP", "PASSED"))
        self.rel.refresh_from_db()
        self.test.refresh_from_db()
        self.assertEqual((self.rel.status, self.test.deployed_image, self.test.current_release_version), ("DEPLOYED_TEST", REF1, "1.0.0"))
        res = self.client.get(f"/api/v1/projects/{self.project.id}/releases/")
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_test_deploy_marks_approved_tasks_done_when_confirmed_and_requested(self):
        from apps.tasks.models import Task

        approved = Task.objects.create(project=self.project, release=self.rel, title="Freigegeben", status="APPROVED")
        # 1) Fehlschlag trotz mark_tasks_done=True -> bleibt APPROVED
        self.host.fail_db = True
        job = self._deploy_test(mark_tasks_done=True)
        self.assertEqual(job.status, "FAILED")
        approved.refresh_from_db()
        self.assertEqual(approved.status, "APPROVED")
        self.host.fail_db = False

        # 2) Erfolg ohne Haken -> bleibt APPROVED
        job = self._deploy_test(mark_tasks_done=False)
        self.assertEqual(job.status, "DONE")
        approved.refresh_from_db()
        self.assertEqual(approved.status, "APPROVED")

        # 3) Erfolg mit Haken -> wird DONE; Gate meldet can_mark_tasks_done=True
        gate = _stage_gate(self.rel, self.test, has_confirmed_test=False)
        self.assertTrue(gate["can_mark_tasks_done"])
        self.assertEqual(gate["mark_tasks_done_reason"], "")
        job = self._deploy_test(mark_tasks_done=True)
        self.assertEqual(job.status, "DONE")
        approved.refresh_from_db()
        self.assertEqual(approved.status, "DONE")
        self.assertIn("1 Task auf DONE gesetzt", job.message)

    def test_only_digest_refs_are_deployed(self):
        with self.assertRaises(services_container.ContainerJobError):
            services_container.start(self.test, "DEPLOY", image_ref=f"{REPO}:latest")

    def test_db_precheck_failure_stops_before_start(self):
        self.host.fail_db = True
        job = self._deploy_test()
        self.assertEqual((job.status, job.failed_step), ("FAILED", "db_check"))
        self.assertFalse(any(" run --detach" in c for c in self.host.commands))
        self.assertEqual(job.diagnosis["failed_step_label"], "DB-Vorprüfung")
        self.assertEqual(job.smoke_status, "SKIPPED")
        self.assertFalse(ReleaseStageDeployment.objects.exists())

    def test_tcp_precheck_never_runs_unapproved_image(self):
        job = self._deploy_test(ref=f"evil.example.org/org/app@{DIGEST1}")
        self.assertEqual((job.status, job.failed_step), ("FAILED", "db_check"))
        self.assertIn("freigegeben", job.message)
        self.assertFalse(any(" run " in c for c in self.host.commands))

    @override_settings(REGISTRY_BASE_URL="https://[2001:db8::1]:5000")
    def test_tcp_precheck_accepts_approved_ipv6_registry(self):
        ref = f"[2001:db8::1]:5000/org/app@{DIGEST1}"
        job = self._deploy_test(ref=ref)
        self.assertEqual(job.status, "DONE", job.message)

    def test_flyway_without_targets_stops_before_start(self):
        # TW-207: Flyway nur mit Sollwerten und eigenem Migrationsbenutzer (Details in tests_flyway_stage)
        container.update_config(self.test, {"migrate_command": "/opt/flyway/flyway -locations=filesystem:/sql migrate"})
        job = self._deploy_test()
        self.assertEqual((job.status, job.failed_step, job.migration_status), ("FAILED", "db_check", "BLOCKED"))
        self.assertIn("Migrationsbenutzer", job.message)
        self.assertFalse(any("--entrypoint /opt/flyway/flyway" in c or " run --detach" in c for c in self.host.commands))

    def test_failed_health_restores_previous_and_reports_to_task(self):
        first = self._deploy_test()
        self.assertEqual(first.status, "DONE")
        self.host.health["/api/health"] = 503
        with patch("apps.projects.services_apex.tasks_for_commit", return_value=[self._task()]) as tasks:
            job = self._deploy_test(ref=REF2, commit=SHA2)
        self.assertEqual((job.status, job.failed_step, job.health_status), ("FAILED", "health", "DOWN"))
        self.assertTrue(job.restored_previous)
        self.assertEqual(self.host.running_image("jakarta-test"), REF1)
        self.assertNotIn("jakarta-test-prev", self.host.containers)
        self.assertEqual(container.get_config(self.test).current_image_ref, REF1)
        # Diagnose: Schritt, Stage, Commit, Digest, Logauszug – ohne Secrets
        d = job.diagnosis
        self.assertEqual((d["failed_step"], d["stage"], d["commit"], d["digest"]), ("health", "worker-test", SHA2, DIGEST2))
        self.assertIn("Fehler beim Deploy", d["log_excerpt"])
        self.assertNotIn(DB_PASSWORD, json.dumps(d))
        tasks.assert_called_with(self.test, SHA2)
        from apps.collaboration.models import Comment

        comment = Comment.objects.get(agent_name="container")
        self.assertIn("Health-Check", comment.content)
        self.assertIn(DIGEST2, comment.content)
        self.assertIn(SHA2[:12], comment.content)
        self.assertNotIn(DB_PASSWORD, comment.content)
        # Promotion bleibt gesperrt (jüngster Lauf rot), auch wenn ein älterer Digest grün war
        self.assertIn("nicht grün", services_container.tested_image(self.rel)["reason"])
        self.assertFalse(deploy_release(self.rel, self.prod).success)

    def test_crashing_container_without_previous(self):
        self.host.crash_images.add(REF1)
        job = self._deploy_test()
        self.assertEqual((job.status, job.failed_step), ("FAILED", "health"))
        self.assertFalse(job.restored_previous)
        self.assertNotIn("jakarta-test", self.host.containers)

    def test_db_health_must_be_green_when_db_configured(self):
        self.host.health["/api/health/db"] = 503
        job = self._deploy_test()
        self.assertEqual(job.failed_step, "health")
        self.assertIn("/api/health/db", job.message)

    # ------------------------------------------------------------------ Smoke-Pflicht & Promotion
    def test_smoke_failure_captures_browser_diagnosis_and_blocks_prod(self):
        self.smoke_reply = {
            "success": False, "message": "Smoke-Test: 1 Befund(e)",
            "findings": [{"route": "/aufgaben", "kind": "js", "detail": "2 Konsolen-/Netzwerkfehler"}],
            "console_errors": ["/aufgaben: TypeError: x is undefined"],
            "network_errors": ["/aufgaben: GET /api/aufgaben – HTTP 500"],
            "screenshot_route": "/aufgaben", "screenshot_b64": "iVBORw0KGgo=",
        }
        with patch("apps.projects.services_apex.tasks_for_commit", return_value=[self._task()]):
            job = self._deploy_test()
        self.assertEqual((job.status, job.failed_step, job.smoke_status), ("FAILED", "smoke", "FAILED"))
        self.assertEqual(job.diagnosis["screenshot_route"], "/aufgaben")
        self.assertEqual(services_container.serialize(job)["diagnosis"]["screenshot_b64"], "")
        res = self.client.get(f"/api/v1/container/jobs/{job.id}?screenshot=true")
        self.assertEqual(res.json()["diagnosis"]["screenshot_b64"], "iVBORw0KGgo=")
        from apps.collaboration.models import Comment

        content = Comment.objects.get(agent_name="container").content
        self.assertIn("/aufgaben", content)
        self.assertIn("HTTP 500", content)
        self.assertIn("Screenshot", content)
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        gate = _stage_gate(self.rel, self.prod, False)
        self.assertFalse(gate["allowed"])
        out = deploy_release(self.rel, self.prod)
        self.assertFalse(out.success)
        self.assertIn("gesperrt", out.message)

    def test_smoke_not_run_blocks_promotion(self):
        self.smoke_reply = {"success": False, "not_run": True, "message": "Der Worker kennt /container/smoke noch nicht"}
        job = self._deploy_test()
        self.assertEqual((job.status, job.smoke_status), ("FAILED", "SKIPPED"))
        self.assertFalse(deploy_release(self.rel, self.prod).success)

    # ------------------------------------------------------------------ TW-275: Rücksprung nach rotem Smoke-Test
    def _red_smoke_after_green(self, reply):
        first = self._deploy_test()
        self.assertEqual(first.status, "DONE")
        self.assertNotIn("jakarta-test-prev", self.host.containers)  # grün: kein Rest von -prev
        self.smoke_reply = reply
        with patch("apps.projects.services_apex.tasks_for_commit", return_value=[]):
            return self._deploy_test(ref=REF2, commit=SHA2)

    def _assert_restored(self, job):
        self.assertTrue(job.restored_previous)
        self.assertTrue(job.diagnosis["restored_previous"])
        self.assertEqual(self.host.running_image("jakarta-test"), REF1)
        self.assertNotIn("jakarta-test-prev", self.host.containers)
        config = container.get_config(self.test)
        self.assertEqual((config.current_image_ref, config.previous_image_ref), (REF1, ""))
        self.test.refresh_from_db()
        self.assertEqual(self.test.deployed_image, REF1)
        # Diagnose des fehlgeschlagenen Digests bleibt erhalten, Promotion gesperrt
        self.assertEqual((job.diagnosis["digest"], job.diagnosis["commit"], job.running_digest), (DIGEST2, SHA2, DIGEST2))
        self.assertIn("nicht grün", services_container.tested_image(self.rel)["reason"])
        self.assertFalse(deploy_release(self.rel, self.prod).success)

    def test_red_smoke_restores_previous_digest(self):
        job = self._red_smoke_after_green({"success": False, "message": "Smoke-Test: 1 Befund(e)",
                                           "console_errors": ["/: TypeError: x is undefined"], "route": "/"})
        self.assertEqual((job.status, job.failed_step, job.smoke_status), ("FAILED", "smoke", "FAILED"))
        self._assert_restored(job)
        self.assertIn("TypeError", json.dumps(job.diagnosis["console_errors"]))
        self.assertIn("Vorheriger Stand wiederhergestellt", job.steps[-1]["message"])

    def test_smoke_not_run_restores_previous_digest(self):
        job = self._red_smoke_after_green({"success": False, "not_run": True, "message": "Worker ist nicht aufgewacht."})
        self.assertEqual((job.status, job.smoke_status), ("FAILED", "SKIPPED"))
        self._assert_restored(job)

    def test_smoke_aborted_by_exception_restores_previous_digest(self):
        self._deploy_test()
        with patch.object(services_container, "_smoke_result", side_effect=TimeoutError()):
            job = self._deploy_test(ref=REF2, commit=SHA2)
        self.assertEqual((job.status, job.failed_step, job.smoke_status), ("FAILED", "smoke", "SKIPPED"))
        self._assert_restored(job)

    def test_red_smoke_without_previous_keeps_container_and_does_not_restore(self):
        self.smoke_reply = {"success": False, "message": "Smoke-Test: 1 Befund(e)"}
        job = self._deploy_test()
        self.assertEqual((job.status, job.failed_step), ("FAILED", "smoke"))
        self.assertFalse(job.restored_previous)
        self.assertEqual(self.host.running_image("jakarta-test"), REF1)
        self.assertNotIn("jakarta-test-prev", self.host.containers)
        self.assertIn("nicht grün", services_container.tested_image(self.rel)["reason"])
        self.assertFalse(deploy_release(self.rel, self.prod).success)

    def test_red_smoke_rollback_can_be_switched_off_per_stage(self):
        res = self.client.put(f"/api/v1/container/stages/{self.test.id}", data={"smoke_rollback": False},
                              content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertFalse(res.json()["smoke_rollback"])
        job = self._red_smoke_after_green({"success": False, "message": "rot"})
        self.assertFalse(job.restored_previous)
        self.assertEqual(self.host.running_image("jakarta-test"), REF2)
        self.assertNotIn("jakarta-test-prev", self.host.containers)
        self.assertEqual(container.get_config(self.test).current_image_ref, REF2)
        self.assertFalse(deploy_release(self.rel, self.prod).success)

    def test_failure_without_linked_task_is_noted_on_release_job(self):
        from apps.collaboration.models import Comment

        job = self._red_smoke_after_green({"success": False, "message": "Smoke-Test: 1 Befund(e)"})
        self.assertFalse(Comment.objects.filter(agent_name="container").exists())
        self.assertEqual((job.diagnosis["reported_to"], job.diagnosis["feedback_target"]), ([], "release"))
        self.assertIn(DIGEST2, job.diagnosis["feedback_note"])
        self.assertIn("Vorheriger Stand wiederhergestellt: ja", job.diagnosis["feedback_note"])
        res = self.client.get(f"/api/v1/container/releases/{self.rel.id}/jobs")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertIn("feedback_note", res.json()[0]["diagnosis"])

    def test_green_test_promotes_exactly_the_tested_digest(self):
        self.assertFalse(_stage_gate(self.rel, self.prod, False)["allowed"])
        self._deploy_test()
        gate = _stage_gate(self.rel, self.prod, False)
        self.assertTrue(gate["allowed"], gate["reason"])
        self.assertIn(DIGEST1[:19], gate["note"])
        with patch.object(services_container, "green_commit", side_effect=AssertionError("Prod fragt nicht main")), \
             patch.object(services_container, "resolve_image", side_effect=AssertionError("kein neuer Tag")):
            out = deploy_release(self.rel, self.prod)
        self.assertTrue(out.success, out.message)
        job = self._run()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertEqual(job.image_ref, REF1)
        self.assertEqual([s["step"] for s in job.steps], ["pull", "db_check", "flyway", "start", "health"])
        self.assertEqual(self.host.running_image("jakarta-prod"), REF1)
        self.rel.refresh_from_db()
        self.assertEqual((self.rel.status, self.rel.prod_commit_sha), ("DEPLOYED_PROD", SHA))
        self.assertEqual(ReleaseStageDeployment.objects.get(stage=self.prod).status, "CONFIRMED")

    def test_container_deploy_records_only_merged_tasks_in_covered_task_ids(self):
        from apps.tasks.models import Task

        merged = Task.objects.create(
            project=self.project, release=self.rel, title="Gemergt", status="APPROVED", forgejo_pr_merged=True,
        )
        unmerged = Task.objects.create(
            project=self.project, release=self.rel, title="Offen", status="IN_PROGRESS", forgejo_pr_merged=False,
        )
        self._deploy_test()
        self.assertEqual(ReleaseStageDeployment.objects.get(stage=self.test).covered_task_ids, [str(merged.pk)])
        Task.objects.filter(pk=unmerged.pk).update(forgejo_pr_merged=True, status="APPROVED")
        with patch.object(services_container, "green_commit", side_effect=AssertionError("Prod fragt nicht main")), \
             patch.object(services_container, "resolve_image", side_effect=AssertionError("kein neuer Tag")):
            self.assertTrue(deploy_release(self.rel, self.prod).success)
        self.assertEqual(self._run().status, "DONE")
        # Prod übernimmt exakt den getesteten Digest – der erst danach gemergte Task ist darin nicht enthalten
        self.assertEqual(
            ReleaseStageDeployment.objects.get(stage=self.prod).covered_task_ids,
            [str(merged.pk)],
        )

    def test_older_green_digest_is_not_enough_when_stage_runs_another(self):
        self._deploy_test()
        # Ein anderer Stand läuft jetzt auf Test (z. B. Deploy-Knopf ohne Release)
        with patch.object(services_container, "green_commit", return_value=SHA2), \
             patch.object(services_container, "resolve_image", return_value={"image": REF2, "source": REF2}):
            self.assertTrue(execute_stage_deploy(self.test).success)
        self.assertEqual(self._run().status, "DONE")
        reason = services_container.tested_image(self.rel).get("reason", "")
        self.assertIn("anderer Stand", reason)

    def test_prod_stage_has_no_direct_deploy(self):
        out = execute_stage_deploy(self.prod)
        self.assertFalse(out.success)
        self.assertIn("Release", out.message)

    def test_rollback_restores_previous_digest(self):
        self._deploy_test()
        self._deploy_test(ref=REF2, commit=SHA2)
        self.assertEqual(container.get_config(self.test).previous_image_ref, REF1)
        res = self.client.post(f"/api/v1/container/stages/{self.test.id}/rollback", content_type="application/json")
        self.assertEqual(res.status_code, 202, res.content[:300])
        job = self._run()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertEqual([s["status"] for s in job.steps][:3], ["DONE", "SKIPPED", "SKIPPED"])
        self.assertEqual(self.host.running_image("jakarta-test"), REF1)
        self.assertEqual(container.get_config(self.test).current_image_ref, REF1)

    def test_inactive_stage_blocks_container_rollback_and_deploy_but_allows_check(self):
        self._deploy_test()
        self._deploy_test(ref=REF2, commit=SHA2)
        prod_config = container.get_config(self.prod)
        ContainerStageConfig.objects.filter(pk=prod_config.pk).update(current_image_ref=REF2, previous_image_ref=REF1)
        jobs_before = ContainerJob.objects.count()

        for stage in (self.test, self.prod):
            ProjectStage.objects.filter(pk=stage.pk).update(is_active=False)
            stage.refresh_from_db()
            with self.subTest(role=stage.role):
                res = self.client.post(f"/api/v1/container/stages/{stage.id}/rollback", content_type="application/json")
                self.assertEqual(res.status_code, 409, res.content[:300])
                self.assertIn("inaktiv", res.json()["detail"])
                with self.assertRaises(services_container.ContainerJobError) as ctx:
                    services_container.start(stage, "ROLLBACK")
                self.assertEqual(ctx.exception.status, 409)
                self.assertIn("inaktiv", str(ctx.exception))
                with self.assertRaises(services_container.ContainerJobError) as deploy_ctx:
                    services_container.start(stage, "DEPLOY", image_ref=REF1)
                self.assertEqual(deploy_ctx.exception.status, 409)
                self.assertIn("inaktiv", str(deploy_ctx.exception))

        self.assertEqual(ContainerJob.objects.count(), jobs_before)
        self.assertEqual(self.started, [])
        self.assertEqual(self.host.running_image("jakarta-test"), REF2)
        self.assertEqual(container.get_config(self.test).current_image_ref, REF2)

        # Nur-lesende Verbindungsprüfung bleibt auch bei inaktiver Stage möglich
        check_res = self.client.post(f"/api/v1/container/stages/{self.test.id}/check", content_type="application/json")
        self.assertEqual(check_res.status_code, 202, check_res.content[:300])
        self.assertEqual(self._run().status, "DONE")

    def test_deactivation_before_rollback_job_execution_aborts_cleanly(self):
        self._deploy_test()
        self._deploy_test(ref=REF2, commit=SHA2)
        res = self.client.post(f"/api/v1/container/stages/{self.test.id}/rollback", content_type="application/json")
        self.assertEqual(res.status_code, 202, res.content[:300])
        ProjectStage.objects.filter(pk=self.test.pk).update(is_active=False)
        job = self._run()
        self.assertEqual(job.status, "FAILED")
        self.assertEqual(job.smoke_status, "SKIPPED")
        self.assertIn("inaktiv", job.message)
        self.assertEqual(self.host.running_image("jakarta-test"), REF2)
        self.assertEqual(container.get_config(self.test).current_image_ref, REF2)

    def test_only_one_job_per_stage(self):
        services_container.start(self.test, "CHECK")
        with self.assertRaises(services_container.ContainerJobError):
            services_container.start(self.test, "CHECK")

    # ------------------------------------------------------------------ Verbindung / Laufzeit
    def test_check_reports_runtime_and_podman_must_be_rootless(self):
        res = self.client.post(f"/api/v1/container/stages/{self.test.id}/check", content_type="application/json")
        self.assertEqual(res.status_code, 202)
        job = self._run()
        self.assertEqual(job.status, "DONE", job.message)
        self.assertIn("docker 26.1.4", job.message)
        container.update_config(self.test, {"runtime": "podman"})
        self.host = FakeHost("podman")
        self.host.rootless = "false"
        services_container.start(self.test, "CHECK")
        job = self._run()
        self.assertEqual(job.status, "FAILED")
        self.assertIn("rootless", job.message)

    def test_host_key_mismatch_fails_cleanly(self):
        def broken(target):
            def run(command, stdin=None, timeout=60):
                raise RemoteError(HOST_KEY_FAILED)
            return run

        with patch.object(services_container, "make_runner", broken):
            job = self._deploy_test()
        self.assertEqual((job.status, job.failed_step), ("FAILED", "connect"))
        self.assertIn("Hostschlüssel", job.message)

    def test_docker_and_apex_stages_unchanged(self):
        stage = ProjectStage.objects.create(project=self.project, name="docker-test", stage_type="dev")
        self.assertEqual(stage.deploy_kind, "docker")
        self.assertFalse(hasattr(stage, "container_config") and ContainerJob.objects.filter(stage=stage).exists())
        with self.assertRaises(services_container.ContainerJobError):
            services_container.start(stage, "CHECK")

    def test_stale_running_jobs_expire(self):
        job = ContainerJob.objects.create(stage=self.test, kind="DEPLOY", image_ref=REF1)
        ContainerJob.objects.filter(pk=job.pk).update(created_at=job.created_at - services_container.timedelta(hours=2))
        self.assertEqual(services_container.expire_stale(), 1)
        job.refresh_from_db()
        self.assertEqual(job.status, "FAILED")

    def _task(self):
        from apps.tasks.models import Task

        return Task.objects.create(title="Pilot-Feature", project=self.project, status="REVIEW")


class ContainerFieldTests(SimpleTestCase):
    def test_host_key_and_jdbc(self):
        self.assertTrue(container_fields.host_key_covers(HOST_KEY, "192.0.2.183", 22))
        self.assertFalse(container_fields.host_key_covers(HOST_KEY, "192.0.2.183", 2222))
        self.assertEqual(container_fields.parse_jdbc("jdbc:oracle:thin:@//oracle-test:1521/FREEPDB1"), ("oracle-test", 1521))
        self.assertEqual(container_fields.validate_jdbc("jdbc:oracle:thin:@pilot_low?TNS_ADMIN=/opt/tw-wallet"),
                         "jdbc:oracle:thin:@pilot_low?TNS_ADMIN=/opt/tw-wallet")
        self.assertEqual(container_fields.parse_jdbc("jdbc:oracle:thin:@pilot_low"), ("", 0))
        with self.assertRaises(ValueError):
            container_fields.validate_private_key("ssh-rsa AAAA")

    def test_ssh_argv_pins_host_key(self):
        argv = ssh_argv(SshTarget("192.0.2.183", 22, "runner", HOST_KEY, PRIVATE_KEY), "/tmp/k", "/tmp/kh")
        joined = " ".join(argv)
        for opt in ("StrictHostKeyChecking=yes", "UserKnownHostsFile=/tmp/kh", "GlobalKnownHostsFile=/dev/null",
                    "BatchMode=yes", "IdentitiesOnly=yes", "IdentityAgent=none", "-F /dev/null"):
            self.assertIn(opt, joined)
        self.assertEqual(argv[-1], "runner@192.0.2.183")

    def test_ssh_runner_maps_host_key_failure_and_writes_known_hosts(self):
        seen = {}

        def fake_run(argv, **kwargs):
            kh = next(a.split("=", 1)[1] for a in argv if a.startswith("UserKnownHostsFile="))
            seen["known_hosts"] = Path(kh).read_text()
            seen["key_mode"] = oct(os.stat(argv[argv.index("-i") + 1]).st_mode & 0o777)
            return subprocess.CompletedProcess(argv, 255, "", "Host key verification failed.\n")

        run = ssh_runner(SshTarget("192.0.2.183", 22, "runner", HOST_KEY, PRIVATE_KEY))
        with patch("apps.projects.container_runtime.subprocess.run", side_effect=fake_run):
            with self.assertRaisesMessage(RemoteError, HOST_KEY_FAILED):
                run("docker version")
        self.assertEqual(seen["known_hosts"].strip(), HOST_KEY)
        self.assertEqual(seen["key_mode"], "0o600")

    def test_runtime_quotes_arguments(self):
        calls = []
        rt = ContainerRuntime("podman", lambda c, stdin=None, timeout=60: calls.append(c) or RemoteResult(0))
        rt.start("app", "reg/x@sha256:" + "a" * 64, host_port=8090, container_port=8080, env_file="$HOME/.cache/x.env",
                 labels={"kikokon.commit": "abc; rm -rf /"})
        self.assertIn("'kikokon.commit=abc; rm -rf /'", calls[-1])
        self.assertIn('--env-file "$HOME/.cache/x.env"', calls[-1])
        self.assertTrue(calls[-1].startswith("podman run --detach"))


class ContainerSmokeRouteTests(SimpleTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"TW_SMOKE_ALLOWED_HOSTS": "192.0.2.183,h"})
        env.start()
        self.addCleanup(env.stop)

    def _module(self):
        spec = importlib.util.spec_from_file_location("imac_worker_container_routes", SCRIPTS / "imac_worker_container_routes.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_missing_browser_counts_as_not_run(self):
        mod = self._module()
        mod.SMOKE_BIN = "/nicht/da"
        status, data = mod.run_smoke({"base_url": "http://192.0.2.183:8090", "routes": ["/"]})
        self.assertEqual(status, 200)
        self.assertFalse(data["success"])
        self.assertTrue(data["not_run"])

    def test_findings_and_screenshot_are_passed_back(self):
        mod = self._module()
        out = json.dumps({"destinationPolicy": 1, "findings": [{"route": "/x", "kind": "http", "detail": "HTTP 500"}], "consoleErrors": ["/x: boom"],
                          "networkErrors": [], "screenshotRoute": "/x", "screenshotB64": "AAA"})
        with patch.object(mod.os.path, "isfile", return_value=True), patch.object(mod.os, "access", return_value=True), \
             patch.object(mod.subprocess, "run", return_value=MagicMock(stdout=out + "\n", stderr="")):
            status, data = mod.run_smoke({"base_url": "http://192.0.2.183:8090", "routes": ["/", "/x"], "expected_digest": DIGEST1})
        self.assertFalse(data["success"])
        self.assertEqual((data["screenshot_route"], data["console_errors"], data["expected_digest"]), ("/x", ["/x: boom"], DIGEST1))

    def test_rejects_bad_routes(self):
        status, data = self._module().run_smoke({"base_url": "http://h:1", "routes": ["/../etc"]})
        self.assertEqual(status, 400)
