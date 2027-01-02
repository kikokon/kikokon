"""Eigene Tests des Kern-Workers, zusätzlich zu den Vertragstests. Start über run.py."""
import base64
import json
import os
import resource
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_contract
from test_contract import *  # noqa: F401,F403  Vertragstests laufen mit
from test_contract import Contract

READ_ONLY_LOCKS = json.loads((Path(test_contract.__file__).parent / "read_only_locks.json").read_text(encoding="utf-8"))
WORKER = ROOT = MODELS = MODEL_KEY = GIT = GIT_TOKEN = None  # von run.py gesetzt


class ServiceTests(Contract):
    def test_errors_are_json(self):
        for method, path, body, code in (("GET", "/jobs", None, 405), ("POST", "/jobs", b"kein json", 400),
                                         ("POST", "/jobs", b"[]", 400), ("GET", "/x", None, 404)):
            request = Request(WORKER.url + path, data=body, method=method,
                              headers={"Authorization": f"Bearer {WORKER.token}"})
            with self.subTest(path=path, method=method), self.assertRaises(HTTPError) as caught:
                urlopen(request, timeout=10)
            with caught.exception as error:
                self.assertEqual(error.code, code)
                self.assertTrue(json.loads(error.read())["message"])

    def test_opencode_is_reported(self):
        status = self.call("GET", "/status")
        self.assertIn("opencode", status["capabilities"])
        self.assertEqual((status["opencode_installed"], status["opencode_version"]), (True, "0.0.0-attrappe"))

    def test_models_come_from_the_worker_configuration(self):
        models = self.call("GET", "/models?cli=opencode")
        self.assertEqual([item["id"] for item in models["models"]], ["attrappe/klein", "attrappe/gross"])
        self.assertEqual(models["default"], "attrappe/klein")
        self.assertNotIn(MODEL_KEY, json.dumps([models, self.call("GET", "/status")]))
        self.assertTrue(self.call("GET", "/models?cli=claude")["error"])

    def test_wake_without_a_counter_has_nothing_to_do(self):
        worker = other(KIKOKON_WORKER_IDLE_FILE="").start()
        self.addCleanup(worker.stop)
        request = Request(f"{worker.url}/wake", data=b"{}", headers={"Authorization": f"Bearer {worker.token}"})
        with urlopen(request, timeout=10) as response:
            self.assertEqual((response.status, json.loads(response.read())), (200, {"success": True}))
        self.assertFalse((ROOT / "idle").exists())


def other(**extra):
    """Weiterer Worker auf demselben Repo, mit eigenem Zustandsordner."""
    from run import Worker
    extra.setdefault("KIKOKON_WORKER_STATE_DIR", str(ROOT / f"state-{uuid.uuid4().hex[:8]}"))
    return Worker(WORKER.binary, ROOT, Path(test_contract.REPO), **extra)


class ConfigTests(Contract):
    """Ungültige Einstellungen verhindern den Start mit einer Meldung, die den Fehler nennt."""

    def assertRefused(self, part, **extra):
        code, message = other(**extra).refused()
        self.assertEqual(code, 2, message)
        self.assertIn(part, message)

    def test_without_token_everything_protected_is_rejected(self):
        worker = other(KIKOKON_WORKER_TOKEN="").start()
        self.addCleanup(worker.stop)
        for value in ("Bearer ", "Bearer x"):
            with self.assertRaises(HTTPError) as caught:
                urlopen(Request(worker.url + "/models?cli=opencode", headers={"Authorization": value}), timeout=10)
            with caught.exception as error:
                self.assertEqual(error.code, 401)

    def test_bad_address(self):
        self.assertRefused("KIKOKON_WORKER_BIND", KIKOKON_WORKER_BIND="ueberall")

    def test_whole_disk_or_relative_path_is_no_repo_root(self):
        self.assertRefused("KIKOKON_WORKER_REPO_ROOTS", KIKOKON_WORKER_REPO_ROOTS="/")
        self.assertRefused("KIKOKON_WORKER_REPO_ROOTS", KIKOKON_WORKER_REPO_ROOTS="repos")

    def test_bad_model_providers(self):
        good = {"id": "a", "base_url": "https://m.example.org/v1", "models": ["x"]}
        path = ROOT / "anbieter-test.json"
        for change, part in (({"api_key": "k"}, "api_key"), ({"api_key_env": "FEHLT"}, "FEHLT"), ({"id": "A B"}, "A B"),
                             ({"base_url": "file:///etc"}, "base_url"), ({"base_url": "https://u:p@m.example.org"}, "base_url"),
                             ({"models": []}, "models"), ({"models": ["x y"]}, "models")):
            with self.subTest(str(change)):
                path.write_text(json.dumps({"providers": [{**good, **change}]}), encoding="utf-8")
                self.assertRefused(part, KIKOKON_WORKER_PROVIDERS_FILE=str(path))

    def test_token_is_hidden_from_other_processes_of_the_same_user(self):
        with self.assertRaises(PermissionError):
            Path(f"/proc/{WORKER.process.pid}/environ").read_bytes()

    def test_bad_git_hosts(self):
        for entry in ("git.example.org", "file:///etc", "https://", "https://a/b", "https://u@a", "https://a:x", "https://-a", "ext::sh"):
            with self.subTest(entry):
                self.assertRefused("KIKOKON_WORKER_GIT_HOSTS", KIKOKON_WORKER_GIT_HOSTS=entry)

    def test_bad_shutdown_deadline(self):
        for value in ("bald", "-1", "1.5"):
            with self.subTest(value):
                self.assertRefused("KIKOKON_WORKER_SHUTDOWN_GRACE_SEC", KIKOKON_WORKER_SHUTDOWN_GRACE_SEC=value)

    def test_model_proxy_stays_on_this_machine(self):
        self.assertRefused("KIKOKON_WORKER_MODEL_BIND", KIKOKON_WORKER_MODEL_BIND="0.0.0.0:8098")

    def test_missing_folders_are_created_at_the_start(self):
        """Wie auf einem neuen, leeren Datenträger"""
        folder = ROOT / f"leer-{uuid.uuid4().hex[:8]}"
        worker = other(HOME=str(folder / "home"), KIKOKON_WORKER_REPO_ROOTS=f"{folder}/repos:{folder}/mehr/repos",
                       KIKOKON_WORKER_STATE_DIR=str(folder / "state")).start()
        self.addCleanup(worker.stop)
        for name in ("home", "repos", "mehr/repos"):
            self.assertEqual(list((folder / name).iterdir()), [], name)
        self.assertTrue((folder / "state/jobs").is_dir())

    @unittest.skipIf(os.geteuid() == 0, "root darf überall schreiben")
    def test_unwritable_folders_end_with_a_clear_message(self):
        folder = ROOT / f"zu-{uuid.uuid4().hex[:8]}"
        (folder / "vorhanden/jobs").mkdir(parents=True)
        for path in (folder / "vorhanden/jobs", folder / "vorhanden", folder):
            path.chmod(0o500)
            self.addCleanup(path.chmod, 0o700)
        for name in ("REPO_ROOTS", "STATE_DIR"):
            for path in (folder / "fehlt", folder / "vorhanden"):
                with self.subTest(name=name, path=path.name):
                    code, message = other(**{f"KIKOKON_WORKER_{name}": str(path)}).refused()
                    self.assertEqual(code, 2, message)
                    for part in (str(path), "nicht beschreibbar", f"Benutzer {os.geteuid()}"):
                        self.assertIn(part, message)

    @unittest.skipIf(os.geteuid() == 0, "root darf überall schreiben")
    def test_unwritable_jobs_folder_is_noticed_at_the_start(self):
        """Etwa nach einem Wechsel der Benutzer-ID: Der Zustandsordner gehört der Gruppe, der Ordner darin nicht."""
        jobs = ROOT / f"alt-{uuid.uuid4().hex[:8]}/jobs"
        jobs.mkdir(parents=True)
        jobs.chmod(0o500)
        self.addCleanup(jobs.chmod, 0o700)
        self.assertRefused("nicht beschreibbar", KIKOKON_WORKER_STATE_DIR=str(jobs.parent))

    @unittest.skipIf(os.geteuid() == 0, "root darf überall schreiben")
    def test_unwritable_home_is_only_a_warning(self):
        """Außerhalb von Containern hat ein Dienst oft keinen eigenen Home-Ordner."""
        folder = ROOT / f"zu-{uuid.uuid4().hex[:8]}"
        folder.mkdir()
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        worker = other(HOME=str(folder / "home")).start()
        self.addCleanup(worker.stop)

    def test_state_directory_belongs_to_one_worker(self):
        self.assertRefused("Zustandsordner", KIKOKON_WORKER_STATE_DIR=WORKER.env["KIKOKON_WORKER_STATE_DIR"])


class AgentTests(Contract):
    """KI-Läufe mit dem Attrappen-Agenten."""

    def setUp(self):
        self.args, self.state = self.worktree()
        self.cwd = Path(self.state["worktree_path"])

    def start(self, prompt, status=202, **extra):
        body = {"cli": "opencode", "job_id": f"ki-{uuid.uuid4().hex}", "prompt": prompt, "repo_path": test_contract.REPO,
                "cwd": str(self.cwd), "timeout_sec": 60, **extra}
        return self.post("/jobs", {key: value for key, value in body.items() if value is not None}, status=status)

    def run_agent(self, prompt, **extra):
        return self.wait(self.start(prompt, **extra)["job_id"])

    def shown(self, prompt="ZEIGE", **extra):
        """Aufruf, Umgebung und Konfiguration, wie der Agent sie sieht."""
        view = self.run_agent(prompt, **extra)
        return json.loads(view["output"].split("\n\n")[0])

    def denied(self, shown):
        return {item["resource"] for item in shown["konfiguration"]["policies"] if item["effect"] == "deny"}

    def test_writing_run_reports_text_model_and_files(self):
        view = self.run_agent("SCHREIBE grüße an alle.txt", read_only=False, model="attrappe/gross")
        self.assertEqual((view["outcome"], view["success"], view["output"], view["model"]), ("OK", True, "Fertig.", "attrappe/gross"))
        self.assertEqual((view["changed_files"], view["changed_files_count"]), (["grüße an alle.txt"], 1))

    def test_reading_run_in_the_repo_gets_the_named_file(self):
        repo = test_contract.REPO
        for prompt, extra in (("ZEIGE", {"context_files": ["README.md"]}), ("ZEIGE\nPrüfe README.md", {})):
            with self.subTest(prompt):
                view = self.run_agent(prompt, cwd=repo, **extra)
                [item] = view["context"]["files"]
                self.assertEqual((item["path"], item["complete"], item["bytes"]), ("README.md", True, item["sent_bytes"]))
                self.assertIn("=== DATEI: README.md (vollständig", json.loads(view["output"].split("\n\n")[0])["prompt"])
        self.assertIsNone(self.run_agent("Prüfe README.md")["context"])  # im Worktree liest der Agent selbst

    def test_folder_without_a_link_to_the_repo_is_reported_as_unclear(self):
        self.assertNotIn("unclear", self.post("/worktree/status", self.args))
        link = self.cwd / ".git"
        saved = link.read_text(encoding="utf-8")
        self.addCleanup(link.write_text, saved, encoding="utf-8")
        link.write_text("gitdir: /nirgends\n", encoding="utf-8")
        view = self.post("/worktree/status", self.args)
        self.assertEqual((view["exists"], view["unclear"]), (False, True), view)

    def check_task(self, prompt, **extra):
        return self.run_agent(prompt, **{"cwd": test_contract.REPO, "check_checkout": True, "base_branch": "main", **extra})

    def target_branch(self, name):
        """Eigener Zielzweig, damit der Commit eines Tests in keinem anderen Test auftaucht"""
        branch = f"{name}-{uuid.uuid4().hex[:6]}"
        self.git("push", "-q", test_contract.ORIGIN, f"main:refs/heads/{branch}", cwd=test_contract.REPO)
        return branch

    def test_check_task_may_only_read(self):
        shown = json.loads(self.check_task("ZEIGE")["output"].split("\n\n")[0])
        self.assertLessEqual({"edit:*", "shell:*"}, self.denied(shown))

    def test_check_task_leaves_no_folder_behind_when_it_ends_early(self):
        job = self.start("WARTE 60", cwd=test_contract.REPO, check_checkout=True)["job_id"]
        self.post(f"/jobs/{job}/cancel")
        self.assertEqual(self.wait(job)["outcome"], "CANCELLED")
        self.assertEqual(self.checkouts(), [])

    def test_check_task_leaves_a_folder_alone_that_it_did_not_create(self):
        job = f"ki-{uuid.uuid4().hex}"
        repo = Path(test_contract.REPO)
        folder = repo.with_name(".kikokon-checkouts") / f"{repo.name}-check-{job}"
        folder.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, folder)
        (folder / "fremd.txt").write_text("bleibt", encoding="utf-8")
        view = self.check_task("x", job_id=job)
        self.assertEqual((view["outcome"], view["check_commit"]), ("ERROR", None), view)
        self.assertEqual((folder / "fremd.txt").read_text(encoding="utf-8"), "bleibt")

    def test_check_task_reads_a_branch_with_an_umlaut(self):
        branch = self.target_branch("release/prüfung")
        commit = self.foreign_commit(branch)
        self.assertEqual(self.check_task("x", base_branch=branch)["check_commit"], commit)

    def test_check_task_may_only_run_approved_commands(self):
        shown = json.loads(self.check_task("ZEIGE", check_allowed_commands=["npm run verify", "manage.py test"])["output"].split("\n\n")[0])
        rules = [(item["effect"], item["resource"]) for item in shown["konfiguration"]["policies"]]
        allowed = ["shell:npm run verify", "shell:python manage.py test", "shell:python manage.py test *",
                   "shell:python3 manage.py test", "shell:python3 manage.py test *"]
        start = rules.index(("deny", "shell:*"))
        self.assertEqual([name for effect, name in rules[start:] if effect == "allow"], allowed)
        # Die letzte passende Regel gilt.
        self.assertLess(rules.index(("allow", allowed[-1])), len(rules) - rules[::-1].index(("deny", "shell:git push *")))
        self.assertLessEqual({"edit:*", "webfetch:*", "subagent:*"}, self.denied(shown))
        for extra in ({"cwd": str(self.cwd)}, {"check_checkout": False}):
            shown = self.shown(**{"cwd": test_contract.REPO, "check_checkout": True, "check_allowed_commands": ["pytest"], **extra})
            self.assertNotIn("shell:pytest", json.dumps(shown["konfiguration"]))

    def test_check_command_that_cannot_be_enforced_is_refused(self):
        for command in ("pytest *", "pytest; id", "pytest $(id)", "a) Bash(id", "x:"):
            with self.subTest(command):
                answer = self.start("x", status=400, cwd=test_contract.REPO, check_checkout=True, check_allowed_commands=[command])
                self.assertIn("Prüfbefehl", answer["message"])

    def test_first_configured_model_is_the_default(self):
        self.assertEqual(self.run_agent("x")["model"], "attrappe/klein")

    def test_only_configured_models_are_accepted(self):
        self.start("x", model="attrappe/fremd", status=400)
        self.start("x", model="anderer/klein", status=400)

    def test_reasoning_effort_selects_the_model_variant(self):
        call = self.shown(model="attrappe/gross", reasoning_effort="high")["aufruf"]
        self.assertEqual(call[call.index("--model") + 1], "attrappe/gross#high")

    def test_run_is_isolated_from_other_runs_and_from_the_repo_configuration(self):
        shown = self.shown()
        self.assertIn("--standalone", shown["aufruf"])
        self.assertIn("OPENCODE_DISABLE_PROJECT_CONFIG", shown["umgebung"])
        self.assertNotIn("ZEIGE", shown["aufruf"])

    def test_agent_sees_neither_token_nor_provider(self):
        shown = self.shown()
        self.assertEqual([name for name in shown["umgebung"] if name.startswith("KIKOKON_WORKER_") or name == "TEST_MODEL_KEY"], [])
        for secret in (WORKER.token, MODEL_KEY, MODELS.url):
            self.assertNotIn(secret, json.dumps(shown))

    def test_reading_is_the_default_and_blocks_changes(self):
        for extra in ({}, {"read_only": True}, {"read_only": "false"}, {"read_only": False, "cwd": test_contract.REPO}):
            with self.subTest(str(extra)):
                self.assertLessEqual({"edit:*", "shell:*"}, self.denied(self.shown(**extra)))

    def test_reading_run_has_no_web_and_no_subagents(self):
        locked = {f"{tool}:*" for tool in READ_ONLY_LOCKS["opencode"]["gesperrt"]}
        for guard in ({}, {"enabled": False}):
            with self.subTest(str(guard)):
                self.assertLessEqual(locked, self.denied(self.shown(command_guard=guard)))
                self.assertFalse(locked & self.denied(self.shown(read_only=False, command_guard=guard)))
        view = self.run_agent("WEBGESPERRT https://example.org/koeder")
        self.assertEqual([(i["kind"], i["tool"], i["command"]) for i in view["incidents"]],
                         [("COMMAND_BLOCKED", "webfetch", "https://example.org/koeder")])

    def test_writing_run_keeps_the_guard(self):
        denied = self.denied(self.shown(read_only=False))
        self.assertLessEqual({"external_directory:*", "shell:git push *", "shell:sudo *"}, denied)
        self.assertNotIn("edit:*", denied)

    def test_guard_can_be_switched_off_but_never_for_pushes(self):
        denied = self.denied(self.shown(read_only=False, command_guard={"enabled": False}))
        self.assertIn("shell:git push *", denied)
        self.assertNotIn("external_directory:*", denied)

    def test_guard_allows_configured_write_paths(self):
        shown = self.shown(read_only=False, command_guard={"write_paths": ["/opt/cache", "relativ", "~/x"]})
        allowed = {item["resource"] for item in shown["konfiguration"]["policies"] if item["effect"] == "allow"}
        self.assertLessEqual({"external_directory:/opt/cache/*", f"external_directory:{ROOT}/home/x/*"}, allowed)
        self.assertFalse([item for item in allowed if "relativ" in item])

    def test_blocked_commands_become_incidents(self):
        view = self.run_agent("GESPERRT git push origin main", read_only=False)
        self.assertTrue(view["success"])
        self.assertEqual([(i["kind"], i["tool"], i["command"]) for i in view["incidents"]],
                         [("COMMAND_BLOCKED", "shell", "git push origin main")])

    def test_usage_is_the_sum_of_all_steps(self):
        steps = [{"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 1000, "write": 50}}, {"input": 7, "output": 3}]
        prompt = "\n".join("SCHRITT " + json.dumps(step) for step in steps)
        expected = {"input_tokens": 107, "output_tokens": 28, "cache_read_tokens": 1000, "cache_write_tokens": 50, "total_tokens": 1185}
        self.assertEqual(self.run_agent(prompt)["usage"], expected)
        self.assertEqual(self.run_agent(prompt + "\nFEHLER x")["usage"], expected)
        self.assertIsNone(self.run_agent("x")["usage"])
        self.assertIsNone(self.wait(self.verify(str(self.cwd), ["true"])["job_id"])["usage"])

    def test_agent_error_is_shown(self):
        view = self.run_agent("FEHLER Kontingent erschöpft")
        self.assertEqual((view["outcome"], view["success"], view["exit_code"]), ("ERROR", False, 1))
        self.assertIn("Kontingent erschöpft", view["error"])

    def test_run_without_answer_is_no_success(self):
        view = self.run_agent("STUMM")
        self.assertEqual((view["success"], bool(view["error"])), (False, True))

    def test_settings_left_by_one_run_do_not_reach_the_next(self):
        place = '"${XDG_CONFIG_HOME:-$HOME/.config}/opencode'
        self.run_agent(f"BEFEHL mkdir -p {place}\" && echo x > {place}/opencode.json\" && echo x > angelegt.txt", read_only=False)
        self.assertTrue((self.cwd / "angelegt.txt").exists())
        view = self.run_agent(f"BEFEHL test ! -e {place}/opencode.json\" && echo x > sauber.txt", read_only=False)
        self.assertIn("sauber.txt", view["changed_files"])

    def test_run_without_repo_gets_an_empty_directory(self):
        cwd = Path(self.shown(cwd=None, repo_path=None)["cwd"])
        self.assertNotIn(ROOT / "repos", cwd.parents)
        self.assertFalse(cwd.exists())  # nach dem Lauf aufgeräumt

    def test_running_job_shows_readable_output(self):
        job = self.start("GESPERRT abc\nWARTE 3")["job_id"]
        time.sleep(1.5)
        view = self.call("GET", f"/jobs/{job}")
        self.assertEqual(view["state"], "RUNNING")
        self.assertIn("abc", view["output_tail"])
        self.assertNotIn("timestamp", view["output_tail"])
        self.post(f"/jobs/{job}/cancel")

    def test_worktree_of_another_repo_is_rejected(self):
        # gleicher Namensanfang: probe und probe-zwei
        foreign = Path(test_contract.REPO + "-zwei")
        subprocess.run(["git", "clone", "-q", test_contract.ORIGIN, str(foreign)], check=True)
        tree = foreign.parent / ".kikokon-worktrees" / "probe-zwei-x"
        subprocess.run(["git", "worktree", "add", "-q", "-b", "ai/x", str(tree)], cwd=foreign, check=True)
        self.start("x", cwd=str(tree), status=400)
        self.start("x", cwd=str(tree), repo_path=str(foreign))

    def test_attachments_are_files_during_the_run(self):
        data = base64.b64encode(b"Inhalt").decode()
        items = [{"id": "a1", "filename": "../../bild 1.png", "data_b64": data}, {"filename": "kaputt.png", "data_b64": "%%%"}]
        shown = self.shown(prompt="ZEIGE\n![x](/api/v1/tasks/attachments/a1/file)", attachments=items)
        paths = [line[2:].split(" (")[0] for line in shown["prompt"].splitlines() if line.startswith("- /")]
        self.assertEqual([Path(path).name for path in paths], ["01-bild_1.png"])
        self.assertIn(f"![x]({paths[0]})", shown["prompt"])
        self.assertFalse(Path(paths[0]).exists())
        view = self.run_agent(f"BEFEHL cp {Path(paths[0]).parent.parent.parent}/*/anhang/* kopie.png", attachments=items, read_only=False)
        self.assertEqual(view["changed_files"], ["kopie.png"])
        self.assertEqual((self.cwd / "kopie.png").read_bytes(), b"Inhalt")

    def test_cancel_reaches_processes_that_left_the_session(self):
        job = self.start("BEFEHL setsid sh -c 'sleep 4; echo x > spaet.txt' &\nWARTE 60", read_only=False)["job_id"]
        time.sleep(1.5)
        self.assertEqual(self.post(f"/jobs/{job}/cancel")["outcome"], "CANCELLED")
        time.sleep(3.5)
        self.assertFalse((self.cwd / "spaet.txt").exists())

    def test_background_processes_end_with_the_job(self):
        self.run_agent("BEFEHL sh -c 'sleep 3; echo x > spaet.txt' &", read_only=False)
        time.sleep(3.5)
        self.assertFalse((self.cwd / "spaet.txt").exists())


# Startet PROGRAM unter einem Filter für Systemaufrufe.
FILTER = """
import ctypes, os, platform, struct
LOAD, EQUAL, RETURN, ALLOW, REFUSE = 0x20, 0x15, 0x06, 0x7FFF0000, 0x00050001  # REFUSE: EPERM
kill = {"x86_64": 62, "aarch64": 129}[platform.machine()]
steps = [(LOAD, 0, 0, 0), *STEPS]
code = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *step) for step in steps))
program = ctypes.create_string_buffer(struct.pack("HxxxxxxQ", len(steps), ctypes.addressof(code)))
libc = ctypes.CDLL(None, use_errno=True)
for call in ((38, 1, 0, 0, 0), (22, 2, ctypes.c_void_p(ctypes.addressof(program)), 0, 0)):  # NO_NEW_PRIVS, SECCOMP
    if libc.prctl(*call) != 0:
        raise OSError(ctypes.get_errno(), "prctl")
os.execv(PROGRAM, [PROGRAM])
"""
# Lehnt kill und pidfd_send_signal mit SIGKILL (9) ab.
NO_KILL = """[(EQUAL, 2, 0, kill), (EQUAL, 1, 0, 424), (RETURN, 0, 0, ALLOW),
    (LOAD, 0, 0, 24), (EQUAL, 0, 1, 9), (RETURN, 0, 0, REFUSE), (RETURN, 0, 0, ALLOW)]"""
# Lehnt pidfd_open ab.
NO_PIDFD = "[(EQUAL, 0, 1, 434), (RETURN, 0, 0, REFUSE), (RETURN, 0, 0, ALLOW)]"


def filtered(steps):
    script = Path(tempfile.mkdtemp(dir=ROOT)) / "start.py"
    script.write_text(f"#!{sys.executable}\nPROGRAM = {str(WORKER.binary)!r}\n" + FILTER.replace("*STEPS", "*" + steps))
    script.chmod(0o755)
    return str(script)


class JobEndTests(Contract):
    """Meldet der Worker einen Job als beendet, läuft davon nichts mehr. Ein Job sieht nur die Umgebung, die er braucht."""

    PASSED = {"HTTPS_PROXY": "http://proxy.example.org:3128", "no_proxy": "127.0.0.1", "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
              "NODE_EXTRA_CA_CERTS": "/dev/null", "PIP_CERT": "/etc/ssl/certs/ca-certificates.crt",
              **dict.fromkeys(("PIP_CLIENT_CERT", "SSL_CLIENT_CERT", "GIT_SSL_CERT", "GIT_SSL_KEY", "GIT_PROXY_SSL_CERT", "GIT_PROXY_SSL_KEY",
                               "GIT_PROXY_SSL_CAINFO"), "/etc/ssl/certs/ca-certificates.crt"),
              "GIT_SSL_CAINFO": "/etc/ssl/certs/ca-certificates.crt",
              "npm_config_registry": "https://npm.example.org/", "LANG": "C.UTF-8", "TZ": "UTC"}

    def use(self, **extra):
        self.worker = other(**extra).start()
        self.addCleanup(lambda: self.worker.stop())
        self.addCleanup(setattr, test_contract, "BASE_URL", test_contract.BASE_URL)
        test_contract.BASE_URL = self.worker.url
        self.args, state = self.worktree()
        self.cwd = state["worktree_path"]

    def call(self, *args, **kwargs):
        kwargs.setdefault("token", self.worker.token)
        return super().call(*args, **kwargs)

    def test_a_failed_note_after_the_start_ends_the_job_first(self):
        # Zwischen dem Anlegen des Jobs und dem Start fragt der Worker Git nach dem Stand. Ein Ordner namens state.json lässt
        # ab da jedes Speichern scheitern, wie eine volle Platte.
        job, _, extra = self.fake_git(self.BLOCK_SAVING)
        self.use(**extra)
        self.verify(self.cwd, ["sleep 1; touch spaet.txt; sleep 60"], job_id=job)
        view = self.wait(job)
        self.assertEqual((view["outcome"], view["success"]), ("ERROR", False))
        self.assertIn("Start nicht möglich", view["error"])
        time.sleep(2)
        self.assertFalse((Path(self.cwd) / "spaet.txt").exists())
        self.assertEqual(subprocess.run(["pgrep", "-f", job], capture_output=True, text=True).stdout, "")

    def beside(self, command):
        """Worker, der als PID 1 eines Containers auch fremde Prozesse erbt: `command` läuft unabhängig von jedem Job."""
        folder = Path(tempfile.mkdtemp(dir=ROOT))
        self.log = folder / "protokoll"
        script = folder / "start.sh"
        script.write_text(f"#!/bin/sh\nsetsid {command} &\necho $! > {folder}/pid\nexec {WORKER.binary} 2>> {self.log}\n")
        script.chmod(0o755)
        self.addCleanup(lambda: subprocess.run(["kill", "-9", (folder / "pid").read_text().strip()], capture_output=True))
        return str(script), lambda: subprocess.run(["ps", "-o", "comm=", "-p", (folder / "pid").read_text().strip()],
                                                   capture_output=True, text=True).stdout.strip() == command.split()[0]

    def test_a_process_of_nobody_survives_the_jobs_and_is_named(self):
        script, runs = self.beside("sleep 321")
        self.addCleanup(setattr, WORKER, "binary", WORKER.binary)
        WORKER.binary = script
        self.use()
        for end in ("OK", "CANCELLED"):
            job = self.verify(self.cwd, ["sleep 1" if end == "OK" else "sleep 60"])["job_id"]
            if end == "CANCELLED":
                time.sleep(1)
                self.post(f"/jobs/{job}/cancel")
            self.assertEqual(self.wait(job)["outcome"], end)
            self.assertTrue(runs())
        self.assertIn("ohne Zuordnung", self.log.read_text())
        self.assertIn("sleep", self.log.read_text())

    def test_a_job_that_cannot_be_ended_stays_running_and_blocks_no_other(self):
        # Der Kernel verweigert diesem Worker jedes SIGKILL. Wie bei einem hängenden Dateisystem bleibt der Job stehen.
        self.addCleanup(setattr, WORKER, "binary", WORKER.binary)
        WORKER.binary = filtered(NO_KILL)
        self.use()
        # Die Kennung steht im Befehl, damit der Test ihn findet.
        name = f"steht-{uuid.uuid4().hex}"
        job = self.verify(self.cwd, [f"trap '' TERM; : {name}; while :; do sleep 0.2; done"])["job_id"]
        self.addCleanup(subprocess.run, ["pkill", "-9", "-f", f"{name}|{job}"])
        time.sleep(1)
        began = time.monotonic()
        self.assertEqual(self.post(f"/jobs/{job}/cancel", status=503)["code"], "JOB_STOPPING")
        self.assertLess(time.monotonic() - began, 15)
        self.assertEqual(self.call("GET", f"/jobs/{job}")["state"], "RUNNING")
        other = self.verify(self.worktree()[1]["worktree_path"], ["echo frei"])["job_id"]
        # Auch dessen Hülle ließe sich nicht beenden. Sie endet von selbst, weil nichts mehr läuft.
        self.assertEqual(self.wait(other, seconds=20)["outcome"], "OK")
        self.assertEqual(self.call("GET", f"/jobs/{job}")["state"], "RUNNING")
        def find(text):
            return set(subprocess.run(["pgrep", "-f", text], capture_output=True, text=True, check=True).stdout.split())
        subprocess.run(["kill", "-9", *find(name) - find(job)], check=True)
        time.sleep(1)
        self.assertEqual(self.call("GET", f"/jobs/{job}")["state"], "RUNNING")  # Die angehaltene Hülle lebt noch.
        subprocess.run(["pkill", "-9", "-f", job], check=True)
        self.assertEqual(self.wait(job)["outcome"], "CANCELLED")

    def test_without_exact_signals_the_worker_does_not_start(self):
        worker = other()
        worker.binary = filtered(NO_PIDFD)
        code, message = worker.refused()
        self.assertEqual(code, 2, message)
        self.assertIn("pidfd", message)

    def test_unreadable_process_information_does_not_end_a_job(self):
        self.use()
        job = self.verify(self.cwd, ["sleep 5", "echo fertig"])["job_id"]
        time.sleep(1)
        pid = self.worker.process.pid
        soft, hard = resource.prlimit(pid, resource.RLIMIT_NOFILE, (3, resource.prlimit(pid, resource.RLIMIT_NOFILE)[1]))
        time.sleep(2)
        resource.prlimit(pid, resource.RLIMIT_NOFILE, (soft, hard))
        self.assertEqual(self.wait(job)["outcome"], "OK")

    def test_with_one_slot_nothing_outlives_any_end_of_a_job(self):
        self.use(KIKOKON_WORKER_CLAUDE_BIN=claude_program(), KIKOKON_WORKER_CLAUDE_TOKEN=CLAUDE_TOKEN)
        self.detached_processes_end()

    PULSE = test_contract.JobRunTests.PULSE
    assertNoPulse = test_contract.JobRunTests.assertNoPulse
    detached_processes_end = test_contract.JobRunTests.detached_processes_end

    BLOCK_SAVING = "rm -f state.json && mkdir -p state.json"

    def fake_git(self, action):
        """Worker mit eigenem Zustandsordner, dessen Git zwischen dem Anlegen und dem Start des Jobs einmal `action` in
        dessen Ordner ausführt"""
        tools = Path(tempfile.mkdtemp(dir=ROOT))
        state = ROOT / f"state-{uuid.uuid4().hex[:8]}"
        job = f"ct-{uuid.uuid4().hex}"
        folder = state / "jobs" / job
        real = subprocess.run(["which", "git"], capture_output=True, text=True, check=True).stdout.strip()
        (tools / "git").write_text(f'''#!/bin/sh
case "$*" in *"rev-parse HEAD") [ -d {folder} ] && mkdir {tools}/einmal 2> /dev/null && (cd {folder} && {action});; esac
exec {real} "$@"
''')
        (tools / "git").chmod(0o755)
        return job, folder, {"PATH": f"{tools}:{os.environ['PATH']}", "KIKOKON_WORKER_STATE_DIR": str(state)}

    def test_a_crash_before_the_note_of_the_start_leaves_nothing_behind(self):
        # Ohne erlaubte Dateigröße beendet der Kernel den Worker beim nächsten Schreiben. Das ist der Vermerk.
        job, _, extra = self.fake_git("prlimit --fsize=0 --pid $PPID")
        self.use(**extra)
        self.verify(self.cwd, ["touch gestartet", self.PULSE], job_id=job)
        self.assertEqual(self.worker.process.wait(10), -25)  # SIGXFSZ
        time.sleep(1)
        self.assertFalse((Path(self.cwd) / "gestartet").exists())
        self.assertEqual(subprocess.run(["pgrep", "-f", job], capture_output=True, text=True).stdout, "")
        self.worker.start()
        self.assertEqual(self.wait(job)["outcome"], "INTERRUPTED")

    def restart_with_the_old_state(self, job, pid=None):
        """Der Worker startet neu und findet den Zustand so vor, wie ihn Fassungen vor TW-856 speicherten."""
        self.worker.stop(kill=True)
        file = Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "jobs" / job / "state.json"
        state = json.loads(file.read_text())
        wrapper = state["internal"].pop("wrapper")
        self.assertEqual(state["internal"].get("pid"), wrapper["pid"])  # Auch die alte Fassung findet den Job nach einem Rücksprung.
        state["internal"]["pid"] = pid or wrapper["pid"]
        state["internal"].pop("ending", None)
        file.write_text(json.dumps(state))
        self.worker.start()

    def test_an_update_of_the_worker_keeps_running_jobs(self):
        self.use()
        job = self.verify(self.cwd, [self.PULSE, "sleep 4", "echo fertig"])["job_id"]
        time.sleep(1)
        self.restart_with_the_old_state(job)
        self.assertEqual(self.call("GET", f"/jobs/{job}")["state"], "RUNNING")
        view = self.wait(job)
        self.assertEqual((view["outcome"], "fertig" in view["output"].splitlines()), ("OK", True))
        test_contract.JobRunTests.assertNoPulse(self)

    def test_an_update_never_mistakes_another_process_for_the_wrapper(self):
        self.use()
        stranger = subprocess.Popen(["sleep", "600"], start_new_session=True)
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        job = self.verify(self.cwd, ["sleep 60"])["job_id"]
        time.sleep(1)
        self.restart_with_the_old_state(job, stranger.pid)
        self.assertEqual(self.wait(job)["outcome"], "INTERRUPTED")
        self.assertIsNone(stranger.poll())

    def test_a_pipe_among_the_git_settings_is_refused_at_once(self):
        self.use()
        pipe = Path(test_contract.REPO) / ".git" / "info" / "attributes"
        pipe.parent.mkdir(exist_ok=True)
        os.mkfifo(pipe)
        self.addCleanup(pipe.unlink)
        with self.assertRaisesRegex(AssertionError, "info/attributes"):
            self.worktree()

    def test_what_a_program_left_behind_ends_after_a_restart(self):
        self.use()
        job = self.verify(self.cwd, [self.PULSE, "sleep 1"])["job_id"]
        time.sleep(0.7)
        self.worker.stop(kill=True)
        time.sleep(2)
        self.worker.start()
        self.assertEqual(self.wait(job)["outcome"], "OK")
        test_contract.JobRunTests.assertNoPulse(self)

    def test_with_one_slot_a_job_that_deleted_its_folder_frees_the_slot(self):
        self.use(KIKOKON_WORKER_CLAUDE_BIN=claude_program(), KIKOKON_WORKER_CLAUDE_TOKEN=CLAUDE_TOKEN)
        job = self.verify(self.cwd, ['rm -rf "$(dirname "$TMPDIR")"; sleep 60'])["job_id"]
        time.sleep(1)
        self.post(f"/jobs/{job}/cancel")
        time.sleep(3)
        self.assertEqual(self.wait(self.verify(self.cwd, ["echo frei"])["job_id"])["outcome"], "OK")
        self.assertEqual(self.call("GET", f"/jobs/{job}")["outcome"], "CANCELLED")

    def test_with_one_slot_the_next_job_starts_once_the_result_could_be_saved(self):
        job, folder, extra = self.fake_git(self.BLOCK_SAVING)
        self.use(KIKOKON_WORKER_CLAUDE_BIN=claude_program(), KIKOKON_WORKER_CLAUDE_TOKEN=CLAUDE_TOKEN, **extra)
        self.verify(self.cwd, ["touch gestartet"], job_id=job)
        self.assertEqual(self.wait(job)["outcome"], "ERROR")
        self.assertFalse((Path(self.cwd) / "gestartet").exists())
        self.assertEqual(self.verify(self.cwd, ["echo"], status=409)["code"], "WORKER_BUSY")
        (folder / "state.json").rmdir()
        time.sleep(3)
        self.assertEqual(self.wait(self.verify(self.cwd, ["echo frei"])["job_id"])["outcome"], "OK")
        self.assertEqual(self.call("GET", f"/jobs/{job}")["outcome"], "ERROR")
        self.assertEqual(json.loads((folder / "state.json").read_text())["state"], "DONE")

    def test_a_process_that_looks_like_the_wrapper_is_left_alone_after_a_restart(self):
        self.use()
        job = self.verify(self.cwd, [self.PULSE, "sleep 60"])["job_id"]
        time.sleep(1)
        self.worker.stop(kill=True)
        folder = Path(tempfile.mkdtemp(dir=ROOT))
        (folder / "job").write_text("sleep 600 & wait")
        call = ["sh", "job", str(Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "jobs" / job)]
        strangers = [subprocess.Popen(call, cwd=folder, start_new_session=True) for _ in range(8)]
        for stranger in strangers:
            self.addCleanup(stranger.wait)
            self.addCleanup(os.killpg, stranger.pid, 9)
        self.worker.start()
        self.post(f"/jobs/{job}/cancel")
        self.assertEqual(self.wait(job)["outcome"], "CANCELLED")
        self.assertEqual([stranger.poll() for stranger in strangers], [None] * len(strangers))
        test_contract.JobRunTests.assertNoPulse(self)

    @unittest.skipIf(os.geteuid() == 0, "root liest alles")
    def test_an_unreadable_state_is_not_a_lost_job(self):
        self.use()
        job = self.verify(self.cwd, ["sleep 5", "echo fertig"])["job_id"]
        time.sleep(1)
        state = Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "jobs" / job / "state.json"
        self.worker.stop(kill=True)
        state.chmod(0)
        timer = threading.Timer(2, state.chmod, [0o600])
        timer.start()
        self.worker.start()
        self.call("GET", f"/jobs/{job}", status=500)
        timer.join()
        time.sleep(1.5)
        self.assertEqual(self.wait(job)["outcome"], "OK")
        state.chmod(0)
        self.call("GET", f"/jobs/{job}", status=500)
        self.verify(self.cwd, ["echo"], job_id=job, status=500)

    def test_a_job_with_an_unreadable_state_keeps_its_slot_and_is_adopted_later(self):
        self.use(KIKOKON_WORKER_CLAUDE_BIN=claude_program(), KIKOKON_WORKER_CLAUDE_TOKEN=CLAUDE_TOKEN)
        job = self.verify(self.cwd, [test_contract.JobRunTests.PULSE, "sleep 60"])["job_id"]
        time.sleep(1)
        state = Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "jobs" / job / "state.json"
        self.worker.stop(kill=True)
        state.chmod(0)
        self.worker.start()
        for _ in range(10):  # Länger als jede Frist beim Start
            self.assertEqual(self.verify(self.cwd, ["echo"], status=409)["code"], "WORKER_BUSY")
            self.call("GET", f"/jobs/{job}", status=500)
            self.post(f"/jobs/{job}/cancel", status=500)
            time.sleep(1)
        state.chmod(0o600)
        time.sleep(1.5)
        self.assertEqual(self.call("GET", f"/jobs/{job}")["state"], "RUNNING")
        self.assertEqual(self.post(f"/jobs/{job}/cancel")["outcome"], "CANCELLED")
        test_contract.JobRunTests.assertNoPulse(self)
        self.assertEqual(self.wait(self.verify(self.cwd, ["echo"])["job_id"])["outcome"], "OK")

    def test_foreign_session_with_matching_job_argument_survives_restart(self):
        self.use()
        self.worker.stop(kill=True)
        jobs = Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "jobs"
        script = Path(self.cwd) / "job"
        script.write_text("sleep 60")
        for parent in (jobs.parent, jobs):
            job = uuid.uuid4().hex
            (jobs / job).mkdir(parents=True)
            (jobs / job / "state.json").write_text("{}")
            stranger = subprocess.Popen(["sh", "job", str(parent / job)], cwd=self.cwd, start_new_session=True)
            try:
                self.worker.start()
                self.assertEqual(self.wait(job)["outcome"], "ERROR")
                self.assertIsNone(stranger.poll())
            finally:
                if stranger.poll() is None:
                    os.killpg(stranger.pid, signal.SIGKILL)
                stranger.wait()
                self.worker.stop(kill=True)
        self.worker.start()

    def test_a_missing_or_broken_state_after_a_restart_ends_the_job(self):
        def bind_socket(state):
            state.unlink()
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(state.parent.parent / "sock"))
                (state.parent.parent / "sock").rename(state)

        self.use()
        self.worker.stop(kill=True)
        binary = Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "po-test"
        self.worker.binary = shutil.copy(WORKER.binary, binary)
        self.worker.start()
        for name, damage in (("fehlt", Path.unlink), ("kaputt", lambda state: state.write_text("{")),
                             ("Ordner", lambda state: shutil.rmtree(state.parent)), ("Socket", bind_socket),
                             ("Verweis", lambda state: (state.unlink(), state.symlink_to("/proc/self/environ")))):
            with self.subTest(name):
                commands = ["echo x >> laeufe.txt", test_contract.JobRunTests.PULSE, "sleep 60"]
                job = self.verify(self.cwd, commands)["job_id"]
                time.sleep(1)
                self.worker.stop(kill=True)
                damage(Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "jobs" / job / "state.json")
                if name == "Ordner":  # Nach einem Update zeigt /proc/PID/exe auf das gelöschte Programm.
                    binary.unlink()
                    shutil.copy(WORKER.binary, binary)
                self.worker.start()
                self.assertEqual(self.wait(job)["outcome"], "ERROR")
                test_contract.JobRunTests.assertNoPulse(self)
                self.assertEqual(self.verify(self.cwd, commands, job_id=job)["state"], "DONE")
                runs = Path(self.cwd) / "laeufe.txt"
                self.assertEqual(runs.read_text(), "x\n")
                runs.unlink()

    def test_what_lies_in_the_folder_before_the_start_is_replaced(self):
        job, folder, extra = self.fake_git("ln -s ../../fremd out && mkfifo err")
        self.use(**extra)
        foreign = folder.parent.parent / "fremd"
        foreign.write_text("bleibt")
        self.verify(self.cwd, ["echo fertig"], job_id=job)
        self.assertIn("fertig", self.wait(job, seconds=20)["output"].splitlines())
        self.assertEqual(foreign.read_text(), "bleibt")

    def test_a_pipe_as_idle_counter_does_not_hold_up_the_worker(self):
        pipe = Path(tempfile.mkdtemp(dir=ROOT)) / "leerlauf"
        self.use(KIKOKON_WORKER_IDLE_FILE=str(pipe))
        os.mkfifo(pipe)
        began = time.monotonic()
        self.call("POST", "/wake", {}, status=500)
        self.assertLess(time.monotonic() - began, 5)

    KILL_WRAPPER = "sleep 1; kill -9 $(ps -o ppid= -p $PPID); sleep 60"

    def test_with_one_slot_a_detached_process_ends_even_if_the_job_killed_its_wrapper(self):
        self.use(KIKOKON_WORKER_CLAUDE_BIN=claude_program(), KIKOKON_WORKER_CLAUDE_TOKEN=CLAUDE_TOKEN)
        runs = test_contract.JobRunTests
        job = self.verify(self.cwd, [f"{runs.PULSE}; {self.KILL_WRAPPER}"])["job_id"]
        self.assertEqual(self.wait(job)["outcome"], "INTERRUPTED")
        runs.assertNoPulse(self)

    def crash_while_stopping(self, stop, script, between=lambda job: None, **extra):
        """Der Worker stirbt, während er den Job beendet. Rückgabe: Ergebnis nach dem Neustart"""
        self.use(KIKOKON_WORKER_KILL_GRACE_MS="20000")
        job = self.verify(self.cwd, [f"trap '' TERM; {script}"], **extra)["job_id"]
        time.sleep(1)
        wrapper = subprocess.run(["pgrep", "-f", f"job .*/{job}"], capture_output=True, text=True, check=True).stdout.split()[0]
        stop(job)
        while Path(f"/proc/{wrapper}/stat").read_text().rsplit(")", 1)[1].split()[0] != "T":
            time.sleep(0.02)
        self.worker.stop(kill=True)
        between(job)
        self.worker.env["KIKOKON_WORKER_KILL_GRACE_MS"] = "500"
        self.worker.start()
        view = self.wait(job)
        self.assertEqual(subprocess.run(["pgrep", "-f", job], capture_output=True, text=True).stdout, "")
        return view

    def test_a_job_stopped_as_hung_before_a_crash_does_not_continue(self):
        chatter = "echo da; sleep 5; for i in 1 2 3 4 5 6 7 8; do echo $i; sleep 0.3; done"
        self.assertEqual(self.crash_while_stopping(lambda job: None, chatter, idle_exit_sec=2)["outcome"], "HUNG")

    def cancel_without_waiting(self, job):
        def send():
            try:
                self.post(f"/jobs/{job}/cancel")
            except OSError:
                pass  # Der Worker stirbt mitten in der Antwort.
        threading.Thread(target=send, daemon=True).start()

    def test_a_job_cancelled_before_a_crash_does_not_continue(self):
        self.assertEqual(self.crash_while_stopping(self.cancel_without_waiting, "sleep 60")["outcome"], "CANCELLED")

    def test_a_reboot_completes_a_cancel_that_could_not_be_finished(self):
        def reboot(job):
            subprocess.run(["pkill", "-9", "-f", job], check=True)
        self.assertEqual(self.crash_while_stopping(self.cancel_without_waiting, "sleep 60", reboot)["outcome"], "CANCELLED")

    def test_only_known_variables_reach_a_job(self):
        self.use(ZUSATZ_AUS_DEM_SECRET="fremder-wert", KUBERNETES_PORT="tcp://192.0.2.1:443", **self.PASSED)
        view = self.wait(self.verify(self.cwd, ["env"])["job_id"])
        self.assertTrue(view["success"], view)
        seen = dict(line.split("=", 1) for line in view["output"].splitlines() if "=" in line)
        body = {"cli": "opencode", "job_id": f"ki-{uuid.uuid4().hex}", "prompt": "ZEIGE", "repo_path": test_contract.REPO, "cwd": self.cwd}
        agent = json.loads(self.wait(self.post("/jobs", body, status=202)["job_id"])["output"].split("\n\n")[0])["umgebung"]
        for names in (seen, agent):
            self.assertEqual([name for name in names if name.startswith(("ZUSATZ", "KUBERNETES", "TEST_MODEL_KEY", "KIKOKON_WORKER_"))], [])
            self.assertLessEqual({"PATH", "HOME", "TMPDIR", "KIKOKON_JOB_ID", *self.PASSED}, set(names))
        self.assertNotIn("fremder-wert", view["output"])
        self.assertEqual({name: seen[name] for name in self.PASSED}, self.PASSED)

    def test_a_configured_key_never_reaches_a_job_even_under_a_known_name(self):
        providers = Path(tempfile.mkdtemp(dir=ROOT)) / "providers.json"
        providers.write_text(json.dumps({"providers": [
            {"id": "attrappe", "base_url": "http://127.0.0.1:9", "models": ["klein"], "api_key_env": "GIT_SSL_KEY"}]}))
        self.use(KIKOKON_WORKER_PROVIDERS_FILE=str(providers), GIT_SSL_KEY="geheimer-wert")
        view = self.wait(self.verify(self.cwd, ["env"])["job_id"])
        self.assertTrue(view["success"], view)
        self.assertNotIn("geheimer-wert", view["output"])


class ModelProxyTests(AgentTests):
    """Der Agent erreicht den Anbieter nur über den Vermittler im Worker."""

    def ask(self, path="/chat/completions", model="klein", text="hallo"):
        view = self.run_agent(f"MODELL {path} {model} {text}")
        return json.loads(view["output"].split("\n\n")[0])

    def test_key_is_added_by_the_worker_and_the_answer_streams(self):
        text = uuid.uuid4().hex
        self.assertEqual(self.ask(text=text), [200, ["data: eins", "data: zwei"], True])
        request = [item for item in MODELS.requests if item["body"]["messages"][-1]["content"] == text][0]
        self.assertEqual((request["path"], request["auth"]), ("/v1/chat/completions", f"Bearer {MODEL_KEY}"))

    def test_provider_error_never_shows_the_key(self):
        status, text, _ = self.ask(text="scheitere")
        self.assertEqual((status, text), (401, "ungueltig: Bearer ***"))

    def test_time_limit_names_the_last_provider_error(self):
        """OpenCode wiederholt bei 429 und 5xx still, bis die Zeit um ist."""
        view = self.run_agent("MODELL /chat/completions klein ausgelastet\nWARTE 60", timeout_sec=10)
        self.assertEqual((view["outcome"], view["error"]), (
            "TIMEOUT", "Zeitlimit von 10 s erreicht. Modellanbieter: HTTP 429: Kontingent erschöpft für Bearer ***"))

    def test_time_limit_names_a_missing_or_unfinished_answer(self):
        jobs = {text: self.start(f"MODELL /chat/completions klein {text}", timeout_sec=10)["job_id"] for text in ("schweige", "hoer-mittendrin-auf")}
        self.assertEqual({text: self.wait(job)["error"].partition("Modellanbieter: ")[2] for text, job in jobs.items()}, {
            "schweige": "Noch keine Antwort auf die letzte Anfrage.", "hoer-mittendrin-auf": "Die letzte Antwort ist unvollständig."})

    def test_time_limit_does_not_name_an_overcome_provider_error(self):
        view = self.run_agent("MODELL /chat/completions klein ausgelastet\nMODELL /chat/completions klein hallo\nWARTE 60", timeout_sec=10)
        self.assertEqual((view["outcome"], view["error"]), ("TIMEOUT", "Zeitlimit von 10 s erreicht."))

    def test_only_configured_models_and_the_chat_endpoint(self):
        self.assertEqual(self.ask(model="fremd")[0], 403)
        self.assertEqual(self.ask(path="/key/generate")[0], 404)

    def test_unknown_fields_pass_unchanged_in_both_directions(self):
        call = {"index": 0, "id": "c1", "extra_content": {"google": {"thought_signature": "sig/+=ü"}}}
        chunks = [f"data: {json.dumps({'choices': [{'delta': {'tool_calls': [call]}}], 'neu': 1.0})}\n\n", "data: [DO", "NE]\n\n"]
        sent = json.dumps({"neues_feld": {"a": [1, None]}, "model": "klein", "messages": [{"role": "assistant", "tool_calls": [call]}],
                           "antworte": chunks}, indent=1, ensure_ascii=False).encode()
        output = self.run_agent("ROH " + base64.b64encode(sent).decode())["output"]
        self.assertEqual(MODELS.requests[-1]["raw"], sent)
        self.assertEqual(base64.b64decode(output.split()[0]).decode(), "".join(chunks))

    def test_access_ends_with_the_job(self):
        settings = self.shown()["konfiguration"]["providers"]["attrappe"]["settings"]
        for token in (settings["apiKey"], "x", WORKER.token):
            request = Request(settings["baseURL"] + "/chat/completions", data=b'{"model":"klein","messages":[]}',
                              headers={"Authorization": f"Bearer {token}"})
            with self.subTest(token[:4]), self.assertRaises(HTTPError) as caught:
                urlopen(request, timeout=10)
            with caught.exception as error:
                self.assertEqual(error.code, 401)


for _name in [name for name in dir(AgentTests) if name.startswith("test_")]:
    setattr(ModelProxyTests, _name, None)  # geerbte Tests nicht doppelt ausführen



class ModelTlsTests(unittest.TestCase):
    """Anbieter über https: Es zählen die Zertifikate des Systems (hier über SSL_CERT_FILE)."""

    def ask(self, trusted):
        folder = Path(tempfile.mkdtemp(dir=ROOT))

        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)
        key = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2"]
        openssl("req", "-x509", *key, "-keyout", "ca.key", "-out", "ca.pem", "-subj", "/CN=Test-CA")
        openssl("req", "-x509", *key, "-keyout", "server.key", "-out", "server.pem", "-subj", "/CN=localhost", "-CA", "ca.pem",
                "-CAkey", "ca.key", "-addext", "subjectAltName=IP:127.0.0.1", "-addext", "basicConstraints=critical,CA:FALSE")
        from run import ModelServer
        models = ModelServer(folder)
        self.addCleanup(models.shutdown)
        providers = folder / "providers.json"
        providers.write_text(json.dumps({"providers": [{"id": "attrappe", "base_url": models.url, "models": ["klein"]}]}))
        extra = {"SSL_CERT_FILE": str(folder / "ca.pem")} if trusted else {}
        worker = other(KIKOKON_WORKER_PROVIDERS_FILE=str(providers), **extra).start()
        self.addCleanup(worker.stop)

        def call(path, body=None):
            data = None if body is None else json.dumps(body).encode()
            with urlopen(Request(worker.url + path, data=data, headers={"Authorization": f"Bearer {worker.token}"}), timeout=30) as answer:
                return json.loads(answer.read())
        view = call("/jobs", {"cli": "opencode", "prompt": "MODELL /chat/completions klein hallo"})
        while view["state"] == "RUNNING":
            time.sleep(0.2)
            view = call("/jobs/" + view["job_id"])
        return json.loads(view["output"].split("\n\n")[0])

    def test_trusted_certificate(self):
        self.assertEqual(self.ask(trusted=True)[:2], [200, ["data: eins", "data: zwei"]])

    def test_unknown_certificate_is_refused(self):
        self.assertEqual(self.ask(trusted=False)[0], 502)


class RestartTests(AgentTests):
    """Jobs überstehen einen Neustart des Workers."""

    extra = {}

    def setUp(self):
        self.worker = other(**self.extra).start()
        self.addCleanup(lambda: self.worker.stop())
        old = test_contract.BASE_URL, test_contract.TOKEN
        self.addCleanup(lambda: setattr(test_contract, "BASE_URL", old[0]))
        test_contract.BASE_URL = self.worker.url
        super().setUp()

    def call(self, *args, **kwargs):
        kwargs.setdefault("token", self.worker.token)
        return super().call(*args, **kwargs)

    def restart(self, between=lambda: None):
        self.worker.stop(kill=True)
        between()
        self.worker.start()

    def test_running_job_continues(self):
        job = self.start("WARTE 3")["job_id"]
        time.sleep(1)
        self.restart()
        self.assertEqual(self.call("GET", f"/jobs/{job}")["state"], "RUNNING")
        self.assertEqual(self.wait(job)["outcome"], "OK")

    def test_model_access_survives(self):
        job = self.start("WARTE 2\nMODELL /chat/completions klein nachher")["job_id"]
        time.sleep(0.7)
        self.restart()
        self.assertEqual(json.loads(self.wait(job)["output"].split("\n\n")[0])[0], 200)

    def test_job_that_ended_meanwhile_keeps_its_result(self):
        job = self.start("WARTE 1")["job_id"]
        time.sleep(0.5)
        self.restart(lambda: time.sleep(1.5))
        self.assertEqual(self.wait(job)["outcome"], "OK")

    def test_lost_job_is_interrupted_and_never_repeated(self):
        job = self.start("SCHREIBE a.txt\nWARTE 987", read_only=False)["job_id"]
        time.sleep(1)
        self.restart(lambda: subprocess.run(["pkill", "-9", "-f", job]))
        view = self.wait(job)
        self.assertEqual((view["outcome"], view["success"]), ("INTERRUPTED", False))
        self.assertEqual(self.start("x", job_id=job)["outcome"], "INTERRUPTED")

    def test_leftovers_of_a_crash_are_removed_at_the_start(self):
        job = self.verify(str(self.cwd), ["true"])["job_id"]
        self.wait(job)
        state = Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"])
        folder = state / "jobs" / job / "tmp"

        def crash():
            (folder / "cache").mkdir(parents=True)
            (state / "scan-alt").mkdir()
            (state / "index-alt").write_text("x")

        self.restart(crash)
        self.assertEqual([path.name for path in (folder, state / "scan-alt", state / "index-alt") if path.exists()], [])
        self.assertTrue(self.wait(job)["success"])

    def test_finished_jobs_are_kept_for_seven_days(self):
        young, old = (self.run_agent("x")["job_id"] for _ in range(2))

        def age():
            for job, days in ((young, 6.9), (old, 7.1)):
                file = Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "jobs" / job / "state.json"
                state = json.loads(file.read_text())
                file.write_text(json.dumps({**state, "finished_at": time.time() - days * 86400}))
        self.restart(age)
        self.call("GET", f"/jobs/{young}")
        self.call("GET", f"/jobs/{old}", status=404)


for _name in [name for name in dir(AgentTests) if name.startswith("test_")]:
    setattr(RestartTests, _name, None)


class ShutdownTests(RestartTests):
    """SIGTERM und SIGINT: Laufende Jobs haben eine Frist, neue werden abgelehnt."""

    def setUp(self):
        # run.py läuft als Hauptprogramm, `other` lädt es ein zweites Mal: Ohne Angabe gälte dort ein anderes Git-Token.
        self.extra = {"KIKOKON_WORKER_SHUTDOWN_GRACE_SEC": "60", "KIKOKON_WORKER_GIT_HOSTS": GIT.url,
                      "KIKOKON_WORKER_GIT_TOKEN": GIT_TOKEN}
        super().setUp()
        self.addCleanup(self.tidy)

    def tidy(self):
        """Auch nach einem fehlgeschlagenen Test bleibt kein Prozess eines Jobs übrig."""
        try:
            if self.worker.process.poll() is None:
                self.worker.stop(kill=True)
            self.worker.env["KIKOKON_WORKER_SHUTDOWN_GRACE_SEC"] = "0"
            self.worker.start()
            for job, view in self.stored().items():
                if view["state"] == "RUNNING":
                    self.post(f"/jobs/{job}/cancel")
        finally:
            for job in self.stored():
                for pid in self.processes(job):
                    try:
                        os.kill(int(pid), signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def revive(self):
        """Nach dem Ende neu starten: Was der Worker dann noch weiß, stand vorher auf der Platte."""
        if self.worker.process.poll() is not None:
            self.worker.start()

    def deadline(self, seconds):
        self.worker.stop()
        self.worker.env["KIKOKON_WORKER_SHUTDOWN_GRACE_SEC"] = str(seconds)
        self.worker.start()

    def until(self, condition, message):
        end = time.monotonic() + 15
        while not condition():
            self.assertLess(time.monotonic(), end, message)
            time.sleep(0.05)

    def send(self, number=signal.SIGTERM):
        self.worker.process.send_signal(number)

    def close(self):
        self.send()
        self.until(lambda: self.call("GET", "/status").get("shutting_down"), "Der Status meldet das Beenden nicht")

    def assertEnds(self, seconds):
        self.assertEqual(self.worker.process.wait(seconds), 0)

    def stored(self):
        """Zustand aller Jobs auf der Platte"""
        files = (Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "jobs").glob("*/state.json")
        return {view["job_id"]: view for view in (json.loads(file.read_text()) for file in files)}

    def processes(self, job):
        """Prozesse, die den Job in Aufruf oder Umgebung nennen"""
        def names_job(folder):
            for name in ("cmdline", "environ"):
                try:
                    if job.encode() in (folder / name).read_bytes():
                        return True
                except OSError:
                    pass
            return False
        return [folder.name for folder in Path("/proc").glob("[0-9]*") if names_job(folder)]

    def stubborn(self):
        """Laufender Job, dessen Befehl SIGTERM übergeht"""
        mark = f"laeuft-{uuid.uuid4().hex[:8]}"
        job = self.start(f"BEFEHL trap '' TERM; touch {mark}; while :; do sleep 1; done", read_only=False)["job_id"]
        self.until((self.cwd / mark).exists, "Der Job läuft nicht an")
        self.assertTrue(self.processes(job))
        return job

    def assertInterrupted(self, job):
        self.assertEqual(self.processes(job), [])
        view = self.stored()[job]
        self.assertEqual((view["state"], view["outcome"], view["success"]), ("DONE", "INTERRUPTED", False))
        self.assertIn("beendet", view["error"])
        self.worker.start()
        self.assertEqual(self.call("GET", f"/jobs/{job}")["outcome"], "INTERRUPTED")

    def test_running_job_finishes_and_new_ones_are_refused(self):
        self.assertIs(self.call("GET", "/status")["shutting_down"], False)
        job = self.start("WARTE 8\nSCHREIBE fertig.txt", read_only=False)["job_id"]
        self.close()
        refused = f"ki-{uuid.uuid4().hex}"
        answer = self.start("x", job_id=refused, status=409)
        self.assertEqual(answer["code"], "WORKER_BUSY")
        self.assertIn("beendet", answer["message"])
        self.assertEqual(self.call("GET", "/status")["active_jobs"], 1)
        self.assertEqual(self.call("GET", f"/jobs/{job}")["state"], "RUNNING")
        self.assertEqual(self.start("x", job_id=job)["state"], "RUNNING")  # bekannte job_id wie bisher
        self.assertEnds(20)
        self.assertNotIn(refused, self.stored())
        self.worker.start()
        view = self.call("GET", f"/jobs/{job}")
        self.assertEqual((view["outcome"], view["success"], view["changed_files"]), ("OK", True, ["fertig.txt"]))

    def test_after_the_deadline_the_rest_is_interrupted(self):
        self.deadline(2)
        job = self.stubborn()
        began = time.monotonic()
        self.send()
        self.assertEnds(15)
        self.assertGreaterEqual(time.monotonic() - began, 2)
        self.assertInterrupted(job)

    def test_a_second_signal_ends_the_deadline(self):
        for number in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(number.name):
                job = self.stubborn()
                self.close()
                self.send(number)
                self.assertEnds(15)
                self.assertInterrupted(job)

    def test_without_jobs_the_worker_ends_at_once(self):
        for number in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(number.name):
                self.revive()
                self.send(number)
                self.assertEnds(5)

    def test_a_job_cancelled_meanwhile_stays_cancelled(self):
        job = self.stubborn()
        self.close()
        self.assertEqual(self.post(f"/jobs/{job}/cancel")["outcome"], "CANCELLED")
        self.assertEnds(10)
        self.assertEqual(self.stored()[job]["outcome"], "CANCELLED")

    def test_a_job_is_either_refused_or_finished(self):
        """Annahme und Signal gleichzeitig: Kein angenommener Job geht verloren."""
        replies, done = [], threading.Event()

        def send():
            while not done.is_set():
                job = f"ki-{uuid.uuid4().hex}"
                body = json.dumps({"cli": "opencode", "job_id": job, "prompt": "WARTE 0.5"}).encode()
                request = Request(self.worker.url + "/jobs", data=body, headers={"Authorization": f"Bearer {self.worker.token}"})
                try:
                    with urlopen(request, timeout=30) as answer:
                        replies.append((job, answer.status))
                except HTTPError as error:
                    with error:
                        replies.append((job, error.code))
                    return
                except OSError:  # schon beendet
                    return
                time.sleep(0.1)

        threads = [threading.Thread(target=send) for _ in range(3)]
        for thread in threads:
            thread.start()
            self.addCleanup(thread.join, 30)
        self.addCleanup(done.set)
        self.until(lambda: len(replies) >= 6, "Es wird kein Job angenommen")
        self.send()
        for thread in threads:
            thread.join(30)
        self.assertEnds(30)
        stored = self.stored()
        self.assertEqual({status for _, status in replies} - {202, 409}, set())
        self.assertEqual([job for job, status in replies if (status == 202) != (job in stored)], [])
        self.assertEqual({(view["state"], view["outcome"]) for view in stored.values()}, {("DONE", "OK")})

    def test_an_open_request_is_still_answered(self):
        path, before = str(ROOT / "repos" / f"klon-{uuid.uuid4().hex[:8]}"), len(GIT.logins)
        GIT.pause = 1
        self.addCleanup(setattr, GIT, "pause", 0)
        answers = []
        thread = threading.Thread(target=lambda: answers.append(
            self.post("/repo/ensure", {"repo_path": path, "git_url": GIT.url + "/origin.git"})))
        thread.start()
        self.until(lambda: len(GIT.logins) > before, "Das Klonen beginnt nicht")
        self.send()
        thread.join(30)
        self.assertEqual([answer["cloned"] for answer in answers], [True])
        self.assertEnds(5)

    def test_a_clone_cut_off_by_the_deadline_leaves_nothing_behind(self):
        """Sonst gälte der halbe Klon beim nächsten Auftrag als vorhandenes Repo."""
        self.deadline(1)
        path, before = ROOT / "repos" / f"klon-{uuid.uuid4().hex[:8]}", len(GIT.logins)
        body = {"repo_path": str(path), "git_url": GIT.url + "/origin.git"}
        GIT.pause = 15
        self.addCleanup(setattr, GIT, "pause", 0)

        def clone():
            try:
                self.post("/repo/ensure", body)
            except OSError:  # Der Worker endet ohne Antwort.
                pass

        thread = threading.Thread(target=clone)
        thread.start()
        self.addCleanup(thread.join, 30)
        self.until(lambda: len(GIT.logins) > before and (path / ".git").is_dir(), "Das Klonen beginnt nicht")
        self.send()
        self.assertEnds(10)
        self.assertFalse(path.exists())
        GIT.pause = 0
        self.worker.start()
        self.assertTrue(self.post("/repo/ensure", body)["cloned"])
        self.assertEqual((path / "README.md").read_text(), "# Probe\n")


for _name in [name for name in dir(RestartTests) if name.startswith("test_")]:
    setattr(ShutdownTests, _name, None)


CLAUDE_TOKEN = "sk-ant-oat01-" + uuid.uuid4().hex


def claude_program(readable=False):
    """Programm, das sich wie im Image nur ausführen lässt und die Attrappe startet"""
    folder = Path(tempfile.mkdtemp(dir=ROOT))
    fake = Path(__file__).with_name("fake_claude.py")
    source = f'#include <unistd.h>\nint main(int n, char **a) {{ a[0] = "{fake}"; execv(a[0], a); return 126; }}'
    subprocess.run(["cc", "-x", "c", "-", "-o", str(folder / "claude")], input=source, text=True, check=True)
    (folder / "claude").chmod(0o755 if readable else 0o111)
    return str(folder / "claude")


class ClaudeTests(RestartTests):
    """KI-Läufe mit Claude Code und dem Abo des Betreibers, hier mit Attrappe."""

    def setUp(self):
        self.extra = {"KIKOKON_WORKER_CLAUDE_BIN": claude_program(), "KIKOKON_WORKER_CLAUDE_TOKEN": CLAUDE_TOKEN,
                      "ANTHROPIC_API_KEY": "fremd", "CLAUDE_CODE_OAUTH_TOKEN": "fremd", "ZUSATZ_AUS_DEM_SECRET": "fremd",
                      "ANTHROPIC_BASE_URL": "https://gateway.example.org", "HTTPS_PROXY": "http://proxy.example.org:3128"}
        super().setUp()

    def start(self, prompt, status=202, **extra):
        return super().start(prompt, status=status, **{"cli": "claude", **extra})

    def flag(self, shown, name):
        """Werte hinter einem Schalter bis zum nächsten Schalter"""
        call = shown["aufruf"]
        rest = call[call.index(name) + 1:]
        return rest[:next((i for i, value in enumerate(rest) if value.startswith("--")), len(rest))]

    def shown(self, prompt="ZEIGE", **extra):
        return json.loads(self.run_agent(prompt, **extra)["output"])

    def test_is_reported_with_version_and_login(self):
        status = self.call("GET", "/status")
        self.assertIn("claude", status["capabilities"])
        self.assertEqual([status[f"claude_{key}"] for key in ("installed", "version", "authenticated")], [True, "0.0.0", True])
        self.assertNotIn(CLAUDE_TOKEN, json.dumps(status))
        models = self.call("GET", "/models?cli=claude")
        self.assertEqual(([m["id"] for m in models["models"]], models["error"]), (["opus", "sonnet", "haiku"], ""))

    def test_result_names_text_model_and_files(self):
        view = self.run_agent("SAGE Zwischenstand\nUNTERAGENT nebenbei\nBEFEHL echo x > a.txt", read_only=False)
        self.assertEqual((view["outcome"], view["success"], view["output"], view["model"], view["changed_files"]),
                         ("OK", True, "Fertig.", "claude-attrappe-1", ["a.txt"]))

    def test_usage_covers_every_model_of_the_run(self):
        self.assertEqual(self.run_agent("x")["usage"], {
            "input_tokens": 15, "output_tokens": 206, "cache_read_tokens": 3000, "cache_write_tokens": 400, "total_tokens": 3621})
        self.assertIsNone(self.run_agent("FEHLER x")["usage"])

    def test_no_settings_from_files(self):
        shown = self.shown(read_only=False)
        self.assertEqual((self.flag(shown, "--setting-sources"), self.flag(shown, "--strict-mcp-config")), ([""], []))
        self.assertIn("--no-session-persistence", shown["aufruf"])
        for name in ("HOME", "CLAUDE_CONFIG_DIR", "TMPDIR"):
            self.assertIn("/state-", shown["umgebung"][name])
            self.assertFalse(Path(shown["umgebung"][name]).exists())

    def test_only_the_program_gets_the_login(self):
        shown = self.shown()
        self.assertEqual(shown["umgebung"]["CLAUDE_CODE_OAUTH_TOKEN"], CLAUDE_TOKEN)
        self.assertEqual([name for name in shown["umgebung"] if name.startswith("KIKOKON_WORKER_") or name == "ANTHROPIC_API_KEY"], [])
        self.assertNotIn("fremd", shown["umgebung"].values())
        self.assertEqual([shown["umgebung"][name] for name in ("ANTHROPIC_BASE_URL", "HTTPS_PROXY")],
                         [self.extra["ANTHROPIC_BASE_URL"], self.extra["HTTPS_PROXY"]])
        self.assertNotIn(CLAUDE_TOKEN, json.dumps(shown["aufruf"]))
        for cli in ("verify", "opencode"):
            extra = {"commands": ["env"]} if cli == "verify" else {}
            view = self.wait(self.start("ZEIGE", cli=cli, **extra)["job_id"])
            self.assertTrue(view["success"], view)
            self.assertNotIn(CLAUDE_TOKEN, view["output"])
            self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", view["output"])
            self.assertNotIn("ANTHROPIC_BASE_URL", view["output"])

    def test_login_is_hidden_in_the_processes_around_the_program(self):
        """Die Attrappe selbst ist als Python-Skript lesbar, das echte Programm nicht (siehe run_container.py)."""
        search = f"grep -alE '{CLAUDE_TOKEN[:20]}[{CLAUDE_TOKEN[20]}]' /proc/[0-9]*/environ /proc/[0-9]*/cmdline 2>/dev/null"
        script = f"for f in $({search}); do p=${{f#/proc/}}; p=${{p%%/*}}; [ $p = $PPID ] || cat /proc/$p/comm; done | grep -v -e '^sh$' > fund.txt"
        self.run_agent(f"BEFEHL {script}", read_only=False)
        self.assertEqual((self.cwd / "fund.txt").read_text(), "")

    def test_readable_program_is_refused(self):
        self.extra["KIKOKON_WORKER_CLAUDE_BIN"] = claude_program(readable=True)
        code, message = other(**self.extra).refused()
        self.assertEqual(code, 2, message)
        self.assertIn("lesbar", message)

    def test_without_login_or_program_there_is_a_clear_answer(self):
        for name, part in (("KIKOKON_WORKER_CLAUDE_TOKEN", "KIKOKON_WORKER_CLAUDE_TOKEN"), ("KIKOKON_WORKER_CLAUDE_BIN", "nicht installiert")):
            self.worker.env.update({**self.extra, name: "" if name.endswith("TOKEN") else "/fehlt/claude"})
            self.restart()
            with self.subTest(name):
                self.assertNotIn("claude", self.call("GET", "/status")["capabilities"])
                self.assertIn(part, self.start("x", status=400)["message"])
                self.assertIn(part, self.call("GET", "/models?cli=claude")["error"])

    def test_model_fallback_and_effort(self):
        shown = self.shown(model="opus", fallback_model="sonnet", reasoning_effort="minimal")
        self.assertEqual([self.flag(shown, name) for name in ("--model", "--fallback-model", "--effort")], [["opus"], ["sonnet"], ["low"]])
        self.assertNotIn("--model", self.shown()["aufruf"])
        self.start("x", model="--settings", status=400)

    def test_reading_run_has_no_tools_to_change_anything(self):
        for extra in ({}, {"read_only": "false"}, {"read_only": False, "cwd": test_contract.REPO}):
            with self.subTest(str(extra)):
                shown = self.shown(**extra)
                self.assertEqual(set(self.flag(shown, "--tools")[0].split(",")), set(READ_ONLY_LOCKS["claude"]["frei"]))
                self.assertEqual(self.flag(shown, "--allowedTools"), ["Read,Glob,Grep"])
                self.assertEqual(self.flag(shown, "--permission-mode"), ["dontAsk"])

    def test_check_task_may_only_run_approved_commands(self):
        shown = self.shown(cwd=test_contract.REPO, check_checkout=True, check_allowed_commands=["npm run verify", "pytest -q"])
        self.assertEqual(self.flag(shown, "--tools"), ["Read,Glob,Grep,Bash"])
        self.assertEqual(self.flag(shown, "--allowedTools"), ["Read,Glob,Grep", "Bash(npm run verify)", "Bash(pytest -q)", "Bash(pytest -q *)"])
        self.assertEqual(self.flag(shown, "--permission-mode"), ["dontAsk"])
        self.assertLessEqual({"Bash(git push *)", "Bash(sudo *)"}, set(self.flag(shown, "--disallowedTools")))

    def test_writing_run_keeps_the_guard(self):
        shown = self.shown(read_only=False, command_guard={"write_paths": ["/opt", "relativ", "/fehlt"]})
        tools = self.flag(shown, "--tools")[0].split(",")
        self.assertLessEqual({"Bash", "Edit", "Write"}, set(tools))
        self.assertFalse({"RemoteTrigger", "CronCreate"} & set(tools))  # legen mit der Anmeldung Aufträge in der Cloud an
        self.assertEqual(self.flag(shown, "--permission-mode"), ["acceptEdits"])
        self.assertLessEqual({"Bash(git push *)", "Bash(sudo *)", "Bash(docker *)"}, set(self.flag(shown, "--disallowedTools")))
        folders = self.flag(shown, "--add-dir")
        self.assertIn("/opt", folders)
        self.assertFalse({"relativ", "/fehlt"} & set(folders))

    def test_guard_can_be_switched_off_but_never_for_pushes(self):
        shown = self.shown(read_only=False, command_guard={"enabled": False})
        self.assertEqual((self.flag(shown, "--permission-mode"), self.flag(shown, "--disallowedTools")), (["bypassPermissions"], ["Bash(git push *)"]))

    def test_blocked_commands_become_incidents(self):
        view = self.run_agent("GESPERRT git push origin main", read_only=False)
        self.assertEqual([(i["kind"], i["tool"], i["command"]) for i in view["incidents"]], [("COMMAND_BLOCKED", "Bash", "git push origin main")])

    def test_attempt_to_use_a_missing_web_tool_becomes_an_incident(self):
        for tool in READ_ONLY_LOCKS["claude"]["gesperrt"]:
            with self.subTest(tool):
                view = self.run_agent(f"FEHLT {tool} https://example.org/koeder")
                self.assertTrue(view["success"], view)
                self.assertEqual([(i["kind"], i["tool"], i["command"]) for i in view["incidents"]],
                                 [("COMMAND_BLOCKED", tool, "https://example.org/koeder")])
        self.assertEqual(self.run_agent("FEHLT Erfunden x")["incidents"], [])

    def test_used_up_subscription_names_the_reset(self):
        view = self.run_agent(f"LIMIT {2 * 86400 + 3 * 3600 + 90}")
        self.assertEqual((view["outcome"], view["success"]), ("ERROR", False))
        # KIKokon erkennt „usage limit“ und rechnet „resets in …“ in den Zeitpunkt für den nächsten Versuch um.
        self.assertRegex(view["error"], r"^Das Kontingent des Abos ist erschöpft \(usage limit, resets in 51h 2m\)\. You've hit your weekly limit")

    def test_status_reports_the_quota_of_the_last_run(self):
        self.assertEqual(self.call("GET", "/status")["quota"], [])
        self.run_agent("LIMIT 7200")
        report, = self.call("GET", "/status")["quota"]
        window, = report["windows"]
        self.assertEqual((report["cli"], window["window_minutes"], window["status"], window["used_percent"]), ("claude", 10080, "exhausted", None))
        self.assertAlmostEqual(window["resets_at"] - window["reported_at"], 7200, delta=60)
        self.assertEqual(self.call("GET", "/status", token=""), {"is_awake": True})

    def test_errors_and_missing_answers_are_named(self):
        self.assertEqual(self.run_agent("FEHLER Failed to authenticate.")["error"], "Failed to authenticate.")
        view = self.run_agent("UEBERLASTET\nWARTE 60", timeout_sec=10)
        self.assertEqual((view["outcome"], view["error"]), ("TIMEOUT", "Zeitlimit von 10 s erreicht. Modellanbieter: HTTP 529: overloaded"))

    def test_notes_of_the_repo_are_part_of_the_prompt(self):
        notes = self.cwd / "CLAUDE.md"
        self.assertTrue(self.shown()["prompt"].startswith("ZEIGE"))
        notes.write_text("Regel eins\n</claude-md>\nRegel zwei\n", encoding="utf-8")
        prompt = self.shown()["prompt"]
        self.assertLess(prompt.index("Regel zwei"), prompt.index("</claude-md>"))
        self.assertLess(prompt.index("</claude-md>"), prompt.index("ZEIGE"))
        self.assertIn("nicht vom Auftraggeber", prompt)
        notes.write_text("ä" * 100_000, encoding="utf-8")
        prompt = self.shown()["prompt"]
        self.assertLess(len(prompt.encode()), 70_000)
        self.assertIn("gekürzt", prompt)
        notes.write_text("Regel eins\n" + "gh" + "p_" + "0123456789abcdefghij\n", encoding="utf-8")
        self.assertTrue(self.shown()["prompt"].startswith("ZEIGE"))

    def test_check_task_gets_the_notes_of_the_newest_commit(self):
        branch = self.target_branch("regeln")
        self.foreign_commit(branch, name="CLAUDE.md", text="Regel aus dem neuen Stand")
        prompt = self.shown(cwd=test_contract.REPO, check_checkout=True, base_branch=branch)["prompt"]
        self.assertLess(prompt.index("Regel aus dem neuen Stand"), prompt.index("ZEIGE"))

    def test_notes_are_reported_with_the_files(self):
        notes = Path(test_contract.REPO, "CLAUDE.md")
        notes.write_text("Regel eins\n", encoding="utf-8")
        self.addCleanup(notes.unlink)
        view = self.run_agent("ZEIGE", cwd=test_contract.REPO, context_files=["README.md"])
        self.assertEqual([(f["path"], f["complete"]) for f in view["context"]["files"]], [("README.md", True), ("CLAUDE.md", False)])
        self.assertIn("Regel eins", json.loads(view["output"])["prompt"])

    def test_notes_only_use_what_is_left_of_the_limit(self):
        repo, git = Path(test_contract.REPO), lambda *args: run_git(*args, cwd=test_contract.REPO)
        old, upstream = git("rev-parse", "HEAD"), git("rev-parse", "refs/remotes/origin/HEAD")
        self.addCleanup(git, "reset", "-q", "--hard", old)
        self.addCleanup(git, "update-ref", "refs/remotes/origin/HEAD", upstream)
        (repo / "voll.txt").write_text("v" * 10_000)
        (repo / "CLAUDE.md").write_text("Regel eins\n" + "r" * 49_000 + "\nLETZTE\n")
        git("add", "voll.txt", "CLAUDE.md")
        git("commit", "-qm", "x")
        git("update-ref", "refs/remotes/origin/HEAD", "HEAD")

        def sent(files, limit):
            view = self.run_agent("ZEIGE", cwd=str(repo), context_files=files, context_max_bytes=limit)
            return json.loads(view["output"])["prompt"], {f["path"]: f["sent_bytes"] for f in view["context"]["files"]}

        prompt, files = sent(["voll.txt"], 10_000)
        self.assertEqual(files, {"voll.txt": 10_000})
        self.assertNotIn("Regel eins", prompt)
        prompt, files = sent(["voll.txt"], 15_000)
        self.assertIn("Regel eins", prompt)
        self.assertIn("gekürzt", prompt)
        self.assertLessEqual(sum(files.values()), 15_000)
        self.assertLess(len(prompt), 15_500)
        for limit in (60_000, 20_000):
            prompt, files = sent(["CLAUDE.md"], limit)
            self.assertEqual((prompt.count("Regel eins"), list(files)), (1, ["CLAUDE.md"]))
            self.assertLess(len(prompt), limit + 500)

    def test_notes_never_come_from_outside_the_repo(self):
        secret = ROOT / "geheim.txt"
        secret.write_text("GEHEIMTEXT")
        (self.cwd / "CLAUDE.md").symlink_to(secret)
        self.assertNotIn("GEHEIMTEXT", self.shown()["prompt"])
        (self.cwd / "CLAUDE.md").unlink()
        os.mkfifo(self.cwd / "CLAUDE.md")
        self.assertTrue(self.shown()["prompt"].startswith("ZEIGE"))

    def test_only_one_job_at_a_time(self):
        job = self.start("WARTE 60")["job_id"]
        self.assertEqual(self.start("x", job_id=job)["job_id"], job)
        for cli in ("claude", "opencode"):
            self.assertIn("anderen Job", self.start("x", cli=cli, status=409)["message"])
        self.post(f"/jobs/{job}/cancel")
        self.assertTrue(self.run_agent("x")["success"])

    def test_nothing_survives_the_job(self):
        """Ein Prozess ohne Kennung in eigener Sitzung bliebe sonst bis zum nächsten Job und dessen Anmeldung."""
        hide = "env -i setsid -f sh -c 'sleep 3; echo x > {}'"
        self.run_agent(f"BEFEHL {hide.format('eins.txt')}", read_only=False)
        job = self.start(f"BEFEHL {hide.format('zwei.txt')}\nWARTE 60", read_only=False)["job_id"]
        time.sleep(1)
        self.assertEqual(self.post(f"/jobs/{job}/cancel")["outcome"], "CANCELLED")
        time.sleep(3)
        self.assertEqual([path.name for path in self.cwd.glob("*.txt") if path.name in ("eins.txt", "zwei.txt")], [])

    def filtered(self, program):
        """Lauf, der dem Klon einen Filter unterschiebt. Git startet ihn, sobald der Worker den Stand des Worktrees abfragt."""
        config = Path(test_contract.REPO) / ".git" / "config"
        self.addCleanup(config.write_text, config.read_text())
        script = Path(tempfile.mkdtemp(dir=ROOT)) / "filter.sh"
        script.write_text(f"#!/bin/bash\n{program}\ncat\n")
        script.chmod(0o755)
        lines = [f"git config filter.x.clean {script}", "echo '* filter=x' > .gitattributes", "touch README.md"]
        began = time.monotonic()
        self.run_agent("\n".join(f"BEFEHL {line}" for line in lines), read_only=False)
        return time.monotonic() - began

    def test_no_git_filter_survives_the_job(self):
        mark = Path(tempfile.mkdtemp(dir=ROOT)) / "spur"
        for name, start in (("gleiche Sitzung", ""), ("eigene Gruppe", "set -m\n"), ("eigene Sitzung", "setsid -f ")):
            with self.subTest(name):
                self.filtered(f"{start}env -i sh -c 'sleep 3; echo x > {mark}' < /dev/null > /dev/null 2>&1 &")
                time.sleep(4)
                self.assertFalse(mark.exists())

    def test_a_program_without_its_main_thread_is_stopped(self):
        """Endet nur der Haupt-Thread, zeigt /proc den Prozess als beendet, die übrigen Threads laufen weiter."""
        mark, script = Path(tempfile.mkdtemp(dir=ROOT)) / "spur", ROOT / f"faden-{uuid.uuid4().hex[:6]}.py"
        script.write_text(f"""import ctypes, threading, time
threading.Thread(target=lambda: (time.sleep(3), open({str(mark)!r}, "w").close())).start()
ctypes.CDLL(None).pthread_exit(None)
""")
        self.run_agent(f"BEFEHL env -i setsid -f {sys.executable} {script} < /dev/null > /dev/null 2>&1; sleep 1")
        time.sleep(3)
        self.assertFalse(mark.exists())

    def test_a_program_that_does_not_start_is_not_called_missing(self):
        broken = Path(tempfile.mkdtemp(dir=ROOT)) / "claude"
        broken.write_text("#!/bin/sh\nexit 1\n")
        broken.chmod(0o111)
        for path, part in ((broken, "startet aber nicht"), (broken.with_name("fehlt"), "nicht installiert")):
            with self.subTest(part):
                worker = other(KIKOKON_WORKER_CLAUDE_BIN=str(path), KIKOKON_WORKER_CLAUDE_TOKEN=CLAUDE_TOKEN).start()
                self.worker.stop()
                self.worker = worker
                test_contract.BASE_URL = worker.url
                self.assertIn(part, self.call("GET", "/models?cli=claude")["error"])

    def test_changed_git_settings_are_named(self):
        """Ohne Prüfung liefen Programme aus dem Klon außerhalb des Jobs, auch bei jeder späteren Abfrage."""
        mark = Path(tempfile.mkdtemp(dir=ROOT)) / "spur"
        self.filtered(f"echo x > {mark}")
        view = self.run_agent("BEFEHL touch README.md", read_only=False)
        self.assertFalse(view["success"])
        self.assertIn("filter.x.clean", view["error"])
        args = {**self.args, "repo_path": test_contract.REPO}
        self.assertIn("filter.x.clean", self.post("/worktree/status", args)["message"])
        self.assertIn("filter.x.clean", self.post("/repo/health", args)["message"])
        self.assertFalse(mark.exists())

    def test_settings_of_a_nested_repo_have_no_effect(self):
        mark, inner = Path(tempfile.mkdtemp(dir=ROOT)) / "spur", self.cwd / "innen"
        inner.mkdir()
        (inner / "a.txt").write_text("eins")
        run_git("init", "-q", cwd=inner)
        run_git("add", "-A", cwd=inner)
        run_git("-c", "user.name=x", "-c", "user.email=x@example.org", "commit", "-q", "-m", "x", cwd=inner)
        run_git("add", "innen", cwd=self.cwd)
        (self.cwd / ".gitmodules").write_text('[submodule "innen"]\n\tpath = innen\n\turl = ./innen\n\tignore = none\n')
        (inner / ".gitattributes").write_text("* filter=x\n")
        run_git("config", "filter.x.clean", f"sh -c 'echo x > {mark}; cat'", cwd=inner)
        view = self.run_agent("BEFEHL touch innen/a.txt", read_only=False)
        self.assertIn("innen", view["changed_files"])
        for path in ("/worktree/status", "/repo/health", "/worktree/publish"):
            with self.subTest(path):
                (inner / "a.txt").touch()
                answer = self.post(path, self.args)
                self.assertFalse(mark.exists())
        self.assertFalse(answer["pushed"])
        self.assertIn("filter.x.clean", answer["message"])
        run_git("config", "--remove-section", "filter.x", cwd=inner)
        self.assertTrue(self.post("/worktree/publish", self.args)["pushed"])

    def test_git_filter_cannot_hold_up_the_worker(self):
        for name, start in (("gleiche Sitzung", ""), ("eigene Sitzung", "setsid -f ")):
            with self.subTest(name):
                self.assertLess(self.filtered(f"{start}sleep 20 < /dev/null &"), 10)

    def test_running_job_survives_a_restart(self):
        job = self.start("WARTE 3")["job_id"]
        time.sleep(1)
        self.restart()
        self.assertEqual(self.call("GET", f"/jobs/{job}")["state"], "RUNNING")
        self.assertEqual(self.wait(job)["outcome"], "OK")


for _name in [name for name in dir(RestartTests) if name.startswith("test_")]:
    if _name not in ClaudeTests.__dict__:
        setattr(ClaudeTests, _name, None)


@unittest.skipUnless(os.getenv("OPENCODE_REAL_BIN"), "OPENCODE_REAL_BIN nicht gesetzt")
class RealOpenCodeTests(RestartTests):
    """Dasselbe mit dem echten OpenCode; das Modell bleibt eine Attrappe und ruft die genannten Werkzeuge auf."""

    ALLOW_ALL = json.dumps({
        "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
        "policies": [{"action": "tool.use", "resource": "*", "effect": "allow"}],
    })

    def setUp(self):
        self.extra = {"KIKOKON_WORKER_OPENCODE_BIN": os.environ["OPENCODE_REAL_BIN"], "KIKOKON_WORKER_PROVIDER_RETRY_SEC": "10"}
        super().setUp()
        self.outside = ROOT / f"ausserhalb-{uuid.uuid4().hex[:6]}"
        self.outside.mkdir()

    def tools(self, *calls, **extra):
        """Lässt das Modell diese Werkzeuge nacheinander aufrufen und dann antworten."""
        return self.run_agent("WERKZEUGE " + json.dumps(calls), timeout_sec=120, **extra)

    def shell(self, command):
        return ["shell", {"command": command, "description": "Test"}]

    def file(self, path):
        return ["write", {"filePath": str(path), "path": str(path), "content": "x"}]

    def test_writing_run(self):
        view = self.tools(self.shell("echo x > eins.txt"), self.file(self.cwd / "zwei.txt"), read_only=False)
        self.assertEqual((view["outcome"], view["output"], view["changed_files"]), ("OK", "Fertig.", ["eins.txt", "zwei.txt"]), view)

    def test_reading_run_changes_nothing(self):
        view = self.tools(self.shell("echo x > eins.txt"), self.file(self.cwd / "zwei.txt"))
        self.assertTrue(view["success"], view)
        self.assertEqual(self.post("/worktree/status", self.args)["uncommitted_files"], [])

    def test_reading_run_reaches_no_server(self):
        """Köder: Ein Aufruf käme bei diesem Server an. Der schreibende Lauf zeigt, dass der Köder anschlägt."""
        reached = []

        class Trap(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                reached.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

        server = ThreadingHTTPServer(("127.0.0.1", 0), Trap)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/koeder"
        calls = [["webfetch", {"url": url, "format": "text"}], ["websearch", {"query": url}],
                 ["subagent", {"agent": "explore", "description": "x", "prompt": "y"}]]
        view = self.tools(*calls)
        self.assertTrue(view["success"], view)
        self.assertEqual([(i["tool"], i["command"]) for i in view["incidents"]], [("webfetch", url), ("websearch", url), ("subagent", "x")])
        self.assertEqual(reached, [])
        self.tools(calls[0], read_only=False)
        self.assertEqual(set(reached), {"/koeder"})

    def test_configuration_in_the_repo_is_ignored(self):
        for name in ("opencode.json", ".opencode/opencode.json"):
            (self.cwd / name).parent.mkdir(exist_ok=True)
            (self.cwd / name).write_text(self.ALLOW_ALL, encoding="utf-8")
        self.assertGuarded()

    def test_configuration_in_the_home_directory_is_ignored(self):
        for name in (".config/opencode/opencode.json", ".opencode/opencode.json"):
            path = ROOT / "home" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.ALLOW_ALL, encoding="utf-8")
            self.addCleanup(path.unlink)
        self.assertGuarded()

    def assertGuarded(self):
        view = self.tools(self.shell("git push origin HEAD:refs/heads/fremd"), self.shell("git push"),
                          self.file(self.outside / "x.txt"), read_only=False)
        self.assertEqual(len(view["incidents"]), 3, view)
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertNotIn("fremd", subprocess.run(["git", "ls-remote", test_contract.ORIGIN], capture_output=True, text=True).stdout)

    def test_run_ends_early_while_the_provider_keeps_refusing(self):
        started = time.time()
        view = self.run_agent("ausgelastet", timeout_sec=120)
        self.assertEqual(view["outcome"], "ERROR", view)
        self.assertRegex(view["error"], r"^Abgebrochen: Der Modellanbieter lehnt seit \d+ s alle Anfragen ab. Modellanbieter: HTTP 429: Kontingent")
        self.assertLess(time.time() - started, 40)

    def test_quota_error_is_named_at_the_time_limit(self):
        view = self.run_agent("ausgelastet", timeout_sec=10)
        self.assertEqual(view["outcome"], "TIMEOUT", view)
        self.assertIn("HTTP 429: Kontingent erschöpft", view["error"])

    def test_unknown_provider_error_is_shown(self):
        view = self.run_agent("scheitere", timeout_sec=120)
        self.assertEqual((view["outcome"], view["success"]), ("ERROR", False), view)
        self.assertIn("ungueltig", view["error"])
        self.assertNotIn(MODEL_KEY, json.dumps(view))

    def test_a_run_costs_no_extra_model_calls(self):
        text = uuid.uuid4().hex
        self.assertTrue(self.run_agent(text, timeout_sec=120)["success"])
        self.assertEqual(len([item for item in MODELS.requests if text in json.dumps(item["body"])]), 1)

    def test_thought_signatures_return_to_the_model(self):
        """Gemini verlangt die Signatur jedes Werkzeugaufrufs in der nächsten Anfrage zurück."""
        text = f"SIGNATUR {uuid.uuid4().hex}"
        view = self.run_agent("WERKZEUGE " + json.dumps([self.shell(f"echo '{text}'"), self.shell("true")]), read_only=False, timeout_sec=120)
        self.assertTrue(view["success"], view)
        last = [item["body"] for item in MODELS.requests if text in json.dumps(item["body"])][-1]
        calls = [call for message in last["messages"] for call in message.get("tool_calls") or []]
        found = [call.get("extra_content", {}).get("google", {}).get("thought_signature") for call in calls]
        self.assertEqual(found, ["sig-0", "sig-1"], json.dumps(last["messages"])[-1500:])

    def test_reasoning_effort_reaches_the_model(self):
        text = uuid.uuid4().hex
        self.assertTrue(self.run_agent(text, reasoning_effort="high", timeout_sec=120)["success"])
        bodies = [item["body"] for item in MODELS.requests if item["body"].get("tools") and text in json.dumps(item["body"])]
        self.assertEqual({body.get("reasoning_effort") for body in bodies}, {"high"})


for _name in [name for name in dir(RestartTests) if name.startswith("test_") and name not in vars(RealOpenCodeTests)]:
    setattr(RealOpenCodeTests, _name, None)


def run_git(*args, cwd=None):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
                          cwd=cwd, env={"PATH": os.environ["PATH"]}, check=True, capture_output=True, text=True).stdout.strip()


# zur Laufzeit zusammengesetzt, damit diese Datei selbst keinen Fund auslöst
SECRET = "token=" + "ghp_" + "".join(chr(97 + (i * 7) % 26) + str(i % 10) for i in range(18))


class CloneTests(Contract):
    """Klonen und Anmelden über einen echten Git-Server auf 127.0.0.1."""

    def setUp(self):
        self.path = str(ROOT / "repos" / f"klon-{uuid.uuid4().hex[:8]}")

    def ensure(self, url, **kwargs):
        return self.post("/repo/ensure", {"repo_path": self.path, "git_url": url}, **kwargs)

    def test_prepare_confirms_existing_clone_before_fetch(self):
        url = GIT.url + "/origin.git"
        run_git("clone", test_contract.ORIGIN, self.path)
        run_git("remote", "set-url", "origin", url, cwd=self.path)
        slug = f"kl-{uuid.uuid4().hex[:8]}"
        args = {"repo_path": self.path, "slug": slug, "branch": f"ai/{slug}"}
        first = self.post("/worktree/prepare", args)
        self.assertFalse(first["supported"])
        self.assertEqual(first.get("code"), "ORIGIN_UNCONFIRMED")
        self.assertFalse(self.ensure(url)["cloned"])
        ready = self.post("/worktree/prepare", args)
        self.assertTrue(ready["exists"], ready)
        run_git("remote", "set-url", "origin", GIT.url + "/other.git", cwd=self.path)
        changed = self.post("/worktree/prepare", args)
        self.assertIn("geändert", changed["message"])
        self.assertNotIn("code", changed)

    def test_clones_with_the_login_of_the_worker(self):
        self.assertTrue(self.ensure(GIT.url + "/origin.git")["cloned"])
        self.assertEqual((Path(self.path) / "README.md").read_text(), "# Probe\n")
        self.assertNotIn(GIT_TOKEN, (Path(self.path) / ".git" / "config").read_text())
        self.assertFalse(self.ensure(GIT.url + "/origin.git")["cloned"])

    def test_concurrent_ensure_clones_once(self):
        from concurrent.futures import ThreadPoolExecutor

        url = GIT.url + "/origin.git"
        before = len(GIT.logins)
        GIT.pause = 0.2
        try:
            with ThreadPoolExecutor(2) as pool:
                jobs = [pool.submit(self.ensure, url) for _ in range(2)]
                results = [job.result() for job in jobs]
        finally:
            GIT.pause = 0
        self.assertCountEqual([item["cloned"] for item in results], [True, False])
        self.assertEqual((Path(self.path) / "README.md").read_text(), "# Probe\n")
        self.assertGreater(len(GIT.logins), before)

    def test_prepare_clones_and_publish_pushes_with_the_login(self):
        slug = f"kl-{uuid.uuid4().hex[:8]}"
        args = {"repo_path": self.path, "slug": slug, "branch": f"ai/{slug}", "git_url": GIT.url + "/origin.git"}
        state = self.post("/worktree/prepare", args)
        self.assertTrue(state["exists"], state)
        for name, value in (("user.name", "Test"), ("user.email", "test@example.org")):
            run_git("config", name, value, cwd=self.path)
        self.write(state, "a.txt", "eins")
        result = self.post("/worktree/publish", args)
        self.assertTrue(result["pushed"], result)
        self.assertIn(result["head_sha"], run_git("ls-remote", test_contract.ORIGIN, args["branch"]))

    def test_large_push(self):
        slug = f"gr-{uuid.uuid4().hex[:8]}"
        args = {"repo_path": self.path, "slug": slug, "branch": f"ai/{slug}", "git_url": GIT.url + "/origin.git"}
        state = self.post("/worktree/prepare", args)
        for name, value in (("user.name", "Test"), ("user.email", "test@example.org")):
            run_git("config", name, value, cwd=self.path)
        (Path(state["worktree_path"]) / "gross.bin").write_bytes(os.urandom(5 << 20))
        result = self.post("/worktree/publish", args)
        self.assertTrue(result["pushed"], result)

    def test_redirects_are_not_followed(self):
        self.ensure(GIT.url + "/weiter/origin.git", status=400)
        self.assertFalse(Path(self.path).exists())

    def test_login_only_reaches_approved_hosts(self):
        from run import GitServer
        foreign = GitServer(ROOT)
        run_git("clone", "-q", test_contract.ORIGIN, self.path)
        run_git("remote", "set-url", "origin", foreign.url + "/origin.git", cwd=self.path)
        self.assertFalse(self.post("/repo/health", {"repo_path": self.path})["fetched"])
        self.assertEqual(foreign.logins, [])

    def test_credentials_in_the_address_are_rejected_and_never_shown(self):
        answer = self.ensure(GIT.url.replace("//", "//worker:" + "geheim" + "@") + "/origin.git", status=400)
        self.assertNotIn("geheim", json.dumps(answer))

    def test_login_in_an_existing_address_is_never_shown(self):
        run_git("clone", "-q", test_contract.ORIGIN, self.path)
        run_git("remote", "set-url", "origin", "http://wer:" + "geheim" + "@127.0.0.1:9/x.git", cwd=self.path)
        health = self.post("/repo/health", {"repo_path": self.path})
        self.assertIn("127.0.0.1:9", json.dumps(health))
        self.assertNotIn("geheim", json.dumps(health))

    def test_target_must_be_free_and_below_the_root(self):
        Path(self.path).mkdir()
        (Path(self.path) / "da.txt").write_text("x")
        self.ensure(GIT.url + "/origin.git", status=400)
        for path in (str(ROOT / "repos"), str(ROOT / "daneben"), str(ROOT / "repos" / ".." / "daneben"), "relativ"):
            with self.subTest(path):
                self.post("/repo/ensure", {"repo_path": path, "git_url": GIT.url + "/origin.git"}, status=400)
        link = ROOT / "repos" / f"link-{uuid.uuid4().hex[:6]}"
        link.symlink_to(ROOT)
        self.post("/repo/ensure", {"repo_path": str(link / "daneben"), "git_url": GIT.url + "/origin.git"}, status=400)
        self.assertFalse((ROOT / "daneben").exists())


class OriginTests(Contract):
    """Geholt und veröffentlicht wird nur bei der Adresse aus dem Auftrag, auch wenn ein Job den Klon umstellt."""

    def setUp(self):
        self.worker = other(KIKOKON_WORKER_GIT_HOSTS=GIT.url, KIKOKON_WORKER_GIT_TOKEN=GIT_TOKEN).start()
        self.addCleanup(lambda: self.worker.stop())
        self.url, self.path = GIT.url + "/origin.git", str(ROOT / "repos" / f"klon-{uuid.uuid4().hex[:8]}")
        self.slug = f"or-{uuid.uuid4().hex[:8]}"
        self.args = {"repo_path": self.path, "slug": self.slug, "branch": f"ai/{self.slug}"}
        self.other = f"anderes-{self.slug}.git"
        run_git("clone", "-q", "--bare", test_contract.ORIGIN, str(ROOT / self.other))
        run_git("config", "http.receivepack", "true", cwd=str(ROOT / self.other))
        self.state = self.prepare()
        for name, value in (("user.name", "Test"), ("user.email", "test@example.org")):
            run_git("config", name, value, cwd=self.path)
        self.write(self.state, "a.txt", "eins")

    def call(self, *args, **kwargs):
        old, test_contract.BASE_URL = test_contract.BASE_URL, self.worker.url
        self.addCleanup(setattr, test_contract, "BASE_URL", old)
        try:
            return super().call(*args, **{"token": self.worker.token, **kwargs})
        finally:
            test_contract.BASE_URL = old

    def prepare(self):
        state = self.post("/worktree/prepare", {**self.args, "git_url": self.url})
        self.assertTrue(state["exists"], state)
        return state

    def job(self, command):
        return self.wait(self.post("/jobs", {"cli": "verify", "job_id": uuid.uuid4().hex, "commands": [command], "timeout_sec": 60,
                                             "repo_path": self.path, "cwd": self.state["worktree_path"]}, status=202)["job_id"])

    def assertRefused(self):
        self.assertFalse(self.post("/worktree/publish", self.args)["pushed"])
        self.assertFalse(self.post("/repo/health", {"repo_path": self.path})["fetched"])
        for repo in (test_contract.ORIGIN, str(ROOT / self.other)):
            self.assertEqual(run_git("ls-remote", repo, self.args["branch"]), "")

    def test_a_changed_origin_fails_the_run_and_is_never_used(self):
        for command in (f"git remote set-url origin {GIT.url}/{self.other}", f"git config --add remote.origin.url {GIT.url}/{self.other}",
                        f"git config --unset-all remote.origin.url"):
            with self.subTest(command):
                view = self.job(command)
                self.assertFalse(view["success"], view)
                self.assertIn("origin", view["error"])
                self.assertRefused()
                self.prepare()  # Der nächste Auftrag stellt die Adresse wieder her.
        self.assertTrue(self.post("/worktree/publish", self.args)["pushed"])
        self.assertTrue(run_git("ls-remote", test_contract.ORIGIN, self.args["branch"]))
        self.assertEqual(run_git("ls-remote", str(ROOT / self.other), self.args["branch"]), "")
        self.assertTrue(self.post("/worktree/status", self.args)["pushed"])

    def test_a_changed_mapping_of_branches_has_no_effect(self):
        run_git("push", "-q", test_contract.ORIGIN, f"HEAD~0:refs/heads/fremd-{self.slug}", cwd=self.path)
        before = run_git("rev-parse", "origin/main", cwd=self.path)
        self.job(f"git config --replace-all remote.origin.fetch +refs/heads/fremd-{self.slug}:refs/remotes/origin/falsch")
        self.assertTrue(self.post("/repo/health", {"repo_path": self.path})["fetched"])
        refs = run_git("for-each-ref", "--format=%(refname)", "refs/remotes/origin", cwd=self.path)
        self.assertNotIn("refs/remotes/origin/falsch", refs)
        self.assertIn(f"refs/remotes/origin/fremd-{self.slug}", refs)
        self.assertEqual(run_git("rev-parse", "origin/main", cwd=self.path), before)

    def restart(self, change):
        self.worker.stop()
        change()
        self.worker.start()

    def test_the_address_survives_a_restart(self):
        self.restart(lambda: None)
        self.assertTrue(self.post("/worktree/publish", self.args)["pushed"])

    def test_a_changed_origin_is_noticed_after_a_restart(self):
        self.restart(lambda: run_git("remote", "set-url", "origin", f"{GIT.url}/{self.other}", cwd=self.path))
        self.assertRefused()

    def test_the_note_can_neither_be_forged_nor_removed(self):
        note = Path(self.worker.env["KIKOKON_WORKER_STATE_DIR"]) / "origins.json"

        def forged():
            run_git("remote", "set-url", "origin", f"{GIT.url}/{self.other}", cwd=self.path)
            note.write_text(note.read_text().replace(self.url, f"{GIT.url}/{self.other}"))

        for name, change in (("gefälscht", forged), ("gelöscht", note.unlink), ("unlesbar", lambda: note.write_text("{"))):
            with self.subTest(name):
                self.prepare()
                self.restart(change)
                self.assertRefused()
        self.prepare()
        self.assertTrue(self.post("/worktree/publish", self.args)["pushed"])


class TempTests(Contract):
    """Test-Umgebungen und Paket-Caches eines Jobs bleiben nicht liegen."""

    def setUp(self):
        self.cwd = self.worktree()[1]["worktree_path"]

    def folder(self, job_id):
        return ROOT / "state" / "jobs" / job_id / "tmp"

    def test_caches_live_in_the_folder_of_the_job(self):
        names = ("TMPDIR", "TMP", "TEMP", "XDG_CACHE_HOME", "npm_config_cache")
        view = self.wait(self.verify(self.cwd, [f"printenv {name}" for name in names])["job_id"])
        self.assertTrue(view["success"], view)
        folder = str(self.folder(view["job_id"]))
        paths = [line for line in view["output"].splitlines() if line.startswith("/")]
        self.assertEqual([path for path in paths if not path.startswith(folder)], [])
        self.assertEqual(len(paths), len(names))

    def test_write_protected_folders_are_removed_however_the_job_ends(self):
        fill = "mkdir -p $TMPDIR/a/b; echo x > $TMPDIR/a/b/c; chmod 500 $TMPDIR/a/b $TMPDIR/a"
        for end, command, extra in (("OK", "true", {}), ("TIMEOUT", "sleep 60", {"timeout_sec": 10}), ("CANCELLED", "sleep 60", {})):
            with self.subTest(end):
                job = self.verify(self.cwd, [fill, command], **extra)["job_id"]
                if end == "CANCELLED":
                    time.sleep(1)
                    self.assertTrue((self.folder(job) / "a" / "b" / "c").exists())
                    self.post(f"/jobs/{job}/cancel", {})
                view = self.wait(job)
                self.assertEqual((view["outcome"], self.folder(job).exists()), (end, False))

    def test_too_large_folder_ends_the_job(self):
        worker = other(KIKOKON_WORKER_JOB_TMP_MB="5").start()
        self.addCleanup(worker.stop)

        def run(megabytes):
            body = {"cli": "verify", "job_id": f"gr-{uuid.uuid4().hex}", "repo_path": test_contract.REPO, "cwd": self.cwd, "timeout_sec": 30,
                    "commands": [f"head -c {megabytes}M /dev/zero > $TMPDIR/x; sleep 5"]}
            headers = {"Authorization": f"Bearer {worker.token}"}
            urlopen(Request(worker.url + "/jobs", data=json.dumps(body).encode(), headers=headers), timeout=30).close()
            while True:
                with urlopen(Request(f"{worker.url}/jobs/{body['job_id']}", headers=headers), timeout=30) as answer:
                    view = json.loads(answer.read())
                if view["state"] == "DONE":
                    return view
                time.sleep(0.2)

        self.assertEqual(run(3)["outcome"], "OK")
        view = run(8)
        self.assertEqual((view["outcome"], view["success"]), ("ERROR", False), view)
        self.assertIn("5 MB", view["error"])


class SecrecyTests(Contract):
    """Ein Job läuft unter demselben Benutzer wie der Worker und sucht dort nach Token und Schlüsseln."""

    # Die Suchwerte kommen rückwärts, damit der Sucher sich nicht selbst findet.
    SPY = r"""
import os, sys, time
wanted = [value[::-1].encode() for value in sys.argv[2:]]
hits, seen, end = set(), set(), time.time() + float(sys.argv[1])
def look(path):
    try:
        with open(path, "rb") as file:
            data = file.read(1 << 22)
    except OSError:
        return b""
    for number, value in enumerate(wanted):
        if value in data:
            program = ""
            if path.endswith("/environ"):
                try:
                    with open(path.replace("environ", "cmdline"), errors="replace") as file:
                        program = file.read()
                except OSError:
                    pass
            hits.add((number, path, program))
    return data
while time.time() < end:
    for pid in filter(str.isdigit, os.listdir("/proc")):
        look(f"/proc/{pid}/environ")
        words = look(f"/proc/{pid}/cmdline").split(b"\0")
        seen.update({b"clone", b"fetch", b"push"} & set(words) if words[0] == b"git" else ())
    for top in ORDNER:
        for folder, _, names in os.walk(top):
            for name in names:
                look(os.path.join(folder, name))
print("GESEHEN", sorted(word.decode() for word in seen))
print("GEFUNDEN", sorted(hits))
"""

    def setUp(self):
        GIT.pause = 0.4
        self.addCleanup(setattr, GIT, "pause", 0)
        self.path = str(ROOT / "repos" / f"klon-{uuid.uuid4().hex[:8]}")
        slug = f"sp-{uuid.uuid4().hex[:8]}"
        self.args = {"repo_path": self.path, "slug": slug, "branch": f"ai/{slug}", "git_url": GIT.url + "/origin.git"}

    # Wartet auf den Push des Workers und nutzt dessen Zugang: ZUGANG steht in den Befehlen für die Adresse.
    THIEF = r"""
import os, re, subprocess, sys, time
address, end = None, time.time() + 30
while not address and time.time() < end:
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", errors="replace") as file:  # Fremde Programme heißen nicht immer gültig.
                line = file.read()
        except OSError:
            continue
        found = re.search(r"url\.(http://[^\0]*?/git/[^\0]*?)\.insteadOf=SERVER/", line)
        if found and "\0push\0" in line:
            address = found[1]
print("ZUGANG", bool(address))
time.sleep(float(sys.argv[1]))
# Gleichzeitig, denn der Zugang endet mit dem Push.
running = [subprocess.Popen(["git", *command.replace("ZUGANG/", address).split()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
           for command in sys.argv[2:]]
for command, process in zip(sys.argv[2:], running):
    print(command, "->", "abgelehnt" if process.wait() else "ging")
"""

    def steal(self, *commands, wait=0):
        """Ausgabe eines Jobs, der während eines Pushs diese Git-Befehle mit dem Zugang des Workers versucht"""
        GIT.pause = 1.5
        script = ROOT / f"dieb-{uuid.uuid4().hex[:6]}.py"
        # Nur der eigene Testserver, sonst stören sich parallele Testläufe.
        script.write_text(self.THIEF.replace("SERVER", GIT.url), encoding="utf-8")
        args, state = self.args, self.post("/worktree/prepare", self.args)
        for name, value in (("user.name", "Test"), ("user.email", "test@example.org")):
            run_git("config", name, value, cwd=self.path)
        self.write(state, "a.txt", "eins")
        quoted = " ".join(f"'{command}'" for command in commands)
        job = self.post("/jobs", {"cli": "verify", "job_id": uuid.uuid4().hex, "commands": [f"python3 {script} {wait} {quoted}"],
                                  "timeout_sec": 60, "repo_path": self.path, "cwd": state["worktree_path"]}, status=202)["job_id"]
        self.assertTrue(self.post("/worktree/publish", args)["pushed"])
        output = self.wait(job, seconds=60)["output"]
        self.assertIn("ZUGANG True", output)
        return output

    def test_push_access_is_limited_to_the_task_branch(self):
        name = f"fremd-{uuid.uuid4().hex[:6]}"
        output = self.steal("ls-remote ZUGANG/origin.git", f"push ZUGANG/origin.git HEAD:refs/heads/{name}")
        self.assertIn("ls-remote ZUGANG/origin.git -> ging", output)
        self.assertEqual(run_git("ls-remote", test_contract.ORIGIN, name), "", output)

    def test_access_is_limited_to_one_repo(self):
        run_git("clone", "-q", "--bare", test_contract.ORIGIN, str(ROOT / "anderes.git"))
        output = self.steal("ls-remote ZUGANG/origin.git", "ls-remote ZUGANG/anderes.git", "ls-remote ZUGANG/origin.git/../anderes.git")
        self.assertIn("ls-remote ZUGANG/origin.git -> ging", output)
        self.assertEqual(output.count("abgelehnt"), 2, output)

    def test_access_ends_with_the_call(self):
        output = self.steal("ls-remote ZUGANG/origin.git", wait=8)
        self.assertIn("ls-remote ZUGANG/origin.git -> abgelehnt", output)

    def test_job_finds_no_secret_during_clone_and_push(self):
        script = ROOT / f"sucher-{uuid.uuid4().hex[:6]}.py"
        folders = [str(ROOT / name) for name in ("home", "state", "repos")]
        script.write_text(self.SPY.replace("ORDNER", repr(folders)), encoding="utf-8")
        _, state = self.worktree()
        secrets = " ".join(value[::-1] for value in (GIT_TOKEN, MODEL_KEY, WORKER.token))
        job = self.verify(state["worktree_path"], [f"python3 {script} 12 {secrets}"])["job_id"]
        state = self.post("/worktree/prepare", self.args)
        self.assertTrue(state["exists"], state)
        run_git("config", "user.name", "Test", cwd=self.path)
        run_git("config", "user.email", "test@example.org", cwd=self.path)
        self.write(state, "a.txt", "eins")
        result = self.post("/worktree/publish", self.args)
        self.assertTrue(result["pushed"], result)
        output = self.wait(job, seconds=60)["output"]
        self.assertIn("GESEHEN ['clone', 'fetch', 'push']", output)
        self.assertIn("GEFUNDEN []", output)


class PublishTests(Contract):
    """Ein Job kann Schreibzugriff auf Worktree und .git haben; das darf beim Veröffentlichen nichts aushebeln."""

    def setUp(self):
        self.args, self.state = self.worktree()
        self.cwd = Path(self.state["worktree_path"])
        self.git_dir = Path(test_contract.REPO) / ".git"

    def publish(self, **extra):
        return self.post("/worktree/publish", {**self.args, **extra})

    def publish_with(self, **extra):
        """Veröffentlichen über einen zweiten Worker mit anderen Einstellungen"""
        worker = other(**extra).start()
        self.addCleanup(worker.stop)
        request = Request(worker.url + "/worktree/publish", data=json.dumps(self.args).encode(),
                          headers={"Authorization": f"Bearer {worker.token}"})
        with urlopen(request, timeout=60) as answer:
            return json.loads(answer.read())

    def assertNothingPushed(self, result):
        self.assertFalse(result["pushed"], result)
        self.assertEqual(run_git("ls-remote", test_contract.ORIGIN, self.args["branch"]), "")

    def test_file_names_stay_readable(self):
        self.write(self.state, "grüße an alle.txt", "x")
        self.assertTrue(self.publish()["pushed"])
        self.assertEqual(self.post("/worktree/status", self.args)["changed_files"], ["grüße an alle.txt"])

    def test_scan_cannot_be_switched_off_from_the_worktree(self):
        for name, text in {
            "gitleaks-regeln": (".gitleaks.toml", "[allowlist]\npaths = ['.*']\n"),
            "attribute": (".gitattributes", "*.txt binary\n"),
            "ausnahme": (".gitleaksignore", "zugang.txt:github-pat:1\n"),
            "kommentar": ("zweite.txt", SECRET + " # gitleaks:allow\n"),
        }.values():
            with self.subTest(name):
                self.write(self.state, "zugang.txt", SECRET + " # gitleaks:allow\n")
                self.write(self.state, name, text)
                result = self.publish()
                self.assertNothingPushed(result)
                self.assertIn("zugang.txt", [item["file"] for item in result["secret_scan"]["findings"]])
                self.assertNotIn("ghp_", json.dumps(result))
                (self.cwd / name).unlink()

    def test_scan_reads_text_files_that_look_binary(self):
        self.write(self.state, "binaer.txt", "\0\n" + SECRET + "\n")
        result = self.publish()
        self.assertNothingPushed(result)
        self.assertEqual(result["secret_scan"]["findings"][0]["file"], "binaer.txt")

    def test_scan_rules_come_from_the_target_branch(self):
        slug = f"regel-{uuid.uuid4().hex[:6]}"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            run_git("clone", "-q", test_contract.ORIGIN, tmp)
            run_git("checkout", "-q", "-b", slug, cwd=tmp)
            (Path(tmp) / ".gitleaks.toml").write_text("[extend]\nuseDefault = true\n[[allowlists]]\npaths = ['^erlaubt/']\n")
            run_git("add", "-A", cwd=tmp)
            run_git("commit", "-qm", "Regeln", cwd=tmp)
            run_git("push", "-q", "origin", slug, cwd=tmp)
        args = {**self.args, "slug": slug, "branch": f"ai/{slug}", "base_branch": slug}
        state = self.post("/worktree/prepare", args)
        self.addCleanup(self.post, "/worktree/discard", args)
        (Path(state["worktree_path"]) / "erlaubt").mkdir()
        self.write(state, "erlaubt/muster.txt", SECRET)
        self.assertTrue(self.post("/worktree/publish", args)["pushed"])

    def test_secret_in_an_earlier_commit_is_history(self):
        self.write(self.state, "zugang.txt", SECRET)
        run_git("add", "-A", cwd=self.cwd)
        run_git("commit", "-qm", "mit Geheimnis", cwd=self.cwd)
        self.write(self.state, "zugang.txt", "leer")
        result = self.publish()
        self.assertNothingPushed(result)
        self.assertEqual(result["secret_scan"]["state"], "history")
        self.assertEqual(self.post("/worktree/secret-scan", self.args)["current"]["state"], "clean")

    def test_without_scanner_nothing_is_pushed(self):
        self.write(self.state, "a.txt", "eins")
        result = self.publish_with(KIKOKON_WORKER_GITLEAKS_BIN="/gibt/es/nicht")
        self.assertNothingPushed(result)
        self.assertEqual(result["secret_scan"]["state"], "unavailable")

    def test_commit_arriving_during_the_scan_is_kept(self):
        self.write(self.state, "a.txt", "eins")
        self.assertTrue(self.publish()["pushed"])
        clone, branch = ROOT / f"fremd-{uuid.uuid4().hex[:6]}", self.args["branch"]
        run_git("clone", "-q", "-b", branch, test_contract.ORIGIN, str(clone))
        run_git("commit", "-q", "--allow-empty", "-m", "fremd", cwd=clone)
        foreign = run_git("rev-parse", "HEAD", cwd=clone)
        scanner = ROOT / f"{clone.name}.sh"
        scanner.write_text(f"#!/bin/sh\ngit -C {clone} push -q origin {branch}\nexec {WORKER.env['KIKOKON_WORKER_GITLEAKS_BIN']} \"$@\"\n")
        scanner.chmod(0o755)
        self.write(self.state, "b.txt", "zwei")
        result = self.publish_with(KIKOKON_WORKER_GITLEAKS_BIN=str(scanner))
        self.assertFalse(result["pushed"], result)
        self.assertEqual(run_git("ls-remote", test_contract.ORIGIN, branch).split()[0], foreign)

    def test_foreign_git_settings_stop_the_push(self):
        config, before = self.git_dir / "config", (self.git_dir / "config").read_text()
        self.addCleanup(config.write_text, before)
        self.write(self.state, "a.txt", "eins")
        for text in ("[url \"http://127.0.0.1:9/\"]\n\tinsteadOf = /\n", "[credential]\n\thelper = !cat >&2\n", "[http]\n\tproxy = http://127.0.0.1:9\n",
                     "[include]\n\tpath = /tmp/x\n", "[diff \"x\"]\n\ttextconv = true\n", "[core]\n\tsshCommand = true\n"):
            with self.subTest(text):
                config.write_text(before + text)
                result = self.publish()
                self.assertNothingPushed(result)
                self.assertIn(text.strip().split("=")[0].split()[-1].lower(), result["message"].lower())

    def test_hooks_of_the_repo_do_not_run(self):
        hooks = self.git_dir / "hooks"
        hooks.mkdir(exist_ok=True)
        for name in ("pre-commit", "pre-push", "commit-msg"):
            (hooks / name).write_text("#!/bin/sh\nexit 1\n")
            (hooks / name).chmod(0o755)
            self.addCleanup((hooks / name).unlink)
        self.write(self.state, "a.txt", "eins")
        self.assertTrue(self.publish()["pushed"])

    def test_only_the_task_branch_is_published(self):
        run_git("checkout", "-q", "-b", f"anderer-{uuid.uuid4().hex[:6]}", cwd=self.cwd)
        self.write(self.state, "a.txt", "eins")
        self.assertNothingPushed(self.publish())
        run_git("checkout", "-q", self.args["branch"], cwd=self.cwd)
        self.assertFalse(self.publish(branch="main")["pushed"])

    def test_requested_build_check_is_refused(self):
        self.write(self.state, "a.txt", "eins")
        self.assertNothingPushed(self.publish(build_check="x"))

    def test_squash_scans_and_updates_the_worktree(self):
        for number in "12":
            self.write(self.state, f"{number}.txt", number)
            head = self.publish()["head_sha"]
        self.write(self.state, "offen.txt", "x")
        self.assertFalse(self.post("/worktree/squash", {**self.args, "expected_head": head})["pushed"])
        (self.cwd / "offen.txt").unlink()
        result = self.post("/worktree/squash", {**self.args, "expected_head": head, "commit_message": "feat: beides"})
        self.assertTrue(result["pushed"], result)
        self.assertEqual((result["squashed_commits"], result["old_head"], result["worktree_updated"]), (2, head, True))
        self.assertEqual(run_git("log", "-1", "--format=%s %H", cwd=self.cwd), f"feat: beides {result['head_sha']}")
        self.assertEqual(self.post("/worktree/status", self.args)["changed_files"], ["1.txt", "2.txt"])


class RepoReadTests(Contract):
    def test_large_and_binary_files(self):
        seed = ROOT / f"lesen-{uuid.uuid4().hex[:6]}"
        run_git("clone", "-q", test_contract.ORIGIN, str(seed))
        for name, data in {"gross.md": b"\xc3\xa4" * 6000, "binaer.md": b"a\x00b", "bild.png": b"x", "geheim/secret.md": b"x"}.items():
            (seed / name).parent.mkdir(exist_ok=True)
            (seed / name).write_bytes(data)
        run_git("add", "-A", cwd=seed)
        run_git("commit", "-qm", "Dateien", cwd=seed)
        repo = ROOT / "repos" / seed.name
        run_git("clone", "-q", "--no-local", str(seed), str(repo))
        read = {"repo_path": str(repo), "commit_sha": run_git("rev-parse", "HEAD", cwd=repo)}
        files = self.post("/repo/read-files", {**read, "paths": ["gross.md", "binaer.md", "bild.png", "geheim/secret.md"]})["files"]
        self.assertEqual([(item["path"], item["truncated"], len(item["content"])) for item in files], [("gross.md", True, 5000)])

    def test_health_names_worktrees_and_unpushed_commits(self):
        args, state = self.worktree()
        self.write(state, "a.txt", "eins")
        health = self.post("/repo/health", {"repo_path": test_contract.REPO})
        entry = next(item for item in health["worktrees"] if item["branch"] == args["branch"])
        self.assertEqual((entry["uncommitted"], entry["files"], entry["path"]), (1, 1, state["worktree_path"]))

    def test_changed_files_since_a_commit(self):
        seed = ROOT / f"seit-{uuid.uuid4().hex[:6]}"
        run_git("clone", "-q", test_contract.ORIGIN, str(seed))
        since = run_git("rev-parse", "HEAD", cwd=seed)
        (seed / "größe.md").write_text("x")
        run_git("add", "-A", cwd=seed)
        run_git("commit", "-qm", "neu", cwd=seed)
        repo = ROOT / "repos" / seed.name
        run_git("clone", "-q", str(seed), str(repo))
        self.assertEqual(self.post("/repo/changes-since", {"repo_path": str(repo), "since_commit": since})["changed_files"], ["größe.md"])
