import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from django.test import SimpleTestCase

from config.private_markers import private_only
from .tests_worker_agent_jobs import _load as load_agent
from .tests_worker_preview_routes import _FakeHandler, _load as load_routes


@private_only("scripts/imac-worker/imac-worker-agent.py")
class WorkerCleanupMergedTests(SimpleTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        self.routes = load_routes()
        self.routes.ALLOWED_REPO_ROOTS = (root,)
        self.agent = load_agent()
        self.agent.ALLOWED_REPO_ROOTS = (str(root),)
        self.agent.JOBS_DIR = root / "jobs"
        self.enterContext(patch.dict(os.environ, WORKER_TOKEN=token_urlsafe()))
        self.enterContext(patch.object(self.agent, "reset_idle_minutes"))
        self.enterContext(patch.object(self.agent, "_run_job"))
        self.tree = self.routes.worktree_path(self.repo, "tw-1")
        self.git("init", "-q")
        (self.repo / "tracked").write_text("initial")
        self.git("add", "tracked")
        self.commit(self.repo)
        self.head = self.git("rev-parse", "HEAD")
        self.git("worktree", "add", "-b", "ai/tw-1", str(self.tree))
        self.body = {"repo_path": str(self.repo), "slug": "tw-1", "branch": "ai/tw-1", "merge_head": self.head}

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.repo, text=True).strip()

    def commit(self, cwd):
        self.git("-c", "user.name=test", "-c", "user.email=test@example.org",
                 "commit", "-q", "--allow-empty", "-m", "test", cwd=cwd)

    def post(self, path="/worktree/cleanup-merged"):
        handler = _FakeHandler(path, self.body)
        handler.headers["Authorization"] = "Bearer " + os.environ["WORKER_TOKEN"]
        handler.worktree_job_guard = self.agent.WorkerHandler.worktree_job_guard
        self.assertTrue(self.routes.handle_post(handler))
        self.assertEqual(handler.status, 200)
        return handler.json()

    def assert_preserved(self):
        self.assertIs(self.post()["success"], False)
        self.assertTrue(self.tree.is_dir())
        self.assertEqual(self.git("rev-parse", "ai/tw-1"), self.git("rev-parse", "HEAD", cwd=self.tree))

    def assert_removed(self):
        self.assertEqual(self.post(), {"success": True})
        self.assertFalse(self.tree.exists())
        self.assertEqual(self.git("branch", "--list", "ai/tw-1"), "")

    def test_equal(self):
        self.assert_removed()

    def test_behind(self):
        self.commit(self.repo)
        self.body["merge_head"] = self.git("rev-parse", "HEAD")
        self.assertEqual(self.post("/worktree/status")["remote_relation"], "behind")
        self.assert_removed()

    def test_modified(self):
        (self.tree / "tracked").write_text("changed")
        self.assert_preserved()

    def test_untracked(self):
        (self.tree / "new").write_text("new")
        self.assert_preserved()

    def test_local_commit(self):
        self.commit(self.tree)
        self.assert_preserved()

    def test_invalid_head(self):
        for value in ("HEAD", self.head[:12], "0" * 40, None):
            with self.subTest(value=value):
                self.body["merge_head"] = value
                self.assert_preserved()

    def test_missing_tree(self):
        self.git("worktree", "remove", str(self.tree))
        self.assertIs(self.post()["success"], False)
        self.assertEqual(self.git("rev-parse", "ai/tw-1"), self.head)

    def test_running_job(self):
        (self.agent.JOBS_DIR / "job-test").mkdir(parents=True)
        self.agent._write_job("job-test", {
            "job_id": "job-test", "state": "RUNNING", "cwd": str(self.tree),
            "started_at": 0, "timeout_sec": 60,
        })
        self.assert_preserved()

    def test_unreadable_job_directory_preserves_worktree(self):
        self.agent.JOBS_DIR.write_text("invalid")
        self.assert_preserved()

    def test_different_worktree_job_does_not_block_cleanup(self):
        (self.agent.JOBS_DIR / "job-test").mkdir(parents=True)
        self.agent._write_job("job-test", {
            "job_id": "job-test", "state": "RUNNING", "cwd": str(self.repo),
            "started_at": 0, "timeout_sec": 60,
        })
        self.assert_removed()

    def test_no_job_guard_preserves_worktree(self):
        status, result = self.routes.dispatch("/worktree/cleanup-merged", self.body)
        self.assertEqual(status, 200)
        self.assertIs(result["success"], False)
        self.assertTrue(self.tree.is_dir())

    def test_job_reserved_before_process_start(self):
        with patch.object(self.agent.threading, "Thread"):
            self.agent.start_job({"repo_path": str(self.repo), "cwd": str(self.tree), "prompt": "Test"})
        self.assert_preserved()

    def test_job_cannot_start_during_removal(self):
        removing, resume, starting = Event(), Event(), Event()
        git = self.routes._git

        def pause_remove(cwd, args, **kwargs):
            if args[:2] == ["worktree", "remove"]:
                removing.set()
                resume.wait(5)
            return git(cwd, args, **kwargs)

        def start_job():
            starting.set()
            return self.agent.start_job({"repo_path": str(self.repo), "cwd": str(self.tree), "prompt": "Test"})

        with patch.object(self.routes, "_git", side_effect=pause_remove), ThreadPoolExecutor(2) as pool:
            cleanup = pool.submit(self.post)
            try:
                self.assertTrue(removing.wait(5))
                job = pool.submit(start_job)
                self.assertTrue(starting.wait(5))
                self.assertFalse(job.done())
            finally:
                resume.set()
            self.assertEqual(cleanup.result(), {"success": True})
            with self.assertRaises(ValueError):
                job.result()
            self.agent._run_job.assert_not_called()

    def test_cleanup_rechecks_untracked_files_after_status(self):
        self.assertEqual(self.post("/worktree/status")["remote_relation"], "equal")
        (self.tree / "new").write_text("new")
        self.assert_preserved()

    def test_changed_branch_survives_removal(self):
        self.commit(self.repo)
        newer = self.git("rev-parse", "HEAD")
        git = self.routes._git

        def move_branch(cwd, args, **kwargs):
            if args[:2] == ["update-ref", "-d"]:
                self.git("update-ref", "refs/heads/ai/tw-1", newer)
            return git(cwd, args, **kwargs)

        with patch.object(self.routes, "_git", side_effect=move_branch):
            self.assertIs(self.post()["success"], False)
        self.assertEqual(self.git("rev-parse", "ai/tw-1"), newer)

    def test_wrong_branch_is_rejected(self):
        self.body["branch"] = "main"
        self.assert_preserved()

    def test_different_checked_out_branch_is_preserved(self):
        self.git("switch", "-c", "other", cwd=self.tree)
        self.assert_preserved()

    def test_failed_status_preserves_worktree(self):
        git = self.routes._git

        def fail_status(cwd, args, **kwargs):
            if "status" in args:
                return 1, "", "Fehler"
            return git(cwd, args, **kwargs)

        with patch.object(self.routes, "_git", side_effect=fail_status):
            self.assert_preserved()
