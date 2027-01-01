"""Kontingent der KI-Konten im Python-Agenten (TW-745), Codex nur mit nachgebildeter CLI."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from config.private_markers import private_only

from .tests_worker_agent_jobs import LINUX, _load

ROOT = Path(__file__).resolve().parents[3]
ACCOUNT = "konto-geheim"
EMAIL = "po-test@example.org"
NOW = 1798620000
PRIMARY = {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": 1798630380}
SECONDARY = {"usedPercent": 16, "windowDurationMins": 10080, "resetsAt": 1799217180}
RESULT = {
    "ordinaryUsageAllowed": False, "accountId": ACCOUNT,
    "rateLimits": {
        "limitId": "codex", "limitName": None, "primary": PRIMARY, "secondary": SECONDARY,
        "credits": {"hasCredits": False, "unlimited": False, "balance": "0"}, "planType": "plus",
        "rateLimitReachedType": "rate_limit_reached", "email": EMAIL,
    },
    "rateLimitsByLimitId": {"codex": {}},
}
WINDOWS = [
    {"window_minutes": 300, "status": "exhausted", "used_percent": 100, "resets_at": 1798630380, "reported_at": NOW},
    {"window_minutes": 10080, "status": "ok", "used_percent": 16, "resets_at": 1799217180, "reported_at": NOW},
]

# Verhalten je nach Datei „modus“; jeder Start und jede Nachricht landet im Protokoll.
FAKE_CODEX = r"""
import json, sys, time
from pathlib import Path
here = Path(__file__).parent
mode = (here / "modus").read_text()
log = (here / "protokoll").open("a")
print(json.dumps(sys.argv[1:]), file=log, flush=True)
if mode == "unbekannt":
    sys.exit(2)
def say(data):
    print(json.dumps(data), flush=True)
for line in sys.stdin:
    message = json.loads(line)
    print(json.dumps(message), file=log, flush=True)
    if mode == "stumm":
        time.sleep(60)
    if message.get("id") == 1:
        say({"method": "hinweis", "params": {"email": "po-test@example.org"}})
        print("kein JSON", flush=True)
        say({"id": 1, "result": {"userAgent": "attrappe"}})
    elif message.get("id") is not None:
        if mode == "abgelehnt":
            say({"id": 2, "error": {"code": -32600, "message": "chatgpt authentication required konto-geheim"}})
        elif mode == "netz":
            say({"id": 2, "error": {"code": -32603, "message": "failed to fetch konto-geheim"}})
        elif mode == "haengt":
            sys.stdout.write('{"id": 2, "result"')
            sys.stdout.flush()
            time.sleep(60)
        else:
            say({"id": 2, "result": json.loads((here / "antwort").read_text())})
"""


@private_only("scripts/imac-worker/imac-worker-agent.py")
class AgentQuotaCase(SimpleTestCase):
    def setUp(self):
        self.agent = _load()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        (self.root / "codex.py").write_text(FAKE_CODEX, encoding="utf-8")
        (self.root / "antwort").write_text(json.dumps(RESULT))
        (self.root / "auth.json").write_text("{}")
        self.mode("ok")
        self.enterContext(patch.dict(self.agent.CLI_BINARIES, codex=str(self.root / "codex.py")))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.root)))
        self.idle = self.enterContext(patch.object(self.agent, "read_idle_minutes", return_value=0))
        self.reset_idle = self.enterContext(patch.object(self.agent, "reset_idle_minutes"))
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.processes = []
        popen = subprocess.Popen

        def start(command, **options):
            options["env"] = {**os.environ, **options.get("env", {})}
            process = popen([sys.executable, *command], **options)
            self.processes.append(process)
            return process

        self.popen = self.enterContext(patch.object(self.agent.subprocess, "Popen", side_effect=start))
        if not LINUX:  # Prozessgruppen gibt es dort nicht
            self.enterContext(patch.object(
                self.agent, "_kill_job_processes", side_effect=lambda pid: self.processes[-1].kill(),
            ))
        self.quota = self.agent.CliQuota()
        self.quota.configure("10")

    def mode(self, name):
        (self.root / "modus").write_text(name)

    def protocol(self):
        path = self.root / "protokoll"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def starts(self):
        return self.popen.call_count

    def ask(self, times=1):
        with patch.object(self.agent.time, "time", return_value=float(NOW)):
            for _ in range(times):
                self.quota.after_codex_run()
                self.quota.tick()

    def assertAllEnded(self):
        self.assertTrue(self.processes)
        for process in self.processes:
            self.assertIsNotNone(process.poll())


class CodexQuotaTests(AgentQuotaCase):
    def test_reads_both_windows_and_nothing_else(self):
        with patch.object(self.agent.time, "time", return_value=float(NOW)):
            self.quota.tick()
        self.assertEqual(self.quota.snapshot(), [{"cli": "codex", "windows": WINDOWS}])
        call, first, second, third = self.protocol()
        self.assertEqual(call, ["app-server"])
        self.assertEqual((first["method"], set(first["params"]["clientInfo"])), ("initialize", {"name", "version"}))
        self.assertEqual((second, third), ({"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"}))
        self.assertAllEnded()

    def test_implausible_values_are_not_reported(self):
        def windows(**changes):
            result = {"rateLimits": {"primary": {**PRIMARY, **changes}}}
            return self.agent.codex_quota(result, NOW)

        self.assertEqual([w["status"] for w in windows()], ["ok"])  # ohne Meldung der CLI nie „erschöpft“
        for changes in (
            {"usedPercent": 101}, {"usedPercent": -1}, {"usedPercent": True}, {"usedPercent": "16"}, {"usedPercent": None},
            {"usedPercent": 16.5}, {"windowDurationMins": 0}, {"windowDurationMins": None}, {"windowDurationMins": True},
            {"windowDurationMins": 10**9}, {"resetsAt": None}, {"resetsAt": NOW}, {"resetsAt": NOW + 5 * 3600 + 3601},
            {"resetsAt": 1798630380000},
        ):
            with self.subTest(changes):
                self.assertEqual(windows(**changes), [])
        for result in (None, [], {}, {"rateLimits": None}, {"rateLimits": {"primary": [], "secondary": "x"}}):
            with self.subTest(result):
                self.assertEqual(self.agent.codex_quota(result, NOW), [])

    def test_interval_comes_from_the_backend_and_zero_disables(self):
        silent = self.agent.CliQuota()
        silent.tick()  # Ein Backend ohne Vorgabe löst keine Abfrage aus.
        for value in ("0", "-1", "abc", "", None, "99999", "1.5"):
            silent.configure(value)
            silent.after_codex_run()
            silent.tick()
        self.assertEqual(self.starts(), 0)
        clock = self.enterContext(patch.object(self.agent.time, "time", return_value=float(NOW)))
        self.quota.tick()
        clock.return_value += 599
        self.quota.tick()
        self.assertEqual(self.starts(), 1)
        clock.return_value += 1
        self.quota.tick()
        self.assertEqual(self.starts(), 2)
        self.quota.after_codex_run()
        self.quota.tick()
        self.quota.tick()
        self.assertEqual(self.starts(), 3)
        self.quota.configure("0")
        self.quota.after_codex_run()
        self.quota.tick()
        self.assertEqual(self.starts(), 3)

    def test_refusal_stays_quiet_until_a_new_login(self):
        self.mode("abgelehnt")
        self.ask(3)
        self.assertEqual(self.starts(), 1)
        self.assertEqual(self.quota.snapshot(), [{"cli": "codex", "windows": []}])
        self.assertEqual(self.log.getvalue().count("\n"), 1)
        self.mode("ok")
        (self.root / "auth.json").write_text("{ }")
        self.ask()
        self.assertEqual(self.quota.snapshot()[0]["windows"], WINDOWS)
        self.assertEqual(self.log.getvalue().count("\n"), 1)

    def test_new_login_clears_the_value_and_asks_at_once(self):
        with patch.object(self.agent.time, "time", return_value=float(NOW)):
            self.quota.tick()
            self.quota.tick()
            self.assertEqual(self.starts(), 1)
            (self.root / "auth.json").write_text("{ }")
            self.mode("netz")
            self.quota.tick()
            self.assertEqual((self.starts(), self.quota.snapshot()), (2, [{"cli": "codex", "windows": []}]))
            self.quota.tick()  # nach einem Fehler erst wieder im eingestellten Abstand
            self.assertEqual(self.starts(), 2)
            self.mode("ok")
            self.ask()
        self.assertEqual(self.quota.snapshot()[0]["windows"], WINDOWS)

    def test_login_changed_during_the_query_is_asked_again(self):
        def switch(refused):
            def read(_stopped):
                (self.root / "auth.json").write_text("{ }")
                if refused:
                    raise self.agent.CodexQuotaRefused
                return RESULT
            return read

        for refused in (True, False):
            with self.subTest(refused=refused), patch.object(self.agent.time, "time", return_value=float(NOW)):
                (self.root / "auth.json").write_text("{}")
                self.quota = self.agent.CliQuota()
                self.quota.configure("10")
                with patch.object(self.agent, "read_codex_quota", side_effect=switch(refused)):
                    self.quota.tick()
                with patch.object(self.agent, "read_codex_quota", return_value=RESULT) as read:
                    self.quota.tick()
                    self.quota.tick()
                read.assert_called_once()
                self.assertEqual(self.quota.snapshot()[0]["windows"], WINDOWS)

    def test_failed_start_is_temporary_until_the_third_in_a_row(self):
        self.ask()
        self.mode("unbekannt")
        self.ask(2)
        self.mode("ok")
        self.ask()  # Ein Erfolg setzt die Zählung zurück.
        self.mode("unbekannt")
        self.ask(5)
        self.assertEqual(self.starts(), 1 + 2 + 1 + 3)
        self.assertEqual(self.quota.snapshot()[0]["windows"], WINDOWS)
        self.assertEqual(self.log.getvalue().count("\n"), 1)
        (self.root / "auth.json").write_text("{ }")
        self.ask(5)  # Nach neuer Anmeldung zählt es von vorn.
        self.assertEqual(self.starts(), 7 + 3)

    def test_disabled_or_removed_codex_clears_the_value(self):
        self.ask()
        self.quota.configure("0")
        self.quota.tick()
        self.assertEqual(self.quota.snapshot(), [{"cli": "codex", "windows": []}])
        self.quota.configure("10")
        self.ask()
        self.assertEqual(self.quota.snapshot()[0]["windows"], WINDOWS)
        with patch.dict(self.agent.CLI_BINARIES, codex=str(self.root / "fehlt")):
            self.quota.tick()
        self.assertEqual(self.quota.snapshot(), [{"cli": "codex", "windows": []}])
        self.assertEqual(self.starts(), 2)

    def test_network_error_keeps_the_last_value_and_tries_again(self):
        with patch.object(self.agent.time, "time", return_value=float(NOW)):
            self.quota.tick()
        self.mode("netz")
        for _ in range(2):
            self.quota.after_codex_run()
            self.quota.tick()
        self.assertEqual(self.starts(), 3)
        self.assertEqual(self.quota.snapshot()[0]["windows"], WINDOWS)
        self.assertEqual(self.log.getvalue().count("\n"), 1)

    def test_without_cli_or_login_nothing_starts(self):
        (self.root / "auth.json").unlink()
        self.quota.tick()
        self.assertEqual(self.quota.snapshot(), [{"cli": "codex", "windows": []}])
        with patch.dict(self.agent.CLI_BINARIES, codex=str(self.root / "fehlt")):
            quota = self.agent.CliQuota()
            quota.configure("10")
            quota.tick()
        self.assertEqual(quota.snapshot(), [{"cli": "codex", "windows": []}])
        self.assertEqual((self.starts(), self.log.getvalue()), (0, ""))

    def test_hanging_cli_is_always_ended(self):
        self.enterContext(patch.object(self.agent, "QUOTA_TIMEOUT_SEC", 1.5))
        for mode in ("stumm", "haengt"):
            with self.subTest(mode):
                self.mode(mode)
                started = time.monotonic()
                self.quota.after_codex_run()
                self.quota.tick()
                self.assertLess(time.monotonic() - started, 12)
                self.assertAllEnded()
        self.assertEqual(self.quota.snapshot(), [])

    def test_no_query_while_falling_asleep(self):
        self.idle.return_value = self.agent.IDLE_THRESHOLD_MINUTES - 1
        self.quota.tick()
        self.idle.return_value = 0  # Der Watchdog setzt den Zähler unmittelbar vor dem Einschlafen zurück.
        self.quota.tick()
        self.assertEqual(self.starts(), 0)
        self.quota.pause_for_sleep()
        self.quota.tick()
        self.assertEqual(self.starts(), 0)

    def test_sleep_request_ends_a_running_query(self):
        self.mode("stumm")
        timer = threading.Timer(0.5, self.quota.pause_for_sleep)
        self.addCleanup(timer.cancel)
        timer.start()
        started = time.monotonic()
        self.quota.tick()
        self.assertLess(time.monotonic() - started, 8)
        self.assertAllEnded()

    def test_query_does_not_keep_the_machine_awake(self):
        self.quota.tick()
        self.reset_idle.assert_not_called()
        command = f"/home/runner/.local/bin/codex {' '.join(self.popen.call_args.args[0][1:])}"
        watchdog = (ROOT / "scripts/imac-worker/auto-suspend-watchdog.sh").read_text(encoding="utf-8")
        patterns = re.findall(r"""pgrep -a?f (?:"([^"]+)"|'([^']+)')""", watchdog)
        self.assertEqual(len(patterns), 2)
        for pattern in patterns:
            self.assertIsNone(re.search("".join(pattern), command))
        self.assertFalse(self.agent._active_job_ids())

    def test_neither_account_nor_mail_is_logged_or_reported(self):
        for mode in ("ok", "abgelehnt", "netz", "unbekannt"):
            self.mode(mode)
            quota = self.agent.CliQuota()
            quota.configure("10")
            quota.tick()
            text = self.log.getvalue() + json.dumps(quota.snapshot())
            for secret in (ACCOUNT, EMAIL, "planType", "plus", "credits", "balance"):
                self.assertNotIn(secret, text)


class AgentQuotaReportTests(AgentQuotaCase):
    def finish(self, parser, stdout, job_id="test-job", **state):
        jobs = self.root / "jobs"
        self.enterContext(patch.object(self.agent, "JOBS_DIR", jobs))
        self.enterContext(patch.object(self.agent, "cleanup_headless_session"))
        self.enterContext(patch.object(self.agent, "CLI_QUOTA", self.quota))
        directory = self.agent._job_dir(job_id)
        directory.mkdir(parents=True)
        (directory / "out").write_text(stdout, encoding="utf-8")
        os.utime(directory / "out", (NOW, NOW))
        self.agent._write_job(job_id, {
            "job_id": job_id, "state": "RUNNING", "parser": parser,
            "started_at": time.time(), "timeout_sec": 60, **state,
        })
        self.agent._finish_job(job_id, "OK", 0)
        return self.agent.job_view(job_id)

    def test_claude_runs_match_the_rust_worker(self):
        fixture = json.loads((ROOT / "worker/tests/claude_quota.json").read_text(encoding="utf-8"))
        self.assertEqual(fixture["reported_at"], NOW)
        for index, case in enumerate(fixture["cases"]):
            with self.subTest(case["name"]):
                self.quota = self.agent.CliQuota()
                view = self.finish("claude_json", "\n".join(map(json.dumps, case["events"])), f"test-job-{index}")
                self.assertEqual(self.quota.snapshot(), case["quota"])
                self.assertEqual(view["state"], "DONE")
        self.assertEqual(self.starts(), 0)

    def test_claude_quota_ends_with_its_account(self):
        def login(**answer):
            result = Mock(stdout=json.dumps(answer) if answer else "Zeitlimit", stderr="")
            with patch.object(self.agent, "CLI_QUOTA", self.quota), \
                    patch.object(self.agent.subprocess, "run", return_value=result):
                self.agent.check_claude_auth()
            return self.quota.snapshot()[0]["windows"]

        first = {"loggedIn": True, "authMethod": "claude.ai", "email": EMAIL}
        for change in ({"loggedIn": True, "authMethod": "api_key"}, {"loggedIn": False, "authMethod": "none"},
                       {**first, "email": "other@example.org"}):
            with self.subTest(change):
                self.quota.report("claude", WINDOWS)
                login(**first)
                self.quota.report("claude", WINDOWS)
                self.assertEqual((login(**first), login()), (WINDOWS, WINDOWS))
                self.assertEqual(login(**change), [])
                self.assertEqual(login(**first), [])  # Der alte Stand kommt nicht zurück.
        self.assertNotIn(EMAIL, self.log.getvalue() + repr(vars(self.quota)))

    def test_run_of_the_previous_account_is_ignored(self):
        event = {"type": "rate_limit_event",
                 "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour", "resetsAt": NOW + 3600}}
        with patch.object(self.agent.time, "time", return_value=float(NOW)):
            self.quota = self.agent.CliQuota()  # Neustart: Das Konto älterer Läufe ist unbekannt.
        self.finish("claude_json", json.dumps(event), "test-job-neustart", started_at=NOW - 1)
        self.assertEqual(self.quota.snapshot(), [])
        with patch.object(self.agent.time, "time", return_value=float(NOW)):
            self.quota.note_claude_login({"loggedIn": True, "authMethod": "claude.ai", "email": EMAIL})
            self.quota.note_claude_login({"loggedIn": True, "authMethod": "claude.ai", "email": "other@example.org"})
        self.finish("claude_json", json.dumps(event), "test-job-alt", started_at=NOW - 1)
        self.assertEqual(self.quota.snapshot(), [{"cli": "claude", "windows": []}])
        self.finish("claude_json", json.dumps(event), "test-job-neu", started_at=NOW + 1)
        self.assertEqual(len(self.quota.snapshot()[0]["windows"]), 1)

    def test_older_run_does_not_replace_a_newer_report(self):
        def note(status, at):
            info = {"status": status, "rateLimitType": "five_hour", "resetsAt": NOW + 3600}
            self.quota.note_claude([json.dumps({"type": "rate_limit_event", "rate_limit_info": info})], at)

        note("allowed", NOW + 60)
        note("rejected", NOW)
        self.assertEqual(self.quota.snapshot()[0]["windows"][0]["status"], "ok")

    def test_codex_run_only_requests_a_query(self):
        self.finish("codex", '{"type":"turn.completed"}')
        self.assertEqual(self.starts(), 0)
        self.quota.tick()
        self.quota.after_codex_run()
        self.quota.tick()
        self.assertEqual(self.starts(), 2)

    def test_status_uses_the_cache_and_needs_the_token(self):
        self.quota.report("codex", WINDOWS)
        handler = Mock(path="/status", headers={"Authorization": "Bearer test", "X-KIKokon-Codex-Quota-Interval": "7"})
        with patch.object(self.agent, "CLI_QUOTA", self.quota), \
                patch.object(self.agent, "load_worker_token", return_value="test"):
            self.agent.WorkerHandler.do_GET(handler)
            self.assertEqual(handler._send_json.call_args.args[1]["quota"], [{"cli": "codex", "windows": WINDOWS}])
            self.assertEqual(self.quota.interval, 7)
            handler.headers = {"X-KIKokon-Codex-Quota-Interval": "0"}
            self.agent.WorkerHandler.do_GET(handler)
        self.assertNotIn("quota", handler._send_json.call_args.args[1])
        self.assertEqual((self.quota.interval, self.starts()), (7, 0))
