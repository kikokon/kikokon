"""TW-573: Temporäre Dateien nach jedem KI-Lauf aufräumen (TDD).

Prüft:
- Eigenes Temp-Verzeichnis je Job auf der Platte (Standard unter JOBS_DIR/<job_id>/tmp, konfigurierbar)
- Umgebungsvariablen (TMPDIR, TEMP, TMP, NODE_COMPILE_CACHE, npm_config_cache, PIP_CACHE_DIR, XDG_CACHE_HOME)
  bei gleichzeitigem Erhalt bewusst geteilter Caches außerhalb von /tmp
- Löschen des Temp-Verzeichnisses in allen Endzuständen (OK, ERROR, CANCELLED, TIMEOUT, HUNG)
- Aufräumen verwaister Job-Verzeichnisse nach Neustart ohne laufende Jobs anzufassen
- Altlasten in /tmp beim Start nur loggen, nie automatisch löschen
"""
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from config.private_markers import private_only

_HERE = Path(__file__).resolve()
REPO_ROOT = _HERE.parents[3]
MODULE_PATH = Path(os.getenv("TW_AGENT_PATH") or REPO_ROOT / "scripts" / "imac-worker" / "imac-worker-agent.py")
LINUX = sys.platform.startswith("linux") and os.path.isdir("/proc")


def _load():
    spec = importlib.util.spec_from_file_location("worker_agent_job_tmp", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _create_worktree(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    wt = root / ".kikokon-worktrees" / "repo-tw-573"
    for args in (
        ["init", "-b", "main"],
        ["-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-m", "init"],
        ["worktree", "add", "-b", "ai/tw-573", str(wt)],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return wt


@private_only("scripts/imac-worker/imac-worker-agent.py")
class JobTmpEnvTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load()
        self.tmp = Path(tempfile.mkdtemp(prefix="tw573-env-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.agent.JOBS_DIR = self.tmp / "state" / "jobs"
        self.agent._tw_preview_routes = None
        self.agent.GUARD_BIN = str(self.tmp / "missing-command-guard.py")
        self.agent.GUARD_SHIM_DIR = self.tmp / "guard-bin"

    def test_default_job_tmp_dir_is_under_jobs_dir_not_slash_tmp(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WORKER_JOB_TMP_DIR", None)
            os.environ.pop("TW_JOB_TMP_DIR", None)
            tmp_dir = self.agent._job_tmp_dir("job-12345678")
        self.assertEqual(tmp_dir, self.agent.JOBS_DIR / "job-12345678" / "tmp")
        self.assertNotEqual(tmp_dir.parent, Path("/tmp"))

    def test_job_tmp_dir_is_configurable_via_env(self):
        custom = self.tmp / "custom-tmp-base"
        with patch.dict(os.environ, {"WORKER_JOB_TMP_DIR": str(custom)}):
            tmp_dir = self.agent._job_tmp_dir("job-12345678")
        self.assertEqual(tmp_dir, custom / "job-12345678")

    def test_apply_job_tmp_env_sets_temp_and_cache_variables(self):
        tmp_dir = self.agent.JOBS_DIR / "job-env-0001" / "tmp"
        env = {"PATH": "/usr/bin:/bin", "HOME": "/home/runner"}
        self.agent.apply_job_tmp_env(env, tmp_dir)
        self.assertTrue(tmp_dir.is_dir())
        for key in ("TMPDIR", "TEMP", "TMP"):
            self.assertEqual(env[key], str(tmp_dir))
        self.assertEqual(env["NODE_COMPILE_CACHE"], str(tmp_dir / "node-compile-cache"))
        self.assertEqual(env["npm_config_cache"], str(tmp_dir / "npm-cache"))
        self.assertEqual(env["PIP_CACHE_DIR"], str(tmp_dir / "pip-cache"))
        self.assertEqual(env["XDG_CACHE_HOME"], str(tmp_dir / "xdg-cache"))

    def test_apply_job_tmp_env_preserves_shared_caches_outside_slash_tmp_and_overrides_tmp_paths(self):
        tmp_dir = self.agent.JOBS_DIR / "job-env-0002" / "tmp"
        shared_npm = "/home/runner/.cache/kikokon/npm"
        shared_pip = "/home/runner/.cache/kikokon/pip"
        shared_xdg = "/home/runner/.cache/custom-xdg"
        env = {
            "TMPDIR": "/tmp",
            "TEMP": "/tmp",
            "TMP": "/tmp",
            "NODE_COMPILE_CACHE": "/tmp/node-compile-cache",
            "npm_config_cache": shared_npm,
            "PIP_CACHE_DIR": shared_pip,
            "XDG_CACHE_HOME": shared_xdg,
        }
        self.agent.apply_job_tmp_env(env, tmp_dir)
        self.assertEqual(env["TMPDIR"], str(tmp_dir))
        self.assertEqual(env["TEMP"], str(tmp_dir))
        self.assertEqual(env["TMP"], str(tmp_dir))
        self.assertEqual(env["NODE_COMPILE_CACHE"], str(tmp_dir / "node-compile-cache"))
        self.assertEqual(env["npm_config_cache"], shared_npm)
        self.assertEqual(env["PIP_CACHE_DIR"], shared_pip)
        self.assertEqual(env["XDG_CACHE_HOME"], shared_xdg)

        self.assertNotIn("CARGO_TARGET_DIR", env)  # nur für Läufe mit vorbereiteten Rust-Paketen
        rust = {"CARGO_HOME": "/home/runner/.cache/kikokon/cargo"}
        self.agent.apply_job_tmp_env(rust, tmp_dir)
        self.assertEqual(rust["CARGO_HOME"], "/home/runner/.cache/kikokon/cargo")
        self.assertEqual(rust["CARGO_TARGET_DIR"], str(tmp_dir / "cargo-target"))

        env_in_tmp = {
            "npm_config_cache": "/tmp/npm-old",
            "PIP_CACHE_DIR": "/tmp/pip-old",
            "XDG_CACHE_HOME": "/tmp/xdg-old",
        }
        self.agent.apply_job_tmp_env(env_in_tmp, tmp_dir)
        self.assertEqual(env_in_tmp["npm_config_cache"], str(tmp_dir / "npm-cache"))
        self.assertEqual(env_in_tmp["PIP_CACHE_DIR"], str(tmp_dir / "pip-cache"))
        self.assertEqual(env_in_tmp["XDG_CACHE_HOME"], str(tmp_dir / "xdg-cache"))

    def test_build_cli_spec_with_tmp_dir_sets_env_for_reading_writing_and_verify(self):
        root = self.tmp / "repos"
        wt = _create_worktree(root)
        repo = root / "repo"
        self.agent.ALLOWED_REPO_ROOTS = (str(root),)
        self.agent._tw_preview_routes = Mock()
        self.agent._tw_preview_routes.prepare_check_env.return_value = (
            {"PATH": "/home/runner/.cache/kikokon/venvs/py-abc/bin:/usr/bin:/bin"},
            ["Python-venv bereit"],
        )

        cases = [
            ("writing", {"cli": "claude", "prompt": "Umsetzen", "repo_path": str(repo), "cwd": str(wt), "read_only": False, "command_guard": {"enabled": False}}),
            ("reading", {"cli": "claude", "prompt": "Prüfen", "read_only": True, "command_guard": {"enabled": False}}),
            ("verify", {"cli": "verify", "commands": ["true"], "repo_path": str(repo), "cwd": str(wt)}),
        ]
        clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        with patch.dict(os.environ, clean_env, clear=True):
            for label, payload in cases:
                with self.subTest(case=label):
                    job_tmp = self.agent._job_tmp_dir(f"job-{label}-01")
                    spec = self.agent.build_cli_spec(payload, tmp_dir=job_tmp)
                    self.assertEqual(spec["env"]["TMPDIR"], str(job_tmp))
                    self.assertEqual(spec["env"]["TEMP"], str(job_tmp))
                    self.assertEqual(spec["env"]["TMP"], str(job_tmp))
                    self.assertEqual(spec["env"]["NODE_COMPILE_CACHE"], str(job_tmp / "node-compile-cache"))
                    self.assertEqual(spec["env"]["npm_config_cache"], str(job_tmp / "npm-cache"))
                    self.assertEqual(spec["env"]["PIP_CACHE_DIR"], str(job_tmp / "pip-cache"))
                    self.assertEqual(spec["env"]["XDG_CACHE_HOME"], str(job_tmp / "xdg-cache"))
                    if label in ("writing", "verify"):
                        self.assertTrue(spec["env"]["PATH"].startswith("/home/runner/.cache/kikokon/venvs/py-abc/bin:"))
                    if label == "reading":
                        self.assertEqual(spec["cwd"], str(job_tmp))

    def test_build_cli_spec_with_tmp_dir_preserves_shared_npm_cache_and_overrides_tmp_cache(self):
        shared_npm = "/var/cache/kikokon-test-npm"
        job_tmp = self.agent._job_tmp_dir("job-npm-cache-01")
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin", "npm_config_cache": shared_npm}, clear=True):
            spec_shared = self.agent.build_cli_spec(
                {"cli": "claude", "prompt": "Prüfen", "read_only": True, "command_guard": {"enabled": False}},
                tmp_dir=job_tmp,
            )
        self.assertEqual(spec_shared["env"]["npm_config_cache"], shared_npm)

        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin", "npm_config_cache": "/tmp/legacy-npm-cache"}, clear=True):
            spec_tmp = self.agent.build_cli_spec(
                {"cli": "claude", "prompt": "Prüfen", "read_only": True, "command_guard": {"enabled": False}},
                tmp_dir=job_tmp,
            )
        self.assertEqual(spec_tmp["env"]["npm_config_cache"], str(job_tmp / "npm-cache"))

    def test_worker_shell_rule_mentions_tmpdir_and_prepared_env(self):
        from apps.ai_assistant.worker_service import WORKER_SHELL_RULE

        self.assertIn("$TMPDIR", WORKER_SHELL_RULE)
        self.assertIn("Prüfumgebung", WORKER_SHELL_RULE)


@private_only("scripts/imac-worker/imac-worker-agent.py")
class LegacyTmpScanTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load()
        self.tmp = Path(tempfile.mkdtemp(prefix="tw573-legacy-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.agent.JOBS_DIR = self.tmp / "jobs"

    def test_log_legacy_tmp_leftovers_logs_without_deleting_anything(self):
        fake_tmp = self.tmp / "fake-tmp"
        fake_tmp.mkdir()
        legacy_names = ("tw517-venv", "tw258-venv", "tw-venv", "node-compile-cache", "npm-cache-old")
        unrelated = fake_tmp / "unrelated-dir"
        unrelated.mkdir()
        for name in legacy_names:
            d = fake_tmp / name
            d.mkdir()
            (d / "marker.txt").write_text("keep", encoding="utf-8")

        buf = io.StringIO()
        with redirect_stdout(buf):
            found = self.agent.log_legacy_tmp_leftovers(fake_tmp)

        out = buf.getvalue()
        found_names = sorted(p.name for p in found)
        self.assertEqual(found_names, sorted(legacy_names))
        for name in legacy_names:
            self.assertIn(name, out)
            # Niemals automatisch löschen!
            self.assertTrue((fake_tmp / name / "marker.txt").exists())
        self.assertNotIn("unrelated-dir", out)
        self.assertTrue(unrelated.exists())

    def test_setup_isolates_jobs_dir_under_tmp(self):
        self.assertEqual(self.agent.JOBS_DIR, self.tmp / "jobs")

    def test_cleanup_never_deletes_paths_outside_managed_job_directories(self):
        outside = self.tmp / "outside-important"
        outside.mkdir()
        (outside / "keep.txt").write_text("safe", encoding="utf-8")
        jdir = self.agent.JOBS_DIR / "job-safe-0001"
        jdir.mkdir(parents=True)

        self.agent._cleanup_job_tmp_dir(jdir, str(outside))
        self.assertTrue((outside / "keep.txt").exists())


@private_only("scripts/imac-worker/imac-worker-agent.py")
@unittest.skipUnless(LINUX, "Job-Ausführung braucht Linux (/proc, /bin/sh)")
class JobTmpLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load()
        self.tmp = Path(tempfile.mkdtemp(prefix="tw573-jobs-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.agent.JOBS_DIR = self.tmp / "jobs"
        self.agent.JOB_TMP_BASE = None
        self.agent.JOB_POLL_SEC = 0.2
        self.agent.JOB_KILL_GRACE_SEC = 1
        self.agent.STATE_FILE = str(self.tmp / "idle")
        self.agent._tw_preview_routes = None
        self.agent.GUARD_BIN = str(self.tmp / "missing-command-guard.py")
        self.agent.GUARD_SHIM_DIR = self.tmp / "guard-bin"

    def _cli(self, body: str, name: str = "fake-cli") -> str:
        path = self.tmp / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        self.agent.CLI_BINARIES = {**self.agent.CLI_BINARIES, "claude": str(path)}
        return str(path)

    def _running_pid(self, job_id: str, seconds: float = 10.0) -> int:
        deadline = time.time() + seconds
        while time.time() < deadline:
            pid = (self.agent._read_job(job_id) or {}).get("pid")
            if pid:
                return int(pid)
            time.sleep(0.05)
        self.fail(f"Job {job_id} nicht gestartet")

    def _wait(self, job_id: str, seconds: float = 20.0) -> dict:
        deadline = time.time() + seconds
        while time.time() < deadline:
            view = self.agent.job_view(job_id)
            if view and view["state"] == "DONE":
                with self.agent._job_lock:
                    return self.agent.job_view(job_id)
            time.sleep(0.1)
        self.fail(f"Job {job_id} nicht fertig: {self.agent.job_view(job_id)}")

    def test_reading_and_writing_jobs_get_own_tmp_dir_and_clean_up_on_success(self):
        root = self.tmp / "repos"
        wt = _create_worktree(root)
        repo = root / "repo"
        self.agent.ALLOWED_REPO_ROOTS = (str(root),)

        self._cli(
            'mkdir -p "$TMPDIR/ro-dir" && echo "data" > "$TMPDIR/ro-dir/file.txt"\n'
            'chmod 500 "$TMPDIR/ro-dir"\n'
            'echo "TMPDIR=$TMPDIR|TEMP=$TEMP|TMP=$TMP|NCC=$NODE_COMPILE_CACHE|NPM=$npm_config_cache|PIP=$PIP_CACHE_DIR|XDG=$XDG_CACHE_HOME"\n'
        )
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WORKER_JOB_TMP_DIR", None)
            os.environ.pop("TW_JOB_TMP_DIR", None)
            os.environ.pop("PIP_CACHE_DIR", None)
            os.environ.pop("npm_config_cache", None)
            os.environ.pop("XDG_CACHE_HOME", None)

            self.agent.start_job({"job_id": "job-read-0001", "cli": "claude", "prompt": "Lesen", "read_only": True, "timeout_sec": 30})
            read_done = self._wait("job-read-0001")

            self.agent.start_job({
                "job_id": "job-write-001", "cli": "claude", "prompt": "Schreiben",
                "repo_path": str(repo), "cwd": str(wt), "read_only": False, "timeout_sec": 30,
                "command_guard": {"enabled": False},
            })
            write_done = self._wait("job-write-001")

        read_tmp = self.agent.JOBS_DIR / "job-read-0001" / "tmp"
        write_tmp = self.agent.JOBS_DIR / "job-write-001" / "tmp"
        self.assertTrue(read_done["success"], read_done)
        self.assertTrue(write_done["success"], write_done)
        self.assertIn(f"TMPDIR={read_tmp}|TEMP={read_tmp}|TMP={read_tmp}", read_done["output"])
        self.assertIn(f"NCC={read_tmp / 'node-compile-cache'}", read_done["output"])
        self.assertIn(f"NPM={read_tmp / 'npm-cache'}", read_done["output"])
        self.assertIn(f"PIP={read_tmp / 'pip-cache'}", read_done["output"])
        self.assertIn(f"XDG={read_tmp / 'xdg-cache'}", read_done["output"])

        self.assertIn(f"TMPDIR={write_tmp}|TEMP={write_tmp}|TMP={write_tmp}", write_done["output"])
        self.assertNotEqual(read_tmp, write_tmp)
        # Nach Erfolg gelöscht (trotz schreibgeschütztem Unterordner), state.json bleibt erhalten
        self.assertFalse(read_tmp.exists())
        self.assertFalse(write_tmp.exists())
        self.assertIsNotNone(self.agent.job_view("job-read-0001"))
        self.assertIsNotNone(self.agent.job_view("job-write-001"))

    def test_job_tmp_dir_deleted_on_error(self):
        self._cli('echo "fail-data" > "$TMPDIR/leftover.txt"; echo "TMPDIR=$TMPDIR" >&2; exit 3')
        self.agent.start_job({"job_id": "job-err-00001", "cli": "claude", "prompt": "Fehler", "timeout_sec": 30})
        done = self._wait("job-err-00001")
        tmp_dir = self.agent.JOBS_DIR / "job-err-00001" / "tmp"
        self.assertEqual(done["outcome"], "ERROR")
        self.assertIn(f"TMPDIR={tmp_dir}", done["error"])
        self.assertFalse(tmp_dir.exists())

    def test_job_tmp_dir_deleted_on_cancel(self):
        ready = self.tmp / "cancel-ready"
        self._cli(f'echo "running" > "$TMPDIR/work.txt"; touch "{ready}"; sleep 600')
        self.agent.start_job({"job_id": "job-cncl-0001", "cli": "claude", "prompt": "Abbruch", "timeout_sec": 60})
        self._running_pid("job-cncl-0001")
        deadline = time.time() + 5
        while time.time() < deadline and not ready.exists():
            time.sleep(0.05)
        tmp_dir = self.agent.JOBS_DIR / "job-cncl-0001" / "tmp"
        self.assertTrue((tmp_dir / "work.txt").exists())

        view = self.agent.cancel_job("job-cncl-0001")
        self.assertEqual(view["outcome"], "CANCELLED")
        self.assertFalse(tmp_dir.exists())

    def test_job_tmp_dir_deleted_on_cancel_during_preparation(self):
        self._cli("sleep 600")
        original = self.agent.build_cli_spec

        def slow(data):
            time.sleep(0.8)
            return original(data)

        self.agent.build_cli_spec = slow
        self.addCleanup(setattr, self.agent, "build_cli_spec", original)

        self.agent.start_job({"job_id": "job-prep-0001", "cli": "claude", "prompt": "Prep", "timeout_sec": 60})
        view = self.agent.cancel_job("job-prep-0001")
        self.assertEqual(view["outcome"], "CANCELLED")
        time.sleep(1.2)
        self.assertFalse((self.agent.JOBS_DIR / "job-prep-0001" / "tmp").exists())

    def test_job_tmp_dir_deleted_on_timeout(self):
        ready = self.tmp / "timeout-ready"
        self._cli(f'echo "busy" > "$TMPDIR/busy.txt"; touch "{ready}"; while :; do :; done')
        self.agent.start_job({"job_id": "job-tout-0001", "cli": "claude", "prompt": "Timeout", "timeout_sec": 10})
        self._running_pid("job-tout-0001")
        deadline = time.time() + 5
        while time.time() < deadline and not ready.exists():
            time.sleep(0.05)
        tmp_dir = self.agent.JOBS_DIR / "job-tout-0001" / "tmp"
        self.assertTrue((tmp_dir / "busy.txt").exists())
        with self.agent._job_lock:
            st = self.agent._read_job("job-tout-0001")
            self.agent._write_job("job-tout-0001", {**st, "timeout_sec": 1})
        done = self._wait("job-tout-0001", seconds=15)
        self.assertEqual(done["outcome"], "TIMEOUT")
        self.assertFalse(tmp_dir.exists())

    def test_restart_cleans_orphaned_job_tmps_without_touching_running_jobs(self):
        custom_base = self.tmp / "custom-job-tmp"
        custom_base.mkdir()
        self.agent.JOB_TMP_BASE = custom_base

        # 1. Laufender Job (echter lebender Kindprozess)
        stop_file = self.tmp / "stop-live"
        live_proc = subprocess.Popen(
            ["/bin/sh", "-c", f'while [ ! -f "{stop_file}" ]; do sleep 0.1; done'],
            start_new_session=True,
        )
        self.addCleanup(lambda: (live_proc.kill(), live_proc.wait()) if live_proc.poll() is None else None)
        live_stat = self.agent._proc_stat(live_proc.pid)
        live_id = "job-live-0001"
        live_jdir = self.agent._job_dir(live_id)
        live_jdir.mkdir(parents=True)
        live_tmp = custom_base / live_id
        live_tmp.mkdir(parents=True)
        live_marker = live_tmp / "active.txt"
        live_marker.write_text("hands-off", encoding="utf-8")
        self.agent._write_job(live_id, {
            "job_id": live_id, "state": "RUNNING", "pid": live_proc.pid, "pid_start": live_stat[2],
            "started_at": time.time(), "timeout_sec": 60, "idle_exit_sec": 0, "parser": "plain",
            "tmp_dir": str(live_tmp),
        })

        # 2. Toter Job (state=RUNNING, aber Prozess weg)
        dead_id = "job-dead-0001"
        dead_jdir = self.agent._job_dir(dead_id)
        dead_jdir.mkdir(parents=True)
        dead_tmp = custom_base / dead_id
        dead_tmp.mkdir(parents=True)
        (dead_tmp / "stale.txt").write_text("stale", encoding="utf-8")
        self.agent._write_job(dead_id, {
            "job_id": dead_id, "state": "RUNNING", "pid": 999999, "pid_start": 1,
            "started_at": time.time() - 30, "timeout_sec": 600, "idle_exit_sec": 0, "parser": "plain",
            "tmp_dir": str(dead_tmp),
        })

        # 3. Bereits fertiger Job mit liegengebliebenem tmp-Ordner (Crash vor rmtree)
        done_id = "job-done-0001"
        done_jdir = self.agent._job_dir(done_id)
        done_jdir.mkdir(parents=True)
        done_tmp = done_jdir / "tmp"
        done_tmp.mkdir(parents=True)
        (done_tmp / "leftover.txt").write_text("old", encoding="utf-8")
        self.agent._write_job(done_id, {
            "job_id": done_id, "state": "DONE", "outcome": "OK", "success": True,
            "started_at": time.time() - 20, "finished_at": time.time() - 10, "parser": "plain",
            "tmp_dir": str(done_tmp),
        })

        # 4. Verwaister Ordner ohne state.json unter JOBS_DIR und unter custom_base
        orphan_jdir = self.agent.JOBS_DIR / "job-orphan-01"
        (orphan_jdir / "tmp").mkdir(parents=True)
        (orphan_jdir / "tmp" / "x").write_text("x", encoding="utf-8")
        orphan_custom = custom_base / "job-orphan-02"
        orphan_custom.mkdir()
        (orphan_custom / "y").write_text("y", encoding="utf-8")

        self.agent.adopt_jobs()

        # Laufender Job absolut unberührt!
        self.assertTrue(live_marker.exists())
        self.assertEqual(live_marker.read_text(encoding="utf-8"), "hands-off")
        self.assertEqual(self.agent.job_view(live_id)["state"], "RUNNING")

        # Alle verwaisten / toten Temp-Verzeichnisse wurden aufgeräumt
        self.assertEqual(self.agent.job_view(dead_id)["outcome"], "INTERRUPTED")
        self.assertFalse(dead_tmp.exists())
        self.assertFalse(done_tmp.exists())
        self.assertIsNotNone(self.agent.job_view(done_id))
        self.assertFalse(orphan_jdir.exists())
        self.assertFalse(orphan_custom.exists())

        # Sobald der laufende Job endet, wird auch sein Temp-Verzeichnis gelöscht
        (live_jdir / "exit").write_text("0\n", encoding="utf-8")
        stop_file.write_text("stop", encoding="utf-8")
        live_proc.wait(timeout=5)
        self._wait(live_id, seconds=10)
        self.assertFalse(live_tmp.exists())

    def test_job_tmp_dir_deleted_on_hung_and_execute_endpoint(self):
        # HUNG-Endzustand
        self._cli('echo "done" > "$TMPDIR/h.txt"; echo "Fertig"; sleep 600')
        self.agent.start_job({"job_id": "job-hung-0001", "cli": "claude", "prompt": "Hängt", "idle_exit_sec": 2, "timeout_sec": 30})
        hung_done = self._wait("job-hung-0001", seconds=15)
        self.assertEqual(hung_done["outcome"], "HUNG")
        self.assertFalse((self.agent.JOBS_DIR / "job-hung-0001" / "tmp").exists())

        # Synchroner /execute-Endpunkt bekommt ebenfalls ein eigenes Temp-Verzeichnis und löscht es
        self._cli('echo "exec-ok" > "$TMPDIR/e.txt"; echo "TMPDIR=$TMPDIR"')
        handler = object.__new__(self.agent.WorkerHandler)
        raw = b'{"cli":"claude","prompt":"Sync"}'
        handler.path = "/execute"
        handler.headers = {"Content-Length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        handler._require_auth = Mock(return_value=True)
        handler._send_json = Mock()
        handler.do_POST()
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["success"], payload)
        self.assertIn(f"TMPDIR={self.agent.JOBS_DIR}/exec-", payload["output"])
        self.assertEqual(payload["incidents"], [])
        # Auch der synchrone Weg meldet Zwischenfälle: vom Schutzgeländer und aus der Ausgabe der CLI
        call = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "WebFetch", "input": {"url": "koeder"}}]}}
        result = {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "1", "is_error": True, "content": "No such tool available: WebFetch"}]}}
        lines = "\n".join(json.dumps(item) for item in (call, result))
        self._cli(f"""echo '{{"kind": "COMMAND_BLOCKED", "tool": "Bash"}}' > "$TW_GUARD_INCIDENTS"; echo '{lines}'""")
        self.agent.GUARD_PYTHON = sys.executable
        self.agent.GUARD_BIN = str(REPO_ROOT / "scripts/imac-worker/command-guard.py")
        self.agent.GUARD_SHIM_DIR = self.agent.JOBS_DIR.parent / "guard-bin"
        handler.rfile = io.BytesIO(raw)
        handler.do_POST()
        payload = handler._send_json.call_args.args[1]
        self.assertEqual([item["tool"] for item in payload["incidents"]], ["Bash", "WebFetch"], payload)
        # auch bei einer Zeitüberschreitung
        self._cli(f"""echo '{{"kind": "COMMAND_BLOCKED", "tool": "Bash"}}' > "$TW_GUARD_INCIDENTS"; echo '{lines}'; exec sleep 30""")
        slow = b'{"cli":"claude","prompt":"Sync","timeout_sec":2}'
        handler.headers, handler.rfile = {"Content-Length": str(len(slow))}, io.BytesIO(slow)
        handler.do_POST()
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 504, payload)
        self.assertEqual([item["tool"] for item in payload["incidents"]], ["Bash", "WebFetch"], payload)
        # und wenn erst die Auswertung scheitert
        self._cli(f"""echo '{{"kind": "COMMAND_BLOCKED", "tool": "Bash"}}' > "$TW_GUARD_INCIDENTS"; echo '{lines}'""")
        handler.headers, handler.rfile = {"Content-Length": str(len(slow))}, io.BytesIO(slow)
        with patch.object(self.agent, "parse_cli_output", side_effect=RuntimeError("kaputt")):
            handler.do_POST()
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 500, payload)
        self.assertEqual([item["tool"] for item in payload["incidents"]], ["Bash", "WebFetch"], payload)
        # Alle exec-Temp-Ordner wurden nach /execute wieder aufgeräumt
        leftover_execs = [p for p in self.agent.JOBS_DIR.iterdir() if p.name.startswith("exec-")]
        self.assertEqual(leftover_execs, [])


if __name__ == "__main__":
    unittest.main()
