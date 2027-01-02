"""TW-558: Prüfaufgaben – lesender Checkout statt /tmp, freigegebene Prüfbefehle, git-status-Prüfung, BLOCKED-Halt."""
import base64
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import skipUnless
from unittest import mock
from unittest.mock import MagicMock, Mock, patch

from django.test import SimpleTestCase, TestCase, override_settings
from config.private_markers import private_only

from apps.ai_assistant import automation, release_automation, router as ai_router
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, ReleaseAutomationRun
from apps.ai_assistant.run_outcome import classify_run
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskAttachment

REPO_ROOT = Path(__file__).resolve().parents[3]
GUARD_PATH = REPO_ROOT / "scripts/imac-worker/command-guard.py"
AGENT_PATH = REPO_ROOT / "scripts/imac-worker/imac-worker-agent.py"

DEFAULT_ALLOWED = (
    "npm run audit:ui\n"
    "npm run verify\n"
    "manage.py check\n"
    "manage.py test"
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _init_git_repo(repo: Path, branch: str = "main", with_origin: bool = False):
    repo.mkdir(parents=True, exist_ok=True)
    for args in (
        ["init", "-b", branch],
        ["config", "user.name", "Test"],
        ["config", "user.email", "test@example.org"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# Test\n", encoding="utf-8")
    (repo / "frontend").mkdir()
    (repo / "frontend" / "package.json").write_text('{"name":"fe"}\n', encoding="utf-8")
    (repo / "backend").mkdir()
    (repo / "backend" / "manage.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    if with_origin:
        bare = repo.parent / f"{repo.name}-origin.git"
        subprocess.run(["git", "clone", "--bare", str(repo), str(bare)], check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "fetch", "origin"], cwd=repo, check=True, capture_output=True)
        return bare
    return None


@private_only("scripts/imac-worker")
class CommandGuardCheckModeTests(SimpleTestCase):
    """TDD: Befehls-Freigabe und Ablehnung nicht freigegebener Befehle im Prüfmodus."""

    def setUp(self):
        self.guard = _load_module("tw_guard_check_mode", GUARD_PATH)
        self.guard.DEFAULT_WRITE_ROOTS = tuple(r for r in self.guard.DEFAULT_WRITE_ROOTS if not r.endswith("tmp"))
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.checkout = self.home / "repos/.kikokon-checkouts/kikokon-check-abc123"
        (self.checkout / "backend").mkdir(parents=True)
        (self.checkout / "frontend").mkdir(parents=True)
        (self.checkout / ".kikokon/reports/ui-audit/screenshots").mkdir(parents=True)
        self.incidents = Path(self.tmp.name) / "incidents.jsonl"
        self.env = {
            "TW_GUARD": "1",
            "TW_GUARD_MODE": "check",
            "TW_GUARD_WORKTREE": str(self.checkout),
            "TW_GUARD_ALLOWED_COMMANDS": DEFAULT_ALLOWED,
            "HOME": str(self.home),
            "TW_GUARD_INCIDENTS": str(self.incidents),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, command, cwd=None, tool="Bash", env=None, **tool_input):
        payload = {
            "tool_name": tool,
            "tool_input": {"command": command, **tool_input} if command else tool_input,
            "cwd": str(cwd or self.checkout),
        }
        out, err = io.StringIO(), io.StringIO()
        code = self.guard.main(
            stdin=io.StringIO(json.dumps(payload)),
            stdout=out,
            stderr=err,
            env={**self.env, **(env or {})},
        )
        return code, out.getvalue(), err.getvalue()

    def assertAllowed(self, command, **kwargs):
        code, out, err = self.run_hook(command, **kwargs)
        self.assertEqual((code, err), (0, ""), f"fälschlich gesperrt: {command!r}")
        self.assertEqual(json.loads(out), {})

    def assertBlocked(self, command, rule=None, **kwargs):
        code, out, err = self.run_hook(command, **kwargs)
        self.assertEqual(code, 2, f"nicht gesperrt: {command!r}")
        decision = json.loads(out)
        self.assertEqual(decision["decision"], "deny")
        if rule:
            self.assertIn(f"({rule})", err)
        return err

    def test_approved_npm_verify_accepts_absolute_shim_path(self):
        npm = Path(self.tmp.name) / "check-bin" / "npm"
        self.assertAllowed(f"{npm} --prefix frontend run verify")

    def test_approved_check_commands_are_allowed(self):
        for command in (
            "cd frontend && npm run audit:ui",
            "cd frontend && npm run audit:ui -- --pages /,/inbox,/tasks --widths 375,390",
            "cd frontend && npm run audit:ui -- --pages=/tasks --widths=375",
            "UI_AUDIT_PAGES=/tasks UI_AUDIT_WIDTHS=375 npm --prefix frontend run audit:ui",
            "cd frontend && npm run verify",
            "cd frontend && npm run verify 2>&1 | tail -50",
            "cd backend && python manage.py check",
            "cd backend && python3 manage.py check && python3 manage.py test",
            "cd backend && /home/runner/.cache/kikokon/venvs/py-123/bin/python manage.py test apps.tasks.tests_check_tasks",
            "python backend/manage.py check",
            "bash -lc 'cd backend && python manage.py test apps.tasks.tests_check_tasks'",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command)

    def test_read_only_inspection_and_tools_are_allowed_in_check_mode(self):
        for command in (
            "ls -la frontend/",
            "cat README.md | head -20",
            "rg 'audit:ui' frontend/package.json",
            "grep -rn 'PRUEFUNG' backend/apps/",
            "find frontend/src -name '*.tsx'",
            "git status --porcelain",
            "git log -n 5 --oneline",
            "git show HEAD --stat",
            "sed -n '1,40p' backend/manage.py",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command)
        for tool in ("Read", "Grep", "Glob", "read_file", "grep_search", "find_by_name", "list_dir"):
            with self.subTest(tool=tool):
                code, out, err = self.run_hook("", tool=tool, file_path=str(self.checkout / "README.md"))
                self.assertEqual((code, err, json.loads(out)), (0, "", {}))

    def test_disallowed_commands_and_write_tools_are_rejected(self):
        for command in (
            "rm -rf frontend",
            "touch new-file.txt",
            "mkdir -p foo/bar",
            "echo hacked > README.md",
            "cd frontend && npm run build",
            "cd frontend && npm install evil-pkg",
            "cd backend && python manage.py migrate",
            "cd backend && python manage.py seed_demo",
            "cd backend && python manage.py shell -c 'print(1)'",
            "git commit --allow-empty -m 'x'",
            "git checkout -b evil",
            "git reset --hard HEAD~1",
            "curl https://example.com",
            "python3 -c 'open(\"x\",\"w\").write(\"1\")'",
            "docker ps",
            "docker exec kikokon-backend ls",
            "cd frontend && npm run verify && rm -rf backend",
            "UI_AUDIT_OUT=docs/ui-audit npm --prefix frontend run audit:ui",
            "find . -name '*.py' -delete",
            "sed -i 's/a/b/' README.md",
            "bash -lc 'rm -rf frontend'",
            "cd /etc && ls",
        ):
            with self.subTest(command=command):
                self.assertBlocked(command)
        for tool in ("Write", "Edit", "MultiEdit", "write_file", "edit_file", "replace_file_content"):
            with self.subTest(tool=tool):
                self.assertBlocked("", tool=tool, rule="check-write-forbidden", file_path=str(self.checkout / "README.md"))

    def test_allowed_commands_come_from_configuration_not_hardcoded(self):
        # Entfernt man npm run verify aus der Einstellung, wird es abgelehnt; ergänzt man pytest, darf es laufen.
        custom_env = {"TW_GUARD_ALLOWED_COMMANDS": "pytest\nmanage.py check"}
        self.assertAllowed("pytest -q", env=custom_env)
        self.assertAllowed("cd backend && python manage.py check", env=custom_env)
        self.assertBlocked("cd frontend && npm run verify", env=custom_env)
        self.assertBlocked("cd frontend && npm run audit:ui", env=custom_env)
        self.assertBlocked("cd backend && python manage.py test", env=custom_env)

    def test_only_the_report_folder_variables_may_be_queried(self):
        for allowed in ("printenv TW_CHECK_REPORT_DIR", "printenv UI_AUDIT_OUT", "printenv TW_CHECK_REPORT_DIR UI_AUDIT_OUT"):
            self.assertAllowed(allowed)
            self.assertAllowed(f"bash -lc '{allowed}'")
        for blocked in (
            "printenv", "printenv PATH", "printenv UI_AUDIT_OUT ANTHROPIC_API_KEY", "printenv -0", "printenv --null UI_AUDIT_OUT",
            "printenv UI_AUDIT_OUT; printenv", "printenv UI_AUDIT_OUT && printenv HOME", "printenv UI_AUDIT_OUT > x.txt",
            "printenv $(cat x)", "printenv\nUI_AUDIT_OUT", "env", "env -0", "env | grep TOKEN", "bash -c env", "timeout 5 env", "cat /proc/self/environ",
            "tr '\\0' '\\n' < /proc/self/environ",
        ):
            with self.subTest(command=blocked):
                self.assertBlocked(blocked)
        self.assertAllowed("env ls")

    def test_playwright_docker_shim_allowed_for_audit_ui_in_check_mode_only(self):
        real = Path(self.tmp.name) / "realbin"
        shims = Path(self.tmp.name) / "guard-bin"
        real.mkdir()
        shims.mkdir()
        (real / "docker").write_text('#!/bin/sh\necho "REAL $*"\n', encoding="utf-8")
        (real / "docker").chmod(0o755)
        (shims / "docker").symlink_to(GUARD_PATH)
        env = {**self.env, "PATH": f"{shims}:{real}:/usr/bin:/bin"}
        shots = self.checkout / ".kikokon/reports/ui-audit/screenshots"
        work = Path(self.tmp.name) / "audit-work"
        work.mkdir()
        env["TMPDIR"] = str(self.tmp.name)
        allowed = subprocess.run(
            [
                "docker", "run", "--rm", "--network", "host", "--user", "1000:1000", "-e", "HOME=/tmp",
                "-v", "/home/runner/opt/tw-browser:/tw:ro",
                "-v", f"{self.checkout}/scripts/ui-audit:/audit:ro",
                "-v", f"{shots}:/shots",
                "-v", f"{work}:/work",
                "mcr.microsoft.com/playwright:v1.49.1-jammy",
                "node", "/audit/browser-audit.mjs",
            ],
            cwd=self.checkout, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertIn("REAL run --rm", allowed.stdout)
        # Beliebige andere Container-Aufrufe über den Shim bleiben gesperrt!
        blocked = subprocess.run(
            ["docker", "run", "--rm", "--network", "host", "alpine", "sh", "-c", "id"],
            cwd=self.checkout, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(blocked.returncode, 126)

    def test_real_audit_container_call_passes_in_check_and_implementation_mode(self):
        """Führt den Docker-Abschnitt aus run.sh über den Shim aus: ohne Netz, nur mit dem Arbeitsordner."""
        script = (REPO_ROOT / "scripts/ui-audit/run.sh").read_text(encoding="utf-8")
        start = script.index('if [ "$mode" = docker ]; then\n')
        section = script[start:script.index("\nelse\n", start)] + "\nfi\n"
        base = Path(self.tmp.name)
        real, shims, job_tmp = base / "realbin", base / "guard-bin", base / "job-tmp"
        for folder in (real, shims, job_tmp / "work", base / "tools/playwright", base / "tools/playwright-core",
                       self.checkout / "scripts/ui-audit"):
            folder.mkdir(parents=True)
        # Ersatz für docker: gibt die Argumente aus und legt ein Bild ab, das run.sh danach kopiert
        (real / "docker").write_text(
            '#!/bin/sh\necho "REAL $*"\n: > "$WORK_DIR/shots/start-375.jpg"\n', encoding="utf-8")
        (real / "docker").chmod(0o755)
        (shims / "docker").symlink_to(GUARD_PATH)
        (self.checkout / "scripts/ui-audit/browser-audit.mjs").write_text("", encoding="utf-8")
        (self.checkout / "patterns.txt").write_text("", encoding="utf-8")
        out = self.checkout / ".kikokon/reports/ui-audit"
        prelude = (
            f'set -euo pipefail\nmode=docker\nwork="{job_tmp}/work"\nhere="{self.checkout}/scripts/ui-audit"\n'
            f'out="{out}"\npw_module="{base}/tools/playwright"\npatterns="{self.checkout}/patterns.txt"\n'
            'front_port=18080\nroutes=[]\nimage=mcr.microsoft.com/playwright:v1.49.1-jammy\n'
        )
        for mode in ("check", ""):
            with self.subTest(mode=mode or "umsetzung"):
                env = {**self.env, "TW_GUARD_MODE": mode, "TMPDIR": str(job_tmp), "WORK_DIR": f"{job_tmp}/work",
                       "PATH": f"{shims}:{real}:/usr/bin:/bin"}
                done = subprocess.run(["bash", "-c", prelude + section], cwd=self.checkout, env=env,
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("REAL run --rm --network none", done.stdout)
                self.assertNotIn("host", done.stdout.replace("http://127.0.0.1", ""))
                self.assertEqual(done.stdout.count(" -v "), 1)
                self.assertTrue((out / "screenshots/start-375.jpg").exists())
                (out / "screenshots/start-375.jpg").unlink()
        self.assertFalse(self.incidents.exists())


@private_only("scripts/imac-worker/imac-worker-agent.py")
class WorkerCheckCheckoutTests(SimpleTestCase):
    """TDD: Frischer lesender Checkout statt /tmp, prepare_check_env, git-status-Prüfung, Berichte, Aufräumen."""

    def setUp(self):
        self.agent = _load_module("worker_agent_tw558", AGENT_PATH)
        self.agent._tw_preview_routes = None
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repos"
        self.repo = self.root / "kikokon"
        self.bare = _init_git_repo(self.repo, branch="main", with_origin=True)
        self.agent.ALLOWED_REPO_ROOTS = (str(self.root),)
        self.agent.JOBS_DIR = Path(self.tmp.name) / "jobs"
        self.agent.GUARD_BIN = str(GUARD_PATH)
        self.agent.GUARD_SHIM_DIR = Path(self.tmp.name) / "guard-bin"
        self.agent.AGY_HOOKS_JSON = Path(self.tmp.name) / "hooks.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_prepare_check_checkout_creates_detached_checkout_of_target_branch_outside_tmp_and_main(self):
        # Neuer Commit auf origin/main nach erstem Clone
        other = Path(self.tmp.name) / "other"
        subprocess.run(["git", "clone", str(self.bare), str(other)], check=True, capture_output=True)
        for args in (["config", "user.name", "Test"], ["config", "user.email", "test@example.org"]):
            subprocess.run(["git", *args], cwd=other, check=True, capture_output=True)
        (other / "NEU.txt").write_text("aktueller stand\n", encoding="utf-8")
        subprocess.run(["git", "add", "NEU.txt"], cwd=other, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "neu"], cwd=other, check=True, capture_output=True)
        subprocess.run(["git", "push", "origin", "main"], cwd=other, check=True, capture_output=True)

        checkout = self.agent.prepare_check_checkout(str(self.repo), "run12345", base_branch="main")
        self.addCleanup(lambda: self.agent._cleanup_check_checkout(self.repo, checkout))
        self.assertTrue(checkout.is_dir())
        self.assertNotEqual(str(checkout), "/tmp")
        self.assertEqual(checkout.parent, self.root / ".kikokon-checkouts")
        self.assertNotEqual(checkout.resolve(), self.repo.resolve())
        self.assertTrue(self.agent.in_check_checkout(str(checkout)))
        self.assertFalse(self.agent.in_task_worktree(str(checkout)))
        # Aktueller Stand von origin/main liegt im Checkout vor, während Haupt-Clone unberührt bleibt
        self.assertTrue((checkout / "NEU.txt").is_file())
        self.assertFalse((self.repo / "NEU.txt").exists())

    def test_cli_specs_in_check_checkout_use_checkout_cwd_guard_and_check_env(self):
        checkout = self.agent.prepare_check_checkout(str(self.repo), "spec1234", base_branch="main")
        self.addCleanup(lambda: self.agent._cleanup_check_checkout(self.repo, checkout))
        self.agent._tw_preview_routes = Mock()
        self.agent._tw_preview_routes.prepare_check_env.return_value = (
            {"PATH": "/cached/venv/bin:/usr/bin:/bin"}, ["Python-venv bereit"]
        )
        allowed = ["npm run audit:ui", "npm run verify", "manage.py check", "manage.py test"]
        for cli in ("claude", "agy", "codex"):
            with self.subTest(cli=cli):
                spec = self.agent.build_cli_spec({
                    "cli": cli,
                    "prompt": "Prüfe UI",
                    "read_only": True,
                    "repo_path": str(self.repo),
                    "cwd": str(checkout),
                    "check_checkout": True,
                    "check_allowed_commands": allowed,
                })
                self.assertEqual(spec["cwd"], str(checkout))
                self.assertNotEqual(spec["cwd"], "/tmp")
                self.assertFalse(spec["writes"])
                self.assertEqual(spec["env"]["TW_GUARD"], "1")
                self.assertEqual(spec["env"]["TW_GUARD_MODE"], "check")
                self.assertEqual(spec["env"]["TW_GUARD_ALLOWED_COMMANDS"], "\n".join(allowed))
                self.assertIn(".kikokon/reports/ui-audit", spec["env"]["UI_AUDIT_OUT"])
                self.assertIn("/cached/venv/bin", spec["env"]["PATH"])
                prompt_text = spec["stdin"] if cli == "codex" else spec["cmd"][-1]
                self.assertNotIn("Rufe KEINE Dateisystem- oder Shell-Tools", prompt_text)
                self.assertIn("Python-venv bereit", prompt_text)
                # Im Prüfmodus mit freigegebenen Befehlen kein reiner Plan-Modus (sonst keine Shell möglich)
                self.assertNotIn("plan", spec["cmd"])
                if cli == "codex":
                    self.assertIn("--cd", spec["cmd"])
                    self.assertIn(str(checkout), spec["cmd"])
                    self.assertIn("--approve-for-me", spec["cmd"])
                    self.assertNotIn("read-only", spec["cmd"])

    def test_check_without_job_tmp_never_installs_in_checkout(self):
        checkout = self.agent.prepare_check_checkout(str(self.repo), "notmp123", base_branch="main")
        self.addCleanup(self.agent._cleanup_check_checkout, self.repo, checkout)
        routes = _load_module("tw_check_routes", REPO_ROOT / "scripts/imac_worker_preview_routes.py")
        self.agent._tw_preview_routes = routes
        with patch.object(routes, "_python_shim", return_value=None), \
             patch.object(routes.shutil, "which", return_value="/usr/bin/npm"), \
             patch.object(routes, "subprocess") as processes:
            self.agent.build_cli_spec({
                "cli": "claude", "prompt": "Prüfen", "read_only": True, "repo_path": str(self.repo),
                "cwd": str(checkout), "check_checkout": True, "check_allowed_commands": ["npm run verify"],
            })
        # Nur die lesende Suche nach Cargo.lock ist erlaubt, keine Installation
        self.assertTrue(all(call.args[0][:2] == ["git", "ls-files"] for call in processes.run.call_args_list))

    @skipUnless(shutil.which("npm") and (REPO_ROOT / "frontend/node_modules/typescript/bin/tsc").is_file(),
                "npm und TypeScript für den Integrationstest erforderlich")
    def test_check_dependencies_stay_outside_checkout(self):
        checkout = self.agent.prepare_check_checkout(str(self.repo), "deps1234", base_branch="main")
        self.addCleanup(self.agent._cleanup_check_checkout, self.repo, checkout)
        frontend = checkout / "frontend"
        (frontend / "package.json").write_text(json.dumps({
            "name": "fe", "scripts": {"verify": "tsc --noEmit"},
        }), encoding="utf-8")
        (frontend / "tsconfig.json").write_text('{"compilerOptions":{"moduleResolution":"node"}}', encoding="utf-8")
        (frontend / "index.ts").write_text('import { value } from "probe"; const n: number = value;', encoding="utf-8")
        (frontend / "package-lock.json").write_text(json.dumps({
            "name": "fe", "lockfileVersion": 3, "packages": {"": {"name": "fe"}},
        }), encoding="utf-8")
        lock = checkout / "backend/requirements.lock"
        lock.write_text("Django==5.2\n", encoding="utf-8")
        before = set(checkout.rglob("*"))
        routes = _load_module("tw_check_routes", REPO_ROOT / "scripts/imac_worker_preview_routes.py")
        self.agent._tw_preview_routes = routes
        job_tmp = self.agent._job_tmp_dir("deps1234")

        def install(cmd, *, cwd, **kwargs):
            env = {**os.environ, "npm_config_offline": "true", "npm_config_cache": str(job_tmp / "npm-cache")}
            result = subprocess.run(cmd, cwd=cwd, env=env, **kwargs)
            self.assertEqual(result.returncode, 0, result.stderr)
            modules = Path(cwd) / "node_modules"
            (modules / "probe").mkdir(parents=True)
            (modules / "probe/index.d.ts").write_text("export const value: number;", encoding="utf-8")
            (modules / ".bin").mkdir()
            (modules / ".bin/tsc").symlink_to(REPO_ROOT / "frontend/node_modules/typescript/bin/tsc")
            return result

        with patch.object(routes, "_python_env", return_value=(job_tmp / "venv/bin", "Python-venv bereit")) as python, \
             patch.object(routes, "_python_shim", return_value=None), \
             patch.object(routes.shutil, "which", return_value="/usr/bin/npm"), \
             patch.object(routes, "subprocess", DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired) as processes:
            npm = processes.run
            npm.side_effect = install
            spec = self.agent.build_cli_spec({
                "cli": "claude", "prompt": "Prüfen", "read_only": True, "repo_path": str(self.repo),
                "cwd": str(checkout), "check_checkout": True, "check_allowed_commands": ["npm run verify", "tsc --noEmit"],
            }, tmp_dir=job_tmp)
        self.assertEqual(set(checkout.rglob("*")), before)
        python.assert_called_once_with(lock)
        self.assertIn(str(job_tmp / "venv/bin"), spec["env"]["PATH"].split(os.pathsep))
        self.assertEqual(npm.call_args.args[0][:3], ["npm", "ci", "--ignore-scripts"])
        self.assertTrue(Path(npm.call_args.kwargs["cwd"]).is_relative_to(job_tmp))
        self.assertTrue(Path(spec["env"]["KIKOKON_DATA_DIR"]).is_relative_to(job_tmp))
        for cmd, cwd in ((["npm", "run", "verify"], frontend),
                         (["npm", "--prefix", "frontend", "run", "verify"], checkout),
                         (["tsc", "--noEmit"], frontend)):
            result = subprocess.run(cmd, cwd=cwd, env=spec["env"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(set(checkout.rglob("*")), before)

    def test_cli_specs_in_check_checkout_fall_back_to_plan_mode_without_allowed_commands(self):
        checkout = self.agent.prepare_check_checkout(str(self.repo), "noallow1", base_branch="main")
        self.addCleanup(lambda: self.agent._cleanup_check_checkout(self.repo, checkout))
        for cli, expected_flag in (("claude", "plan"), ("agy", "plan"), ("codex", "read-only")):
            with self.subTest(cli=cli):
                spec = self.agent.build_cli_spec({
                    "cli": cli,
                    "prompt": "Nur lesen",
                    "read_only": True,
                    "repo_path": str(self.repo),
                    "cwd": str(checkout),
                    "check_checkout": True,
                    "check_allowed_commands": [],
                })
                self.assertEqual(spec["cwd"], str(checkout))
                self.assertIn(expected_flag, spec["cmd"])
                self.assertFalse(spec["writes"])

    def test_finish_job_detects_modified_tracked_files_as_incident_and_cleans_up(self):
        checkout = self.agent.prepare_check_checkout(str(self.repo), "dirty123", base_branch="main")
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, check=True, capture_output=True, text=True).stdout.strip()
        (checkout / "README.md").write_text("manipuliert!\n", encoding="utf-8")
        job_id = "dirtyjob1234"
        jdir = self.agent.JOBS_DIR / job_id
        jdir.mkdir(parents=True)
        (jdir / "out").write_text("Bericht ok", encoding="utf-8")
        (jdir / "err").write_text("", encoding="utf-8")
        self.agent._write_job(job_id, {
            "job_id": job_id, "state": "RUNNING", "parser": "plain", "started_at": 0, "timeout_sec": 60,
            "cwd": str(checkout), "writes": False, "check_checkout_path": str(checkout),
            "check_repo_path": str(self.repo), "check_base_head": head,
            "check_report_dir": str(checkout / ".kikokon/reports"),
        })
        with patch.object(self.agent, "reset_idle_minutes"):
            state = self.agent._finish_job(job_id, "OK", 0)
        self.assertTrue(state["check_dirty"])
        self.assertEqual(self.agent.job_view(job_id)["check_commit"], head)
        self.assertIn("README.md", state["changed_files"])
        self.assertTrue(any(i.get("kind") == "CHECK_REPO_MODIFIED" for i in state["incidents"]))
        # Checkout wurde nach der Prüfung entfernt
        self.assertFalse(checkout.exists())

    def test_finish_job_allows_ignored_reports_and_collects_them_without_incident(self):
        checkout = self.agent.prepare_check_checkout(str(self.repo), "rep12345", base_branch="main")
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, check=True, capture_output=True, text=True).stdout.strip()
        report_dir = checkout / ".kikokon/reports/ui-audit"
        (report_dir / "screenshots").mkdir(parents=True, exist_ok=True)
        (report_dir / "BERICHT.md").write_text("# UI-Audit\nKeine Fehler.\n", encoding="utf-8")
        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        (report_dir / "screenshots" / "tasks-375.png").write_bytes(png_bytes)
        job_id = "cleanjob1234"
        jdir = self.agent.JOBS_DIR / job_id
        jdir.mkdir(parents=True)
        (jdir / "out").write_text("Prüfung bestanden.", encoding="utf-8")
        (jdir / "err").write_text("", encoding="utf-8")
        self.agent._write_job(job_id, {
            "job_id": job_id, "state": "RUNNING", "parser": "plain", "started_at": 0, "timeout_sec": 60,
            "cwd": str(checkout), "writes": False, "check_checkout_path": str(checkout),
            "check_repo_path": str(self.repo), "check_base_head": head,
            "check_report_dir": str(checkout / ".kikokon/reports"),
        })
        with patch.object(self.agent, "reset_idle_minutes"):
            state = self.agent._finish_job(job_id, "OK", 0)
        self.assertFalse(state["check_dirty"])
        self.assertEqual(state["incidents"], [])
        names = [r["name"] for r in state["check_reports"]]
        self.assertIn("ui-audit/BERICHT.md", names)
        self.assertIn("ui-audit/screenshots/tasks-375.png", names)
        self.assertFalse(checkout.exists())

    def test_start_job_end_to_end_runs_in_fresh_checkout_and_cleans_up(self):
        import time

        fake_cli = Path(self.tmp.name) / "fake-claude"
        fake_cli.write_text(
            "#!/bin/sh\n"
            "mkdir -p \"$UI_AUDIT_OUT\"\n"
            "echo \"# Bericht aus $PWD\" > \"$UI_AUDIT_OUT/BERICHT.md\"\n"
            "printf '{\"type\":\"result\",\"result\":\"Geprüft in %s\"}\\n' \"$PWD\"\n",
            encoding="utf-8",
        )
        fake_cli.chmod(0o755)
        self.agent.CLI_BINARIES = {**self.agent.CLI_BINARIES, "claude": str(fake_cli)}
        self.agent.JOB_POLL_SEC = 0.05
        with patch.object(self.agent, "reset_idle_minutes"):
            started = self.agent.start_job({
                "job_id": "e2echeck1234",
                "cli": "claude",
                "prompt": "Prüfe Repo",
                "read_only": True,
                "repo_path": str(self.repo),
                "cwd": str(self.repo),
                "check_checkout": True,
                "base_branch": "main",
                "check_allowed_commands": ["npm run audit:ui"],
            })
            self.assertEqual(started["job_id"], "e2echeck1234")
            deadline = time.time() + 10
            view = started
            while view.get("state") == "RUNNING" and time.time() < deadline:
                time.sleep(0.05)
                view = self.agent.job_view("e2echeck1234")
        self.assertEqual(view["state"], "DONE", view)
        self.assertTrue(view["success"], view)
        expected_checkout = self.root / ".kikokon-checkouts" / "kikokon-check-e2echeck1234"
        self.assertEqual(view["output"].strip(), f"Geprüft in {expected_checkout}")
        self.assertNotEqual(view["output"].strip(), "Geprüft in /tmp")
        self.assertFalse(view.get("check_dirty"))
        self.assertEqual([r["name"] for r in view.get("check_reports", [])], ["ui-audit/BERICHT.md"])
        self.assertFalse(expected_checkout.exists())


class CheckTaskBackendIntegrationTests(TestCase):
    """TDD: SystemSettings, WorkerService-Payload, BLOCKED-Erkennung, Dirty-Zwischenfall, Berichte am Task."""

    def setUp(self):
        self.project = Project.objects.create(name="KIKokon", repo_path="/home/runner/repos/kikokon")
        self.release = ProjectRelease.objects.create(
            project=self.project, title="R1", version="1.0", target_branch="main"
        )
        self.check = Task.objects.create(
            title="UI-Prüfung", project=self.project, status="IN_PROGRESS",
            release=self.release, task_kind="PRUEFUNG",
        )

    def test_system_settings_exposes_and_updates_check_allowed_commands(self):
        from config import write_protection

        admin_token = write_protection.create_token("Check-Admin", created_by="admin", role="ADMIN")["token"]
        cfg = SystemSettings.get_solo()
        for cmd in ("npm run audit:ui", "npm run verify", "manage.py check", "manage.py test"):
            self.assertIn(cmd, cfg.worker_check_allowed_commands)
        res = self.client.put(
            "/api/v1/settings/",
            data=json.dumps({"worker_check_allowed_commands": "npm run audit:ui\npytest"}),
            content_type="application/json",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["worker_check_allowed_commands"], "npm run audit:ui\npytest")

    def test_worker_service_sends_check_checkout_and_allowed_commands_for_check_task(self):
        import requests
        from apps.ai_assistant import worker_service as worker_module
        from apps.ai_assistant.worker_service import WorkerService

        cfg = SystemSettings.get_solo()
        cfg.worker_check_allowed_commands = "npm run audit:ui\nmanage.py check"
        cfg.save()

        awake = {
            "is_awake": True,
            "capabilities": ["jobs", "idle_exit", "read_only", "command_guard", "check_checkout"],
        }
        response = MagicMock(status_code=202)
        response.json.return_value = {"state": "DONE", "outcome": "OK", "success": True, "output": "Alles ok."}
        with patch.object(WorkerService, "resolve_cli_profile", lambda self, cli, purpose: ({"adapter": cli}, cli, None)), \
                patch.object(WorkerService, "get_status", return_value=awake), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.post.return_value = response
            WorkerService().execute_cli("agy", "Prüfe UI", task=self.check, cwd="/home/runner/repos/kikokon")

        body = req.post.call_args.kwargs["json"]
        self.assertTrue(body["read_only"])
        self.assertTrue(body["check_checkout"])
        self.assertEqual(body["base_branch"], "main")
        self.assertEqual(body["check_allowed_commands"], ["npm run audit:ui", "manage.py check"])

    def test_worker_without_a_fresh_checkout_gets_no_check_task(self):
        from apps.ai_assistant.worker_service import WorkerService

        awake = {"is_awake": True, "capabilities": ["jobs", "idle_exit", "read_only", "command_guard"]}
        with patch.object(WorkerService, "resolve_cli_profile", lambda self, cli, purpose: ({"adapter": cli}, cli, None)), \
                patch.object(WorkerService, "get_status", return_value=awake), \
                patch.object(WorkerService, "start_job") as start:
            result = WorkerService().execute_cli("agy", "Prüfe UI", task=self.check, cwd="/home/runner/repos/kikokon")
        start.assert_not_called()
        self.assertFalse(result["success"])
        self.assertIn("check_checkout", result["error"])

    def test_report_names_the_commit_that_was_read(self):
        from apps.ai_assistant.worker_service import WorkerService
        from apps.collaboration.models import Comment

        commit = "0123456789abcdef0123456789abcdef01234567"
        # Ohne nachgewiesenen Stand ist die Prüfung nichts wert, sobald der Worker einen eigenen Ordner anlegen sollte.
        for reported, required, status in (
            (commit, True, "SUCCESS"), ("kein Commit\n**x**", True, "FAILED"), (None, True, "FAILED"), (None, False, "SUCCESS"),
            # Vor dem Update gestarteter Lauf: Die Angabe fehlt im gespeicherten Auftrag.
            (None, None, "FAILED"), (commit, None, "SUCCESS"),
        ):
            with self.subTest(reported=str(reported), required=required):
                Comment.objects.filter(task=self.check).delete()
                run = AgentExecutionRun.objects.create(
                    title="Prüfung", status="PENDING", model_name="worker-agy", skill_used="none", summary="", task=self.check,
                )
                result = WorkerService.job_result({"success": True, "output": "Alles ok.", "check_commit": reported}, "agy")
                with patch.object(ai_router.TaskWorktreeService, "get_worktree_status"):
                    ai_router._finish_worker_run(run.id, {**result, "cli_outcome": "OK"}, {
                        "task_id": str(self.check.id), "cli": "agy", "post_process": None, "actor": "",
                        "repo_override": "/home/runner/repos/kikokon", "implementation": False, "write_run": False,
                        "cwd": "/home/runner/repos/kikokon", **({} if required is None else {"check_checkout": required}),
                    })
                run.refresh_from_db()
                self.assertEqual(run.status, status)
                steps = [step["detail"] for step in run.steps if step["title"] == "Geprüfter Stand"]
                self.assertEqual(steps, [f"Commit {commit}"] if reported == commit else [])
                comments = [comment.content for comment in Comment.objects.filter(task=self.check)]
                self.assertEqual(len(comments), status == "SUCCESS")
                self.assertEqual(any(f"Geprüfter Commit: `{commit}`" in text for text in comments), reported == commit)
                unknown = [step for step in run.steps if step["title"] == "Geprüfter Stand unbekannt"]
                self.assertEqual(len(unknown), status == "FAILED")

    def test_blocked_check_report_does_not_end_as_success_and_halts_automation(self):
        from apps.ai_assistant.check_tasks import detect_blocked_check_report

        self.assertIsNotNone(detect_blocked_check_report("Status: BLOCKED\nfrontend/ fehlt."))
        self.assertIsNotNone(detect_blocked_check_report("## Befund\n**BLOCKED**: npm run audit:ui konnte nicht laufen."))
        self.assertIsNotNone(detect_blocked_check_report("Die Prüfung konnte nicht durchgeführt werden."))
        self.assertIsNone(detect_blocked_check_report("Alles geprüft, kein Blocker gefunden. Status: OK."))
        self.assertIsNone(detect_blocked_check_report("Die Funktion prüft `VERDICT: BLOCKED` korrekt. Alle Tests grün."))

        verdict = classify_run(
            ok=True, cli_outcome="OK", output="Status: BLOCKED – `npm run audit:ui` fehlgeschlagen.",
            write_run=False, has_changes=None, check_run=True,
        )
        self.assertNotEqual(verdict["status"], "SUCCESS")
        self.assertEqual(verdict["cli_outcome"], "BLOCKIERT")

        run = AgentExecutionRun.objects.create(
            title="Prüfung", status="PENDING", model_name="worker-agy", skill_used="none", summary="", task=self.check,
        )
        ctx = {
            "task_id": str(self.check.id), "cli": "agy", "post_process": None, "actor": "",
            "repo_override": "/home/runner/repos/kikokon", "implementation": False, "write_run": False,
        }
        with patch.object(ai_router.TaskWorktreeService, "get_worktree_status") as wt:
            ai_router._finish_worker_run(run.id, {
                "success": True, "output": "Status: BLOCKED\nfrontend/ fehlt.", "cli_outcome": "OK",
            }, ctx)
        wt.assert_not_called()
        run.refresh_from_db()
        self.assertNotEqual(run.status, "SUCCESS")
        self.assertEqual(run.cli_outcome, "BLOCKIERT")

        auto = AutomationRun.objects.create(task=self.check, step="EVALUATE", execution_run=run)
        with patch("apps.ai_assistant.automation.run_in_background"):
            automation.advance(auto.id)
        auto.refresh_from_db()
        self.assertEqual(auto.state, "HALTED")
        self.assertEqual(auto.halt_code, "CHECK_BLOCKED")
        self.assertIn("BLOCKED", auto.halt_reason)

        # Release-Lauf spiegelt CHECK_BLOCKED statt TASK_UNSETTLED
        rel_run = ReleaseAutomationRun.objects.create(
            release=self.release, current_task=self.check, current_run=auto,
        )
        with patch("apps.ai_assistant.release_automation.notifications.emit"):
            release_automation.step(rel_run)
        rel_run.refresh_from_db()
        self.assertEqual(rel_run.state, "HALTED")
        self.assertEqual(rel_run.halt_code, "CHECK_BLOCKED")

    def test_dirty_check_checkout_records_incident_and_halts_automation(self):
        run = AgentExecutionRun.objects.create(
            title="Prüfung", status="PENDING", model_name="worker-claude", skill_used="none", summary="", task=self.check,
        )
        ctx = {
            "task_id": str(self.check.id), "cli": "claude", "post_process": None, "actor": "",
            "repo_override": "/home/runner/repos/kikokon", "implementation": False, "write_run": False,
        }
        ai_router._finish_worker_run(run.id, {
            "success": True,
            "output": "Prüfung abgeschlossen.",
            "cli_outcome": "OK",
            "check_dirty": True,
            "changed_files": ["README.md"],
            "changed_files_count": 1,
            "incidents": [{
                "kind": "CHECK_REPO_MODIFIED", "rule": "check-repo-dirty",
                "reason": "Prüfaufgabe hat Dateien im Checkout verändert (1 Datei(en)): README.md",
                "tool": "git", "command": "README.md",
            }],
        }, ctx)
        run.refresh_from_db()
        self.assertNotEqual(run.status, "SUCCESS")
        self.assertTrue(run.incidents)
        self.assertEqual(run.incidents[0]["rule"], "check-repo-dirty")
        auto = AutomationRun.objects.create(task=self.check, step="EVALUATE", execution_run=run)
        with patch("apps.ai_assistant.automation.run_in_background"):
            automation.advance(auto.id)
        auto.refresh_from_db()
        self.assertEqual((auto.state, auto.halt_code), ("HALTED", "INCIDENT"))

    def test_ignored_check_reports_are_saved_as_comment_and_attachment(self):
        png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        with tempfile.TemporaryDirectory() as tmp_data, override_settings(DATA_DIR=Path(tmp_data)):
            run = AgentExecutionRun.objects.create(
                title="Prüfung", status="PENDING", model_name="worker-agy", skill_used="none", summary="", task=self.check,
            )
            ctx = {
                "task_id": str(self.check.id), "cli": "agy", "post_process": None, "actor": "",
                "repo_override": "/home/runner/repos/kikokon", "implementation": False, "write_run": False,
            }
            ai_router._finish_worker_run(run.id, {
                "success": True,
                "output": "UI-Prüfung ohne Auffälligkeiten.",
                "cli_outcome": "OK",
                "check_reports": [
                    {"name": "ui-audit/BERICHT.md", "kind": "text", "content_type": "text/markdown", "content": "# Audit\nAlles ok."},
                    {"name": "ui-audit/screenshots/tasks-375.png", "kind": "image", "content_type": "image/png", "data_b64": png_b64},
                ],
            }, ctx)
            atts = list(TaskAttachment.objects.filter(task=self.check))
            self.assertEqual(len(atts), 1)
            self.assertEqual(atts[0].filename, "tasks-375.png")
            self.assertTrue((Path(tmp_data) / "attachments" / atts[0].stored_name).is_file())
            comments = list(Comment.objects.filter(task=self.check))
            self.assertTrue(any("ui-audit/BERICHT.md" in c.content and "# Audit" in c.content for c in comments))
