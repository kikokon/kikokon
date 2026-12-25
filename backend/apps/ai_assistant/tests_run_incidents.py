"""TW-507: Zwischenfälle aus KI-Läufen erkennen, anzeigen, bestätigen und als Folgetask übernehmen."""
import json
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from apps.ai_assistant import automation
from apps.ai_assistant.incidents import (
    INCIDENT_REPORT_RULE, collect_incidents, parse_incident_section, with_incident_report_rule,
)
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task, TaskLink

REPORT = """Umsetzung fertig.

## Zwischenfälle
- Was: Ein kaputter Heredoc hat README-Zeilen als Befehle ausgeführt.
  Befehl: `docker exec kikokon-backend python manage.py seed_demo`
  Betroffen: fremder Test-Container kikokon-backend (PostgreSQL)
  Einschätzung: gering, Demodaten evtl. neu geschrieben

TW_TESTS: Ran 3 tests in 0.1s OK
"""
GUARD = {"kind": "COMMAND_BLOCKED", "rule": "container-foreign", "reason": "fremder Container",
         "tool": "Bash", "command": "docker exec fremd sh"}


class IncidentParsingTests(SimpleTestCase):
    def test_structured_section_is_parsed(self):
        items = parse_incident_section(REPORT)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["source"], "report")
        self.assertIn("Heredoc", item["what"])
        self.assertEqual(item["command"], "docker exec kikokon-backend python manage.py seed_demo")
        self.assertIn("PostgreSQL", item["affected"])
        self.assertIn("gering", item["assessment"])

    def test_empty_section_variants_mean_no_incident(self):
        for text in (
            "## Zwischenfälle\nKeine.\n",
            "### Zwischenfälle\n- keine\n",
            "**Zwischenfälle:** keine",
            "Zwischenfälle: Keine Zwischenfälle.",
            "## Zwischenfälle\n\n—\n\nTW_TESTS: 1 passed",
            "## Zwischenfaelle\nnichts\n## Weiteres\nText",
            "Kein Abschnitt, alles gut.\nTW_TESTS: 2 passed",
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_incident_section(text), [])

    def test_slight_format_deviations_are_recognised(self):
        variants = {
            "bold heading, bold labels": (
                "**Zwischenfälle**\n\n1. **Was:** docker compose up gestartet\n"
                "   **Befehl:** `docker compose up -d`\n   **Einschätzung:** brach ab\n"
            ),
            "singular heading, flat bullets": (
                "### Zwischenfall:\n- Was: Datenbank befüllt\n- Befehl: manage.py seed_demo\n"
                "- Betroffene Daten/Container: test-db\n- Bewertung: gering\n"
            ),
            "inline free text": "Zwischenfälle: Ich habe versehentlich `rm -rf build` im Hauptrepo ausgeführt.\n",
            "ae spelling, prose": "## ZWISCHENFAELLE\nEin Befehl lief gegen den falschen Container.\n\n## Tests\nok",
        }
        for name, text in variants.items():
            with self.subTest(name):
                items = parse_incident_section(text)
                self.assertEqual(len(items), 1, items)
                self.assertTrue(items[0]["what"] or items[0]["command"])
        flat = parse_incident_section(variants["singular heading, flat bullets"])[0]
        self.assertEqual(flat["command"], "manage.py seed_demo")
        self.assertEqual(flat["affected"], "test-db")
        self.assertEqual(flat["assessment"], "gering")

    def test_two_incidents_and_section_ends_at_next_heading_or_block(self):
        text = (
            "## Zwischenfälle\n- Was: erstes\n- Was: zweites\n  Befehl: `x`\n\n## Abweichungen\n- Was: kein Zwischenfall\n"
            "```folgetasks\n[]\n```"
        )
        items = parse_incident_section(text)
        self.assertEqual([i["what"] for i in items], ["erstes", "zweites"])
        self.assertEqual(items[1]["command"], "x")

    def test_prompt_instruction_echo_is_not_an_incident(self):
        self.assertEqual(parse_incident_section(INCIDENT_REPORT_RULE), [])

    def test_secrets_are_masked_and_long_output_is_shortened(self):
        # Testwerte zur Laufzeit zusammensetzen, damit der Secret-Scan keine Klartext-Zugangsdaten findet.
        fake_bearer = "q" * 16
        fake_password = "pw" + "x" * 6
        fake_query = "q" + "1" * 6
        auth_header = "Author" + "ization: Bear" + "er " + fake_bearer
        url = "http://u:" + fake_password + "@host/x?token=" + fake_query
        text = (
            "## Zwischenfälle\n- Was: Token geleakt\n"
            "  Befehl: `curl -H '" + auth_header + "' " + url + "`\n"
            "  Betroffen: " + ("Ausgabe " * 400) + "\n"
        )
        item = parse_incident_section(text)[0]
        self.assertNotIn(fake_bearer, item["command"])
        self.assertNotIn(fake_password, item["command"])
        self.assertNotIn(fake_query, item["command"])
        self.assertLessEqual(len(item["affected"]), 500)

    def test_guard_hits_and_report_are_collected(self):
        items = collect_incidents(REPORT, [GUARD, {"kind": ""}])
        self.assertEqual([i["source"] for i in items], ["report", "guard"])
        self.assertEqual(items[1]["command"], "docker exec fremd sh")
        self.assertEqual(items[1]["rule"], "container-foreign")
        self.assertEqual(collect_incidents("fertig\nTW_TESTS: 1 passed", []), [])

    def test_report_rule_is_added_once(self):
        prompt = with_incident_report_rule("Auftrag")
        self.assertIn("Zwischenfälle", prompt)
        self.assertEqual(with_incident_report_rule(prompt), prompt)


@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
class IncidentRunTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="R", version="1")
        self.task = Task.objects.create(title="Filter", project=self.project, status="IN_PROGRESS", release=self.release)
        self.headers = {"X-KIKokon-User": "morgan"}

    def _finish(self, output, incidents=None):
        from apps.ai_assistant import router as ai_router

        run = AgentExecutionRun.objects.create(title="Lauf", status="PENDING", model_name="worker", skill_used="none",
                                               summary="", task=self.task)
        res = {"success": True, "output": output, "cli_outcome": "OK", "exit_code": 0, "duration_ms": 10,
               "incidents": incidents or []}
        ctx = {"task_id": str(self.task.id), "cli": "claude", "post_process": None, "actor": "",
               "repo_override": "/home/runner/tw", "implementation": False, "write_run": False}
        with patch.object(ai_router.TaskWorktreeService, "get_worktree_status", return_value={"exists": False}):
            ai_router._finish_worker_run(run.id, res, ctx)
        run.refresh_from_db()
        return run

    def _automation(self, execution):
        return AutomationRun.objects.create(task=self.task, step="EVALUATE", execution_run=execution)

    def test_run_with_section_stores_incident_and_api_shows_it(self, _bg, _abg):
        run = self._finish(REPORT)
        self.assertEqual(len(run.incidents), 1)
        self.assertIsNone(run.incidents_acknowledged_at)
        data = self.client.get(f"/api/v1/ai/runs/{run.id}").json()
        self.assertTrue(data["has_open_incidents"])
        self.assertEqual(data["incidents"][0]["command"], "docker exec kikokon-backend python manage.py seed_demo")
        self.assertIn("Zwischenfall", data["incident_followup"]["title"])
        self.assertIn(str(run.id), data["incident_followup"]["description"])
        self.assertIn("seed_demo", data["incident_followup"]["description"])
        listed = self.client.get(f"/api/v1/ai/runs?task_id={self.task.id}&open_incidents=true").json()
        self.assertEqual([r["id"] for r in listed], [str(run.id)])
        steps = [s for s in run.steps if s.get("code") == "INCIDENT_REPORTED"]
        self.assertEqual(len(steps), 1)

    def test_guard_hit_alone_is_an_incident(self, _bg, _abg):
        run = self._finish("fertig\nTW_TESTS: 1 passed", [GUARD])
        self.assertEqual([i["source"] for i in run.incidents], ["guard"])

    def test_run_without_section_stays_unchanged(self, _bg, _abg):
        run = self._finish("Fertig.\n\n## Zwischenfälle\nKeine.\n\nTW_TESTS: Ran 3 tests in 0.1s OK")
        self.assertEqual(run.incidents, [])
        self.assertEqual(run.status, "SUCCESS")
        data = self.client.get(f"/api/v1/ai/runs/{run.id}").json()
        self.assertFalse(data["has_open_incidents"])
        self.assertIsNone(data["incident_followup"])
        self.assertEqual(self.client.get(f"/api/v1/ai/runs?task_id={self.task.id}&open_incidents=true").json(), [])
        auto = self._automation(run)
        with patch.object(automation, "_goto", return_value=automation.NEXT) as goto:
            automation.advance(auto.id)
        auto.refresh_from_db()
        self.assertEqual(auto.state, "ACTIVE")
        goto.assert_called()

    @patch("apps.ai_assistant.automation.notifications.emit")
    def test_new_incident_halts_automation_until_acknowledged(self, emit, _bg, _abg):
        run = self._finish(REPORT)
        auto = self._automation(run)
        automation.advance(auto.id)
        auto.refresh_from_db()
        self.assertEqual((auto.state, auto.halt_code), ("HALTED", "INCIDENT"))
        self.assertIn("seed_demo", auto.halt_reason)
        self.assertIn("acknowledge_incident", auto.halt_actions)
        self.assertEqual(emit.call_args.kwargs["code"], "INCIDENT")
        # „Erneut prüfen“ gibt es nicht: ohne Bestätigung geht es nicht weiter
        self.assertEqual(self.client.post(
            f"/api/v1/automation/runs/{auto.id}/action", data=json.dumps({"action": "resume"}),
            content_type="application/json", headers=self.headers).status_code, 409)

        res = self.client.post(f"/api/v1/ai/runs/{run.id}/incidents/acknowledge", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(res.json()["has_open_incidents"])
        self.assertEqual(res.json()["incidents_acknowledged_by"], "morgan")
        auto.refresh_from_db()
        self.assertEqual((auto.state, auto.step, auto.halt_code), ("ACTIVE", "EVALUATE", ""))
        # bestätigt: kein erneuter Halt wegen desselben Zwischenfalls
        with patch.object(automation, "_goto", return_value=automation.NEXT):
            automation.advance(auto.id)
        auto.refresh_from_db()
        self.assertNotEqual(auto.halt_code, "INCIDENT")

    def test_acknowledge_via_automation_action(self, _bg, _abg):
        run = self._finish(REPORT)
        auto = self._automation(run)
        automation.advance(auto.id)
        res = self.client.post(
            f"/api/v1/automation/runs/{auto.id}/action", data=json.dumps({"action": "acknowledge_incident"}),
            content_type="application/json", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.content)
        run.refresh_from_db()
        self.assertIsNotNone(run.incidents_acknowledged_at)
        self.assertEqual(run.incidents_acknowledged_by, "morgan")

    def test_acknowledge_without_incident_is_rejected(self, _bg, _abg):
        run = self._finish("fertig")
        res = self.client.post(f"/api/v1/ai/runs/{run.id}/incidents/acknowledge", headers=self.headers)
        self.assertEqual(res.status_code, 400)

    def test_followup_task_is_created_once_with_link(self, _bg, _abg):
        run = self._finish(REPORT)
        body = {"title": "Zwischenfall aus TW-1 aufarbeiten", "description": "Anlass: Heredoc"}
        res = self.client.post(f"/api/v1/ai/runs/{run.id}/incidents/followup", data=json.dumps(body),
                               content_type="application/json", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.content)
        created = Task.objects.get(pk=res.json()["task_id"])
        self.assertEqual((created.status, created.project_id, created.title), ("TODO", self.project.id, body["title"]))
        self.assertIn("zwischenfall", created.tags)
        self.assertTrue(TaskLink.objects.filter(source_task=self.task, target_task=created).exists())
        data = self.client.get(f"/api/v1/ai/runs/{run.id}").json()
        self.assertEqual(data["incident_followup_task_id"], str(created.id))
        again = self.client.post(f"/api/v1/ai/runs/{run.id}/incidents/followup", data=json.dumps(body),
                                 content_type="application/json", headers=self.headers)
        self.assertEqual(again.status_code, 409)
