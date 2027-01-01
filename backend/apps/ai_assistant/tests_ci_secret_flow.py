"""TW-514: CI-Halt mit Log-Auszug, Nachbesserung mit Auszug im Prompt, Vorab-Secret-Scan, Zusammenfassen."""
import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant import automation
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun
from apps.cicd.tests_ci_log import COMMIT_A, FAKE_PASSWORD, gitleaks_verbose_fixture
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

FORGEJO = "http://forgejo.test"
HEAD = "c" * 40
RUN_URL = f"{FORGEJO}/team/tw/actions/runs/41/jobs/2"
JOB = "CI / Secret-Scan & CVE Audit (gitleaks, npm & pip-audit) (pull_request)"
CI_FAILURE = {
    "state": "failure", "description": f"Fehlgeschlagen: {JOB}", "sha": HEAD, "sha7": HEAD[:7],
    "failed_job": JOB, "failed_jobs": [JOB], "run_url": RUN_URL, "checked_at": "2026-12-24T09:00:00Z",
}
FINDING = {
    "commit": COMMIT_A, "commit7": COMMIT_A[:7], "file": "backend/apps/tasks/tests_login.py", "line": 42,
    "rule": "generic-api-key", "value": "***",
}
PUBLISHED = {
    "success": True, "pushed": True, "branch": "ai/tw-1", "base_branch": "main", "pr_number": 12,
    "pr_url": f"{FORGEJO}/pulls/12", "message": "Pull-Request #12 aktualisiert.",
}


def _pr(sha=HEAD):
    return {
        "number": 12, "url": f"{FORGEJO}/pulls/12", "state": "open", "merged": False, "mergeable": True,
        "head_sha": sha, "head_ref": "ai/tw-1", "base_ref": "main",
    }


def _head_scan(state="clean", head=HEAD):
    return {"supported": True, "head_sha": head, "current": {"state": state, "findings": []}}


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
class CiSecretFlowTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(
            title="Login", project=self.project, release=self.release, status="APPROVED",
            forgejo_pr_number=12, forgejo_pr_url=f"{FORGEJO}/pulls/12",
        )
        self.headers = {"X-KIKokon-User": "morgan"}

    def _run(self, step="CI_WAIT", **context):
        return AutomationRun.objects.create(
            task=self.task, state="ACTIVE", step=step, triggered_by="morgan",
            context={"pr_number": 12, **context},
        )

    def _advance(self, run):
        automation.advance(run.id)
        run.refresh_from_db()
        return run

    def _act(self, run, action):
        return self.client.post(
            f"/api/v1/automation/runs/{run.id}/action", data=json.dumps({"action": action}),
            content_type="application/json", headers=self.headers,
        )

    def _ci_halt(self, head_scan):
        run = self._run()
        with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
            "apps.tasks.services_forgejo.get_ci_state", return_value=dict(CI_FAILURE),
        ), patch(
            "apps.tasks.services_forgejo.fetch_ci_job_log", return_value=gitleaks_verbose_fixture(),
        ) as fetch, patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.secret_scan_head", return_value=head_scan,
        ):
            run = self._advance(run)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[1:], (RUN_URL, JOB))
        return run

    # -- 1. CI-Fehler genau anzeigen --------------------------------------------------------

    def test_ci_halt_shows_masked_findings_and_offers_squash_when_only_in_history(self, _cli, _bg):
        run = self._ci_halt(_head_scan("clean"))
        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        self.assertEqual(run.halt_actions[0], "squash_history")
        self.assertIn("backend/apps/tasks/tests_login.py:42", run.halt_reason)
        self.assertIn("früheren Commit", run.halt_reason)
        excerpt = run.context["ci_failure"]["log_excerpt"]
        self.assertTrue(excerpt["history_only"])
        self.assertEqual(excerpt["secret_findings"][0]["rule"], "generic-api-key")
        for text in (run.halt_reason, json.dumps(run.context), json.dumps(run.history)):
            self.assertNotIn(FAKE_PASSWORD, text)

        data = self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()["run"]
        self.assertEqual(data["ci_failure"]["log_excerpt"]["secret_findings"][0]["value"], "***")
        labels = {a["id"]: a["label"] for a in data["halt_actions"]}
        self.assertEqual(labels["squash_history"], "Commits des Tasks zusammenfassen und neu pushen")
        self.assertEqual(labels["retry_run"], "Erneut prüfen und nachbessern")
        self.assertNotIn(FAKE_PASSWORD, json.dumps(data))

    def test_no_squash_when_finding_is_still_in_current_state_or_unknown(self, _cli, _bg):
        for scan in (_head_scan("findings"), _head_scan("clean", head="d" * 40), {"supported": False}):
            with self.subTest(scan=scan):
                AutomationRun.objects.all().delete()
                run = self._ci_halt(scan)
                self.assertEqual(run.halt_code, "CI_FAILED")
                self.assertNotIn("squash_history", run.halt_actions)
                self.assertIn("Testwerte zur Laufzeit zusammensetzen", run.halt_reason)

    def test_log_fetch_failure_still_halts_with_hint(self, _cli, _bg):
        from apps.tasks.services_forgejo import ForgejoSyncError

        run = self._run()
        with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
            "apps.tasks.services_forgejo.get_ci_state", return_value=dict(CI_FAILURE),
        ), patch("apps.tasks.services_forgejo.fetch_ci_job_log", side_effect=ForgejoSyncError("HTTP 404")):
            run = self._advance(run)
        self.assertEqual(run.halt_code, "CI_FAILED")
        self.assertEqual(run.context["ci_failure"]["log_excerpt"]["kind"], "unavailable")
        self.assertIn("Job-Log nicht abrufbar: HTTP 404", run.halt_reason)

    # -- 2. Auszug automatisch im Prompt der Nachbesserung ----------------------------------

    def test_rework_prompt_contains_excerpt_without_values(self, cli_bg, _bg):
        run = self._ci_halt(_head_scan("findings"))
        self.assertEqual(self._act(run, "retry_run").status_code, 200)
        run.refresh_from_db()
        instruction = run.context["extra_instruction"]
        self.assertIn("backend/apps/tasks/tests_login.py:42", instruction)
        self.assertIn("generic-api-key", instruction)
        self.assertIn(COMMIT_A[:7], instruction)
        self.assertNotIn(FAKE_PASSWORD, instruction)
        run = self._advance(run)
        self.assertEqual(run.step, "EVALUATE")
        prompt = cli_bg.call_args.args[4]
        self.assertIn("backend/apps/tasks/tests_login.py:42", prompt)
        self.assertIn("Testwerte zur Laufzeit zusammensetzen", prompt)
        self.assertNotIn(FAKE_PASSWORD, prompt)

    # -- 4. Zusammenfassen und neu pushen ---------------------------------------------------

    def test_squash_action_rewrites_branch_logs_and_waits_for_ci_again(self, _cli, _bg):
        run = self._ci_halt(_head_scan("clean"))
        self.assertEqual(self._act(run, "squash_history").status_code, 200)
        run.refresh_from_db()
        self.assertEqual(run.step, "PUBLISH")
        squashed = {
            "success": True, "pushed": True, "old_head": HEAD, "head_sha": "e" * 40, "squashed_commits": 3,
            "worktree_updated": True, "message": "zusammengefasst",
        }
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.squash_branch", return_value=squashed,
        ) as squash, patch("apps.ai_assistant.router.publish_task_worktree", return_value=PUBLISHED), patch(
            "apps.tasks.services_forgejo.get_pr", return_value=_pr("e" * 40),
        ), patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": "pending"}):
            run = self._advance(run)
        squash.assert_called_once()
        self.assertEqual(squash.call_args.kwargs["expected_head"], HEAD)  # Lease gegen den PR-Stand
        self.assertEqual((run.state, run.step), ("ACTIVE", "CI_WAIT"))
        notes = [entry["note"] for entry in run.history]
        self.assertTrue(any("Commits zusammengefasst von morgan" in n and "--force-with-lease" in n for n in notes))
        self.assertNotIn("ci_failure", run.context)

    def test_failed_squash_halts_without_publishing(self, _cli, _bg):
        run = self._ci_halt(_head_scan("clean"))
        self._act(run, "squash_history")
        refused = {"success": False, "message": "Der Zweig auf Forgejo hat sich inzwischen geändert."}
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.squash_branch", return_value=refused), patch(
            "apps.ai_assistant.router.publish_task_worktree",
        ) as publish:
            run = self._advance(run)
        publish.assert_not_called()
        self.assertEqual(run.halt_code, "SQUASH_FAILED")
        self.assertIn("inzwischen geändert", run.halt_reason)

    def test_squash_is_refused_for_main_in_service(self, _cli, _bg):
        from apps.ai_assistant.sandbox_service import TaskWorktreeService

        with patch.object(TaskWorktreeService, "_branch_name", return_value="main"), patch.object(
            TaskWorktreeService, "_call_remote_worktree",
        ) as remote:
            res = TaskWorktreeService().squash_branch(self.task, expected_head=HEAD)
        self.assertFalse(res["success"])
        remote.assert_not_called()

    # -- 3. Vorab-Prüfung vor dem Freigeben -------------------------------------------------

    def test_publish_finding_starts_one_self_fix_then_halts(self, cli_bg, _bg):
        Task.objects.filter(pk=self.task.pk).update(status="IN_PROGRESS")
        run = self._run(step="PUBLISH")
        blocked = {
            "success": False, "pushed": False, "message": "Vorab-Secret-Scan …",
            "secret_scan": {"state": "current", "findings": [FINDING]},
        }
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=blocked):
            run = self._advance(run)
        self.assertEqual((run.state, run.step), ("ACTIVE", "EVALUATE"), run.halt_reason)
        self.assertTrue(run.context["secret_fix_started"])
        prompt = cli_bg.call_args.args[4]
        self.assertIn("Vorab-Secret-Scan", prompt)
        self.assertIn("backend/apps/tasks/tests_login.py:42", prompt)
        # Zweiter Fund nach der Selbst-Nachbesserung: Halt statt Endlosschleife
        AutomationRun.objects.filter(pk=run.pk).update(step="PUBLISH")
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=blocked):
            run = self._advance(run)
        self.assertEqual(run.halt_code, "SECRET_FOUND")
        data = self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()["run"]
        self.assertEqual(data["secret_scan"]["findings"][0]["file"], "backend/apps/tasks/tests_login.py")

    def test_publish_history_finding_offers_squash(self, _cli, _bg):
        Task.objects.filter(pk=self.task.pk).update(status="IN_PROGRESS")
        run = self._run(step="PUBLISH")
        blocked = {"success": False, "secret_scan": {"state": "history", "findings": [FINDING]}}
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=blocked):
            run = self._advance(run)
        self.assertEqual(run.halt_code, "SECRET_HISTORY")
        self.assertEqual(run.halt_actions, ["squash_history", "retry_run", "cancel"])
        self.assertIn("früheren Commit", run.halt_reason)
        self._act(run, "squash_history")
        run.refresh_from_db()
        self.assertEqual(run.context["squash_request"]["expected_head"], "")  # Lease gegen den bekannten Stand

    def test_prompt_rule_against_plaintext_credentials(self, _cli, _bg):
        from apps.ai_assistant.worker_service import WORKER_SHELL_RULE, with_worker_shell_rule

        self.assertIn("Keine Zugangsdaten im Klartext, auch nicht in Tests", with_worker_shell_rule("x"))
        self.assertIn("Testwerte zur Laufzeit zusammensetzen", WORKER_SHELL_RULE)

    # -- 5. Nachbesserung nicht am Zeitlimit verlieren --------------------------------------

    def test_rework_timeout_starts_completion_even_after_earlier_completion(self, cli_bg, _bg):
        Task.objects.filter(pk=self.task.pk).update(status="IN_PROGRESS")
        run = self._run(step="IMPLEMENT", timeout_completion_started=True, extra_instruction="Nachbesserung: CI rot")
        run = self._advance(run)
        self.assertEqual(run.step, "EVALUATE")
        self.assertNotIn("timeout_completion_started", run.context)
        first = run.execution_run_id
        timeout = {"status": "WARNING", "cli_outcome": "ZEITLIMIT", "phase": "", "worktree_has_changes": True}
        AgentExecutionRun.objects.filter(id=first).update(**timeout)
        run = self._advance(run)
        self.assertEqual((run.state, run.step), ("ACTIVE", "EVALUATE"), run.halt_reason)
        self.assertNotEqual(run.execution_run_id, first)
        self.assertTrue(cli_bg.call_args.kwargs["require_existing_worktree"])
        self.assertIn("Abschlusslauf nach Zeitüberschreitung", cli_bg.call_args.args[4])
        self.assertIn("Nachbesserung: CI rot", cli_bg.call_args.args[4])
        # Zweites Zeitlimit: Halt mit Hinweis auf ungesicherte Änderungen
        AgentExecutionRun.objects.filter(id=run.execution_run_id).update(**timeout)
        run = self._advance(run)
        self.assertEqual(run.halt_code, "RUN_WARNING")
        self.assertIn("ungesicherte Änderungen", run.halt_reason)
        self.assertIn("accept_result", run.halt_actions)
