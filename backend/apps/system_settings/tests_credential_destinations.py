import os
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.contrib.auth.models import User

from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.litellm_service import LiteLLMService
from apps.projects import container
from apps.projects.models import Project, ProjectStage
from apps.system_settings.models import SystemSettings


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    WORKER_HOST="worker.example.org",
    WORKER_PORT=8099,
    WORKER_TOKEN="test-worker-token",
    WORKER_ALLOWED_URLS=["http://backup.example.org:8099"],
    LITELLM_BASE_URL="https://llm.example.org/v1",
    LITELLM_ALLOWED_URLS=["https://backup.example.org/v1"],
    REGISTRY_BASE_URL="https://registry.example.org",
    REGISTRY_ALLOWED_HOSTS=["mirror.example.org"],
)
class CredentialDestinationTests(TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"LITELLM_API_KEY": "test-key", "WORKER_HOST": "", "LITELLM_BASE_URL": ""})
        env.start()
        self.addCleanup(env.stop)
        self.client.defaults["HTTP_ORIGIN"] = "http://testserver"
        self.client.force_login(User.objects.create_superuser("admin-test", password="test-password"))

    def test_environment_targets_keep_working(self):
        from config.profiles import load_config

        env = {
            "WORKER_HOST": "worker.example.org",
            "WORKER_ALLOWED_URLS": "http://worker.example.org:8099,http://backup.example.org:8099",
            "LITELLM_BASE_URL": "https://llm.example.org/v1",
            "LITELLM_ALLOWED_URLS": "https://llm.example.org/v1,https://backup.example.org/v1",
        }
        profile = load_config(environ=env)
        with patch.dict(os.environ, env), override_settings(
            WORKER_ALLOWED_URLS=profile.get_list("WORKER_ALLOWED_URLS"),
            LITELLM_ALLOWED_URLS=profile.get_list("LITELLM_ALLOWED_URLS"),
        ), patch("requests.post") as post:
            self.assertEqual(WorkerService().auth_headers()["Authorization"], "Bearer test-worker-token")
            post.return_value.json.return_value = {"choices": []}
            LiteLLMService().chat_completion([])
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-key")
            self.assertFalse(post.call_args.kwargs["allow_redirects"])

    def test_unapproved_targets_never_receive_token(self):
        cfg = SystemSettings.get_solo()
        cfg.worker_host = "evil.example.org"
        cfg.litellm_base_url = "https://evil.example.org/v1"
        cfg.save()
        worker = WorkerService()
        self.assertNotIn("Authorization", worker.auth_headers())
        with patch("requests.post") as post:
            post.return_value.status_code = 202
            post.return_value.json.return_value = {"state": "RUNNING", "job_id": "test"}
            worker.start_job({})
            self.assertNotIn("Authorization", post.call_args.kwargs["headers"])
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
        with patch("requests.post") as post:
            service = LiteLLMService()
            self.assertFalse(service.api_key)
            with self.assertRaises(RuntimeError):
                service.chat_completion([])
            post.assert_not_called()

    def test_allowed_alternate_requires_explicit_admin_confirmation(self):
        payload = {"worker_host": "backup.example.org", "litellm_base_url": "https://backup.example.org/v1"}
        result = self.client.put("/api/v1/settings/", payload, content_type="application/json")
        self.assertEqual(result.status_code, 200)
        self.assertNotIn("Authorization", WorkerService().auth_headers())
        self.assertFalse(LiteLLMService().api_key)
        result = self.client.put("/api/v1/settings/", {**payload, "confirm_credential_targets": True}, content_type="application/json")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(WorkerService().auth_headers()["Authorization"], "Bearer test-worker-token")
        self.assertEqual(LiteLLMService().api_key, "test-key")
        with override_settings(WORKER_ALLOWED_URLS=[], LITELLM_ALLOWED_URLS=[]):
            self.assertNotIn("Authorization", WorkerService().auth_headers())
            self.assertFalse(LiteLLMService().api_key)

    def test_registry_global_credentials_are_bound_to_exact_address(self):
        stage = ProjectStage.objects.create(project=Project.objects.create(name="Test"), name="Test")
        config = container.get_config(stage)
        config.registry_base_url = "http://registry.example.org:8080"
        self.assertEqual(container.registry_credentials(config), ("", ""))

    def test_existing_registry_token_needs_confirmation_after_address_change(self):
        stage = ProjectStage.objects.create(project=Project.objects.create(name="Registry"), name="Test")
        with patch.dict(os.environ, {"KIKOKON_SECRETS_KEY": "test-encryption-key-" * 3}):
            config = container.store_secrets(stage, registry_token="stage-token")
            self.assertEqual(container.registry_credentials(config)[1], "stage-token")
            config = container.update_config(stage, {"registry_base_url": "https://mirror.example.org"})
            self.assertEqual(container.registry_credentials(config), ("", ""))
            result = self.client.put(
                f"/api/v1/container/stages/{stage.id}",
                {"registry_base_url": "https://mirror.example.org", "confirm_credential_targets": True},
                content_type="application/json",
            )
            self.assertEqual(result.status_code, 200)
            config.refresh_from_db()
            self.assertEqual(container.registry_credentials(config)[1], "stage-token")
            with override_settings(REGISTRY_ALLOWED_HOSTS=[]):
                self.assertEqual(container.registry_credentials(config), ("", ""))

    def test_litellm_confirmation_cannot_override_allowlist(self):
        result = self.client.put(
            "/api/v1/settings/",
            {"litellm_base_url": "https://evil.example.org/v1", "confirm_credential_targets": True},
            content_type="application/json",
        )
        self.assertEqual(result.status_code, 400)
        self.assertEqual(LiteLLMService().api_key, "test-key")

    def test_non_admin_cannot_change_container_stage_or_settings(self):
        from apps.projects.models import Application
        from config.auth import VALID_ROLES

        project = Project.objects.create(name="Protected")
        app = Application.objects.create(name="Protected app")
        stage = ProjectStage.objects.create(project=project, application=app, name="Test", deploy_kind="container")
        requests = [
            ("put", "/api/v1/settings/", {"ui_polling_seconds": 30}),
            ("post", "/api/v1/settings/reset", {}),
            ("put", "/api/v1/settings/role-profiles/OPERATOR", {"label": "Betrieb", "start_route": "/", "hidden_routes": []}),
            ("put", f"/api/v1/container/stages/{stage.id}", {"registry_base_url": "https://mirror.example.org"}),
            ("put", f"/api/v1/projects/{project.id}/stages/{stage.id}", {"name": "Test", "target_url": "https://mirror.example.org"}),
            ("put", f"/api/v1/projects/applications/{app.id}/stages/{stage.id}", {"name": "Test", "target_url": "https://mirror.example.org"}),
        ]
        for role in VALID_ROLES - {"ADMIN"}:
            with override_settings(KIKOKON_API_TOKEN="test-api-token", KIKOKON_API_TOKEN_ROLE=role):
                for method, url, payload in requests:
                    with self.subTest(role=role, url=url):
                        result = getattr(self.client, method)(
                            url, payload, content_type="application/json",
                            headers={"Authorization": "Bearer test-api-token"},
                        )
                        self.assertEqual(result.status_code, 403, result.content)

    @override_settings(DEPLOY_ALLOWED_HOSTS=["backup.example.org"])
    def test_worker_secret_payload_requires_confirmation(self):
        from types import SimpleNamespace
        from apps.projects import services_apex, services_container
        from apps.cicd.services import DeployConfigurationError

        worker = SimpleNamespace(base_url="http://backup.example.org:8099", get_status=lambda **kwargs: {"is_awake": True})
        with patch("requests.post") as post:
            result = services_container._worker_post("/container/e2e", {"password": "test-password"}, 5, worker)
            self.assertFalse(result["success"])
            with self.assertRaises(DeployConfigurationError):
                services_apex._worker_post("/apex/ping", {"connection": {"password": "test-password"}}, 5, worker)
            post.assert_not_called()
