"""TW-590: Vorab-Export-Scan (private Bezüge) am Worker vor dem Push.

Echte Git-Repos (bare origin + Worker-Klon + Task-Worktree), das echte Skript `scripts/ci_public_scan.py`
aus origin/main sowie synthetische Muster und Ausnahmen (keine echten privaten Begriffe).
"""
import os
import shutil
import subprocess
from pathlib import Path
from unittest import skipUnless

from django.test import SimpleTestCase

from . import tests_worker_preview_routes as routes_tests
from .tests_worker_preview_routes import MODULE_PATH, _sh

REPO_ROOT = Path(__file__).resolve().parents[3]
PUBLIC_SCAN_SCRIPT = REPO_ROOT / "scripts" / "ci_public_scan.py"
# Synthetisches Prüfwort (kein echter privater Bezug)
FORBIDDEN_WORD = "".join(["tw590", "-sperr", "-wort"])


def _git_out(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
@skipUnless(PUBLIC_SCAN_SCRIPT.exists(), "scripts/ci_public_scan.py fehlt")
class WorkerPublicScanTests(SimpleTestCase):
    setUp_git = routes_tests.WorkerGitRoutesTests.setUp
    tearDown = routes_tests.WorkerGitRoutesTests.tearDown
    _post = routes_tests.WorkerGitRoutesTests._post

    def setUp(self):
        self.setUp_git()
        scripts = self.seed / "scripts"
        scripts.mkdir()
        shutil.copy(PUBLIC_SCAN_SCRIPT, scripts / "ci_public_scan.py")
        (scripts / "public-private-patterns.txt").write_text(f"# synthetisch\n{FORBIDDEN_WORD}\n", encoding="utf-8")
        (scripts / "public-exclude.txt").write_text(
            "# Ausnahmen\nscripts/public-exclude.txt\nscripts/public-private-patterns.txt\nprivate-only/\nCLAUDE.md\n",
            encoding="utf-8",
        )
        # Bestehende unveränderte Datei mit Altbestand darf künftige Tasks nicht blockieren
        (self.seed / "legacy.txt").write_text(f"alt={FORBIDDEN_WORD}\n", encoding="utf-8")
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "public scan scripts")
        _sh(self.seed, "push", "origin", "HEAD:main")
        _sh(self.repo, "pull", "--ff-only", "origin", "main")
        self.mod.GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        self.wt = Path(self._post("/worktree/prepare")["worktree_path"])

    def _remote_heads(self):
        return _git_out(self.root, "ls-remote", "--heads", str(self.origin))

    def _assert_no_forbidden_word(self, payload):
        self.assertNotIn(FORBIDDEN_WORD, str(payload).lower())

    def test_handbook_is_scanned_before_push(self):
        result = self._post(
            "/worktree/handbook", git_url=str(self.origin), branch="docs/handbuch-2026-12-27-120000-abcdef12",
            base_sha=_git_out(self.origin, "rev-parse", "main"), previous=[],
            files={"README.md": "# Handbuch\n\n- [Hilfe](hilfe.md)\n", "hilfe.md": f"# Hilfe\n{FORBIDDEN_WORD}\n"},
        )
        self.assertFalse(result["pushed"])
        self.assertEqual(result["public_scan"]["findings"], [{"file": "docs/handbuch/hilfe.md", "line": 2}])
        self._assert_no_forbidden_word(result)
        self.assertNotIn("docs/handbuch-", self._remote_heads())

    def test_finding_in_new_test_file_blocks_commit_and_push_with_file_and_line(self):
        test_file = self.wt / "tests_feature.py"
        test_file.write_text(f"USER = 'po-test'\nOTHER = '{FORBIDDEN_WORD}'\n", encoding="utf-8")
        head_before = _git_out(self.wt, "rev-parse", "HEAD")

        pub = self._post("/worktree/publish", commit_message="feat(TW-5): test")

        self.assertFalse(pub["success"])
        self.assertFalse(pub["pushed"])
        self.assertEqual(pub["public_scan"]["state"], "findings")
        self.assertEqual(pub["public_scan"]["findings"], [{"file": "tests_feature.py", "line": 2}])
        self.assertIn("tests_feature.py:2", pub["message"])
        self.assertIn("kein Push", pub["message"])
        self._assert_no_forbidden_word(pub)
        self.assertEqual(_git_out(self.wt, "rev-parse", "HEAD"), head_before)  # kein Commit
        self.assertNotIn("ai/tw-5", self._remote_heads())
        self.assertIn("tests_feature.py", _git_out(self.wt, "status", "--porcelain"))

    def test_finding_in_committed_change_also_blocks_push(self):
        (self.wt / "tests_committed.py").write_text(f"VALUE = '{FORBIDDEN_WORD.upper()}'\n", encoding="utf-8")
        _sh(self.wt, "add", "-A")
        _sh(self.wt, "commit", "-m", "wip")

        pub = self._post("/worktree/publish", commit_message="feat(TW-5): wip")

        self.assertFalse(pub["success"])
        self.assertFalse(pub["pushed"])
        self.assertEqual(pub["public_scan"]["findings"], [{"file": "tests_committed.py", "line": 1}])
        self._assert_no_forbidden_word(pub)
        self.assertNotIn("ai/tw-5", self._remote_heads())

    def test_clean_change_and_excluded_files_push_as_before(self):
        (self.wt / "tests_clean.py").write_text("USER = 'po-test'\nHOST = 'example.org'\n", encoding="utf-8")
        (self.wt / "CLAUDE.md").write_text(f"privat: {FORBIDDEN_WORD}\n", encoding="utf-8")
        (self.wt / "private-only").mkdir()
        (self.wt / "private-only" / "notes.md").write_text(f"{FORBIDDEN_WORD}\n", encoding="utf-8")
        (self.wt / "docs" / "ui-audit").mkdir(parents=True)
        (self.wt / "docs" / "ui-audit" / "report.md").write_text(f"{FORBIDDEN_WORD}\n", encoding="utf-8")

        pub = self._post("/worktree/publish", commit_message="feat(TW-5): clean")

        self.assertTrue(pub["success"], pub)
        self.assertTrue(pub["pushed"])
        self.assertNotIn("public_scan", pub)
        self.assertIn("refs/heads/ai/tw-5", self._remote_heads())

    def test_worktree_cannot_bypass_scan_by_editing_exclude_or_patterns(self):
        (self.wt / "scripts" / "public-exclude.txt").write_text("tests_bypass.py\n", encoding="utf-8")
        (self.wt / "scripts" / "public-private-patterns.txt").write_text("harmlos-anderes\n", encoding="utf-8")
        (self.wt / "tests_bypass.py").write_text(f"X = '{FORBIDDEN_WORD}'\n", encoding="utf-8")

        pub = self._post("/worktree/publish", commit_message="feat(TW-5): bypass attempt")

        self.assertFalse(pub["success"])
        self.assertFalse(pub["pushed"])
        self.assertEqual(pub["public_scan"]["findings"], [{"file": "tests_bypass.py", "line": 1}])
        self.assertNotIn("ai/tw-5", self._remote_heads())

    def test_repo_without_public_scan_config_pushes_unchanged(self):
        # Entfernt Musterdatei aus origin/main (wie bei anderen Apps ohne öffentlichen Export)
        (self.seed / "scripts" / "public-private-patterns.txt").unlink()
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "remove patterns")
        _sh(self.seed, "push", "origin", "HEAD:main")
        (self.wt / "tests_any.py").write_text(f"X = '{FORBIDDEN_WORD}'\n", encoding="utf-8")

        pub = self._post("/worktree/publish", commit_message="feat(TW-5): foreign repo")

        self.assertTrue(pub["success"], pub)
        self.assertTrue(pub["pushed"])
        self.assertNotIn("public_scan", pub)
        self.assertIn("refs/heads/ai/tw-5", self._remote_heads())
