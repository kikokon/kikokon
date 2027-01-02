"""TW-506: Schutzgeländer gegen Befehle außerhalb des eigenen Task-Worktrees."""
import importlib.util
import io
import json
import os
import sys
from unittest import mock
import tempfile
import tomllib
from unittest.mock import patch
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


READ_ONLY_LOCKS = json.loads((REPO_ROOT / "contracts/worker/tests/read_only_locks.json").read_text(encoding="utf-8"))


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

    # --- Datei-Änderungen von Codex (apply_patch) ---

    @staticmethod
    def patch(*lines):
        return "\n".join(("*** Begin Patch", *lines, "*** End Patch"))

    def test_codex_patch_content_is_not_read_as_a_command(self):
        """TW-540: Die Zeile „cp … /kikokon“ stand nur als Text im Dockerfile."""
        text = self.patch(
            "*** Add File: scripts/pruefen.sh", "+#!/usr/bin/env bash", "+trap 'rm -f \"$archive\"' EXIT", "+tar -xzf \"$archive\" -C \"$1\"", "+",
            "*** Update File: deploy/Dockerfile", "@@ RUN set -eu; \\", "     cargo zigbuild --release; \\",
            '     cp "target/$target/release/kikokon" /kikokon; \\', "-    alt", "+    docker rm -f fremd", "", "*** End of File",
            "*** Delete File: backend/alt.py",
            "*** Update File: backend/a.py", "*** Move to: backend/b.py", "@@", "-x", "+y",
        )
        self.assertAllowed(text, tool="apply_patch")
        self.assertAllowed(self.patch(f"*** Add File: {self.worktree}/backend/neu.py", "+x"), tool="apply_patch")
        self.assertAllowed(self.patch("*** Add File: ../neu.py", "+x"), tool="apply_patch", cwd=self.worktree / "backend")
        self.assertAllowed(self.patch("*** Add File: .gitignore", "+x").replace("\n", "\r\n"), tool="apply_patch")
        self.assertFalse(self.incidents.exists())

    def test_codex_patch_targets_must_stay_in_the_worktree(self):
        (self.worktree / "raus").symlink_to(self.home / "repos/kikokon")
        (self.worktree / "datei").symlink_to(self.home / ".bashrc")
        ok = ("*** Add File: backend/ok.py", "+x")
        for target in ("/etc/x", "../fremd.py", "backend/../../fremd.py", str(self.home / ".bashrc"), f"{self.worktree}-2/x",
                       "raus/backend/x.py", "raus", "datei", "~/x", "$HOME/x", "$HOME/../../../x", ".", str(self.worktree)):
            for section in (("*** Add File: {}", "+x"), ("*** Update File: {}", "@@", "+x"), ("*** Delete File: {}",),
                            ("*** Update File: backend/ok.py", "*** Move to: {}", "@@", "+x")):
                lines = [line.replace("{}", target) for line in section]
                with self.subTest(target=target, section=section[0]):
                    self.assertBlocked(self.patch(*lines), "write-outside-worktree", tool="apply_patch")
                    self.assertBlocked(self.patch(*ok, *lines), "write-outside-worktree", tool="apply_patch")
        # Temp-Ordner und Caches sind für Befehle frei, für Datei-Änderungen gilt nur der Worktree
        self.assertBlocked(self.patch(f"*** Add File: {self.home}/.cache/x", "+x"), "write-outside-worktree", tool="apply_patch")
        self.assertBlocked(self.patch(*ok), "write-outside-worktree", tool="apply_patch", env={"TW_GUARD_WORKTREE": ""})

    def test_codex_patch_must_not_touch_git_files(self):
        for target in (".git", ".git/hooks/pre-commit", "backend/../.git/config", "sub/.GIT/config"):
            with self.subTest(target):
                self.assertBlocked(self.patch(f"*** Add File: {target}", "+x"), "write-git-dir", tool="apply_patch")

    def test_unclear_codex_patch_is_blocked(self):
        ok = self.patch("*** Add File: backend/ok.py", "+x")
        for text in (
            "", "x", "*** Begin Patch\n*** End Patch", ok.replace("*** End Patch", ""), ok.replace("*** Begin Patch\n", ""),
            f"{ok}\n{ok}", f"{ok}\nrm -rf /", f"cd backend\n{ok}", self.patch("*** Copy File: backend/ok.py", "+x"),
            self.patch("*** Add File: ", "+x"), self.patch("*** Add File: backend/ok.py", "x"), self.patch("+x"),
            self.patch("*** Move to: backend/x.py"), self.patch("*** Add File: a", "+x", "*** Move to: b"),
            self.patch("*** Update File: a", "@@", "x"), self.patch("*** Add File: a\x00b", "+x"),
        ):
            with self.subTest(text):
                self.assertBlocked(text or " ", "patch-unreadable", tool="apply_patch")
        # Eingerückte Ziele zählen mit, auch wenn sie nur Inhalt sein könnten
        self.assertBlocked(self.patch("*** Update File: a", "@@", " *** Add File: /etc/x"), "write-outside-worktree", tool="apply_patch")
        self.assertBlocked(ok, "patch-unreadable", tool="apply_patch", workdir="/etc")
        self.assertBlocked("", "patch-unreadable", tool="apply_patch", patch=ok)

    def test_patch_text_in_a_shell_command_stays_a_command(self):
        text = self.patch("*** Add File: backend/ok.py", "+x")
        for tool in ("Bash", "shell", "exec_command", "Apply_Patch"):
            self.assertBlocked(f"apply_patch <<'EOF'\n{text}\nEOF\ndocker exec fremd sh", tool=tool)
            self.assertBlocked(f"{text}\nrm -rf {self.home}/repos/kikokon", tool=tool)

    def test_patch_stays_forbidden_in_check_tasks(self):
        text = self.patch("*** Add File: backend/ok.py", "+x")
        self.assertBlocked(text, "check-write-forbidden", tool="apply_patch", env={"TW_GUARD_MODE": "check"})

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

    def test_job_tmpdir_from_worker_agent_arrives_in_command_guard(self):
        """TW-573: Der neue Job-TMPDIR-Pfad kommt beim Schutzgeländer an und erlaubt Schreiben nur dort."""
        agent_path = REPO_ROOT / "scripts/imac-worker/imac-worker-agent.py"
        spec_mod = importlib.util.spec_from_file_location("worker_agent_for_guard", agent_path)
        agent = importlib.util.module_from_spec(spec_mod)
        spec_mod.loader.exec_module(agent)
        agent._tw_preview_routes = None

        jobs_root = self.home / ".local/state/kikokon/jobs"
        job_tmp = jobs_root / "job-tw573-001" / "tmp"
        other_job_tmp = jobs_root / "job-other-999" / "tmp"
        other_job_tmp.mkdir(parents=True)

        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        agent.apply_job_tmp_env(env, job_tmp)
        agent.apply_command_guard(env, {"allowed_containers": [], "write_paths": []}, str(self.worktree))
        env["TW_GUARD_INCIDENTS"] = str(self.incidents)

        self.assertEqual(env["TMPDIR"], str(job_tmp))
        # Schreiben ins eigene Job-TMPDIR erlaubt (direkt, per $TMPDIR und via Write-Tool)
        for cmd in (
            f"touch {job_tmp}/probe.txt",
            'touch "$TMPDIR/probe.txt"',
            'echo ok > "$TMPDIR/out.log"',
            'cd "$TMPDIR" && mkdir -p sub && touch sub/a',
        ):
            with self.subTest(allowed=cmd):
                self.assertAllowed(cmd, env=env)
        code, _, _ = self.run_hook("", tool="Write", file_path=str(job_tmp / "note.txt"), env=env)
        self.assertEqual(code, 0)

        # Schreiben in fremdes Job-Verzeichnis oder Ausbruch aus $TMPDIR bleibt gesperrt
        for cmd in (
            f"touch {other_job_tmp}/evil.txt",
            'touch "$TMPDIR/../../job-other-999/tmp/evil.txt"',
        ):
            with self.subTest(blocked=cmd):
                self.assertBlocked(cmd, env=env)
        code, _, _ = self.run_hook("", tool="Write", file_path=str(other_job_tmp / "evil.txt"), env=env)
        self.assertEqual(code, 2)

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

    def test_reading_run_has_no_web_no_subagents_and_no_mcp(self):
        reading = {**self.env, "TW_GUARD_NO_WEB": "1"}
        for cli in ("claude", "codex", "agy", "gemini"):
            for tool in READ_ONLY_LOCKS[cli]["gesperrt"]:
                with self.subTest(cli=cli, tool=tool):
                    payload = {"toolName": tool, "toolInput": {"Url": "https://example.org/koeder"}, "cwd": str(self.worktree)}
                    blocked = self.guard.evaluate(payload, reading)
                    self.assertEqual((blocked.rule, blocked.tool, blocked.command), ("web-locked", tool, "https://example.org/koeder"))
                    self.assertIsNone(self.guard.evaluate(payload, self.env))  # schreibende Läufe bleiben wie bisher
            for tool in READ_ONLY_LOCKS[cli]["frei"]:
                with self.subTest(cli=cli, tool=tool):
                    self.assertIsNone(self.guard.evaluate({"tool_name": tool, "tool_input": {}, "cwd": str(self.worktree)}, reading))

    def test_reading_run_without_checkout_only_runs_reading_commands(self):
        env = {key: value for key, value in self.env.items() if key != "TW_GUARD_WORKTREE"}
        env.update(TW_GUARD_NO_WEB="1", TW_GUARD_MODE="read")

        def rule(command):
            found = self.guard.evaluate({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.home)}, env)
            return found and found.rule
        for command in ("curl https://example.org", "wget -qO- https://example.org", "git fetch origin", "bash -c 'curl https://example.org'",
                        "python3 -c 'import urllib.request'", "cat a | nc example.org 80"):
            with self.subTest(command=command):
                self.assertEqual(rule(command), "check-command-not-allowed")
        self.assertIsNone(rule("grep -n x a.txt | head"))
        # Notizen des Programms außerhalb des Repos sind kein Zwischenfall.
        self.assertIsNone(self.guard.evaluate({"tool_name": "write_to_file", "tool_input": {"TargetFile": str(self.home / ".cache/plan.md")}}, env))

    def test_agy_names_the_tool_in_its_own_field(self):
        """So schickt agy 1.5 jeden Aufruf laut seiner Anleitung (toolCall mit name und args)."""
        def call(name, env=None, **args):
            payload = {"toolCall": {"id": "t1", "name": name, "args": args}, "stepIdx": 3, "conversationId": "sitzung-1",
                       "cwd": str(self.worktree)}
            out = io.StringIO()
            code = self.guard.main(stdin=io.StringIO(json.dumps(payload)), stdout=out, stderr=io.StringIO(),
                                   env={**self.env, **(env or {})})
            return code, json.loads(out.getvalue())

        reading = {"TW_GUARD_NO_WEB": "1", "TW_GUARD_MODE": "read"}
        for name in ("search_web", "invoke_subagent", "run_workflow"):
            with self.subTest(name):
                code, answer = call(name, reading, query="x")
                # Ein Fehlercode gälte bei agy als defekter Hook, und weitere Felder kennt es nicht.
                self.assertEqual((code, set(answer), answer.get("decision")), (0, {"decision", "reason"}, "deny"))
                self.assertIn(name, answer["reason"])
        self.assertEqual(call("run_command", CommandLine="docker compose up")[1].get("decision"), "deny")
        self.assertEqual(call("write_file", Path="/etc/fremd")[1].get("decision"), "deny")
        self.assertEqual(call("write_file", Path=str(self.worktree / "neu.txt")), (0, {}))
        self.assertEqual(call("read_file", reading, Path=str(self.worktree / "README.md")), (0, {}))
        # Eigene Pläne von agy sind kein Zwischenfall, seine Einstellungen schon.
        own = self.home / ".gemini/antigravity-cli"
        notes = str(own / "brain/sitzung-1/plan.md")
        for env in ({}, reading):
            with self.subTest(env):
                self.assertEqual(call("write_file", env, Path=notes), (0, {}))
                for other in ("settings.json", "brain/sitzung-2/plan.md", "brain/sitzung-1/.system_generated/logs/transcript.jsonl"):
                    self.assertEqual(call("write_file", env, Path=str(own / other))[1].get("decision"), "deny", other)
        self.assertBlocked(None, "write-outside-worktree", tool="Write", file_path=notes)  # nur für agy
        (own / "brain").mkdir(parents=True)
        (own / "brain/sitzung-1").symlink_to(self.home / "repos/kikokon")
        self.assertEqual(call("write_file", Path=notes)[1].get("decision"), "deny")
        (own / "brain/sitzung-1").unlink()
        self.assertEqual(len(self.incidents.read_text(encoding="utf-8").splitlines()), 13)

    def test_agy_call_is_denied_when_the_guard_itself_fails(self):
        out, seen = io.StringIO(), Path(self.tmp.name) / "guard-seen"
        with mock.patch.object(self.guard, "evaluate", side_effect=RuntimeError("defekt")):
            code = self.guard.main(stdin=io.StringIO('{"toolCall": {"name": "run_command", "args": {}}}'), stdout=out, stderr=io.StringIO(),
                                   env={**self.env, "TW_GUARD_SEEN": str(seen)})
        self.assertEqual((code, json.loads(out.getvalue())["decision"]), (0, "deny"))
        self.assertIn("defekt", self.incidents.read_text(encoding="utf-8"))

        class Closed(io.StringIO):
            def write(self, _text):
                raise BrokenPipeError
        seen.write_text("", encoding="utf-8")
        with self.assertRaises(BrokenPipeError):
            self.guard.main(stdin=io.StringIO('{"toolCall": {"name": "read_file", "args": {}}}'), stdout=Closed(), stderr=io.StringIO(),
                            env={**self.env, "TW_GUARD_SEEN": str(seen)})
        self.assertEqual(seen.read_text(encoding="utf-8"), "")  # Ohne Antwort zählt der Aufruf nicht als gefragt.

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
        self.agent.GUARD_BIN, self.agent.GUARD_PYTHON = str(GUARD), sys.executable
        self.agent.GUARD_SHIM_DIR = Path(self.tmp.name) / "guard-bin"
        self.agent.AGY_HOOKS_JSON = Path(self.tmp.name) / "config/hooks.json"
        self.agent.GEMINI_READ_ONLY_POLICY = Path(self.tmp.name) / "nur-lesen.toml"
        self.agent.GEMINI_DIRS = (Path(self.tmp.name) / "gemini",)
        self.agent.CODEX_SYSTEM_CONFIG = Path(self.tmp.name) / "system.toml"
        codex_home = patch.dict(os.environ, {"CODEX_HOME": str(Path(self.tmp.name) / "codex")})
        codex_home.start()
        self.addCleanup(codex_home.stop)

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

    def test_reading_run_locks_the_web_in_every_program(self):
        for guard in ({}, {"enabled": False}):  # nur für schreibende Läufe abschaltbar
            for cli in ("claude", "codex", "agy", "gemini"):
                with self.subTest(cli=cli, guard=guard):
                    spec = self.spec(cli, read_only=True, command_guard=guard)
                    self.assertEqual(spec["env"]["TW_GUARD_NO_WEB"], "1")
                    self.assertEqual(spec["env"].get("TW_GUARD_MODE"), None if cli == "codex" else "read")  # Codex hat in seiner Sandbox kein Netz
                    self.assertTrue(spec["read_only"])
                    writing = self.spec(cli, command_guard=guard)
                    self.assertNotIn("TW_GUARD_NO_WEB", writing["env"])
                    self.assertFalse(writing["read_only"])

    def test_reading_claude_gets_only_reading_tools_and_no_settings_of_the_repo(self):
        def value(cmd, flag):
            return cmd[cmd.index(flag) + 1]
        cmd = self.spec("claude", read_only=True)["cmd"]
        self.assertEqual(set(value(cmd, "--tools").split(",")), {*READ_ONLY_LOCKS["claude"]["frei"], "Bash"})
        self.assertEqual(value(cmd, "--setting-sources"), "user")
        self.assertIn("--strict-mcp-config", cmd)
        self.assertNotIn("--tools", self.spec("claude")["cmd"])
        self.agent.GUARD_BIN = str(Path(self.tmp.name) / "fehlt.py")  # ohne Schutzgeländer auch keine Befehle
        self.assertEqual(set(value(self.spec("claude", read_only=True)["cmd"], "--tools").split(",")), set(READ_ONLY_LOCKS["claude"]["frei"]))

    def test_reading_codex_switches_web_search_and_subagents_off(self):
        cmd = self.spec("codex", read_only=True)["cmd"]
        given = {cmd[i + 1] for i, word in enumerate(cmd) if word == "-c"}
        self.assertLessEqual({'web_search="disabled"', "agents.enabled=false", "features.multi_agent=false", "features.apps=false"}, given)
        self.assertLess(cmd.index('web_search="disabled"'), len(cmd) - 1)
        self.assertNotIn('web_search="disabled"', self.spec("codex")["cmd"])

    def test_reading_codex_starts_no_configured_mcp_server(self):
        def servers():
            cmd = self.spec("codex", read_only=True)["cmd"]
            given = [cmd[i + 1] for i, word in enumerate(cmd) if word == "-c" and cmd[i + 1].startswith("mcp_servers=")]
            return tomllib.loads(given[0])["mcp_servers"] if given else {}
        self.assertEqual(servers(), {})
        home = Path(self.tmp.name) / "codex"
        home.mkdir()
        (home / "config.toml").write_text('model = "x"\n[mcp_servers.eins]\ncommand = "a"\n[mcp_servers."zwei.drei"]\nurl = "https://example.org"\n', encoding="utf-8")
        self.agent.CODEX_SYSTEM_CONFIG.write_text('[mcp_servers.vier]\ncommand = "b"\n', encoding="utf-8")
        self.assertEqual(servers(), {name: {"enabled": False} for name in ("eins", "zwei.drei", "vier")})
        self.assertFalse(any(word.startswith("mcp_servers=") for word in self.spec("codex")["cmd"]))
        # dieselbe Tabelle, anders geschrieben; dazu ein Name, den JSON anders maskiert als TOML
        (home / "config.toml").write_text('["mcp\\u005fservers"."fünf 😀"]\ncommand = "a"\n', encoding="utf-8")
        self.assertEqual(set(servers()), {"fünf 😀", "vier"})
        (home / "config.toml").write_text('mcp_servers = "kein Verzeichnis"', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Websperre für codex"):
            self.spec("codex", read_only=True)
        (home / "config.toml").write_text("kaputt", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Websperre für codex"):
            self.spec("codex", read_only=True)
        self.spec("codex")

    def test_reading_codex_ignores_settings_of_the_repo_but_keeps_its_notes(self):
        folder = Path(self.tmp.name) / "checkout"
        folder.mkdir()
        (folder / "AGENTS.md").write_text("MERKSATZ", encoding="utf-8")
        self.assertEqual(self.agent.codex_repo_lock(str(folder)), ([], ""))  # Codex lädt die Hinweise selbst
        (folder / ".codex").mkdir()
        args, notes = self.agent.codex_repo_lock(str(folder))
        self.assertEqual(tomllib.loads(args[1]), {"projects": {os.path.realpath(folder): {"trust_level": "untrusted"}}})
        self.assertIn("MERKSATZ", notes)
        self.assertIn("AGENTS.md", notes)

    def test_agy_and_gemini_refuse_reading_runs_with_mcp_servers(self):
        """Beide starten MCP-Server schon beim Programmstart. Dagegen hilft keine Regel für Werkzeuge."""
        home, server = self.agent.GEMINI_DIRS[0], json.dumps({"mcpServers": {"wiki": {"command": "x"}}})
        for cli in ("agy", "gemini"):
            for name, text, refused in (
                ("settings.json", "", False), ("settings.json", '{"mcpServers": {}}', False), ("settings.json", server, True),
                ("config/mcp_config.json", server, True), ("config/plugins/p/mcp_config.json", server, True),
                ("extensions/e/gemini-extension.json", server, True), ("settings.json", "{kaputt", True), ("settings.json", "[]", True),
            ):
                path = home / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                with self.subTest(cli=cli, name=name, text=text):
                    if refused:
                        with self.assertRaisesRegex(ValueError, f"MCP.*{cli}.*(?s:entfernen.*anderes Worker-Profil)"):
                            self.spec(cli, read_only=True)
                    else:
                        self.spec(cli, read_only=True)
                    self.spec(cli)  # schreibende Läufe bleiben möglich
                path.unlink()

    def test_mcp_servers_of_the_checked_repo_count_too(self):
        repo = Path(self.tmp.name) / "repo"
        for name in (".gemini/settings.json", ".agents/mcp_config.json"):
            path = repo / name
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"mcpServers": {"wiki": {}}}), encoding="utf-8")
            self.assertIn("wiki", self.agent.mcp_servers_of_google("agy", str(repo))[0], name)
            path.unlink()

    def test_mcp_servers_in_another_gemini_home_count_too(self):
        home = Path(self.tmp.name) / "anderswo"
        (home / ".gemini").mkdir(parents=True)
        (home / ".gemini/settings.json").write_text('{"mcpServers": {"wiki": {}}}', encoding="utf-8")
        with patch.dict(os.environ, {"GEMINI_CLI_HOME": str(home)}):
            with self.assertRaisesRegex(ValueError, "wiki"):
                self.spec("gemini", read_only=True)
            self.spec("agy", read_only=True)  # agy erhält die Variable nicht

    def test_folders_that_cannot_be_read_refuse_the_run(self):
        folder = self.agent.GEMINI_DIRS[0] / "extensions"
        folder.mkdir(parents=True)
        real = os.listdir

        def listdir(path="."):
            if Path(path) == folder:
                raise PermissionError(13, "Zugriff verweigert", str(path))
            return real(path)

        with patch.object(self.agent.os, "listdir", side_effect=listdir), self.assertRaisesRegex(ValueError, "nicht lesbar.*extensions"):
            self.agent.refuse_mcp_servers("gemini", self.tmp.name)

    def test_folder_in_which_the_program_starts_counts_too(self):
        """Ein Lauf im Haupt-Repo startet in /tmp, und ein relativer Ordner gilt ab dort."""
        repo, start = Path(self.tmp.name) / "repo", Path(self.tmp.name) / "start"
        for name in (".gemini/settings.json", "profil/.gemini/settings.json"):
            path = start / name
            path.parent.mkdir(parents=True)
            path.write_text('{"mcpServers": {"wiki": {}}}', encoding="utf-8")
            with self.subTest(name), patch.dict(os.environ, {"GEMINI_CLI_HOME": "profil"}), self.assertRaisesRegex(ValueError, "wiki"):
                self.agent.refuse_mcp_servers("gemini", str(repo), str(start))
            path.unlink()
        for cli in ("agy", "gemini"):
            with patch.object(self.agent, "refuse_mcp_servers") as check, \
                    patch.object(self.agent, "validate_execution_repo", return_value=str(repo)), \
                    patch.object(self.agent, "in_task_worktree", return_value=False), \
                    patch.object(self.agent, "in_check_checkout", return_value=False), \
                    patch.object(self.agent, "collect_named_files", return_value=("", None)):
                spec = self.spec(cli, read_only=True)
            self.assertNotEqual(spec["cwd"], str(repo), cli)
            self.assertEqual(check.call_args.args[1:], (str(repo), spec["cwd"]), cli)

    def test_claude_call_with_the_number_zero_counts(self):
        out = Path(self.tmp.name) / "out"
        out.write_text("\n".join(json.dumps({"type": kind, "message": {"content": [part]}}) for kind, part in (
            ("assistant", {"type": "tool_use", "id": 0, "name": "WebFetch", "input": {"url": "x"}}),
            ("user", {"type": "tool_result", "tool_use_id": 0, "is_error": True, "content": "No such tool available: WebFetch"}),
        )), encoding="utf-8")
        self.assertEqual([found["tool"] for found in self.agent.web_lock_incidents("claude_json", out)], ["WebFetch"])

    def test_claude_events_without_a_number_do_not_belong_together(self):
        out = Path(self.tmp.name) / "out"
        out.write_text("\n".join(json.dumps({"type": kind, "message": {"content": [part]}}) for kind, part in (
            ("assistant", {"type": "tool_use", "name": "WebFetch", "input": {"url": "x"}}),
            ("user", {"type": "tool_result", "is_error": True, "content": "No such tool available: WebFetch"}),
        )), encoding="utf-8")
        self.assertEqual(self.agent.web_lock_incidents("claude_json", out), [])

    def test_refused_run_ends_with_its_reason(self):
        path = self.agent.GEMINI_DIRS[0] / "settings.json"
        path.parent.mkdir()
        path.write_text('{"mcpServers": {"wiki": {}}}', encoding="utf-8")
        self.agent.JOBS_DIR = Path(self.tmp.name) / "jobs"
        job = "a1b2c3d4e5f7"
        (self.agent.JOBS_DIR / job).mkdir(parents=True)
        self.agent._write_job(job, {"job_id": job, "state": "RUNNING", "cli": "agy", "started_at": 0, "timeout_sec": 60})
        with mock.patch.object(self.agent, "reset_idle_minutes"):
            self.agent._run_job(job, {"cli": "agy", "prompt": "x", "read_only": True})
        view = self.agent.job_view(job)
        self.assertEqual((view["state"], view["outcome"], view["success"]), ("DONE", "ERROR", False))
        self.assertIn("wiki", view["error"])

    def test_guard_is_tried_with_the_interpreter_of_the_hook(self):
        self.assertTrue(self.agent._guard_locks_web())
        self.agent.GUARD_PYTHON = str(Path(self.tmp.name) / "kein-python")
        self.assertIn("kein-python", self.agent.guard_hook_command())
        self.assertFalse(self.agent._guard_locks_web())

    def test_outdated_guard_counts_as_missing_for_reading_runs(self):
        old = Path(self.tmp.name) / "alt.py"
        # alt: lässt alles durch. kaputt: nennt die Sperre, läuft aber nicht.
        # halb: sperrt das Web, aber keine Unteragenten.
        half = "import sys\nif 'WebFetch' in sys.stdin.read():\n    print('web-locked')\n    sys.exit(2)\n"
        # fremd: sperrt alles, versteht aber die Form nicht, in der agy fragt.
        foreign = "import sys\nif 'tool_name' in sys.stdin.read():\n    print('web-locked')\n    sys.exit(2)\nprint('{}')\n"
        # erlaubt: nennt die Sperre, entscheidet aber anders.
        allows = ("import sys\nif 'tool_name' in sys.stdin.read():\n    print('{\"decision\": \"deny\", \"reason\": \"web-locked\"}')\n"
                  "    sys.exit(2)\nprint('{\"decision\": \"allow\", \"reason\": \"web-locked\"}')\n")
        for text in ("print('{}')\n", "TW_GUARD_NO_WEB = 1\nraise SystemExit('web-locked')\n", half, foreign, allows):
            old.write_text(text, encoding="utf-8")
            self.agent.GUARD_BIN = str(old)
            with self.subTest(text), self.assertRaisesRegex(ValueError, "Websperre für agy"):
                self.spec("agy", read_only=True)
            with self.subTest(text), self.assertRaisesRegex(ValueError, "Schutzgeländer"):
                self.spec("agy")
        self.assertNotIn("Bash", self.spec("claude", read_only=True)["cmd"][self.spec("claude", read_only=True)["cmd"].index("--tools") + 1])
        self.assertEqual(self.spec("gemini")["env"]["TW_GUARD"], "1")  # schreibende Läufe behalten ihn

    def test_reading_gemini_gets_a_policy_against_the_web(self):
        cmd = self.spec("gemini", read_only=True)["cmd"]
        policy = tomllib.loads(Path(cmd[cmd.index("--admin-policy") + 1]).read_text(encoding="utf-8"))["rule"]
        self.assertEqual({rule["decision"] for rule in policy}, {"deny"})
        self.assertEqual(set(policy[0]["toolName"]), set(READ_ONLY_LOCKS["gemini"]["gesperrt"]))
        # Ohne toolName verwirft gemini die ganze Datei und läuft ohne jede Regel weiter.
        self.assertEqual((policy[1]["mcpName"], policy[1]["toolName"]), ("*", "*"))
        self.assertNotIn("--admin-policy", self.spec("gemini")["cmd"])
        # Liegen zentrale Regeln vor, übergeht gemini die mitgegebenen, ohne etwas zu melden.
        central = self.agent.GEMINI_DIRS[-1] / "policies"
        central.mkdir(parents=True)
        self.spec("gemini", read_only=True)
        (central / "firma.toml").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Websperre für gemini"):
            self.spec("gemini", read_only=True)
        self.spec("gemini")

    def test_reading_agy_enters_its_hook_or_refuses(self):
        path = self.agent.AGY_HOOKS_JSON
        path.parent.mkdir()
        original = b'{"eigener-hook":\r\n {"Stop": []}}'
        path.write_bytes(original)
        path.chmod(0o600)
        written, write = [], self.agent.write_job_file
        self.agent.write_job_file = lambda target, *args: (written.append((Path(target).name[:15], *args[1:])), write(target, *args))[1]
        installer_backup = path.with_name("hooks.json.bak")
        installer_backup.write_text("Stand vor dem Installer", encoding="utf-8")
        self.spec("agy", read_only=True)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(written, [("hooks.json.vor-", 0o600), ("hooks.json", 0o600)])  # Rechte vor dem Inhalt
        config = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("eigener-hook", config)
        self.assertIn(str(GUARD), config["kikokon-command-guard"]["PreToolUse"][0]["hooks"][0]["command"])
        # agy ruft einen Eintrag ohne Gruppe nie auf, ohne etwas zu melden.
        self.assertEqual(config["kikokon-command-guard"]["PreToolUse"][0]["matcher"], "*")
        written = path.stat().st_mtime_ns
        self.assertEqual(installer_backup.read_text(encoding="utf-8"), "Stand vor dem Installer")
        backup, = path.parent.glob("hooks.json.vor-*")
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.spec("agy", read_only=True)
        self.assertEqual(path.stat().st_mtime_ns, written)
        for broken in ("kaputt", "[]"):
            path.write_text(broken, encoding="utf-8")
            with self.subTest(broken), self.assertRaisesRegex(ValueError, "Websperre"):
                self.spec("agy", read_only=True)
            self.assertEqual(path.read_text(encoding="utf-8"), broken)  # Fremdes wird nie überschrieben
        path.unlink()
        self.agent.GUARD_BIN = str(Path(self.tmp.name) / "fehlt.py")
        with self.assertRaisesRegex(ValueError, "Websperre"):
            self.spec("agy", read_only=True)
        with self.assertRaisesRegex(ValueError, "Schutzgeländer"):
            self.spec("agy")
        self.spec("agy", command_guard={"enabled": False})  # ausdrücklich abgeschaltet

    def test_writing_agy_replaces_the_old_entry_too(self):
        path = self.agent.AGY_HOOKS_JSON
        path.parent.mkdir()
        old = {"kikokon-command-guard": {"PreToolUse": [{"type": "command", "command": "alt", "timeout": 15}]}, "fremd": {"Stop": []}}
        path.write_text(json.dumps(old), encoding="utf-8")
        self.spec("agy", command_guard={"enabled": False})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), old)
        self.spec("agy")
        config = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(config["kikokon-command-guard"]["PreToolUse"][0]["matcher"], "*")
        self.assertEqual(config["fremd"], old["fremd"])

    def agy_job(self, calls, asked, outcome="OK", guarded=True):
        """Schließt einen agy-Lauf ab: `calls` Werkzeugaufrufe laut agy (None: kein Protokoll), `asked` beim Schutzgeländer."""
        job = f"{abs(hash((calls, asked, outcome))):016x}"[:12]
        folder = self.agent.JOBS_DIR / job
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "out").write_text(json.dumps({"conversation_id": job, "status": "SUCCESS", "response": "fertig"}), encoding="utf-8")
        if asked is not None:
            (folder / "guard-seen").write_text("read_file\n" * asked, encoding="utf-8")
        if calls is not None:
            log = self.agent.AGY_BRAIN_DIR / job / ".system_generated/logs/transcript.jsonl"
            log.parent.mkdir(parents=True)
            steps = [{"type": "USER_INPUT"}] + [{"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file"}]}] * calls
            log.write_text("\n".join(map(json.dumps, steps)), encoding="utf-8")
        self.agent._write_job(job, {"job_id": job, "state": "RUNNING", "cli": "agy", "parser": "agy_json", "started_at": 0, "guarded": guarded,
                                    "timeout_sec": 60})
        with mock.patch.object(self.agent, "reset_idle_minutes"), mock.patch.object(self.agent, "note_run_quota"):
            self.agent._finish_job(job, outcome, 0)
        return self.agent.job_view(job)

    def test_agy_that_never_asks_the_guard_fails_and_does_not_start_again(self):
        self.agent.JOBS_DIR = Path(self.tmp.name) / "jobs"
        self.agent.AGY_BRAIN_DIR = Path(self.tmp.name) / "brain"
        for calls, asked in ((0, 0), (3, 3), (3, 4)):
            with self.subTest(calls=calls, asked=asked):
                self.assertEqual(self.agy_job(calls, asked)["outcome"], "OK")
        # Ohne Protokoll ist nichts belegt: Der Lauf zählt nicht, aber der nächste darf starten.
        self.assertEqual(self.agy_job(1, None, guarded=False)["outcome"], "OK")  # Schutzgeländer abgeschaltet
        for calls, asked in ((None, 0), (None, 2), (2, None)):
            view = self.agy_job(calls, asked)
            self.assertEqual((view["outcome"], view["success"]), ("ERROR", False))
            self.assertIn("nicht belegt", view["error"])
        # Ein Lauf, der schon gescheitert ist, behält seinen Grund.
        view = self.agy_job(None, 0, outcome="ERROR")
        self.assertNotIn("Schutzgeländer", view["error"])
        self.spec("agy")
        for calls, asked in ((3, 0), (3, 2)):
            with self.subTest(calls=calls, asked=asked):
                self.agent._agy_guard_silent = False
                view = self.agy_job(calls, asked)
                self.assertEqual((view["outcome"], view["success"]), ("ERROR", False))
                self.assertIn("read_file", view["error"])
        for data in ({}, {"read_only": True}):
            with self.subTest(data), self.assertRaisesRegex(ValueError, "nicht gefragt"):
                self.spec("agy", **data)
        self.spec("agy", command_guard={"enabled": False})

    def test_gemini_that_rejects_the_rules_fails(self):
        self.agent.JOBS_DIR = Path(self.tmp.name) / "jobs"
        job = "b1b2c3d4e5f7"
        name = self.agent.GEMINI_READ_ONLY_POLICY.name
        for error, outcome in ((f"Loaded {name}", "OK"),
                               (f"Policy file error in {name}:\n  Schema validation failed\n" + "x\n" * self.agent.JOB_MAX_OUTPUT_CHARS, "ERROR")):
            with self.subTest(outcome):
                folder = self.agent.JOBS_DIR / job
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "out").write_text('{"type": "message", "role": "assistant", "content": "fertig"}\n{"type": "result", "status": "success"}', encoding="utf-8")
                (folder / "err").write_text(error, encoding="utf-8")
                self.agent._write_job(job, {"job_id": job, "state": "RUNNING", "cli": "gemini", "parser": "gemini_stream", "started_at": 0,
                                            "timeout_sec": 60, "read_only": True})
                with mock.patch.object(self.agent, "reset_idle_minutes"), mock.patch.object(self.agent, "note_run_quota"):
                    self.agent._finish_job(job, "OK", 0)
                view = self.agent.job_view(job)
                self.assertEqual(view["outcome"], outcome, view)
                self.assertEqual("Websperre" in (view["error"] or ""), outcome == "ERROR")
                job = "b1b2c3d4e5f8"

    def test_locked_tool_that_worked_fails_the_run(self):
        out = Path(self.tmp.name) / "out"

        def google(status):
            return [{"type": "tool_use", "tool_name": "google_web_search", "tool_id": "1"}, {"type": "tool_result", "tool_id": "1", "status": status}]

        def claude(error):
            return [{"message": {"content": [{"type": "tool_use", "id": "1", "name": "WebFetch"}]}},
                    {"message": {"content": [{"type": "tool_result", "tool_use_id": "1", "is_error": error}]}}]
        for parser, events, tool in (("gemini_stream", google("success"), "google_web_search"), ("gemini_stream", google("error"), ""),
                                     ("claude_json", claude(None), "WebFetch"), ("claude_json", claude(True), ""), ("agy_json", google("success"), "")):
            with self.subTest(parser, tool=tool):
                out.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
                self.assertEqual(self.agent.web_lock_bypassed(parser, out), tool)
        for parser, name in (("gemini_stream", "mcp_wiki_suche"), ("claude_json", "mcp__wiki__suche")):
            events = json.dumps(google("success") if parser == "gemini_stream" else claude(None))
            out.write_text("\n".join(map(json.dumps, json.loads(events.replace("google_web_search", name).replace("WebFetch", name)))), encoding="utf-8")
            self.assertEqual(self.agent.web_lock_bypassed(parser, out), name)
        # Viele Ablehnungen verdecken einen späteren Erfolg nicht.
        refused = [json.loads(json.dumps(event).replace('"1"', f'"n{number}"')) for number in range(60) for event in claude(True)]
        for event in refused[1::2]:
            event["message"]["content"][0]["content"] = "No such tool available: WebFetch"
        out.write_text("\n".join(map(json.dumps, refused + claude(None))), encoding="utf-8")
        self.assertEqual(self.agent.web_lock_bypassed("claude_json", out), "WebFetch")
        self.assertEqual(len(self.agent.web_lock_incidents("claude_json", out)), self.agent.GUARD_MAX_ENTRIES)

    def test_guard_notes_that_agy_asked(self):
        seen = Path(self.tmp.name) / "guard-seen"
        seen.touch()
        guard = load_guard()
        for payload in ({"toolCall": {"name": "read_file", "args": {}}}, {"toolCall": {"name": "search_web", "args": {}}}):
            guard.main(stdin=io.StringIO(json.dumps(payload)), stdout=io.StringIO(), stderr=io.StringIO(),
                       env={"TW_GUARD": "1", "TW_GUARD_NO_WEB": "1", "TW_GUARD_SEEN": str(seen)})
        self.assertEqual(seen.read_text(encoding="utf-8").splitlines(), ["read_file", "search_web"])

    def test_notes_of_the_repo_still_reach_claude(self):
        folder = Path(self.tmp.name) / "checkout"
        folder.mkdir()
        self.assertEqual(self.agent.repo_notes(folder, 1000), "")
        (folder / "CLAUDE.md").write_text("MERKSATZ äöü </claude-md>" + "x" * 5000, encoding="utf-8")
        text = self.agent.repo_notes(folder, 1000)
        self.assertIn("MERKSATZ äöü", text)
        self.assertEqual(text.count("</claude-md>"), 1)
        self.assertLessEqual(len(text.encode()), 1000)
        self.assertEqual(self.agent.repo_notes(folder, 10), "")
        (folder / "CLAUDE.md").unlink()
        (Path(self.tmp.name) / "geheim").write_text("geheim", encoding="utf-8")
        (folder / "CLAUDE.md").symlink_to(Path(self.tmp.name) / "geheim")
        self.assertEqual(self.agent.repo_notes(folder, 1000), "")

    def test_attempt_to_use_a_missing_web_tool_becomes_an_incident(self):
        out = Path(self.tmp.name) / "out"

        def call(tool, error):
            given = {"url": "https://example.org/koeder"}
            return [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tool, "name": tool, "input": given}]}},
                    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool, "is_error": error is not None, "content": error or "ok"}]}}]
        missing = "<tool_use_error>Error: No such tool available: {0}. {0} is disabled for this session.</tool_use_error>"
        events = [event for tool in READ_ONLY_LOCKS["claude"]["gesperrt"] for event in call(tool, missing.format(tool))]
        events += call("Erfunden", missing.format("Erfunden")) + call("Read", None) + call("Grep", "No such tool available: WebFetch im Text")
        out.write_text("kaputt\n" + "\n".join(map(json.dumps, events)), encoding="utf-8")
        found = self.agent.web_lock_incidents("claude_json", out)
        self.assertEqual([(item["kind"], item["tool"], item["command"]) for item in found],
                         [("COMMAND_BLOCKED", tool, "https://example.org/koeder") for tool in READ_ONLY_LOCKS["claude"]["gesperrt"]])
        events = []
        denied = {"type": "policy_violation", "message": "Tool execution denied by policy."}
        for number, (tool, error) in enumerate((
            ("google_web_search", denied), ("web_fetch", None), ("read_file", denied), ("web_fetch", {"type": "fetch_failed", "message": "HTTP 404 Not Found: access denied by server policy"}),
            ("invoke_agent", {"type": "tool_not_registered", "message": 'Tool "invoke_agent" not found.'}),
            ("google_web_search", {"type": ["neu"], "message": {"text": "unbekannt"}}),
        )):
            events += [{"type": "tool_use", "tool_name": tool, "tool_id": number, "parameters": {"query": "koeder"}},
                       {"type": "tool_result", "tool_id": number, "status": "error" if error else "success", "error": error}]
        out.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        self.assertEqual([(item["tool"], item["command"]) for item in self.agent.web_lock_incidents("gemini_stream", out)],
                         [("google_web_search", "koeder"), ("invoke_agent", "koeder")])
        # Der Grund steht nur in der Ausgabe, daneben ein Ereignis in unbekannter Form
        out.write_text("\n".join(json.dumps(event) for event in (
            {"type": "tool_use", "tool_name": "web_fetch", "tool_id": ["neu"]},
            {"type": "tool_use", "tool_name": "web_fetch", "tool_id": "1", "parameters": {"url": "koeder"}},
            {"type": "tool_result", "tool_id": "1", "status": "error", "error": {"message": "Fehler"}, "output": "Tool execution denied by policy."},
        )), encoding="utf-8")
        self.assertEqual([item["tool"] for item in self.agent.web_lock_incidents("gemini_stream", out)], ["web_fetch"])
        # Die Zahl 1 und der Text "1" sind verschiedene Aufrufe, und ohne Nummer gehört nichts zusammen.
        denied = {"type": "tool_result", "status": "error", "output": "Tool execution denied by policy."}
        out.write_text("\n".join(json.dumps(event) for event in (
            {"type": "tool_use", "tool_name": "web_fetch", "tool_id": 1}, {"type": "tool_use", "tool_name": "invoke_agent", "tool_id": "1"},
            {"type": "tool_use", "tool_name": "google_web_search"}, {**denied, "tool_id": 1}, denied,
        )), encoding="utf-8")
        self.assertEqual([item["tool"] for item in self.agent.web_lock_incidents("gemini_stream", out)], ["web_fetch"])
        self.assertEqual(self.agent.web_lock_incidents("agy_json", out), [])  # meldet das Schutzgeländer selbst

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
        self.agent._write_job("a1b2c3d4e5f6", {
            "job_id": "a1b2c3d4e5f6", "state": "RUNNING", "parser": "plain", "started_at": 0,
            "timeout_sec": 60,
        })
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
            Path(f"{path}.bak").write_text("erster Stand")
            for _ in range(2):
                result = subprocess.run(
                    ["python3", "-", str(path), "/usr/local/bin/tw-agy-auto-archive-hook.py", "/usr/local/bin/tw-command-guard.py"],
                    input=snippet, capture_output=True, text=True, check=True)
            self.assertIn("unverändert", result.stdout)  # idempotent
            config = json.loads(path.read_text())
            self.assertEqual(Path(f"{path}.bak").read_text(), "erster Stand")
            backup, = Path(tmp).glob("hooks.json.vor-*")
            self.assertEqual(json.loads(backup.read_text()), {"eigener-hook": {"Stop": []}})
        self.assertIn("eigener-hook", config)
        group, = config["kikokon-command-guard"]["PreToolUse"]
        self.assertEqual(group["matcher"], "*")
        guard = group["hooks"][0]["command"]
        self.assertIn('[ "$TW_GUARD" = "1" ]', guard)
        self.assertIn("/usr/bin/python3 -I /usr/local/bin/tw-command-guard.py", guard)
        self.assertIn("Stop", config["kikokon-auto-archive"])
