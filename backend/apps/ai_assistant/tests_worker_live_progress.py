"""TW-527: Live-Ereignisse aus CLI-Strömen, Prozess-Erkennung im Worktree und Runlog-Fortschritt."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from django.test import TestCase

from config.private_markers import private_only
from apps.ai_assistant import router as ai_router
from apps.ai_assistant.models import AgentExecutionRun
from apps.ai_assistant.run_outcome import extract_test_evidence

_HERE = Path(__file__).resolve()
MODULE_PATH = Path(os.getenv("TW_AGENT_PATH") or _HERE.parents[3] / "scripts" / "imac-worker" / "imac-worker-agent.py")
LINUX = sys.platform.startswith("linux") and os.path.isdir("/proc")


def _load():
    spec = importlib.util.spec_from_file_location("worker_agent_live_progress", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _secret(prefix: str, tail: str) -> str:
    """Baut Test-Geheimnisse erst zur Laufzeit zusammen (keine Klartext-Zugangsdaten im Repo)."""
    return "".join([prefix, "_", tail])


@private_only("scripts/imac-worker/imac-worker-agent.py")
class StreamJsonParserTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load()
        self.agent._tw_preview_routes = None
        # Websperre von agy und gemini: tests_worker_command_guard
        self.agent.ensure_agy_guard_hook = self.agent.gemini_read_only_args = lambda *_: []

    def test_claude_spec_uses_stream_json_verbose_and_keeps_guard(self):
        spec = self.agent.build_cli_spec({"cli": "claude", "prompt": "Hallo"})
        cmd = spec["cmd"]
        idx = cmd.index("--output-format")
        self.assertEqual(cmd[idx + 1], "stream-json")
        self.assertIn("--verbose", cmd)
        self.assertIn("--no-session-persistence", cmd)
        self.assertEqual(cmd[-2:], ["-p", "Hallo"])
        self.assertEqual(spec["parser"], "claude_json")

    def test_gemini_spec_uses_stream_json(self):
        spec = self.agent.build_cli_spec({"cli": "gemini", "prompt": "Hallo"})
        cmd = spec["cmd"]
        idx = cmd.index("--output-format")
        self.assertEqual(cmd[idx + 1], "stream-json")
        self.assertEqual(spec["parser"], "gemini_stream")

    def test_claude_stream_json_tool_calls_produce_condensed_steps(self):
        wt = "/home/runner/repos/.threadweaver-worktrees/kikokon-tw-527"
        lines = [
            json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}),
            json.dumps({
                "type": "assistant",
                "message": {"content": [
                    {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": f"{wt}/backend/apps/ai_assistant/router.py"}},
                ]},
            }),
            json.dumps({
                "type": "assistant",
                "message": {"content": [
                    {"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": f"{wt}/backend/apps/ai_assistant/worker_service.py"}},
                    {"type": "tool_use", "id": "t3", "name": "Read", "input": {"file_path": f"{wt}/backend/apps/ai_assistant/router.py"}},
                ]},
            }),
            json.dumps({
                "type": "assistant",
                "message": {"content": [
                    {"type": "tool_use", "id": "t4", "name": "Edit", "input": {"file_path": f"{wt}/backend/apps/ai_assistant/router.py"}},
                ]},
            }),
            json.dumps({
                "type": "assistant",
                "message": {"content": [
                    {"type": "tool_use", "id": "t5", "name": "Bash", "input": {"command": "git status --short"}},
                ]},
            }),
            json.dumps({
                "type": "assistant",
                "message": {"content": [
                    {"type": "tool_use", "id": "t6", "name": "Bash", "input": {"command": "cd backend && python manage.py test"}},
                ]},
            }),
        ]
        tracker = self.agent.ActivityStreamTracker(worktree=wt)
        for idx, line in enumerate(lines):
            tracker.feed_line(line, now=100.0 + idx)
        texts = [ev["text"] for ev in tracker.events]
        self.assertEqual(texts, [
            "liest backend/apps/ai_assistant/router.py, backend/apps/ai_assistant/worker_service.py",
            "bearbeitet backend/apps/ai_assistant/router.py",
            "führt aus: git status --short",
            "Tests: cd backend && python manage.py test",
        ])

    def test_many_consecutive_reads_are_condensed_with_count(self):
        tracker = self.agent.ActivityStreamTracker(worktree="/wt")
        for idx, name in enumerate(("a.py", "b.py", "c.py", "d.py")):
            line = json.dumps({
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "id": f"r{idx}", "name": "Read", "input": {"file_path": f"/wt/{name}"}}]},
            })
            tracker.feed_line(line, now=10.0 + idx)
        self.assertEqual(len(tracker.events), 1)
        self.assertEqual(tracker.events[0]["text"], "liest 4 Dateien (a.py, b.py, …)")

    def test_codex_stream_events_deduplicate_started_and_completed(self):
        lines = [
            json.dumps({"type": "item.started", "item": {"id": "c1", "type": "command_execution", "command": "/bin/bash -lc 'pytest -q'"}}),
            json.dumps({"type": "item.completed", "item": {"id": "c1", "type": "command_execution", "command": "/bin/bash -lc 'pytest -q'", "exit_code": 0}}),
            json.dumps({"type": "item.completed", "item": {"id": "f1", "type": "file_change", "changes": [{"path": "frontend/src/App.tsx", "kind": "update"}]}}),
        ]
        tracker = self.agent.ActivityStreamTracker(worktree="/wt")
        for idx, line in enumerate(lines):
            tracker.feed_line(line, now=50.0 + idx)
        self.assertEqual([ev["text"] for ev in tracker.events], [
            "Tests: pytest -q",
            "bearbeitet frontend/src/App.tsx",
        ])

    def test_gemini_stream_events_and_output_parsing(self):
        lines = [
            json.dumps({"type": "init", "session_id": "g1", "model": "gemini-2.5-pro"}),
            json.dumps({"type": "tool_use", "tool_name": "read_file", "parameters": {"file_path": "/wt/app.py"}}),
            json.dumps({"type": "tool_use", "tool_name": "replace", "parameters": {"file_path": "/wt/app.py"}}),
            json.dumps({"type": "tool_use", "tool_name": "run_shell_command", "parameters": {"command": "npm run verify"}}),
            json.dumps({"type": "message", "role": "assistant", "content": "Fertig.\n", "delta": True}),
            json.dumps({"type": "message", "role": "assistant", "content": "TW_TESTS: 12 passed", "delta": True}),
            json.dumps({"type": "result", "status": "success"}),
        ]
        tracker = self.agent.ActivityStreamTracker(worktree="/wt")
        for idx, line in enumerate(lines):
            tracker.feed_line(line, now=20.0 + idx)
        self.assertEqual([ev["text"] for ev in tracker.events], [
            "liest app.py",
            "bearbeitet app.py",
            "Tests: npm run verify",
        ])
        stdout = "\n".join(lines)
        output = self.agent.parse_cli_output("gemini_stream", stdout, "")
        self.assertEqual(output, "Fertig.\nTW_TESTS: 12 passed")
        self.assertEqual(extract_test_evidence(output), "TW_TESTS: 12 passed")
        self.assertFalse(self.agent.gemini_failed(stdout))
        failed_out = json.dumps({"type": "result", "status": "error", "error": "Kontingent"})
        self.assertTrue(self.agent.gemini_failed(failed_out))
        self.assertEqual(self.agent.parse_cli_output("gemini_stream", failed_out, "", failed=True), "Kontingent")

    def test_secrets_in_commands_are_masked_and_long_commands_shortened(self):
        bearer = _secret("bear", "AbCdEf1234567890")
        env_tok = _secret("fgtok", "ZyXwVu9876543210")
        pw = _secret("pass", "SuperGeheim99")
        qtok = _secret("qtok", "SecretQuery88")
        cases = [
            (f"curl -H 'Authorization: Bearer {bearer}' https://api.example.test", bearer),
            (f"FORGEJO_API_TOKEN={env_tok} git fetch origin", env_tok),
            (f"git clone https://alice:{pw}@git.example.test/org/repo.git", pw),
            (f"curl 'https://host.example.test/hook?token={qtok}&x=1'", qtok),
            (f"cli --password {pw} status", pw),
        ]
        for cmd, secret in cases:
            with self.subTest(cmd=cmd[:30]):
                tracker = self.agent.ActivityStreamTracker(worktree="/wt")
                tracker.feed_line(json.dumps({
                    "type": "assistant",
                    "message": {"content": [{"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": cmd}}]},
                }), now=1.0)
                self.assertEqual(len(tracker.events), 1)
                text = tracker.events[0]["text"]
                self.assertNotIn(secret, text)
                self.assertIn("***", text)

        long_cmd = "echo " + ("x" * 200) + f" FORGEJO_API_TOKEN={env_tok}"
        tracker = self.agent.ActivityStreamTracker(worktree="/wt")
        tracker.feed_line(json.dumps({
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "id": "b2", "name": "Bash", "input": {"command": long_cmd}}]},
        }), now=2.0)
        short = tracker.events[0]["text"]
        self.assertNotIn(env_tok, short)
        self.assertLessEqual(len(short), 170)
        self.assertTrue(short.endswith("…"))

    def test_claude_stream_json_and_legacy_json_both_preserve_result_model_and_tw_tests(self):
        summary = "Änderung umgesetzt.\n\n## Zwischenfälle\nKeine\n\nTW_TESTS: Ran 12 tests in 3.4s OK"
        result_obj = {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": summary,
            "modelUsage": {"claude-opus-5-5": {"outputTokens": 750}},
        }
        # Regressionstest: bestehende Einzel-JSON-Ausgabe
        legacy_stdout = json.dumps(result_obj)
        self.assertEqual(self.agent.parse_cli_output("claude_json", legacy_stdout, ""), summary)
        self.assertEqual(self.agent.detect_model("claude_json", legacy_stdout), "claude-opus-5-5")
        self.assertEqual(extract_test_evidence(self.agent.parse_cli_output("claude_json", legacy_stdout, "")),
                         "TW_TESTS: Ran 12 tests in 3.4s OK")

        # Neuer NDJSON-Strom (--output-format stream-json --verbose)
        stream_stdout = "\n".join([
            json.dumps({"type": "system", "subtype": "init"}),
            json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "Read", "input": {"file_path": "a.py"}}]}}),
            json.dumps(result_obj),
        ])
        parsed = self.agent.parse_cli_output("claude_json", stream_stdout, "")
        self.assertEqual(parsed, summary)
        self.assertEqual(self.agent.detect_model("claude_json", stream_stdout), "claude-opus-5-5")
        self.assertEqual(extract_test_evidence(parsed), "TW_TESTS: Ran 12 tests in 3.4s OK")

        # Fehler im stream-json (is_error: True)
        err_stream = "\n".join([
            json.dumps({"type": "system", "subtype": "init"}),
            json.dumps({"type": "result", "is_error": True, "result": "Kontingent erschöpft"}),
        ])
        self.assertTrue(self.agent._parse_claude_json(err_stream)["is_error"])
        self.assertEqual(self.agent.parse_cli_output("claude_json", err_stream, "", failed=True), "Kontingent erschöpft")

        # Abgebrochener stream-json ohne result-Zeile rettet Assistant-Text
        interrupted_stream = "\n".join([
            json.dumps({"type": "system", "subtype": "init"}),
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Teilergebnis\nTW_TESTS: 3 passed"}]}}),
        ])
        self.assertEqual(self.agent.parse_cli_output("claude_json", interrupted_stream, ""), "Teilergebnis\nTW_TESTS: 3 passed")


def _create_worktree(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    wt = root / ".threadweaver-worktrees" / "repo-tw-527"
    for args in (
        ["init", "-b", "main"],
        ["-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-m", "init"],
        ["worktree", "add", "-b", "ai/tw-527", str(wt)],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return wt


@private_only("scripts/imac-worker/imac-worker-agent.py")
@unittest.skipUnless(LINUX, "Prozess-Erkennung braucht Linux (/proc)")
class WorktreeProcessDetectionTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load()
        self.tmp = Path(tempfile.mkdtemp(prefix="tw-live-proc-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.agent.JOBS_DIR = self.tmp / "jobs"
        self.agent.JOB_POLL_SEC = 0.2
        self.agent.JOB_KILL_GRACE_SEC = 1
        self.agent.STATE_FILE = str(self.tmp / "idle")
        self.agent._tw_preview_routes = None

    def _spawn(self, argv, cwd):
        proc = subprocess.Popen(argv, cwd=str(cwd), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(self._stop_proc, proc)
        return proc

    def _stop_proc(self, proc):
        try:
            os.killpg(proc.pid, 15)
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            try:
                os.killpg(proc.pid, 9)
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass

    def test_detects_running_child_in_worktree_and_masks_secrets(self):
        wt = self.tmp / "wt"
        sub = wt / "backend"
        sub.mkdir(parents=True)
        secret_pw = _secret("pw", "Geheim42")
        cli_proc = self._spawn(
            [
                sys.executable, "-c",
                "import subprocess, sys, time; "
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', "
                f"'manage.py', 'test', '--password', '{secret_pw}'], cwd={str(sub)!r}); "
                "time.sleep(30)",
            ],
            cwd=wt,
        )
        found = None
        deadline = time.time() + 5
        while time.time() < deadline:
            found = self.agent.detect_running_process(cli_proc.pid, str(wt))
            if found:
                break
            time.sleep(0.1)
        self.assertIsNotNone(found)
        self.assertIn("manage.py test", found["command"])
        self.assertNotIn(secret_pw, found["command"])
        self.assertIn("***", found["command"])
        self.assertIsInstance(found["elapsed_sec"], int)
        self.assertGreaterEqual(found["elapsed_sec"], 0)

    def test_ignores_child_outside_worktree_and_unrelated_processes(self):
        wt = self.tmp / "wt"
        outside = self.tmp / "other"
        wt.mkdir()
        outside.mkdir()
        # Kindprozess unter der CLI, aber cwd außerhalb des Worktrees
        cli_proc = self._spawn(
            [
                sys.executable, "-c",
                "import subprocess, sys, time; "
                f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'outside-marker'], cwd={str(outside)!r}); "
                "time.sleep(30)",
            ],
            cwd=wt,
        )
        # Fremder Prozess (nicht unter cli_proc), dessen cwd im Worktree liegt
        self._spawn([sys.executable, "-c", "import time; time.sleep(30)", "foreign-marker"], cwd=wt)
        time.sleep(0.4)
        self.assertIsNone(self.agent.detect_running_process(cli_proc.pid, str(wt)))

    def test_live_job_view_exposes_stream_events_and_running_worktree_process(self):
        wt = _create_worktree(self.tmp)
        self.agent.ALLOWED_REPO_ROOTS = (str(self.tmp),)
        fake_cli = self.tmp / "fake-claude"
        fake_cli.write_text(
            "#!/usr/bin/env python3\n"
            "import json, subprocess, sys, time\n"
            f"wt = {str(wt)!r}\n"
            "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'r1', 'name': 'Read', 'input': {'file_path': wt + '/backend/app.py'}}]}}), flush=True)\n"
            "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'b1', 'name': 'Bash', 'input': {'command': 'python manage.py test'}}]}}), flush=True)\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)', 'manage.py', 'test'], cwd=wt)\n"
            "child.wait()\n"
            "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'Fertig.\\nTW_TESTS: Ran 5 tests in 0.2s OK', 'modelUsage': {'claude-opus-5-5': {'outputTokens': 100}}}), flush=True)\n",
            encoding="utf-8",
        )
        fake_cli.chmod(0o755)
        self.agent.CLI_BINARIES = {**self.agent.CLI_BINARIES, "claude": str(fake_cli)}

        self.agent.start_job({
            "job_id": "job-live-0001", "cli": "claude", "prompt": "Aufgabe",
            "repo_path": str(self.tmp / "repo"), "cwd": str(wt), "read_only": False,
            "timeout_sec": 30, "command_guard": {"enabled": False},
        })

        saw_events = []
        saw_proc = None
        deadline = time.time() + 15
        final = None
        while time.time() < deadline:
            view = self.agent.job_view("job-live-0001")
            if view["state"] == "DONE":
                final = view
                break
            if view.get("events"):
                saw_events = view["events"]
            if view.get("running_process"):
                saw_proc = view["running_process"]
            time.sleep(0.15)

        self.assertIsNotNone(final)
        self.assertTrue(final["success"], final)
        self.assertEqual(final["output"], "Fertig.\nTW_TESTS: Ran 5 tests in 0.2s OK")
        self.assertEqual(extract_test_evidence(final["output"]), "TW_TESTS: Ran 5 tests in 0.2s OK")
        self.assertIn("claude-opus-5-5", final["model"])
        self.assertEqual([e["text"] for e in saw_events], ["liest backend/app.py", "Tests: python manage.py test"])
        self.assertIsNotNone(saw_proc)
        self.assertIn("manage.py test", saw_proc["command"])


class ProgressReporterLiveTests(TestCase):
    def _run(self):
        return AgentExecutionRun.objects.create(
            title="Live-Lauf", status="PENDING", phase="LAEUFT",
            model_name="claude-code-cli", skill_used="none", summary="", steps=[],
        )

    def test_live_events_condense_in_place_and_throttle_new_steps(self):
        run = self._run()
        clock = [100.0]
        with mock.patch.object(ai_router.time, "monotonic", side_effect=lambda: clock[0]):
            report = ai_router._progress_reporter(run.id)
            report({"elapsed_sec": 5, "events": [{"seq": 1, "kind": "read", "text": "liest router.py"}]})
            run.refresh_from_db()
            self.assertEqual(len(run.steps), 1)
            self.assertEqual(run.steps[0]["type"], "PROGRESS")
            self.assertEqual(run.steps[0]["title"], "liest router.py")

            # Gleiche seq wächst weiter -> aktualisiert denselben Schritt ohne Spam
            clock[0] = 101.0
            report({"elapsed_sec": 6, "events": [{"seq": 1, "kind": "read", "text": "liest router.py, worker_service.py"}]})
            run.refresh_from_db()
            self.assertEqual(len(run.steps), 1)
            self.assertEqual(run.steps[0]["title"], "liest router.py, worker_service.py")

            # Neue seq direkt danach (< LIVE_EVENT_STEP_SECONDS) wird gedrosselt
            clock[0] = 102.0
            report({
                "elapsed_sec": 7,
                "events": [
                    {"seq": 1, "kind": "read", "text": "liest router.py, worker_service.py"},
                    {"seq": 2, "kind": "edit", "text": "bearbeitet router.py"},
                ],
            })
            run.refresh_from_db()
            self.assertEqual(len(run.steps), 1)

            # Nach der Drosselzeit werden neue Ereignisse als ein verdichteter Schritt gespeichert
            clock[0] = 106.0
            report({
                "elapsed_sec": 11,
                "events": [
                    {"seq": 1, "kind": "read", "text": "liest router.py, worker_service.py"},
                    {"seq": 2, "kind": "edit", "text": "bearbeitet router.py"},
                    {"seq": 3, "kind": "test", "text": "Tests: python manage.py test"},
                ],
            })
            run.refresh_from_db()
            self.assertEqual(len(run.steps), 2)
            self.assertEqual(run.steps[1]["title"], "Tests: python manage.py test")
            self.assertIn("bearbeitet router.py", run.steps[1]["detail"])

    def test_periodic_zwischenstand_includes_running_process_and_hides_raw_json_and_secrets(self):
        run = self._run()
        secret_tok = _secret("tok", "GeheimWert123456")
        clock = [100.0]
        with mock.patch.object(ai_router.time, "monotonic", side_effect=lambda: clock[0]):
            report = ai_router._progress_reporter(run.id)
            clock[0] = 165.0
            report({
                "elapsed_sec": 300,
                "changed_files_count": 2,
                "idle_sec": 0,
                "running_process": {"command": f"manage.py test --token {secret_tok}", "elapsed_sec": 240},
                "current_activity": f"Tests: FORGEJO_API_TOKEN={secret_tok} manage.py test",
                "output_tail": json.dumps({"type": "assistant", "message": {"secret": secret_tok}}),
            })
        run.refresh_from_db()
        self.assertEqual(len(run.steps), 1)
        step = run.steps[0]
        self.assertEqual(step["type"], "PROGRESS")
        self.assertIn("läuft seit 5 Min.", step["title"])
        self.assertIn("2 Datei(en) geändert", step["title"])
        self.assertIn("`manage.py test --token ***` seit 4 Min.", step["title"])
        self.assertNotIn(secret_tok, step["title"])
        self.assertNotIn(secret_tok, step["detail"])
        self.assertNotIn('"type"', step["detail"])
        self.assertIn("Tests: FORGEJO_API_TOKEN=*** manage.py test", step["detail"])

    def test_cli_without_stream_events_reports_running_worktree_process_live(self):
        run = self._run()
        clock = [100.0]
        with mock.patch.object(ai_router.time, "monotonic", side_effect=lambda: clock[0]):
            report = ai_router._progress_reporter(run.id)
            report({
                "elapsed_sec": 12,
                "changed_files_count": 0,
                "events": [],
                "running_process": {"command": "python manage.py test", "elapsed_sec": 8},
            })
        run.refresh_from_db()
        self.assertEqual(len(run.steps), 1)
        self.assertEqual(run.steps[0]["title"], "Tests: python manage.py test")

    def test_legacy_worker_without_live_fields_still_reports_zwischenstand_masked(self):
        run = self._run()
        secret_pw = _secret("pw", "AltGeheim99")
        clock = [100.0]
        with mock.patch.object(ai_router.time, "monotonic", side_effect=lambda: clock[0]):
            report = ai_router._progress_reporter(run.id)
            clock[0] = 165.0
            report({
                "elapsed_sec": 120,
                "changed_files_count": 1,
                "output_tail": f"git fetch https://bob:{secret_pw}@git.example.test/r.git\n",
            })
        run.refresh_from_db()
        self.assertEqual(len(run.steps), 1)
        self.assertIn("Zwischenstand: läuft seit 2 Min., 1 Datei(en) geändert", run.steps[0]["title"])
        self.assertNotIn(secret_pw, run.steps[0]["detail"])
        self.assertIn("***", run.steps[0]["detail"])


