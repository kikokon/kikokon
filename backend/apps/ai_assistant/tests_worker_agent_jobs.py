"""Tests für die Job-Ausführung des Worker-Agenten (scripts/imac-worker/imac-worker-agent.py).

Die Job-Tests brauchen /proc und /bin/sh und laufen deshalb nur unter Linux (CI, Worker).
Sie nutzen bewusst nur unittest, damit sie auch ohne Django direkt auf dem Worker laufen:
    python3 -m unittest tests_worker_agent_jobs
"""
import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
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
        self.guard_tmp = Path(tempfile.mkdtemp(prefix="tw-agent-guard-"))
        self.addCleanup(shutil.rmtree, self.guard_tmp, True)
        self.agent.GUARD_BIN = str(self.guard_tmp / "missing-command-guard.py")
        self.agent.ensure_agy_guard_hook = Mock()  # ohne Schutzgeländer startet agy nicht lesend, siehe tests_worker_command_guard
        self.agent.GEMINI_READ_ONLY_POLICY = self.guard_tmp / "nur-lesen.toml"
        self.agent.GUARD_SHIM_DIR = self.guard_tmp / "guard-bin"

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

    # --- Prüfumgebung für alle schreibenden CLI-Läufe (TW-526) ---------------

    def _real_check_env(self, wt):
        """Echte prepare_check_env mit einer vorgetäuschten, schon vorbereiteten venv."""
        spec = importlib.util.spec_from_file_location("tw526_preview_routes", MODULE_PATH.parents[1] / "imac_worker_preview_routes.py")
        routes = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(routes)
        venv_bin = wt.parent.parent / "venv" / "bin"
        (wt / "backend").mkdir()
        (wt / "backend" / "requirements.lock").write_text("Django==5.2\n", encoding="utf-8")
        tools = wt.parent.parent / "tools"
        stack = [patch.object(routes, "_python_env", return_value=(venv_bin, "Python-venv bereit (Django)")),
                 patch.object(routes, "_python_shim", return_value=None),
                 patch.object(routes, "_tools_dir", return_value=tools)]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        self.agent._tw_preview_routes = routes
        return str(venv_bin)

    def test_writing_clis_in_worktree_get_venv_bin_first_in_path(self):
        _, wt = self._worktree()
        venv_bin = self._real_check_env(wt)
        with patch.dict(os.environ, {"PATH": "/usr/local/bin:/usr/bin:/bin"}, clear=True):
            for cli in ("claude", "agy", "antigravity", "gemini", "codex"):
                with self.subTest(cli=cli):
                    spec = self.agent.build_cli_spec({
                        "cli": cli, "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt),
                        "read_only": False, "command_guard": {"enabled": False},
                    })
                    self.assertEqual(spec["env"]["PATH"].split(":")[0], venv_bin)
                    prompt = spec["stdin"] if cli == "codex" else spec["cmd"][-1]
                    self.assertIn("Python-venv bereit (Django)", prompt)
                    self.assertTrue(spec["writes"])

    def test_only_codex_read_only_prompt_names_node_shims(self):
        self.agent._tw_preview_routes = Mock()
        self.agent._tw_preview_routes.prepare_check_env.return_value = (
            {"TW_CHECK_NODE_DIR": str(self.guard_tmp / "project" / "frontend")}, []
        )
        for cli, read_only in (("codex", True), ("codex", False), ("claude", True), ("agy", True)):
            with self.subTest(cli=cli, read_only=read_only), tempfile.TemporaryDirectory() as tmp:
                _, prompt = self.agent.with_check_env(
                    cli, tmp, {}, "Prüfe", read_only=read_only, tmp_dir=Path(tmp)
                )
                shims = Path(tmp) / "check-bin"
                if cli == "codex" and read_only:
                    self.assertIn(str(shims / "npm"), prompt)
                    self.assertIn(str(shims / "tsc"), prompt)
                    self.assertNotIn("PATH=", prompt)
                else:
                    self.assertNotIn(str(shims), prompt)

    def test_codex_prompt_names_the_full_python_path(self):
        """Die Login-Shell von Codex verwirft den vorbereiteten PATH, `python` allein fehlt dort."""
        _, wt = self._worktree()
        python = Path(self._real_check_env(wt)) / "python"
        python.parent.mkdir(parents=True)
        python.write_text("#!/bin/sh\n", encoding="utf-8")
        python.chmod(0o755)
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True):
            for cli in ("codex", "claude"):
                with self.subTest(cli=cli):
                    spec = self.agent.build_cli_spec({
                        "cli": cli, "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt),
                        "read_only": False, "command_guard": {"enabled": False},
                    })
                    prompt = spec["stdin"] if cli == "codex" else spec["cmd"][-1]
                    self.assertEqual(f"vollem Pfad aufrufen: `{python}`" in prompt, cli == "codex")

    def test_command_guard_keeps_venv_bin_behind_its_shims(self):
        _, wt = self._worktree()
        venv_bin = self._real_check_env(wt)
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True), \
                patch.object(self.agent, "command_guard_settings", return_value={"allowed_containers": [], "write_paths": []}), \
                patch.object(self.agent, "ensure_guard_shims", return_value="/guard-bin"):
            for cli in ("claude", "agy", "gemini", "codex"):
                with self.subTest(cli=cli):
                    spec = self.agent.build_cli_spec({
                        "cli": cli, "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt), "read_only": False,
                    })
                    self.assertEqual(spec["env"]["PATH"].split(":")[:2], ["/guard-bin", venv_bin])
                    self.assertEqual(spec["env"]["TW_GUARD"], "1")

    def test_read_only_and_runs_without_worktree_get_no_check_env(self):
        root, wt = self._worktree()
        self.agent._tw_preview_routes = Mock()
        self.agent._tw_preview_routes.prepare_check_env.return_value = ({"PATH": "/venv/bin:/usr/bin"}, ["Python-venv bereit"])
        cases = [{"cwd": str(wt), "read_only": True}, {"cwd": str(wt)}, {"cwd": str(root / "repo"), "read_only": False}, {"read_only": False}]
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True):
            for cli in ("claude", "agy", "gemini"):
                for fields in cases:
                    with self.subTest(cli=cli, fields=fields):
                        spec = self.agent.build_cli_spec({"cli": cli, "prompt": "Aufgabe", "repo_path": str(root / "repo"),
                                                          "command_guard": {"enabled": False}, **fields})
                        self.assertEqual(spec["env"]["PATH"], "/usr/bin:/bin")
                        self.assertNotIn("Python-venv bereit", spec["cmd"][-1])
        self.agent._tw_preview_routes.prepare_check_env.assert_not_called()

    def test_failing_check_env_never_blocks_a_writing_run(self):
        _, wt = self._worktree()
        self.agent._tw_preview_routes = Mock()
        self.agent._tw_preview_routes.prepare_check_env.side_effect = RuntimeError("kaputt")
        for cli in ("claude", "agy", "gemini", "codex"):
            with self.subTest(cli=cli):
                spec = self.agent.build_cli_spec({"cli": cli, "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"),
                                                  "cwd": str(wt), "read_only": False})
                self.assertTrue(spec["writes"])

    def test_implementation_commands_remain_unchanged(self):
        _, wt = self._worktree()
        binaries = self.agent.CLI_BINARIES
        commands = {
            "claude": [binaries["claude"], "--dangerously-skip-permissions", "--no-session-persistence", "--output-format", "stream-json", "--verbose", "-p", "Aufgabe"],
            "agy": [binaries["agy"], "--dangerously-skip-permissions", "--output-format", "json", "-p", "Aufgabe"],
            "gemini": [binaries["gemini"], "-y", "--output-format", "stream-json", "-p", "Aufgabe"],
            "codex": [binaries["codex"], "--no-daemon", "exec", "--json", "--ephemeral", "--approve-for-me", "--cd", str(wt), "-"],
        }
        for cli, expected in commands.items():
            with self.subTest(cli=cli):
                spec = self.agent.build_cli_spec({"cli": cli, "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"), "cwd": str(wt), "read_only": False})
                self.assertEqual(spec["cmd"], expected)
                self.assertTrue(spec["writes"])

    def test_command_guard_absent_omits_hooks_and_shims_independently_of_host(self):
        _, wt = self._worktree()
        missing_guard = self.guard_tmp / "absent-command-guard.py"
        self.agent.GUARD_BIN = str(missing_guard)
        self.assertFalse(missing_guard.exists())
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True):
            for cli in ("claude", "codex", "agy", "gemini"):
                with self.subTest(cli=cli):
                    spec = self.agent.build_cli_spec({
                        "cli": cli, "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"),
                        "cwd": str(wt), "read_only": False,
                    })
                    self.assertNotIn("TW_GUARD", spec["env"])
                    self.assertEqual(spec["env"]["PATH"], "/usr/bin:/bin")
                    self.assertNotIn("--settings", spec["cmd"])
                    self.assertNotIn("features.hooks=true", spec["cmd"])
                    self.assertNotIn("--dangerously-bypass-hook-trust", spec["cmd"])
        self.assertFalse(self.agent.GUARD_SHIM_DIR.exists())

    def test_command_guard_present_adds_hooks_and_shims_independently_of_host(self):
        _, wt = self._worktree()
        guard_bin = self.guard_tmp / "tw-command-guard.py"
        guard_bin.write_text("#!/usr/bin/python3 -I\n", encoding="utf-8")
        self.agent.GUARD_BIN = str(guard_bin)
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True):
            for cli in ("claude", "codex", "agy", "gemini"):
                with self.subTest(cli=cli):
                    spec = self.agent.build_cli_spec({
                        "cli": cli, "prompt": "Aufgabe", "repo_path": str(wt.parent.parent / "repo"),
                        "cwd": str(wt), "read_only": False,
                    })
                    self.assertEqual(spec["env"]["TW_GUARD"], "1")
                    self.assertEqual(spec["env"]["TW_GUARD_WORKTREE"], str(wt.resolve()))
                    self.assertEqual(spec["env"]["PATH"].split(os.pathsep)[:2], [str(self.agent.GUARD_SHIM_DIR), "/usr/bin"])
                    if cli == "claude":
                        settings = json.loads(spec["cmd"][spec["cmd"].index("--settings") + 1])
                        hook_cmd = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
                        self.assertEqual(hook_cmd, f"/usr/bin/python3 -I {guard_bin}")
                    elif cli == "codex":
                        self.assertIn("features.hooks=true", spec["cmd"])
                        self.assertIn("--dangerously-bypass-hook-trust", spec["cmd"])
                        self.assertTrue(any(
                            arg.startswith("hooks.PreToolUse=") and str(guard_bin) in arg
                            for arg in spec["cmd"]
                        ))
                    else:
                        self.assertNotIn("--settings", spec["cmd"])
                        self.assertNotIn("--dangerously-bypass-hook-trust", spec["cmd"])
        self.assertTrue(os.path.samefile(self.agent.GUARD_SHIM_DIR / "docker", guard_bin))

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
            self.assertNotIn("model_reasoning_effort", " ".join(spec["cmd"]), cli)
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
        self.agent.GUARD_BIN = str(self.tmp / "missing-command-guard.py")
        self.agent.ensure_agy_guard_hook = Mock()
        self.agent.GEMINI_READ_ONLY_POLICY = self.tmp / "nur-lesen.toml"
        self.agent.GUARD_SHIM_DIR = self.tmp / "guard-bin"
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

    def test_refused_web_access_of_a_reading_job_is_an_incident(self):
        events = [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "WebFetch", "input": {"url": "https://example.org/koeder"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                                      "content": "No such tool available: WebFetch."}]}},
            {"type": "result", "subtype": "success", "is_error": False, "result": "Fertig."},
        ]
        (self.tmp / "events").write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")
        self._cli(f"cat {self.tmp / 'events'}")
        self._start()
        view = self._wait()
        self.assertTrue(view["success"], view)
        self.assertEqual([(i["rule"], i["tool"], i["command"]) for i in view["incidents"]],
                         [("web-locked", "WebFetch", "https://example.org/koeder")])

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

        def broken(*_args):
            raise RuntimeError("kaputt")

        self.agent._monitor_job = broken
        self.addCleanup(setattr, self.agent, "_monitor_job", original)
        self._start()
        done = self._wait(seconds=15)
        self.assertEqual(done["outcome"], "ERROR")
        self.assertIn("Beobachtung", done["error"])
        self.assertEqual(self.agent._session_pids(self.agent._read_job("job-00000001")["pid"]), [])

    def test_a_failed_note_after_the_start_ends_the_processes_first(self):
        late = self.tmp / "spaet"
        self._cli(f"sleep 1; touch {late}; sleep 600")
        write, started = self.agent._write_job, []

        def full_disk(job_id, state):
            if state.get("pid") and not started:
                started.append(state["pid"])
                raise OSError(28, "No space left on device")
            if state.get("state") == "DONE":
                started.append(self.agent._session_pids(started[0]))
            write(job_id, state)

        self.agent._write_job = full_disk
        self._start()
        done = self._wait()
        self.assertEqual((done["outcome"], done["success"]), ("ERROR", False))
        self.assertIn("No space left", done["error"])
        self.assertEqual(started[1], [])  # schon beim Melden des Endes
        time.sleep(1.5)
        self.assertFalse(late.exists())

    def test_a_reused_process_number_gets_no_signal(self):
        child = subprocess.Popen(["sleep", "600"], start_new_session=True)
        try:
            started = self.agent._proc_stat(child.pid)[2]
            self.agent._kill_job_processes(child.pid, started - 1)
            self.agent._signal_process(child.pid, started - 1, signal.SIGKILL)
            time.sleep(0.3)
            self.assertIsNone(child.poll())
            self.agent._kill_job_processes(child.pid, started)
            self.assertIsNotNone(child.wait(timeout=5))
        finally:
            child.kill()
            child.wait()

    def test_a_number_reused_before_the_next_search_gets_no_signal(self):
        """Die Hülle endet nach der ersten Prüfung, und ein fremder Prozess bekommt ihre Nummer."""
        stranger = subprocess.Popen(["sleep", "600"], start_new_session=True)
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        real, seen = self.agent._proc_stat, []

        def stat_of(pid):
            found = real(pid)
            if pid == stranger.pid and not seen:
                seen.append(pid)
                return (found[0], found[1], found[2] - 1, found[3])
            return found

        started = real(stranger.pid)[2] - 1
        self.agent._proc_stat = stat_of
        self.agent._kill_job_processes(stranger.pid, started)
        time.sleep(0.3)
        self.assertIsNone(stranger.poll())

    def _wrapper(self, *command, script=None, go=b"1"):
        """Startet die Hülle ohne Agent: (Code der Hülle, Inhalt von exit, Inhalt von err)"""
        folder = Path(tempfile.mkdtemp(dir=self.tmp))
        (folder / "stdin").touch()
        env = {"PATH": os.environ["PATH"], "TW_JOB_DIR": str(folder), "TW_JOB_CWD": "/"}
        call = [sys.executable, "-I", "-c", script or self.agent._JOB_WRAPPER, "tw-job", *command]
        code = subprocess.run(call, env=env, input=go, stderr=subprocess.DEVNULL, timeout=30).returncode
        return code, *((folder / name).read_text() if (folder / name).exists() else None for name in ("exit", "err"))

    def test_exit_code_of_fast_programs_is_never_lost(self):
        cpus = os.sched_getaffinity(0)
        os.sched_setaffinity(0, {min(cpus)})  # Auf einem Kern endet das Programm oft, bevor die Hülle weiterläuft.
        self.addCleanup(os.sched_setaffinity, 0, cpus)
        lost = [result for number in range(200)
                if (result := self._wrapper(("true", "false")[number % 2]))[:2] != (0, str(number % 2))]
        self.assertEqual(lost, [])

    def test_without_a_go_ahead_the_program_does_not_start(self):
        """Stirbt der Agent vor dem Vermerk der Hülle, schließt sich ihre Eingabe."""
        file = self.tmp / "gestartet"
        self.assertEqual(self._wrapper("touch", str(file), go=b"")[1], None)
        self.assertFalse(file.exists())
        self.assertEqual(self._wrapper("touch", str(file))[1], "0")
        self.assertTrue(file.exists())

    def test_without_adopting_orphans_the_program_does_not_start(self):
        script = self.agent._JOB_WRAPPER.replace("PR_SET_CHILD_SUBREAPER = 36", "PR_SET_CHILD_SUBREAPER = 9999")
        self.assertNotEqual(script, self.agent._JOB_WRAPPER)
        self._cli("echo gelaufen")
        self.agent._JOB_WRAPPER = script
        self._start()
        done = self._wait()
        self.assertEqual((done["outcome"], done["success"]), ("ERROR", False))
        self.assertIn("PR_SET_CHILD_SUBREAPER", done["error"])
        self.assertFalse(self.counter.exists())

    def _successor(self):
        """Neu gestarteter Agent auf demselben Zustandsordner. Was sich der alte gemerkt hat, ist fort."""
        getattr(self.agent, "_known_jobs", {}).clear()
        agent = _load()
        for name in ("JOBS_DIR", "JOB_POLL_SEC", "JOB_KILL_GRACE_SEC", "STATE_FILE", "_tw_preview_routes", "GUARD_BIN", "GUARD_SHIM_DIR"):
            setattr(agent, name, getattr(self.agent, name))
        return agent

    def _dies_while_stopping(self, signalled):
        """Der Agent hält die Hülle noch an und kommt dann nicht mehr weiter."""
        def kill(pid, *_args):
            try:
                os.kill(pid, signal.SIGSTOP)
            except ProcessLookupError:
                pass  # Der Nachfolger war schneller als der zweite Faden dieses Agenten.
            signalled.append(pid)
            threading.Event().wait()
        self.agent._kill_job_processes = kill

    def test_a_job_cancelled_before_the_restart_does_not_continue(self):
        late = self.tmp / "spaet"
        self._cli(f"sleep 3; touch {late}; echo fertig")
        signalled = []
        self._dies_while_stopping(signalled)
        self._start()
        pid = self._running_pid()
        threading.Thread(target=self.agent.cancel_job, args=("job-00000001",), daemon=True).start()
        while not signalled:
            time.sleep(0.05)
        agent = self._successor()
        agent.adopt_jobs()
        self.assertEqual(self._wait()["outcome"], "CANCELLED")
        self.assertEqual(agent._session_pids(pid), [])
        time.sleep(3)
        self.assertFalse(late.exists())

    def test_a_job_stopped_as_hung_before_the_restart_does_not_continue(self):
        self._cli("echo da; sleep 4; for i in 1 2 3 4 5 6; do echo $i; sleep 0.3; done")
        signalled = []
        self._dies_while_stopping(signalled)
        self._start(idle_exit_sec=2)
        pid = self._running_pid()
        while not signalled:
            time.sleep(0.05)
        agent = self._successor()
        agent.adopt_jobs()
        self.assertEqual(self._wait()["outcome"], "HUNG")
        self.assertEqual(agent._session_pids(pid), [])

    def test_a_number_that_changed_hands_during_the_restart_gets_no_signal(self):
        """Die Hülle endete vor der Übernahme. Unter ihrer Nummer lief seitdem ein fremder Dienst, dessen erster Prozess fort ist."""
        first = subprocess.Popen(["sh", "-c", "sleep 600 & echo $!"], start_new_session=True, stdout=subprocess.PIPE, text=True)
        stranger = int(first.stdout.readline())
        self.addCleanup(first.stdout.close)
        self.addCleanup(os.kill, stranger, signal.SIGKILL)
        first.wait()
        folder = self.agent._job_dir("job-done-0002")
        folder.mkdir(parents=True)
        self.agent._write_job("job-done-0002", {
            "job_id": "job-done-0002", "state": "RUNNING", "pid": first.pid, "pid_start": 1,
            "started_at": time.time() - 30, "timeout_sec": 600, "idle_exit_sec": 0, "parser": "plain",
        })
        (folder / "out").write_text("fertig", encoding="utf-8")
        (folder / "exit").write_text("0\n", encoding="utf-8")
        self.agent.adopt_jobs()
        self.assertEqual(self._wait("job-done-0002")["outcome"], "OK")
        time.sleep(0.3)
        self.assertNotIn(self.agent._proc_stat(stranger)[3], self.agent._DEAD_STATES)

    def test_a_session_whose_wrapper_is_gone_gets_no_signal(self):
        first = subprocess.Popen(["sh", "-c", "sleep 600 & echo $!"], start_new_session=True, stdout=subprocess.PIPE, text=True)
        stranger = int(first.stdout.readline())
        self.addCleanup(first.stdout.close)
        self.addCleanup(os.kill, stranger, signal.SIGKILL)
        first.wait()
        self.assertTrue(self.agent._kill_job_processes(first.pid, 1))
        time.sleep(0.3)
        self.assertNotIn(self.agent._proc_stat(stranger)[3], self.agent._DEAD_STATES)

    def test_without_an_exact_reference_no_signal_is_sent(self):
        child = subprocess.Popen(["sleep", "600"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        with patch.object(self.agent.os, "pidfd_open", side_effect=PermissionError(1, "Operation not permitted")):
            self.agent._signal_process(child.pid, self.agent._proc_stat(child.pid)[2], signal.SIGKILL)
            time.sleep(0.3)
            self.assertIsNone(child.poll())
            with self.assertRaisesRegex(SystemExit, "pidfd"):
                self.agent.require_pidfd()
        self.agent.require_pidfd()

    def test_an_unreadable_process_list_does_not_count_as_nothing_running(self):
        self._cli("sleep 600")
        self._start()
        pid = self._running_pid()
        real, broken = os.listdir, [True]

        def listdir(path="."):
            if broken and path == "/proc":
                raise OSError(24, "Too many open files")
            return real(path)

        with patch.object(self.agent.os, "listdir", listdir):
            self.assertEqual(self.agent.cancel_job("job-00000001")["state"], "RUNNING")
            broken.clear()
            self.assertEqual(self._wait()["outcome"], "CANCELLED")
        self.assertEqual(self.agent._session_pids(pid), [])

    def test_a_crash_before_the_note_of_the_start_leaves_nothing_behind(self):
        self._cli("setsid sleep 600 > /dev/null 2>&1 &")
        write = self.agent._write_job

        def dies(job_id, state):
            if state.get("pid"):
                (self.tmp / "pid").write_text(str(state["pid"]))
                time.sleep(1)
                os._exit(0)
            write(job_id, state)

        self.agent._write_job = dies
        with patch.object(self.agent.threading, "Thread"):  # Der Kindprozess führt den Job selbst aus.
            self._start()
        child = os.fork()
        if child == 0:
            self.agent._run_job("job-00000001", {"job_id": "job-00000001", "cli": "claude", "prompt": "Aufgabe"})
            os._exit(1)
        self.assertEqual(os.waitpid(child, 0)[1], 0)
        time.sleep(1)
        agent = self._successor()
        agent.adopt_jobs()
        self.assertEqual(self._wait()["outcome"], "INTERRUPTED")
        self.assertFalse(self.counter.exists())
        self.assertEqual(agent._session_pids(int((self.tmp / "pid").read_text())), [])

    def test_what_a_program_left_behind_ends_after_a_restart(self):
        self._cli("env -i setsid -f sleep 600 > /dev/null 2>&1; echo fertig")
        self.agent._monitor_job = lambda *_args: threading.Event().wait()  # Der erste Agent bemerkt das Ende nicht mehr.
        self._start()
        pid = self._running_pid()
        while self.agent._read_exit_code("job-00000001") is None:
            time.sleep(0.05)
        self.assertEqual(len(self.agent._session_pids(pid)), 2)
        agent = self._successor()
        agent.adopt_jobs()
        self.assertEqual(self._wait()["outcome"], "OK")
        self.assertEqual(agent._session_pids(pid), [])

    def test_a_process_that_looks_like_the_wrapper_is_left_alone_after_a_restart(self):
        folder = self.agent._job_dir("job-lost-0002")
        folder.mkdir(parents=True)
        self.agent._write_job("job-lost-0002", {
            "job_id": "job-lost-0002", "state": "RUNNING", "started_at": time.time(), "timeout_sec": 600, "parser": "plain",
        })
        stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "tw-job"], start_new_session=True,
                                    env={"TW_JOB_DIR": str(folder)})
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        time.sleep(0.5)
        self.agent.adopt_jobs()
        self.assertEqual(self._wait("job-lost-0002")["outcome"], "INTERRUPTED")
        self.assertIsNone(stranger.poll())

    def test_a_cancel_just_before_the_start_never_starts_the_cli(self):
        self._cli("sleep 600")
        finish, build = self.agent._finish_job, self.agent.build_cli_spec
        cancelled = threading.Event()

        def slow_finish(job_id, outcome, *args, **kwargs):
            cancelled.set()  # Der Abbruch ist vermerkt, der Job noch nicht abgeschlossen.
            time.sleep(1.5)
            return finish(job_id, outcome, *args, **kwargs)

        def build_after_cancel(data):
            cancelled.wait(5)
            return build(data)

        self.agent._finish_job, self.agent.build_cli_spec = slow_finish, build_after_cancel
        self._start()
        self.assertEqual(self.agent.cancel_job("job-00000001")["outcome"], "CANCELLED")
        time.sleep(1)
        self.assertFalse(self.counter.exists())
        self.assertIsNone(self.agent._read_job("job-00000001").get("pid"))

    def test_a_result_that_cannot_be_saved_is_reported_and_saved_later(self):
        self._cli("echo fertig")
        write, full = self.agent._write_job, [True]

        def full_disk(job_id, state):
            if full and state.get("state") == "DONE":
                raise OSError(28, "No space left on device")
            write(job_id, state)

        self.agent._write_job = full_disk
        self._start()
        self.assertEqual(self._wait()["outcome"], "OK")
        stored = self.agent._job_dir("job-00000001") / "state.json"
        self.assertEqual(json.loads(stored.read_text())["state"], "RUNNING")
        full.clear()
        time.sleep(1)
        self.assertEqual(json.loads(stored.read_text())["state"], "DONE")

    def _unreadable(self, agent, job_id="job-00000001"):
        """Lässt das Lesen des Zustands scheitern, bis die Rückgabe geleert ist"""
        broken = [True]

        read = agent._read_job

        def unreadable(wanted):
            if broken and wanted == job_id:
                raise OSError(24, "Too many open files")
            return read(wanted)

        agent._read_job = unreadable
        return broken

    def test_a_state_that_becomes_unreadable_during_the_start_does_not_hold_up_the_agent(self):
        self._cli("sleep 3; echo fertig")
        self.agent._monitor_job = lambda *_args: threading.Event().wait()
        self._start()
        self._running_pid()
        agent = self._successor()
        read, reads, broken, watched = agent._read_job, [], [True], []

        def once(job_id):
            reads.append(job_id)
            if broken and len(reads) > 1:
                raise OSError(5, "Input/output error")
            return read(job_id)

        watch = agent._watch_job
        agent._read_job = once
        agent._watch_job = lambda *args: (watched.append(args), watch(*args))
        starting = threading.Thread(target=agent.adopt_jobs, daemon=True)
        starting.start()
        starting.join(3)
        self.assertFalse(starting.is_alive())
        broken.clear()
        self.assertEqual(self._wait()["state"], "DONE")
        self.assertEqual(len(watched), 1)

    def test_a_pipe_instead_of_the_state_does_not_hold_up_the_agent(self):
        folder = self.agent._job_dir("job-pipe-0001")
        folder.mkdir(parents=True)
        os.mkfifo(folder / "state.json")
        starting = threading.Thread(target=self.agent.adopt_jobs, daemon=True)
        starting.start()
        starting.join(3)
        self.assertFalse(starting.is_alive())

    def test_a_missing_or_broken_state_after_a_restart_ends_the_job(self):
        def bind_socket(state):
            state.unlink()
            os.mknod(state, stat.S_IFSOCK | 0o600)  # bind() scheitert im KI-Lauf an der Sandbox und an langen Pfaden.

        cases = (Path.unlink, lambda state: state.write_text("{"), lambda state: state.write_text('{"state": "RUNNING"}'),
                 lambda state: (state.unlink(), state.symlink_to("/proc/self/environ")),
                 lambda state: state.write_text("{}"), lambda state: state.write_text(json.dumps({"job_id": state.parent.name})),
                 lambda state: state.write_text(json.dumps({"job_id": state.parent.name, "state": "DONE", "started_at": 1})),
                 lambda state: state.write_text(json.dumps({"job_id": state.parent.name, "state": "RUNNING",
                                                           "started_at": 1, "timeout_sec": 60})),
                 bind_socket, lambda state: shutil.rmtree(state.parent))
        for number, damage in enumerate(cases):
            with self.subTest(number):
                job_id = f"job-kaputt-{number}"
                self._cli("env -i setsid -f sleep 600 > /dev/null 2>&1; sleep 600")
                self.agent._monitor_job = lambda *_args: threading.Event().wait()
                self._start(job_id=job_id)
                pid = self._running_pid(job_id)
                while len(self.agent._session_pids(pid)) < 3:
                    time.sleep(0.05)
                agent = self._successor()
                damage(agent._job_dir(job_id) / "state.json")
                agent.adopt_jobs()
                self.agent = agent
                self.assertEqual(self._wait(job_id)["outcome"], "ERROR")
                self.assertEqual(agent._session_pids(pid), [])
                self.assertEqual(self._start(job_id=job_id)["state"], "DONE")
        self.assertEqual(self.counter.read_text().count("x"), len(cases))

    def test_what_lies_in_the_folder_before_the_start_is_replaced(self):
        self._cli("cat")
        foreign = self.tmp / "fremd"
        foreign.write_text("bleibt")
        build = self.agent.build_cli_spec

        def planted(data):
            folder = self.agent._job_dir("job-00000001")
            os.mkfifo(folder / "stdin")
            os.mkfifo(folder / "err")
            (folder / "out").symlink_to(foreign)
            return {**build(data), "stdin": "Eingabe"}

        self.agent.build_cli_spec = planted
        self._start()
        self.assertEqual(self._wait()["output"], "Eingabe")
        self.assertEqual(foreign.read_text(), "bleibt")

    def test_a_pipe_as_idle_counter_does_not_hold_up_the_agent(self):
        os.mkfifo(self.agent.STATE_FILE)
        for call in (self.agent.reset_idle_minutes, self.agent.read_idle_minutes):
            waiting = threading.Thread(target=call, daemon=True)
            waiting.start()
            waiting.join(3)
            self.assertFalse(waiting.is_alive())

    def test_reports_behind_a_link_are_not_collected(self):
        secret = self.tmp / "geheim"
        secret.mkdir()
        (secret / "a.md").write_text("geheim")
        reports = self.tmp / "checkout" / "berichte"
        reports.parent.mkdir()
        reports.symlink_to(secret)
        self.assertEqual(self.agent.collect_check_reports(reports), [])
        reports.unlink()
        reports.mkdir()
        (reports / "b.md").write_text("gut")
        (reports / "c.md").symlink_to(secret / "a.md")
        self.assertEqual([report["name"] for report in self.agent.collect_check_reports(reports)], ["b.md"])

    def test_an_unreadable_state_never_starts_a_job_twice(self):
        self._cli("echo einmal")
        self._start()
        self._wait()
        broken = self._unreadable(self.agent)
        for call in (self._start, lambda: self.agent.job_view("job-00000001"), lambda: self.agent.cancel_job("job-00000001")):
            with self.assertRaises(OSError):
                call()
        broken.clear()
        self.assertEqual(self._start()["outcome"], "OK")
        self.assertEqual(self.counter.read_text().count("x"), 1)

    def test_a_job_that_cannot_be_ended_still_counts_as_active(self):
        """Seine Hülle ist fort, ein Nachkomme lebt noch (TW-856). Erst mit dem Ende ist der Worker frei (TW-826)."""
        self.agent._job_dir("job-stuck-0001").mkdir(parents=True)
        running = {"job_id": "job-stuck-0001", "state": "RUNNING", "started_at": 1, "timeout_sec": 60, "pid": 999999999, "pid_start": 1}
        self.agent._write_job("job-stuck-0001", running)
        self.assertEqual(self.agent._read_job("job-stuck-0001"), running)
        self.assertEqual(self.agent._active_job_ids(), {"job-stuck-0001"})
        self.agent._write_job("job-stuck-0001", {**running, "state": "DONE", "finished_at": 2, "success": False, "outcome": "TIMEOUT"})
        self.assertEqual(self.agent._active_job_ids(), set())

    def test_a_job_with_an_unreadable_state_is_adopted_later(self):
        self._cli("sleep 3; echo fertig")
        self.agent._monitor_job = lambda *_args: threading.Event().wait()
        self._start()
        self._running_pid()
        agent = self._successor()
        broken = self._unreadable(agent)
        agent.adopt_jobs()
        self.assertIn("job-00000001", agent._active_job_ids())
        broken.clear()
        self.assertEqual(self._wait()["output"], "fertig")

    def test_a_reboot_completes_a_cancel_that_could_not_be_finished(self):
        self.agent._job_dir("job-lost-0003").mkdir(parents=True)
        self.agent._write_job("job-lost-0003", {
            "job_id": "job-lost-0003", "state": "RUNNING", "pid": 999999, "pid_start": 1, "cancel_requested": True,
            "stopping": "CANCELLED", "started_at": time.time() - 30, "timeout_sec": 600, "parser": "plain",
        })
        self.agent.adopt_jobs()
        self.assertEqual(self._wait("job-lost-0003")["outcome"], "CANCELLED")

    def test_a_job_that_cannot_be_ended_stays_running_and_blocks_no_other(self):
        self._cli("sleep 600")
        self._start()
        pid = self._running_pid()
        while len(self.agent._session_pids(pid)) < 3:  # Hülle, Shell, sleep
            time.sleep(0.05)
        stuck = set(self.agent._session_pids(pid)) - {pid}
        real = self.agent._signal_process

        def blocked(target, started, sig):
            if target not in stuck:
                real(target, started, sig)

        self.agent._signal_process = blocked
        began = time.time()
        view = self.agent.cancel_job("job-00000001")
        self.assertLess(time.time() - began, 15)
        self.assertEqual(view["state"], "RUNNING")
        self._cli("echo frei")
        self._start(job_id="job-00000002")
        self.assertEqual(self._wait("job-00000002", seconds=10)["output"], "frei")
        self.assertEqual(self.agent.job_view("job-00000001")["state"], "RUNNING")
        stuck.clear()
        self.assertEqual(self._wait()["outcome"], "CANCELLED")
        self.assertEqual(self.agent._session_pids(pid), [])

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
