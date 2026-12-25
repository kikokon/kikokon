"""TW-509: Architekturentscheidungen (ADRs) unter docs/entscheidungen.

Prüft Aufbau, Nummerierung und Index der ADRs sowie den Verweis aus CONTRIBUTING.md.
Läuft im privaten Repository und im Exportbaum (``docs/entscheidungen`` wird exportiert).
"""
from __future__ import annotations

import re
from pathlib import Path

from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[2]
DECISIONS_DIR = REPO_ROOT / "docs" / "entscheidungen"
ADR_NAME = re.compile(r"^(\d{4})-[a-z0-9-]+\.md$")
REQUIRED_FIELDS = ("Status", "Datum", "Verweis")
REQUIRED_SECTIONS = ("## Kontext", "## Entscheidung", "## Folgen")


def _adr_files() -> list[Path]:
    return sorted(p for p in DECISIONS_DIR.glob("*.md") if ADR_NAME.match(p.name))


class DecisionRecordTests(SimpleTestCase):
    def test_folder_has_readme_with_template_and_eight_adrs(self):
        readme = DECISIONS_DIR / "README.md"
        self.assertTrue(readme.is_file(), "docs/entscheidungen/README.md fehlt")
        text = readme.read_text(encoding="utf-8")
        self.assertIn("## Vorlage", text)
        self.assertIn("## Index", text)
        self.assertGreaterEqual(len(_adr_files()), 8)

    def test_numbers_are_contiguous_and_unique(self):
        numbers = [int(ADR_NAME.match(p.name).group(1)) for p in _adr_files()]
        self.assertEqual(numbers, list(range(1, len(numbers) + 1)))

    def test_every_adr_has_fields_and_sections(self):
        for path in _adr_files():
            text = path.read_text(encoding="utf-8")
            with self.subTest(adr=path.name):
                number = int(path.name[:4])
                self.assertRegex(text.splitlines()[0], rf"^# ADR {number:04d}: \S")
                for field in REQUIRED_FIELDS:
                    self.assertRegex(text, rf"(?m)^- \*\*{field}:\*\* \S", f"Feld {field} fehlt")
                self.assertRegex(
                    text, r"(?m)^- \*\*Status:\*\* (Vorgeschlagen|Angenommen|Abgelöst|Verworfen)\b"
                )
                self.assertRegex(text, r"(?m)^- \*\*Datum:\*\* \d{4}-\d{2}-\d{2}$")
                for section in REQUIRED_SECTIONS:
                    self.assertRegex(text, rf"(?m)^{re.escape(section)}$", f"{section} fehlt")

    def test_index_lists_every_adr(self):
        index = (DECISIONS_DIR / "README.md").read_text(encoding="utf-8")
        for path in _adr_files():
            with self.subTest(adr=path.name):
                self.assertIn(f"]({path.name})", index)

    def test_contributing_points_to_folder_and_explains_when(self):
        text = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        self.assertIn("docs/entscheidungen/", text)
        self.assertIn("Architecture decisions", text)
        self.assertIn("Architekturentscheidungen", text)
