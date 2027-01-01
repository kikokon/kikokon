import json
import os
import shutil
from pathlib import Path
from unittest import mock, skipUnless

from django.test import SimpleTestCase

from . import tests_worker_preview_routes as routes
from .tests_worker_preview_routes import MODULE_PATH, _remote_heads, _sh, _sh_out
from .tests_worker_secret_scan import MARKER, STUB


CASES = MODULE_PATH.parents[1] / "worker" / "sync_cases.json"


def change(root, files):
    for name, value in files.items():
        path = root / name
        if value is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value.encode())


@skipUnless(MODULE_PATH.exists(), "scripts/ fehlen")
class WorkerSyncTests(SimpleTestCase):
    _post = routes.WorkerGitRoutesTests._post

    def setUp(self):
        routes.WorkerGitRoutesTests.setUp(self)
        self.addCleanup(self.tmp.cleanup)
        change(self.seed, {"file": "base", ".gitignore": "cache"})
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "basis")
        _sh(self.seed, "push", "origin", "HEAD:stable")
        self.wt = Path(self._post("/worktree/prepare", base_branch="stable")["worktree_path"])

    def sync(self):
        return self._post("/worktree/sync", base_branch="stable")

    def check_case(self, case):
        target = case["target"]
        local = case.get("open", {})
        change(self.seed, target)
        _sh(self.seed, "add", "-A")
        if "cache" in target:
            _sh(self.seed, "add", "-f", "cache")
        _sh(self.seed, "commit", "-m", "target")
        _sh(self.seed, "push", "origin", "HEAD:stable")
        change(self.wt, local)
        before = _sh_out(self.wt, "rev-parse", "HEAD")
        remote = _remote_heads(self.origin)
        if case["name"] == "index.lock":
            lock = self.wt / _sh_out(self.wt, "rev-parse", "--git-path", "index.lock")
            lock.touch()
        result = self.sync()
        self.assertEqual(_remote_heads(self.origin), remote)
        self.assertFalse((self.wt / _sh_out(self.wt, "rev-parse", "--git-path", "MERGE_HEAD")).exists())
        head = _sh_out(self.wt, "rev-parse", "HEAD")
        outcome = case["result"]
        self.assertIs(result["success"], outcome == "success", result)
        self.assertEqual(result.get("conflict", False), outcome == "conflict")
        if outcome != "error":
            self.assertEqual(result["head_sha"], head)
            self.assertEqual(result["has_changes"], head != _sh_out(self.origin, "rev-parse", "stable"))
            self.assertEqual(_sh_out(self.wt, "status", "--porcelain"), "")
        if outcome == "success":
            _sh(self.wt, "merge-base", "--is-ancestor", "origin/stable", "HEAD")
        else:
            self.assertEqual(_sh_out(self.wt, "rev-parse", "HEAD^" if local and case["name"] != "index.lock" else "HEAD"), before)
            target = {"file": "base"}
        for name, value in {**target, **local}.items():
            path = self.wt / name
            if value is None:
                self.assertFalse(path.exists())
            else:
                self.assertEqual(path.read_bytes(), value.encode())

    def test_hooks_disabled_and_fixed_identity(self):
        hook = self.repo / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        change(self.wt, {"local": "task"})
        self.assertTrue(self.sync()["success"])
        self.assertEqual(_sh_out(self.wt, "log", "-1", "--format=%an %ae"), "KIKokon kikokon@localhost")

    def test_capability_requires_write_tree(self):
        self.assertTrue(self.mod.supports_worktree_sync())
        with mock.patch.object(self.mod, "_git", return_value=(129, "", "usage: git merge-tree")):
            self.assertFalse(self.mod.supports_worktree_sync())

    def test_secret_blocks_commit(self):
        scripts = self.seed / "scripts"
        scripts.mkdir()
        for name in self.mod.SECRET_SCAN_SCRIPTS:
            shutil.copy(MODULE_PATH.parents[1] / name, scripts)
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "scan")
        _sh(self.seed, "push", "origin", "HEAD:stable")
        scanner = self.root / "scanner"
        scanner.write_text(STUB.replace("@@MARKER@@", MARKER))
        scanner.chmod(0o700)
        change(self.wt, {"local": MARKER})
        before = _sh_out(self.wt, "rev-parse", "HEAD")
        with mock.patch.dict(os.environ, {"TW_GITLEAKS_BIN": str(scanner)}):
            result = self.sync()
        self.assertFalse(result["success"])
        self.assertEqual(result["secret_scan"]["state"], "current")
        self.assertNotIn(MARKER, str(result))
        self.assertEqual(_sh_out(self.wt, "rev-parse", "HEAD"), before)

    def test_aborted_checkout_restores_saved_task(self):
        change(self.seed, {"file": "remote", "new": "remote"})
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "target")
        _sh(self.seed, "push", "origin", "HEAD:stable")
        change(self.wt, {"local": "saved"})
        before = _sh_out(self.wt, "rev-parse", "HEAD")
        remote = _remote_heads(self.origin)
        git = self.mod._git

        def interrupted(cwd, args, **kwargs):
            result = git(cwd, args, **kwargs)
            if args[0] == "merge":
                self.assertEqual(result[0], 0)
                return 124, "", "Abbruch"
            return result

        with mock.patch.object(self.mod, "_git", side_effect=interrupted):
            self.assertFalse(self.sync()["success"])
        self.assertEqual(_sh_out(self.wt, "rev-parse", "HEAD^"), before)
        self.assertEqual(_sh_out(self.wt, "status", "--porcelain"), "")
        self.assertEqual((self.wt / "file").read_text(), "base")
        self.assertEqual((self.wt / "local").read_text(), "saved")
        self.assertFalse((self.wt / "new").exists())
        self.assertFalse((self.wt / _sh_out(self.wt, "rev-parse", "--git-path", "MERGE_HEAD")).exists())
        self.assertEqual(_remote_heads(self.origin), remote)


if CASES.exists():
    for case in json.loads(CASES.read_text()):
        setattr(WorkerSyncTests, "test_" + case["name"].replace("-", "_").replace(".", "_"),
                lambda self, case=case: self.check_case(case))
