from django.test import TestCase, override_settings
from config.test_client import ApiReader
from .models import Project, ProjectStage


class ProjectModelTest(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Test Projekt",
            description="Ein Testprojekt",
            git_url="https://github.com/example/test",
        )

    def test_project_creation(self):
        self.assertEqual(self.project.name, "Test Projekt")
        self.assertEqual(self.project.status, "ACTIVE")
        self.assertFalse(self.project.is_self)

    def test_stage_creation(self):
        stage = ProjectStage.objects.create(
            project=self.project,
            name="dev",
            stage_type="dev",
            target_url="http://localhost:3000",
        )
        self.assertEqual(stage.project, self.project)
        self.assertTrue(stage.is_active)

    def test_self_project_flag(self):
        self_proj = Project.objects.create(name="KIKokon", is_self=True)
        self.assertTrue(self_proj.is_self)


from unittest.mock import MagicMock, patch

from django.test import Client, override_settings
from django.utils.dateparse import parse_datetime


@override_settings(
    WATCHTOWER_API_URL="http://watchtower:8080",
    WATCHTOWER_API_TOKEN="geheim",
    WATCHTOWER_IMAGES=[],
    DEPLOY_ALLOWED_HOSTS=["watchtower-test"],
    TEST_DEPLOY_TRIGGER_URLS=["http://watchtower-test:8080"],
    DEPLOY_TRIGGER_WAIT_SECONDS=2,
)
class StageDeployTest(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Deploy Projekt")

    def _deploy(self, stage):
        return Client(HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER").post(
            f"/api/v1/projects/{self.project.id}/stages/{stage.id}/deploy", content_type="application/json"
        )

    @patch("apps.cicd.services.requests.post")
    def test_stage_without_trigger_url_does_nothing(self, post):
        stage = ProjectStage.objects.create(project=self.project, name="dev")
        body = self._deploy(stage).json()
        self.assertFalse(body["success"])
        post.assert_not_called()

    @patch("apps.cicd.services.requests.post")
    def test_stage_deploy_uses_watchtower_api(self, post):
        post.return_value = MagicMock(status_code=200, text="")
        stage = ProjectStage.objects.create(
            project=self.project, name="watchtower-test", portainer_webhook_url="http://watchtower-test:8080"
        )
        body = self._deploy(stage).json()
        self.assertTrue(body["success"])
        self.assertEqual(post.call_args[0][0], "http://watchtower-test:8080/v1/update")
        self.assertEqual(post.call_args[1]["params"], None)

    @patch("apps.cicd.services.requests.post")
    def test_stage_with_foreign_host_is_rejected(self, post):
        stage = ProjectStage.objects.create(
            project=self.project, name="fremd", portainer_webhook_url="http://192.0.2.1/api/webhooks/x"
        )
        body = self._deploy(stage).json()
        self.assertFalse(body["success"])
        post.assert_not_called()


class ProjectPaginationApiTests(TestCase):
    client_class = ApiReader

    def test_projects_paged_and_search(self):
        for idx in range(4):
            Project.objects.create(name=f"Enterprise App {idx}", status="ACTIVE")
        Project.objects.create(name="Private Home", status="PLANNING")

        resp = self.client.get("/api/v1/projects/paged?limit=2&offset=0&search=Enterprise")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["total"], 4)
        self.assertEqual(len(data["items"]), 2)

        resp_status = self.client.get("/api/v1/projects/paged?status=PLANNING")
        self.assertEqual(resp_status.status_code, 200)
        self.assertEqual(resp_status.json()["total"], 1)


class ProjectCrudAndMetricsTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"

    def test_verify_commands_are_saved_and_kept_when_a_client_omits_them(self):
        import json
        from config import write_protection

        admin_token = write_protection.create_token("Proj-Admin", created_by="admin", role="ADMIN")["token"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        with patch("apps.ai_assistant.worker_service.WorkerService.ensure_repo", return_value={"success": False}):
            created = self.client.post(
                "/api/v1/projects/",
                data=json.dumps({"name": "Gerätesteuerung", "verify_commands": "pio test"}),
                content_type="application/json",
                headers=admin_headers,
            ).json()
            self.assertEqual(created["verify_commands"], "pio test")
            kept = self.client.put(
                f"/api/v1/projects/{created['id']}",
                data=json.dumps({"name": "Gerätesteuerung"}),
                content_type="application/json",
            ).json()
            self.assertEqual(kept["verify_commands"], "pio test")
            cleared = self.client.put(
                f"/api/v1/projects/{created['id']}",
                data=json.dumps({"name": "Gerätesteuerung", "verify_commands": ""}),
                content_type="application/json",
                headers=admin_headers,
            ).json()
        self.assertEqual(cleared["verify_commands"], "")

    def test_threadweaver_project_keeps_its_former_verify_commands(self):
        import importlib

        migration = importlib.import_module("apps.projects.migrations.0029_project_verify_commands")
        own = Project.objects.create(name="ThreadWeaver", is_self=True)
        other = Project.objects.create(name="Fremdprojekt")
        from django.apps import apps as django_apps

        migration.set_threadweaver_commands(django_apps, None)
        own.refresh_from_db()
        other.refresh_from_db()
        self.assertIn("manage.py test", own.verify_commands)
        self.assertEqual(other.verify_commands, "")

    def test_create_project_derives_repo_path_and_updates_test_metrics(self):
        import json
        with patch("apps.ai_assistant.worker_service.WorkerService.ensure_repo", return_value={"success": False}):
            resp = self.client.post(
                "/api/v1/projects/",
                data=json.dumps({
                    "name": "Mein Firmenservice",
                    "git_url": "http://192.0.2.221:3030/team/firmen-service.git",
                    "repo_path": "",
                    "status": "ACTIVE",
                }),
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 200)
        proj = resp.json()
        self.assertEqual(proj["repo_path"], "/home/runner/repos/firmen-service")
        self.assertEqual(proj["coverage_target_percent"], 80.0)

        # Ingest test metrics via webhook endpoint
        with override_settings(WEBHOOK_SECRET="test-metrics-secret"):
            metrics_resp = self.client.post(
                "/api/v1/projects/test-metrics",
                data=json.dumps({
                    "git_url": "http://192.0.2.221:3030/team/firmen-service.git",
                    "backend_tests_total": 42,
                    "backend_tests_passed": 42,
                    "backend_coverage_percent": 83.5,
                    "frontend_tests_total": 12,
                    "frontend_tests_passed": 12,
                    "commit_sha": "abc1234",
                }),
                content_type="application/json",
                headers={"X-Webhook-Secret": "test-metrics-secret"},
            )
        self.assertEqual(metrics_resp.status_code, 200)
        m = metrics_resp.json()
        self.assertEqual(m["backend_tests_total"], 42)
        self.assertEqual(m["backend_coverage_percent"], 83.5)
        self.assertEqual(m["tests_commit_sha"], "abc1234")

        # Toggle pause & delete
        pause_resp = self.client.post(f"/api/v1/projects/{proj['id']}/toggle-pause", content_type="application/json")
        self.assertEqual(pause_resp.status_code, 200)
        self.assertTrue(pause_resp.json()["is_paused"])

        del_resp = self.client.delete(f"/api/v1/projects/{proj['id']}")
        self.assertEqual(del_resp.status_code, 200)

    def test_stages_threads_reapprove_and_self_protection(self):
        import json

        self_proj = Project.objects.create(name="ThreadWeaver Self", is_self=True)
        self.assertEqual(self.client.delete(f"/api/v1/projects/{self_proj.id}").status_code, 403)

        # Stages CRUD
        st = self.client.post(
            f"/api/v1/projects/{self_proj.id}/stages/",
            data=json.dumps({"name": "dev", "stage_type": "dev"}),
            content_type="application/json",
        )
        self.assertEqual(st.status_code, 200)
        sid = st.json()["id"]
        self.assertEqual(
            self.client.put(
                f"/api/v1/projects/{self_proj.id}/stages/{sid}",
                data=json.dumps({"name": "staging", "stage_type": "staging"}),
                content_type="application/json",
            ).status_code,
            200,
        )
        self.assertEqual(self.client.delete(f"/api/v1/projects/{self_proj.id}/stages/{sid}").status_code, 200)

        # Threads CRUD & reapprove budget
        th = self.client.post(
            f"/api/v1/projects/{self_proj.id}/threads/",
            data=json.dumps({"title": "Neuer Feature Thread", "description": "Details"}),
            content_type="application/json",
        )
        self.assertEqual(th.status_code, 200)
        tid = th.json()["id"]
        self.assertEqual(
            self.client.put(
                f"/api/v1/projects/{self_proj.id}/threads/{tid}",
                data=json.dumps({"title": "Updated Thread", "description": "Mehr Details"}),
                content_type="application/json",
            ).status_code,
            200,
        )
        reapp = self.client.post(f"/api/v1/projects/{self_proj.id}/reapprove-budget?extra_sp=25", content_type="application/json")
        self.assertEqual(reapp.status_code, 200)
        self.assertEqual(self.client.delete(f"/api/v1/projects/{self_proj.id}/threads/{tid}").status_code, 200)

        # Get, Update, List filters & direct project test-metrics endpoint
        project_url = f"/api/v1/projects/{self_proj.id}"
        unscanned = self.client.get(project_url)
        self.assertEqual(unscanned.status_code, 200)
        self.assertEqual(
            {key: value for key, value in unscanned.json().items() if key.startswith("sbom_")},
            {
                "sbom_components_total": None,
                "sbom_vuln_critical": None,
                "sbom_vuln_high": None,
                "sbom_vuln_medium": None,
                "sbom_vuln_low": None,
                "sbom_license_issues": None,
                "sbom_scanner": "",
                "sbom_format": "",
                "sbom_report_url": "",
                "sbom_commit_sha": "",
                "sbom_updated_at": None,
                "sbom_has_components": False,
            },
        )
        self.assertEqual(
            self.client.put(
                f"/api/v1/projects/{self_proj.id}",
                data=json.dumps({"name": "ThreadWeaver Self", "status": "ACTIVE"}),
                content_type="application/json",
            ).status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/v1/projects/?search=ThreadWeaver&status=ACTIVE").status_code, 200)
        tm = self.client.post(
            f"/api/v1/projects/{self_proj.id}/test-metrics",
            data=json.dumps({"backend_tests_total": 80, "backend_tests_passed": 80, "backend_coverage_percent": 82.0}),
            content_type="application/json",
        )
        self.assertEqual(tm.status_code, 200)
        self.assertEqual(tm.json()["backend_coverage_percent"], 82.0)

        # SBOM metrics webhook & direct project endpoint (Trivy / JFrog Xray)
        with override_settings(WEBHOOK_SECRET="sbom-metrics-secret"):
            sbom_webhook = self.client.post(
                "/api/v1/projects/sbom-metrics",
                data=json.dumps({
                    "scanner": "trivy",
                    "sbom_format": "CycloneDX 1.5",
                    "components_total": 148,
                    "vuln_critical": 0,
                    "vuln_high": 1,
                    "vuln_medium": 3,
                    "vuln_low": 5,
                    "license_issues": 0,
                    "report_url": "https://ci.example.org/reports/sbom.json",
                    "commit_sha": "14787f1",
                }),
                content_type="application/json",
                headers={"X-Webhook-Secret": "sbom-metrics-secret"},
            )
        self.assertEqual(sbom_webhook.status_code, 200)
        expected_metrics = {
            "sbom_components_total": 148,
            "sbom_vuln_critical": 0,
            "sbom_vuln_high": 1,
            "sbom_vuln_medium": 3,
            "sbom_vuln_low": 5,
            "sbom_license_issues": 0,
            "sbom_scanner": "trivy",
            "sbom_format": "CycloneDX 1.5",
            "sbom_report_url": "https://ci.example.org/reports/sbom.json",
            "sbom_commit_sha": "14787f1",
        }
        ingested = sbom_webhook.json()
        self.assertEqual(ingested["project_id"], str(self_proj.id))
        self.assertIsNotNone(ingested["sbom_updated_at"])
        expected_updated_at = parse_datetime(ingested["sbom_updated_at"])
        self.assertIsNotNone(expected_updated_at)
        self.assertEqual({key: ingested[key] for key in expected_metrics}, expected_metrics)

        for url in (project_url, "/api/v1/projects/", "/api/v1/projects/paged"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                body = response.json()
                if url != project_url:
                    items = body if isinstance(body, list) else body["items"]
                    body = next(item for item in items if item["id"] == str(self_proj.id))
                self.assertEqual({key: body[key] for key in expected_metrics}, expected_metrics)
                self.assertIsNotNone(body["sbom_updated_at"])
                self.assertEqual(parse_datetime(body["sbom_updated_at"]), expected_updated_at)

        sbom_direct = self.client.post(
            f"/api/v1/projects/{self_proj.id}/sbom-metrics",
            data=json.dumps({
                "scanner": "jfrog-xray",
                "sbom_format": "CycloneDX 1.5",
                "components_total": 152,
                "vuln_critical": 0,
                "vuln_high": 0,
                "license_issues": 1,
                "report_url": "https://jfrog.example.internal/ui/scans/123",
            }),
            content_type="application/json",
        )
        self.assertEqual(sbom_direct.status_code, 200)
        self.assertEqual(sbom_direct.json()["sbom_scanner"], "jfrog-xray")
        self.assertEqual(sbom_direct.json()["sbom_license_issues"], 1)

        # TW-465: Explizites null (SBOM fehlt) setzt die Werte auf unbekannt statt alte Zahlen zu behalten.
        sbom_unknown = self.client.post(
            f"/api/v1/projects/{self_proj.id}/sbom-metrics",
            data=json.dumps({"scanner": "cyclonedx+audit", "components_total": None, "license_issues": None}),
            content_type="application/json",
        )
        self.assertEqual(sbom_unknown.status_code, 200)
        self.assertIsNone(sbom_unknown.json()["sbom_components_total"])
        self.assertIsNone(sbom_unknown.json()["sbom_license_issues"])
        self_proj.refresh_from_db()
        self.assertIsNone(self_proj.sbom_components_total)
        self.assertEqual(self_proj.sbom_vuln_critical, 0)

        sbom_bad_url = self.client.post(
            f"/api/v1/projects/{self_proj.id}/sbom-metrics",
            data=json.dumps({"scanner": "trivy", "report_url": "javascript:alert(1)"}),
            content_type="application/json",
        )
        self.assertEqual(sbom_bad_url.status_code, 400)

        # Sync Forgejo (400 if FORGEJO_API_TOKEN missing) & convert-intake
        sf = self.client.post(f"/api/v1/projects/{self_proj.id}/sync-forgejo", content_type="application/json")
        self.assertIn(sf.status_code, (200, 400))

        # Releases & Semver Preview
        rel = self.client.post(
            f"/api/v1/projects/{self_proj.id}/releases/",
            data=json.dumps({"version": "1.2.0", "title": "Release 1.2.0", "release_notes": "Features"}),
            content_type="application/json",
        )
        self.assertIn(rel.status_code, (200, 201))
        self.assertEqual(self.client.get(f"/api/v1/projects/{self_proj.id}/releases/").status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/projects/{self_proj.id}/releases/semver-preview").status_code, 200)


class ThreadStatusUpdateTest(TestCase):
    client_class = ApiReader

    def test_all_board_statuses_can_be_saved(self):
        import json

        project = Project.objects.create(name="Board")
        tid = self.client.post(
            f"/api/v1/projects/{project.id}/threads/",
            data=json.dumps({"title": "Thread"}),
            content_type="application/json",
        ).json()["id"]
        for status in ("PLANNING", "IN_REVIEW", "ACTIVE", "COMPLETED"):
            res = self.client.put(
                f"/api/v1/projects/{project.id}/threads/{tid}",
                data=json.dumps({"title": "Thread", "status": status}),
                content_type="application/json",
            )
            self.assertEqual(res.status_code, 200, (status, res.content[:200]))
            self.assertEqual(res.json()["status"], status)

    def test_thread_out_contains_created_and_updated_at(self):
        """TW-217: Die Oberfläche zeigt Erzeugt/Geändert – die API muss beide Zeitpunkte liefern."""
        import json

        project = Project.objects.create(name="Zeitstempel")
        created = self.client.post(
            f"/api/v1/projects/{project.id}/threads/",
            data=json.dumps({"title": "Thread"}),
            content_type="application/json",
        ).json()
        self.assertTrue(created["created_at"])
        self.assertTrue(created["updated_at"])
        listed = self.client.get(f"/api/v1/projects/{project.id}/threads/").json()
        self.assertEqual(listed[0]["created_at"], created["created_at"])
