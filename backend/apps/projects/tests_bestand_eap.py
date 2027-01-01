from unittest.mock import patch
from django.test import TestCase
from config.test_client import ApiReader
from apps.projects.models_applications import Application
from config import write_protection


class BestandEapTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        admin_token = write_protection.create_token("EAP-Admin", created_by="admin", role="ADMIN")["token"]
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {admin_token}"
    def test_scan_is_async_and_only_suggests_values(self):
        app = Application.objects.create(name="Portal", repo_path="/repos/portal")
        url = f"/api/v1/projects/applications/{app.pk}/eap-scan"
        with patch("apps.projects.applications_router.run_in_background") as background, patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.repo_health",
            return_value={"eap_build": {"tool": "maven", "java": 11, "server": "tomcat", "version": "9.0.90"}},
        ) as health:
            response = self.client.post(url, content_type="application/json")
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["state"], "RUNNING")
            run, *args = background.call_args.args
            run(*args)
        health.assert_called_once_with(app.repo_path, detect_eap=True)
        result = self.client.get(url).json()
        self.assertEqual(result["state"], "DONE")
        self.assertEqual(result["config"]["version"], "9.0.90")
        app.refresh_from_db()
        self.assertIsNone(app.eap_build)

    def test_rejects_shell_fragments_and_incompatible_server(self):
        for version in ("8.0;id", "7.3", "8.0\n"):
            response = self.client.post("/api/v1/projects/applications/", {
                "name": "Portal", "eap_build": {"version": version},
            }, content_type="application/json")
            self.assertEqual(response.status_code, 422)

    def test_explicit_clear_removes_profile(self):
        app = Application.objects.create(name="Portal", eap_build={"version": "8.0"})
        response = self.client.put(f"/api/v1/projects/applications/{app.pk}", {
            "eap_build": None,
        }, content_type="application/json")
        self.assertIsNone(response.json()["eap_build"])

    def test_application_keeps_build_profile_on_partial_update(self):
        url = "/api/v1/projects/applications/"
        config = {"tool": "gradle", "java": 17, "server": "eap", "version": "8.0"}
        response = self.client.post(url, {"name": "Fachverfahren", "eap_build": config}, content_type="application/json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["eap_build"], config)
        detail = url + response.json()["id"]
        self.client.put(detail, {"description": "Bestand"}, content_type="application/json")
        self.assertEqual(self.client.get(detail).json()["eap_build"], config)
