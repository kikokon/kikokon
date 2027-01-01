"""TW-515: Freigabe-Push überschreibt keine neueren Commits auf dem Task-Branch.

Auseinandergelaufene Stände halten den Automatiklauf mit sichtbarem Grund an; „Forgejo-Stand einarbeiten“
löst den Halt auf, ohne dass ein Commit verloren geht. Die Git-Logik selbst prüft
tests_worker_preview_routes (echte Repos).
"""
import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

FORGEJO = "http://forgejo.test"
REMOTE = "d" * 40
DIVERGED = {
    "success": False, "pushed": False, "branch_diverged": True, "branch": "ai/tw-1", "remote_sha": REMOTE,
    "remote_only_commits": [{"sha": REMOTE, "subject": "manueller Fix"}],
    "remote_only_files": ["backend/apps/ai_assistant/automation.py"],
    "message": f"Der Zweig ai/tw-1 auf Forgejo ({REMOTE[:12]}) enthält Commits … Nur auf Forgejo:\n- {REMOTE[:12]} manueller Fix",
}
PUBLISHED = {
    "success": True, "pushed": True, "branch": "ai/tw-1", "base_branch": "main", "pr_number": 12,
    "pr_url": f"{FORGEJO}/pulls/12", "message": "Pull-Request #12 aktualisiert.",
}


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
class BranchDivergedTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(title="Login", project=self.project, release=self.release, status="IN_PROGRESS")
        self.headers = {"X-KIKokon-User": "morgan"}

    def _halted_run(self):
        run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="PUBLISH", triggered_by="morgan", context={})
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=dict(DIVERGED)):
            automation.advance(run.id)
        run.refresh_from_db()
        return run

    def _act(self, run, action):
        return self.client.post(
            f"/api/v1/automation/runs/{run.id}/action", data=json.dumps({"action": action}),
            content_type="application/json", headers=self.headers,
        )

    def _advance_with(self, run, result):
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=result) as publish:
            automation.advance(run.id)
        run.refresh_from_db()
        return run, publish

    def test_diverged_branch_halts_with_remote_commits_and_resolution(self, _cli, _bg):
        run = self._halted_run()
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "PUBLISH", "BRANCH_DIVERGED"))
        self.assertIn("manueller Fix", run.halt_reason)
        self.assertEqual(run.halt_actions, ["merge_remote_branch", "resume", "cancel"])
        data = self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()["run"]
        labels = {a["id"]: a["label"] for a in data["halt_actions"]}
        self.assertEqual(labels["merge_remote_branch"], "Forgejo-Stand des Task-Zweigs einarbeiten")

    def test_merge_action_publishes_with_merge_once(self, _cli, _bg):
        run = self._halted_run()
        self.assertEqual(self._act(run, "merge_remote_branch").status_code, 200)
        run.refresh_from_db()
        self.assertEqual(run.step, "PUBLISH")
        run, publish = self._advance_with(run, PUBLISHED)
        self.assertTrue(publish.call_args.kwargs["merge_remote"])
        self.assertEqual((run.state, run.step), ("ACTIVE", "CI_WAIT"))
        self.assertNotIn("merge_remote_branch", run.context)

    def test_resume_retries_without_merging(self, _cli, _bg):
        run = self._halted_run()
        self._act(run, "resume")
        run.refresh_from_db()
        run, publish = self._advance_with(run, dict(DIVERGED))
        self.assertFalse(publish.call_args.kwargs["merge_remote"])
        self.assertEqual(run.halt_code, "BRANCH_DIVERGED")

    def test_merge_action_is_only_offered_for_diverged_branch(self, _cli, _bg):
        run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="PUBLISH", triggered_by="morgan", context={})
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value={"success": False, "message": "x"}):
            automation.advance(run.id)
        run.refresh_from_db()
        self.assertEqual(run.halt_code, "PUBLISH_FAILED")
        self.assertEqual(self._act(run, "merge_remote_branch").status_code, 409)

    def test_service_and_router_pass_merge_flag_and_divergence(self, _cli, _bg):
        from apps.ai_assistant.router import publish_task_worktree
        from apps.ai_assistant.sandbox_service import TaskWorktreeService

        with patch.object(TaskWorktreeService, "_call_remote_worktree", return_value=dict(DIVERGED)) as remote:
            res = publish_task_worktree(self.task, merge_remote=True)
        self.assertTrue(remote.call_args.args[1]["merge_remote"])
        self.assertTrue(res["branch_diverged"])
        self.assertEqual(res["remote_only_commits"][0]["subject"], "manueller Fix")
        self.assertEqual(res["remote_only_files"], ["backend/apps/ai_assistant/automation.py"])
        self.assertFalse(res["pushed"])
