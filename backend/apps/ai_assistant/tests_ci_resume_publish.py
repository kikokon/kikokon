"""TW-401: „Erneut prüfen und fortsetzen“ aus CI_FAILED/CI_TIMEOUT/CONFLICT prüft den Worktree und pusht neue Änderungen."""
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation
from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.models import AutomationRun
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

FORGEJO = "http://forgejo.test"
SHA_1 = "5da89c8a" + "1" * 32
SHA_2 = "9f8e7d6c" + "2" * 32


def _json_response(payload, status_code: int = 200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.text = json.dumps(payload)
    resp.raise_for_status.return_value = None
    return resp


def _pr(sha: str = SHA_1, *, number: int = 42, mergeable: bool = True):
    return {
        "number": number,
        "url": f"{FORGEJO}/team/tw/pulls/{number}",
        "state": "open",
        "merged": False,
        "mergeable": mergeable,
        "head_ref": "ai/tw-401",
        "base_ref": "main",
        "head_sha": sha,
        "updated_at": "2026-12-20T14:00:00Z",
    }


def _wt_status(*, head_sha: str = SHA_1, uncommitted_files=None, exists: bool = True, supported: bool = True):
    uncommitted = list(uncommitted_files or [])
    return {
        "supported": supported,
        "exists": exists,
        "branch": "ai/tw-401",
        "base_branch": "main",
        "worktree_path": "/home/runner/repos/.threadweaver-worktrees/tw-tw-401",
        "head_sha": head_sha,
        "has_changes": True,
        "changed_files": sorted(set(["backend/apps/ai_assistant/automation.py", *uncommitted])),
        "uncommitted_files": uncommitted,
        "ahead": 1,
        "behind": 0,
        "pushed": not uncommitted and head_sha == SHA_1,
    }


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="secret-token")
class CiResumeWorktreeCheckTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="TW",
            repo_path="/home/runner/repos/tw-nonexistent-remote",
            git_url=f"{FORGEJO}/team/tw.git",
        )
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(
            title="CI-Resume Worktree-Prüfung",
            project=self.project,
            release=self.release,
            status="APPROVED",
            forgejo_pr_number=42,
            forgejo_pr_url=f"{FORGEJO}/team/tw/pulls/42",
        )
        self.headers = {"X-KIKokon-User": "morgan"}

    def _create_halted_ci_run(self, halt_code: str, *, head_sha: str = SHA_1, extra_ctx=None) -> AutomationRun:
        actions = {
            "CI_FAILED": ["restart_ci", "retry_run", "resume", "cancel"],
            "CI_TIMEOUT": ["resume", "cancel"],
            "CONFLICT": ["sync", "resume", "cancel"],
        }[halt_code]
        ctx = {"pr_number": 42, "pr_url": self.task.forgejo_pr_url, **(extra_ctx or {})}
        if halt_code == "CI_FAILED" and "last_failed_ci_sha" not in ctx:
            ctx["last_failed_ci_sha"] = head_sha
        return AutomationRun.objects.create(
            task=self.task,
            state="HALTED",
            step="CI_WAIT",
            halt_code=halt_code,
            halt_reason=f"Halt {halt_code}",
            halt_actions=actions,
            branch="ai/tw-401",
            base_branch="main",
            context=ctx,
            triggered_by="morgan",
        )

    def _resume_via_api(self, run: AutomationRun):
        with patch("apps.ai_assistant.automation.run_in_background") as bg:
            res = self.client.post(
                f"/api/v1/automation/runs/{run.id}/action",
                data=json.dumps({"action": "resume"}),
                content_type="application/json",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200, res.content)
        bg.assert_called_once()
        run.refresh_from_db()
        return run

    def test_resume_from_ci_failed_with_uncommitted_changes_goes_to_publish_and_pushes(self):
        run = self._create_halted_ci_run("CI_FAILED")
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status") as wt_status:
            run = self._resume_via_api(run)
            # Worker wird nicht synchron im HTTP-Request geweckt/abgefragt
            wt_status.assert_not_called()

        wt = _wt_status(head_sha=SHA_1, uncommitted_files=["backend/apps/ai_assistant/automation.py"])
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt,
        ) as wt_mock, patch(
            "apps.tasks.services_forgejo.get_pr",
            side_effect=[_pr(SHA_1), _pr(SHA_2)],
        ), patch(
            "apps.ai_assistant.router.publish_task_worktree",
            return_value={"success": True, "pushed": True, "pr_number": 42, "pr_url": self.task.forgejo_pr_url, "message": "PR #42 aktualisiert."},
        ) as publish, patch(
            "apps.tasks.services_forgejo.get_ci_state",
            return_value={"state": "pending", "description": ""},
        ) as ci_state:
            # 1. Einzelschritt: geht von CI_WAIT zurück zu PUBLISH
            outcome = automation.step(run)
            run.refresh_from_db()
            self.assertEqual((outcome, run.state, run.step), (automation.NEXT, "ACTIVE", "PUBLISH"))
            wt_mock.assert_called_once()

            # 2. Weiterlaufen: PUBLISH ruft publish_task_worktree auf und wartet auf neue PR-CI
            outcome = automation.advance(run.id)
            run.refresh_from_db()
            self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "CI_WAIT"))
            publish.assert_called_once()
            ci_state.assert_called_once_with(self.task, SHA_2, exclude_pull_request=False, include_run_fallback=True, dispatch=None)

    def test_resume_from_ci_failed_with_unpushed_local_commit_goes_to_publish(self):
        run = self._create_halted_ci_run("CI_FAILED")
        run = self._resume_via_api(run)

        wt = _wt_status(head_sha=SHA_2, uncommitted_files=[])
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt,
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_1),
        ):
            outcome = automation.step(run)
        run.refresh_from_db()
        self.assertEqual((outcome, run.state, run.step), (automation.NEXT, "ACTIVE", "PUBLISH"))

    def test_resume_from_ci_timeout_with_changed_worktree_goes_to_publish(self):
        run = self._create_halted_ci_run("CI_TIMEOUT")
        run = self._resume_via_api(run)

        wt = _wt_status(head_sha=SHA_1, uncommitted_files=["backend/apps/ai_assistant/automation.py"])
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt,
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_1),
        ):
            outcome = automation.step(run)
        run.refresh_from_db()
        self.assertEqual((outcome, run.state, run.step), (automation.NEXT, "ACTIVE", "PUBLISH"))

    def test_resume_from_conflict_with_changed_worktree_goes_to_publish_before_conflict_halt(self):
        run = self._create_halted_ci_run("CONFLICT")
        run = self._resume_via_api(run)

        wt = _wt_status(head_sha=SHA_2, uncommitted_files=[])
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt,
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_1, mergeable=False),
        ), patch(
            "apps.tasks.services_forgejo.get_pr_settled",
        ) as settled:
            outcome = automation.step(run)
        run.refresh_from_db()
        self.assertEqual((outcome, run.state, run.step), (automation.NEXT, "ACTIVE", "PUBLISH"))
        settled.assert_not_called()

    def test_resume_from_ci_failed_without_worktree_changes_does_not_push_and_shows_no_new_stand_message(self):
        run = self._create_halted_ci_run("CI_FAILED")
        run = self._resume_via_api(run)

        # Worktree hat committed Änderungen gegen main (has_changes=True), aber keine uncommitteten Änderungen und HEAD == PR-Head
        wt = _wt_status(head_sha=SHA_1, uncommitted_files=[])
        ci_failure = {
            "state": "failure",
            "sha": SHA_1,
            "sha7": SHA_1[:7],
            "failed_job": "CI / backend-tests",
            "failed_jobs": ["CI / backend-tests"],
            "run_url": f"{FORGEJO}/team/tw/actions/runs/50/jobs/1",
            "checked_at": "2026-12-20T14:02:00Z",
            "description": "Fehlgeschlagen: CI / backend-tests",
        }
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt,
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_1),
        ), patch(
            "apps.tasks.services_forgejo.get_ci_state",
            return_value=ci_failure,
        ), patch(
            "apps.ai_assistant.router.publish_task_worktree",
        ) as publish:
            outcome = automation.advance(run.id)

        run.refresh_from_db()
        publish.assert_not_called()
        self.assertEqual((outcome, run.state, run.step, run.halt_code), (automation.STOP, "HALTED", "CI_WAIT", "CI_FAILED"))
        expected_msg = f"Kein neuer Stand – die CI-Prüfung bezieht sich weiter auf Commit {SHA_1[:7]}"
        self.assertIn(expected_msg, run.halt_reason)
        # Erste Zeile wird in AutomationRunPanel über CiStatusDetails angezeigt
        self.assertIn(expected_msg, run.halt_reason.splitlines()[0])
        self.assertIn("gleicher Stand wie beim letzten Fehler", run.halt_reason)
        self.assertIn("CI / backend-tests", run.halt_reason)

    def test_resume_from_conflict_without_worktree_changes_does_not_push_and_shows_no_new_stand_message(self):
        run = self._create_halted_ci_run("CONFLICT")
        run = self._resume_via_api(run)

        wt = _wt_status(head_sha=SHA_1, uncommitted_files=[])
        conflict_pr = _pr(SHA_1, mergeable=False)
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt,
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=conflict_pr,
        ), patch(
            "apps.tasks.services_forgejo.get_pr_settled",
            return_value=conflict_pr,
        ), patch(
            "apps.ai_assistant.router.publish_task_worktree",
        ) as publish:
            outcome = automation.advance(run.id)

        run.refresh_from_db()
        publish.assert_not_called()
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "CONFLICT"))
        self.assertIn(f"Kein neuer Stand – die CI-Prüfung bezieht sich weiter auf Commit {SHA_1[:7]}", run.halt_reason)

    def test_resume_from_ci_timeout_without_changes_waits_once_and_mentions_sha7_if_timeout_repeats(self):
        run = self._create_halted_ci_run("CI_TIMEOUT")
        run = self._resume_via_api(run)

        wt = _wt_status(head_sha=SHA_1, uncommitted_files=[])
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt,
        ) as wt_mock, patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_1),
        ), patch(
            "apps.tasks.services_forgejo.get_ci_state",
            return_value={"state": "pending", "description": ""},
        ), patch(
            "apps.ai_assistant.router.publish_task_worktree",
        ) as publish:
            self.assertEqual(automation.advance(run.id), automation.WAIT)
            # Beim nächsten Poll wird der Worker NICHT erneut abgefragt
            self.assertEqual(automation.advance(run.id), automation.WAIT)
            self.assertEqual(wt_mock.call_count, 1)
            publish.assert_not_called()

            # Läuft derselbe Commit erneut ins Timeout, erscheint der Hinweis mit sha7
            run.refresh_from_db()
            ctx = {**run.context, "ci_wait_started_at": (timezone.now() - timedelta(minutes=31)).isoformat()}
            AutomationRun.objects.filter(id=run.id).update(context=ctx)
            self.assertEqual(automation.advance(run.id), automation.STOP)

        run.refresh_from_db()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_TIMEOUT"))
        self.assertIn(f"Kein neuer Stand – die CI-Prüfung bezieht sich weiter auf Commit {SHA_1[:7]}", run.halt_reason)

    def test_sleeping_worker_is_woken_before_checking_worktree_on_ci_resume(self):
        events = []
        run = self._create_halted_ci_run("CI_FAILED")
        run = self._resume_via_api(run)

        wt_payload = _wt_status(head_sha=SHA_1, uncommitted_files=["backend/apps/ai_assistant/automation.py"])

        def fake_wake(**_kwargs):
            events.append("wake")
            return {
                "success": True,
                "is_awake": True,
                "status": {"is_awake": True, "agent_reachable": True},
            }

        def fake_post(url, **kwargs):
            events.append((url, kwargs.get("json") or {}))
            return _json_response(wt_payload)

        with patch.object(
            WorkerService,
            "get_status",
            return_value={"is_awake": False, "agent_reachable": False},
        ), patch.object(WorkerService, "wake", side_effect=fake_wake), patch(
            "apps.ai_assistant.sandbox_service.requests.post", side_effect=fake_post
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_1),
        ):
            outcome = automation.step(run)

        run.refresh_from_db()
        self.assertEqual((outcome, run.state, run.step), (automation.NEXT, "ACTIVE", "PUBLISH"))
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[0], "wake")
        self.assertTrue(events[1][0].endswith("/worktree/status"), events[1])
        self.assertTrue(events[1][1].get("sync_remote"))

    def test_unreachable_worker_halts_with_worker_and_retries_check_on_next_resume(self):
        run = self._create_halted_ci_run("CI_FAILED")
        run = self._resume_via_api(run)

        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value={"supported": False, "exists": False, "message": "Worker konnte nicht geweckt werden."},
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_1),
        ), patch(
            "apps.ai_assistant.router.publish_task_worktree",
        ) as publish:
            outcome = automation.advance(run.id)

        run.refresh_from_db()
        publish.assert_not_called()
        self.assertEqual((outcome, run.state, run.step, run.halt_code), (automation.STOP, "HALTED", "CI_WAIT", "WORKER"))

        # Ist der Worker wieder erreichbar, holt das nächste „resume“ die Worktree-Prüfung nach
        run = self._resume_via_api(run)
        wt = _wt_status(head_sha=SHA_2, uncommitted_files=[])
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt,
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_1),
        ):
            outcome = automation.step(run)
        run.refresh_from_db()
        self.assertEqual((outcome, run.state, run.step), (automation.NEXT, "ACTIVE", "PUBLISH"))

    def test_external_push_before_resume_does_not_claim_no_new_stand_or_repush(self):
        run = self._create_halted_ci_run("CI_FAILED", head_sha=SHA_1, extra_ctx={"ci_halt_head_sha": SHA_1})
        run = self._resume_via_api(run)

        # Jemand hat SHA_2 bereits selbst gepusht: Worktree und PR stehen beide auf SHA_2
        wt = _wt_status(head_sha=SHA_2, uncommitted_files=[])
        ci_failure = {
            "state": "failure",
            "sha": SHA_2,
            "sha7": SHA_2[:7],
            "failed_job": "CI / frontend-tests",
            "failed_jobs": ["CI / frontend-tests"],
            "description": "Fehlgeschlagen: CI / frontend-tests",
        }
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt,
        ) as wt_mock, patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_2),
        ), patch(
            "apps.tasks.services_forgejo.get_ci_state",
            return_value=ci_failure,
        ), patch(
            "apps.ai_assistant.router.publish_task_worktree",
        ) as publish:
            outcome = automation.advance(run.id)

        run.refresh_from_db()
        wt_mock.assert_called_once()
        publish.assert_not_called()
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "CI_FAILED"))
        self.assertNotIn("Kein neuer Stand", run.halt_reason)
        self.assertIn("neuer Stand", run.halt_reason)

    def test_resume_after_ci_halt_with_manual_push_and_older_worktree_syncs_and_waits_for_new_ci(self):
        """TW-591: Manueller Push (SHA_2) auf Forgejo, Worktree war älter (SHA_1) → kein Push, Worktree nachziehen, neue CI abwarten."""
        run = self._create_halted_ci_run("CI_FAILED", head_sha=SHA_1, extra_ctx={"ci_halt_head_sha": SHA_1})
        run = self._resume_via_api(run)

        synced_wt = {
            **_wt_status(head_sha=SHA_2, uncommitted_files=[]),
            "remote_sha": SHA_2,
            "remote_relation": "equal",
            "remote_synced": True,
            "sync_note": f"Worktree auf den neueren Forgejo-Stand {SHA_2[:12]} vorgespult (1 Commit(s)).",
        }
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=synced_wt,
        ) as wt_mock, patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_2),
        ), patch(
            "apps.tasks.services_forgejo.get_ci_state",
            return_value={"state": "pending", "description": ""},
        ) as ci_state, patch(
            "apps.ai_assistant.router.publish_task_worktree",
        ) as publish:
            outcome = automation.advance(run.id)

        run.refresh_from_db()
        wt_mock.assert_called_once()
        self.assertTrue(wt_mock.call_args.kwargs.get("sync_remote"))
        publish.assert_not_called()
        ci_state.assert_called_once_with(self.task, SHA_2, exclude_pull_request=False, include_run_fallback=True, dispatch=None)
        self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "CI_WAIT"))
        self.assertNotIn("no_new_stand_sha", run.context)
        self.assertTrue(any(SHA_2[:12] in entry["note"] for entry in run.history))

    def test_resume_after_ci_halt_with_stale_worktree_and_legacy_worker_never_pushes_over_new_pr_head(self):
        """TW-591 Defense-in-Depth: Auch ohne remote_relation darf ein unveränderter älterer Worktree (SHA_1) keinen Push über SHA_2 auslösen."""
        run = self._create_halted_ci_run("CI_FAILED", head_sha=SHA_1, extra_ctx={"ci_halt_head_sha": SHA_1})
        run = self._resume_via_api(run)

        # Älterer Worker liefert nur den alten Worktree-HEAD SHA_1 (ohne remote_relation), PR steht aber auf SHA_2
        stale_wt = _wt_status(head_sha=SHA_1, uncommitted_files=[])
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=stale_wt,
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_2),
        ), patch(
            "apps.tasks.services_forgejo.get_ci_state",
            return_value={"state": "pending", "description": ""},
        ) as ci_state, patch(
            "apps.ai_assistant.router.publish_task_worktree",
        ) as publish:
            outcome = automation.advance(run.id)

        run.refresh_from_db()
        publish.assert_not_called()
        ci_state.assert_called_once_with(self.task, SHA_2, exclude_pull_request=False, include_run_fallback=True, dispatch=None)
        self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "CI_WAIT"))

    def test_resume_after_ci_halt_halts_as_branch_diverged_without_push_when_diverged(self):
        """TW-591: Auseinandergelaufener Worktree und Remote-Branch halten beim Fortsetzen sofort mit BRANCH_DIVERGED an."""
        run = self._create_halted_ci_run("CI_FAILED", head_sha=SHA_1, extra_ctx={"ci_halt_head_sha": SHA_1})
        run = self._resume_via_api(run)

        diverged_wt = {
            **_wt_status(head_sha=SHA_1, uncommitted_files=[]),
            "branch_diverged": True,
            "remote_sha": SHA_2,
            "remote_relation": "diverged",
            "remote_only_commits": [{"sha": SHA_2, "subject": "manueller Export-Fix"}],
            "remote_only_files": ["backend/apps/tasks/tests_neutral.py"],
            "message": f"Der Zweig ai/tw-401 auf Forgejo ({SHA_2[:12]}) enthält Commits …\nBetroffene Dateien:\n- backend/apps/tasks/tests_neutral.py",
        }
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=diverged_wt,
        ), patch(
            "apps.tasks.services_forgejo.get_pr",
            return_value=_pr(SHA_2),
        ), patch(
            "apps.ai_assistant.router.publish_task_worktree",
        ) as publish:
            outcome = automation.advance(run.id)

        run.refresh_from_db()
        publish.assert_not_called()
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "BRANCH_DIVERGED"))
        self.assertIn(SHA_2[:12], run.halt_reason)
        self.assertIn("backend/apps/tasks/tests_neutral.py", run.halt_reason)
        self.assertEqual(run.halt_actions, ["merge_remote_branch", "resume", "cancel"])

    def test_squash_diverged_halts_with_branch_diverged_instead_of_squash_failed(self):
        """TW-591: Auseinandergelaufener Stand beim Zusammenfassen hält mit BRANCH_DIVERGED an."""
        run = AutomationRun.objects.create(
            task=self.task,
            state="ACTIVE",
            step="PUBLISH",
            triggered_by="morgan",
            context={"squash_request": {"expected_head": "", "requested_by": "morgan"}},
        )
        diverged = {
            "success": False,
            "pushed": False,
            "branch_diverged": True,
            "remote_only_commits": [{"sha": SHA_2, "subject": "Hand-Fix"}],
            "remote_only_files": ["app.py"],
            "message": f"Der Zweig ai/tw-401 ({SHA_2[:12]}) ist auseinandergelaufen (app.py).",
        }
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.squash_branch",
            return_value=diverged,
        ), patch("apps.ai_assistant.router.publish_task_worktree") as publish:
            outcome = automation.advance(run.id)

        run.refresh_from_db()
        publish.assert_not_called()
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "BRANCH_DIVERGED"))
        self.assertIn(SHA_2[:12], run.halt_reason)
        self.assertIn("app.py", run.halt_reason)
        self.assertEqual(run.halt_actions, ["merge_remote_branch", "resume", "cancel"])
