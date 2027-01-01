"""Tests für scripts/imac-worker/imac-worker-agent.py (HTTP-Agent auf dem Worker)."""
import importlib.util
import io
import tempfile
import json
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase
from config.private_markers import private_only

AGENT_DIR = Path(__file__).resolve().parents[3] / "scripts" / "imac-worker"
MODULE_PATH = AGENT_DIR / "imac-worker-agent.py"


def _load():
    spec = importlib.util.spec_from_file_location("worker_agent", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@private_only("scripts/imac-worker/imac-worker-agent.py")
class WorkerAgentStatusTests(SimpleTestCase):
    def setUp(self):
        self.agent = _load()

    def test_authenticated_wake_resets_watchdog_counter(self):
        handler = object.__new__(self.agent.WorkerHandler)
        handler.path = "/wake"
        handler.headers = {}
        handler.rfile = io.BytesIO()
        handler._require_auth = mock.Mock(return_value=True)
        handler._send_json = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            counter = Path(tmp) / "idle"
            counter.write_text("14")
            with mock.patch.object(self.agent, "STATE_FILE", counter), \
                    mock.patch.object(self.agent, "_tw_preview_routes", None):
                handler.do_POST()
            self.assertEqual(counter.read_text().strip(), "0")
            self.assertEqual(handler._send_json.call_args.args[0], 200)

    def test_status_reports_cached_versions_without_calling_a_cli(self):
        cache = self.agent.CliInfoCache()
        with mock.patch.object(self.agent, "read_cli_version", side_effect=lambda path: f"v-{Path(path).name}"), \
                mock.patch.object(self.agent, "check_claude_auth", return_value=(True, "claude.ai")), \
                mock.patch.object(self.agent, "check_gemini_auth", return_value=(False, "Nicht angemeldet")):
            cache.refresh_versions()
            cache.refresh_auth()
        with mock.patch.object(self.agent, "CLI_INFO", cache), \
                mock.patch.object(self.agent.subprocess, "run", side_effect=AssertionError("kein CLI-Aufruf in /status")):
            payload = self.agent.build_status_payload()
        self.assertEqual(payload["claude_version"], "v-claude")
        self.assertEqual(payload["codex_version"], "v-codex")
        self.assertEqual(payload["agy_version"], "v-agy")
        self.assertTrue(payload["claude_authenticated"])
        self.assertFalse(payload["gemini_authenticated"])
        self.assertEqual(payload["agent_version"], self.agent.AGENT_VERSION)
        self.assertIn("cli_versions", payload["capabilities"])
        self.assertEqual(payload["active_jobs"], 0)
        with mock.patch.object(self.agent, "_in_flight_jobs", {"a", "b"}):
            self.assertEqual(self.agent.build_status_payload()["active_jobs"], 2)

    def test_protocol_mismatch_is_rejected_before_body_validation(self):
        for path in ("/jobs", "/execute"):
            with self.subTest(path=path):
                handler = object.__new__(self.agent.WorkerHandler)
                handler.path = path
                raw = b'{"cwd":"/tmp/foreign"}'
                handler.headers = {"X-KIKokon-Worker-Protocol": "999", "Content-Length": str(len(raw))}
                handler.rfile = io.BytesIO(raw)
                self.agent._tw_preview_routes = None
                handler._require_auth = mock.Mock(return_value=True)
                handler._send_json = mock.Mock()
                handler.do_POST()
                status, payload = handler._send_json.call_args.args
                self.assertEqual(status, 409)
                self.assertIn("Worker und Backend haben unterschiedliche Stände", payload["error"])

    def test_old_protocol_header_is_ignored(self):
        """TW-505: Der frühere Header zählt nicht mehr; ohne neuen Header gilt Protokoll 1."""
        handler = object.__new__(self.agent.WorkerHandler)
        handler.path = "/jobs"
        raw = b'{"cwd":"/tmp/foreign"}'
        handler.headers = {"X-ThreadWeaver-Worker-Protocol": "999", "Content-Length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        self.agent._tw_preview_routes = None
        handler._require_auth = mock.Mock(return_value=True)
        handler._send_json = mock.Mock()
        handler.do_POST()
        status, _ = handler._send_json.call_args.args
        self.assertNotEqual(status, 409)

    def test_status_includes_protocol_version(self):
        self.assertEqual(self.agent.build_status_payload()["protocol_version"], "1")

    def test_status_reports_installed_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "worker-commit"
            marker.write_text("a" * 40 + "\n")
            with mock.patch.object(self.agent, "WORKER_COMMIT_FILE", marker):
                self.assertEqual(self.agent.build_status_payload()["agent_commit"], "a" * 40)
                marker.unlink()
                self.assertEqual(self.agent.build_status_payload()["agent_commit"], "")

    def test_status_before_first_refresh_has_empty_versions(self):
        with mock.patch.object(self.agent, "CLI_INFO", self.agent.CliInfoCache()):
            payload = self.agent.build_status_payload()
        self.assertEqual(payload["claude_version"], "")
        self.assertFalse(payload["claude_authenticated"])

    def test_missing_cli_has_no_version(self):
        self.assertEqual(self.agent.read_cli_version("/gibt/es/nicht/claude"), "")

    def test_repo_mismatch_rejected_before_preview_hook_or_job_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            foreign = Path(tmp) / "foreign"
            repo.mkdir()
            foreign.mkdir()
            self.agent.ALLOWED_REPO_ROOTS = (tmp,)
            self.agent._tw_preview_routes = mock.Mock()
            for repo_path in (str(repo), ""):
                with self.subTest(repo_path=repo_path):
                    body = {
                        "cli": "codex", "prompt": "Prüfe", "cwd": str(foreign),
                        "repo_path": repo_path, "attachments": [{"filename": "bild.png"}],
                    }
                    handler = object.__new__(self.agent.WorkerHandler)
                    raw = json.dumps(body).encode()
                    handler.path = "/execute"
                    handler.headers = {"Content-Length": str(len(raw))}
                    handler.rfile = io.BytesIO(raw)
                    handler._require_auth = mock.Mock(return_value=True)
                    handler._send_json = mock.Mock()
                    handler.do_POST()
                    self.assertEqual(handler._send_json.call_args.args[0], 400)
                    with self.assertRaises(ValueError):
                        self.agent.start_job(body)
            self.agent._tw_preview_routes.handle_post.assert_not_called()

    def test_agent_keeps_hook_for_preview_routes(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertIn("# --- kikokon preview routes ---", source)
        self.assertIn("_tw_preview_routes.handle_post(self)", source)

    def test_watchdog_counts_all_cli_runs_as_activity(self):
        script = (AGENT_DIR / "auto-suspend-watchdog.sh").read_text(encoding="utf-8")
        line = next(l for l in script.splitlines() if l.startswith("ACTIVE_CLI="))
        for cli in ("agy-bin", "claude", "gemini", "codex"):
            self.assertIn(cli, line)

    def test_watchdog_counts_preview_ports_and_prunes_expired(self):
        script = (AGENT_DIR / "auto-suspend-watchdog.sh").read_text(encoding="utf-8")
        preview_line = next((l for l in script.splitlines() if l.startswith("ACTIVE_PREVIEW=")), "")
        self.assertIn("3090", preview_line)
        self.assertIn("3101", preview_line)
        self.assertIn('"$ACTIVE_PREVIEW" -eq 0', script)
        self.assertIn("preview-prune", script)

    def test_codex_audit_messages(self):
        from .audit_verdict import evaluate
        from .worker_service import WorkerService

        worker = mock.Mock()
        WorkerService.audit_changes_via_cli(worker, "codex", "po-test", "VERDICT: APPROVED")
        prompt = worker.execute_cli.call_args.kwargs["prompt"]
        intro = "Ich prüfe die Datei."
        answer = "VERDICT: WARNING\nRISK_SCORE: 3"

        def parse(*messages, request=prompt, failed=False):
            spec = self.agent.build_cli_spec({"cli": "codex", "prompt": request})
            events = [{"item": {"type": "agent_message", "text": text}} for text in messages]
            if failed:
                events.append({"type": "error", "message": "Abbruch"})
            stdout = "\n".join(map(json.dumps, events))
            return self.agent.parse_cli_output(spec["parser"], stdout, "", failed=failed, audit=spec["audit"])

        self.assertEqual(parse(intro, answer), answer)
        self.assertEqual(parse(answer), answer)
        for messages in (
            ("VERDICT: BLOCKED", answer),
            ("Mein **Urteil:** approved", answer),
            ("VER\u200bDICT： WARNING", answer),
            (answer, "Das war ein Zitat."),
            (intro, "> VERDICT: APPROVED\n> RISK_SCORE: 1"),
        ):
            with self.subTest(messages=messages):
                self.assertEqual(evaluate(parse(*messages))["verdict"], "NOT_ASSESSABLE")
        self.assertEqual(parse(intro, answer, request="Erkläre den Prompt:\n" + prompt), intro + "\n" + answer)
        self.assertEqual(parse(intro, answer, failed=True), intro + "\n" + answer + "\nAbbruch")

    def test_codex_failure_event_is_preserved_after_partial_output(self):
        notice = "You’ve hit your usage limit. Try again at 5:47 AM."
        output = "\n".join(map(json.dumps, [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Teilbericht"}},
            {"type": "turn.failed", "error": {"message": notice}},
        ]))
        self.assertEqual(self.agent.parse_cli_output("codex", output, "", failed=True), f"Teilbericht\n{notice}")
        self.assertEqual(self.agent.parse_cli_output("codex", output, ""), "Teilbericht")

    def test_claude_json_error_is_a_failed_job_even_with_exit_code_zero(self):
        notice = "You've hit your 5-hour limit · resets 2pm"
        stdout = json.dumps({"type": "result", "is_error": True, "result": notice})
        with (
            mock.patch.object(self.agent, "_read_job", return_value={"parser": "claude_json"}),
            mock.patch.object(self.agent, "_job_dir", return_value=Path("/nonexistent")),
            mock.patch.object(self.agent, "_read_text", side_effect=[stdout, ""]),
            mock.patch.object(self.agent, "_write_job"),
            mock.patch.object(self.agent, "reset_idle_minutes"),
        ):
            result = self.agent._finish_job_locked("test-job", "OK", 0, "")
        self.assertFalse(result["success"])
        self.assertEqual((result["outcome"], result["error"]), ("ERROR", notice))
