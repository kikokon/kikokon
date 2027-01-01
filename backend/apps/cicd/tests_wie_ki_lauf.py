"""Backend-Tests unter den Bedingungen eines KI-Laufs: Nachbau der Sandbox, Umgebung, Auswahl der Tests."""
import importlib.util
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase

from config.private_markers import private_only

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "ci_wie_ki_lauf.py"
PROBE = """
import json, os, socket
def versuch(aufruf):
    try:
        aufruf()
        return "ok"
    except OSError as exc:
        return type(exc).__name__
unix = lambda: socket.socket(socket.AF_UNIX)
print(json.dumps({
    "tcp": versuch(socket.socket), "udp": versuch(lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM)),
    "unix_server": versuch(lambda: unix().bind(os.environ["TMPDIR"] + "/s")), "paar": versuch(socket.socketpair),
    "tmp": os.path.isdir(os.environ["TMPDIR"]), "laenge": len(os.environ["TMPDIR"]), "umgebung": sorted(os.environ),
}))
"""


@private_only("scripts/ci_wie_ki_lauf.py")
class KiLaufTests(SimpleTestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("ci_wie_ki_lauf", SCRIPT)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)

    @skipUnless(sys.platform == "linux" and platform.machine() in ("x86_64", "aarch64"), "seccomp gibt es nur unter Linux")
    def test_network_and_servers_are_denied_and_environment_is_the_one_of_the_agent(self):
        env = {**os.environ, "TW_REQUIRE_TEST_SOCKETS": "1", "WEBHOOK_SECRET": "x" * 8}
        result = subprocess.run([sys.executable, str(SCRIPT), "--", sys.executable, "-c", PROBE],
                                capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(result.stdout)
        self.assertEqual({k: seen[k] for k in ("tcp", "udp", "unix_server", "paar", "tmp")}, {
            "tcp": "PermissionError", "udp": "PermissionError", "unix_server": "PermissionError", "paar": "ok", "tmp": True,
        })
        self.assertIn("NODE_COMPILE_CACHE", seen["umgebung"])
        # So lang wie im echten Lauf, sonst bleiben zu lange Socket-Pfade unbemerkt
        self.assertGreaterEqual(seen["laenge"], len(str(self.mod.load_agent()._job_tmp_dir("0" * 32))))
        self.assertFalse({"TW_REQUIRE_TEST_SOCKETS", "WEBHOOK_SECRET"} & set(seen["umgebung"]))

    @skipUnless(sys.platform == "linux" and platform.machine() in ("x86_64", "aarch64"), "seccomp gibt es nur unter Linux")
    def test_exit_code_is_passed_on(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--", sys.executable, "-c", "raise SystemExit(7)"], timeout=60)
        self.assertEqual(result.returncode, 7)

    def test_rust_may_only_fail_because_of_denied_sockets(self):
        denied = f"thread 'a' panicked at src/a.rs:1:2:\ncalled `unwrap()` on an `Err` value: {self.mod.RUST_DENIED}\n"
        too_long = "thread 'b' panicked at src/a.rs:1:2:\npath must be shorter than SUN_LEN\n"

        def report(**blocks):
            return ("".join(f"test {name} ... FAILED\n" for name in blocks) + "\nfailures:\n\n"
                    + "".join(f"---- {name} stdout ----\n\n{body}\n" for name, body in blocks.items()) + "failures:\n    a\n")

        with patch("builtins.print") as out:
            self.assertTrue(self.mod.only_denied_sockets(report(a=denied)))
            out.assert_not_called()
            for bad in (report(a=denied, b=too_long), report(b=too_long), "error[E0308]: mismatched types", ""):
                self.assertFalse(self.mod.only_denied_sockets(bad))
        self.assertIn("b", out.call_args_list[0].args[0])

    def test_selection_follows_the_changed_files(self):
        self.assertEqual(self.mod.labels_for(["docs/a.md", "frontend/src/a.ts"]), [])
        self.assertEqual(self.mod.labels_for(["backend/apps/tasks/models.py", "backend/apps/pulse/tests.py"]),
                         ["apps.pulse", "apps.tasks"])
        self.assertEqual(self.mod.labels_for(["scripts/ci_log.sh"]), ["apps.ai_assistant", "apps.cicd"])
        for wide in ("backend/config/settings.py", "backend/requirements.lock", "scripts/imac-worker/imac-worker-agent.py"):
            self.assertIsNone(self.mod.labels_for(["docs/a.md", wide]), wide)

    def test_unknown_base_means_full_run(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.mod, "ROOT", Path(tmp)):
            self.assertIsNone(self.mod.changed_since("a" * 40))
        for base in ("", "--output=x"):
            with patch("builtins.print") as out, patch.object(self.mod, "changed_since") as changed:
                self.assertEqual(self.mod.main(["--tests", base]), 0)
            out.assert_called_once_with("alle")
            changed.assert_not_called()

    def test_history_of_a_full_clone_stays_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(folder, *args):
                return subprocess.run(["git", "-C", str(folder), "-c", "user.name=po-test", "-c", "user.email=po-test@example.org",
                                       *args], check=True, capture_output=True, text=True).stdout.strip()

            origin, full, flat = (Path(tmp) / name for name in ("origin", "voll", "flach"))
            origin.mkdir()
            git(origin, "init", "-q", "-b", "main")
            git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
            for number in range(3):
                (origin / "a.txt").write_text(str(number), encoding="utf-8")
                git(origin, "add", ".")
                git(origin, "commit", "-qm", str(number))
            base = git(origin, "rev-parse", "HEAD~1")
            git(tmp, "clone", "-q", origin.as_uri(), str(full))
            git(tmp, "clone", "-q", "--depth=1", origin.as_uri(), str(flat))
            for folder, commits in ((full, "3"), (flat, None)):
                with self.subTest(folder.name), patch.object(self.mod, "ROOT", folder):
                    self.assertEqual(self.mod.changed_since(base), ["a.txt"])
                    if commits:
                        self.assertEqual(git(folder, "rev-list", "--count", "HEAD"), commits)
                        self.assertEqual(git(folder, "rev-parse", "--is-shallow-repository"), "false")

    def test_ci_runs_both_variants(self):
        jobs = yaml.safe_load((ROOT / ".forgejo/workflows/ci-cd.yml").read_text(encoding="utf-8"))["jobs"]
        steps = {step.get("name", ""): step for step in jobs["backend-tests"]["steps"]}
        normal = steps["Install Dependencies & Run Django Tests"]
        self.assertEqual(normal["env"]["TW_REQUIRE_TEST_SOCKETS"], "1")
        self.assertNotIn("TMPDIR", normal["env"])
        ki = steps["Tests wie im KI-Lauf (ohne Netz, mit eigenem TMPDIR)"]
        self.assertIn("pull_request", ki["if"])
        self.assertNotIn("TW_REQUIRE_TEST_SOCKETS", ki["env"])
        self.assertIn("ci_wie_ki_lauf.py -- python manage.py test", ki["run"])
        doctor = yaml.safe_load((ROOT / ".forgejo/workflows/waechter-image.yml").read_text(encoding="utf-8"))["jobs"]["doctor-tests"]
        runs = [step.get("run", "") for step in doctor["steps"]]
        self.assertTrue(any("ci_wie_ki_lauf.py --nur-sockets -- cargo test" in run for run in runs))
