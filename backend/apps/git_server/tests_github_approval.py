"""TW-774: „Freigeben“, Merge und Automatiklauf mit GitHub. Jede Anfrage an eine andere Adresse lässt den Test scheitern."""
from unittest.mock import patch

from ninja.errors import HttpError

from apps.ai_assistant import automation, release_automation, router, situation_service
from apps.ai_assistant.models import AutomationRun, ReleaseAutomationRun
from apps.ai_assistant.schemas import WorktreeMergeIn
from apps.cicd.services import fetch_main_branch_head
from apps.git_server import check_state, git_server
from apps.git_server.config import GITHUB_LIMITED
from apps.git_server.tests_github import REPO, answer, configured
from apps.git_server.tests_github_work import BRANCH, MERGED, PULLS, SHA, GitHubCase, pull
from apps.tasks import pr_approval
from apps.tasks.models import Task
from config.test_client import ApiReader

LIMITED = "Prüfstatus fehlt noch."
WORKTREE = "apps.ai_assistant.sandbox_service.TaskWorktreeService"
NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}


class ApprovalCase(GitHubCase):
    def setUp(self):
        super().setUp()
        # Bis TW-672 sperrt KIKokon GitHub-Läufe schon vorher. Hier geht es um den Weg dahinter.
        for change in (patch("apps.git_server.config.GITHUB_LIMITED", ""), patch("apps.git_server.github.GITHUB_LIMITED", LIMITED),
                       patch(f"{WORKTREE}.get_worktree_status", return_value=NO_WORKTREE)):
            change.start()
            self.addCleanup(change.stop)

    def merged_pull(self):
        return pull(state="closed", merged_at="2026-12-30T11:00:00Z", merge_commit_sha=MERGED)

    def approve(self):
        pr_approval.record_linked_pr_approval(self.task, git_server().get_pull(self.task), "po-test")
        self.task.refresh_from_db()


class PublishTests(ApprovalCase):
    def publish(self):
        pushed = {"success": True, "pushed": True, "branch": BRANCH, "base_branch": "main", "head_sha": SHA, "changed_files": []}
        with patch(f"{WORKTREE}.publish_branch", return_value=pushed), patch("apps.ai_assistant.router.ensure_worktree_idle"):
            return router.publish_task_worktree(self.task)

    def test_new_pull_is_created(self):
        server = self.on({f"GET {PULLS}": answer(200, []), f"POST {PULLS}": answer(201, pull())})
        result = self.publish()
        self.assertTrue(result["success"], result)
        self.assertEqual((result["pr_number"], result["pr_url"]), (7, f"{REPO}/pull/7"))
        self.assertEqual(len(server.sent("POST")), 1)
        self.task.refresh_from_db()
        self.assertEqual((self.task.forgejo_pr_number, self.task.status), (7, "APPROVED"))

    def test_existing_pull_is_linked(self):
        server = self.on({f"GET {PULLS}": answer(200, [pull()])})
        self.assertTrue(self.publish()["success"])
        self.assertEqual(server.sent("POST"), [])
        self.task.refresh_from_db()
        self.assertEqual(self.task.forgejo_pr_number, 7)

    def test_failure_after_the_push_is_explained(self):
        self.on({f"GET {PULLS}": answer(503)})
        result = self.publish()
        self.assertEqual((result["success"], result["pushed"]), (False, True))
        self.assertIn("GitHub meldet HTTP 503", result["message"])


class MergeTests(ApprovalCase):
    def test_nothing_is_merged_without_a_readable_check_state(self):
        self.linked()
        server = self.on({f"GET {PULLS}/7": answer(200, pull())})
        self.approve()
        with self.assertRaises(HttpError) as caught:
            router.merge_approved_pull_request(self.task, WorktreeMergeIn(allow_pending_ci=True))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn(LIMITED, caught.exception.message)
        self.assertEqual(server.sent("PUT"), [])
        self.task.refresh_from_db()
        self.assertFalse(self.task.forgejo_pr_merged)

    def test_open_question_about_merging_names_the_server(self):
        self.linked()
        self.on({f"GET {PULLS}/7": answer(200, pull(mergeable=None))})
        with patch("apps.git_server.shared.mergeable_wait_seconds", return_value=0), self.assertRaises(HttpError) as caught:
            router.merge_approved_pull_request(self.task, WorktreeMergeIn())
        self.assertIn("GitHub hat die Mergebarkeit", caught.exception.message)

    def test_pull_dialog_shows_why_the_check_state_is_missing(self):
        self.linked()
        self.on({f"GET {PULLS}/7": answer(200, pull())})
        response = ApiReader().get(f"/api/v1/ai/worker/worktree/{self.task.pk}/pr")
        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual((response.json()["ci_state"], response.json()["ci_description"]), ("unknown", LIMITED))

    def test_check_state_is_never_green_when_it_cannot_be_read(self):
        self.assertEqual(check_state(self.task, SHA)["state"], "unknown")
        with configured(GITHUB_API_TOKEN=""):
            state = check_state(self.task, SHA)
        self.assertEqual(state["state"], "unknown")
        self.assertIn("GITHUB_API_TOKEN", state["description"])


class AutomationTests(ApprovalCase):
    def step(self, **routes):
        self.linked(status="APPROVED")
        run = AutomationRun.objects.create(task=self.task, step="CI_WAIT", branch=BRANCH, base_branch="main")
        server = self.on(routes)
        automation._step_ci_wait(run, self.task)
        run.refresh_from_db()
        return run, server

    def test_merged_pull_ends_the_run(self):
        run, _ = self.step(**{f"GET {PULLS}/7": answer(200, self.merged_pull())})
        self.assertEqual(run.state, "DONE")

    def test_run_stops_at_once_when_the_server_cannot_report_checks(self):
        run, server = self.step(**{f"GET {PULLS}/7": answer(200, pull())})
        self.assertEqual(run.state, "HALTED")
        self.assertIn(LIMITED, run.halt_reason)
        self.assertNotIn("merge", run.halt_actions)
        self.assertEqual(server.sent("PUT"), [])

    def test_external_merge_is_taken_over_by_the_release_run(self):
        self.linked(status="APPROVED")
        self.on({f"GET {PULLS}/7": answer(200, self.merged_pull())})
        self.assertTrue(release_automation._merged_in_forgejo(self.task))
        self.task.refresh_from_db()
        self.assertTrue(self.task.forgejo_pr_merged)

    def gate(self, given):
        self.linked(status="REVIEW", forgejo_pr_merged=True)
        run = ReleaseAutomationRun.objects.create(release=self.release, current_task=self.task)
        self.on({f"GET {PULLS}/7": answer(200, given)})
        release_automation._open_gate(run, self.task)
        return run

    def test_gate_reads_the_merge_commit(self):
        gate = self.gate(self.merged_pull()).context["build_gate"]
        self.assertEqual((gate["merge_commit"], gate["repo"], gate["target_branch"]), (MERGED, "team/app", "main"))
        result, reason, _ = release_automation._evaluate_gate(self.task, gate)
        self.assertEqual(result, "UNVERIFIABLE")  # Warten hilft nicht
        self.assertIn(LIMITED, reason)

    def test_gate_names_the_server_when_the_merge_is_missing(self):
        run = self.gate(pull())
        self.assertEqual(run.halt_code, "BUILD_UNVERIFIABLE")
        self.assertIn("GitHub liefert", run.halt_reason)

    def test_situation_stops_asking_a_slow_server(self):
        self.linked()
        Task.objects.create(project=self.project, title="Zweiter", forgejo_pr_number=8, forgejo_pr_url=f"{REPO}/pull/8")
        server = self.on({f"GET {PULLS}/7": answer(200, pull()), f"GET {PULLS}/8": answer(200, pull(8))})
        with patch("apps.ai_assistant.situation_service.monotonic", side_effect=[0, 0, 31]):
            lines = situation_service._pr_lines(self.project)
        self.assertEqual((len(lines), len(server.calls)), (2, 1))
        self.assertIn("weitere Pull-Requests nicht abgefragt", lines[1])

    def test_situation_shows_the_pull(self):
        self.linked()
        self.on({f"GET {PULLS}/7": answer(200, pull())})
        self.assertEqual(situation_service._pr_lines(self.project), [f"- PR #7 ({self.task.task_key}): open, CI unknown, mergebar"])


class MainBranchTests(ApprovalCase):
    def test_head_of_main(self):
        self.on({"GET /repos/team/app/branches/main": [answer(200, {"name": "main", "commit": {"sha": SHA}}), answer(503)]})
        self.assertEqual(fetch_main_branch_head(f"{REPO}.git"), (SHA, ""))
        self.assertEqual(fetch_main_branch_head(f"{REPO}.git"), ("", "GitHub meldet HTTP 503."))
        self.assertEqual(fetch_main_branch_head(""), ("", ""))


class LockTests(GitHubCase):
    def test_github_stays_locked_until_the_check_state_can_be_read(self):
        server = self.on({})
        with patch(f"{WORKTREE}.publish_branch") as publish:
            result = router.publish_task_worktree(self.task)
        self.assertEqual((result["success"], result["message"]), (False, GITHUB_LIMITED))
        publish.assert_not_called()
        self.assertEqual(server.calls, [])
