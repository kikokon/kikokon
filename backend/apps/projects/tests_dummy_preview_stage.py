"""TW-307 (B4): Vorschau-Stage je Anwendung (dummy_mode=all, Dummy-Merge-Update, Smoke- & Prod-Guards)."""
import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.cicd.services import process_build_event
from apps.cicd.services_forgejo import mark_pr_merged
from apps.projects import apex, container, secret_box, services_apex, services_container
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.models_apex import ApexJob
from apps.projects.models_container import ContainerJob
from apps.projects.services_release_deploy import deploy_release
from apps.projects.services_release_gate import release_gate
from apps.projects.tests_apex_jobs import FakeWorker as ApexFakeWorker
from apps.projects.tests_apex_jobs import _response as apex_response
from apps.projects.tests_apex_stage import KEY, make_wallet
from apps.projects.tests_container_stage import DIGEST1, HOST_KEY, PRIVATE_KEY, REF1, REPO, SHA, FakeHost
from apps.tasks.models import Task
from config.private_markers import private_only

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name.removesuffix(".py"), SCRIPTS / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="",
    REGISTRY_BASE_URL="http://192.0.2.221:3030",
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183"],
)
class DummyPreviewStageTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        env = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        env.start()
        self.addCleanup(env.stop)
        self.started = []
        bg = patch.object(services_container, "run_in_background", lambda fn, *args: self.started.append(args))
        bg.start()
        self.addCleanup(bg.stop)
        self.clock = [0.0]
        for name, fake in (
            ("sleep", lambda s: self.clock.__setitem__(0, self.clock[0] + s)),
            ("monotonic", lambda: self.clock[0]),
        ):
            p = patch.object(services_container, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.host = FakeHost()
        mr = patch.object(services_container, "make_runner", lambda target: self.host)
        mr.start()
        self.addCleanup(mr.stop)
        self.smoke_reply = {"success": True, "message": "Smoke-Test grün: 1 Route"}
        self.smoke_calls = []
        wp = patch.object(services_container, "_worker_post", side_effect=self._smoke_post)
        wp.start()
        self.addCleanup(wp.stop)

        self.app = Application.objects.create(
            name="Klick-Dummy-Web",
            dummy_profile="WEB_MOCK",
            git_url="http://192.0.2.221:3030/team/klick-dummy.git",
            repo_path="/home/runner/repos/klick-dummy",
        )
        self.project = Project.objects.create(
            name="Klick-Dummy-Projekt",
            git_url=self.app.git_url,
            repo_path=self.app.repo_path,
        )
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)

        self.preview_stage = ProjectStage.objects.create(
            application=self.app,
            project=self.project,
            name="vorschau",
            stage_type="dev",
            role="TEST",
            dummy_mode="all",
            deploy_kind="container",
            target_url="http://192.0.2.183:8092/",
        )
        self.test_stage = ProjectStage.objects.create(
            application=self.app,
            project=self.project,
            name="test",
            stage_type="staging",
            role="TEST",
            dummy_mode="off",
            deploy_kind="container",
            target_url="http://192.0.2.183:8090/",
        )
        self.prod_stage = ProjectStage.objects.create(
            application=self.app,
            project=self.project,
            name="prod",
            stage_type="production",
            role="PROD",
            dummy_mode="off",
            deploy_kind="container",
        )
        for st, name, port in (
            (self.preview_stage, "kd-preview", 8092),
            (self.test_stage, "kd-test", 8090),
            (self.prod_stage, "kd-prod", 8091),
        ):
            self._configure(st, name, port)
        self.rel = ProjectRelease.objects.create(
            application=self.app,
            project=self.project,
            version="1.0.0",
            title="Release 1",
            status="READY",
        )

    def _smoke_post(self, route, payload, timeout, worker=None):
        self.smoke_calls.append(payload)
        return dict(self.smoke_reply)

    def _configure(self, stage, name, port):
        container.update_config(
            stage,
            {
                "runtime": "docker",
                "ssh_host": "192.0.2.183",
                "ssh_user": "runner",
                "ssh_host_key": HOST_KEY,
                "image_repository": "team/jakarta-pilot",
                "container_name": name,
                "network": "tw-test",
                "host_port": port,
                "container_port": 8080,
                "env_vars": {"TW_DUMMY_FLAGS": "manual-override", "TW_DUMMY_MODE": "all"},
                "smoke_routes": ["/"],
            },
        )
        container.store_secrets(stage, private_key=PRIVATE_KEY)

    def _run_container(self):
        (job_id,) = self.started.pop()
        return services_container.run_job(job_id, worker=ApexFakeWorker())

    def test_runtime_env_maps_dummy_mode_and_protects_prod(self):
        preview_env = container.runtime_env(container.get_config(self.preview_stage))
        self.assertEqual(preview_env["TW_DUMMY_MODE"], "all")
        self.assertEqual(preview_env["TW_DUMMY_FLAGS"], "*")

        self.test_stage.dummy_mode = "list"
        self.test_stage.dummy_task_numbers = [301, 305]
        self.test_stage.save()
        list_env = container.runtime_env(container.get_config(self.test_stage))
        self.assertEqual(list_env["TW_DUMMY_MODE"], "list")
        self.assertEqual(list_env["TW_DUMMY_FLAGS"], "TW-301,TW-305")

        prod_env = container.runtime_env(container.get_config(self.prod_stage))
        self.assertEqual(prod_env["TW_DUMMY_MODE"], "off")
        self.assertEqual(prod_env["TW_DUMMY_FLAGS"], "")

    def test_dummy_merge_updates_application_preview_stage(self):
        task = Task.objects.create(
            application=self.app,
            project=self.project,
            title="Dummy-Ansicht",
            ui_phase="DUMMY",
            status="REVIEW",
            forgejo_pr_number=77,
        )
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.stop_preview_slug_if_awake"), \
             patch("apps.projects.dummy_stage.run_in_background", side_effect=lambda fn, *args: fn(*args)), \
             patch.object(services_container, "green_commit", return_value=SHA), \
             patch.object(services_container, "resolve_image", return_value={"image": REF1, "source": REF1}):
            self.assertTrue(mark_pr_merged(task, "http://192.0.2.221:3030/team/klick-dummy/pulls/77"))

        self.assertEqual(len(self.started), 1)
        job = self._run_container()
        self.assertEqual((job.stage_id, job.status), (self.preview_stage.id, "DONE"))
        self.assertFalse(self.smoke_calls[-1]["forbid_dummy"])

    def test_non_dummy_merge_does_not_refresh_preview_stage(self):
        task = Task.objects.create(
            application=self.app,
            project=self.project,
            title="Reguläre Story",
            ui_phase="UMSETZUNG",
            status="REVIEW",
            forgejo_pr_number=78,
        )
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.stop_preview_slug_if_awake"), \
             patch("apps.projects.dummy_stage.execute_stage_deploy") as deploy_mock:
            self.assertTrue(mark_pr_merged(task))
        deploy_mock.assert_not_called()

    def test_build_webhook_refreshes_preview_stage_after_dummy_merge(self):
        task = Task.objects.create(
            application=self.app,
            project=self.project,
            title="Dummy nach CI",
            ui_phase="DUMMY",
            status="REVIEW",
            forgejo_pr_merged=True,
        )
        with patch("apps.projects.dummy_stage.run_in_background", side_effect=lambda fn, *args: fn(*args)), \
             patch.object(services_container, "green_commit", return_value=SHA), \
             patch.object(services_container, "resolve_image", return_value={"image": REF1, "source": REF1}):
            process_build_event({
                "commit_sha": SHA,
                "branch": "main",
                "status": "SUCCESS",
                "image_tag": "192.0.2.221:3030/team/klick-dummy:" + SHA,
                "task_ids": [str(task.id)],
            })
        self.assertEqual(len(self.started), 1)
        job = self._run_container()
        self.assertEqual(job.stage_id, self.preview_stage.id)

    def test_preview_stage_with_active_switches_passes_smoke_but_cannot_qualify_prod(self):
        self.smoke_reply = {
            "success": True,
            "message": "Smoke-Test grün: 1 Route",
            "active_dummy_switches": ["data-tw-story=TW-307"],
        }
        with patch.object(services_container, "green_commit", return_value=SHA), \
             patch.object(services_container, "resolve_image", return_value={"image": REF1, "source": REF1}):
            out = deploy_release(self.rel, self.preview_stage)
        self.assertTrue(out.success, out.message)
        job = self._run_container()
        self.assertEqual((job.status, job.smoke_status), ("DONE", "PASSED"))
        self.assertEqual(job.diagnosis.get("active_dummy_switches"), ["data-tw-story=TW-307"])

        prod_out = deploy_release(self.rel, self.prod_stage)
        self.assertFalse(prod_out.success)
        self.assertIn("dummy_mode", prod_out.message)

    def test_smoke_active_switch_on_off_stage_fails_smoke_and_blocks_prod(self):
        self.smoke_reply = {
            "success": True,
            "message": "Smoke-Test grün",
            "active_dummy_switches": ["data-tw-story=TW-305"],
        }
        with patch.object(services_container, "green_commit", return_value=SHA), \
             patch.object(services_container, "resolve_image", return_value={"image": REF1, "source": REF1}):
            out = deploy_release(self.rel, self.test_stage)
        self.assertTrue(out.success)
        job = self._run_container()
        self.assertTrue(self.smoke_calls[-1]["forbid_dummy"])
        self.assertEqual((job.status, job.failed_step, job.smoke_status), ("FAILED", "smoke", "FAILED"))
        self.assertEqual(job.diagnosis["active_dummy_switches"], ["data-tw-story=TW-305"])

        prod_out = deploy_release(self.rel, self.prod_stage)
        self.assertFalse(prod_out.success)
        self.assertFalse(ReleaseStageDeployment.objects.filter(stage=self.prod_stage).exists())

    def test_prod_promote_aborts_when_prod_stage_is_not_off(self):
        with patch.object(services_container, "green_commit", return_value=SHA), \
             patch.object(services_container, "resolve_image", return_value={"image": REF1, "source": REF1}):
            deploy_release(self.rel, self.test_stage)
        self.assertEqual(self._run_container().status, "DONE")

        # Selbst bei umgangener DB-Sperre (In-Memory-Attribut) bricht Prod-Promote ab
        self.prod_stage.dummy_mode = "all"
        out = deploy_release(self.rel, self.prod_stage)
        self.assertFalse(out.success)
        self.assertIn("off", out.message)
        gate = release_gate(self.rel, [self.test_stage, self.prod_stage])
        prod_gate = next(s for s in gate["stages"] if s["stage_id"] == str(self.prod_stage.pk))
        self.assertFalse(prod_gate["allowed"])
        self.assertIn("off", prod_gate["reason"])

    def test_prod_promote_aborts_if_confirmed_test_job_reported_active_switch(self):
        with patch.object(services_container, "green_commit", return_value=SHA), \
             patch.object(services_container, "resolve_image", return_value={"image": REF1, "source": REF1}):
            deploy_release(self.rel, self.test_stage)
        job = self._run_container()
        ContainerJob.objects.filter(pk=job.pk).update(diagnosis={"active_dummy_switches": ["X-TW-Dummy-Flags=*"]})
        out = deploy_release(self.rel, self.prod_stage)
        self.assertFalse(out.success)
        self.assertIn("Schalter", out.message)

    def test_prod_promote_succeeds_with_clean_off_test_stage_even_when_preview_stage_exists(self):
        with patch.object(services_container, "green_commit", return_value=SHA), \
             patch.object(services_container, "resolve_image", return_value={"image": REF1, "source": REF1}):
            deploy_release(self.rel, self.test_stage)
        self.assertEqual(self._run_container().status, "DONE")
        out = deploy_release(self.rel, self.prod_stage)
        self.assertTrue(out.success, out.message)
        self.assertEqual(self._run_container().status, "DONE")

    def test_container_stage_status_api_exposes_dummy_configuration(self):
        res = self.client.get(f"/api/v1/container/stages/{self.preview_stage.id}")
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = res.json()
        self.assertEqual((data["dummy_mode"], data["dummy_flags"]), ("all", "*"))

    def test_docker_staging_preview_forwards_dummy_flags_and_blocks_prod_on_switch(self):
        from apps.cicd.models import BuildRun
        from apps.projects.services_release_deploy import execute_stage_deploy

        self.project.is_self = True
        self.project.save(update_fields=["is_self"])
        docker_preview = ProjectStage.objects.create(
            application=self.app,
            project=self.project,
            name="self-vorschau",
            stage_type="staging",
            role="TEST",
            dummy_mode="all",
            deploy_kind="docker",
        )
        docker_prod = ProjectStage.objects.create(
            application=self.app,
            project=self.project,
            name="self-prod",
            stage_type="production",
            role="PROD",
            dummy_mode="off",
            deploy_kind="docker",
        )
        BuildRun.objects.create(application=self.app, commit_sha=SHA, branch="main", status="SUCCESS", image_tag="r/backend:staging")
        with override_settings(
            RELEASE_DEPLOY_TARGETS="{}",
            RELEASE_DEPLOY_TOKEN="",
            DEPLOY_ALLOWED_HOSTS=["192.0.2.183"],
            WORKER_HOST="192.0.2.183",
            REGISTRY_BASE_URL="http://192.0.2.221:3030",
            REGISTRY_NAMESPACE="team",
        ), \
             patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}), \
             patch("apps.cicd.services.requests.post") as post_mock:
            post_mock.return_value = MagicMock(status_code=200, json=MagicMock(return_value={"success": True, "message": "ok"}))
            out = execute_stage_deploy(docker_preview)
            self.assertTrue(out.success, out.message)
            sent = post_mock.call_args.kwargs["json"]
            self.assertEqual((sent["dummy_mode"], sent["dummy_flags"]), ("all", "*"))

            # Meldet der Smoke für dieses Release auf einer off-Teststage einen aktiven Schalter, bricht auch Docker-Prod ab
            ContainerJob.objects.create(
                stage=self.test_stage,
                kind="DEPLOY",
                status="DONE",
                smoke_status="PASSED",
                release=self.rel,
                diagnosis={"active_dummy_switches": ["data-tw-story=TW-307"]},
            )
            prod_out = deploy_release(self.rel, docker_prod)
            self.assertFalse(prod_out.success)
            self.assertIn("Schalter", prod_out.message)

    def test_release_deploy_targets_rejects_preview_stage_as_confirmed_test(self):
        from apps.projects.tests_release_promotion import mock_verified_release_targets

        docker_preview = ProjectStage.objects.create(
            application=self.app,
            project=self.project,
            name="targets-vorschau",
            stage_type="staging",
            role="TEST",
            dummy_mode="all",
            deploy_kind="docker",
        )
        docker_prod = ProjectStage.objects.create(
            application=self.app,
            project=self.project,
            name="targets-prod",
            stage_type="production",
            role="PROD",
            dummy_mode="off",
            deploy_kind="docker",
        )
        with mock_verified_release_targets(docker_preview, docker_prod):
            self.assertTrue(deploy_release(self.rel, docker_preview).success)
            prod_out = deploy_release(self.rel, docker_prod)
            self.assertFalse(prod_out.success)
            self.assertIn("fehlt ein bestätigtes Test-Deployment", prod_out.message)


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
class ApexDummySmokeGateTests(TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        env.start()
        self.addCleanup(env.stop)
        self.started = []
        bg = patch.object(services_apex, "run_in_background", lambda fn, *args: self.started.append(args))
        bg.start()
        self.addCleanup(bg.stop)
        self.project = Project.objects.create(
            name="APEX-App",
            git_url="http://192.0.2.221:3030/team/apex.git",
            repo_path="/home/runner/repos/apex",
        )
        common = dict(project=self.project, deploy_kind="apex", apex_db_user="ADMIN", apex_app_id=100, apex_workspace="TW")
        self.test = ProjectStage.objects.create(
            name="apextest",
            stage_type="staging",
            role="TEST",
            dummy_mode="off",
            target_url="https://x-apextest.adb.eu-frankfurt-1.oraclecloudapps.com/ords/r/tw/app/",
            **common,
        )
        self.prod = ProjectStage.objects.create(name="apexprod", stage_type="production", role="PROD", dummy_mode="off", **common)
        for st in (self.test, self.prod):
            apex.store_credentials(st, db_password="Geheim-123", wallet_bytes=make_wallet(), wallet_filename="w.zip")
        apex.store_credentials(self.test, test_user="TESTER", test_password="Test-Geheim-1")
        self.rel = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="V1", status="READY")

    def test_apex_prod_aborts_if_smoke_reports_active_switch(self):
        ApexJob.objects.create(
            stage=self.test, kind="IMPORT", status="DONE", commit_sha=SHA, release=self.rel, finished_at=timezone.now(),
        )
        ApexJob.objects.create(
            stage=self.test,
            kind="SMOKE",
            status="DONE",
            commit_sha=SHA,
            release=self.rel,
            result={"success": True, "active_dummy_switches": ["tw_story_307"]},
            finished_at=timezone.now(),
        )
        out = deploy_release(self.rel, self.prod)
        self.assertFalse(out.success)
        self.assertIn("Schalter", out.message)

    def test_apex_smoke_payload_forwards_forbid_dummy(self):
        payload = services_apex.build_payload(self.test, "SMOKE", SHA, {})
        self.assertTrue(payload["forbid_dummy"])


class WorkerSmokeAndStagingDummyTests(SimpleTestCase):
    def test_container_smoke_route_reports_and_enforces_active_dummy_switches(self):
        mod = _load_script("imac_worker_container_routes.py")
        out = json.dumps({
            "destinationPolicy": 1,
            "findings": [],
            "consoleErrors": [],
            "networkErrors": [],
            "activeDummySwitches": ["data-tw-story=TW-307"],
        })
        with patch.dict(os.environ, {"TW_SMOKE_ALLOWED_HOSTS": "192.0.2.183"}), \
             patch.object(mod.os.path, "isfile", return_value=True), \
             patch.object(mod.os, "access", return_value=True), \
             patch.object(mod.subprocess, "run", return_value=MagicMock(stdout=out + "\n", stderr="")) as run_mock:
            status, preview_data = mod.run_smoke({
                "base_url": "http://192.0.2.183:8092",
                "routes": ["/"],
                "forbid_dummy": False,
            })
            self.assertEqual(status, 200)
            self.assertTrue(preview_data["success"])
            self.assertEqual(preview_data["active_dummy_switches"], ["data-tw-story=TW-307"])
            self.assertFalse(json.loads(run_mock.call_args.kwargs["input"])["forbidDummy"])

            status, off_data = mod.run_smoke({
                "base_url": "http://192.0.2.183:8090",
                "routes": ["/"],
                "forbid_dummy": True,
            })
            self.assertEqual(status, 200)
            self.assertFalse(off_data["success"])
            self.assertEqual(off_data["active_dummy_switches"], ["data-tw-story=TW-307"])
            self.assertTrue(any(f["kind"] == "dummy" for f in off_data["findings"]))

    def test_apex_smoke_detects_dummy_markers_and_enforces_forbid_dummy(self):
        mod = _load_script("imac_worker_apex_smoke.py")
        findings = mod._check_page("home", 200, '<div id="tw_story_307_panel" data-tw-story="TW-307"></div>')
        self.assertEqual(findings, [])
        switches = mod._find_dummy_switches(
            '<div id="tw_story_307_panel" data-tw-story="TW-307"></div>',
            headers={"X-TW-Dummy-Flags": "*"},
        )
        self.assertIn("data-tw-story=TW-307", switches)
        self.assertIn("tw_story_307", switches)
        self.assertIn("X-TW-Dummy-Flags=*", switches)

    @private_only("scripts/imac_worker_preview_routes.py")
    def test_staging_deploy_accepts_and_forwards_dummy_mode_env(self):
        mod = _load_script("imac_worker_preview_routes.py")
        with patch.object(mod, "_script_path", return_value="/bin/fake.sh"), \
             patch.object(mod, "_staging_images", return_value={}), \
             patch.object(mod, "_staging_revisions", return_value={}), \
             patch.object(mod, "_run", return_value=(0, "Staging aktualisiert", "")) as run_mock:
            status, data = mod.dispatch("/staging/deploy", {
                "registry_prefix": "192.0.2.221:3030/team",
                "dummy_mode": "all",
                "dummy_flags": "*",
            })
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(run_mock.call_args.kwargs["env"]["TW_DUMMY_MODE"], "all")
        self.assertEqual(run_mock.call_args.kwargs["env"]["TW_DUMMY_FLAGS"], "*")

        bad_status, _ = mod.dispatch("/staging/deploy", {
            "registry_prefix": "192.0.2.221:3030/team",
            "dummy_mode": "invalid",
        })
        self.assertEqual(bad_status, 400)
