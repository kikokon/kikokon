"""Vertragstests für jeden Kern-Worker. Sprechen ausschließlich HTTP mit dem Worker (siehe README.md)."""
import functools
import json
import os
import shlex
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from schema import SPEC, deviations, errors, response_schema, unknown_keywords

BASE_URL = os.getenv("CONTRACT_BASE_URL", "").rstrip("/")
TOKEN = os.getenv("CONTRACT_TOKEN", "")
REPO = os.getenv("CONTRACT_REPO_PATH", "")
ORIGIN = os.getenv("CONTRACT_ORIGIN", "")
SAME_HOST = os.getenv("CONTRACT_SAME_HOST") == "1"
KNOWN = {item for item in os.getenv("CONTRACT_KNOWN_DEVIATIONS", "").split(",") if item}
SKIP = {item for item in os.getenv("CONTRACT_SKIP", "").split(",") if item}
AGENT = os.getenv("CONTRACT_AGENT", "claude")
IDLE_FILE = os.getenv("CONTRACT_IDLE_FILE", "")
CORE = {"jobs", "verify", "read_only", "model", "idle_exit", "command_guard"}


def deviation(name):
    """Bekannte Abweichung: Der Test muss dann scheitern. Besteht er, ist der Eintrag überholt."""
    def wrap(func):
        @functools.wraps(func)
        def run(self):
            if name not in deviations():
                self.fail(f"{name} fehlt als x-abweichung im Vertrag")
            if name not in KNOWN:
                return func(self)
            try:
                func(self)
            except AssertionError:
                self.skipTest(f"bekannte Abweichung: {name}")
            self.fail(f"Abweichung {name} besteht nicht mehr, Eintrag entfernen")
        return run
    return wrap


class SpecTests(unittest.TestCase):
    """Prüft den Vertrag selbst, ohne Worker."""

    def test_usage_allows_unreported_counts(self):
        schema = SPEC["components"]["schemas"]["Verbrauch"]
        usage = dict(input_tokens=0, output_tokens=4, cache_read_tokens=8, cache_write_tokens=None, total_tokens=12)
        self.assertEqual(errors(schema, usage), [])

    def test_shutting_down_is_an_optional_flag(self):
        schema = SPEC["components"]["schemas"]["StatusVoll"]
        status = dict(is_awake=True, host="", mac="", agent_version="1", protocol_version="1", capabilities=[],
                      claude_installed=False, codex_installed=False, agy_installed=False, gemini_installed=False)
        self.assertEqual(errors(schema, status), [])
        for value in (True, False):
            self.assertEqual(errors(schema, {**status, "shutting_down": value}), [])
        self.assertTrue(errors(schema, {**status, "shutting_down": "ja"}))

    def test_quota_is_optional_and_limited(self):
        schema = SPEC["components"]["schemas"]["StatusVoll"]
        status = {"is_awake": True, "host": "", "mac": "", "agent_version": "1", "protocol_version": "1", "capabilities": [],
                  **{f"{cli}_installed": False for cli in ("claude", "codex", "agy", "gemini")}}
        self.assertEqual(errors(schema, status), [])
        window = {"window_minutes": 300, "status": "ok", "used_percent": 16, "resets_at": 1798630380, "reported_at": 1798620000}
        for changes, valid in (({}, True), ({"used_percent": None, "window_minutes": None}, True), ({"used_percent": 101}, False),
                               ({"used_percent": -1}, False), ({"status": "neu"}, False), ({"resets_at": None}, False),
                               ({"accountId": "konto"}, False)):
            with self.subTest(changes):
                quota = [{"cli": "codex", "windows": [{**window, **changes}]}, {"cli": "claude", "windows": []}]
                self.assertEqual(not errors(schema, {**status, "quota": quota}), valid)

    def test_shared_claude_cases_follow_the_contract(self):
        cases = Path(__file__).resolve().parents[3] / "worker/tests/claude_quota.json"
        schema = SPEC["components"]["schemas"]["StatusVoll"]["properties"]["quota"]
        for case in json.loads(cases.read_text(encoding="utf-8"))["cases"]:
            self.assertEqual(errors(schema, case["quota"]), [], case["name"])

    def test_all_schemas_use_supported_keywords(self):
        found = []

        def walk(node, where):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key == "schema":
                        found.extend(unknown_keywords(value, where))
                    else:
                        walk(value, f"{where}/{key}")
        walk(SPEC["paths"], "paths")
        for name, item in SPEC["components"]["schemas"].items():
            found.extend(unknown_keywords(item, name))
        self.assertEqual(found, [])

    def test_everything_but_status_needs_a_token(self):
        for path, item in SPEC["paths"].items():
            for operation in item.values():
                self.assertEqual("401" not in operation["responses"], path == "/status", path)


@unittest.skipUnless(BASE_URL, "CONTRACT_BASE_URL nicht gesetzt")
class Contract(unittest.TestCase):
    maxDiff = 2000

    @classmethod
    def setUpClass(cls):
        host = urlsplit(BASE_URL).hostname
        if host not in ("127.0.0.1", "localhost", "::1") and os.getenv("CONTRACT_ALLOW_REMOTE") != "1":
            raise RuntimeError("Nur lokale Worker; die Tests verändern das Repo. Sonst CONTRACT_ALLOW_REMOTE=1.")

    def call(self, method, path, body=None, token=TOKEN, headers=None, status=200):
        headers = dict(headers or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        try:
            with urlopen(Request(BASE_URL + path, data=data, headers=headers, method=method), timeout=90) as response:
                code, raw = response.status, response.read()
        except HTTPError as exc:
            with exc:
                code, raw = exc.code, exc.read()
        payload = json.loads(raw)
        self.assertEqual(code, status, f"{method} {path}: {payload}")
        schema = response_schema(method, path.split("?")[0], code)
        if schema is not None:
            self.assertEqual(errors(schema, payload), [], f"{method} {path}")
        return payload

    def post(self, path, body=None, **kwargs):
        return self.call("POST", path, body or {}, **kwargs)

    # --- Hilfen für Worktrees und Prüfläufe
    def need(self, group):
        if group in SKIP:
            self.skipTest(f"Gruppe {group} ausgelassen (CONTRACT_SKIP)")
        if not REPO:
            self.skipTest("CONTRACT_REPO_PATH nicht gesetzt")

    def worktree(self):
        slug = f"ct-{uuid.uuid4().hex[:10]}"
        args = {"repo_path": REPO, "slug": slug, "branch": f"ai/{slug}", "base_branch": ""}
        state = self.post("/worktree/prepare", args)
        self.assertTrue(state.get("exists"), state)
        self.addCleanup(self.post, "/worktree/discard", args)
        return args, state

    def write(self, state, name, text):
        if SAME_HOST:
            (Path(state["worktree_path"]) / name).write_text(text, encoding="utf-8")
            return
        self.need("jobs")
        view = self.wait(self.verify(state["worktree_path"], [f"printf %s {text} > {name}"])["job_id"])
        self.assertTrue(view["success"], view)

    def verify(self, cwd, commands, status=202, **extra):
        return self.post("/jobs", {
            "cli": "verify", "job_id": f"ct-{uuid.uuid4().hex}", "commands": commands,
            "repo_path": REPO, "cwd": cwd, "timeout_sec": 60, **extra,
        }, status=status)

    def wait(self, job_id, seconds=60):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            view = self.call("GET", f"/jobs/{job_id}")
            if view["state"] == "DONE":
                return view
            time.sleep(0.2)
        self.fail(f"Job nicht fertig: {view}")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
                              cwd=cwd or tempfile.gettempdir(), check=True, capture_output=True, text=True).stdout

    def checkouts(self):
        """Was von Prüfaufgaben noch da ist: Ordner und ihre Einträge in Git"""
        folder = Path(REPO).parent / ".kikokon-checkouts"
        listed = self.git("worktree", "list", "--porcelain", cwd=REPO)
        return [*(folder.iterdir() if folder.is_dir() else []), *(line for line in listed.splitlines() if ".kikokon-checkouts" in line)]

    def foreign_commit(self, branch, rewrite=False, name="fremd.txt", text="fremd"):
        """Fremder Commit auf dem Task-Zweig; rewrite ersetzt dabei den letzten Commit."""
        if not ORIGIN:
            self.skipTest("CONTRACT_ORIGIN nicht gesetzt")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            self.git("clone", "-q", "-b", branch, ORIGIN, tmp)
            if rewrite:
                self.git("reset", "-q", "--hard", "HEAD~1", cwd=tmp)
            (Path(tmp) / name).write_text(text, encoding="utf-8")
            self.git("add", "-A", cwd=tmp)
            self.git("commit", "-qm", "fremder Commit", cwd=tmp)
            self.git("push", "-q", "--force", "origin", branch, cwd=tmp)
            return self.git("rev-parse", "HEAD", cwd=tmp).strip()


class AccessTests(Contract):
    def test_every_protected_route_rejects_missing_and_wrong_token(self):
        for template, item in SPEC["paths"].items():
            if template == "/status":
                continue
            path = template.replace("{job_id}", "ct-unbekannt")
            for method in item:
                for token in ("", TOKEN + "x"):
                    with self.subTest(path=path, method=method, token=bool(token)):
                        self.call(method.upper(), path, {} if method == "post" else None, token=token, status=401)

    def test_unknown_path_needs_token_first(self):
        self.call("GET", "/status/extra", token="", status=401)
        self.call("GET", "/gibt-es-nicht", status=404)

    def test_other_auth_scheme_is_rejected(self):
        self.call("GET", "/jobs/ct-unbekannt", token="", headers={"Authorization": f"Basic {TOKEN}"}, status=401)


class StatusTests(Contract):
    def test_full_status_with_token(self):
        status = self.call("GET", "/status")
        self.assertEqual(errors(SPEC["components"]["schemas"]["StatusVoll"], status), [])
        self.assertEqual(CORE - set(status["capabilities"]), set())
        self.assertNotIn(TOKEN, json.dumps(status))
        self.assertIs(status.get("shutting_down", False), False)

    @deviation("faehigkeit-abbrechen")
    def test_reports_cancel(self):
        self.assertIn("cancel", self.call("GET", "/status")["capabilities"])

    def test_wrong_token_is_recognizable(self):
        """Gilt für beide Worker: KIKokon muss ein falsches Token an der Antwort erkennen (TW-857)."""
        status = self.call("GET", "/status", token=TOKEN + "x")
        self.assertTrue(status == {"is_awake": True} or status.get("authorized") is False, status)
        self.assertNotIn("authorized", self.call("GET", "/status"))

    @deviation("status-ohne-token")
    def test_without_valid_token_only_reachable(self):
        for token in ("", TOKEN + "x"):
            self.assertEqual(self.call("GET", "/status", token=token), {"is_awake": True})


class WakeTests(Contract):
    def setUp(self):
        if not IDLE_FILE:
            self.skipTest("CONTRACT_IDLE_FILE nicht gesetzt")
        self.counter = Path(IDLE_FILE)
        self.counter.write_text("14\n", encoding="utf-8")
        self.addCleanup(self.counter.unlink)

    def test_resets_the_idle_counter(self):
        for headers in ({}, {"X-KIKokon-Worker-Protocol": "999"}):
            self.counter.write_text("14\n", encoding="utf-8")
            self.assertEqual(self.post("/wake", headers=headers), {"success": True})
            self.assertEqual(self.counter.read_text(encoding="utf-8"), "0\n")

    def test_body_does_not_matter(self):
        for body in (None, [], "text"):
            self.counter.write_text("14\n", encoding="utf-8")
            self.assertEqual(self.call("POST", "/wake", body), {"success": True})
            self.assertEqual(self.counter.read_text(encoding="utf-8"), "0\n")

    def test_without_valid_token_the_counter_stays(self):
        for token in ("", TOKEN + "x"):
            self.post("/wake", token=token, status=401)
        self.assertEqual(self.counter.read_text(encoding="utf-8"), "14\n")

    def test_a_counter_that_cannot_be_written_is_reported(self):
        self.counter.unlink()
        self.counter.mkdir()
        try:
            self.assertEqual(self.post("/wake", status=500), {"success": False})
        finally:
            self.counter.rmdir()
            self.counter.touch()


class ModelTests(Contract):
    def test_model_list(self):
        self.assertEqual(self.call("GET", f"/models?cli={AGENT}")["cli"], AGENT)

    def test_unknown_agent(self):
        self.call("GET", "/models?cli=gibt-es-nicht", status=400)


class JobRequestTests(Contract):
    """Ablehnungen vor dem Start; ohne laufende Prozesse."""

    def test_invalid_requests_are_rejected_at_once(self):
        prompt = {"cli": AGENT, "prompt": "x"}
        for body in (
            {}, {"cli": AGENT, "prompt": " "}, {**prompt, "job_id": "kurz"}, {**prompt, "job_id": "../../etc/x"},
            {**prompt, "model": "a b"}, {**prompt, "reasoning_effort": "riesig"},
            {**prompt, "cwd": "/"}, {**prompt, "cwd": "/", "repo_path": "/"},
            {"cli": "verify"}, {"cli": "verify", "commands": []}, {"cli": "verify", "commands": ["a\nb"]},
            {"cli": "verify", "commands": ["true"] * 21}, {"cli": "verify", "commands": ["x" * 501]},
        ):
            with self.subTest(str(body)[:80]):
                self.post("/jobs", body, status=400)

    def test_context_files_are_checked_before_the_start(self):
        if "context_files" not in self.call("GET", "/status")["capabilities"]:
            self.skipTest("Fähigkeit context_files nicht gemeldet")
        body = {"cli": AGENT, "prompt": "x", "repo_path": REPO, "cwd": REPO}
        for files, reason in ((["README.md", "gibt/es/nicht.py"], "gibt es im Stand"), (["../x.py"], "außerhalb"),
                              ([".env"], "Zugangsdaten"), (["readme.MD"], "README.md"), ("README.md", "Liste")):
            with self.subTest(files):
                job_id = f"ct-{uuid.uuid4().hex}"
                refused = self.post("/jobs", {**body, "job_id": job_id, "context_files": files}, status=400)
                self.assertIn(reason, refused["error"])
                self.call("GET", f"/jobs/{job_id}", status=404)
        self.assertIn("Repository", self.post("/jobs", {"cli": AGENT, "prompt": "x", "context_files": ["README.md"]}, status=400)["error"])

    def test_protocol_mismatch_is_checked_before_the_body(self):
        self.post("/jobs", {}, headers={"X-KIKokon-Worker-Protocol": "999"}, status=409)

    def test_unknown_job(self):
        self.call("GET", "/jobs/ct-unbekannt", status=404)
        self.post("/jobs/ct-unbekannt/cancel", status=404)
        self.call("GET", "/jobs/kurz", status=404)

    @deviation("unbekannter-agent")
    def test_unknown_agent_is_rejected(self):
        self.post("/jobs", {"cli": "gibt-es-nicht", "prompt": "x"}, status=400)


class JobRunTests(Contract):
    """Ablauf anhand von Prüfläufen, also ohne Modell."""

    def setUp(self):
        self.need("jobs")
        self.args, self.state = self.worktree()
        self.cwd = self.state["worktree_path"]

    def test_verify_success_carries_the_evidence(self):
        view = self.wait(self.verify(self.cwd, ["echo eins", "echo zwei"])["job_id"])
        self.assertEqual((view["outcome"], view["success"], view["exit_code"]), ("OK", True, 0))
        lines = view["output"].splitlines()
        self.assertIn(f"TW_VERIFY_HEAD={self.state['head_sha']}", lines)
        self.assertIn("TW_VERIFY_DIRTY=0", lines)
        self.assertIn("TW_VERIFY_OK", lines)
        self.assertLess(lines.index("eins"), lines.index("zwei"))

    def test_verify_stops_at_the_first_failure(self):
        view = self.wait(self.verify(self.cwd, ["exit 3", "echo danach"])["job_id"])
        self.assertEqual((view["outcome"], view["success"], view["exit_code"]), ("ERROR", False, 3))
        self.assertIn("TW_VERIFY_FAILED=3", view["output"].splitlines())
        self.assertNotIn("danach", view["output"].splitlines())
        self.assertNotIn("TW_VERIFY_OK", view["output"])

    def test_same_job_id_never_starts_twice(self):
        job_id = f"ct-{uuid.uuid4().hex}"
        commands = ["echo x >> laeufe.txt", "sleep 1", "cat laeufe.txt"]
        for _ in range(3):
            self.verify(self.cwd, commands, job_id=job_id)
        view = self.wait(job_id)
        self.verify(self.cwd, commands, job_id=job_id)
        self.assertEqual(self.wait(job_id)["finished_at"], view["finished_at"])
        self.assertEqual(view["output"].splitlines().count("x"), 1)

    def test_cancel_ends_all_processes(self):
        job_id = self.verify(self.cwd, ["(sleep 5; echo zu-spaet > spaet.txt) & sleep 60"])["job_id"]
        time.sleep(1.5)
        view = self.post(f"/jobs/{job_id}/cancel")
        self.assertEqual((view["state"], view["outcome"], view["success"]), ("DONE", "CANCELLED", False))
        self.assertEqual(self.post(f"/jobs/{job_id}/cancel")["outcome"], "CANCELLED")
        time.sleep(5)
        self.assertEqual(self.post("/worktree/status", self.args)["uncommitted_files"], [])

    def test_cancel_leaves_other_jobs_and_the_worker_alone(self):
        _, other = self.worktree()
        survivor = self.verify(other["worktree_path"], ["sleep 4", "echo fertig"])["job_id"]
        job_id = self.verify(self.cwd, ["(sleep 60; echo x > spaet.txt) & setsid sleep 60 & sleep 60; echo x > spaet.txt"])["job_id"]
        time.sleep(1.5)
        self.assertEqual(self.post(f"/jobs/{job_id}/cancel")["outcome"], "CANCELLED")
        self.assertEqual(self.post("/worktree/status", self.args)["uncommitted_files"], [])
        view = self.wait(survivor)
        self.assertEqual((view["outcome"], "fertig" in view["output"].splitlines()), ("OK", True))

    PULSE_LOOP = "-c 'while :; do date +%s%N > puls.neu; mv puls.neu puls; sleep 0.1; done' < /dev/null > /dev/null 2>&1"
    PULSE = f"env -i setsid -f sh {PULSE_LOOP}"

    def assertNoPulse(self):
        """Der abgekoppelte Prozess aus PULSE lief und schreibt nicht mehr."""
        if SAME_HOST:  # Von außen und sofort: Ein weiterer Job könnte erst selbst beenden, was noch läuft.
            pulse = Path(self.cwd) / "puls"
            before = pulse.read_bytes()
            time.sleep(1)
            self.assertEqual(pulse.read_bytes(), before)
            pulse.unlink()
            return
        view = self.wait(self.verify(self.cwd, ["a=$(cat puls) && sleep 1 && test \"$a\" = \"$(cat puls)\"", "rm puls"])["job_id"])
        self.assertTrue(view["success"], view)

    def survivor(self):
        """Job in einem anderen Worktree; die Rückgabe beendet ihn und prüft, dass er ungestört blieb."""
        _, other = self.worktree()
        job_id = self.verify(other["worktree_path"], ["while [ ! -e ende ]; do sleep 0.2; done", "echo fertig"], timeout_sec=120)["job_id"]

        def finish():
            self.assertEqual(self.call("GET", f"/jobs/{job_id}")["state"], "RUNNING")
            self.write(other, "ende", "x")
            view = self.wait(job_id)
            self.assertEqual((view["outcome"], "fertig" in view["output"].splitlines()), ("OK", True))
        return finish

    def detached_processes_end(self):
        """Erfolg, Abbruch und Zeitlimit"""
        for end, command, extra in (("OK", "sleep 1", {}), ("CANCELLED", "sleep 60", {}), ("TIMEOUT", "sleep 60", {"timeout_sec": 10})):
            with self.subTest(end):
                job_id = self.verify(self.cwd, [self.PULSE, command], **extra)["job_id"]
                if end == "CANCELLED":
                    time.sleep(1.5)
                    self.post(f"/jobs/{job_id}/cancel")
                self.assertEqual(self.wait(job_id)["outcome"], end)
                self.assertNoPulse()

    def test_detached_processes_without_environment_end_with_the_job(self):
        finish = self.survivor()
        self.detached_processes_end()
        finish()

    def test_processes_that_are_hard_to_recognize_end_with_the_job(self):
        self.write(self.state, "faden.py", """
import ctypes, os, platform, threading, time
def beat():
    while True:
        with open("puls.neu", "w") as file:
            file.write(str(time.time_ns()))
        os.replace("puls.neu", "puls")
        time.sleep(0.1)
threading.Thread(target=beat).start()
time.sleep(0.3)
ctypes.CDLL(None).syscall({"x86_64": 60, "aarch64": 93}[platform.machine()], 0)  # exit: beendet nur den Haupt-Thread
""")
        for name, command in (
            ("Name ohne gültiges UTF-8", f"""n=$(printf 'p\\377'); cp "$(command -v sh)" "$n"; env -i setsid -f "./$n" {self.PULSE_LOOP}; sleep 1; rm "$n" """),
            ("Haupt-Thread beendet", 'env -i setsid -f "$(command -v python3)" faden.py < /dev/null > /dev/null 2>&1; sleep 1'),
        ):
            with self.subTest(name):
                self.assertEqual(self.wait(self.verify(self.cwd, [command])["job_id"])["outcome"], "OK")
                self.assertNoPulse()

    def test_a_job_whose_exit_code_cannot_be_saved_leaves_nothing_behind(self):
        # Ein Ordner namens exit lässt das Speichern scheitern wie eine volle Platte.
        block = 'cd "$TMPDIR/.." && mkdir exit'
        for name, end, commands, extra in (
            ("bleibt voll", "TIMEOUT", [f"({block})", self.PULSE, "sleep 1"], {"timeout_sec": 10}),
            ("wieder frei", "OK", [f"({block}; setsid -f sh -c 'sleep 3; rmdir exit' > /dev/null 2>&1)", self.PULSE, "sleep 1"], {}),
        ):
            with self.subTest(name):
                self.assertEqual(self.wait(self.verify(self.cwd, commands, **extra)["job_id"])["outcome"], end)
                self.assertNoPulse()

    def test_pipes_in_the_folder_of_a_job_do_not_hold_up_its_end(self):
        # Wer eine Pipe ohne Gegenstelle öffnet, wartet für immer. Der Worker darf an keiner hängen bleiben.
        for name, end, command in (
            ("Schreiben", "TIMEOUT", "mkfifo state.neu exit.neu exit.tmp"),
            ("Exit-Code lesen", "TIMEOUT", "mkfifo exit"),
            ("Ausgabe lesen", "CANCELLED", "rm out err; mkfifo out err incidents.jsonl"),
        ):
            with self.subTest(name):
                job_id = self.verify(self.cwd, [f'(cd "$TMPDIR/.." && {command})', self.PULSE, "sleep 60"], timeout_sec=10)["job_id"]
                if end == "CANCELLED":
                    time.sleep(1.5)
                    self.post(f"/jobs/{job_id}/cancel")
                self.assertEqual(self.wait(job_id, seconds=30)["outcome"], end)
                self.assertNoPulse()

    def test_links_in_the_folder_of_a_job_do_not_reveal_the_worker(self):
        # `self` ist, wer den Verweis liest. Der Worker gäbe so seine eigene Umgebung samt Token als Ausgabe des Jobs heraus.
        # Ein Worker ohne Rechte von root kann `environ` unter Umständen selbst nicht lesen, `status` aber immer.
        for name, command in (
            ("Umgebung", 'for name in out err; do ln -sfn /proc/self/environ "$J/$name"; done'),
            ("Status", 'for name in out err; do ln -sfn /proc/self/status "$J/$name"; done'),
            ("Ordner", 'mkdir weg && ln -s /proc/self/status weg/out && ln -s /proc/self/status weg/err && '
                       'mv "$J" "$J-alt" && ln -s "$PWD/weg" "$J"'),
        ):
            with self.subTest(name):
                job_id = self.verify(self.cwd, [f'J=$(dirname "$TMPDIR"); {command}', self.PULSE, "sleep 60"])["job_id"]
                time.sleep(1.5)
                views = [self.call("GET", f"/jobs/{job_id}"), self.post(f"/jobs/{job_id}/cancel"), self.wait(job_id)]
                self.assertEqual(views[-1]["outcome"], "CANCELLED")
                for view in views:
                    self.assertNotIn(TOKEN, json.dumps(view))
                    self.assertNotIn("PATH=", json.dumps(view))
                    self.assertNotIn("PPid:", json.dumps(view))
                self.assertNoPulse()

    def test_a_job_that_destroys_its_state_still_ends_completely(self):
        for name, command, end in (("fehlt", 'rm -f "$J/state.json"', "CANCELLED"), ("kaputt", 'echo kaputt > "$J/state.json"', "TIMEOUT")):
            with self.subTest(name):
                loop = f'J=$(dirname "$TMPDIR"); while :; do {command}; sleep 0.02; done &'
                commands = ["echo x >> laeufe.txt", self.PULSE, loop, "sleep 60"]
                job_id = self.verify(self.cwd, commands, timeout_sec=10)["job_id"]
                time.sleep(2)
                self.assertEqual(self.verify(self.cwd, commands, job_id=job_id)["state"], "RUNNING")
                if end == "CANCELLED":
                    self.post(f"/jobs/{job_id}/cancel")
                self.assertEqual(self.wait(job_id, seconds=30)["outcome"], end)
                self.assertNoPulse()
                view = self.wait(self.verify(self.cwd, ["cat laeufe.txt", "rm laeufe.txt"])["job_id"])
                self.assertEqual(view["output"].splitlines().count("x"), 1)

    def test_a_job_that_signals_its_own_process_group_leaves_nothing_behind(self):
        view = self.wait(self.verify(self.cwd, [self.PULSE, "sleep 1; kill 0; sleep 60"])["job_id"])
        self.assertEqual(view["outcome"], "ERROR")
        self.assertNoPulse()

    def test_cancel_of_a_finished_job_changes_nothing(self):
        job_id = self.verify(self.cwd, ["echo fertig"])["job_id"]
        self.wait(job_id)
        self.assertEqual(self.post(f"/jobs/{job_id}/cancel")["outcome"], "OK")

    def test_timeout(self):
        view = self.wait(self.verify(self.cwd, ["sleep 60"], timeout_sec=1)["job_id"])
        self.assertEqual((view["outcome"], view["timeout_sec"]), ("TIMEOUT", 10))

    def test_idle_exit(self):
        view = self.wait(self.verify(self.cwd, ["echo da", "sleep 60"], idle_exit_sec=3)["job_id"])
        self.assertEqual(view["outcome"], "HUNG")
        self.assertIn("da", view["output"].splitlines())

    def test_worker_token_is_not_visible_to_commands(self):
        view = self.wait(self.verify(self.cwd, ["env"])["job_id"])
        self.assertTrue(view["success"], view)
        self.assertNotIn(TOKEN, view["output"])


class CheckTaskTests(Contract):
    """Prüfaufgaben im eigenen Ordner, mit einem Attrappen-Agenten (Zeile `BEFEHL …` führt einen Shell-Befehl aus)."""

    def setUp(self):
        self.need("jobs")
        self.args, self.state = self.worktree()

    def check_task(self, prompt, **extra):
        job = self.post("/jobs", {
            "cli": AGENT, "job_id": f"ct-{uuid.uuid4().hex}", "prompt": prompt, "repo_path": REPO, "cwd": REPO, "read_only": True,
            "check_checkout": True, "base_branch": "main", "timeout_sec": 60, **extra}, status=202)
        return self.wait(job["job_id"])

    def test_reads_the_newest_commit_and_names_it(self):
        self.assertIn("check_checkout", self.call("GET", "/status")["capabilities"])
        before = self.git("rev-parse", "HEAD", cwd=REPO).strip()
        merged = self.foreign_commit("main", text=uuid.uuid4().hex)
        seen = Path(self.enterContext(tempfile.TemporaryDirectory())) / "gesehen"
        view = self.check_task(f"BEFEHL (git rev-parse HEAD; pwd) > {seen}")
        self.assertEqual(view["check_commit"], merged, view)
        head, folder = seen.read_text(encoding="utf-8").split()
        self.assertEqual((head, Path(folder).parent.name), (merged, ".kikokon-checkouts"))
        self.assertFalse(view.get("check_dirty"), view)
        # Haupt-Klon und der Worktree des anderen Tasks bleiben, wie sie sind, und der eigene Ordner ist wieder weg.
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=REPO).strip(), before)
        self.assertEqual(self.post("/worktree/status", self.args)["head_sha"], self.state["head_sha"])
        self.assertEqual(self.checkouts(), [])

    def test_without_a_branch_the_default_branch_of_origin_counts(self):
        """Der Standardbranch kann seit dem Klonen gewechselt haben."""
        if not ORIGIN:
            self.skipTest("CONTRACT_ORIGIN nicht gesetzt")
        branch = f"standard-{uuid.uuid4().hex[:6]}"
        self.git("push", "-q", ORIGIN, f"main:refs/heads/{branch}", cwd=REPO)
        commit = self.foreign_commit(branch)
        self.addCleanup(self.git, "symbolic-ref", "HEAD", "refs/heads/main", cwd=ORIGIN)
        self.git("symbolic-ref", "HEAD", f"refs/heads/{branch}", cwd=ORIGIN)
        self.assertEqual(self.check_task("x", base_branch="")["check_commit"], commit)

    def test_a_narrow_clone_still_reads_the_newest_commit(self):
        """Der Klon holt von sich aus nur main, kennt den Zweig aber von früher."""
        if not ORIGIN:
            self.skipTest("CONTRACT_ORIGIN nicht gesetzt")
        branch = f"release-{uuid.uuid4().hex[:6]}"
        self.git("push", "-q", ORIGIN, f"main:refs/heads/{branch}", cwd=REPO)
        self.git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", cwd=REPO)
        setting = "remote.origin.fetch"
        before = self.git("config", setting, cwd=REPO).strip()
        self.addCleanup(self.git, "config", setting, before, cwd=REPO)
        self.git("config", setting, "+refs/heads/main:refs/remotes/origin/main", cwd=REPO)
        commit = self.foreign_commit(branch)
        self.assertEqual(self.check_task("x", base_branch=branch)["check_commit"], commit)

    def test_a_local_branch_never_replaces_a_missing_one_at_origin(self):
        branch = f"nur-lokal-{uuid.uuid4().hex[:6]}"
        self.git("branch", branch, "main", cwd=REPO)
        self.addCleanup(self.git, "branch", "-D", branch, cwd=REPO)
        view = self.check_task("x", base_branch=branch)
        self.assertEqual((view["outcome"], view["success"], view["check_commit"]), ("ERROR", False, None), view)

    def test_changed_files_are_reported(self):
        view = self.check_task("BEFEHL echo x > neu.txt")
        self.assertEqual((view["check_dirty"], view["changed_files"]), (True, ["neu.txt"]), view)
        self.assertEqual([(i["kind"], i["rule"]) for i in view["incidents"]], [("CHECK_REPO_MODIFIED", "check-repo-dirty")])
        self.assertEqual(self.checkouts(), [])

    def test_never_reads_another_branch_than_requested(self):
        for branch in ("gibt-es-nicht", "main~1", "main..main", "-main", "x" * 300):
            with self.subTest(branch[:20]):
                view = self.check_task("x", base_branch=branch)
                self.assertEqual((view["outcome"], view["success"], view["check_commit"]), ("ERROR", False, None), view)
        self.assertEqual(self.checkouts(), [])

    def test_does_not_disturb_another_run_in_the_same_repo(self):
        other = self.verify(self.state["worktree_path"], ["sleep 2", "echo x > a.txt"])["job_id"]
        self.assertTrue(self.check_task("x")["success"])
        self.assertEqual(self.wait(other)["outcome"], "OK")
        self.assertEqual(self.post("/worktree/status", self.args)["uncommitted_files"], ["a.txt"])


class RepoTests(Contract):
    def setUp(self):
        self.need("repo")

    def test_ensure_existing_repo(self):
        self.assertFalse(self.post("/repo/ensure", {"repo_path": REPO})["cloned"])

    def test_ensure_rejects_unapproved_sources_and_paths(self):
        self.post("/repo/ensure", {"repo_path": ""}, status=400)
        self.post("/repo/ensure", {"repo_path": "/etc", "git_url": "https://example.org/a/b.git"}, status=400)
        self.post("/repo/ensure", {"repo_path": str(Path(REPO).parent), "git_url": "https://git.example.org/a/b.git"}, status=400)
        self.post("/repo/ensure", {"repo_path": REPO + "/../ausbruch", "git_url": "https://git.example.org/a/b.git"}, status=400)
        for url in ("http://example.org/a/b.git", "https://nicht-freigegeben.example/a/b.git", "file:///etc", "ext::sh -c id"):
            with self.subTest(url):
                self.post("/repo/ensure", {"repo_path": REPO + "-fehlt", "git_url": url}, status=400)

    def test_ensure_rejects_credentials_and_preserves_existing_directory(self):
        secret = f"tok-{uuid.uuid4().hex}"
        reply = self.post(
            "/repo/ensure",
            {"repo_path": REPO + "-cred", "git_url": f"https://po-test:{secret}@git.example.org/team/demo.git"},
            status=400,
        )
        self.assertNotIn(secret, json.dumps(reply))
        if SAME_HOST:
            existing = Path(REPO).parent / f"belegt-{uuid.uuid4().hex[:8]}"
            existing.mkdir()
            marker = existing / "inhalt.txt"
            marker.write_text("bleibt", encoding="utf-8")
            self.addCleanup(lambda: (marker.unlink(missing_ok=True), existing.rmdir()))
            self.post("/repo/ensure", {"repo_path": str(existing), "git_url": "https://git.example.org/team/demo.git"}, status=400)
            self.assertEqual(marker.read_text(encoding="utf-8"), "bleibt")

    def test_health(self):
        self.assertTrue(self.post("/repo/health", {"repo_path": REPO})["supported"])
        self.assertFalse(self.post("/repo/health", {"repo_path": "/"})["supported"])

    def test_tree_and_files_of_one_commit(self):
        tree = self.post("/repo/file-tree", {"repo_path": REPO, "max_files": 10000})
        self.assertTrue(tree["success"], tree)
        paths = [item["path"] for item in tree["files"]]
        self.assertIn("README.md", paths)
        self.assertEqual(paths, sorted(paths))
        read = {"repo_path": REPO, "commit_sha": tree["commit_sha"]}
        files = self.post("/repo/read-files", {**read, "paths": ["README.md", "fehlt.md", ".env"]})["files"]
        self.assertEqual([item["path"] for item in files], ["README.md"])
        for paths in ([], [".env"], ["../README.md"], ["/etc/passwd"]):
            self.post("/repo/read-files", {**read, "paths": paths}, status=400)
        self.post("/repo/read-files", {**read, "commit_sha": "HEAD", "paths": ["README.md"]}, status=400)
        self.post("/repo/file-tree", {"repo_path": "/"}, status=400)

    def test_changes_since(self):
        now = self.post("/repo/changes-since", {"repo_path": REPO, "since_commit": ""})
        self.assertRegex(now["main_commit"], "^[0-9a-f]{40}$")
        same = self.post("/repo/changes-since", {"repo_path": REPO, "since_commit": now["main_commit"]})
        self.assertEqual((same["commit_found"], same["changed_files"]), (True, []))
        self.assertFalse(self.post("/repo/changes-since", {"repo_path": REPO, "since_commit": "0" * 39 + "1"})["commit_found"])
        self.post("/repo/changes-since", {"repo_path": REPO, "since_commit": "--all"}, status=400)


class WorktreeTests(Contract):
    def setUp(self):
        self.need("worktree")

    def git_in_worktree(self, state, *calls):
        """Wie write(): auf demselben Rechner direkt, sonst über einen Prüflauf im Worktree"""
        if SAME_HOST:
            for call in calls:
                self.git(*call, cwd=state["worktree_path"])
            return
        self.need("jobs")
        prefix = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org"]
        view = self.wait(self.verify(state["worktree_path"], [shlex.join([*prefix, *call]) for call in calls])["job_id"])
        self.assertTrue(view["success"], view)

    def test_prepare_is_repeatable_and_starts_clean(self):
        args, state = self.worktree()
        self.assertEqual((state["branch"], state["has_changes"], state["ahead"]), (args["branch"], False, 0))
        again = self.post("/worktree/prepare", args)
        self.assertEqual((again["worktree_path"], again["head_sha"]), (state["worktree_path"], state["head_sha"]))

    def test_invalid_names_and_paths(self):
        for change in ({"slug": "../x"}, {"branch": "a..b"}, {"branch": "a b"}, {"repo_path": "/"}):
            with self.subTest(str(change)):
                body = {"repo_path": REPO, "slug": "ct-x", "branch": "ai/ct-x", **change}
                self.assertFalse(self.post("/worktree/status", body)["supported"])

    def test_status_without_worktree(self):
        self.assertFalse(self.post("/worktree/status", {"repo_path": REPO, "slug": "ct-fehlt", "branch": "ai/ct-fehlt"})["exists"])

    def test_change_publish_and_discard(self):
        args, state = self.worktree()
        self.assertFalse(self.post("/worktree/publish", args)["pushed"])
        self.write(state, "neu.txt", "inhalt")
        dirty = self.post("/worktree/status", args)
        self.assertEqual((dirty["has_changes"], dirty["uncommitted_files"]), (True, ["neu.txt"]))
        result = self.post("/worktree/publish", {**args, "commit_message": "test: neu", "build_check": "", "merge_remote": False})
        self.assertTrue(result["pushed"], result)
        clean = self.post("/worktree/status", args)
        self.assertEqual((clean["pushed"], clean["ahead"], clean["head_sha"], clean["changed_files"]),
                         (True, 1, result["head_sha"], ["neu.txt"]))
        self.assertTrue(self.post("/worktree/discard", args)["success"])
        self.assertFalse(self.post("/worktree/status", args)["exists"])
        self.assertTrue(self.post("/worktree/discard", args)["success"])
        # Der Zweig auf origin bleibt: erneutes Vorbereiten nimmt ihn wieder auf.
        self.assertEqual(self.post("/worktree/prepare", args)["head_sha"], result["head_sha"])

    def test_status_changed_files_includes_new_deleted_renamed_and_untracked(self):
        args, state = self.worktree()
        src_commit = "README.md"  # liegt im Basis-Repo
        self.git_in_worktree(state, ["mv", src_commit, "moved_commit.txt"])
        self.write(state, "added_commit.txt", "neu")
        self.git_in_worktree(state, ["add", "-A"], ["commit", "-qm", "rename and add"], ["mv", "added_commit.txt", "moved_staged.txt"])
        self.write(state, "untracked.txt", "offen")

        status = self.post("/worktree/status", args)
        changed = set(status["changed_files"])
        for expected in (src_commit, "moved_commit.txt", "moved_staged.txt", "untracked.txt"):
            self.assertIn(expected, changed, f"Erwartet {expected} in {sorted(changed)}")
        self.assertFalse(any(" -> " in item for item in changed), f"Umbennungs-Pfeil in {sorted(changed)}")

    def test_something_else_in_place_of_the_worktree_is_not_a_missing_one(self):
        if not SAME_HOST:
            self.skipTest("nur auf demselben Rechner")
        args, state = self.worktree()
        other = {**args, "slug": args["slug"] + "-datei", "branch": args["branch"] + "-datei"}
        self.assertNotIn("unclear", self.post("/worktree/status", other))
        place = Path(state["worktree_path"] + "-datei")
        place.write_text("kein Ordner", encoding="utf-8")
        self.addCleanup(place.unlink)
        view = self.post("/worktree/status", other)
        self.assertEqual((view["exists"], view.get("unclear")), (False, True), view)

    def test_empty_folder_counts_as_not_cloned(self):
        if not SAME_HOST:
            self.skipTest("nur auf demselben Rechner")
        empty = Path(REPO + "-leer")
        empty.mkdir()
        self.addCleanup(empty.rmdir)
        view = self.post("/worktree/status", {"repo_path": str(empty), "slug": "ct-leer", "branch": "ai/ct-leer"})
        self.assertEqual(view["message"], f"Repository unter {empty} noch nicht geklont.")

    def test_foreign_folder_and_broken_link_are_unclear(self):
        if not SAME_HOST:
            self.skipTest("nur auf demselben Rechner")
        args, state = self.worktree()
        place = Path(state["worktree_path"])
        for name, create, remove in (("ordner", Path.mkdir, Path.rmdir), ("link", lambda path: path.symlink_to(path.parent / "fehlt"), Path.unlink),
                                     ("haupt", lambda path: path.symlink_to(REPO), Path.unlink)):
            with self.subTest(name):
                other = {**args, "slug": f"{args['slug']}-{name}", "branch": f"{args['branch']}-{name}"}
                target = place.parent.with_name(".kikokon-worktrees") / f"{place.name}-{name}"
                target.parent.mkdir(exist_ok=True)
                create(target)
                self.addCleanup(remove, target)
                view = self.post("/worktree/status", other)
                self.assertEqual((view["exists"], view.get("unclear")), (False, True), view)

    def test_asking_for_the_state_writes_nothing(self):
        args, state = self.worktree()
        cwd = Path(state["worktree_path"])
        index = Path(self.git("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=cwd).strip())
        os.utime(cwd / "README.md", (1, 1))  # Sonst gäbe es für Git nichts nachzutragen.
        before = index.read_bytes()
        self.assertTrue(self.post("/worktree/status", args)["exists"])
        self.assertEqual(index.read_bytes(), before)

    def test_prepare_can_leave_an_existing_worktree_as_it_is(self):
        self.assertIn("keep_head", self.call("GET", "/status")["capabilities"])
        args, _ = self.published()
        state = self.post("/worktree/status", args)
        self.foreign_commit(args["branch"])
        kept = self.post("/worktree/prepare", {**args, "keep_head": True})
        self.assertEqual((kept["exists"], kept["head_sha"]), (True, state["head_sha"]), kept)

    def remote_head(self, branch):
        return self.git("ls-remote", ORIGIN, f"refs/heads/{branch}").split()[0]

    def published(self):
        args, state = self.worktree()
        self.write(state, "a.txt", "eins")
        self.assertTrue(self.post("/worktree/publish", args)["pushed"])
        return args, state

    def test_publish_keeps_newer_commits_from_origin(self):
        args, state = self.published()
        self.foreign_commit(args["branch"])
        self.write(state, "b.txt", "zwei")
        self.assertTrue(self.post("/worktree/publish", args)["pushed"])
        self.assertEqual(self.post("/worktree/status", args)["changed_files"], ["a.txt", "b.txt", "fremd.txt"])

    def test_diverged_branch_is_only_merged_on_request(self):
        args, _ = self.published()
        foreign = self.foreign_commit(args["branch"], rewrite=True)
        result = self.post("/worktree/publish", args)
        self.assertEqual((result["pushed"], result.get("branch_diverged"), result.get("remote_sha")), (False, True, foreign))
        self.assertEqual([item["sha"] for item in result["remote_only_commits"]], [foreign])
        self.assertEqual(self.remote_head(args["branch"]), foreign)
        merged = self.post("/worktree/publish", {**args, "merge_remote": True})
        self.assertTrue(merged["pushed"], merged)
        self.assertEqual(self.remote_head(args["branch"]), merged["head_sha"])
        self.assertEqual(self.post("/worktree/status", args)["changed_files"], ["a.txt", "fremd.txt"])

    def test_squash_or_reasoned_refusal(self):
        args, state = self.worktree()
        for number in ("1", "2"):
            self.write(state, f"d{number}.txt", number)
            result = self.post("/worktree/publish", args)
            self.assertTrue(result["pushed"], result)
        squashed = self.post("/worktree/squash", {**args, "expected_head": result["head_sha"]})
        if squashed["pushed"]:
            self.assertEqual(self.post("/worktree/status", args)["ahead"], 1)
        else:
            self.assertIn(squashed["secret_scan"]["state"], ("unavailable", "error"))
        wrong = self.post("/worktree/squash", {**args, "expected_head": "0" * 40})
        self.assertFalse(wrong["pushed"])
        self.assertFalse(self.post("/worktree/squash", {**args, "branch": "main"})["pushed"])

    def test_secret_scan_answers(self):
        args, _ = self.worktree()
        self.assertTrue(self.post("/worktree/secret-scan", args)["supported"])

    @deviation("push-ohne-scan")
    def test_publish_blocks_a_secret(self):
        args, state = self.worktree()
        # zur Laufzeit zusammengesetzt, damit diese Datei selbst keinen Fund auslöst
        self.write(state, "zugang.txt", "token=" + "ghp_" + "".join(chr(97 + (i * 7) % 26) + str(i % 10) for i in range(18)))
        result = self.post("/worktree/publish", args)
        self.assertFalse(result["pushed"], result)
        self.assertEqual(result["secret_scan"]["state"], "current")
        self.assertEqual(result["secret_scan"]["findings"][0]["file"], "zugang.txt")
        self.assertEqual(self.post("/worktree/status", args)["ahead"], 0)

    @deviation("discard-fremder-branch")
    def test_discard_refuses_foreign_branch(self):
        body = {"repo_path": REPO, "slug": "ct-fehlt", "branch": "nicht-vom-task"}
        self.assertFalse(self.post("/worktree/discard", body)["success"])


if __name__ == "__main__":
    unittest.main()
