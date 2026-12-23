"""Tests für die Job-Ausführung des Worker-Agenten (scripts/imac-worker/imac-worker-agent.py).

Die Job-Tests brauchen /proc und /bin/sh und laufen deshalb nur unter Linux (CI, Worker).
Sie nutzen bewusst nur unittest, damit sie auch ohne Django direkt auf dem Worker laufen:
    python3 -m unittest tests_worker_agent_jobs
"""
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from config.private_markers import private_only

_HERE = Path(__file__).resolve()
MODULE_PATH = Path(os.getenv("TW_AGENT_PATH") or _HERE.parents[3] / "scripts" / "imac-worker" / "imac-worker-agent.py")
LINUX = sys.platform.startswith("linux") and os.path.isdir("/proc")


def _load():
    spec = importlib.util.spec_from_file_location("worker_agent_jobs", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _create_worktree(root):
    repo = root / "repo"
    repo.mkdir(parents=True)
    wt = root / ".threadweaver-worktrees" / "repo-task-1"
    for args in (
        ["init", "-b", "main"],
        ["-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-m", "init"],
        ["worktree", "add", "-b", "task-1", str(wt)],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return wt


@private_only("scripts/imac-worker/imac-worker-agent.py")
class CliSpecTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load()
        self.agent._tw_preview_routes = None

    def test_claude_outside_a_worktree_runs_in_tmp_with_prompt_as_argument(self):
        spec = self.agent.build_cli_spec({"cli": "claude", "prompt": "Hallo"})
        self.assertEqual(spec["cmd"][-2:], ["-p", "Hallo"])
        self.assertEqual(spec["cwd"], "/tmp")
        self.assertFalse(spec["writes"])
        self.assertEqual(spec["parser"], "claude_json")
        self.assertIn("--output-format", spec["cmd"])

    def test_codex_without_worktree_is_read_only_and_reads_the_prompt_from_stdin(self):
        spec = self.agent.build_cli_spec({"cli": "codex", "prompt": "Prüfe"})
        self.assertIn("read-only", spec["cmd"])
        self.assertNotIn("--approve-for-me", spec["cmd"])
        self.assertEqual(spec["cmd"][-1], "-")
        self.assertEqual(spec["stdin"], "Prüfe")
        self.assertEqual(spec["parser"], "codex")

    def test_rejects_cwd_outside_run_repository(self):
        root, _ = self._worktree()
        other = root / "other"
        other.mkdir()
        for cli in ("claude", "codex", "agy", "gemini", "verify"):
            with self.subTest(cli=cli), self.assertRaises(ValueError):
                self.agent.build_cli_spec({
                    "cli": cli, "prompt": "Prüfe", "commands": ["true"],
                    "cwd": str(other), "repo_path": str(root / "repo"),
                })

    def test_worktree_requires_matching_git_repository_even_with_similar_name(self):
        root, wt = self._worktree()
        other_repo = root / "repo-task"
        other_repo.mkdir()
        subprocess.run(["git", "init"], cwd=other_repo, check=True, capture_output=True)
        with self.assertRaises(ValueError):
            self.agent.build_cli_spec({
                "cli": "codex", "prompt": "Prüfe", "cwd": str(wt), "repo_path": str(other_repo),
            })

    def test_check_tasks_use_read_only_modes_even_in_a_worktree(self):
        root, wt = self._worktree()
        modes = {
            "claude": ["--permission-mode", "plan"],
            "agy": ["--mode", "plan"],
            "antigravity": ["--mode", "plan"],
            "gemini": ["--approval-mode", "plan"],
            "codex": ["--sandbox", "read-only"],
        }
        for cli, mode in modes.items():
            for cwd in (str(root / "repo"), str(wt)):
                # Nur ein ausdrücklich gesetztes JSON-false erlaubt eine Umsetzung.
                for fields in ({"read_only": True}, {}, {"read_only": None}, {"read_only": "false"}):
                    with self.subTest(cli=cli, cwd=cwd, fields=fields):
                        spec = self.agent.build_cli_spec({"cli": cli, "prompt": "Prüfe", "repo_path": str(root / "repo"), "cwd": cwd, **fields})
                        cmd = spec["cmd"]
                        self.assertNotIn("--dangerously-skip-permissions", cmd)
                        self.assertNotIn("-y", cmd)
                        self.assertNotIn("--approve-for-me", cmd)
                        self.assertIn(mode[0], cmd)
                        self.assertEqual(cmd[cmd.index(mode[0]) + 1], mode[1])
                        self.assertFalse(spec["writes"])

    def test_codex_check_does_not_prepare_writable_dependencies(self):
        _, wt = self._worktree()
        self.agent._tw_preview_routes = Mock()
        self.agent._tw_preview_routes.prepare_check_env.return_value = ({}, [])
        self.agent.build_cli_spec({"cli": "codex", "prompt": "Prüfe", "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt), "read_only": True})
        self.agent._tw_preview_routes.prepare_check_env.assert_not_called()

    def test_codex_implementation_defers_required_install_scripts_to_sandbox(self):
        _, wt = self._worktree()
        self.agent._tw_preview_routes = Mock()
        self.agent._tw_preview_routes.prepare_check_env.return_value = ({}, ["Node-Abhängigkeiten installiert"])
        spec = self.agent.build_cli_spec({"cli": "codex", "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt), "read_only": False})
        self.assertIn("Installationsskripte nur innerhalb der Sandbox", spec["stdin"])

    def test_implementation_commands_remain_unchanged(self):
        _, wt = self._worktree()
        binaries = self.agent.CLI_BINARIES
        commands = {
            "claude": [binaries["claude"], "--dangerously-skip-permissions", "--no-session-persistence", "--output-format", "json", "-p", "Aufgabe"],
            "agy": [binaries["agy"], "--dangerously-skip-permissions", "--output-format", "json", "-p", "Aufgabe"],
            "gemini": [binaries["gemini"], "-y", "-p", "Aufgabe"],
            "codex": [binaries["codex"], "--no-daemon", "exec", "--json", "--ephemeral", "--approve-for-me", "--cd", str(wt), "-"],
        }
        for cli, expected in commands.items():
            with self.subTest(cli=cli):
                spec = self.agent.build_cli_spec({"cli": cli, "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt), "read_only": False})
                self.assertEqual(spec["cmd"], expected)
                self.assertTrue(spec["writes"])

    def test_cli_environment_is_restricted_to_runtime_and_own_credentials(self):
        _, wt = self._worktree()
        credentials = {"claude": "ANTHROPIC_API_KEY", "agy": "GOOGLE_API_KEY",
                       "gemini": "GEMINI_API_KEY", "codex": "OPENAI_API_KEY"}
        worker_env = {name: "probe" for name in credentials.values()}
        worker_env.update(LANG="C.UTF-8", TW_SECRET_PROBE="secret", WORKER_TOKEN="secret",
                          WORKER_TOKEN_FILE="/secret", FORGEJO_API_TOKEN="secret")
        self.agent._tw_preview_routes = Mock()
        self.agent._tw_preview_routes.prepare_check_env.return_value = (
            {**worker_env, "PATH": "/venv/bin:/usr/bin", "JAVA_HOME": "/jdk"}, []
        )
        with patch.dict(os.environ, worker_env, clear=True):
            for cli, credential in credentials.items():
                with self.subTest(cli=cli):
                    spec = self.agent.build_cli_spec({"cli": cli, "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt), "read_only": False})
                    env = spec["env"]
                    self.assertEqual(env[credential], "probe")
                    self.assertEqual(env["LANG"], "C.UTF-8")
                    self.assertTrue(set(env).isdisjoint({"TW_SECRET_PROBE", "WORKER_TOKEN", "WORKER_TOKEN_FILE", "FORGEJO_API_TOKEN"}))
                    allowed_credentials = {credential}
                    if cli == "gemini":
                        allowed_credentials.add("GOOGLE_API_KEY")
                    self.assertTrue(set(env).isdisjoint(set(credentials.values()) - allowed_credentials))
                    if cli == "codex":
                        self.assertEqual(env["PATH"], "/venv/bin:/usr/bin")
                        self.assertEqual(env["JAVA_HOME"], "/jdk")

    def test_check_task_with_unsupported_cli_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Nur-Lese-Modus"):
            self.agent.build_cli_spec({"cli": "unknown", "prompt": "Prüfe", "read_only": True})

    def test_empty_prompt_is_rejected(self):
        with self.assertRaises(ValueError):
            self.agent.build_cli_spec({"cli": "claude", "prompt": "  "})

    def test_codex_output_is_taken_from_agent_messages(self):
        stdout = "\n".join([
            json.dumps({"type": "item.completed", "item": {"type": "command_execution", "text": "ls"}}),
            "kein json",
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Fertig."}}),
        ])
        self.assertEqual(self.agent.parse_cli_output("codex", stdout, ""), "Fertig.")
        self.assertEqual(self.agent.parse_cli_output("plain", " Antwort \n", "Warnung"), "Antwort")

    # --- Modellwahl ---------------------------------------------------------

    def test_model_arguments_per_cli(self):
        cases = {
            "claude": (["--model", "opus", "--fallback-model", "sonnet"], {"model": "opus", "fallback_model": "sonnet"}),
            "codex": (["-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=high"], {"model": "gpt-6.2-sol", "reasoning_effort": "high"}),
            "agy": (["--model", "gemini-4-neon-high"], {"model": "gemini-4-neon-high"}),
            "gemini": (["-m", "gemini-2.5-pro"], {"model": "gemini-2.5-pro"}),
        }
        for cli, (expected, fields) in cases.items():
            spec = self.agent.build_cli_spec({"cli": cli, "prompt": "Hallo", **fields})
            cmd = spec["cmd"]
            start = cmd.index(expected[0])
            self.assertEqual(cmd[start:start + len(expected)], expected, cli)
            # Die Modellangabe steht vor dem Prompt bzw. vor dem „-“ für stdin
            self.assertLess(start, len(cmd) - 2, cli)
            self.assertIn(fields["model"], spec["model"], cli)

    def test_without_model_the_call_is_unchanged(self):
        self.agent.configured_model = lambda cli: ""
        for cli in ("claude", "codex", "agy", "gemini"):
            spec = self.agent.build_cli_spec({"cli": cli, "prompt": "Hallo", "model": "", "fallback_model": None})
            self.assertNotIn("--model", spec["cmd"], cli)
            self.assertNotIn("-m", spec["cmd"], cli)
            self.assertNotIn("-c", spec["cmd"], cli)
            self.assertTrue(spec["model"].endswith("· Standard"), spec["model"])

    def test_fields_of_another_cli_are_ignored(self):
        spec = self.agent.build_cli_spec(
            {"cli": "gemini", "prompt": "Hallo", "model": "gemini-2.5-pro", "fallback_model": "sonnet", "reasoning_effort": "high"}
        )
        self.assertNotIn("--fallback-model", spec["cmd"])
        self.assertNotIn("-c", spec["cmd"])

    def test_invalid_model_names_are_rejected(self):
        for bad in ("-x", "--dangerously", "opus; rm -rf /", "a b", "$(id)", "x" * 81, "modell\nzeile"):
            with self.assertRaises(ValueError, msg=bad):
                self.agent.build_cli_spec({"cli": "claude", "prompt": "Hallo", "model": bad})
        with self.assertRaises(ValueError):
            self.agent.build_cli_spec({"cli": "claude", "prompt": "Hallo", "model": "opus", "fallback_model": "-x"})
        with self.assertRaises(ValueError):
            self.agent.build_cli_spec({"cli": "codex", "prompt": "Hallo", "reasoning_effort": "maximal"})

    def test_label_names_the_config_default_when_no_model_is_requested(self):
        self.agent.configured_model = lambda cli: "gpt-6.2-sol" if cli == "codex" else ""
        self.assertEqual(self.agent.model_label("codex"), "codex-cli · gpt-6.2-sol (Config)")
        self.assertEqual(self.agent.model_label("agy"), "antigravity-cli · Standard")
        self.assertEqual(self.agent.model_label("claude", "opus"), "claude-code-cli · opus")

    def test_claude_json_gives_result_and_actual_model(self):
        stdout = json.dumps({
            "type": "result", "subtype": "success", "is_error": False, "result": " ok ",
            "modelUsage": {"claude-haiku-5-5": {"outputTokens": 3}, "claude-opus-5-5": {"outputTokens": 900}},
        })
        self.assertEqual(self.agent.parse_cli_output("claude_json", stdout, ""), "ok")
        self.assertEqual(self.agent.detect_model("claude_json", stdout), "claude-opus-5-5, claude-haiku-5-5")
        self.assertEqual(self.agent.model_label("claude", "claude-opus-5-5"), "claude-code-cli · claude-opus-5-5")

    def test_claude_error_text_is_kept(self):
        stdout = json.dumps({"type": "result", "is_error": True, "result": "Claude usage limit reached"})
        self.assertEqual(self.agent.parse_cli_output("claude_json", stdout, ""), "Claude usage limit reached")
        self.assertEqual(self.agent.detect_model("claude_json", stdout), "")

    def test_claude_output_that_is_not_json_passes_through(self):
        self.assertEqual(self.agent.parse_cli_output("claude_json", "Klartext-Antwort\n", ""), "Klartext-Antwort")
        self.assertEqual(self.agent.parse_cli_output("claude_json", "", "Fehler auf stderr"), "Fehler auf stderr")
        self.assertEqual(self.agent.detect_model("claude_json", "Klartext"), "")
        self.assertEqual(self.agent.detect_model("plain", "egal"), "")

    def test_model_lists_are_parsed(self):
        agy = "Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\nclaude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
        self.assertEqual(
            self.agent.parse_model_list("agy", agy),
            [{"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)"}, {"id": "claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)"}],
        )
        gemini = (
            "Available Gemini Models:\n\nauto (Auto)\n  Description:   Let Gemini CLI decide: gemini-2.5-pro (x)\n"
            "  Context limit: 1 048 576 input tokens\n\ngemini-2.5-pro (gemini-2.5-pro)\n"
        )
        self.assertEqual(
            self.agent.parse_model_list("gemini", gemini),
            [{"id": "auto", "label": "Auto"}, {"id": "gemini-2.5-pro", "label": "gemini-2.5-pro"}],
        )

    def test_claude_and_codex_lists_need_no_cli_call(self):
        self.agent.configured_model = lambda cli: "gpt-6.2-sol" if cli == "codex" else "opus"
        claude = self.agent.list_models("claude")
        self.assertEqual([m["id"] for m in claude["models"]], ["opus", "sonnet", "haiku", "opusplan"])
        self.assertEqual(claude["default"], "opus")
        self.assertEqual(self.agent.list_models("codex")["models"][0]["id"], "gpt-6.2-sol")
        with self.assertRaises(ValueError):
            self.agent.list_models("unbekannt")

    # --- Prüflauf ohne KI (7.3) ----------------------------------------------

    def _worktree(self):
        root = Path(tempfile.mkdtemp(prefix="tw-agent-verify-"))
        self.addCleanup(shutil.rmtree, root, True)
        self.agent.ALLOWED_REPO_ROOTS = (str(root),)
        wt = _create_worktree(root)
        return root, wt

    def test_verify_spec_passes_commands_as_arguments_and_needs_a_task_worktree(self):
        root, wt = self._worktree()
        spec = self.agent.build_cli_spec({"cli": "verify", "commands": [" npm test ", "cd backend && python manage.py test"], "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt)})
        self.assertEqual(json.loads(spec["cmd"][-1]), [
            ["npm test", ["npm", "test"]],
            ["cd backend && python manage.py test", ["/bin/sh", "-c", "cd backend && python manage.py test"]],
        ])
        self.assertNotIn("npm test", spec["cmd"][-2])
        self.assertEqual((spec["cwd"], spec["writes"], spec["parser"]), (str(wt), False, "plain"))
        for cwd in ("", "/tmp", str(root / "repo"), "/etc"):
            with self.assertRaises(ValueError):
                self.agent.build_cli_spec({"cli": "verify", "commands": ["true"], "cwd": cwd})

    def test_verify_spec_uses_prepared_python_312_check_env_and_strips_worker_token(self):
        """TW-404: Worker-Prüfläufe (verify_runs) übernehmen die Python-3.12-Prüfumgebung vor /usr/bin."""
        _root, wt = self._worktree()
        seen = []

        class _FakePreviewRoutes:
            @staticmethod
            def prepare_check_env(cwd):
                seen.append(cwd)
                return (
                    {
                        "PATH": "/home/runner/.cache/threadweaver/venvs/py-abc/bin:/home/runner/opt/python/bin:/usr/bin:/bin",
                        "WORKER_TOKEN": "geheim",
                        "TW_SECRET_PROBE": "secret", "OPENAI_API_KEY": "secret",
                    },
                    ["Python-venv bereit"],
                )

        self.agent._tw_preview_routes = _FakePreviewRoutes()
        spec = self.agent.build_cli_spec({"cli": "verify", "commands": ["python --version"], "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt)})
        self.assertEqual(seen, [wt.resolve()])
        path_parts = spec["env"]["PATH"].split(os.pathsep)
        self.assertEqual(path_parts[0], "/home/runner/.cache/threadweaver/venvs/py-abc/bin")
        self.assertEqual(path_parts[1], "/home/runner/opt/python/bin")
        self.assertLess(path_parts.index("/home/runner/opt/python/bin"), path_parts.index("/usr/bin"))
        self.assertTrue(set(spec["env"]).isdisjoint({"WORKER_TOKEN", "TW_SECRET_PROBE", "OPENAI_API_KEY"}))
        self.assertEqual(spec["env"]["CI"], "true")
        self.assertEqual(spec["env"]["TW_REQUIRE_TEST_SOCKETS"], "1")

    def test_verify_rejects_missing_oversized_and_multiline_commands(self):
        _root, wt = self._worktree()
        for bad in (None, [], "npm test", [""], [5], ["a\nb"], ["x" * 501], ["true"] * 21):
            with self.assertRaises(ValueError):
                self.agent.build_cli_spec({"cli": "verify", "commands": bad, "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt)})
            with self.assertRaises(ValueError):
                self.agent.start_job({"job_id": "job-verify-bad", "cli": "verify", "commands": bad, "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt)})
        self.assertIn("verify", self.agent.CAPABILITIES)

    def test_invalid_job_id_is_rejected(self):
        for bad in ("../x", "kurz", "a" * 65, "mit leerzeichen"):
            with self.assertRaises(ValueError):
                self.agent._job_dir(bad)


@private_only("scripts/imac-worker/imac-worker-agent.py")
@unittest.skipUnless(LINUX, "Job-Ausführung braucht Linux (/proc, /bin/sh)")
class JobRunnerTests(unittest.TestCase):
    def setUp(self):
        self.agent = _load()
        self.tmp = Path(tempfile.mkdtemp(prefix="tw-agent-jobs-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.agent.JOBS_DIR = self.tmp / "jobs"
        self.agent.JOB_POLL_SEC = 0.2
        self.agent.JOB_KILL_GRACE_SEC = 1
        self.agent.STATE_FILE = str(self.tmp / "idle")
        self.agent._tw_preview_routes = None
        self.counter = self.tmp / "starts"

    def _cli(self, body: str) -> str:
        """Legt eine Ersatz-CLI an, die statt claude läuft."""
        path = self.tmp / "fake-cli"
        path.write_text(f"#!/bin/sh\necho x >> {self.counter}\n{body}\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        self.agent.CLI_BINARIES = {**self.agent.CLI_BINARIES, "claude": str(path)}
        return str(path)

    def _start(self, job_id="job-00000001", **extra):
        return self.agent.start_job({"job_id": job_id, "cli": "claude", "prompt": "Aufgabe", "timeout_sec": 30, **extra})

    def _running_pid(self, job_id="job-00000001", seconds=10):
        """Wartet, bis die CLI wirklich gestartet ist (der Start läuft in einem eigenen Thread)."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            pid = (self.agent._read_job(job_id) or {}).get("pid")
            if pid:
                return pid
            time.sleep(0.05)
        self.fail("CLI wurde nicht gestartet")

    def _wait(self, job_id="job-00000001", seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline:
            view = self.agent.job_view(job_id)
            if view and view["state"] == "DONE":
                return view
            time.sleep(0.1)
        self.fail(f"Job nicht fertig: {self.agent.job_view(job_id)}")

    def _verify(self, commands, job_id="job-verify-01"):
        root = self.tmp / "roots"
        wt = _create_worktree(root)
        self.agent.ALLOWED_REPO_ROOTS = (str(root),)
        self.agent.start_job({"job_id": job_id, "cli": "verify", "commands": commands, "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt), "timeout_sec": 30})
        return self._wait(job_id), wt

    def test_verify_job_runs_commands_in_order_in_the_worktree(self):
        view, wt = self._verify(["pwd", "echo zwei >&2", "touch gelaufen"])
        self.assertTrue(view["success"], view)
        out = view["output"]
        self.assertIn("TW_VERIFY_HEAD=", out)
        self.assertIn(str(wt), out)
        self.assertLess(out.index("+ pwd"), out.index("+ echo zwei"))
        self.assertIn("zwei", out)  # stderr steht mit im Nachweis
        self.assertTrue(out.rstrip().endswith("TW_VERIFY_OK"))
        self.assertTrue((wt / "gelaufen").exists())

    def test_verify_job_keeps_quoted_arguments_and_hides_credentials(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "secret", "TW_SECRET_PROBE": "secret"}):
            view, wt = self._verify(['touch "file with spaces"', 'echo "${OPENAI_API_KEY-unset} ${TW_SECRET_PROBE-unset}"'])
        self.assertTrue(view["success"], view)
        self.assertTrue((wt / "file with spaces").exists())
        self.assertIn("unset unset", view["output"])

    def test_verify_job_stops_at_the_first_failing_command(self):
        view, wt = self._verify(["echo eins", "exit 3", "touch nie"])
        self.assertFalse(view["success"])
        self.assertEqual(view["exit_code"], 3)
        self.assertIn("TW_VERIFY_FAILED=3", view["output"])
        self.assertNotIn("TW_VERIFY_OK", view["output"])
        self.assertFalse((wt / "nie").exists())

    def test_cli_process_cannot_read_worker_probe(self):
        binary = self._cli('echo "probe=${TW_SECRET_PROBE-unset}, job=${TW_JOB_DIR-unset}"')
        with patch.dict(os.environ, {"TW_SECRET_PROBE": "secret"}):
            for cli in ("claude", "agy", "gemini", "codex"):
                with self.subTest(cli=cli):
                    self.agent.CLI_BINARIES[cli] = binary
                    job_id = f"job-probe-{cli}"
                    self._start(job_id=job_id, cli=cli)
                    view = self._wait(job_id)
                    self.assertTrue(view["success"], view)
                    self.assertIn("probe=unset, job=unset", view["output"])

    def test_job_returns_at_once_and_delivers_the_result(self):
        self._cli('sleep 1; echo "Ergebnis: fertig"')
        started = time.time()
        view = self._start()
        self.assertLess(time.time() - started, 0.5)
        self.assertEqual(view["state"], "RUNNING")
        done = self._wait()
        self.assertEqual(done["outcome"], "OK")
        self.assertTrue(done["success"])
        self.assertEqual(done["output"], "Ergebnis: fertig")
        self.assertEqual(done["exit_code"], 0)

    def test_same_job_id_never_starts_twice(self):
        self._cli('echo "einmal"')
        self._start()
        self._wait()
        again = self._start()
        self.assertEqual(again["state"], "DONE")
        self.assertEqual(self.counter.read_text().count("x"), 1)

    def test_failing_cli_reports_exit_code_and_message(self):
        self._cli('echo "kaputt" >&2; exit 3')
        self._start()
        done = self._wait()
        self.assertEqual(done["outcome"], "ERROR")
        self.assertFalse(done["success"])
        self.assertEqual(done["exit_code"], 3)
        self.assertIn("kaputt", done["error"])

    def test_cli_hanging_after_its_output_is_ended_and_keeps_the_output(self):
        """Der Fall `agy -p`: Arbeit erledigt, Prozess beendet sich nicht (TH-29, A21)."""
        self._cli('echo "Arbeit erledigt"; sleep 600')
        self._start(idle_exit_sec=2)
        done = self._wait(seconds=15)
        self.assertEqual(done["outcome"], "HUNG")
        self.assertEqual(done["output"], "Arbeit erledigt")
        self.assertIn("ohne Aktivität", done["error"])
        self.assertLess(done["duration_ms"], 12000)
        pid = self.agent._read_job("job-00000001")["pid"]
        self.assertEqual(self.agent._session_pids(pid), [])

    def test_silent_but_working_cli_is_not_ended_by_the_idle_rule(self):
        """Eine lange Testsuite ohne Ausgabe verbraucht CPU-Zeit und gilt als aktiv."""
        self._cli('end=$(( $(date +%s) + 5 )); while [ $(date +%s) -lt $end ]; do :; done; echo "Tests grün"')
        self._start(idle_exit_sec=2)
        done = self._wait(seconds=20)
        self.assertEqual(done["outcome"], "OK")
        self.assertEqual(done["output"], "Tests grün")

    def test_timeout_ends_the_job(self):
        self._cli('while :; do :; done')
        self._start(timeout_sec=10)
        self._running_pid()
        # Unter der Sperre des Agents, sonst überschreibt der Beobachter die Änderung (oder umgekehrt).
        with self.agent._job_lock:
            self.agent._write_job("job-00000001", {**self.agent._read_job("job-00000001"), "timeout_sec": 1})
        done = self._wait(seconds=15)
        self.assertEqual(done["outcome"], "TIMEOUT")
        self.assertFalse(done["success"])

    def test_finished_but_uncollected_processes_do_not_count_as_running(self):
        """Im CI-Container holt niemand beendete Enkelprozesse ab; sie dürfen den Abbruch nicht aufhalten."""
        import subprocess

        child = subprocess.Popen(["/bin/sh", "-c", "exit 0"], start_new_session=True)
        try:
            deadline = time.time() + 5
            while time.time() < deadline:
                stat_now = self.agent._proc_stat(child.pid)
                if stat_now and stat_now[3] == "Z":
                    break
                time.sleep(0.05)
            self.assertEqual(self.agent._proc_stat(child.pid)[3], "Z")
            self.assertEqual(self.agent._session_pids(child.pid), [])
            self.assertFalse(self.agent._job_alive({"pid": child.pid, "pid_start": self.agent._proc_stat(child.pid)[2]}))
        finally:
            child.wait()

    def test_a_failing_observer_ends_the_job_instead_of_leaving_it_running(self):
        self._cli('sleep 600')
        original = self.agent._monitor_job

        def broken(job_id, proc=None):
            raise RuntimeError("kaputt")

        self.agent._monitor_job = broken
        self.addCleanup(setattr, self.agent, "_monitor_job", original)
        self._start()
        done = self._wait(seconds=15)
        self.assertEqual(done["outcome"], "ERROR")
        self.assertIn("Beobachtung", done["error"])
        self.assertEqual(self.agent._session_pids(self.agent._read_job("job-00000001")["pid"]), [])

    def test_cancel_stops_a_running_job(self):
        self._cli('sleep 600')
        self._start()
        pid = self._running_pid()
        view = self.agent.cancel_job("job-00000001")
        self.assertEqual(view["outcome"], "CANCELLED")
        time.sleep(0.6)
        self.assertEqual(self.agent.job_view("job-00000001")["outcome"], "CANCELLED")
        self.assertEqual(self.agent._session_pids(pid), [])

    def test_cancel_during_preparation_never_starts_the_cli(self):
        self._cli('sleep 600')
        original = self.agent.build_cli_spec

        def slow(data):
            time.sleep(1.0)
            return original(data)

        self.agent.build_cli_spec = slow
        self.addCleanup(setattr, self.agent, "build_cli_spec", original)
        self._start()
        view = self.agent.cancel_job("job-00000001")
        self.assertEqual(view["outcome"], "CANCELLED")
        time.sleep(1.8)
        self.assertEqual(self.agent.job_view("job-00000001")["outcome"], "CANCELLED")
        self.assertFalse(self.counter.exists())
        self.assertIsNone(self.agent._read_job("job-00000001").get("pid"))

    def test_running_view_shows_progress(self):
        self._cli('echo "Schritt 1"; sleep 3; echo "Schritt 2"')
        self._start()
        time.sleep(1.2)
        view = self.agent.job_view("job-00000001")
        self.assertEqual(view["state"], "RUNNING")
        self.assertIn("Schritt 1", view["output_tail"])
        self.assertGreaterEqual(view["elapsed_sec"], 1)
        self._wait()

    def test_restart_finishes_lost_jobs_and_collects_finished_ones(self):
        lost = self.agent._job_dir("job-lost-0001")
        lost.mkdir(parents=True)
        self.agent._write_job("job-lost-0001", {
            "job_id": "job-lost-0001", "state": "RUNNING", "pid": 999999, "pid_start": 1,
            "started_at": time.time() - 30, "timeout_sec": 600, "idle_exit_sec": 0, "parser": "plain",
        })
        (lost / "out").write_text("Zwischenstand", encoding="utf-8")
        finished = self.agent._job_dir("job-done-0001")
        finished.mkdir(parents=True)
        self.agent._write_job("job-done-0001", {
            "job_id": "job-done-0001", "state": "RUNNING", "pid": 999998, "pid_start": 1,
            "started_at": time.time() - 30, "timeout_sec": 600, "idle_exit_sec": 0, "parser": "plain",
        })
        (finished / "out").write_text("Während des Neustarts fertig geworden", encoding="utf-8")
        (finished / "exit").write_text("0\n", encoding="utf-8")

        self.agent.adopt_jobs()

        interrupted = self.agent.job_view("job-lost-0001")
        self.assertEqual(interrupted["outcome"], "INTERRUPTED")
        self.assertEqual(interrupted["output"], "Zwischenstand")
        collected = self._wait("job-done-0001")
        self.assertEqual(collected["outcome"], "OK")
        self.assertTrue(collected["success"])

    def test_unknown_job_is_none(self):
        self.assertIsNone(self.agent.job_view("job-gibtsnicht"))


if __name__ == "__main__":
    unittest.main()
