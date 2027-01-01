import json
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pi_diagnose as diag

TOKEN = "t" * 40


class FakeRunner:
    def __init__(self):
        self.calls = []
        self.fail = set()
        self.timeout = set()

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        name = args[1] if args[0].endswith("docker") else args[0]
        is_stacks = any("com.docker.compose.project" in part for part in args)
        name = "stacks" if is_stacks else name
        if name in self.timeout:
            raise subprocess.TimeoutExpired(args, 10)
        if name in self.fail:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"permission denied")
        if is_stacks:
            rows = "threadweaver\ttw-frontend\trunning\nthreadweaver\ttw-backend\texited\n\twatchtower\trunning\nkaputt\n"
            return SimpleNamespace(returncode=0, stdout=rows.encode(), stderr=b"")
        if args[:2] == ["/usr/bin/docker", "ps"]:
            row = {"Names": "threadweaver-backend", "Image": "reg/backend:latest", "State": "running", "Status": "Up 2 hours", "Ports": "8008/tcp", "Command": "geheim"}
            return SimpleNamespace(returncode=0, stdout=(json.dumps(row) + "\nkein json\n").encode(), stderr=b"")
        return SimpleNamespace(returncode=0, stdout=f"ausgabe von {name}".encode(), stderr=b"")


class PiDiagnoseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.allowed = base / "compose.yml"
        self.allowed.write_text("services:\n  backend: {}\n", encoding="utf-8")
        self.secret = base / "geheim.env"
        self.secret.write_text("TOKEN=nicht-lesen", encoding="utf-8")
        self.config = {"docker": "/usr/bin/docker", "files": {"compose": str(self.allowed)}}
        self.runner = FakeRunner()
        self.server = diag.make_server(self.config, TOKEN, 0, runner=self.runner)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def call(self, path, token=TOKEN, method="GET"):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        req = urllib.request.Request(self.base + path, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_every_call_needs_the_token(self):
        for token in ("", "falsch", TOKEN[:-1]):
            self.assertEqual(self.call("/snapshot", token=token)[0], 401)
        self.assertEqual(self.runner.calls, [])

    def test_only_listed_checks_run_with_fixed_arguments_and_without_a_shell(self):
        status, body = self.call("/check/containers")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        args, kwargs = self.runner.calls[0]
        self.assertEqual(args, ["/usr/bin/docker", "ps", "--all", "--no-trunc", "--format", "{{json .}}"])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["timeout"], diag.COMMAND_TIMEOUT_SECONDS)
        self.assertEqual(body["items"], [{"Names": "threadweaver-backend", "Image": "reg/backend:latest", "State": "running", "Status": "Up 2 hours", "Ports": "8008/tcp"}])

    def test_unknown_names_and_injection_attempts_run_nothing(self):
        for path in ("/check/rm", "/check/containers;reboot", "/check/containers%20--help", "/check/../../etc/passwd", "/run?cmd=id", "/check/"):
            with self.subTest(path=path):
                self.assertEqual(self.call(path)[0], 404)
        self.assertEqual(self.runner.calls, [])

    def test_query_parameters_never_reach_the_command(self):
        self.call("/check/ports?args=-p&x=;id")
        self.assertEqual(self.runner.calls[0][0], ["ss", "-H", "-tln"])

    def test_service_is_read_only(self):
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            self.assertEqual(self.call("/check/containers", method=method)[0], 405)
        self.assertEqual(self.runner.calls, [])

    def test_stacks_come_from_container_labels_and_need_no_compose_plugin(self):
        status, body = self.call("/check/stacks")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["output"].splitlines(), [
            "(ohne Stack): 1 von 1 laufen – watchtower (running)",
            "threadweaver: 1 von 2 laufen – tw-backend (exited), tw-frontend (running)",
        ])
        args, kwargs = self.runner.calls[-1]
        self.assertEqual(args[:3], ["/usr/bin/docker", "ps", "--all"])
        self.assertNotIn("compose", args[1:3])
        self.assertTrue(kwargs["env"]["DOCKER_CONFIG"].startswith("/nonexistent/"))

    def test_snapshot_runs_the_fixed_selection_and_reports_failures_per_check(self):
        self.runner.fail.add("stacks")
        self.runner.timeout.add("ss")
        status, body = self.call("/snapshot")
        self.assertEqual(status, 200)
        self.assertEqual([c["name"] for c in body["checks"]], list(diag.SNAPSHOT))
        by_name = {c["name"]: c for c in body["checks"]}
        self.assertFalse(by_name["stacks"]["ok"])
        self.assertIn("permission denied", by_name["stacks"]["error"])
        self.assertIn("Zeitlimit", by_name["ports"]["error"])
        self.assertTrue(by_name["disk"]["ok"])
        self.assertEqual(body["files"], ["compose"])

    def test_only_whitelisted_files_are_readable(self):
        status, body = self.call("/file/compose")
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertIn("backend", body["content"])
        for path in ("/file/geheim", f"/file/{self.secret}", "/file/../geheim.env", "/file/compose/../geheim.env"):
            with self.subTest(path=path):
                self.assertEqual(self.call(path)[0], 404)
        self.allowed.unlink()
        status, body = self.call("/file/compose")
        self.assertEqual((status, body["ok"]), (200, False))

    def test_large_files_and_outputs_are_capped(self):
        self.allowed.write_text("x" * (diag.MAX_FILE_BYTES + 100), encoding="utf-8")
        body = self.call("/file/compose")[1]
        self.assertTrue(body["truncated"])
        self.assertEqual(len(body["content"]), diag.MAX_FILE_BYTES)

    def test_checks_list_names_what_is_available(self):
        body = self.call("/checks")[1]
        self.assertEqual({c["name"] for c in body["checks"]}, set(diag.CHECKS))
        self.assertTrue(all(c["description"] for c in body["checks"]))

    def test_config_and_token_are_validated(self):
        base = Path(self.tmp.name)
        cases = {
            "relativ": {"files": {"a": "relativ/pfad"}},
            "dotdot": {"files": {"a": "/etc/../shadow"}},
            "key": {"files": {"A B": "/etc/hosts"}},
            "docker": {"docker": "docker; rm -rf /"},
            "liste": [],
        }
        for name, content in cases.items():
            with self.subTest(name=name):
                path = base / f"{name}.json"
                path.write_text(json.dumps(content), encoding="utf-8")
                with self.assertRaises(diag.ConfigError):
                    diag.load_config(path)
        good = base / "good.json"
        good.write_text(json.dumps({"files": {"hosts": "/etc/hosts"}}), encoding="utf-8")
        self.assertEqual(diag.load_config(good), {"docker": "docker", "files": {"hosts": "/etc/hosts"}})
        short = base / "token"
        short.write_text("kurz", encoding="utf-8")
        with self.assertRaises(diag.ConfigError):
            diag.load_token(short)

    def test_no_command_takes_caller_input(self):
        for name, args in diag.CHECKS.items():
            self.assertTrue(all(isinstance(a, str) for a in args), name)
            self.assertNotIn("sh", args[:1])
            self.assertFalse(any(a in ("-c", "exec", "run", "rm", "stop", "restart", "kill") for a in args), name)


if __name__ == "__main__":
    unittest.main()
