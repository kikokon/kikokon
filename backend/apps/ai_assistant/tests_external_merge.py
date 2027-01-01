import subprocess
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.ai_assistant import automation, release_automation
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, ReleaseAutomationRun
from apps.ai_assistant.router import get_task_pull_request
from apps.ai_assistant.sandbox_service import TaskWorktreeService, WorktreeMergeBlock, check_merge_worktree
from apps.ai_assistant.tests_merge_worktree import CLEAN, DIRTY, HEAD, NEW, OFFLINE, PR
from apps.cicd.services_forgejo import process_forgejo_webhook
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task


@override_settings(FORGEJO_BASE_URL="https://example.org", FORGEJO_API_TOKEN=token_urlsafe())
class ExternalMergeTests(TestCase):
    def setUp(self):
        project = Project.objects.create(name="Test", git_url="https://example.org/team/app.git")
        self.release = ProjectRelease.objects.create(project=project, title="Release", version="1")
        self.task = Task.objects.create(
            project=project, release=self.release, title="Test", status="APPROVED", forgejo_pr_number=12,
            forgejo_pr_approval={"repo": "https://example.org/api/v1/repos/team/app", "number": 12,
                                 "head_sha": HEAD, "base": "main"},
        )
        self.status = self.enterContext(patch.object(TaskWorktreeService, "get_worktree_status", return_value=CLEAN))
        self.discard = self.enterContext(patch.object(TaskWorktreeService, "discard_worktree"))
        self.pr = self.enterContext(patch("apps.tasks.services_forgejo.get_pr", return_value={
            **PR, "state": "closed", "merged": True,
        }))

    def test_unavailable_halt_names_both_paths_for_task_and_release(self):
        self.pr.return_value = PR
        self.status.return_value = OFFLINE
        child = AutomationRun.objects.create(task=self.task, step="CI_WAIT", state="ACTIVE")
        parent = ReleaseAutomationRun.objects.create(
            release=self.release, current_task=self.task, current_run=child, merge_rule="AUTO_AFTER_CI",
        )
        with patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": "success", "description": ""}):
            automation.advance(child.pk)
        child.refresh_from_db()
        release_automation._observe_child(parent, child)
        self.assertEqual(child.halt_code, "WORKTREE_UNAVAILABLE")
        self.assertEqual(parent.halt_code, "MERGE")
        for run in (child, parent):
            self.assertIn("Worker wecken", run.halt_reason)
            self.assertIn("Erneut prüfen und fortsetzen", run.halt_reason)
            self.assertIn("Mit KI umsetzen", run.halt_reason)
            self.assertIn("Board", run.halt_reason)
            self.assertIn("bewusst bestätigen", run.halt_reason)
            self.assertNotIn("merge", run.halt_actions)

    def test_worker_goes_offline_between_halt_and_auto_merge(self):
        self.pr.return_value = PR
        self.status.return_value = OFFLINE
        child = AutomationRun.objects.create(
            task=self.task, step="MERGE", state="HALTED", halt_code="MERGE_READY", halt_actions=["merge", "resume"],
        )
        with patch("apps.tasks.services_forgejo.get_pr_settled", return_value=PR), patch(
            "apps.tasks.services_forgejo.get_ci_state", return_value={"state": "success", "description": ""},
        ):
            automation.apply_action(child, "merge", actor="po-test")
        child.refresh_from_db()
        self.assertEqual(child.halt_code, "WORKTREE_UNAVAILABLE")
        self.assertIn("Worker wecken", child.halt_reason)
        self.assertIn("Mit KI umsetzen", child.halt_reason)
        self.assertNotIn("merge", child.halt_actions)

    def observe_merge(self, *, webhook=False, before_cleanup=None):
        with patch("threading.Thread") as thread, self.captureOnCommitCallbacks(execute=True):
            if webhook:
                process_forgejo_webhook("pull_request", {
                    "action": "closed", "repository": {"html_url": "https://example.org/team/app"},
                    "pull_request": {"number": 12, "title": str(self.task.pk), "merged": True,
                                     "head": {"sha": HEAD}, "base": {"ref": "main"}},
                })
            for _ in range(2):
                self.assertTrue(get_task_pull_request(None, self.task.pk)["merged"])
            self.status.assert_not_called()
            self.discard.assert_not_called()
        self.task.refresh_from_db()
        self.assertTrue(self.task.forgejo_pr_merged)
        self.assertEqual(self.task.status, "REVIEW")
        if before_cleanup:
            before_cleanup()
        with patch("django.db.connections.close_all"):
            for call in thread.call_args_list:
                if call.kwargs["target"].__name__ == "_cleanup_external_merge":
                    call.kwargs["target"](*call.kwargs["args"])

    def test_clean_worktree_discarded_once(self):
        self.observe_merge()
        self.status.assert_called_once_with(self.task, merge_head=HEAD)
        self.discard.assert_called_once_with(self.task, merge_head=HEAD)

    def test_webhook_before_status_read_discards_once(self):
        self.observe_merge(webhook=True)
        self.discard.assert_called_once_with(self.task, merge_head=HEAD)

    def test_new_pr_before_cleanup_preserves_worktree(self):
        def replace_pr():
            Task.objects.filter(pk=self.task.pk).update(forgejo_pr_number=13, forgejo_pr_merged=False)

        self.observe_merge(before_cleanup=replace_pr)
        self.status.assert_not_called()
        self.discard.assert_not_called()

    def test_clean_worktree_behind_merged_head_is_discarded(self):
        self.status.return_value = {**CLEAN, "head_sha": NEW, "remote_relation": "behind"}
        self.observe_merge()
        self.discard.assert_called_once_with(self.task, merge_head=HEAD)

    def test_missing_worktree_preserves_local_branch(self):
        self.status.return_value = {"supported": True, "exists": False}
        self.observe_merge()
        self.status.assert_called_once()
        self.discard.assert_not_called()

    def test_dirty_worktree_preserved(self):
        self.status.return_value = DIRTY
        self.observe_merge()
        self.status.assert_called_once()
        self.discard.assert_not_called()

    def test_local_commits_preserved(self):
        self.status.return_value = {**CLEAN, "head_sha": NEW}
        self.observe_merge()
        self.status.assert_called_once()
        self.discard.assert_not_called()

    def test_running_agent_preserves_worktree(self):
        AgentExecutionRun.objects.create(task=self.task, status="PENDING", phase="LAEUFT")
        self.observe_merge()
        self.status.assert_not_called()
        self.discard.assert_not_called()

    def test_offline_worker_preserves_worktree(self):
        self.status.return_value = OFFLINE
        self.observe_merge()
        self.status.assert_called_once()
        self.discard.assert_not_called()

    def test_discard_error_keeps_merge_visible(self):
        self.discard.side_effect = OSError("Fehler beim Aufräumen")
        with self.assertLogs("apps.cicd.services_forgejo", level="ERROR"):
            self.observe_merge()
        self.discard.assert_called_once()
        self.assertTrue(get_task_pull_request(None, self.task.pk)["merged"])

    def test_missing_pr_head_does_not_use_approval(self):
        self.pr.return_value.pop("head_sha")
        self.observe_merge()
        self.status.assert_not_called()
        self.discard.assert_not_called()

    def test_manual_warning_keeps_original_text(self):
        self.status.return_value = OFFLINE
        with self.assertRaises(WorktreeMergeBlock) as warning:
            check_merge_worktree(self.task, HEAD)
        self.assertEqual(
            warning.exception.message,
            "Worktree nicht prüfbar. Der Worker ist nicht erreichbar oder konnte den Stand nicht ermitteln.",
        )


class GuardedDiscardTests(TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(TemporaryDirectory())) / "repo"
        project = Project.objects.create(name="Test", repo_path=str(self.repo))
        self.task = Task.objects.create(project=project, title="Test")
        self.service = TaskWorktreeService()

    @override_settings(CLI_WORKER_ENABLED=True, WORKER_HOST="worker.example.org")
    def test_remote_cleanup_requires_guarded_endpoint_without_wake(self):
        with patch("apps.ai_assistant.worker_service.WorkerService.ensure_awake") as wake, patch(
            "apps.ai_assistant.sandbox_service.requests.post",
        ) as post:
            post.return_value.status_code = 404
            result = self.service.discard_worktree(self.task, merge_head=HEAD)
        self.assertFalse(result["success"])
        wake.assert_not_called()
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith("/worktree/cleanup-merged"))
        self.assertEqual(post.call_args.kwargs["json"]["merge_head"], HEAD)

    def test_local_cleanup_checks_again_before_removal(self):
        self.repo.mkdir()

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

        git("init", "-q")
        git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-m", "test")
        head = git("rev-parse", "HEAD")
        tree = self.service._worktree_path(self.repo, self.task)
        git("worktree", "add", "-b", self.service._branch_name(self.task), str(tree))
        (tree / "open").write_text("test")
        self.assertFalse(self.service.discard_worktree(self.task, merge_head=head)["success"])
        self.assertTrue((tree / "open").exists())
        (tree / "open").unlink()
        self.assertTrue(self.service.discard_worktree(self.task, merge_head=head)["success"])
        self.assertFalse(tree.exists())
