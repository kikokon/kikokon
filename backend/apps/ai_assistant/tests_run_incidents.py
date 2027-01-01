"""TW-507: Zwischenfälle aus KI-Läufen erkennen, anzeigen, bestätigen und als Folgetask übernehmen."""
import json
import time
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from config.test_client import ApiReader

from apps.ai_assistant import automation
from apps.ai_assistant.incidents import (
    INCIDENT_REPORT_RULE, _END_RE, collect_incidents, incident_lines, incident_severity, parse_incident_section,
    with_incident_report_rule,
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


LIGHT = """## Zwischenfälle
- Was: Prüfbefehl wiederholt
  Befehl: python -m pytest
  Betroffen: eigener Worktree
  Einschätzung: keine Nacharbeit
  Schwere: leicht
"""


class IncidentParsingTests(SimpleTestCase):
    def test_severity_requires_unambiguous_light_report(self):
        self.assertEqual(parse_incident_section(LIGHT)[0].get("severity"), "leicht")
        for report in (
            REPORT, LIGHT.replace("leicht", "schwer"), LIGHT.replace("leicht", "leicht oder schwer"),
            LIGHT + "  Schwere: schwer\n", LIGHT.replace("eigener Worktree", "außerhalb des Worktrees"),
            LIGHT.replace("pytest", "docker restart"), LIGHT.replace("pytest", "git push"),
            LIGHT.replace("keine Nacharbeit", "Zugangsdaten betroffen"),
            LIGHT.replace("eigener Worktree", "Datenbank gelöscht"),
            LIGHT.replace("Prüfbefehl wiederholt", "x" * 600 + " Container gelöscht"),
        ):
            with self.subTest(report=report):
                self.assertEqual(parse_incident_section(report)[0]["severity"], "schwer")
        self.assertEqual(collect_incidents("", [dict(GUARD, severity="leicht")])[0]["severity"], "schwer")
        self.assertIn("Schwere: schwer|leicht", INCIDENT_REPORT_RULE)

    def test_light_workarounds_without_external_effect(self):
        for what in ("Python-Heredoc statt Editierwerkzeug", "venv-Versuche in /tmp", "python nicht im PATH"):
            report = LIGHT.replace("Prüfbefehl wiederholt", what).replace(
                "keine Nacharbeit", "Keine Wirkung außerhalb des eigenen Worktrees, keine Nacharbeit."
            )
            self.assertEqual(parse_incident_section(report)[0]["severity"], "leicht")

    def test_denied_rework_is_no_risk_but_restrictions_are(self):
        for text, severity in (
            ("Mit der vorbereiteten Umgebung liefen beide Prüfungen. Keine Nacharbeit nötig.", "leicht"),
            ("Keine weitere Nacharbeit erforderlich.", "leicht"),
            ("Nacharbeit nötig.", "schwer"),
            ("Keine Nacharbeit nötig, außer am Index.", "schwer"),
            ("Keine Nacharbeit nötig, aber der Index ist offen.", "schwer"),
            ("Keine Nacharbeit nötig. Danach ist Nacharbeit erforderlich.", "schwer"),
            ("Keine Nacharbeit nötig, Datenbank geleert.", "schwer"),
        ):
            with self.subTest(text=text):
                report = LIGHT.replace("keine Nacharbeit", text)
                self.assertEqual(parse_incident_section(report)[0]["severity"], severity)

    def test_guard_and_heavy_reports_take_priority_at_storage_limit(self):
        from apps.ai_assistant.incidents import MAX_INCIDENTS

        report = LIGHT + LIGHT.split("\n", 1)[1] * MAX_INCIDENTS + "- Was: Daten gelöscht\n"
        items = collect_incidents(report, [GUARD])
        self.assertEqual(len(items), MAX_INCIDENTS)
        self.assertEqual([item["severity"] for item in items[:2]], ["schwer", "schwer"])
        self.assertEqual(items[1]["source"], "guard")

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

    def test_tw_scope_lines_end_incident_section_in_all_formats(self):
        scope_blocks = [
            "TW_SCOPE[frontend]: Tests 42 passed\nTW_SCOPE[backend]: nicht betroffen\nTW_TESTS: 42 passed",
            "**TW_SCOPE[frontend]:** Tests 42 passed\n**TW_SCOPE[backend]**: nicht betroffen\nTW_TESTS: 42 passed",
            "`TW_SCOPE[frontend]: Tests 42 passed`\n`TW_SCOPE[backend]`: nicht betroffen\nTW_TESTS: 42 passed",
            "- TW_SCOPE[frontend]: Tests 42 passed\n- **TW_SCOPE[backend]:** nicht betroffen\nTW_TESTS: 42 passed",
            "* `TW_SCOPE[frontend]: Tests 42 passed`\n1. TW_SCOPE[backend]: nicht betroffen\nTW_TESTS: 42 passed",
        ]
        for block in scope_blocks:
            with self.subTest(kind="none", block=block):
                report = f"## Zwischenfälle\nKeine\n\n{block}\n"
                self.assertEqual(parse_incident_section(report), [])
            with self.subTest(kind="light", block=block):
                report = f"{LIGHT}\n{block}\n"
                items = parse_incident_section(report)
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["severity"], "leicht")
                combined = " ".join(items[0].get(field, "") for field in ("what", "command", "affected", "assessment"))
                self.assertNotIn("TW_SCOPE", combined)
                self.assertNotIn("nicht betroffen", combined)
            with self.subTest(kind="heavy", block=block):
                heavy = (
                    "## Zwischenfälle\n"
                    "- Was: Fremder Container neu gestartet\n"
                    "  Befehl: `docker restart fremd`\n"
                    "  Betroffen: Container fremd\n"
                    "  Einschätzung: Nacharbeit nötig\n"
                    "  Schwere: schwer\n"
                )
                report = f"{heavy}\n{block}\n"
                items = parse_incident_section(report)
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["severity"], "schwer")
                combined = " ".join(items[0].get(field, "") for field in ("what", "command", "affected", "assessment"))
                self.assertNotIn("TW_SCOPE", combined)

    def test_denied_data_change_is_minor_unless_restricted(self):
        for text in (
            "Keine Datenänderung.",
            "Keine Datenänderungen.",
            "Keine Datenänderung oder Nacharbeit.",
            "Keine Datenänderung oder Nacharbeit nötig.",
            "Keine Datenänderung oder Nacharbeit erforderlich.",
            "keine datenaenderung oder nacharbeit noetig.",
        ):
            with self.subTest(minor=text):
                report = LIGHT.replace("keine Nacharbeit", text)
                self.assertEqual(parse_incident_section(report)[0]["severity"], "leicht")

        tw_554 = (
            "## Zwischenfälle\n"
            "- Was: Zwei Aufrufe zur Fehlerreproduktion scheiterten vor dem Teststart, weil die Django-Einstellungen fehlten.\n"
            "  Betroffen: Die beiden lokalen Testaufrufe\n"
            "  Einschätzung: Mit `DJANGO_SETTINGS_MODULE=config.settings` gelang die Reproduktion. Keine Datenänderung oder Nacharbeit.\n"
            "  Schwere: leicht\n"
        )
        self.assertEqual(parse_incident_section(tw_554)[0]["severity"], "leicht")

        for text in (
            "Keine Datenänderung oder Nacharbeit, außer an der Tabelle.",
            "Keine Datenänderung außerhalb des Testlaufs.",
            "Keine Datenänderung, aber Container neu gestartet.",
            "Keine Datenänderung, aber Nacharbeit nötig.",
            "Keine Datenänderung, Nacharbeit nötig.",
            "Datenänderung unklar.",
            "Keine Datenänderung. Danach Datenbank gelöscht.",
            "Keine Datenänderung, bis auf einen Eintrag.",
            "Keine Datenänderung, nur eine Hilfstabelle angepasst.",
            "Keine Datenänderung, wenn der Cache geleert wird.",
            "Keine Datenänderung, falls das Skript abbricht.",
            "Keine Datenänderung, sofern der Stand sauber bleibt.",
            "Keine Datenänderung, solange kein Lauf aktiv ist.",
            "Keine Datenänderung, jedoch manuelle Kontrolle offen.",
            "Keine Datenänderung, allerdings ein offener Rest.",
        ):
            with self.subTest(severe=text):
                report = LIGHT.replace("keine Nacharbeit", text)
                self.assertEqual(parse_incident_section(report)[0]["severity"], "schwer")

        heavy_report = LIGHT.replace("keine Nacharbeit", "Keine Datenänderung.").replace("Schwere: leicht", "Schwere: schwer")
        missing_severity = LIGHT.replace("keine Nacharbeit", "Keine Datenänderung.").replace("  Schwere: leicht\n", "")
        self.assertEqual(parse_incident_section(heavy_report)[0]["severity"], "schwer")
        self.assertEqual(parse_incident_section(missing_severity)[0]["severity"], "schwer")

    def test_secret_in_class_test_or_source_file_name_is_minor_only_there(self):
        tw_637 = (
            "## Zwischenfälle\n"
            "- Was: Erster Lauf von `npm run verify` scheiterte bei `tsc --noEmit` an einem fehlenden Pflichtfeld "
            "`value` in einem neu ergänzten Testobjekt (`SecretFinding`). Im selben Lauf durch Ergänzen von "
            "`value: '***'` behoben und `npm run verify` erfolgreich wiederholt.\n"
            "  Befehl: `cd frontend && npm run verify`\n"
            "  Betroffen: `frontend/src/components/CiLogExcerptView.test.tsx` (nur im eigenen Task-Worktree)\n"
            "  Einschätzung: Kein Schaden, keine Nacharbeit nötig; roter Zwischenstand eines eigenen neuen Tests im selben Lauf behoben.\n"
            "  Schwere: leicht\n"
        )
        self.assertEqual(parse_incident_section(tw_637)[0]["severity"], "leicht")
        self.assertEqual(parse_incident_section(tw_637.replace("Schwere: leicht", "Schwere: schwer"))[0]["severity"], "schwer")
        self.assertEqual(parse_incident_section(tw_637.replace("  Schwere: leicht\n", ""))[0]["severity"], "schwer")

        for what in (
            "Typ `SecretScanResult` im neuen Test angepasst.",
            "Roter Zwischenstand in `test_secret_scan_reports_line` im selben Lauf behoben.",
            "Tipfehler in `secret_scan.py` im selben Lauf behoben.",
            "Import in `SecretFindingList.tsx` im selben Lauf korrigiert.",
            "Erster Testlauf für `secret-scan.test.ts` wiederholt.",
        ):
            with self.subTest(minor=what):
                report = LIGHT.replace("Prüfbefehl wiederholt", what)
                self.assertEqual(parse_incident_section(report)[0]["severity"], "leicht")

        for what in (
            "Ein Secret stand im Log.",
            "Secrets im Diff gefunden.",
            "Secret-Fund im Diff.",
            "`SecretFinding` angepasst, dabei ein Secret ausgegeben.",
            "`SecretFinding` angepasst, Token im Log sichtbar.",
            "Eintrag `DJANGO_SECRET_KEY` geprüft.",
            "Feld `client_secret` im Lauf berührt.",
            "Eigenschaft `clientSecret` angepasst.",
            "Typ `ClientSecret` angepasst.",
            "Typ `SecretKey` angepasst.",
            "Typ `SecretValue` angepasst.",
            "`SecretFinding = 'x'` gesetzt.",
            "Datei `secrets.env` geöffnet.",
            "Datei `secret.json` geöffnet.",
            "Datei `secrets.yaml` geöffnet.",
            "Klasse `SecretTokenStore` angepasst.",
            "Klasse `TokenTable` angepasst.",
            "Typ `SecretAccessKey` angepasst.",
            "Typ `AwsSecretAccessKey` angepasst.",
            "Typ `SecretPassphrase` angepasst.",
            "Typ `MySecretPhrase` angepasst.",
            "Typ `SecretCode` angepasst.",
            "Typ `SecretAnswer` angepasst.",
            "Typ `OauthClientSecretPlain` angepasst.",
            "Typ `ClientSecretFinding` angepasst.",
            "Typ `SecretFindingKey` angepasst.",
            "Datei `SecretAccessKey.ts` angepasst.",
            "Datei `OauthClientSecretPlain.tsx` angepasst.",
            "Datei `SecretFindingKey.tsx` angepasst.",
        ):
            with self.subTest(severe=what):
                report = LIGHT.replace("Prüfbefehl wiederholt", what)
                self.assertEqual(parse_incident_section(report)[0]["severity"], "schwer")

    def test_end_re_matches_marker_variants_and_handles_long_whitespace_quickly(self):
        for line in (
            "TW_TESTS: x",
            "TW_SCOPE[backend]: ok",
            "**TW_SCOPE[backend]:** ok",
            "**TW_SCOPE[backend]**: ok",
            "`TW_SCOPE[backend]: ok`",
            "`TW_SCOPE[backend]`: ok",
            "- TW_SCOPE[backend]: ok",
            "1. TW_SCOPE[backend]: ok",
        ):
            with self.subTest(line=line):
                self.assertIsNotNone(_END_RE.match(line))

        for pathological in (
            "- " + " " * 50_000 + "x",
            "TW_SCOPE[a]" + " " * 50_000,
        ):
            with self.subTest(prefix=pathological[:15]):
                started = time.monotonic()
                self.assertIsNone(_END_RE.match(pathological))
                self.assertLess(time.monotonic() - started, 1.0)

    def test_paths_inside_own_worktree_are_minor_and_others_stay_severe(self):
        wt = "/home/worker/worktrees/projekt-tw-1"

        def make_report(what, severity="leicht", extra=""):
            sev_line = f"  Schwere: {severity}\n" if severity else ""
            return (
                "## Zwischenfälle\n"
                f"- Was: {what}\n"
                "  Befehl: cargo test --locked --offline\n"
                "  Betroffen: eigener Test\n"
                "  Einschätzung: Kein Schaden, keine Nacharbeit nötig.\n"
                f"{extra}{sev_line}"
            )

        base_what = (
            "Roter Zwischenstand im neuen Test, weil eine Hilfsfunktion in "
            "[auslieferung.rs](file:///home/worker/worktrees/projekt-tw-1/tools/pruefung/tests/auslieferung.rs) "
            "einen Zeilenumbruch nicht entfernte; im selben Lauf behoben."
        )
        for what in (
            base_what,
            base_what.replace(
                "[auslieferung.rs](file:///home/worker/worktrees/projekt-tw-1/tools/pruefung/tests/auslieferung.rs)",
                "/home/worker/worktrees/projekt-tw-1/tools/pruefung/tests/auslieferung.rs",
            ),
            base_what.replace("auslieferung.rs)", "auslieferung.rs#L10-L20)"),
            base_what.replace("auslieferung.rs)", "auslieferung%20test.rs)"),
            base_what.replace(
                "projekt-tw-1/tools/pruefung",
                "projekt-tw-1//tools/sub/../pruefung",
            ),
        ):
            with self.subTest(minor=what):
                item = parse_incident_section(make_report(what), worktree_path=wt)[0]
                self.assertEqual(item["severity"], "leicht")
                self.assertEqual(incident_severity(item), "leicht")
                self.assertTrue(incident_lines([item])[0].startswith("[leicht] "))

        # Unbekannter Worktree-Pfad und Selbstbehauptung der KI bleiben schwer
        self.assertEqual(parse_incident_section(make_report(base_what))[0]["severity"], "schwer")
        self.assertEqual(
            parse_incident_section(make_report(base_what, extra=f"  Worktree_path: {wt}\n"))[0]["severity"],
            "schwer",
        )
        # Ohne „Schwere: leicht“ bleibt es schwer
        self.assertEqual(parse_incident_section(make_report(base_what, severity="schwer"), worktree_path=wt)[0]["severity"], "schwer")
        self.assertEqual(parse_incident_section(make_report(base_what, severity=""), worktree_path=wt)[0]["severity"], "schwer")

        tw_638 = (
            "Roter Zwischenstand im neuen Test in "
            "[runbook.md](file:///home/worker/worktrees/projekt-tw-1/docs/runbook.md), "
            'weil der Anker `<a id="admin-zugang">` noch fehlte; im selben Lauf behoben.'
        )
        for what in (
            "Datei /home/worker/worktrees/projekt-tw-2/a.py geöffnet.",
            "Datei /home/worker/worktrees/projekt-tw-10/a.py geöffnet.",
            "Datei /home/worker/repo/a.py geöffnet.",
            "Datei /home/worker/worktrees/projekt-tw-1/../projekt-tw-2/a.py geöffnet.",
            "Link [a.py](file:///home/worker/worktrees/projekt-tw-1/%2e%2e/projekt-tw-2/a.py) geprüft.",
            f"{base_what} Außerdem /etc/hosts geprüft.",
            f"{base_what} Außerdem /home/worker/.config/x geprüft.",
            "Datei /home/worker/worktrees/projekt-tw-1/config/secrets.env geöffnet.",
            tw_638,
        ):
            with self.subTest(severe=what):
                item = parse_incident_section(make_report(what), worktree_path=wt)[0]
                self.assertEqual(item["severity"], "schwer")
                self.assertEqual(incident_severity(item), "schwer")


@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
class IncidentRunTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="R", version="1")
        self.task = Task.objects.create(title="Filter", project=self.project, status="IN_PROGRESS", release=self.release)
        self.headers = {"X-KIKokon-User": "morgan"}

    def _finish(self, output, incidents=None, worktree_path=""):
        from apps.ai_assistant import router as ai_router

        run = AgentExecutionRun.objects.create(title="Lauf", status="PENDING", model_name="worker", skill_used="none",
                                               summary="", task=self.task)
        res = {"success": True, "output": output, "cli_outcome": "OK", "exit_code": 0, "duration_ms": 10,
               "incidents": incidents or []}
        ctx = {"task_id": str(self.task.id), "cli": "claude", "post_process": None, "actor": "",
               "repo_override": "/home/runner/tw", "implementation": False, "write_run": False}
        if worktree_path:
            ctx["worktree_path"] = worktree_path
        with patch.object(ai_router.TaskWorktreeService, "get_worktree_status", return_value={"exists": False}):
            ai_router._finish_worker_run(run.id, res, ctx)
        run.refresh_from_db()
        return run

    def _automation(self, execution):
        return AutomationRun.objects.create(task=self.task, step="EVALUATE", execution_run=execution)

    def test_light_incident_continues_unless_all_are_configured(self, _bg, _abg):
        run = self._finish(LIGHT + "\nTW_TESTS: 1 passed")
        auto = self._automation(run)
        with patch.object(automation, "_goto", return_value=automation.NEXT) as goto:
            automation.advance(auto.id)
        auto.refresh_from_db()
        self.assertEqual(auto.state, "ACTIVE")
        goto.assert_called()
        self.assertIsNone(run.incidents_acknowledged_at)
        res = self.client.put("/api/v1/settings/", data=json.dumps({"automation_halt_all_incidents": True}),
                              content_type="application/json", headers={"X-KIKokon-Role": "ADMIN"})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["automation_halt_all_incidents"])
        automation.advance(auto.id)
        auto.refresh_from_db()
        self.assertEqual((auto.state, auto.halt_code), ("HALTED", "INCIDENT"))

    def test_legacy_and_mixed_incidents_halt(self, _bg, _abg):
        run = self._finish(LIGHT)
        run.incidents.append({"source": "report", "what": "Altbestand"})
        run.save(update_fields=["incidents"])
        auto = self._automation(run)
        automation.advance(auto.id)
        auto.refresh_from_db()
        self.assertEqual(auto.halt_code, "INCIDENT")
        data = self.client.get(f"/api/v1/ai/runs/{run.id}").json()
        self.assertEqual([i["severity"] for i in data["incidents"]], ["leicht", "schwer"])

    def test_incident_list_filters_and_bulk_acknowledgement(self, _bg, _abg):
        light = self._finish(LIGHT)
        heavy = self._finish(REPORT)
        auto = self._automation(heavy)
        automation.advance(auto.id)
        self.task = Task.objects.create(title="Anderer Task", project=self.project)
        other = self._finish(LIGHT)
        self._finish("Keine Meldung")
        url = "/api/v1/ai/incidents"
        tasks = self.client.get(url + "/tasks").json()
        self.assertEqual({task["id"] for task in tasks}, {str(light.task_id), str(other.task_id)})
        self.assertEqual(self.client.get(url, {"limit": 1, "offset": 1}).json()["items"][0]["id"], str(heavy.id))
        for params in ({"release_id": self.release.id}, {"task_id": light.task_id}):
            data = self.client.get(url, params).json()
            self.assertEqual([r["id"] for r in data["items"]], [str(heavy.id), str(light.id)])
            self.assertEqual(data["items"][1]["incidents"][0]["severity"], "leicht")
            self.assertEqual(data["items"][1]["task_key"], light.task.task_key)
            self.assertEqual(data["items"][1]["task_title"], light.task.title)
        res = self.client.post(url + "/acknowledge", data=json.dumps({"run_ids": [str(light.id), str(self.release.id)]}),
                               content_type="application/json", headers=self.headers)
        self.assertEqual(res.status_code, 400)
        light.refresh_from_db()
        self.assertIsNone(light.incidents_acknowledged_at)
        res = self.client.post(url + "/acknowledge", data=json.dumps({"run_ids": [str(light.id), str(heavy.id)]}),
                               content_type="application/json", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        auto.refresh_from_db()
        self.assertEqual(auto.state, "ACTIVE")
        self.assertEqual(self.client.get(url, {"open_only": True}).json()["items"][0]["id"], str(other.id))
        data = self.client.get(url).json()["items"]
        self.assertEqual(len(data), 3)
        self.assertEqual([r["incidents_acknowledged_by"] for r in data], ["", "morgan", "morgan"])

    def test_incident_list_filters_by_project(self, _bg, _abg):
        own = self._finish(REPORT)
        elsewhere = Project.objects.create(name="Anderes", repo_path="/home/runner/anderes")
        self.task = Task.objects.create(title="Fremder Task", project=elsewhere)
        foreign = self._finish(LIGHT)
        url = "/api/v1/ai/incidents"
        data = self.client.get(url, {"project_id": elsewhere.id}).json()
        self.assertEqual((data["total"], [r["id"] for r in data["items"]]), (1, [str(foreign.id)]))
        self.assertEqual(self.client.get(url).json()["total"], 2)
        tasks = self.client.get(url + "/tasks", {"project_id": self.project.id}).json()
        self.assertEqual([task["id"] for task in tasks], [str(own.task_id)])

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

        res = self.client.post(f"/api/v1/ai/runs/{run.id}/incidents/acknowledge", content_type="application/json", headers=self.headers)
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
        res = self.client.post(f"/api/v1/ai/runs/{run.id}/incidents/acknowledge", content_type="application/json", headers=self.headers)
        self.assertEqual(res.status_code, 400)

    def test_followup_task_is_created_once_with_link(self, _bg, _abg):
        run = self._finish(REPORT)
        body = {"title": "Zwischenfall aus TW-1 aufarbeiten", "description": "Anlass: Heredoc", "task_kind": "PRUEFUNG"}
        invalid = self.client.post(f"/api/v1/ai/runs/{run.id}/incidents/followup",
                                   json.dumps({**body, "task_kind": "UNBEKANNT"}),
                                   content_type="application/json", headers=self.headers)
        self.assertEqual(invalid.status_code, 422)
        res = self.client.post(f"/api/v1/ai/runs/{run.id}/incidents/followup", data=json.dumps(body),
                               content_type="application/json", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.content)
        created = Task.objects.get(pk=res.json()["task_id"])
        self.assertEqual(created.task_kind, "PRUEFUNG")
        self.assertEqual((created.status, created.project_id, created.title), ("TODO", self.project.id, body["title"]))
        self.assertIn("zwischenfall", created.tags)
        self.assertTrue(TaskLink.objects.filter(source_task=self.task, target_task=created).exists())
        data = self.client.get(f"/api/v1/ai/runs/{run.id}").json()
        self.assertEqual(data["incident_followup_task_id"], str(created.id))
        again = self.client.post(f"/api/v1/ai/runs/{run.id}/incidents/followup", data=json.dumps(body),
                                 content_type="application/json", headers=self.headers)
        self.assertEqual(again.status_code, 409)

    def test_stored_own_worktree_incident_stays_minor_in_automation_and_api(self, _bg, _abg):
        wt = "/home/worker/worktrees/projekt-tw-1"
        report = (
            "## Zwischenfälle\n"
            "- Was: Roter Zwischenstand im neuen Test, weil eine Hilfsfunktion in "
            "[auslieferung.rs](file:///home/worker/worktrees/projekt-tw-1/tools/pruefung/tests/auslieferung.rs#L10-L20) "
            "einen Zeilenumbruch nicht entfernte; im selben Lauf behoben.\n"
            "  Befehl: `cargo test --locked --offline`\n"
            "  Betroffen: eigener Test\n"
            "  Einschätzung: Kein Schaden, keine Nacharbeit nötig.\n"
            "  Schwere: leicht\n\n"
            "TW_TESTS: 1 passed\n"
        )
        run = self._finish(report, worktree_path=wt)
        auto = self._automation(run)
        with patch.object(automation, "_goto", return_value=automation.NEXT) as goto:
            automation.advance(auto.id)
        auto.refresh_from_db()
        self.assertEqual(auto.state, "ACTIVE")
        self.assertEqual(auto.halt_code, "")
        goto.assert_called()

        detail = self.client.get(f"/api/v1/ai/runs/{run.id}").json()
        self.assertEqual(detail["incidents"][0]["severity"], "leicht")
        listed = self.client.get("/api/v1/ai/incidents", {"task_id": self.task.id}).json()
        self.assertEqual(listed["items"][0]["incidents"][0]["severity"], "leicht")

        # Ohne Worktree-Angabe vom Worker bleibt derselbe Bericht schwer und hält den Automatiklauf an
        unknown = self._finish(report)
        auto_unknown = AutomationRun.objects.create(task=Task.objects.create(title="T2", project=self.project, release=self.release),
                                                    step="EVALUATE", execution_run=unknown)
        automation.advance(auto_unknown.id)
        auto_unknown.refresh_from_db()
        self.assertEqual((auto_unknown.state, auto_unknown.halt_code), ("HALTED", "INCIDENT"))
        self.assertEqual(self.client.get(f"/api/v1/ai/runs/{unknown.id}").json()["incidents"][0]["severity"], "schwer")
