"""Der Zielbranch des Releases gilt für Abzweigen, Vergleichen, Abgleichen und den Pull-Request."""
from unittest.mock import patch

from django.test import TestCase

from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

REMOTE_OK = {"supported": True, "exists": True, "branch": "ai/x", "base_branch": "hotfix/v1", "has_changes": False}


@patch.object(TaskWorktreeService, "_call_remote_worktree", return_value=dict(REMOTE_OK))
class ReleaseBaseBranchTests(TestCase):
    def setUp(self):
        # Repo-Pfad, den es auf diesem Rechner nicht gibt: Der Aufruf geht an den Worker.
        self.project = Project.objects.create(name="P", repo_path="/home/runner/repos/gibt-es-hier-nicht")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0.1", target_branch="hotfix/v1")
        self.task = Task.objects.create(project=self.project, release=self.release, title="Hotfix")
        self.plain = Task.objects.create(project=self.project, title="Ohne Release")

    def _payload(self, remote, action):
        calls = [c for c in remote.call_args_list if c.args[0] == action]
        self.assertEqual(len(calls), 1, remote.call_args_list)
        return calls[0].args[1]

    def test_helper(self, _remote):
        service = TaskWorktreeService()
        self.assertEqual(service.release_base_branch(self.task), "hotfix/v1")
        self.assertEqual(service.release_base_branch(self.plain), "")
        self.release.target_branch = ""
        self.release.save()
        self.task.refresh_from_db()
        self.assertEqual(service.release_base_branch(self.task), "main")

    def test_prepare_branches_off_the_release_target(self, remote):
        TaskWorktreeService().prepare_worktree(self.task)
        self.assertEqual(self._payload(remote, "prepare")["base_branch"], "hotfix/v1")

    def test_status_compares_against_the_release_target(self, remote):
        TaskWorktreeService().get_worktree_status(self.task)
        self.assertEqual(self._payload(remote, "status")["base_branch"], "hotfix/v1")

    def test_publish_uses_the_same_branch(self, remote):
        remote.return_value = {"success": True, "pushed": True, "branch": "ai/x", "base_branch": "hotfix/v1"}
        TaskWorktreeService().publish_branch(self.task)
        self.assertEqual(self._payload(remote, "publish")["base_branch"], "hotfix/v1")

    def test_task_without_release_keeps_the_repo_default(self, remote):
        service = TaskWorktreeService()
        service.prepare_worktree(self.plain)
        service.get_worktree_status(self.plain)
        # Leer: Der Worker nimmt dann wie bisher den Standardbranch des Repos (origin/HEAD).
        self.assertEqual(self._payload(remote, "prepare")["base_branch"], "")
        self.assertEqual(self._payload(remote, "status")["base_branch"], "")

    def test_sync_prompt_names_the_release_target(self, remote):
        Task.objects.filter(id=self.task.id).update(status="IN_PROGRESS")
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            resp = self.client.post(f"/api/v1/ai/worker/worktree/{self.task.id}/sync", content_type="application/json")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self._payload(remote, "status")["base_branch"], "hotfix/v1")
        prompt = bg.call_args.args[4]
        self.assertIn("origin/hotfix/v1", prompt)
        self.assertNotIn("origin/main", prompt)
