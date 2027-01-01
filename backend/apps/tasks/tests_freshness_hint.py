import json
from unittest.mock import MagicMock, patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.projects.models import Project
from apps.tasks.models import Task
from config.private_markers import private_only


class TaskDescriptionFreshnessHintTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Freshness Proj", repo_path="/home/runner/repos/ai-taskmanager")
        self.task = Task.objects.create(
            title="Filter in Tasks ergänzen",
            description="Bitte Filter in backend/apps/tasks/router.py ergänzen.",
            project=self.project,
            status="REFINEMENT",
            touch_surface={"status": "DONE", "files": ["backend/apps/tasks/router.py", "frontend/src/pages/TasksPage.tsx"]},
        )

    def test_no_commit_returns_not_stale_with_hint(self):
        res = self.client.get(f"/api/v1/tasks/{self.task.id}/freshness")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertFalse(body["stale"])
        self.assertEqual(body["changed_files"], [])
        self.assertIn("Kein Schärfungs-Commit", body["message"])

    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    @patch("requests.post")
    def test_leaving_refinement_and_updating_description_stamps_main_commit(self, mock_post, mock_status):
        mock_status.return_value = {"is_awake": True}
        mock_post.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "supported": True,
                "success": True,
                "main_commit": "abc1234567890def",
                "changed_files": [],
            },
        )

        # 1) Wechsel REFINEMENT -> TODO setzt refined_at_commit
        r1 = self.client.put(
            f"/api/v1/tasks/{self.task.id}",
            data=json.dumps({"status": "TODO"}),
            content_type="application/json",
        )
        self.assertEqual(r1.status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.refined_at_commit, "abc1234567890def")

        # 2) Beschreibung speichern aktualisiert refined_at_commit auf neuen main-SHA
        mock_post.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "supported": True,
                "success": True,
                "main_commit": "fedcba9876543210",
                "changed_files": [],
            },
        )
        r2 = self.client.put(
            f"/api/v1/tasks/{self.task.id}",
            data=json.dumps({"description": "Aktualisierte Spezifikation nach Rückfrage."}),
            content_type="application/json",
        )
        self.assertEqual(r2.status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.refined_at_commit, "fedcba9876543210")

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status")
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    @patch("requests.post")
    def test_no_change_in_surface_returns_not_stale(self, mock_post, mock_status, mock_wt):
        self.task.refined_at_commit = "1111111"
        self.task.save(update_fields=["refined_at_commit"])
        mock_status.return_value = {"is_awake": True}
        mock_wt.return_value = {"exists": False, "changed_files": []}
        mock_post.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "supported": True,
                "success": True,
                "commit_found": True,
                "since_commit": "1111111",
                "main_commit": "2222222",
                "changed_files": ["docs/README.md", "backend/apps/pulse/router.py"],
            },
        )

        res = self.client.get(f"/api/v1/tasks/{self.task.id}/freshness")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertFalse(body["stale"])
        self.assertEqual(body["changed_files"], [])
        self.assertEqual(body["main_commit"], "2222222")

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status")
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    @patch("requests.post")
    def test_change_in_surface_stage1_and_stage2_marks_stale(self, mock_post, mock_status, mock_wt):
        self.task.refined_at_commit = "1111111"
        self.task.save(update_fields=["refined_at_commit"])
        mock_status.return_value = {"is_awake": True}
        # Stufe 2: zusätzliche Datei im Task-Worktree
        mock_wt.return_value = {"exists": True, "changed_files": ["backend/apps/tasks/schemas.py"]}
        mock_post.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "supported": True,
                "success": True,
                "commit_found": True,
                "since_commit": "1111111",
                "main_commit": "3333333",
                "changed_files": [
                    "backend/apps/tasks/router.py",
                    "backend/apps/tasks/schemas.py",
                    "docs/README.md",
                ],
            },
        )

        res = self.client.get(f"/api/v1/tasks/{self.task.id}/freshness")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["stale"])
        self.assertEqual(
            body["changed_files"],
            ["backend/apps/tasks/router.py", "backend/apps/tasks/schemas.py"],
        )
        self.assertEqual(body["since_commit"], "1111111")
        self.assertEqual(body["main_commit"], "3333333")

    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    def test_sleeping_worker_never_blocks_and_returns_stale_false(self, mock_status):
        self.task.refined_at_commit = "1111111"
        self.task.save(update_fields=["refined_at_commit"])
        mock_status.return_value = {"is_awake": False}

        # Sowohl Freshness-Check als auch Task-Speichern blockieren nicht
        res = self.client.get(f"/api/v1/tasks/{self.task.id}/freshness")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertFalse(body["stale"])
        self.assertIn("schläft", body["message"])

        upd = self.client.put(
            f"/api/v1/tasks/{self.task.id}",
            data=json.dumps({"status": "TODO"}),
            content_type="application/json",
        )
        self.assertEqual(upd.status_code, 200)

    @private_only("scripts/imac_worker_preview_routes.py")
    def test_worker_route_dispatch_validates_commit_hash(self):
        import sys
        from pathlib import Path

        scripts_dir = str(Path(__file__).resolve().parents[3] / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import imac_worker_preview_routes as routes

        status_code, payload = routes.dispatch(
            "/repo/changes-since",
            {"repo_path": "/not-allowed/path", "since_commit": "abc1234"},
        )
        self.assertEqual(status_code, 200)
        self.assertFalse(payload["supported"])
