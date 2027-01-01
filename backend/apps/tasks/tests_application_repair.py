"""Reparatur direkt an einer Anwendung: Task mit Anwendung, ohne Projekt."""
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import Application, task_repo
from apps.tasks.models import Task


class ApplicationRepairTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.app = Application.objects.create(
            name="Tennis-Bespannung",
            git_url="http://192.0.2.221:3030/team/tennis-bespannung.git",
            repo_path="/home/runner/repos/tennis-bespannung",
        )
        self.project = Project.objects.create(
            name="Altprojekt", repo_path="/home/runner/repos/alt", git_url="http://192.0.2.221:3030/team/alt.git"
        )
        self.release = ProjectRelease.objects.create(application=self.app, title="Release", version="1")

    def test_task_repo_prefers_application(self):
        only_app = Task.objects.create(title="Fix", application=self.app)
        both = Task.objects.create(title="Fix 2", application=self.app, project=self.project)
        only_proj = Task.objects.create(title="Fix 3", project=self.project)
        nothing = Task.objects.create(title="Fix 4")
        self.assertEqual(task_repo(only_app), (self.app.git_url, self.app.repo_path))
        self.assertEqual(task_repo(both), (self.app.git_url, self.app.repo_path))
        self.assertEqual(task_repo(only_proj)[1], "/home/runner/repos/alt")
        self.assertEqual(task_repo(nothing), ("", ""))
        svc = TaskWorktreeService()
        self.assertEqual(svc._git_url(only_app), self.app.git_url)
        self.assertEqual(svc._raw_repo_path(only_app), self.app.repo_path)

    def test_create_task_with_application_without_project(self):
        r = self.client.post(
            "/api/v1/tasks",
            data={"title": "Login-Fehler", "description": "500 beim Login", "application_id": str(self.app.id)},
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertIsNone(body["project_id"])
        self.assertEqual(body["application_id"], str(self.app.id))
        self.assertEqual(body["application_name"], "Tennis-Bespannung")
        self.assertTrue(body["has_repo"])
        detail = self.client.get(f"/api/v1/tasks/{body['id']}").json()
        self.assertEqual(detail["application_name"], "Tennis-Bespannung")
        self.assertTrue(detail["has_repo"])
        listed = next(t for t in self.client.get("/api/v1/tasks").json() if t["id"] == body["id"])
        self.assertTrue(listed["has_repo"])

    def test_task_without_repo_reports_has_repo_false(self):
        t = Task.objects.create(title="Ohne Repo")
        self.assertFalse(self.client.get(f"/api/v1/tasks/{t.id}").json()["has_repo"])

    def test_ki_umsetzung_uses_application_repo(self):
        task = Task.objects.create(title="Fix", application=self.app, status="IN_PROGRESS", release=self.release)
        body = {"cli": "claude", "prompt": "Fix", "async_mode": True, "task_id": str(task.id),
                "use_repo_context": True, "use_isolated_worktree": True, "agent_skill": "test-driven-development"}
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            r = self.client.post("/api/v1/ai/worker/execute", data=body, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        args = bg.call_args.args
        self.assertEqual(args[9], self.app.repo_path)   # cwd
        self.assertEqual(args[10], self.app.repo_path)  # repo_override

    def test_application_repo_wins_over_project_id_in_payload(self):
        task = Task.objects.create(
            title="Fix", application=self.app, project=self.project, status="IN_PROGRESS", release=self.release
        )
        body = {"cli": "claude", "prompt": "Fix", "async_mode": True, "task_id": str(task.id), "project_id": str(self.project.id),
                "use_repo_context": True, "use_isolated_worktree": True, "agent_skill": "test-driven-development"}
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            self.client.post("/api/v1/ai/worker/execute", data=body, content_type="application/json")
        self.assertEqual(bg.call_args.args[10], self.app.repo_path)

    @patch("apps.ai_assistant.router.run_in_background")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status")
    def test_sync_with_main_works_without_project(self, status, bg):
        status.return_value = {"supported": True, "exists": True, "base_branch": "main"}
        task = Task.objects.create(title="Fix", application=self.app, status="IN_PROGRESS", release=self.release)
        r = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/sync", data="{}", content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030", FORGEJO_API_TOKEN="t")
    def test_forgejo_api_uses_application_repo(self):
        from apps.tasks.services_forgejo import _api

        task = Task.objects.create(title="Fix", application=self.app)
        base, _headers = _api(task)
        self.assertTrue(base.endswith("/repos/team/tennis-bespannung"), base)

    def test_followups_inherit_application(self):
        from apps.ai_assistant.followups import create_followups

        src = Task.objects.create(title="Fix", application=self.app)
        # LOW wird seit Hotfix 1.0.3 nur ein Hinweis, deshalb hier MEDIUM
        created = create_followups(src, [{"title": "Tests ergänzen", "description": "", "priority": "MEDIUM"}])
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].application_id, self.app.id)
        self.assertIsNone(created[0].project_id)

    def test_forgejo_webhook_finds_task_by_application_repo(self):
        from apps.cicd.services_forgejo import _find_task_for_forgejo_event

        Task.objects.create(title="Anderes Repo", project=self.project, forgejo_issue_number=7)
        app_task = Task.objects.create(title="Fix", application=self.app, forgejo_issue_number=7)
        payload = {"repository": {"html_url": "http://192.0.2.221:3030/team/tennis-bespannung"}}
        self.assertEqual(_find_task_for_forgejo_event(payload, "", issue_number=7), app_task)
