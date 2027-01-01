"""TW-876: In Python passt „$“ auch vor einem Zeilenumbruch am Ende."""
import importlib
import re
import sys

from django.test import SimpleTestCase

from config.tests_deploy_templates import REPO_ROOT


class ApexPatternTests(SimpleTestCase):
    def test_no_pattern_accepts_a_line_break_at_the_end(self):
        scripts = str(REPO_ROOT / "scripts")
        sys.path.insert(0, scripts)
        self.addCleanup(sys.path.remove, scripts)
        routes = importlib.import_module("imac_worker_apex_routes")
        good = {"IDENT_RE": "APP_USER", "ALIAS_RE": "db.test", "EZCONNECT_RE": "db.example.org:1521/pdb1", "COMMIT_RE": "a" * 40,
                "BRANCH_RE": "ai/tw-1", "VERSION_RE": "1.2.3", "SOURCE_PART_RE": "f100", "SCRIPT_RE": "001_start.sql"}
        anchored = {name for name, value in vars(routes).items() if isinstance(value, re.Pattern) and value.pattern.startswith("^")}
        self.assertLessEqual(set(good), anchored)
        for name in anchored:
            self.assertFalse(getattr(routes, name).pattern.endswith("$"), name)
        for name, value in good.items():
            with self.subTest(name=name):
                self.assertTrue(getattr(routes, name).match(value))
                self.assertIsNone(getattr(routes, name).match(value + "\n"))
