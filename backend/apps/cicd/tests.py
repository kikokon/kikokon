import os
from unittest.mock import patch
from django.test import TestCase
from config.test_client import ApiReader
from apps.cicd.models import BuildRun
from apps.cicd.services import process_build_event
from apps.tasks.models import Task


class CicdEventProcessingTest(TestCase):
    def test_process_build_event_links_task(self):
        task = Task.objects.create(
            title="Lüftungssensor ESP32 konfigurieren",
            status="IN_PROGRESS",
            category="ESPHOME"
        )

        payload = {
            "commit_sha": "abc1234567890abcdef1234567890abcdef1234",
            "commit_message": f"feat: implement sensor config #{task.id}",
            "branch": "main",
            "workflow_name": "GitHub Actions CI",
            "status": "SUCCESS",
            "deployed_to_pi": True,
            "duration_seconds": 45,
        }

        build_run = process_build_event(payload)

        self.assertIsNotNone(build_run)
        self.assertEqual(build_run.commit_sha, "abc1234567890abcdef1234567890abcdef1234")
        self.assertEqual(build_run.status, "SUCCESS")
        self.assertTrue(build_run.deployed_to_pi)
        self.assertIn(task, build_run.tasks.all())

        # Verify task was auto-promoted to REVIEW
        task.refresh_from_db()
        self.assertEqual(task.status, "REVIEW")


import threading
from unittest.mock import MagicMock, patch

from django.test import Client, override_settings

from apps.cicd.services import trigger_deploy

TEST_WATCHTOWER_URL = "http://watchtower-test:8080"

WATCHTOWER = dict(
    WATCHTOWER_API_URL="http://watchtower:8080",
    WATCHTOWER_API_TOKEN="geheim",
    WATCHTOWER_IMAGES=["ghcr.io/example/backend", "ghcr.io/example/frontend"],
    DEPLOY_ALLOWED_HOSTS=["watchtower-test"],
    TEST_DEPLOY_TRIGGER_URLS=[TEST_WATCHTOWER_URL, f"{TEST_WATCHTOWER_URL}/v1/update"],
    DEPLOY_TRIGGER_WAIT_SECONDS=2,
)


def _response(status_code=200, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    return resp


@override_settings(**WATCHTOWER)
class WatchtowerDeployTest(TestCase):
    @patch("apps.cicd.services.requests.post")
    def test_calls_watchtower_update_api_with_token_and_images(self, post):
        post.return_value = _response(200)
        build = BuildRun.objects.create(commit_sha="a" * 40, status="SUCCESS")

        result = trigger_deploy(TEST_WATCHTOWER_URL)

        self.assertTrue(result["success"])
        self.assertEqual(result["status_code"], 200)
        args, kwargs = post.call_args
        self.assertEqual(args[0], f"{TEST_WATCHTOWER_URL}/v1/update")
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer geheim"})
        self.assertEqual(kwargs["params"], {"image": "ghcr.io/example/backend,ghcr.io/example/frontend"})
        build.refresh_from_db()
        self.assertFalse(build.deployed_to_pi)

    @patch("apps.cicd.services.requests.post")
    def test_full_update_url_is_not_doubled(self, post):
        post.return_value = _response(200)
        trigger_deploy(f"{TEST_WATCHTOWER_URL}/v1/update")
        self.assertEqual(post.call_args[0][0], f"{TEST_WATCHTOWER_URL}/v1/update")

    @patch("apps.cicd.services.requests.post")
    def test_missing_url_is_reported_without_request(self, post):
        result = trigger_deploy("")
        self.assertFalse(result["success"])
        self.assertIn("Ungültige Deploy-Trigger-URL", result["message"])
        post.assert_not_called()

    @patch("apps.cicd.services.requests.post")
    def test_missing_token_is_reported_without_request(self, post):
        with override_settings(WATCHTOWER_API_TOKEN=""):
            result = trigger_deploy(TEST_WATCHTOWER_URL)
        self.assertFalse(result["success"])
        self.assertIn("WATCHTOWER_API_TOKEN", result["message"])
        post.assert_not_called()

    @patch("apps.cicd.services.requests.post")
    def test_foreign_host_is_rejected_and_never_receives_the_token(self, post):
        result = trigger_deploy("http://192.0.2.1/admin")
        self.assertFalse(result["success"])
        self.assertIn("nicht als Deploy-Ziel freigegeben", result["message"])
        post.assert_not_called()

    @patch("apps.cicd.services.requests.post")
    def test_additional_host_can_be_allowed(self, post):
        post.return_value = _response(200)
        with override_settings(
            DEPLOY_ALLOWED_HOSTS=["staging.example.org"], TEST_DEPLOY_TRIGGER_URLS=["http://staging.example.org:8080"],
        ):
            result = trigger_deploy("http://staging.example.org:8080")
        self.assertTrue(result["success"])
        self.assertEqual(post.call_args[0][0], "http://staging.example.org:8080/v1/update")

    @patch("apps.cicd.services.requests.post")
    def test_rejected_token_gives_clear_message(self, post):
        post.return_value = _response(401)
        result = trigger_deploy(TEST_WATCHTOWER_URL)
        self.assertFalse(result["success"])
        self.assertEqual(result["status_code"], 401)
        self.assertIn("Token", result["message"])

    @patch("apps.cicd.services.requests.post")
    def test_connection_error_is_a_failure(self, post):
        post.side_effect = ConnectionError("refused")
        result = trigger_deploy(TEST_WATCHTOWER_URL)
        self.assertFalse(result["success"])
        self.assertIn("Verbindungsfehler", result["message"])

    @patch("apps.cicd.services.requests.post")
    def test_slow_update_returns_triggered_instead_of_blocking(self, post):
        release = threading.Event()

        def slow(*args, **kwargs):
            release.wait(5)
            return _response(200)

        post.side_effect = slow
        try:
            with override_settings(DEPLOY_TRIGGER_WAIT_SECONDS=0.05):
                result = trigger_deploy(TEST_WATCHTOWER_URL)
        finally:
            release.set()

        self.assertTrue(result["success"])
        self.assertIn("angestoßen", result["message"])
        self.assertNotIn("status_code", result)

    @patch("apps.cicd.services.requests.post")
    def test_global_deploy_endpoint_is_disabled(self, post):
        post.return_value = _response(200)
        resp = Client().post(
            "/api/v1/cicd/deploy",
            data={"webhook_url": "http://evil.example/steal"},
            content_type="application/json",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["success"])
        post.assert_not_called()


class CicdEndpointsApiTests(TestCase):
    client_class = ApiReader

    def test_cicd_status_builds_and_webhook(self):
        import json

        st = self.client.get("/api/v1/cicd/status")
        self.assertEqual(st.status_code, 200)
        data = st.json()
        self.assertIn("backend_build", data)
        self.assertEqual(data["current_commit_sha"], "initial")

        with override_settings(WEBHOOK_SECRET="cicd-test-secret"):
            wh = self.client.post(
                "/api/v1/cicd/webhook",
                data=json.dumps({
                    "commit_sha": "deadbeef1234",
                    "commit_message": "CI build",
                    "branch": "main",
                    "workflow_name": "Forgejo",
                    "status": "SUCCESS",
                    "deployed_to_pi": True,
                }),
                content_type="application/json",
                headers={"X-Webhook-Secret": "cicd-test-secret"},
            )
        self.assertEqual(wh.status_code, 200)
        self.assertEqual(len(self.client.get("/api/v1/cicd/builds").json()), 1)
        st2 = self.client.get("/api/v1/cicd/status").json()
        self.assertEqual(st2["total_builds"], 1)
        self.assertEqual(st2["current_commit_sha"], "deadbeef1234")


class StagingAndWorktreePreviewTests(TestCase):
    client_class = ApiReader

    @override_settings(
        DEPLOY_ALLOWED_HOSTS=["192.0.2.183"],
        REGISTRY_BASE_URL="http://192.0.2.221:3030",
        REGISTRY_NAMESPACE="team",
    )
    @patch.dict("os.environ", {"WORKER_HOST": "192.0.2.183"})
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True})
    @patch("apps.cicd.services.requests.post")
    def test_internal_staging_and_worktree_preview(self, post, worker_status):
        from apps.cicd.services import deploy_staging_on_worker
        from apps.projects.models import Project
        from apps.tasks.models import Task

        self_proj = Project.objects.create(name="TW Self", is_self=True, repo_path="/home/runner/repos/ai-taskmanager")
        post.return_value = MagicMock(status_code=200)
        post.return_value.json.return_value = {"success": True, "message": "Staging up"}
        self.assertTrue(deploy_staging_on_worker()["success"])
        self.assertTrue(post.call_args.args[0].endswith("/staging/deploy"))

        # Worktree preview endpoints (status, start, stop)
        task = Task.objects.create(title="Preview Task", project=self_proj, task_number=66)
        with patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}), \
             patch("apps.ai_assistant.sandbox_service.TaskWorktreeService._call_remote_worktree", return_value={
                 "supported": True,
                 "success": True,
                 "running": True,
                 "slug": "tw-66",
                 "branch": "ai/tw-66",
                 "preview_url": "http://192.0.2.183:3090",
                 "backend_url": "http://192.0.2.183:8090",
                 "message": "Preview aktiv",
             }):
            p_get = self.client.get(f"/api/v1/ai/worker/worktree/{task.id}/preview")
            self.assertEqual(p_get.status_code, 200)
            self.assertTrue(p_get.json()["active_for_task"])

            p_start = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/preview", content_type="application/json")
            self.assertEqual(p_start.status_code, 200)
            self.assertTrue(p_start.json()["success"])

            p_stop = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/preview/stop", content_type="application/json")
            self.assertEqual(p_stop.status_code, 200)
            self.assertFalse(p_stop.json()["running"])


class PipelineStatusDeployedFlagTests(TestCase):
    client_class = ApiReader

    """„Deployed“ muss stimmen, auch wenn Watchtower beim Promote länger als die Wartezeit braucht."""

    SHA = "2710427" + "a" * 33

    def _build(self, sha, deployed=False):
        return BuildRun.objects.create(
            commit_sha=sha, branch="main", status="SUCCESS",
            workflow_name="Forgejo Actions (Staging)", deployed_to_pi=deployed,
        )

    def _status(self):
        res = self.client.get("/api/v1/cicd/status")
        self.assertEqual(res.status_code, 200)
        return res.json()

    def test_pi_marks_latest_build_deployed_when_running_commit_matches(self):
        build = self._build(self.SHA)
        with self.settings(INSTANCE_MODE="raspberry-pi"), patch.dict(os.environ, {"CI_COMMIT_SHA": self.SHA}):
            self.assertTrue(self._status()["is_deployed"])
        build.refresh_from_db()
        self.assertTrue(build.deployed_to_pi)

    def test_pi_keeps_flag_false_when_running_older_commit(self):
        build = self._build(self.SHA)
        with self.settings(INSTANCE_MODE="raspberry-pi"), patch.dict(os.environ, {"CI_COMMIT_SHA": "0e499d5" + "b" * 33}):
            self.assertFalse(self._status()["is_deployed"])
        build.refresh_from_db()
        self.assertFalse(build.deployed_to_pi)

    def test_staging_instance_never_marks_pi_deployment(self):
        build = self._build(self.SHA)
        with self.settings(INSTANCE_MODE="staging"), patch.dict(os.environ, {"CI_COMMIT_SHA": self.SHA}):
            self.assertFalse(self._status()["is_deployed"])
        build.refresh_from_db()
        self.assertFalse(build.deployed_to_pi)

    def test_profile_and_stage_control_self_prod_tracking(self):
        build = self._build(self.SHA)
        for profile, stage in (("heimserver", "staging"), ("heimserver", "test"), ("entwicklung", "produktion"), ("organisation", "produktion")):
            with self.subTest(profile=profile, stage=stage), \
                 self.settings(KIKOKON_PROFILE=profile, KIKOKON_STAGE=stage, KIKOKON_API_TOKEN="tok"), \
                 patch.dict(os.environ, {"CI_COMMIT_SHA": self.SHA}):
                res = self.client.get("/api/v1/cicd/status", headers={"Authorization": "Bearer tok"})
                self.assertEqual(res.status_code, 200)
                self.assertFalse(res.json()["is_deployed"])
        build.refresh_from_db()
        self.assertFalse(build.deployed_to_pi)

        with self.settings(KIKOKON_PROFILE="heimserver", KIKOKON_STAGE="produktion"), \
             patch.dict(os.environ, {"CI_COMMIT_SHA": self.SHA}):
            self.assertTrue(self._status()["is_deployed"])
        build.refresh_from_db()
        self.assertTrue(build.deployed_to_pi)


class BackendBuildLabelTimezoneTests(TestCase):
    """Die Pipeline-Anzeige zeigt Backend- und Frontend-Zeit einheitlich in Europe/Vienna."""

    def test_label_uses_local_time_not_utc(self):
        from datetime import datetime, timezone as dt_timezone
        from apps.cicd import router as cicd_router

        utc_now = datetime(2026, 12, 1, 15, 59, tzinfo=dt_timezone.utc)
        with self.settings(TIME_ZONE="Europe/Vienna"), \
             patch.dict(os.environ, {"CI_COMMIT_SHA": "2710427abc", "APP_BUILD_LABEL": ""}), \
             patch("apps.cicd.router.timezone.now", return_value=utc_now):
            label = cicd_router._resolve_backend_build_label()
        from config.version import APP_VERSION

        self.assertEqual(label, f"v{APP_VERSION} · 2710427 (01.12. 16:59)")
