"""TW-405: Merge-Halt prüft Freigabe-SHA (APPROVAL_STALE), Aktion „Aktuellen Stand freigeben“ und strikte Merge-Sperre."""
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from ninja.errors import HttpError

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.ai_assistant.router import merge_approved_pull_request
from apps.ai_assistant.schemas import WorktreeMergeIn
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

FORGEJO = "http://forgejo.test"
REPO_API = f"{FORGEJO}/api/v1/repos/team/tw"
SHA_OLD = "5da89c8a" + "1" * 32
SHA_NEW = "da8876cb" + "2" * 32
SHA_NEWER = "99aabbcc" + "3" * 32
PR_BRANCH = "ai/tw-391"


def _resp(status_code: int, payload=None):
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = payload
    r.text = json.dumps(payload) if payload is not None else ""
    return r


def _forgejo_pr(sha: str = SHA_NEW, *, number: int = 542, head_ref: str = PR_BRANCH, base_ref: str = "main"):
    return {
        "number": number,
        "html_url": f"{FORGEJO}/team/tw/pulls/{number}",
        "state": "open",
        "merged": False,
        "mergeable": True,
        "updated_at": "2026-12-20T15:00:00Z",
        "head": {"ref": head_ref, "sha": sha},
        "base": {"ref": base_ref},
        "title": "[TW-391] Beispiel-PR",
    }


def _green_ci():
    return {
        "state": "success",
        "statuses": [
            {
                "context": "CI / tests (pull_request)",
                "status": "success",
                "target_url": f"{FORGEJO}/team/tw/actions/runs/51",
                "updated_at": "2026-12-20T15:05:00Z",
            },
        ],
    }


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="secret-token")
class ApprovalStaleMergeHaltTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="TW",
            repo_path="/home/runner/tw",
            git_url=f"{FORGEJO}/team/tw.git",
        )
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1.0")
        self.task = Task.objects.create(
            title="Manueller Push nach Freigabe",
            project=self.project,
            release=self.release,
            status="APPROVED",
            forgejo_pr_number=542,
            forgejo_pr_url=f"{FORGEJO}/team/tw/pulls/542",
            forgejo_pr_approval={
                "repo": REPO_API,
                "number": 542,
                "head_sha": SHA_OLD,
                "base": "main",
            },
        )
        self.headers = {"X-KIKokon-User": "morgan"}

    def _create_ci_wait_run(self) -> AutomationRun:
        return AutomationRun.objects.create(
            task=self.task,
            state="ACTIVE",
            step="CI_WAIT",
            branch=PR_BRANCH,
            base_branch="main",
            context={"pr_number": 542, "pr_url": self.task.forgejo_pr_url},
            triggered_by="morgan",
        )

    def _act(self, run_id, action: str):
        return self.client.post(
            f"/api/v1/automation/runs/{run_id}/action",
            data=json.dumps({"action": action}),
            content_type="application/json",
            headers=self.headers,
        )

    @patch("apps.tasks.services_forgejo.requests")
    def test_stale_approval_with_green_ci_halts_with_approval_stale_and_both_sha7(self, req):
        run = self._create_ci_wait_run()
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_NEW)),
            _resp(200, _green_ci()),
        ]

        outcome = automation.advance(run.id)
        run.refresh_from_db()

        self.assertEqual(outcome, automation.STOP)
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "MERGE", "APPROVAL_STALE"))
        self.assertIn(f"Freigabe gilt für {SHA_OLD[:7]}, aktueller PR-Stand ist {SHA_NEW[:7]}", run.halt_reason)
        self.assertNotIn("merge", run.halt_actions)
        self.assertIn("approve_current_head", run.halt_actions)
        serialized = automation.serialize(run)
        labels = {a["id"]: a["label"] for a in serialized["halt_actions"]}
        self.assertEqual(labels["approve_current_head"], "Aktuellen Stand freigeben")
        self.assertNotIn("merge", labels)

    @patch("apps.tasks.services_forgejo.requests")
    def test_stale_approval_without_green_ci_does_not_offer_approve_action(self, req):
        run = self._create_ci_wait_run()
        # Direktaufruf von _merge_halt mit nicht-grüner CI (z. B. Repo ohne CI-Status)
        req.get.return_value = _resp(200, _forgejo_pr(SHA_NEW))

        outcome = automation._merge_halt(
            run, self.task, 542, "Für diesen Stand ist keine CI-Prüfung gemeldet.", ci_green=False,
        )
        run.refresh_from_db()

        self.assertEqual(outcome, automation.STOP)
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "MERGE", "APPROVAL_STALE"))
        self.assertIn(f"Freigabe gilt für {SHA_OLD[:7]}, aktueller PR-Stand ist {SHA_NEW[:7]}", run.halt_reason)
        self.assertNotIn("approve_current_head", run.halt_actions)
        self.assertNotIn("merge", run.halt_actions)
        self.assertEqual(run.halt_actions, ["resume", "cancel"])

    @patch("apps.tasks.services_forgejo.requests")
    def test_unreadable_ci_never_offers_or_grants_the_approval(self, req):
        run = self._create_ci_wait_run()
        req.get.side_effect = lambda url, **_: _resp(200, _forgejo_pr(SHA_NEW)) if "/pulls/" in url else _resp(500, {})
        automation._merge_halt(run, self.task, 542, "CI nicht lesbar.")
        run.refresh_from_db()
        self.assertEqual(run.halt_code, "APPROVAL_STALE")
        self.assertNotIn("approve_current_head", run.halt_actions)

        run = AutomationRun.objects.get(pk=run.pk)
        run.state, run.step = "ACTIVE", "CI_WAIT"
        with patch("apps.ai_assistant.automation._approve_pr_head_locked") as approve:
            automation._reapprove_current_pr_head(run, self.task, dict(run.context), {"head_sha": SHA_NEW})
        approve.assert_not_called()

    @patch("apps.tasks.services_forgejo.requests")
    def test_situation_names_the_ci_state_of_the_current_head(self, req):
        from apps.ai_assistant.situation_service import _pr_lines

        req.get.side_effect = lambda url, **_: (
            _resp(200, _forgejo_pr(SHA_NEW)) if "/pulls/" in url else _resp(200, _green_ci()) if SHA_NEW in url else _resp(404, {})
        )
        self.assertIn("CI success", _pr_lines(self.project)[0])

    @patch("apps.ai_assistant.automation.run_in_background")
    @patch("apps.tasks.services_forgejo.requests")
    def test_approve_current_head_action_runs_async_updates_approval_and_reaches_merge_ready(self, req, bg):
        run = self._create_ci_wait_run()
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_NEW)),
            _resp(200, _green_ci()),
        ]
        automation.advance(run.id)
        run.refresh_from_db()
        self.assertEqual(run.halt_code, "APPROVAL_STALE")

        # 1. Klick auf „Aktuellen Stand freigeben“: kein synchroner Forgejo-Aufruf im Request, Historie + Background-Worker
        req.get.reset_mock(side_effect=True)
        req.post.reset_mock()
        res = self._act(run.id, "approve_current_head")
        self.assertEqual(res.status_code, 200, res.content)
        req.get.assert_not_called()
        req.post.assert_not_called()
        bg.assert_called_once()

        run.refresh_from_db()
        self.assertEqual((run.state, run.step), ("ACTIVE", "MERGE"))
        self.assertTrue(any("Aktuellen Stand freigeben" in (h.get("note") or "") for h in run.history))

        # 2. Hintergrund-Worker prüft PR + grüne CI, ruft create_or_update_pr auf und geht auf MERGE_READY
        pr_payload = _forgejo_pr(SHA_NEW)
        req.get.side_effect = [
            _resp(200, pr_payload),      # get_pr
            _resp(200, _green_ci()),     # get_ci_state
            _resp(200, [pr_payload]),    # find_open_pr in create_or_update_pr
        ]
        outcome = automation.advance(run.id)
        run.refresh_from_db()
        self.task.refresh_from_db()

        self.assertEqual(outcome, automation.STOP)
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "MERGE", "MERGE_READY"))
        self.assertEqual(self.task.forgejo_pr_approval["head_sha"], SHA_NEW)
        self.assertIn("merge", run.halt_actions)
        req.post.assert_not_called()  # PR existiert bereits, kein neuer PR und kein Merge

    @patch("apps.ai_assistant.automation.run_in_background")
    @patch("apps.tasks.services_forgejo.requests")
    def test_approve_current_head_does_not_approve_if_head_changed_before_worker_runs(self, req, bg):
        run = self._create_ci_wait_run()
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_NEW)),
            _resp(200, _green_ci()),
        ]
        automation.advance(run.id)
        self.assertEqual(self._act(run.id, "approve_current_head").status_code, 200)

        # Inzwischen wurde ein weiterer Commit SHA_NEWER gepusht
        req.get.reset_mock(side_effect=True)
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_NEWER)),  # get_pr in _reapprove_current_pr_head
            _resp(200, _forgejo_pr(SHA_NEWER)),  # get_pr in _step_ci_wait
            _resp(200, _green_ci()),             # get_ci_state in _step_ci_wait
        ]
        outcome = automation.advance(run.id)
        run.refresh_from_db()
        self.task.refresh_from_db()

        self.assertEqual(outcome, automation.STOP)
        self.assertEqual(run.halt_code, "APPROVAL_STALE")
        self.assertIn(SHA_NEWER[:7], run.halt_reason)
        # Alte Freigabe wurde NICHT still auf SHA_NEWER hochgezogen
        self.assertEqual(self.task.forgejo_pr_approval["head_sha"], SHA_OLD)

    @patch("apps.tasks.services_forgejo.requests")
    def test_merge_gate_remains_strict_without_approval_of_current_head(self, req):
        req.get.return_value = _resp(200, _forgejo_pr(SHA_NEW))
        with self.assertRaises(HttpError) as ctx:
            merge_approved_pull_request(self.task, WorktreeMergeIn(), actor="morgan")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("aktuellen Pull-Request-Stand", ctx.exception.message)
        req.post.assert_not_called()

    @patch("apps.ai_assistant.automation.run_in_background")
    @patch("apps.tasks.services_forgejo.requests")
    def test_approve_current_head_does_not_approve_if_ci_is_no_longer_green(self, req, bg):
        run = self._create_ci_wait_run()
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_NEW)),
            _resp(200, _green_ci()),
        ]
        automation.advance(run.id)
        self.assertEqual(self._act(run.id, "approve_current_head").status_code, 200)

        red_ci = {
            "state": "failure",
            "statuses": [
                {
                    "context": "CI / tests (pull_request)",
                    "status": "failure",
                    "target_url": f"{FORGEJO}/team/tw/actions/runs/52",
                    "updated_at": "2026-12-20T15:10:00Z",
                },
            ],
        }
        req.get.reset_mock(side_effect=True)
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_NEW)),  # get_pr in _reapprove_current_pr_head
            _resp(200, red_ci),                # get_ci_state in _reapprove_current_pr_head
            _resp(200, _forgejo_pr(SHA_NEW)),  # get_pr in _step_ci_wait
            _resp(200, red_ci),                # get_ci_state in _step_ci_wait
        ]
        outcome = automation.advance(run.id)
        run.refresh_from_db()
        self.task.refresh_from_db()

        self.assertEqual(outcome, automation.STOP)
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "CI_WAIT", "CI_FAILED"))
        self.assertEqual(self.task.forgejo_pr_approval["head_sha"], SHA_OLD)

    @patch("apps.ai_assistant.automation.run_in_background")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status")
    @patch("apps.tasks.services_forgejo.requests")
    def test_ci_resume_publish_updates_approval_so_green_ci_reaches_merge_ready(self, req, wt_status, pub_branch, bg):
        """Bezug TW-401: Push aus „Erneut prüfen“ setzt die Freigabe auf den neuen Head."""
        run = AutomationRun.objects.create(
            task=self.task,
            state="HALTED",
            step="CI_WAIT",
            halt_code="CI_FAILED",
            halt_reason="CI fehlgeschlagen",
            halt_actions=["restart_ci", "retry_run", "resume", "cancel"],
            branch=PR_BRANCH,
            base_branch="main",
            context={"pr_number": 542, "pr_url": self.task.forgejo_pr_url, "last_failed_ci_sha": SHA_OLD},
            triggered_by="morgan",
        )
        self.assertEqual(self._act(run.id, "resume").status_code, 200)
        wt_status.return_value = {
            "supported": True,
            "exists": True,
            "branch": PR_BRANCH,
            "base_branch": "main",
            "worktree_path": "/home/runner/tw/.threadweaver-worktrees/tw-391",
            "head_sha": SHA_NEW,
            "has_changes": True,
            "changed_files": ["backend/apps/ai_assistant/automation.py"],
            "uncommitted_files": [],
        }
        pub_branch.return_value = {
            "success": True,
            "pushed": True,
            "branch": PR_BRANCH,
            "base_branch": "main",
            "head_sha": SHA_NEW,
            "behind": 0,
            "changed_files": ["backend/apps/ai_assistant/automation.py"],
        }
        pr_new = _forgejo_pr(SHA_NEW)
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_OLD)),  # get_pr in _step_ci_wait (worktree check)
            _resp(200, [pr_new]),              # find_open_pr in create_or_update_pr
            _resp(200, pr_new),                # get_pr in _step_ci_wait after PUBLISH
            _resp(200, _green_ci()),           # get_ci_state in _step_ci_wait
        ]

        outcome = automation.advance(run.id)
        run.refresh_from_db()
        self.task.refresh_from_db()

        self.assertEqual(outcome, automation.STOP)
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "MERGE", "MERGE_READY"))
        self.assertEqual(self.task.forgejo_pr_approval["head_sha"], SHA_NEW)
        self.assertIn("merge", run.halt_actions)

