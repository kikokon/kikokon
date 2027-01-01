import json
from secrets import token_urlsafe
from unittest.mock import patch

import requests
from django.test import TestCase, override_settings
from ninja.errors import HttpError

from apps.ai_assistant import automation, release_automation
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, ReleaseAutomationRun
from apps.ai_assistant.router import get_task_pull_request, publish_task_worktree
from apps.ai_assistant.sandbox_service import WorktreeMergeBlock, check_merge_worktree
from apps.projects.models import Project, ProjectRelease
from apps.projects.services_release_merge import merge_release
from apps.tasks.models import Task

HEAD = "a" * 40
NEW = "b" * 40
PR = {"number": 12, "url": "https://example.org/pulls/12", "state": "open", "merged": False,
      "mergeable": True, "head_sha": HEAD, "head_ref": "ai/tw-1", "base_ref": "main"}
CLEAN = {"supported": True, "exists": True, "head_sha": HEAD, "uncommitted_files": []}
DIRTY = {**CLEAN, "uncommitted_files": ["a.py", "b.py"]}
OFFLINE = {"supported": False, "exists": False}


@override_settings(FORGEJO_BASE_URL="https://example.org", FORGEJO_API_TOKEN=token_urlsafe())
class MergeWorktreeTests(TestCase):
    def setUp(self):
        project = Project.objects.create(name="Test", git_url="https://example.org/team/app.git")
        self.release = ProjectRelease.objects.create(project=project, title="Release", version="1")
        self.task = Task.objects.create(
            project=project, release=self.release, title="Test", status="APPROVED", forgejo_pr_number=12,
            forgejo_pr_approval={"repo": "https://example.org/api/v1/repos/team/app", "number": 12,
                                 "head_sha": HEAD, "base": "main"},
        )
        self.run = AutomationRun.objects.create(task=self.task, step="CI_WAIT", state="ACTIVE")
        self.status = self.mock("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", DIRTY)
        self.pr = self.mock("apps.tasks.services_forgejo.get_pr", PR)
        self.settled = self.mock("apps.tasks.services_forgejo.get_pr_settled", PR)
        self.ci = self.mock("apps.tasks.services_forgejo.get_ci_state", {"state": "success", "description": ""})
        self.merge = self.mock("apps.tasks.services_forgejo.merge_pr")
        self.mock("apps.projects.services_release_merge.get_pr", PR)
        self.mock("apps.projects.services_release_merge.get_ci_state", self.ci.return_value)
        self.mock("apps.projects.services_release_merge.merge_pr", self.merge)
        self.publish = self.mock("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch")
        self.mock("apps.ai_assistant.automation.run_in_background")
        self.mock("apps.ai_assistant.router.run_in_background")
        self.discard = self.mock("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree")

    def mock(self, name, result=None):
        stub = patch(name, return_value=result)
        self.addCleanup(stub.stop)
        return stub.start()

    def advance(self):
        automation.advance(self.run.pk)
        self.run.refresh_from_db()

    def act(self, action):
        automation.apply_action(self.run, action, actor="po-test")
        self.advance()

    def manual_merge(self, **body):
        return self.client.post(
            f"/api/v1/ai/worker/worktree/{self.task.pk}/pr/merge", data=json.dumps(body),
            content_type="application/json", headers={"X-KIKokon-Role": "PRODUCT_OWNER", "X-KIKokon-User": "po-test"},
        )

    def test_merge_halt_and_resume_require_explicit_publication(self):
        self.advance()
        self.assertNotIn("merge", self.run.halt_actions)
        self.assertIn("2 Dateien", self.run.halt_reason)
        self.assertIn("noch nicht im Pull-Request", self.run.halt_reason)
        self.assertIn("publish_update", self.run.halt_actions)
        self.assertEqual(automation.ACTION_LABELS["publish_update"], "Freigeben (PR aktualisieren)")
        self.act("resume")
        self.assertNotIn("merge", self.run.halt_actions)
        self.publish.assert_not_called()
        self.status.return_value = CLEAN
        self.act("resume")
        self.assertIn("merge", self.run.halt_actions)
        self.status.return_value = {**CLEAN, "head_sha": NEW, "changed_files": ["a.py"]}
        self.act("resume")
        self.assertNotIn("merge", self.run.halt_actions)
        self.assertIn("publish_update", self.run.halt_actions)
        self.assertIn("1 Datei", self.run.halt_reason)

    def test_publication_requires_new_head_and_green_ci(self):
        self.advance()
        self.publish.return_value = {"success": True, "branch": PR["head_ref"], "base_branch": "main", "head_sha": NEW}
        self.mock("apps.tasks.services_forgejo.find_open_pr", {**PR, "head_sha": NEW})
        self.act("publish_update")
        self.publish.assert_called_once()
        self.assertEqual(self.run.step, "CI_WAIT")
        self.assertNotIn("merge", self.run.halt_actions)
        self.task.refresh_from_db()
        self.assertEqual(self.task.forgejo_pr_approval["head_sha"], NEW)
        self.pr.return_value = {**PR, "head_sha": NEW}
        self.status.return_value = {**CLEAN, "head_sha": NEW}
        self.ci.return_value = {"state": "failure", "description": "Fehler"}
        self.advance()
        self.assertEqual(self.run.halt_code, "CI_FAILED")
        self.assertNotIn("merge", self.run.halt_actions)
        self.ci.return_value = {"state": "success", "description": ""}
        self.act("resume")
        self.assertIn("merge", self.run.halt_actions)
        self.assertEqual(self.ci.call_args.args[1], NEW)
        self.merge.assert_not_called()

    def test_resume_from_merge_checks_worktree_even_while_ci_is_pending(self):
        self.status.return_value = CLEAN
        self.advance()
        self.status.return_value = DIRTY
        self.ci.return_value = {"state": "pending", "description": ""}
        self.act("resume")
        self.assertEqual(self.run.halt_code, "WORKTREE_CHANGED")
        self.assertIn("publish_update", self.run.halt_actions)
        self.publish.assert_not_called()

    def test_new_head_needs_its_own_approval(self):
        self.pr.return_value = {**PR, "head_sha": NEW}
        self.status.return_value = {**CLEAN, "head_sha": NEW}
        self.advance()
        self.assertEqual(self.run.halt_code, "APPROVAL_STALE")
        self.assertNotIn("merge", self.run.halt_actions)

    def test_missing_worktree_allows_merge(self):
        self.status.return_value = {"supported": True, "exists": False}
        self.advance()
        self.assertIn("merge", self.run.halt_actions)

    def test_worker_tracking_ref_cannot_hide_local_commits(self):
        self.status.return_value = {
            **CLEAN, "head_sha": NEW, "remote_sha": NEW, "remote_relation": "equal", "changed_files": ["a.py"],
        }
        self.advance()
        self.assertNotIn("merge", self.run.halt_actions)
        self.assertIn("publish_update", self.run.halt_actions)

    def test_release_halt_shows_task_actions(self):
        self.advance()
        parent = ReleaseAutomationRun.objects.create(
            release=self.release, current_task=self.task, current_run=self.run, merge_rule="AUTO_AFTER_CI",
        )
        release_automation._observe_child(parent, self.run)
        self.assertEqual(parent.halt_code, "MERGE")
        self.assertIn("noch nicht im Pull-Request", parent.halt_reason)
        self.merge.assert_not_called()

    def test_manual_merge_requires_confirmation_for_current_warning(self):
        warning = self.manual_merge().json()
        self.assertFalse(warning["success"])
        self.assertIn("noch nicht im Pull-Request", warning["message"])
        self.merge.assert_not_called()
        self.status.return_value = OFFLINE
        changed = self.manual_merge(worktree_confirmation=warning["worktree_confirmation"]).json()
        self.assertIn("Worktree nicht prüfbar", changed["message"])
        self.merge.assert_not_called()
        self.assertTrue(self.manual_merge(worktree_confirmation=changed["worktree_confirmation"]).json()["success"])
        self.merge.assert_called_once()
        self.discard.assert_not_called()

    def test_confirmed_dirty_merge_preserves_worktree(self):
        warning = self.manual_merge().json()
        self.assertTrue(self.manual_merge(worktree_confirmation=warning["worktree_confirmation"]).json()["success"])
        self.merge.assert_called_once()
        self.discard.assert_not_called()

    def test_external_merge_does_not_discard_local_edits_on_status_read(self):
        self.pr.return_value = {**PR, "state": "closed", "merged": True}
        self.assertTrue(get_task_pull_request(None, self.task.pk)["merged"])
        self.task.refresh_from_db()
        self.assertTrue(self.task.forgejo_pr_merged)
        self.discard.assert_not_called()

    def test_previously_merged_pr_does_not_discard_unchecked_worktree(self):
        self.settled.return_value = {**PR, "state": "closed", "merged": True}
        self.status.return_value = OFFLINE
        self.assertTrue(self.manual_merge().json()["success"])
        self.discard.assert_not_called()

    def test_release_and_auto_merge_stop_even_if_worktree_changed_after_halt(self):
        self.status.return_value = CLEAN
        self.advance()
        parent = ReleaseAutomationRun.objects.create(
            release=self.release, current_task=self.task, current_run=self.run, merge_rule="AUTO_AFTER_CI",
        )
        for state, reason in [(DIRTY, "noch nicht im Pull-Request"), (OFFLINE, "Worktree nicht prüfbar")]:
            self.status.return_value = state
            self.assertIn(reason, merge_release(self.release)["skipped"][0]["message"])
            self.status.return_value = CLEAN
            self.act("resume")
            self.status.return_value = state
            child, _ = release_automation._settle_merge_halt(parent, self.run)
            self.assertIn(reason, child.halt_reason)
            self.assertNotIn("merge", child.halt_actions)
            self.merge.assert_not_called()

    def test_running_agent_blocks_publication_and_merge(self):
        self.advance()
        AgentExecutionRun.objects.create(task=self.task, status="PENDING", phase="LAEUFT")
        self.act("publish_update")
        self.assertIn("KI-Lauf", self.run.halt_reason)
        self.assertNotIn("publish_update", self.run.halt_actions)
        self.assertNotIn("merge", self.run.halt_actions)
        self.assertEqual(self.manual_merge().status_code, 409)
        with self.assertRaises(HttpError):
            publish_task_worktree(self.task)
        self.merge.assert_not_called()
        self.publish.assert_not_called()


class MergeProbeTests(TestCase):
    @override_settings(CLI_WORKER_ENABLED=True, WORKER_HOST="worker.example.org")
    def test_timeout_does_not_wake_worker(self):
        project = Project.objects.create(name="Test", repo_path="example-repo")
        task = Task.objects.create(project=project, title="Test")
        with patch("apps.ai_assistant.worker_service.WorkerService.ensure_awake") as wake, patch(
            "apps.ai_assistant.sandbox_service.requests.post", side_effect=requests.Timeout,
        ) as post:
            with self.assertRaisesMessage(WorktreeMergeBlock, "Worktree nicht prüfbar"):
                check_merge_worktree(task, HEAD)
        wake.assert_not_called()
        self.assertEqual(post.call_args.kwargs["timeout"], 2)
        self.assertEqual(post.call_args.kwargs["json"]["merge_head"], HEAD)
        self.assertNotIn("sync_remote", post.call_args.kwargs["json"])
