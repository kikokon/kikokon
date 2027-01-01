import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase
from config.private_markers import private_only

from .tests_worker_agent_jobs import _load


@private_only("scripts/imac-worker/imac-worker-agent.py")
class WorkerUsageTests(SimpleTestCase):
    def setUp(self):
        self.agent = _load()
        jobs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(self.agent, "JOBS_DIR", jobs))
        self.enterContext(patch.object(self.agent, "reset_idle_minutes"))
        self.enterContext(patch.object(self.agent, "cleanup_headless_session"))

    def finish(self, parser, stdout):
        job_id = "test-job"
        directory = self.agent._job_dir(job_id)
        directory.mkdir()
        (directory / "out").write_text(stdout, encoding="utf-8")
        self.agent._write_job(job_id, {
            "job_id": job_id, "state": "RUNNING", "parser": parser,
            "started_at": 0, "timeout_sec": 60,
        })
        self.assertNotIn("usage", self.agent.job_view(job_id))
        self.agent._finish_job(job_id, "OK", 0)
        return self.agent.job_view(job_id)

    def test_codex_sums_completed_turns_before_output_truncation(self):
        first = (
            '{"type":"turn.completed","usage":{"input_tokens":24313,"cached_input_tokens":13952,'
            '"cache_write_input_tokens":0,"output_tokens":5,"reasoning_output_tokens":0}}'
        )
        second = (
            '{"type":"turn.completed","usage":{"input_tokens":30,"cached_input_tokens":10,'
            '"cache_write_input_tokens":7,"output_tokens":8,"reasoning_output_tokens":6}}'
        )
        reply = '{"type":"item.completed","item":{"type":"agent_message","text":"Fertig."}}'
        stdout = "\n".join([first, "x" * self.agent.JOB_MAX_OUTPUT_CHARS, reply, second])
        view = self.finish("codex", stdout)
        self.assertEqual(view["output"], "Fertig.")
        self.assertEqual(view["usage"], {
            "input_tokens": 10374, "output_tokens": 13, "cache_read_tokens": 13962,
            "cache_write_tokens": 7, "total_tokens": 24356,
        })

    def test_codex_partial_usage_keeps_missing_values(self):
        view = self.finish("codex", '{"type":"turn.completed","usage":{"input_tokens":9,"cached_input_tokens":4}}')
        self.assertEqual(view["usage"], {
            "input_tokens": 5, "output_tokens": None, "cache_read_tokens": 4,
            "cache_write_tokens": None, "total_tokens": 9,
        })

    def test_claude_sums_all_models_like_rust_worker(self):
        fixture = Path(__file__).resolve().parents[3] / "worker/tests/claude_usage.json"
        case = json.loads(fixture.read_text(encoding="utf-8"))
        view = self.finish("claude_json", json.dumps(case["result"]))
        self.assertEqual(view["output"], "Fertig.")
        self.assertEqual(view["usage"], case["expected"])

    def test_antigravity_counts_cache_but_not_thinking_twice(self):
        stdout = (
            '{"status":"SUCCESS","response":"Fertig.","usage":{"input_tokens":14181,"output_tokens":92,'
            '"thinking_tokens":87,"cache_read_tokens":8150,"total_tokens":14273}}'
        )
        view = self.finish("agy_json", stdout)
        self.assertEqual(view["output"], "Fertig.")
        self.assertEqual(view["usage"], {
            "input_tokens": 14181, "output_tokens": 92, "cache_read_tokens": 8150,
            "cache_write_tokens": None, "total_tokens": 22423,
        })

    def test_claude_error_preserves_zero_and_missing_fields(self):
        stdout = (
            '{"type":"result","is_error":true,"result":"Abbruch",'
            '"usage":{"input_tokens":0,"output_tokens":4,"cache_creation_input_tokens":8}}'
        )
        view = self.finish("claude_json", stdout)
        self.assertEqual((view["outcome"], view["output"]), ("ERROR", "Abbruch"))
        self.assertEqual(view["usage"], {
            "input_tokens": 0, "output_tokens": 4, "cache_read_tokens": None,
            "cache_write_tokens": 8, "total_tokens": 12,
        })

    def test_missing_usage_is_null(self):
        view = self.finish("codex", '{"type":"turn.completed"}\n{"type":"turn.failed"}')
        self.assertIsNone(view["usage"])
