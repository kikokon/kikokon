"""TW-173: Der Worker-Agent aktualisiert seine Routen selbst, angestoßen von der CI."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock, skipUnless

from django.test import SimpleTestCase

from apps.ai_assistant.tests_worker_preview_routes import _load
from config.private_markers import private_only

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "imac-worker-self-update.sh"


@private_only("scripts/imac_worker_preview_routes.py")
class SelfUpdateRouteTests(SimpleTestCase):
    def test_main_build_does_not_update_worker(self):
        workflow = (REPO_ROOT / ".forgejo/workflows/ci-cd.yml").read_text()
        self.assertNotIn("/worker/self-update", workflow)


    def setUp(self):
        self.mod = _load()

    def test_rejects_anything_but_a_full_commit(self):
        for body in ({}, {"commit": "main"}, {"commit": "abc"}, {"commit": "x" * 40}, {"commit": "a" * 40 + "; rm -rf /"}):
            with self.subTest(body=body), mock.patch.object(self.mod.subprocess, "Popen") as popen:
                status, data = self.mod.dispatch("/worker/self-update", body)
                self.assertEqual(status, 400)
                popen.assert_not_called()

    def test_starts_the_script_detached_and_returns_at_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "scripts" / "imac-worker-self-update.sh"
            script.parent.mkdir()
            script.write_text("#!/bin/bash\n")
            with mock.patch.dict(os.environ, {"TW_WORKER_REPO": tmp}), \
                 mock.patch.object(self.mod, "SELF_UPDATE_LOG", Path(tmp) / "log" / "self-update.log"), \
                 mock.patch.object(self.mod.subprocess, "Popen") as popen:
                status, data = self.mod.dispatch("/worker/self-update", {"commit": "A" * 40})
        self.assertEqual((status, data["started"]), (202, True))
        args, kwargs = popen.call_args
        self.assertEqual(args[0], ["bash", str(script), "a" * 40])
        self.assertTrue(kwargs["start_new_session"], "muss den Neustart des Agenten überleben")

    def test_says_so_when_the_script_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TW_WORKER_REPO": tmp}):
            status, data = self.mod.dispatch("/worker/self-update", {"commit": "a" * 40})
        self.assertEqual(status, 200)
        self.assertFalse(data["success"])


@private_only("scripts/imac-worker-self-update.sh")
@skipUnless(shutil.which("bash") and shutil.which("git"), "braucht bash und git")
class SelfUpdateScriptTests(SimpleTestCase):
    """Spielt das Skript gegen einen echten Git-Klon durch; die Installation ist ein Stellvertreter."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.origin = self.tmp / "origin.git"
        self.work = self.tmp / "work"
        self.clone = self.tmp / "worker"
        self.jobs = self.tmp / "jobs"
        self.marker = self.tmp / "installed"
        git = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
        self.git = git
        git("init", "--bare", "-b", "main", str(self.origin))
        git("clone", str(self.origin), str(self.work))
        for name, value in (("user.email", "t@t"), ("user.name", "t")):
            git("config", name, value, cwd=self.work)
        (self.work / "scripts").mkdir()
        shutil.copy(SCRIPT, self.work / "scripts" / "imac-worker-self-update.sh")
        (self.work / "scripts" / "install-worker-preview-routes.sh").write_text(f'#!/bin/bash\nprintf "%s" "$1" > "{self.marker}"\n')
        self._commit("routes v1")
        git("clone", str(self.origin), str(self.clone))

    def _commit(self, routes: str, *, use_real_routes=False) -> str:
        if not use_real_routes:
            (self.work / "scripts" / "imac_worker_preview_routes.py").write_text(routes)
        (self.work / "scripts" / "imac-preview-stage.sh").write_text("stage v1")
        self.git("add", "-A", cwd=self.work)
        self.git("commit", "-m", routes, cwd=self.work)
        self.git("push", "origin", "HEAD:main", cwd=self.work)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.work, capture_output=True, text=True).stdout.strip()

    def _run(self, commit: str, **overrides):
        env = {**os.environ, "TW_WORKER_REPO": str(self.clone), "TW_JOBS_DIR": str(self.jobs)}
        env.update(overrides)
        return subprocess.run(["bash", str(SCRIPT), commit], env=env, capture_output=True, text=True, timeout=60)

    def test_self_update_prepares_backend_venv_for_first_job(self):
        scripts = self.work / "scripts"
        for name in ("imac_worker_preview_routes.py", "imac_worker_destinations.py", "imac_worker_text.py"):
            shutil.copy(REPO_ROOT / "scripts" / name, scripts)
        backend = self.work / "backend"
        backend.mkdir()
        (backend / "requirements.lock").write_text("# Offline-Test ohne externe Wheels\n")
        (backend / "requirements.txt").write_text("ungültige Anforderung\n")
        commit = self._commit("backend venv", use_real_routes=True)
        cache = self.tmp / "cache"
        res = self._run(commit, TW_CHECK_ENV_CACHE=str(cache), TW_PYTHON_BIN=sys.executable,
                        PIP_NO_INDEX="1", PIP_CACHE_DIR=str(self.tmp / "pip"))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("Python-venv neu angelegt", res.stdout, res.stdout + res.stderr)
        routes = _load()
        with mock.patch.object(routes, "CHECK_ENV_CACHE", cache), \
             mock.patch.object(routes, "_python_executable", return_value=sys.executable), \
             mock.patch.object(routes, "_run") as run:
            env, notes = routes.prepare_check_env(self.clone)
        run.assert_not_called()
        self.assertIn("Python-venv bereit", notes[0])
        bin_dir = Path(env["PATH"].split(os.pathsep)[0])
        self.assertTrue((bin_dir / "python").is_file())
        self.assertTrue((bin_dir / "pip").is_file())

    def test_even_unchanged_commit_is_checked_by_privileged_installer(self):
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.work, capture_output=True, text=True).stdout.strip()
        res = self._run(head)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.marker.read_text(), head)

    def test_changed_routes_are_installed_from_exactly_that_commit(self):
        commit = self._commit("routes v2")
        res = self._run(commit)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.marker.read_text(), commit)
        self.assertEqual((self.clone / "scripts" / "imac_worker_preview_routes.py").read_text(), "routes v2")

    def test_waits_while_an_ai_job_is_running(self):
        commit = self._commit("routes v2")
        (self.jobs / "job1").mkdir(parents=True)
        (self.jobs / "job1" / "state.json").write_text(json.dumps({"state": "RUNNING", "pid": os.getpid()}))
        res = self._run(commit)
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertIn("verschoben", res.stdout)
        self.assertFalse(self.marker.exists())
        # Ein beendeter Lauf hält nicht auf
        (self.jobs / "job1" / "state.json").write_text(json.dumps({"state": "DONE", "pid": os.getpid()}))
        self.assertEqual(self._run(commit).returncode, 0)
        self.assertTrue(self.marker.exists())

    def test_requested_commit_is_forwarded_even_if_local_main_is_newer(self):
        commit = self._commit("routes v2")
        newer = self._commit("routes v3")
        self.assertEqual(self._run(newer).returncode, 0)
        self.assertEqual(self._run(commit).returncode, 0)
        self.assertEqual(self.marker.read_text(), commit)

    def test_only_commits_on_main_are_taken(self):
        res = self._run("f" * 40)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self._run("nicht-hex").returncode, 2)
