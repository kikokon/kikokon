"""Prüfmodus: Tests mit echtem npm werden übersprungen, sonst laufen sie."""
import os
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from apps.ai_assistant.check_tasks import CHECK_TASK_INSTRUCTION, REPORT_DIR, repo_change_hint
from apps.ai_assistant.incidents import incident_lines
from config.check_mode import needs_real_npm
from config.private_markers import private_only


class CheckModeTests(SimpleTestCase):
    def _run(self, mode):
        calls = []
        with mock.patch.dict(os.environ, {"TW_GUARD_MODE": mode}):
            class Probe(unittest.TestCase):
                @needs_real_npm
                def test_npm(self):
                    calls.append(1)
        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(Probe).run(result)
        return len(calls), len(result.skipped)

    def test_npm_tests_are_skipped_only_in_check_mode(self):
        self.assertEqual(self._run("check"), (0, 1))
        self.assertEqual(self._run(""), (1, 0))

    def test_check_task_that_should_change_a_repo_file_gets_a_hint(self):
        def hint(description, kind="PRUEFUNG"):
            return repo_change_hint(SimpleNamespace(task_kind=kind, description=description))

        text = "- Audit ohne Filter ausführen und das Ergebnis in `docs/ui-audit/ABNAHME.md` nachtragen."
        self.assertIn("docs/ui-audit/ABNAHME.md", hint(text))
        self.assertIn("Umsetzung", hint(text))
        self.assertEqual(hint(text, kind="UMSETZUNG"), "")
        for only_reading in (
            "Grundlage: `docs/ui-audit/ABNAHME.md`. Zeilennummern gelten für diesen Stand.",
            "Prüfe backend/apps/tasks/router.py auf N+1-Abfragen.\nErgebnis im Bericht dokumentieren.",
            "Siehe https://example.org/docs/anleitung.html und ergänzen, was fehlt.",
            "",
        ):
            with self.subTest(text=only_reading):
                self.assertEqual(hint(only_reading), "")

    @private_only("scripts/imac-worker/imac-worker-agent.py")
    def test_instruction_names_the_report_folder_of_the_worker_instead_of_variables(self):
        agent = (Path(__file__).resolve().parents[3] / "scripts/imac-worker/imac-worker-agent.py").read_text(encoding="utf-8")
        self.assertRegex(agent, rf'CHECK_REPORT_REL = .*{re.escape(REPORT_DIR)}')
        self.assertIn(f"`{REPORT_DIR}/ui-audit/`", CHECK_TASK_INSTRUCTION)
        self.assertNotIn("$TW_CHECK_REPORT_DIR", CHECK_TASK_INSTRUCTION)
        self.assertNotIn("$UI_AUDIT_OUT", CHECK_TASK_INSTRUCTION)

    def test_identical_incidents_are_listed_once_with_count(self):
        blocked = {"source": "guard", "what": "Nicht freigegeben", "command": "npm sbom", "assessment": "Gesperrt."}
        lines = incident_lines([blocked, {**blocked, "command": "npm ci"}, blocked], limit=5)
        self.assertEqual(len(lines), 2)
        self.assertIn("Nicht freigegeben (2-mal) · Befehl: npm sbom", lines[0])
        self.assertNotIn("-mal", lines[1])
