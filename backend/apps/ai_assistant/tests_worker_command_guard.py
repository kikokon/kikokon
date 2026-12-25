"""TW-506: Schutzgeländer gegen Befehle außerhalb des eigenen Task-Worktrees."""
import importlib.util
import io
import json
import os
from unittest import mock
import tempfile
from pathlib import Path

from django.test import SimpleTestCase, TestCase
from config.private_markers import private_only

REPO_ROOT = Path(__file__).resolve().parents[3]
GUARD = REPO_ROOT / "scripts/imac-worker/command-guard.py"


def load_guard():
    spec = importlib.util.spec_from_file_location("tw_command_guard", GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@private_only("scripts/imac-worker")
class CommandGuardTests(SimpleTestCase):
    def setUp(self):
        self.guard = load_guard()
        # Das Testverzeichnis liegt selbst unter /tmp: nur die Caches im Home bleiben Standard.
        self.guard.DEFAULT_WRITE_ROOTS = tuple(r for r in self.guard.DEFAULT_WRITE_ROOTS if not r.endswith("tmp"))
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.worktree = self.home / "repos/.kikokon-worktrees/kikokon-tw-506"
        (self.worktree / "backend").mkdir(parents=True)
        (self.home / "repos/kikokon/backend").mkdir(parents=True)
        self.incidents = Path(self.tmp.name) / "incidents.jsonl"
        self.env = {
            "TW_GUARD": "1", "TW_GUARD_WORKTREE": str(self.worktree), "HOME": str(self.home),
            "TW_GUARD_INCIDENTS": str(self.incidents),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, command, cwd=None, tool="Bash", env=None, **tool_input):
        payload = {"tool_name": tool, "tool_input": {"command": command, **tool_input} if command else tool_input,
                   "cwd": str(cwd or self.worktree)}
        out, err = io.StringIO(), io.StringIO()
        code = self.guard.main(stdin=io.StringIO(json.dumps(payload)), stdout=out, stderr=err,
                               env={**self.env, **(env or {})})
        return code, out.getvalue(), err.getvalue()

    def assertBlocked(self, command, rule=None, **kwargs):
        code, out, err = self.run_hook(command, **kwargs)
        self.assertEqual(code, 2, f"nicht gesperrt: {command!r}")
        decision = json.loads(out)
        self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(decision["decision"], "deny")
        self.assertIn("Schutzgeländer", err)
        if rule:
            self.assertIn(f"({rule})", err)
        return err

    def assertAllowed(self, command, **kwargs):
        code, out, err = self.run_hook(command, **kwargs)
        self.assertEqual((code, err), (0, ""), f"fälschlich gesperrt: {command!r}")
        self.assertEqual(json.loads(out), {})

    def test_broken_heredoc_from_incident_tw499_is_blocked(self):
        # Kaputter Heredoc: das Ende-Zeichen fehlt, die README-Zeilen laufen als Befehle.
        command = (
            "cat > README.md <<'EOF\n"
            "## Demo\n"
            "Demodaten laden:\n"
            "docker exec kikokon-backend python manage.py seed_demo\n"
            "Stack starten:\n"
            "docker compose up -d\n"
        )
        err = self.assertBlocked(command)
        self.assertIn("kikokon-backend", err)
        for line in ("docker exec kikokon-backend python manage.py seed_demo", "docker compose up -d"):
            with self.subTest(line=line):
                self.assertBlocked(line)
        incidents = [json.loads(line) for line in self.incidents.read_text().splitlines()]
        self.assertEqual(len(incidents), 3)
        self.assertEqual({i["kind"] for i in incidents}, {"COMMAND_BLOCKED"})
        self.assertEqual(incidents[1]["rule"], "container-foreign")
        self.assertEqual(incidents[2]["rule"], "compose-without-project")
        self.assertIn("seed_demo", incidents[1]["command"])
        self.assertEqual(incidents[1]["tool"], "Bash")

    def test_foreign_container_commands_are_blocked(self):
        for command in (
            "docker run --rm --name kikokon-backend img",
            "podman exec -it kikokon-db psql",
            "sudo docker restart kikokon-backend",
            "cd backend && docker stop tw-preview-be-kikokon-tw-499",
            "bash -c 'docker rm -f kikokon-backend'",
            "echo $(docker exec kikokon-backend python manage.py migrate)",
            "docker compose -p kikokon down",
            "COMPOSE_PROJECT_NAME=kikokon docker compose restart",
            "docker-compose -f other.yml up",
            "docker -H tcp://10.0.0.1:2375 ps",
            "docker run -v /home/runner/repos/kikokon:/app img",
            "docker run -v /var/run/docker.sock:/var/run/docker.sock img",
            "docker run -v kikokon_pgdata:/var/lib/postgresql/data postgres",
            "docker run --privileged img",
            "docker system prune -af",
            "docker volume rm kikokon_pgdata",
            "docker container rm kikokon-backend",
        ):
            with self.subTest(command=command):
                self.assertBlocked(command)

    def test_manage_py_outside_worktree_or_against_foreign_db_is_blocked(self):
        self.assertBlocked(f"cd {self.home}/repos/kikokon/backend && python manage.py migrate",
                           "manage-py-outside-worktree")
        self.assertBlocked("DATABASE_URL=postgres://localhost:5432/x python manage.py seed_demo",
                           "manage-py-foreign-db")

    def test_writes_outside_worktree_are_blocked(self):
        for command in (
            f"echo x > {self.home}/repos/kikokon/README.md",
            f"rm -rf {self.home}/repos/kikokon",
            "cp settings.py ~/.bashrc",
            f"git -C {self.home}/repos/kikokon reset --hard",
            f"sed -i s/a/b/ {self.home}/repos/kikokon/x.py",
            f"python3 -m x | tee {self.home}/repos/kikokon/out.txt",
        ):
            with self.subTest(command=command):
                self.assertBlocked(command, "write-outside-worktree")
        code, _, err = self.run_hook("", tool="Write", file_path=f"{self.home}/repos/kikokon/a.py", content="x")
        self.assertEqual(code, 2)
        self.assertIn("write-outside-worktree", err)

    def test_normal_run_commands_are_allowed(self):
        for command in (
            "git status && git diff --stat && git add -A && git commit -m 'feat: x'",
            "git push origin ai/tw-506",
            "cd backend && python manage.py check && python manage.py test",
            "cd frontend && npm run verify 2>&1 | tail -20",
            "npm ci --no-audit > ~/.cache/npm.log 2>&1",
            "docker exec -t tw-preview-be-kikokon-tw-506 ls",
            "pytest -q > /dev/null",
            "mkdir -p backend/apps/x && touch backend/apps/x/__init__.py",
            f"git -C {self.home}/repos/kikokon log --oneline -3",
            "docker ps --format '{{.Names}}'",
            "docker logs kikokon-backend --tail 50",
            "docker inspect kikokon-backend",
            "docker build -t kikokon-tw-506-test backend",
            "docker run --rm --name kikokon-tw-506-test -v ./backend:/app img pytest",
            "docker exec tw-preview-be-kikokon-tw-506 python manage.py showmigrations",
            "docker compose -p kikokon-tw-506 up -d && docker compose -p kikokon-tw-506 down",
            "docker compose ps",
            "grep -rn 'docker exec' docs/",
            "rg 'manage.py seed_demo' backend",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command)
        self.assertFalse(self.incidents.exists())
        code, _, _ = self.run_hook("", tool="Edit", file_path=str(self.worktree / "backend/x.py"))
        self.assertEqual(code, 0)

    def test_configured_container_patterns_and_write_paths(self):
        env = {"TW_GUARD_ALLOW_CONTAINERS": "testdb-{slug}\nshared-cache", "TW_GUARD_WRITE_PATHS": "/opt/cache"}
        self.assertAllowed("docker exec testdb-kikokon-tw-506 psql", env=env)
        self.assertAllowed("docker restart shared-cache", env=env)
        self.assertAllowed("touch /opt/cache/x", env=env)
        self.assertBlocked("docker exec testdb-kikokon-tw-499 psql", env=env)

    def test_run_temp_directories_stay_writable(self):
        home = "/home/tw-guard-test"
        ctx = load_guard().Context(f"{home}/repos/.kikokon-worktrees/x", env={"HOME": home, "TMPDIR": "/run/user/1000"})
        for path in ("/tmp/npm.log", "/var/tmp/x", "/run/user/1000/x", "/dev/null", f"{home}/.cache/pip/x"):
            with self.subTest(path=path):
                self.assertTrue(ctx.writable(path))
        self.assertFalse(ctx.writable(f"{home}/.bashrc"))
        self.assertFalse(ctx.writable(f"{home}/repos/kikokon/x"))

    def test_path_shim_blocks_foreign_containers_and_runs_allowed_commands(self):
        import subprocess

        real = Path(self.tmp.name) / "realbin"
        shims = Path(self.tmp.name) / "guard-bin"
        real.mkdir()
        shims.mkdir()
        (real / "docker").write_text('#!/bin/sh\necho "REAL $*"\n')
        (real / "docker").chmod(0o755)
        (shims / "docker").symlink_to(GUARD)
        env = {**self.env, "PATH": f"{shims}:{real}:/usr/bin:/bin"}

        def docker(*args, **extra):
            return subprocess.run(["docker", *args], cwd=self.worktree, env={**env, **extra},
                                  capture_output=True, text=True, timeout=30)

        blocked = docker("exec", "kikokon-backend", "python", "manage.py", "seed_demo")
        self.assertEqual(blocked.returncode, 126)
        self.assertIn("Schutzgeländer", blocked.stderr)
        self.assertNotIn("REAL", blocked.stdout)
        self.assertEqual(json.loads(self.incidents.read_text())["tool"], "docker")
        allowed = docker("ps", "-a")
        self.assertEqual((allowed.returncode, allowed.stdout), (0, "REAL ps -a\n"))
        self.assertEqual(docker("exec", "kikokon-backend", "true", TW_GUARD="").stdout, "REAL exec kikokon-backend true\n")

    def test_guard_is_inactive_without_marker(self):
        code, out, _ = self.run_hook("docker exec kikokon-backend true", env={"TW_GUARD": ""})
        self.assertEqual((code, json.loads(out)), (0, {}))

    def test_agy_and_codex_payload_shapes(self):
        guard = self.guard
        blocked = guard.evaluate({"toolName": "run_command", "toolInput": {"CommandLine": "docker compose up"},
                                  "cwd": str(self.worktree)}, self.env)
        self.assertEqual(blocked.rule, "compose-without-project")
        blocked = guard.evaluate({"tool_name": "shell", "tool_input": {"command": ["docker", "exec", "x", "ls"]},
                                  "cwd": str(self.worktree)}, self.env)
        self.assertEqual(blocked.rule, "container-foreign")
        self.assertIsNone(guard.evaluate({"tool_name": "Bash", "tool_input": {"command": "git status"}}, self.env))


class CommandGuardBackendTests(TestCase):
    """Backend: Konfiguration aus SystemSettings, Prompt-Regel und Zwischenfälle im Lauf-Ergebnis."""
    AWAKE = {"is_awake": True, "capabilities": ["jobs", "idle_exit", "command_guard"]}

    def _execute(self, prompt="Hallo", status=None, done=None):
        from unittest.mock import MagicMock, patch
        import requests
        from apps.ai_assistant import worker_service as worker_module
        from apps.ai_assistant.worker_service import WorkerService

        response = MagicMock(status_code=202)
        response.json.return_value = done or {"state": "DONE", "outcome": "OK", "success": True, "output": "x"}
        with patch.object(WorkerService, "resolve_cli_profile", lambda self, cli, purpose: ({"adapter": cli}, cli, None)), \
                patch.object(WorkerService, "get_status", return_value=status or self.AWAKE), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.post.return_value = response
            result = WorkerService().execute_cli("claude", prompt, timeout_sec=60)
        return req.post.call_args.kwargs["json"], result

    def test_guard_settings_and_shell_rule_are_sent_to_the_worker(self):
        from apps.ai_assistant.worker_service import WORKER_SHELL_RULE
        from apps.system_settings.models import SystemSettings

        settings = SystemSettings.get_solo()
        settings.worker_command_guard_allowed_containers = "testdb-{slug}\n\n  shared-cache  "
        settings.worker_command_guard_write_paths = "/opt/cache"
        settings.save()
        body, _ = self._execute()
        self.assertEqual(body["command_guard"], {
            "enabled": True, "allowed_containers": ["testdb-{slug}", "shared-cache"], "write_paths": ["/opt/cache"],
        })
        self.assertIn(WORKER_SHELL_RULE, body["prompt"])
        self.assertIn("Heredoc", WORKER_SHELL_RULE)
        settings.worker_command_guard_enabled = False
        settings.save()
        body, _ = self._execute(prompt=f"Hallo\n\n{WORKER_SHELL_RULE}")
        self.assertFalse(body["command_guard"]["enabled"])
        self.assertEqual(body["prompt"].count(WORKER_SHELL_RULE), 1)  # nie doppelt

    def test_old_agent_without_guard_capability_gets_no_guard_field(self):
        body, _ = self._execute(status={"is_awake": True, "capabilities": ["jobs"]})
        self.assertNotIn("command_guard", body)

    def test_incidents_are_part_of_the_run_result(self):
        incident = {"kind": "COMMAND_BLOCKED", "rule": "container-foreign", "reason": "fremd",
                    "tool": "Bash", "command": "docker exec x true", "at": 1.0}
        _, result = self._execute(done={"state": "DONE", "outcome": "OK", "success": True, "output": "x",
                                        "incidents": [incident, "kaputt"]})
        self.assertEqual(result["incidents"], [incident])

    def test_incident_steps_for_the_run(self):
        from apps.ai_assistant.worker_service import incident_steps

        steps = incident_steps([{"kind": "COMMAND_BLOCKED", "rule": "container-foreign", "reason": "fremd",
                                 "tool": "Bash", "command": "docker exec x true"}])
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["type"], "WARNING")
        self.assertEqual(steps[0]["code"], "COMMAND_BLOCKED")
        self.assertIn("docker exec x true", steps[0]["detail"])
        self.assertEqual(steps[0]["incident"]["rule"], "container-foreign")

    def test_finished_run_lists_blocked_commands_as_steps(self):
        from unittest.mock import patch
        from apps.ai_assistant import router as ai_router
        from apps.ai_assistant.models import AgentExecutionRun
        from apps.projects.models import Project
        from apps.tasks.models import Task

        project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        task = Task.objects.create(title="Eins", project=project)
        run = AgentExecutionRun.objects.create(title="Lauf", status="PENDING", model_name="worker-claude-cli",
                                               skill_used="none", summary="", task=task)
        res = {"success": True, "output": "fertig", "cli_outcome": "OK", "exit_code": 0, "duration_ms": 10,
               "incidents": [{"kind": "COMMAND_BLOCKED", "rule": "compose-without-project", "reason": "ohne -p",
                              "tool": "Bash", "command": "docker compose up"}]}
        ctx = {"task_id": str(task.id), "cli": "claude", "timeout_sec": 900, "post_process": None, "actor": "",
               "repo_override": "/home/runner/tw", "implementation": False, "write_run": False}
        with patch.object(ai_router.TaskWorktreeService, "get_worktree_status", return_value={"exists": False}):
            ai_router._finish_worker_run(run.id, res, ctx)
        run.refresh_from_db()
        blocked = [s for s in run.steps if s.get("code") == "COMMAND_BLOCKED"]
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0]["incident"]["command"], "docker compose up")
        self.assertEqual(blocked[0]["step_index"], run.steps.index(blocked[0]) + 1)
        self.assertEqual(run.status, "SUCCESS")  # ein gesperrter Befehl lässt den Lauf nicht scheitern


@private_only("scripts/imac-worker")
class WorkerAgentGuardTests(SimpleTestCase):
    """Worker-Agent: hängt den Hook an jede CLI, setzt Shims in den PATH und meldet Zwischenfälle."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("worker_agent_guard", REPO_ROOT / "scripts/imac-worker/imac-worker-agent.py")
        self.agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.agent)
        self.agent._tw_preview_routes = None
        self.tmp = tempfile.TemporaryDirectory()
        self.agent.GUARD_BIN = str(GUARD)
        self.agent.GUARD_SHIM_DIR = Path(self.tmp.name) / "guard-bin"

    def tearDown(self):
        self.tmp.cleanup()

    def spec(self, cli, **data):
        return self.agent.build_cli_spec({"cli": cli, "prompt": "Hallo", "read_only": False, **data})

    def test_every_cli_gets_the_guard(self):
        guard = {"enabled": True, "allowed_containers": ["testdb-{slug}"], "write_paths": ["/opt/cache"]}
        for cli in ("claude", "codex", "agy", "gemini"):
            with self.subTest(cli=cli):
                spec = self.spec(cli, command_guard=guard)
                env = spec["env"]
                self.assertEqual(env["TW_GUARD"], "1")
                self.assertEqual(env["TW_GUARD_ALLOW_CONTAINERS"], "testdb-{slug}")
                self.assertEqual(env["TW_GUARD_WRITE_PATHS"], "/opt/cache")
                self.assertTrue(env["PATH"].startswith(str(self.agent.GUARD_SHIM_DIR) + ":"))
        self.assertTrue(os.path.samefile(self.agent.GUARD_SHIM_DIR / "docker", GUARD))
        claude = self.spec("claude")["cmd"]
        settings = json.loads(claude[claude.index("--settings") + 1])
        hook = settings["hooks"]["PreToolUse"][0]
        self.assertEqual(hook["matcher"], "*")
        self.assertIn(str(GUARD), hook["hooks"][0]["command"])
        codex = self.spec("codex")["cmd"]
        self.assertIn("features.hooks=true", codex)
        self.assertIn("--dangerously-bypass-hook-trust", codex)
        self.assertTrue(any(a.startswith("hooks.PreToolUse=") and str(GUARD) in a for a in codex))
        self.assertLess(codex.index("exec"), codex.index("--dangerously-bypass-hook-trust"))

    def test_guard_can_be_disabled_per_installation(self):
        spec = self.spec("claude", command_guard={"enabled": False})
        self.assertNotIn("TW_GUARD", spec["env"])
        self.assertNotIn("--settings", spec["cmd"])

    def test_missing_guard_installation_does_not_break_the_run(self):
        self.agent.GUARD_BIN = str(Path(self.tmp.name) / "fehlt.py")
        spec = self.spec("claude")
        self.assertNotIn("--settings", spec["cmd"])
        self.assertNotIn("TW_GUARD", spec["env"])

    def test_finished_job_reports_incidents(self):
        jobs = Path(self.tmp.name) / "jobs"
        self.agent.JOBS_DIR = jobs
        job = jobs / "a1b2c3d4e5f6"
        job.mkdir(parents=True)
        (job / "out").write_text("fertig")
        (job / "err").write_text("")
        (job / "incidents.jsonl").write_text(
            json.dumps({"kind": "COMMAND_BLOCKED", "rule": "container-foreign", "command": "docker exec x"})
            + "\nkaputt\n")
        self.agent._write_job("a1b2c3d4e5f6", {"job_id": "a1b2c3d4e5f6", "state": "RUNNING", "parser": "plain", "started_at": 0})
        with mock.patch.object(self.agent, "reset_idle_minutes"):
            state = self.agent._finish_job("a1b2c3d4e5f6", "OK", 0)
        self.assertEqual([i["rule"] for i in state["incidents"]], ["container-foreign"])
        self.assertEqual(self.agent.job_view("a1b2c3d4e5f6")["incidents"], state["incidents"])
        self.assertIn("command_guard", self.agent.CAPABILITIES)


@private_only("scripts/install-worker-agent.sh", "scripts/imac-worker")
class GuardInstallationTests(SimpleTestCase):
    def test_root_installer_ships_the_guard(self):
        spec = importlib.util.spec_from_file_location("worker_files_guard", REPO_ROOT / "scripts/imac-worker/install-worker-files.py")
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        self.assertEqual(installer.BIN_FILES["tw-command-guard.py"], "scripts/imac-worker/command-guard.py")
        self.assertEqual(GUARD.read_text().splitlines()[0], "#!/usr/bin/python3 -I")

    def test_agy_hooks_keep_existing_entries_and_add_the_guard(self):
        import subprocess

        source = (REPO_ROOT / "scripts/install-worker-agent.sh").read_text()
        snippet = source.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hooks.json"
            path.write_text(json.dumps({"eigener-hook": {"Stop": []}}))
            for _ in range(2):
                result = subprocess.run(
                    ["python3", "-", str(path), "/usr/local/bin/tw-agy-auto-archive-hook.py", "/usr/local/bin/tw-command-guard.py"],
                    input=snippet, capture_output=True, text=True, check=True)
            self.assertIn("unverändert", result.stdout)  # idempotent
            config = json.loads(path.read_text())
        self.assertIn("eigener-hook", config)
        guard = config["kikokon-command-guard"]["PreToolUse"][0]["command"]
        self.assertIn('[ "$TW_GUARD" = "1" ]', guard)
        self.assertIn("/usr/bin/python3 -I /usr/local/bin/tw-command-guard.py", guard)
        self.assertIn("Stop", config["kikokon-auto-archive"])
