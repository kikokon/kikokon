from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, override_settings

from config.test_client import ApiReader
from .models import Project, ProjectThread

REPO_ROOT = Path(__file__).resolve().parents[3]


@override_settings(
    FORGEJO_BASE_URL="https://git.example.org",
    FORGEJO_API_TOKEN=uuid4().hex,
    DEPLOY_ALLOWED_HOSTS=["worker.example.org"],
)
class HandbookPullRequestTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(
            name="Testprojekt", git_url="https://git.example.org/team/projekt.git",
            repo_path="repos/projekt",
        )
        self.url = f"/api/v1/projects/{self.project.pk}/handbook/pull-request"
        self.worker = self.enterContext(patch("apps.projects.handbook_pr.WorkerService"))
        self.worker.return_value.base_url = "http://worker.example.org"
        self.worker.return_value.ensure_awake.return_value = {"success": True}
        self.request = self.enterContext(patch("requests.post"))
        self.request.return_value.status_code = 200

    def publish(self, role):
        return self.client.post(self.url, {}, content_type="application/json", HTTP_X_KIKOKON_ROLE=role)

    def test_only_po_and_admin_may_publish(self):
        for role in ("DEVELOPER", "ARCHITECT", "SECURITY", "OPERATOR"):
            self.assertEqual(self.publish(role).status_code, 403)
        self.worker.assert_not_called()
        self.request.assert_not_called()

    def test_wrong_git_server_setting_is_named_before_the_worker_is_used(self):
        with override_settings(GIT_SERVER="gitlab"):
            response = self.publish("ADMIN")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn("GIT_SERVER", response.json()["detail"])
        self.worker.assert_not_called()
        self.request.assert_not_called()

    def test_missing_forgejo_token_stops_before_the_worker_is_used(self):
        with override_settings(FORGEJO_API_TOKEN=" "):
            response = self.publish("ADMIN")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn("Forgejo-Konfiguration", response.json()["detail"])
        self.worker.assert_not_called()

    def test_unchanged_export_returns_message_without_pr(self):
        for role in ("ADMIN", "PRODUCT_OWNER"):
            self.request.reset_mock()
            self.request.return_value.json.side_effect = [
                {"success": True, "base_sha": "a" * 40, "readme": "# Handbuch\n"},
                {"success": True, "changed": False},
            ]
            response = self.publish(role)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertIn("Keine Änderungen", response.json()["message"])
            self.assertEqual(self.request.call_count, 2)

    def test_export_and_pr_for_released_thread(self):
        ProjectThread.objects.create(
            project=self.project, title="Hilfe", status="COMPLETED", public_handbook=True,
            training_markdown="Anleitung",
        )
        ProjectThread.objects.create(project=self.project, title="Intern", status="COMPLETED")
        self.request.return_value.json.side_effect = [
            {"success": True, "base_sha": "a" * 40, "readme": "# Handbuch\n\n- [Alt](alt.md)\n"},
            {"success": True, "changed": True, "pushed": True},
            {"number": 7, "html_url": "https://git.example.org/team/projekt/pulls/7"},
        ]
        response = self.publish("PRODUCT_OWNER")
        self.assertEqual(response.status_code, 200, response.content)
        base, push, pr = self.request.call_args_list
        self.assertTrue(base.args[0].endswith("/repo/handbook-base"))
        self.assertTrue(push.args[0].endswith("/worktree/handbook"))
        data = push.kwargs["json"]
        self.assertEqual(data["base_sha"], "a" * 40)
        self.assertEqual(data["files"], {
            "README.md": "# Handbuch\n\n- [Hilfe](hilfe.md)\n",
            "hilfe.md": "# Hilfe\n\n## Schulung\n\nAnleitung\n",
        })
        self.assertEqual(data["previous"], ["alt.md"])
        self.assertRegex(data["branch"], r"^docs/handbuch-\d{4}-\d{2}-\d{2}-")
        self.assertEqual(pr.args[0], "https://git.example.org/api/v1/repos/team/projekt/pulls")
        self.assertEqual(pr.kwargs["json"], {
            "head": data["branch"], "base": "main", "title": "Handbuch aktualisieren", "body": "",
        })
        self.assertEqual(response.json()["url"], "https://git.example.org/team/projekt/pulls/7")

    def test_worker_failure_never_opens_pr(self):
        self.request.return_value.json.side_effect = [
            {"success": True, "base_sha": "a" * 40, "readme": ""},
            {"success": False, "pushed": False},
        ]
        self.assertEqual(self.publish("ADMIN").status_code, 409)
        self.assertEqual(self.request.call_count, 2)

    def test_worker_error_status_cannot_open_pr(self):
        self.request.return_value.status_code = 500
        self.request.return_value.json.side_effect = [
            {"success": True, "base_sha": "a" * 40, "readme": ""},
            {"success": True, "pushed": True},
            {"number": 7},
        ]
        self.assertEqual(self.publish("ADMIN").status_code, 502)
        self.assertEqual(self.request.call_count, 1)

    def test_rejects_external_repository_before_contacting_worker(self):
        self.project.git_url = "https://other.example.org/team/projekt.git"
        self.project.save()
        self.assertEqual(self.publish("ADMIN").status_code, 409)
        self.worker.return_value.ensure_awake.assert_not_called()
        self.request.assert_not_called()

    def test_docs_handbuch_is_not_in_public_exclude(self):
        exclude_file = REPO_ROOT / "scripts" / "public-exclude.txt"
        if not exclude_file.exists():
            self.skipTest("scripts/public-exclude.txt fehlt im Exportbaum")
        entries = [
            line.strip().rstrip("/")
            for line in exclude_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        for entry in entries:
            self.assertNotIn(entry, ("docs", "docs/handbuch"))
            self.assertFalse(entry.startswith("docs/handbuch/"))
