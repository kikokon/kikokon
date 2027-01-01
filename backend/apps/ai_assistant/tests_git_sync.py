from unittest.mock import Mock, patch

from django.test import TestCase
from ninja.errors import HttpError

from apps.ai_assistant import automation, release_automation, router, verify_runs
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, ReleaseAutomationRun
from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.ai_assistant.schemas import WorktreeMergeIn
from apps.ai_assistant.worker_service import WorkerService
from apps.projects.models import Project, ProjectRelease
from apps.tasks import services_forgejo
from apps.tasks.models import Task


class GitSyncTests(TestCase):
    def setUp(self):
        project = Project.objects.create(name="Test", repo_path="repo")
        release = ProjectRelease.objects.create(project=project, title="Test", version="1", target_branch="stable")
        self.task = Task.objects.create(title="Test", project=project, release=release, status="IN_PROGRESS")

    def set_up_pending_sync(self):
        self.task.sync_ci_required = True
        self.task.forgejo_pr_number = 7
        self.task.save()
        return {
            "number": 7, "head_ref": "ai/task", "base_ref": "stable", "head_sha": "a" * 40,
            "url": "https://example.org/pull/7", "state": "open", "merged": False, "mergeable": True,
        }

    def wait_after_publish(self, state, *, changed=False, evidence=None):
        pr = self.set_up_pending_sync()
        run = AutomationRun.objects.create(task=self.task, step="PUBLISH", state="ACTIVE", context={"synced": True})
        with patch.object(router, "publish_task_worktree", return_value={
            "waiting_for_ci": True, "head_sha": pr["head_sha"], "pr_number": 7,
        }):
            automation._step_publish(run, self.task)
        with patch.object(services_forgejo, "_api", return_value=("repo", {})), \
                patch.object(services_forgejo, "get_pr", return_value=pr), \
                patch.object(services_forgejo, "get_ci_state", return_value={"state": "pending"}) as ci, \
                patch.object(automation, "check_merge_worktree"), \
                patch.object(automation, "_ci_wait_elapsed", return_value=automation.CI_REPORT_GRACE_SECONDS), \
                patch.object(verify_runs, "evidence_state", return_value=evidence or {"state": "passed"}):
            self.assertEqual(automation._step_ci_wait(run, self.task), automation.WAIT)
            run.refresh_from_db()
            ci.return_value = {"state": state}
            if changed:
                pr["head_sha"] = "b" * 40
            automation._step_ci_wait(run, self.task)
            self.task.refresh_from_db()
            self.assertEqual(services_forgejo.is_current_pr_approved(self.task, pr), not changed and not evidence)
        return run

    def test_auto_approval_after_pending_ci(self):
        run = self.wait_after_publish("success")
        self.assertEqual(run.halt_code, "MERGE_READY")
        self.assertIn("merge", run.halt_actions)
        self.assertFalse(self.task.sync_ci_required)
        self.assertEqual(self.task.status, "APPROVED")

    def test_auto_approval_with_verify_instead_of_ci(self):
        run = self.wait_after_publish("none")
        self.assertEqual(run.halt_code, "MERGE_READY")
        self.assertFalse(self.task.sync_ci_required)

    def test_auto_without_ci_or_commands_requests_po_decision(self):
        self.task.release = None
        self.task.save()
        run = self.wait_after_publish("none", evidence={"state": "no_commands", "required": True, "message": "Fehlt"})
        self.assertEqual(run.halt_code, "MERGE_READY")
        self.assertIn("Begründung", run.halt_reason)
        self.assertNotIn("merge", run.halt_actions)
        self.assertTrue(self.task.sync_ci_required)

    def test_release_merge_rules_after_sync(self):
        child = self.wait_after_publish("success")
        run = ReleaseAutomationRun.objects.create(
            release=self.task.release, current_task=self.task, current_run=child, merge_rule="MANUAL",
        )
        with patch.object(release_automation, "_merged_in_forgejo", return_value=False), \
                patch.object(release_automation, "_auto_merge_allowed", return_value=True), \
                patch.object(automation, "apply_action", return_value=Mock(state="DONE")) as action:
            release_automation._settle_merge_halt(run, child)
            action.assert_not_called()
            run.merge_rule = "AUTO_AFTER_CI"
            release_automation._settle_merge_halt(run, child)
            action.assert_called_once_with(child, "merge", actor=release_automation.AUTO_MERGE_ACTOR)

    def test_auto_approval_rejects_another_head(self):
        run = self.wait_after_publish("success", changed=True)
        self.assertEqual(run.halt_code, "APPROVAL_STALE")
        self.assertTrue(self.task.sync_ci_required)

    def test_manual_approval_clears_flag_but_pending_still_blocks(self):
        pr = self.set_up_pending_sync()
        with patch.object(services_forgejo, "_api", return_value=("repo", {})), \
                patch.object(services_forgejo, "get_ci_state", return_value={"state": "success"}) as ci, \
                patch.object(services_forgejo, "get_pr_settled", return_value=pr), \
                patch("apps.tasks.overlap.merge_check_state", return_value={"ok_to_merge": True}):
            services_forgejo.record_linked_pr_approval(self.task, pr, "po-test")
            self.task.refresh_from_db()
            self.assertFalse(self.task.sync_ci_required)
            self.task.release = None
            self.task.save()
            ci.return_value = {"state": "pending"}
            with self.assertRaises(HttpError):
                router.merge_approved_pull_request(self.task, WorktreeMergeIn(allow_pending_ci=True))

    def test_manual_merge_without_ci(self):
        pr = self.set_up_pending_sync()
        with patch.object(services_forgejo, "_api", return_value=("repo", {})), \
                patch.object(services_forgejo, "find_open_pr", return_value=pr), \
                patch.object(services_forgejo, "get_pr_settled", return_value=pr), \
                patch.object(services_forgejo, "get_ci_state", return_value={"state": "none"}), \
                patch.object(verify_runs, "evidence_state", return_value={"state": "missing", "required": True}) as evidence, \
                patch.object(router, "check_merge_worktree"), patch.object(router, "_record_pr_merge"), \
                patch.object(services_forgejo, "merge_pr") as merge, \
                patch("apps.tasks.overlap.merge_check_state", return_value={"ok_to_merge": True}):
            services_forgejo.create_or_update_pr(self.task, "ai/task", "stable", pr["head_sha"])
            self.task.refresh_from_db()
            evidence.return_value = {"state": "passed"}
            router.merge_approved_pull_request(self.task, WorktreeMergeIn(), actor="po-test")
            evidence.assert_called_with(self.task, pr["head_sha"], "none")
            merge.assert_called_once_with(self.task, pr["head_sha"])
        self.task.refresh_from_db()
        self.assertFalse(self.task.sync_ci_required)

    def test_manual_override_only_for_published_head_without_ci(self):
        pr = self.set_up_pending_sync()
        self.task.release = None
        self.task.save()
        with patch.object(services_forgejo, "_api", return_value=("repo", {})), \
                patch.object(services_forgejo, "find_open_pr", return_value=pr), \
                patch.object(services_forgejo, "get_pr_settled", return_value=pr), \
                patch.object(services_forgejo, "get_ci_state", return_value={"state": "none"}), \
                patch.object(verify_runs, "evidence_state", return_value={"state": "missing", "required": True, "message": "Fehlt"}), \
                patch.object(verify_runs, "record_override") as record, \
                patch.object(router, "check_merge_worktree"), patch.object(router, "_record_pr_merge"), \
                patch.object(services_forgejo, "merge_pr") as merge, \
                patch("apps.tasks.overlap.merge_check_state", return_value={"ok_to_merge": True}):
            services_forgejo.create_or_update_pr(self.task, "ai/task", "stable", pr["head_sha"])
            self.task.refresh_from_db()
            opts = WorktreeMergeIn(accept_no_evidence=True, no_evidence_reason="Manuell geprüft")
            with self.assertRaises(HttpError):
                router.merge_approved_pull_request(self.task, WorktreeMergeIn())
            pr["head_sha"] = "b" * 40
            with self.assertRaises(HttpError):
                router.merge_approved_pull_request(self.task, opts)
            merge.assert_not_called()
            pr["head_sha"] = "a" * 40
            router.merge_approved_pull_request(self.task, opts, actor="po-test")
            record.assert_called_once_with(self.task, opts.no_evidence_reason, pr["head_sha"], actor="po-test")
            merge.assert_called_once()

    def sync(self, response):
        with patch.object(router, "run_in_background") as bg, \
                patch.object(TaskWorktreeService, "_call_remote_worktree", return_value=response) as git, \
                patch.object(TaskWorktreeService, "prepare_worktree", return_value={
                    "supported": True, "worktree_path": "worktree",
                }), patch.object(WorkerService, "execute_cli") as cli, \
                patch.object(router, "_finish_worker_run"):
            run, _ = router.start_sync_run(self.task, "repo", "stable")
            self.assertEqual(run.status, "PENDING")
            git.assert_not_called()
            fn, *args = bg.call_args.args
            fn(*args, **bg.call_args.kwargs)
            git.assert_called_once()
            self.assertEqual(git.call_args.args[0], "sync")
            self.assertEqual(git.call_args.args[1]["base_branch"], "stable")
            run.refresh_from_db()
            return run, cli

    def test_sync_keeps_claude_after_verify(self):
        AgentExecutionRun.objects.create(task=self.task, title="Umsetzung", model_name="claude", status="SUCCESS")
        AgentExecutionRun.objects.create(task=self.task, title="Prüflauf", model_name="Verify", status="SUCCESS")

        with patch.object(router, "start_background_cli_run") as start:
            router.start_sync_run(self.task, "repo", "main")

        self.assertEqual(start.call_args.kwargs["cli"], "claude")

    def test_clean_merge_finishes_without_cli(self):
        run, cli = self.sync({"success": True, "head_sha": "a" * 40})
        cli.assert_not_called()
        self.assertEqual(run.status, "SUCCESS")
        self.assertEqual(run.model_name, "Git")
        self.assertIn("Git", run.summary)

    def test_conflict_and_legacy_worker_use_cli(self):
        for result in ({"conflict": True}, {"legacy": True}):
            with self.subTest(result=result):
                run, cli = self.sync(result)
                cli.assert_called_once()
                self.assertIn("git merge origin/stable", cli.call_args.kwargs["prompt"])
                self.assertIn("KI", str(run.steps))
                run.delete()

    def test_worker_failure_is_not_a_conflict(self):
        run, cli = self.sync({"success": False, "message": "Git-Fehler"})
        cli.assert_not_called()
        self.assertEqual(run.status, "FAILED")

    def test_incomplete_worker_reply_stops_before_publishing(self):
        run, cli = self.sync({"success": True})
        cli.assert_not_called()
        self.assertEqual(run.status, "FAILED")

    def test_old_worker_without_sync_capability_skips_endpoint(self):
        with patch.object(WorkerService, "ensure_awake", return_value={
            "is_awake": True, "status": {"capabilities": ["jobs"]},
        }), patch("apps.ai_assistant.sandbox_service.requests.post") as post:
            result = TaskWorktreeService(auto_wake=True).sync_branch(self.task, "repo", "stable")
            self.assertTrue(result["legacy"])
            post.assert_not_called()

    def test_old_worker_with_unknown_capabilities_returns_404(self):
        with patch.object(WorkerService, "ensure_awake", return_value={"is_awake": True}), \
                patch("apps.ai_assistant.sandbox_service.requests.post", return_value=Mock(status_code=404)):
            result = TaskWorktreeService(auto_wake=True).sync_branch(self.task, "repo", "stable")
            self.assertTrue(result["legacy"])

    def test_sync_invalidates_previous_approval(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_approval={"head_sha": "b" * 40})
        self.sync({"success": True, "head_sha": "a" * 40})
        self.task.refresh_from_db()
        self.assertEqual(self.task.forgejo_pr_approval, {})
        self.assertEqual(self.task.status, "IN_PROGRESS")

    def test_pending_ci_cannot_be_overridden_after_sync(self):
        self.sync({"success": True, "head_sha": "a" * 40})
        self.task.refresh_from_db()
        pr = {"number": 7, "head_sha": "a" * 40, "base_ref": "stable", "state": "open",
              "merged": False, "mergeable": True}
        with patch.object(services_forgejo, "get_pr_settled", return_value=pr), \
                patch.object(services_forgejo, "is_current_pr_approved", return_value=True), \
                patch.object(services_forgejo, "get_ci_state", return_value={"state": "pending"}), \
                patch.object(services_forgejo, "merge_pr") as merge, \
                patch("apps.tasks.overlap.merge_check_state", return_value={"ok_to_merge": True}):
            with self.assertRaisesRegex(HttpError, "grüne CI"):
                router.merge_approved_pull_request(self.task, WorktreeMergeIn(allow_pending_ci=True))
            merge.assert_not_called()

    def test_only_green_ci_for_published_head_grants_approval(self):
        self.sync({"success": True, "head_sha": "a" * 40})
        self.task.refresh_from_db()
        pr = {
            "number": 7, "head_ref": "ai/task", "base_ref": "stable", "head_sha": "a" * 40,
            "url": "https://example.org/pull/7", "state": "open", "merged": False,
        }
        with patch.object(services_forgejo, "_api", return_value=("repo", {})), \
                patch.object(services_forgejo, "find_open_pr", return_value=pr), \
                patch.object(services_forgejo, "get_ci_state") as ci:
            for state in ("pending", "none", "failure", "success"):
                ci.return_value = {"state": state}
                services_forgejo.create_or_update_pr(self.task, "ai/task", "stable", pr["head_sha"])
                self.task.refresh_from_db()
                self.assertEqual(services_forgejo.is_current_pr_approved(self.task, pr), state == "success")
                ci.assert_called_with(self.task, pr["head_sha"])

    def test_pending_ci_links_pr_without_approving_task(self):
        self.sync({"success": True, "head_sha": "a" * 40})
        pr = {
            "number": 7, "head_ref": "ai/task", "base_ref": "stable", "head_sha": "a" * 40,
            "url": "https://example.org/pull/7", "state": "open", "merged": False,
        }
        with patch.object(services_forgejo, "_api", return_value=("repo", {})), \
                patch.object(services_forgejo, "find_open_pr", return_value=pr), \
                patch.object(services_forgejo, "get_ci_state", return_value={"state": "pending"}), \
                patch.object(TaskWorktreeService, "publish_branch", return_value={
                    "success": True, "branch": "ai/task", "base_branch": "stable", "head_sha": pr["head_sha"],
                }):
            result = router.publish_task_worktree(self.task)
        self.assertTrue(result["pushed"])
        self.assertTrue(result["waiting_for_ci"])
        self.assertFalse(result["success"])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "IN_PROGRESS")
        self.assertEqual(self.task.forgejo_pr_number, 7)
        self.assertEqual(self.task.forgejo_pr_approval, {})
