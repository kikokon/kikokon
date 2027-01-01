"""TW-514: Vorab-Secret-Scan am Worker vor dem Push und „Commits des Tasks zusammenfassen und neu pushen“.

Echte Git-Repos (bare origin + Worker-Klon + Task-Worktree), die Scan-Skripte der CI aus origin/main und ein
gitleaks-Stub, der einen zur Laufzeit gebauten Marker in den Diffs der Commits findet.
"""
import os
import shutil
import stat
import subprocess
from pathlib import Path
from unittest import mock, skipUnless

from django.test import SimpleTestCase

from . import tests_worker_preview_routes as routes_tests
from .tests_worker_preview_routes import MODULE_PATH, _sh

REPO_ROOT = Path(__file__).resolve().parents[3]
# Marker statt echter Zugangsdaten, zur Laufzeit zusammengesetzt
MARKER = "".join(["TW514", "_FAKE", "_LEAK"])

STUB = r"""#!/usr/bin/env bash
set -euo pipefail
LOG_OPTS=''
REPORT=''
REPO_DIR='.'
for arg in "$@"; do
  case "$arg" in
    --log-opts=*) LOG_OPTS="${arg#--log-opts=}" ;;
    --report-path=*) REPORT="${arg#--report-path=}" ;;
    git|--*) ;;
    *) REPO_DIR="$arg" ;;
  esac
done
OUT='['
SEP=''
for c in $(git -C "$REPO_DIR" rev-list $LOG_OPTS); do
  if git -C "$REPO_DIR" show --format= -U0 "$c" | grep -q "^+.*@@MARKER@@"; then
    FILE=$(git -C "$REPO_DIR" show --format= -U0 "$c" | grep -B20 "^+.*@@MARKER@@" | grep '^+++ b/' | tail -1 | sed 's#^+++ b/##')
    OUT="${OUT}${SEP}{\"Commit\":\"$c\",\"File\":\"$FILE\",\"StartLine\":1,\"RuleID\":\"test-rule\",\"Secret\":\"@@MARKER@@\"}"
    SEP=','
  fi
done
OUT="${OUT}]"
printf '%s' "$OUT" > "$REPORT"
if [ "$OUT" = '[]' ]; then exit 0; fi
exit 3
"""


def _git_out(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
@skipUnless((REPO_ROOT / "scripts" / "ci_secret_scan.sh").exists(), "Secret-Scan-Skripte fehlen")
class WorkerSecretScanTests(SimpleTestCase):
    setUp_git = routes_tests.WorkerGitRoutesTests.setUp
    tearDown = routes_tests.WorkerGitRoutesTests.tearDown
    _post = routes_tests.WorkerGitRoutesTests._post

    def setUp(self):
        self.setUp_git()
        # Die Scan-Skripte der CI liegen auf origin/main (dem geprüften Stand), nicht im Worktree
        (self.seed / "scripts").mkdir()
        for name in ("ci_secret_scan.sh", "ci_secret_report.py"):
            shutil.copy(REPO_ROOT / "scripts" / name, self.seed / "scripts" / name)
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "scan scripts")
        _sh(self.seed, "push", "origin", "HEAD:main")
        _sh(self.repo, "pull", "--ff-only", "origin", "main")
        stub = self.root / "fake-gitleaks"
        stub.write_text(STUB.replace("@@MARKER@@", MARKER), encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        self.enterContext(mock.patch.dict(os.environ, {"TW_GITLEAKS_BIN": str(stub)}))
        self.mod.GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        self.wt = Path(self._post("/worktree/prepare")["worktree_path"])

    def _remote_heads(self):
        return _git_out(self.root, "ls-remote", "--heads", str(self.origin))

    def _commit(self, name, content, message):
        (self.wt / name).write_text(content, encoding="utf-8")
        _sh(self.wt, "add", "-A")
        _sh(self.wt, "commit", "-m", message)

    def _assert_no_marker(self, payload):
        self.assertNotIn(MARKER, str(payload))

    # -- Vorab-Prüfung vor dem Push ---------------------------------------------------------

    def test_finding_in_current_state_blocks_commit_and_push(self):
        (self.wt / "tests_login.py").write_text(f"PASSWORD = '{MARKER}'\n", encoding="utf-8")
        head_before = _git_out(self.wt, "rev-parse", "HEAD")
        pub = self._post("/worktree/publish", commit_message="feat(TW-5): x")
        self.assertFalse(pub["success"])
        self.assertFalse(pub["pushed"])
        self.assertEqual(pub["secret_scan"]["state"], "current")
        finding = pub["secret_scan"]["findings"][0]
        self.assertEqual((finding["file"], finding["line"], finding["rule"], finding["value"]),
                         ("tests_login.py", 1, "test-rule", "***"))
        self.assertIn("kein Push", pub["message"])
        self._assert_no_marker(pub)
        self.assertEqual(_git_out(self.wt, "rev-parse", "HEAD"), head_before)  # kein Commit
        self.assertNotIn("ai/tw-5", self._remote_heads())
        self.assertIn("tests_login.py", _git_out(self.wt, "status", "--porcelain"))  # Index unverändert

    def test_finding_only_in_earlier_commit_is_detected_and_not_pushed(self):
        self._commit("tests_login.py", f"PASSWORD = '{MARKER}'\n", "test mit Zugangsdaten")
        (self.wt / "tests_login.py").write_text("PASSWORD = ''.join(['a', 'b'])\n", encoding="utf-8")
        pub = self._post("/worktree/publish", commit_message="fix: Testwert zur Laufzeit")
        self.assertFalse(pub["pushed"])
        self.assertEqual(pub["secret_scan"]["state"], "history")
        self.assertIn("früherer Commit", pub["message"])
        self._assert_no_marker(pub)
        self.assertNotIn("ai/tw-5", self._remote_heads())

    def test_clean_publish_pushes_as_before(self):
        self._commit("a.py", "a = 1\n", "a")
        (self.wt / "b.py").write_text("b = 2\n", encoding="utf-8")
        pub = self._post("/worktree/publish", commit_message="feat(TW-5): b")
        self.assertTrue(pub["success"], pub)
        self.assertNotIn("secret_scan", pub)
        self.assertIn("refs/heads/ai/tw-5", self._remote_heads())

    def test_secret_scan_route_reports_clean_head_for_history_case(self):
        self._commit("tests_login.py", f"PASSWORD = '{MARKER}'\n", "leak")
        self._commit("tests_login.py", "PASSWORD = ''\n", "fix")
        res = self._post("/worktree/secret-scan")
        self.assertTrue(res["supported"], res)
        self.assertEqual(res["head_sha"], _git_out(self.wt, "rev-parse", "HEAD"))
        self.assertEqual(res["current"]["state"], "clean")
        self._commit("other.py", f"TOKEN = '{MARKER}'\n", "leak again")
        res = self._post("/worktree/secret-scan")
        self.assertEqual(res["current"]["state"], "findings")
        self._assert_no_marker(res)

    # -- Zusammenfassen und neu pushen ------------------------------------------------------

    def _pushed_history_case(self):
        """Wie in der CI: Fund in Commit 1 ist gepusht, Commit 2 behebt ihn."""
        self._commit("tests_login.py", f"PASSWORD = '{MARKER}'\n", "leak")
        self._commit("tests_login.py", "PASSWORD = ''.join(['a', 'b'])\n", "fix")
        _sh(self.wt, "push", "origin", "HEAD:refs/heads/ai/tw-5")
        _sh(self.repo, "fetch", "origin")
        return _git_out(self.wt, "rev-parse", "HEAD")

    def test_squash_keeps_tree_pushes_with_lease_and_resets_worktree(self):
        old_head = self._pushed_history_case()
        old_tree = _git_out(self.wt, "rev-parse", "HEAD^{tree}")
        main_before = _git_out(self.origin, "rev-parse", "main")
        res = self._post("/worktree/squash", expected_head=old_head, commit_message="feat(TW-5): Login")
        self.assertTrue(res["success"], res)
        new_head = res["head_sha"]
        self.assertNotEqual(new_head, old_head)
        self.assertEqual(res["squashed_commits"], 2)
        self.assertEqual(_git_out(self.wt, "rev-parse", f"{new_head}^{{tree}}"), old_tree)  # Inhalt gleich
        self.assertEqual(_git_out(self.wt, "rev-parse", f"{new_head}^"), main_before)  # ein Commit auf main
        self.assertEqual(_git_out(self.origin, "rev-parse", "refs/heads/ai/tw-5"), new_head)
        self.assertEqual(_git_out(self.origin, "rev-parse", "main"), main_before)  # main unberührt
        self.assertEqual(_git_out(self.wt, "rev-parse", "HEAD"), new_head)  # Worktree auf neuem Stand
        self.assertEqual(_git_out(self.wt, "status", "--porcelain"), "")
        self.assertIn("--force-with-lease", res["message"])
        # Danach besteht auch der CI-Scan über alle Commits des PRs
        res = self._post("/worktree/secret-scan")
        self.assertEqual(res["current"]["state"], "clean")

    def test_squash_refuses_when_forgejo_branch_moved_lease(self):
        old_head = self._pushed_history_case()
        res = self._post("/worktree/squash", expected_head="f" * 40)
        self.assertFalse(res["success"])
        self.assertIn("geändert", res["message"])
        self.assertEqual(_git_out(self.origin, "rev-parse", "refs/heads/ai/tw-5"), old_head)

    def test_force_with_lease_rejects_concurrent_push(self):
        old_head = self._pushed_history_case()
        other = self.root / "other"
        _sh(self.root, "clone", "-b", "ai/tw-5", str(self.origin), str(other))
        (other / "c.py").write_text("c\n")
        _sh(other, "add", "-A")
        _sh(other, "commit", "-m", "fremder Commit")
        real_fetch = self.mod._fetch
        # Fremder Push nach dem Fetch: Erst --force-with-lease verhindert das Überschreiben
        def fetch_then_concurrent_push(repo_path):
            result = real_fetch(repo_path)
            _sh(other, "push", "origin", "HEAD:refs/heads/ai/tw-5")
            return result
        with mock.patch.object(self.mod, "_fetch", side_effect=fetch_then_concurrent_push):
            res = self._post("/worktree/squash", expected_head=old_head)
        self.assertFalse(res["success"])
        self.assertIn("force-with-lease", res["message"])
        self.assertEqual(_git_out(self.origin, "rev-parse", "refs/heads/ai/tw-5"), _git_out(other, "rev-parse", "HEAD"))

    def test_squash_never_touches_main_or_foreign_branches(self):
        self._pushed_history_case()
        main_before = _git_out(self.origin, "rev-parse", "main")
        for branch in ("main", "ai/tw-6", "release/1"):
            with self.subTest(branch=branch):
                res = self._post("/worktree/squash", branch=branch)
                self.assertFalse(res["success"])
        self.assertEqual(_git_out(self.origin, "rev-parse", "main"), main_before)

    def test_squash_refuses_dirty_worktree_and_finding_in_current_state(self):
        self._pushed_history_case()
        (self.wt / "wip.py").write_text("x\n")
        res = self._post("/worktree/squash")
        self.assertFalse(res["success"])
        self.assertIn("ungesicherte Änderungen", res["message"])
        (self.wt / "wip.py").unlink()
        self._commit("again.py", f"TOKEN = '{MARKER}'\n", "leak im aktuellen Stand")
        head = _git_out(self.wt, "rev-parse", "HEAD")
        res = self._post("/worktree/squash")
        self.assertFalse(res["success"])
        self.assertEqual(res["secret_scan"]["state"], "current")
        self._assert_no_marker(res)
        self.assertEqual(_git_out(self.wt, "rev-parse", "HEAD"), head)

    def test_squash_fast_forwards_when_remote_branch_is_ahead_and_keeps_manual_commit(self):
        self._pushed_history_case()
        other = self.root / "other_ff"
        _sh(self.root, "clone", "-b", "ai/tw-5", str(self.origin), str(other))
        (other / "manual_fix.py").write_text("ok = True\n", encoding="utf-8")
        _sh(other, "add", "-A")
        _sh(other, "commit", "-m", "manueller Fix auf Forgejo")
        _sh(other, "push", "origin", "HEAD:refs/heads/ai/tw-5")
        remote_head = _git_out(other, "rev-parse", "HEAD")
        # Auch bei eingeschränktem Fetch-Refspec holt squash den aktuellen Remote-Stand
        _sh(self.repo, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")

        res = self._post("/worktree/squash", expected_head=remote_head, commit_message="feat(TW-5): Squash")
        self.assertTrue(res["success"], res)
        self.assertTrue(res["pushed"])
        self.assertTrue((self.wt / "manual_fix.py").exists())
        self.assertEqual(_git_out(self.origin, "rev-parse", "refs/heads/ai/tw-5"), res["head_sha"])
        self.assertEqual(_git_out(self.wt, "rev-parse", "HEAD"), res["head_sha"])

    def test_squash_halts_as_diverged_with_file_and_commit_when_branches_diverged(self):
        self._pushed_history_case()
        other = self.root / "other_div"
        _sh(self.root, "clone", "-b", "ai/tw-5", str(self.origin), str(other))
        (other / "hand_fix.py").write_text("x = 1\n", encoding="utf-8")
        _sh(other, "add", "-A")
        _sh(other, "commit", "-m", "Commit nur auf Forgejo")
        _sh(other, "push", "origin", "HEAD:refs/heads/ai/tw-5")
        remote_head = _git_out(other, "rev-parse", "HEAD")
        self._commit("local_only.py", "y = 2\n", "lokaler Commit")

        res = self._post("/worktree/squash")
        self.assertFalse(res["success"])
        self.assertFalse(res["pushed"])
        self.assertTrue(res["branch_diverged"])
        self.assertEqual([c["sha"] for c in res["remote_only_commits"]], [remote_head])
        self.assertIn("hand_fix.py", res["remote_only_files"])
        self.assertIn(remote_head[:12], res["message"])
        self.assertIn("hand_fix.py", res["message"])
        self.assertEqual(_git_out(self.origin, "rev-parse", "refs/heads/ai/tw-5"), remote_head)
