"""TW-386: Headless-Läufe des Worker-Agenten hinterlassen keine offenen Sitzungen.

Nur unittest, damit die Tests auch direkt auf dem Worker laufen:
    python3 -m unittest tests_worker_agent_sessions
"""
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from config.private_markers import private_only

_HERE = Path(__file__).resolve()
AGENT_DIR = _HERE.parents[3] / "scripts" / "imac-worker"
CONV_ID = "0a1b2c3d-1111-4222-8333-444455556666"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@private_only("scripts/imac-worker/imac-worker-agent.py")
class HeadlessCliSpecTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load("imac_worker_agent_sessions", AGENT_DIR / "imac-worker-agent.py")
        self.agent._tw_preview_routes = None
        # Websperre von agy und gemini: tests_worker_command_guard
        self.agent.ensure_agy_guard_hook = self.agent.gemini_read_only_args = lambda *_: []

    def test_claude_runs_without_session_persistence(self):
        spec = self.agent.build_cli_spec({"cli": "claude", "prompt": "Hallo"})
        self.assertIn("--no-session-persistence", spec["cmd"])
        self.assertEqual(spec["cmd"][-2:], ["-p", "Hallo"])

    def test_codex_no_daemon_is_a_global_flag_before_exec(self):
        cmd = self.agent.build_cli_spec({"cli": "codex", "prompt": "Prüfe"})["cmd"]
        self.assertEqual(cmd[1:7], ["--no-daemon", "--ask-for-approval", "never", "exec", "--json", "--ephemeral"])

    def test_agy_uses_json_output_and_marks_the_run_for_auto_archive(self):
        spec = self.agent.build_cli_spec({"cli": "antigravity", "prompt": "Hallo", "model": "gemini-4-neon-high"})
        cmd = spec["cmd"]
        self.assertEqual(spec["parser"], "agy_json")
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "json")
        self.assertEqual(cmd[-2:], ["-p", "Hallo"])
        self.assertEqual(spec["env"]["TW_AGY_AUTO_ARCHIVE"], "1")

    def test_other_clis_do_not_get_the_auto_archive_marker(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TW_AGY_AUTO_ARCHIVE", None)
            for cli in ("claude", "codex", "gemini"):
                spec = self.agent.build_cli_spec({"cli": cli, "prompt": "Hallo"})
                self.assertNotIn("TW_AGY_AUTO_ARCHIVE", spec["env"], cli)


@private_only("scripts/imac-worker/imac-worker-agent.py")
class AgyJsonParserTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load("imac_worker_agent_agyjson", AGENT_DIR / "imac-worker-agent.py")

    def test_response_is_taken_from_the_envelope(self):
        out = json.dumps({"conversation_id": CONV_ID, "status": "SUCCESS", "response": " Fertig. ", "usage": {}})
        self.assertEqual(self.agent.parse_cli_output("agy_json", out, "warn"), "Fertig.")
        self.assertFalse(self.agent.agy_failed(out))

    def test_envelope_after_log_lines_is_found(self):
        out = "Starte …\n" + json.dumps({"conversation_id": CONV_ID, "status": "SUCCESS", "response": "Ok"})
        self.assertEqual(self.agent.parse_cli_output("agy_json", out, ""), "Ok")

    def test_failed_status_is_an_error(self):
        out = json.dumps({"conversation_id": CONV_ID, "status": "ERROR", "response": "", "error": "Kontingent"})
        self.assertTrue(self.agent.agy_failed(out))
        self.assertEqual(self.agent.parse_cli_output("agy_json", out, "", failed=True), "Kontingent")

    def test_non_json_output_falls_back_to_raw_text(self):
        self.assertEqual(self.agent.parse_cli_output("agy_json", " Rohtext \n", "err"), "Rohtext")
        self.assertEqual(self.agent.parse_cli_output("agy_json", "", "abgebrochen"), "abgebrochen")
        self.assertFalse(self.agent.agy_failed("Rohtext"))


@private_only("scripts/imac-worker/imac-worker-agent.py")
class SessionArchiveTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load("imac_worker_agent_archive", AGENT_DIR / "imac-worker-agent.py")
        self.tmp = Path(tempfile.mkdtemp(prefix="tw-agent-sessions-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.agent.AGY_ANNOTATIONS_DIR = self.tmp / "annotations"
        self.agent.CODEX_STATE_DB = self.tmp / "state_5.sqlite"

    def _annotation(self) -> str:
        return (self.agent.AGY_ANNOTATIONS_DIR / f"{CONV_ID}.pbtxt").read_text(encoding="utf-8")

    def test_archive_creates_annotation(self):
        self.assertTrue(self.agent.archive_agy_conversation(CONV_ID, now=1797687380.5))
        self.assertEqual(
            self._annotation(), "archived:true  archival_status_timestamp:{seconds:1797687380  nanos:500000000}"
        )

    def test_archive_keeps_existing_fields_and_is_idempotent(self):
        self.agent.AGY_ANNOTATIONS_DIR.mkdir()
        path = self.agent.AGY_ANNOTATIONS_DIR / f"{CONV_ID}.pbtxt"
        path.write_text('title:"Mein Titel"  archived:false  last_user_view_time:{seconds:1  nanos:2}', encoding="utf-8")
        self.assertTrue(self.agent.archive_agy_conversation(CONV_ID, now=10))
        first = self._annotation()
        self.assertTrue(first.startswith("archived:true  archival_status_timestamp:{seconds:10  nanos:0}"))
        self.assertIn('title:"Mein Titel"', first)
        self.assertIn("last_user_view_time:{seconds:1  nanos:2}", first)
        self.assertNotIn("archived:false", first)
        self.assertTrue(self.agent.archive_agy_conversation(CONV_ID, now=99))
        self.assertEqual(self._annotation(), first)

    def test_invalid_conversation_id_is_ignored(self):
        for bad in ("", "../../etc/passwd", "abc"):
            self.assertFalse(self.agent.archive_agy_conversation(bad))
        self.assertFalse(self.agent.AGY_ANNOTATIONS_DIR.exists())

    def test_cleanup_archives_agy_conversation_from_output(self):
        out = json.dumps({"conversation_id": CONV_ID, "status": "SUCCESS", "response": "Ok"})
        self.agent.cleanup_headless_session("agy_json", out)
        self.assertIn("archived:true", self._annotation())

    def test_cleanup_never_raises(self):
        with mock.patch.object(self.agent, "archive_agy_conversation", side_effect=RuntimeError("kaputt")):
            self.agent.cleanup_headless_session(
                "agy_json", json.dumps({"conversation_id": CONV_ID, "response": "x"})
            )

    def _codex_db(self, archived: int) -> None:
        conn = sqlite3.connect(self.agent.CODEX_STATE_DB)
        conn.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, source TEXT, archived INTEGER, updated_at INTEGER)")
        conn.execute("INSERT INTO threads VALUES (?, 'exec', ?, 0)", ("thr-1", archived))
        conn.commit()
        conn.close()

    def test_codex_thread_id_from_thread_started(self):
        out = "\n".join(["kein json", json.dumps({"type": "thread.started", "thread_id": "thr-1"})])
        self.assertEqual(self.agent.codex_thread_id(out), "thr-1")
        self.assertEqual(self.agent.codex_thread_id(""), "")

    def test_codex_archive_runs_only_for_persisted_unarchived_thread(self):
        out = json.dumps({"type": "thread.started", "thread_id": "thr-1"})
        with mock.patch.object(self.agent.subprocess, "run") as run:
            self.agent.cleanup_headless_session("codex", out)  # keine Datenbank: --ephemeral hat gewirkt
            run.assert_not_called()
            self._codex_db(archived=0)
            run.return_value = mock.Mock(returncode=0)
            self.agent.cleanup_headless_session("codex", out)
            self.assertEqual(run.call_args[0][0][1:], ["archive", "thr-1"])

    def test_codex_archived_thread_is_left_alone(self):
        self._codex_db(archived=1)
        with mock.patch.object(self.agent.subprocess, "run") as run:
            self.assertFalse(self.agent.archive_codex_thread("thr-1"))
            run.assert_not_called()

    def test_finished_agy_job_archives_its_conversation(self):
        self.agent.JOBS_DIR = self.tmp / "jobs"
        jdir = self.agent.JOBS_DIR / "job-agy-0001"
        jdir.mkdir(parents=True)
        out = json.dumps({"conversation_id": CONV_ID, "status": "SUCCESS", "response": "Erledigt"})
        (jdir / "out").write_text(out, encoding="utf-8")
        self.agent._write_job("job-agy-0001", {
            "job_id": "job-agy-0001", "state": "RUNNING", "parser": "agy_json", "cli": "agy", "started_at": 0, "timeout_sec": 60,
        })
        started = []
        with mock.patch.object(self.agent, "reset_idle_minutes"), \
                mock.patch.object(self.agent.threading, "Thread") as thread:
            thread.side_effect = lambda target, args, **kw: mock.Mock(start=lambda: started.append(target(*args)))
            state = self.agent._finish_job("job-agy-0001", "OK", 0)
        self.assertTrue(state["success"])
        self.assertEqual(state["output"], "Erledigt")
        self.assertEqual(len(started), 1)
        self.assertIn("archived:true", self._annotation())

    def test_failed_agy_envelope_marks_job_as_error(self):
        self.agent.JOBS_DIR = self.tmp / "jobs"
        jdir = self.agent.JOBS_DIR / "job-agy-0002"
        jdir.mkdir(parents=True)
        (jdir / "out").write_text(json.dumps({"conversation_id": CONV_ID, "status": "ERROR", "error": "x"}))
        self.agent._write_job("job-agy-0002", {
            "job_id": "job-agy-0002", "state": "RUNNING", "parser": "agy_json",
            "started_at": 0, "timeout_sec": 60,
        })
        with mock.patch.object(self.agent, "reset_idle_minutes"), mock.patch.object(self.agent.threading, "Thread"):
            state = self.agent._finish_job("job-agy-0002", "OK", 0)
        self.assertEqual(state["outcome"], "ERROR")
        self.assertFalse(state["success"])


@private_only("scripts/imac-worker/agy-auto-archive-hook.py")
class AgyStopHookTests(unittest.TestCase):
    def setUp(self):
        self.hook = _load("tw_agy_auto_archive_hook", AGENT_DIR / "agy-auto-archive-hook.py")

    def _run(self, payload: dict, env: dict):
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(self.hook.urllib.request, "urlopen") as urlopen, \
                mock.patch.object(self.hook.sys, "stdin", io.StringIO(json.dumps(payload))), \
                mock.patch.object(self.hook.sys, "stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(self.hook.main(), 0)
        self.assertEqual(json.loads(stdout.getvalue()), {})
        return urlopen

    def test_interactive_session_is_not_archived(self):
        env = {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1", "ANTIGRAVITY_CSRF_TOKEN": "t"}
        self._run({"conversationId": CONV_ID, "fullyIdle": True}, env).assert_not_called()

    def test_busy_conversation_is_not_archived(self):
        env = {"TW_AGY_AUTO_ARCHIVE": "1", "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1", "ANTIGRAVITY_CSRF_TOKEN": "t"}
        self._run({"conversationId": CONV_ID, "fullyIdle": False}, env).assert_not_called()

    def test_headless_run_archives_the_root_conversation(self):
        env = {"TW_AGY_AUTO_ARCHIVE": "1", "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1", "ANTIGRAVITY_CSRF_TOKEN": "t"}
        urlopen = self._run({"conversationId": "child", "rootConversationId": CONV_ID, "fullyIdle": True}, env)
        req = urlopen.call_args[0][0]
        self.assertTrue(req.full_url.endswith("/product.v1.ConversationService/UpdateConversation"))
        self.assertEqual(json.loads(req.data), {"conversationId": CONV_ID, "annotations": {"archived": True}})
        self.assertEqual(req.get_header("X-antigravity-csrf-token"), "t")

    def test_hook_fails_open(self):
        env = {"TW_AGY_AUTO_ARCHIVE": "1", "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1", "ANTIGRAVITY_CSRF_TOKEN": "t"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(self.hook.urllib.request, "urlopen", side_effect=OSError("weg")), \
                mock.patch.object(self.hook.sys, "stdin", io.StringIO(json.dumps({"conversationId": CONV_ID, "fullyIdle": True}))), \
                mock.patch.object(self.hook.sys, "stdout", new_callable=io.StringIO) as stdout, \
                mock.patch.object(self.hook.sys, "stderr", new_callable=io.StringIO):
            self.assertEqual(self.hook.main(), 0)
        self.assertEqual(stdout.getvalue().strip(), "{}")


@private_only("scripts/imac-worker/cleanup-cli-sessions.py")
class CleanupScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tw-cleanup-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        with mock.patch.dict(os.environ, {"TW_CLEANUP_HOME": str(self.tmp)}):
            self.cleanup = _load("tw_cleanup_cli_sessions", AGENT_DIR / "cleanup-cli-sessions.py")
        self.projects = self.tmp / ".claude/projects/-home-runner-repos-x"
        self.projects.mkdir(parents=True)

    def _session(self, name: str, *entries) -> Path:
        path = self.projects / f"{name}.jsonl"
        path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
        os.utime(path, (1, 1))
        return path

    def test_only_old_headless_claude_sessions_are_moved(self):
        headless = self._session("aaa", {"type": "user", "entrypoint": "sdk-cli", "permissionMode": "bypassPermissions"})
        (self.projects / "aaa").mkdir()
        remote = self._session("bbb", {"type": "user", "entrypoint": "sdk-cli", "permissionMode": "auto",
                                       "origin": {"kind": "human"}})
        running = self._session("ccc", {"entrypoint": "sdk-cli", "permissionMode": "bypassPermissions"})
        fresh = self.projects / "ddd.jsonl"
        fresh.write_text(json.dumps({"entrypoint": "sdk-cli", "permissionMode": "bypassPermissions"}), encoding="utf-8")
        with mock.patch.object(self.cleanup, "running_processes", return_value=(["claude --resume ccc"], set())):
            self.assertEqual(self.cleanup.main(["--only", "claude"]), 0)  # Probelauf ändert nichts
            self.assertTrue(headless.exists())
            self.cleanup.main(["--only", "claude", "--apply"])
        self.assertFalse(headless.exists())
        self.assertFalse((self.projects / "aaa").exists())
        moved = list((self.tmp / ".claude/kikokon-headless-archive").glob("*/-home-runner-repos-x/aaa.jsonl"))
        self.assertEqual(len(moved), 1)
        for kept in (remote, running, fresh):
            self.assertTrue(kept.exists(), kept)

    def test_idle_agy_conversations_are_archived_active_ones_kept(self):
        conv_dir = self.tmp / ".gemini/antigravity-cli/conversations"
        conv_dir.mkdir(parents=True)
        idle, active = CONV_ID, "9f8e7d6c-1111-4222-8333-444455556666"
        for cid in (idle, active):
            (conv_dir / f"{cid}.db").write_text("x")
            os.utime(conv_dir / f"{cid}.db", (1, 1))
        with mock.patch.object(self.cleanup, "running_processes", return_value=([f"agy-bin -r {active}"], set())):
            self.cleanup.main(["--only", "agy", "--apply"])
            self.cleanup.main(["--only", "agy", "--apply"])  # idempotent
        ann = self.tmp / ".gemini/antigravity-cli/annotations"
        self.assertIn("archived:true", (ann / f"{idle}.pbtxt").read_text())
        self.assertFalse((ann / f"{active}.pbtxt").exists())


if __name__ == "__main__":
    unittest.main()
