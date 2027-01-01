"""TW-590: Vorab-Prüfung auf private Bezüge, einmalige KI-Nachbesserung, klarer Halt-Grund und KI-Regeln."""
import json
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.cicd.tests_ci_log import public_scan_fixture
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task
from config.private_markers import find_private, private_only

FORGEJO = "http://forgejo.test"
HEAD = "a" * 40
RUN_URL = f"{FORGEJO}/team/tw/actions/runs/77/jobs/0"
EXPORT_JOB = "Öffentlichen Export prüfen / public-export (pull_request)"
CI_EXPORT_FAILURE = {
    "state": "failure", "description": f"Fehlgeschlagen: {EXPORT_JOB}", "sha": HEAD, "sha7": HEAD[:7],
    "failed_job": EXPORT_JOB, "failed_jobs": [EXPORT_JOB], "run_url": RUN_URL, "checked_at": "2026-12-26T10:00:00Z",
}
FINDING = {"file": "backend/apps/ai_assistant/tests_demo.py", "line": 42}
PUBLISHED = {
    "success": True, "pushed": True, "branch": "ai/tw-590", "base_branch": "main", "pr_number": 99,
    "pr_url": f"{FORGEJO}/pulls/99", "message": "Pull-Request #99 aktualisiert.",
}
REPO_ROOT = Path(__file__).resolve().parents[3]


def _pr(sha=HEAD):
    return {
        "number": 99, "url": f"{FORGEJO}/pulls/99", "state": "open", "merged": False, "mergeable": True,
        "head_sha": sha, "head_ref": "ai/tw-590", "base_ref": "main",
    }


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
class PublicScanAutomationFlowTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(
            title="Private Bezüge prüfen", project=self.project, release=self.release, status="IN_PROGRESS",
            forgejo_pr_number=99, forgejo_pr_url=f"{FORGEJO}/pulls/99",
        )
        self.headers = {"X-KIKokon-User": "po-test"}

    def _run(self, step="PUBLISH", **context):
        return AutomationRun.objects.create(
            task=self.task, state="ACTIVE", step=step, triggered_by="po-test",
            context={"pr_number": 99, **context},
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

    def test_pre_push_finding_starts_one_self_fix_then_halts_with_file_and_line_only(self, cli_bg, _bg):
        run = self._run(step="PUBLISH")
        # Selbst wenn ein Fremdfeld Muster/Text mitschickt, übernimmt die Automatik nur Datei und Zeile.
        forbidden_text = "".join(["tw590", "-sperr", "-text"])
        forbidden_pattern = "".join(["tw590", "-sperr", "-muster"])
        blocked = {
            "success": False,
            "pushed": False,
            "message": "Vorab-Export-Scan: private Bezüge – kein Push.",
            "public_scan": {
                "state": "findings",
                "findings": [{**FINDING, "pattern": forbidden_pattern, "match": forbidden_text}],
            },
        }
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=blocked):
            run = self._advance(run)

        self.assertEqual((run.state, run.step), ("ACTIVE", "EVALUATE"), run.halt_reason)
        self.assertTrue(run.context["public_fix_started"])
        prompt = cli_bg.call_args.args[4]
        self.assertIn("Vorab-Export-Scan", prompt)
        self.assertIn("backend/apps/ai_assistant/tests_demo.py:42", prompt)
        self.assertIn("ci_public_scan.py", prompt)
        self.assertNotIn(forbidden_text, prompt)
        self.assertNotIn(forbidden_pattern, prompt)

        # Zweiter Treffer nach der Selbst-Nachbesserung: Halt mit Datei:Zeile, ohne Muster/Text
        AutomationRun.objects.filter(pk=run.pk).update(step="PUBLISH")
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=blocked):
            run = self._advance(run)

        self.assertEqual((run.state, run.halt_code), ("HALTED", "PRIVATE_REF_FOUND"))
        self.assertIn("backend/apps/ai_assistant/tests_demo.py:42", run.halt_reason)
        self.assertIn("Nichts gepusht", run.halt_reason)
        self.assertEqual(run.halt_actions, ["retry_run", "resume", "cancel"])
        for text in (run.halt_reason, json.dumps(run.context), json.dumps(run.history)):
            self.assertNotIn(forbidden_text, text)
            self.assertNotIn(forbidden_pattern, text)

        data = self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()["run"]
        self.assertEqual(data["public_scan"]["findings"], [FINDING])
        self.assertNotIn(forbidden_text, json.dumps(data))
        self.assertNotIn(forbidden_pattern, json.dumps(data))
        labels = {a["id"]: a["label"] for a in data["halt_actions"]}
        self.assertEqual(labels["retry_run"], "Erneut prüfen und nachbessern")

        # Manuelle Nachbesserung nach Halt übernimmt Datei:Zeile erneut in den Prompt
        self.assertEqual(self._act(run, "retry_run").status_code, 200)
        run.refresh_from_db()
        self.assertIn("backend/apps/ai_assistant/tests_demo.py:42", run.context["extra_instruction"])
        self.assertNotIn(forbidden_text, run.context["extra_instruction"])
        self.assertNotIn(forbidden_pattern, run.context["extra_instruction"])

    def test_clean_publish_pushes_unchanged_and_clears_public_scan_state(self, cli_bg, _bg):
        run = self._run(step="PUBLISH", public_fix_started=True, public_scan={"state": "findings", "findings": [FINDING]})
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=PUBLISHED):
            run = self._advance(run)

        self.assertEqual((run.state, run.step), ("ACTIVE", "CI_WAIT"))
        self.assertNotIn("public_fix_started", run.context)
        self.assertNotIn("public_scan", run.context)
        cli_bg.assert_not_called()

    def test_ci_public_export_halt_shows_files_and_lines_in_halt_reason(self, _cli, _bg):
        run = self._run(step="CI_WAIT")
        with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
            "apps.tasks.services_forgejo.get_ci_state", return_value=dict(CI_EXPORT_FAILURE),
        ), patch(
            "apps.tasks.services_forgejo.fetch_ci_job_log", return_value=public_scan_fixture(),
        ):
            run = self._advance(run)

        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        self.assertIn("backend/apps/ai_assistant/tests_demo.py:42", run.halt_reason)
        self.assertIn("backend/apps/ai_assistant/tests_demo.py:57", run.halt_reason)
        self.assertIn("backend/apps/tasks/tests_priv_pfad.py", run.halt_reason)
        excerpt = run.context["ci_failure"]["log_excerpt"]
        self.assertEqual(excerpt["kind"], "public_scan")
        self.assertEqual(len(excerpt["public_findings"]), 3)

        # Nachbesserung aus dem CI-Halt bekommt die Fundstellen mit Datei:Zeile
        self.assertEqual(self._act(run, "retry_run").status_code, 200)
        run.refresh_from_db()
        self.assertIn("backend/apps/ai_assistant/tests_demo.py:42", run.context["extra_instruction"])

    def test_worker_prompt_rule_forbids_private_references(self, _cli, _bg):
        from apps.ai_assistant.worker_service import WORKER_SHELL_RULE, with_worker_shell_rule

        prompt = with_worker_shell_rule("x")
        self.assertIn("neutrale Testwerte", prompt)
        self.assertIn("po-test", WORKER_SHELL_RULE)
        self.assertIn("example.org", WORKER_SHELL_RULE)
        self.assertEqual(find_private(WORKER_SHELL_RULE), [])

    @private_only("CLAUDE.md", "scripts/public-private-patterns.txt")
    def test_claude_md_documents_private_ref_rule_without_copying_patterns(self, _cli, _bg):
        text = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        marker = "Keine privaten Bezüge"
        self.assertIn(marker, text)
        section = text.split(marker, 1)[1].split("\n---", 1)[0]
        self.assertIn("scripts/public-private-patterns.txt", section)
        self.assertIn("scripts/ci_public_scan.py", section)
        self.assertIn("po-test", section)
        self.assertIn("example.org", section)
        self.assertEqual(find_private(section), [])
