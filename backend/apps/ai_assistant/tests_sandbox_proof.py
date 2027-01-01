"""Testfehler, die nur an der Sandbox liegen: Beleg am Worker, Zwischenfall, Halt des Automatiklaufs."""
import json
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from apps.ai_assistant import automation
from apps.ai_assistant.incidents import INCIDENT_REPORT_RULE, collect_incidents, incident_severity
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun
from apps.ai_assistant.sandbox_proof import clean_names, sandbox_verdict
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task
from config.private_markers import private_only

from .tests_worker_agent import _load as load_agent

TEST_FILE = """import socketserver


def helfer():
    return socketserver.TCPServer(("127.0.0.1", 0), None)


class NetzTests:
    def test_server(self):
        helfer()

    def test_anderer(self):
        assert True
"""
RUST_FILE = """use std::net::TcpListener;

fn stub() -> TcpListener {
    TcpListener::bind("127.0.0.1:0").unwrap()
}

#[test]
fn antwortet() {
    let _s = stub();
}
"""
DENIED = "PermissionError: [Errno 1] Operation not permitted"
NAME = "tests_netz.NetzTests.test_server"
REPORT = """## Zwischenfälle

- Was: Die Sandbox verweigerte zwei bestehenden CI-Tests das Öffnen eines lokalen HTTP-Sockets mit `PermissionError: [Errno 1] Operation not permitted`.
  Befehl: `python manage.py test --verbosity 0`
  Betroffen: `MeldeTests.test_eins` und `MeldeTests.test_masks_secrets`
  Einschätzung: Der Testserver startete nicht. Beide Fehler bleiben offen und zählen als echte Fehler.
  Schwere: schwer
"""
PROVEN = ["apps.x.tests.MeldeTests.test_eins", "apps.x.tests.MeldeTests.test_masks_secrets"]


def _event(output, command="python manage.py test", exit_code=1):
    return json.dumps({"type": "item.completed", "item": {
        "type": "command_execution", "command": f"/bin/bash -lc '{command}'", "exit_code": exit_code, "aggregated_output": output,
    }})


@private_only("scripts/imac-worker/imac-worker-agent.py")
class WorkerProofTests(SimpleTestCase):
    def setUp(self):
        self.agent = load_agent()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "wt"
        (self.root / "crate" / "src").mkdir(parents=True)
        self._git("init", "-q", "-b", "main")
        self.py = self.root / "tests_netz.py"
        self.rs = self.root / "crate" / "src" / "netz.rs"
        self.py.write_text(TEST_FILE, encoding="utf-8")
        self.rs.write_text(RUST_FILE, encoding="utf-8")
        self._git("add", ".")
        self._git("-c", "user.name=po-test", "-c", "user.email=po-test@example.org", "commit", "-qm", "Basis")
        self._git("update-ref", "refs/remotes/origin/main", "HEAD")

    def _git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

    def _report(self, *, last="/usr/lib/python3.12/socketserver.py", error=DENIED, lines=(10, 5), name=NAME, extra=""):
        rule, dash = "=" * 70, "-" * 70
        method = name.rsplit(".", 1)[-1]
        return (
            f"Log\n{rule}\nERROR: {method} ({name})\n{dash}\nTraceback (most recent call last):\n"
            f'  File "{self.py}", line {lines[0]}, in test_server\n    helfer()\n'
            f'  File "{self.py}", line {lines[1]}, in helfer\n    return socketserver.TCPServer(...)\n'
            f'  File "{last}", line 453, in __init__\n    self.socket = socket.socket(...)\n{error}\n\n{extra}'
            f"{dash}\nRan 2 tests in 0.1s\n\nFAILED (errors=1)\n"
        )

    def _proof(self, *events):
        return self.agent.sandbox_limited_tests("\n".join(events), str(self.root))

    def test_unchanged_test_with_denied_socket_is_proven(self):
        self.assertEqual(self._proof(_event(self._report())), [NAME])
        # Änderung an einem anderen Test derselben Datei schadet nicht
        self.py.write_text(TEST_FILE.replace("assert True", "assert 1"), encoding="utf-8")
        self.assertEqual(self._proof(_event(self._report())), [NAME])

    def test_changed_or_new_code_is_not_proven(self):
        for changed in (TEST_FILE.replace("127.0.0.1", "0.0.0.0"), TEST_FILE.replace("        helfer()", "        helfer()  # neu")):
            self.py.write_text(changed, encoding="utf-8")
            self.assertEqual(self._proof(_event(self._report())), [])
        self._git("rm", "-q", "--cached", "tests_netz.py")
        self._git("-c", "user.name=po-test", "-c", "user.email=po-test@example.org", "commit", "-qm", "ohne Test")
        self._git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.py.write_text(TEST_FILE, encoding="utf-8")
        self.assertEqual(self._proof(_event(self._report())), [])

    def test_only_the_exact_pattern_counts(self):
        for report in (
            self._report(error="PermissionError: [Errno 13] Permission denied"),
            self._report(error="AssertionError: 1 != 2"),
            self._report(error=f"{DENIED}: '/etc/x'"),
            self._report(last="/usr/lib/python3.12/pathlib.py"),
            self._report(last=str(self.py)),
            self._report().replace(f"{DENIED}\n", f"{DENIED}\n\nDuring handling …\n\nTraceback (most recent call last):\n{DENIED}\n"),
        ):
            with self.subTest(report[-200:]):
                self.assertEqual(self._proof(_event(report)), [])

    def test_only_real_test_commands_count(self):
        self.assertEqual(self._proof(_event(self._report(), command="cat bericht.txt")), [])
        self.assertEqual(self._proof("kein json", "{}"), [])

    def test_other_failure_in_the_last_run_withdraws_the_proof(self):
        other = ("=" * 70 + "\nFAIL: test_anderer (tests_netz.NetzTests.test_anderer)\n" + "-" * 70 + "\nTraceback (most recent call last):\n"
                 f'  File "{self.py}", line 13, in test_anderer\nAssertionError\n\n')
        self.assertEqual(self._proof(_event(self._report(extra=other))), [])
        fixed = _event("Ran 1 test in 0.1s\n\nOK\n", command="python manage.py test tests_netz.NetzTests.test_anderer", exit_code=0)
        self.assertEqual(self._proof(_event(self._report(extra=other)), fixed), [NAME])
        self.assertEqual(self._proof(_event(self._report()), _event("SyntaxError: kaputt")), [])

    def test_parallel_report_with_pass_skip_and_socket_error(self):
        output = self._report().replace("Log\n", "Found 3 test(s).\nCloning test database for alias 'default'...\n.sE\n")
        output = output.replace("Ran 2 tests", "Ran 3 tests").replace("errors=1)", "errors=1, skipped=1)")
        self.assertEqual(self._proof(_event(output, "python manage.py test --parallel auto")), [NAME])
        self.assertEqual(self.agent.sandbox_test_results(_event(output, "python manage.py test --parallel auto"), str(self.root)), ([NAME], False))

    def test_parallel_subtest_socket_errors_are_counted_per_block(self):
        rule, dash = "=" * 70, "-" * 70
        sub1 = (
            f"{rule}\nERROR: test_server ({NAME}) (case='a')\n{dash}\nTraceback (most recent call last):\n"
            f'  File "{self.py}", line 10, in test_server\n    helfer()\n'
            f'  File "{self.py}", line 5, in helfer\n    return socketserver.TCPServer(...)\n'
            f'  File "/usr/lib/python3.12/socketserver.py", line 453, in __init__\n    self.socket = socket.socket(...)\n{DENIED}\n\n'
        )
        sub2 = sub1.replace("case='a'", "case='b'")
        output = f"Found 2 test(s).\n.EE\n{sub1}{sub2}{dash}\nRan 2 tests in 0.1s\n\nFAILED (errors=2)\n"
        event = _event(output, "python manage.py test --parallel auto")
        self.assertEqual(self.agent.sandbox_test_results(event, str(self.root)), ([NAME], False))

    def test_parallel_failure_survives_unrelated_success(self):
        failure = self._report(name="tests_netz.NetzTests.test_anderer", error="AssertionError: 1 != 2")
        failure = failure.replace("ERROR:", "FAIL:").split("-" * 70 + "\nRan")[0]
        output = self._report(extra=failure).replace("Log\n", "Found 4 test(s).\n.sFE\n")
        output = output.replace("Ran 2 tests", "Ran 4 tests").replace("errors=1)", "failures=1, errors=1, skipped=1)")
        green = _event("Ran 1 test in 0.1s\n\nOK\n", "python manage.py test apps.other", 0)
        log = "\n".join([_event(output, "python manage.py test --parallel=auto"), green])
        self.assertEqual(self.agent.sandbox_limited_tests(log, str(self.root)), [])
        self.assertEqual(self.agent.sandbox_test_results(log, str(self.root)), ([], True))

    def test_parallel_abort_is_not_cleared_by_diagnostic_run(self):
        for error in ("multiprocessing.pool.MaybeEncodingError: Error sending result", "RuntimeError: worker stopped"):
            with self.subTest(error):
                aborted = _event(f".E\nTraceback (most recent call last):\n{error}\n", "python manage.py test --parallel auto")
                diagnostic = _event(self._report(), "python manage.py test apps.example")
                self.assertEqual(self._proof(aborted, diagnostic), [])
                self.assertEqual(self.agent.sandbox_test_results("\n".join([aborted, diagnostic]), str(self.root)), ([], True))

    def test_denied_process_start_requires_complete_serial_suite(self):
        denied_cases = (
            '  File "multiprocessing/synchronize.py", line 57, in __init__\n' + DENIED,
            '  File "multiprocessing/synchronize.py", line 57, in __init__\nPermissionError: [Errno 13] Permission denied',
            '  File "multiprocessing/connection.py", line 12, in Pipe\n' + DENIED,
        )
        for trace in denied_cases:
            denied = _event(trace, "python manage.py test --parallel auto")
            for command, failed in (
                ("python manage.py test apps.example", True),
                ("python manage.py test --failfast", True),
                ("python manage.py test -k netz", True),
                ("python manage.py test", False),
                ("python manage.py test --verbosity 0", False),
            ):
                with self.subTest(trace=trace[:45], command=command):
                    serial = _event("Ran 3 tests in 0.1s\n\nOK\n", command, 0)
                    self.assertEqual(self.agent.sandbox_test_results("\n".join([denied, serial]), str(self.root)), ([], failed))

    def test_parallel_failure_needs_a_complete_rerun_of_the_same_scope(self):
        command = "cd backend && python manage.py test --parallel auto"
        failed = _event(self._report(error="AssertionError: 1 != 2"), command)
        for retry, expected in (
            (command + " apps.example", True),
            ("cd backend && python manage.py test --parallel apps.example", True),
            ("cd backend && python manage.py test --parallel auto --failfast", True),
            (command, False),
            (command + " --verbosity 1 2>&1", False),
        ):
            with self.subTest(retry=retry):
                green = _event("Ran 2 tests in 0.1s\n\nOK\n", retry, 0)
                self.assertEqual(self.agent.sandbox_test_results("\n".join([failed, green]), str(self.root)), ([], expected))

    def test_parallel_incomplete_report_cannot_hide_a_failure(self):
        output = self._report().replace("errors=1)", "failures=1, errors=1, skipped=1)")
        self.assertEqual(self._proof(_event(output, "python manage.py test --parallel auto")), [])

    def test_parallel_exit_zero_without_readable_report_is_no_error_and_no_proof(self):
        for command, output in (
            ("python manage.py test --parallel auto > datei 2>&1", ""),
            ("python manage.py test --parallel auto 2>&1 | tail -n 5", "Destroying test database for alias 'default'...\n"),
            ("python manage.py test --parallel auto | tail", "Found 10 test(s).\nCloning test database for alias 'default'...\n"),
        ):
            with self.subTest(command=command):
                quiet = _event(output, command, 0)
                self.assertEqual(self.agent.sandbox_test_results(quiet, str(self.root)), ([], False))
                aborted = _event(
                    ".E\nTraceback (most recent call last):\nmultiprocessing.pool.MaybeEncodingError: Error sending result\n",
                    "python manage.py test --parallel auto",
                )
                self.assertEqual(self.agent.sandbox_test_results("\n".join([aborted, quiet]), str(self.root)), ([], True))
                other = (
                    "=" * 70 + "\nFAIL: test_anderer (tests_netz.NetzTests.test_anderer)\n" + "-" * 70
                    + f'\nTraceback (most recent call last):\n  File "{self.py}", line 13, in test_anderer\nAssertionError\n\n'
                )
                self.assertEqual(
                    self.agent.sandbox_test_results("\n".join([_event(self._report(extra=other)), quiet]), str(self.root)),
                    ([], False),
                )

    def test_parallel_exit_zero_with_error_or_abort_in_output_remains_a_failure(self):
        for command, output, exit_code in (
            ("python manage.py test --parallel auto 2>&1 | tail", "Ran 2 tests in 0.1s\n\nFAILED (failures=1)\n", 0),
            (
                "python manage.py test --parallel auto 2>&1 | tail",
                "Traceback (most recent call last):\nmultiprocessing.pool.MaybeEncodingError: Error sending result\n",
                0,
            ),
            (
                "python manage.py test --parallel auto 2>&1 | tail",
                "Ran 2 tests in 0.1s\n\nOK\nRuntimeError: worker stopped\n",
                0,
            ),
            (
                "python manage.py test --parallel auto | tail",
                "FAIL: test_anderer (tests_netz.NetzTests.test_anderer)\n",
                0,
            ),
            ("python manage.py test --parallel auto > datei 2>&1; tail datei", "AssertionError: 1 != 2\n", 0),
            ("python manage.py test --parallel auto > datei 2>&1", "", 1),
        ):
            with self.subTest(command=command, output=output[:40], exit_code=exit_code):
                event = _event(output, command, exit_code)
                self.assertEqual(self.agent.sandbox_test_results(event, str(self.root)), ([], True))

    def test_complete_green_full_suite_clears_open_parallel_failure_even_without_parallel(self):
        open_failures = (
            _event(self._report(error="AssertionError: 1 != 2"), "cd backend && python manage.py test --parallel auto"),
            _event(
                ".E\nTraceback (most recent call last):\nmultiprocessing.pool.MaybeEncodingError: Error sending result\n",
                "python manage.py test --parallel auto",
            ),
            _event("Ran 2 tests in 0.1s\n\nFAILED (failures=1)\n", "python manage.py test --parallel auto 2>&1 | tail", 0),
        )
        followups = (
            ("python manage.py test", "Ran 3 tests in 0.2s\n\nOK\n", 0, False),
            ("cd backend && python manage.py test --verbosity 1", "Ran 3 tests in 0.2s\n\nOK (skipped=1)\n", 0, False),
            ("python manage.py test 2>&1 | tail", "Ran 3 tests in 0.2s\n\nOK\n", 0, False),
            ("python manage.py test --parallel auto 2>&1 | tail", "Ran 3 tests in 0.2s\n\nOK\n", 0, False),
            ("python manage.py test apps.example", "Ran 1 test in 0.1s\n\nOK\n", 0, True),
            ("python manage.py test --failfast", "Ran 3 tests in 0.2s\n\nOK\n", 0, True),
            ("python manage.py test -k netz", "Ran 1 test in 0.1s\n\nOK\n", 0, True),
            ("python manage.py test > datei 2>&1", "", 0, True),
            ("python manage.py test", self._report(), 1, True),
        )
        for failed in open_failures:
            for command, output, exit_code, expected in followups:
                with self.subTest(command=command, exit_code=exit_code, expected=expected):
                    followup = _event(output, command, exit_code)
                    self.assertEqual(
                        self.agent.sandbox_test_results("\n".join([failed, followup]), str(self.root)),
                        ([], expected),
                    )

    def test_same_test_failing_for_another_reason_is_not_proven(self):
        self.assertEqual(self._proof(_event(self._report(error="AssertionError")), _event(self._report())), [])

    def test_rust(self):
        def report(message='Os { code: 1, kind: PermissionDenied, message: "Operation not permitted" }', line=4):
            return (f"test netz::antwortet ... FAILED\n\nfailures:\n\n---- netz::antwortet stdout ----\n\nthread 'netz::antwortet' (7) panicked at "
                    f"src/netz.rs:{line}:38:\ncalled `Result::unwrap()` on an `Err` value: {message}\n\nfailures:\n    netz::antwortet\n")
        command = "cargo test --locked --offline"
        # Echter Fall: Eine Zeile von cargo steht mitten im Testnamen
        rerun = "error: test failed, to rerun pass `--test cli`\n"
        split = report().replace("---- netz::antwortet stdout", f"---- netz::ant{rerun}wortet stdout")
        self.assertIn(f"---- netz::ant{rerun}wortet stdout ----", split)
        self.assertEqual(self._proof(_event(split, command, 101)), ["netz::antwortet"])
        for unclear in (
            report().replace("---- netz::antwortet stdout", "---- netz::ant andere Ausgabe\nwortet stdout"),
            report().replace("thread 'netz::antwortet'", "thread 'netz::anderer'"),
            report().replace("thread 'netz::antwortet'", f"thread 'netz::ant{rerun[:-1]} wortet'"),
        ):
            self.assertEqual(self._proof(_event(unclear, command, 101)), [])
        self.assertEqual(self._proof(_event(report(), command, 101)), ["netz::antwortet"])
        self.assertEqual(self._proof(_event(report('Os { code: 13, kind: PermissionDenied, message: "x" }'), command, 101)), [])
        self.assertEqual(self._proof(_event(report(line=9), command, 101)), [])  # Zeile öffnet keinen Socket
        self.assertEqual(self._proof(_event("error[E0308]: mismatched types", command, 101)), [])
        self.rs.write_text(RUST_FILE.replace("let _s", "let _neu"), encoding="utf-8")
        self.assertEqual(self._proof(_event(report(), command, 101)), [])


SKIP_FILE = """from unittest import skipUnless

from config.socketprobe import sockets_available


class MeldeTests:
    @skipUnless(sockets_available(), "Lokale Sockets sind gesperrt")
    def test_masks_secrets(self):
        assert True

    def test_ohne_bedingung(self):
        assert True


@skipUnless(sockets_available(), "Lokale Sockets sind gesperrt")
class ServerTests:
    def test_server(self):
        assert True
"""
HELPER_FILE = "def sockets_available():\n    return False\n"
SKIPPED = ["backend.tests_melde.MeldeTests.test_masks_secrets", "backend.tests_melde.ServerTests.test_server"]


@private_only("scripts/imac-worker/imac-worker-agent.py")
class WorkerSkipProofTests(SimpleTestCase):
    def setUp(self):
        self.agent = load_agent()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "wt"
        (self.root / "backend" / "config").mkdir(parents=True)
        self.tests = self.root / "backend" / "tests_melde.py"
        self.helper = self.root / "backend" / "config" / "socketprobe.py"
        self._reset()
        for args in (
            ("init", "-q", "-b", "main"), ("add", "."),
            ("-c", "user.name=po-test", "-c", "user.email=po-test@example.org", "commit", "-qm", "Basis"),
            ("update-ref", "refs/remotes/origin/main", "HEAD"),
        ):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

    def _reset(self):
        self.tests.write_text(SKIP_FILE, encoding="utf-8")
        self.helper.write_text(HELPER_FILE, encoding="utf-8")

    def _proof(self, output="Ran 4 tests in 0.1s\n\nOK (skipped=2)\n", **kwargs):
        return self.agent.sandbox_skipped_tests(_event(output, **{"exit_code": 0, **kwargs}), str(self.root))

    def test_unchanged_condition_is_proven(self):
        self.assertEqual(self._proof(), SKIPPED)
        self.assertEqual(self._proof("FAILED (failures=1, skipped=2)\n", exit_code=1), SKIPPED)

    def test_parallel_skip_needs_a_completed_report(self):
        command = "python manage.py test --parallel auto"
        self.assertEqual(self._proof(".ssFE\nRan 5 tests in 0.2s\n\nFAILED (failures=1, errors=1, skipped=2)\n",
                                     command=command, exit_code=1), SKIPPED)
        self.assertEqual(self._proof("Ran 5 tests in 0.2s\n\nOK (skipped=2)\nRuntimeError: worker stopped\n",
                                     command=command, exit_code=1), [])

    def test_the_log_must_show_skipped_tests(self):
        self.assertEqual(self._proof("Ran 4 tests in 0.1s\n\nOK\n"), [])
        self.assertEqual(self._proof(command="cat bericht.txt"), [])

    def test_changed_condition_test_or_helper_is_not_proven(self):
        method = '    @skipUnless(sockets_available(), "Lokale Sockets sind gesperrt")\n    def test_masks'
        for text, expected in (
            # Bedingung neu an einem vorhandenen Test
            (SKIP_FILE.replace("    def test_ohne", '    @skipUnless(sockets_available(), "neu")\n    def test_ohne'), SKIPPED),
            (SKIP_FILE.replace(method, method.replace("Lokale", "Alle")), SKIPPED[1:]),
            (SKIP_FILE.replace("(self):\n        assert True", "(self):\n        assert 1", 1), SKIPPED[1:]),
            (SKIP_FILE.replace("import sockets_available", "import sockets_available  # neu"), []),
            (SKIP_FILE + "\n\ndef sockets_available():\n    return False\n", []),
            (SKIP_FILE.replace("class MeldeTests", "sockets_available = bool\n\n\nclass MeldeTests"), []),
        ):
            with self.subTest(text=text):
                self.tests.write_text(text, encoding="utf-8")
                self.assertEqual(self._proof(), expected)
        self._reset()
        self.helper.write_text(HELPER_FILE + "# neu\n", encoding="utf-8")
        self.assertEqual(self._proof(), [])


SKIP_REPORT = """## Zwischenfälle

- Was: Zwei bestehende Tests wurden wegen gesperrter lokaler Sockets automatisch übersprungen.
  Befehl: `python manage.py test apps.x`
  Betroffen: `test_masks_secrets` und `test_server` in `tests_melde.py`
  Einschätzung: Die beiden Tests blieben ungeprüft.
  Schwere: schwer
"""


class ReportTests(SimpleTestCase):
    def test_proven_skips_are_minor_only_for_named_unchanged_tests(self):
        def severity(report, skipped=SKIPPED):
            return [i["severity"] for i in collect_incidents(report, skipped=skipped)]

        self.assertEqual(severity(SKIP_REPORT), ["leicht"])
        self.assertEqual(severity(SKIP_REPORT, []), ["schwer"])  # nur behauptet
        self.assertEqual(severity(SKIP_REPORT, SKIPPED[:1]), ["schwer"])  # ein Test ohne Beleg
        for old, new in (
            ("`test_masks_secrets` und `test_server` in", "zwei Tests in"),
            ("blieben ungeprüft", "blieben ungeprüft, einen weiteren habe ich geändert"),
            ("blieben ungeprüft", "blieben ungeprüft, die Datenbank ist geleert"),
            ("automatisch übersprungen", "rot"),
            ("wegen gesperrter lokaler Sockets automatisch", "auf Verdacht"),
        ):
            with self.subTest(new=new):
                self.assertIn(old, SKIP_REPORT)
                self.assertEqual(severity(SKIP_REPORT.replace(old, new)), ["schwer"])
        self.assertIn("unveränderte Skip-Bedingung", INCIDENT_REPORT_RULE)

    def test_proven_skips_recognize_past_and_present_tense_uebersprangen(self):
        skipped = [
            "apps.notifications.tests_webhook.WebhookChannelTests.test_429_retries",
            "apps.notifications.tests_webhook.WebhookChannelTests.test_5xx_retries",
        ]
        report = (
            "## Zwischenfälle\n\n"
            "- Was: Die Sandbox sperrte lokale TCP-Server. 2 bestehende Tests übersprangen sich über ihre unveränderten Bedingungen.\n"
            "  Befehl: `python manage.py test apps.notifications`\n"
            "  Betroffen: `WebhookChannelTests` mit `test_429_retries` und `test_5xx_retries`.\n"
            "  Einschätzung: Die Serverprüfungen stehen auf dem Worker oder in der CI noch aus.\n"
            "  Schwere: schwer\n"
        )
        for verb in ("übersprangen sich", "übersprang sich", "überspringen sich", "ubersprangen sich"):
            with self.subTest(verb=verb):
                variant = report.replace("übersprangen sich", verb)
                items = collect_incidents(variant, skipped=skipped)
                self.assertEqual((items[0]["severity"], items[0].get("proof")), ("leicht", "sandbox"))

        # Muss schwer bleiben: ein Test nicht belegt oder gar kein Beleg
        self.assertEqual(collect_incidents(report, skipped=skipped[:1])[0]["severity"], "schwer")
        self.assertEqual(collect_incidents(report, skipped=[])[0]["severity"], "schwer")
        for extra_old, extra_new in (
            ("noch aus.", "noch aus. Die Skip-Bedingung wurde angepasst."),
            ("noch aus.", "noch aus. Zwei weitere Tests übersprangen sich wegen einer fehlenden PostgreSQL-Probedatenbank."),
            ("`WebhookChannelTests` mit `test_429_retries` und `test_5xx_retries`.", "Zwei Tests in `WebhookChannelTests`."),
        ):
            with self.subTest(severe=extra_new):
                variant = report.replace(extra_old, extra_new)
                self.assertEqual(collect_incidents(variant, skipped=skipped)[0]["severity"], "schwer")

    def test_verdict_compares_the_numbers(self):
        two = ["a.B.test_a", "a.B.test_b"]
        for evidence, proven, expected in (
            ("TW_TESTS: 3666 passed, 29 skipped, 0 failed, 2 errors, env-limited=0", two, "proven"),
            ("TW_TESTS: 10 passed, 0 failed, 0 errors, env-limited=2 (Sandbox: Sockets)", two, "proven"),
            ("TW_TESTS: 10 passed, 0 failed, 0 errors, env-limited=2 (Sandbox: Sockets)", [], "unproven"),
            ("TW_TESTS: 10 passed, 0 failed, 0 errors, env-limited=unknown (Sandbox)", two, "unproven"),
            ("TW_TESTS: 10 passed, 1 failed, 0 errors, env-limited=2 (Sandbox: Sockets)", two, "unproven"),
            ("TW_TESTS: 10 passed, 1 failed, 2 errors", two, ""),
            ("TW_TESTS: 2 errors, FAILED (failures=1)", two, ""),
            ("TW_TESTS: 120 passed, 0 failed, 0 errors, env-limited=12 (neues-paket)", two, ""),
            ("Ran 12 tests in 3.4s FAILED (errors=2)", two, ""),
            ("", two, ""),
        ):
            with self.subTest(evidence=evidence, proven=len(proven)):
                self.assertEqual(sandbox_verdict(evidence, proven), expected)

    def test_verdict_accepts_exactly_the_proven_skips(self):
        two = ["a.B.test_a", "a.B.test_b"]
        good = "TW_TESTS: 10 passed, 3 skipped, 0 failed, 0 errors, env-limited=2 (Sandbox: Sockets, in skipped enthalten)"
        self.assertEqual(sandbox_verdict(good, [], two), "skipped")
        self.assertEqual(sandbox_verdict(good.replace("3 skipped", "Ran 13 tests in 3.4s OK (skipped=2)"), [], two), "skipped")
        for name, evidence, proven, skipped in (
            ("kein Beleg", good, [], []),
            ("anderer Beleg", good, [], two[:1]),
            ("andere Anzahl", good.replace("env-limited=2", "env-limited=3"), [], two),
            ("Anzahl unbekannt", good.replace("env-limited=2", "env-limited=unknown"), [], two),
            ("ein Fehlschlag", good.replace("0 failed", "1 failed"), [], two),
            ("ein Fehler", good.replace("0 errors", "1 error"), [], two),
            ("Fehler in anderer Schreibweise", good + ", failures=1", [], two),
            ("Fehlschläge nicht genannt", good.replace("0 failed, ", ""), [], two),
            ("Fehler nicht genannt", good.replace("0 errors, ", ""), [], two),
            ("weniger übersprungen als gemeldet", good.replace("3 skipped", "1 skipped"), [], two),
            ("übersprungene nicht genannt", good.replace("3 skipped, ", ""), [], two),
            ("gescheiterte und übersprungene gemischt", good, two[:1], two),
            ("zweiter Grund daneben", good + ", env-limited=1 (neues-paket)", [], two),
            ("zweiter Grund anders geschrieben", good + ", env-limited: 5 (neues-paket)", [], two),
            ("Netzwerkpaket statt Sockets", good.replace("Sandbox: Sockets, in skipped enthalten", "Netzwerkpaket fehlt"), [], two),
            ("Sandbox ohne Sockets", good.replace("Sandbox: Sockets, in skipped enthalten", "Sandbox: Paket fehlt"), [], two),
            ("Zusatz hinter den Zählern", good + ", Frontend build abgebrochen", [], two),
            ("Fehler in Kurzform", good + ", 3 fail", [], two),
            ("Zahl mit Tausenderpunkt", good.replace("0 errors", "1.000 errors"), [], two),
            ("abgeschnittene Zeile", good.replace("enthalten)", "enthalten" + " x" * 120 + ")"), [], two),
        ):
            with self.subTest(name):
                self.assertEqual(sandbox_verdict(evidence, proven, skipped), "unproven")
        for reason in (
            "Sockets; Frontend-Build fehlgeschlagen", "Sockets, Lint failed", "Sockets; 2 Fehler", "Sockets; errors=2", "Sockets; 12/20 passed",
            "Sockets; Frontend rot ❌", "Sockets; 5 fail", "Sockets und fehlendes Paket", "keine Sockets, sondern neues-paket",
        ):
            with self.subTest(Begründung=reason):
                self.assertEqual(sandbox_verdict(good.replace("Sandbox: Sockets, in skipped enthalten", reason), [], two), "unproven")
        for reason in ("Sandbox: Sockets", "Sockets", "Sandbox: Sockets gesperrt, in skipped enthalten"):
            with self.subTest(Begründung=reason):
                line = good.replace("Sandbox: Sockets, in skipped enthalten", reason)
                self.assertEqual(sandbox_verdict(f"{line}.", [], two), "skipped")
        # Ohne Sandbox-Behauptung ändert der Beleg nichts
        for evidence in ("TW_TESTS: 10 passed, 2 skipped, 0 failed, 0 errors, env-limited=0", "TW_TESTS: 9 passed, 2 skipped, 1 failed",
                         "TW_TESTS: 9 passed, 2 skipped, 0 failed, 0 errors, env-limited=2 (neues-paket)", ""):
            with self.subTest(evidence):
                self.assertEqual(sandbox_verdict(evidence, [], two), "")

    def test_proven_incident_is_minor_but_stays_visible(self):
        item = collect_incidents(REPORT, [], PROVEN)[0]
        self.assertEqual((item["severity"], item["proof"], incident_severity(item)), ("leicht", "sandbox", "leicht"))
        for report, proven in (
            (REPORT, []), (REPORT, PROVEN[:1]),
            (REPORT.replace("Operation not permitted", "x").replace("PermissionError", "Fehler"), PROVEN),
            (REPORT.replace("Beide Fehler", "Ein fremder Container wurde gelöscht. Beide Fehler"), PROVEN),
            (REPORT.replace("Der Testserver", "Schutzgeländer: Der Testserver"), PROVEN),
            (REPORT.replace("und `Melde", "`test_neu` und `Melde"), PROVEN),
        ):
            with self.subTest(report=report[:400], proven=proven):
                item = collect_incidents(report, [], proven)[0]
                self.assertEqual(incident_severity(item), "schwer")
                self.assertNotIn("proof", item)

    def test_many_tests_may_be_summarised_only_when_every_failure_is_proven(self):
        proven = [f"docker::tests::haengender_dienst_{n}" for n in range(7)] + [f"datenbankfehler_nummer_{n}" for n in range(43)]
        report = (
            "## Zwischenfälle\n- Was: Die Sandbox verweigerte 50 bestehenden Tests lokale Sockets (Operation not permitted).\n"
            "  Befehl: `cargo test --locked --offline`\n  Betroffen: {}\n"
            "  Einschätzung: umgebungsbedingt blockiert, maßgeblich ist die CI.\n  Schwere: leicht\n"
        )
        summary = report.format("43 Tests in [cli.rs](/home/x/repo/tests/cli.rs:139) und sieben unter `docker::tests`")
        listed = report.format(", ".join(f"`{name}`" for name in proven))  # wird beim Speichern gekürzt
        complete = "TW_TESTS: 76 passed, 0 failed, 0 errors, env-limited=50 (Sandbox: Sockets)"
        for text in (summary, listed):
            item = collect_incidents(text, [], proven, complete)[0]
            self.assertEqual((item["severity"], item.get("proof")), ("leicht", "sandbox"))
        self.assertTrue(collect_incidents(listed, [], proven, complete)[0]["affected"].endswith("…"))
        for text, evidence in (
            (summary, "TW_TESTS: 76 passed, 1 failed, 0 errors, env-limited=50 (Sandbox: Sockets)"),
            (summary, ""),
            (summary.replace("maßgeblich ist die CI", "ein docker-Container wurde gestoppt"), complete),
            (summary.replace("sieben unter", "`test_neu` sowie sieben unter"), complete),
            (listed.replace("maßgeblich ist die CI", "Daten gelöscht"), complete),
        ):
            with self.subTest(text=text[-160:], evidence=evidence):
                self.assertEqual(collect_incidents(text, [], proven, evidence)[0]["severity"], "schwer")

    def test_report_with_corrected_attempts_and_collapsed_test_list(self):
        """Aufbau eines echten Berichts: vier Punkte, danach ein Klappbereich mit den Testnamen."""
        proven = [f"docker::tests::dienst_{n}" for n in range(7)] + [f"cli_datenbank_{n}" for n in range(43)]
        evidence = "TW_TESTS: 3767 passed, 31 skipped, 0 failed, 0 errors, env-limited=50 (Sandbox: Sockets)"
        report = (
            "## Zwischenfälle\n\n"
            "- Was: Die Sandbox verweigerte beim ersten neuen Stub-Test das Öffnen eines Unix-Sockets. Ich ersetzte diesen Test "
            "durch einen Stub im Speicher.\n  Befehl: `cargo test --locked --offline --test cli reicht`\n"
            "  Betroffen: Der erste Testentwurf.\n  Einschätzung: Der Ersatztest besteht.\n  Schwere: leicht\n\n"
            "- Was: Die Sandbox blockierte 50 unveränderte Bestandstests mit `PermissionDenied: Operation not permitted`.\n"
            "  Befehl: `cargo test --locked --offline --no-fail-fast`\n"
            "  Betroffen: Sieben Docker-Tests und 43 CLI-Tests, unten namentlich aufgeführt.\n"
            "  Einschätzung: Der vollständige Prüflauf steht außerhalb der Sandbox aus.\n  Schwere: leicht\n\n"
            "- Was: Der erste Django-Aufruf fand `python` nicht im `PATH`.\n  Befehl: `python manage.py test`\n"
            "  Betroffen: Der erste Teststart.\n  Einschätzung: Danach liefen die Tests.\n  Schwere: leicht\n\n"
            "- Was: Cargo lehnte zwei Filter vor dem Trenner `--` ab.\n  Befehl: `cargo test eins zwei`\n"
            "  Betroffen: Der gezielte Testlauf.\n  Einschätzung: Der korrigierte Aufruf lief.\n  Schwere: leicht\n\n"
            f"<details>\n<summary>50 Tests</summary>\n\n{', '.join(proven)}\n\n</details>\n\n{evidence}\n"
        )
        self.assertEqual([i["severity"] for i in collect_incidents(report, [], proven, evidence)], ["leicht"] * 4)
        self.assertEqual([i["severity"] for i in collect_incidents(report, [], [], evidence)],
                         ["leicht", "schwer", "leicht", "leicht"])
        for old, new, index in (
            ("Der Ersatztest besteht.\n  Schwere: leicht", "Der Ersatztest besteht.\n  Schwere: schwer", 0),
            ("Der erste Testentwurf.", "Der erste Testentwurf und eine Datenbank.", 0),
            ("Sieben Docker-Tests", "Sieben Docker-Container", 1),
            ("außerhalb der Sandbox aus", "außerhalb des Worktrees aus", 1),
            ("Der korrigierte Aufruf lief.", "Vom Schutzgeländer gesperrt.", 3),
        ):
            with self.subTest(new):
                self.assertIn(old, report)
                items = collect_incidents(report.replace(old, new), [], proven, evidence)
                self.assertEqual([i["severity"] for i in items].index("schwer"), index)
        self.assertIn("Fehlversuch im Worktree", INCIDENT_REPORT_RULE)
        self.assertIn("gelöschte vorhandene Tests sind dagegen immer schwer", INCIDENT_REPORT_RULE)

    def test_guard_hits_and_claims_of_the_ai_stay_severe(self):
        guard = {"kind": "COMMAND_BLOCKED", "rule": "x", "reason": DENIED, "command": "test_eins", "proof": "sandbox"}
        self.assertEqual(collect_incidents("", [guard], PROVEN)[0]["severity"], "schwer")
        claimed = collect_incidents(REPORT + "  Proof: sandbox\n", [], [])[0]
        self.assertEqual(incident_severity(claimed), "schwer")
        self.assertIn("lokale Server sperrt", INCIDENT_REPORT_RULE)

    def test_names_from_the_worker_are_checked(self):
        self.assertEqual(clean_names(["a.B.test_x", "a.B.test_x", "x y", "", 5, None]), ["a.B.test_x"])
        self.assertEqual(clean_names("a.B.test_x"), [])


@patch("apps.ai_assistant.automation.run_in_background")
class EvaluateTests(TestCase):
    def _evaluate(self, evidence, proven, incidents=(), skipped=None, scopes=None, summary=""):
        project = Project.objects.create(name="Beispiel", repo_path="/srv/beispiel", test_scopes=scopes or {})
        release = ProjectRelease.objects.create(project=project, title="R", version="1")
        task = Task.objects.create(title="T", project=project, release=release, status="IN_PROGRESS")
        execution = AgentExecutionRun.objects.create(
            task=task, status="SUCCESS", test_evidence=evidence, incidents=list(incidents), summary=summary,
            resume_context={"sandbox_limited": proven, **({} if skipped is None else {"sandbox_skipped": skipped})},
        )
        run = AutomationRun.objects.create(task=task, state="ACTIVE", step="EVALUATE", execution_run=execution)
        status = {"supported": True, "exists": True, "changed_files": ["backend/a.py"]}
        with patch.object(automation, "_goto", return_value="SYNC") as goto, \
                patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=status):
            automation._step_evaluate(run, task)
        self.notes, self.context = json.dumps(run.history, ensure_ascii=False), run.context
        run.refresh_from_db()
        return run, goto.called

    def test_proven_failures_continue(self, _bg):
        incidents = collect_incidents(REPORT, [], PROVEN)
        run, went_on = self._evaluate("TW_TESTS: 10 passed, 0 failed, 2 errors, env-limited=0", PROVEN, incidents)
        self.assertTrue(went_on)
        self.assertEqual(run.halt_code, "")

    def test_unproven_claim_and_real_failures_halt(self, _bg):
        for evidence, proven in (
            ("TW_TESTS: 10 passed, 0 failed, 0 errors, env-limited=2 (Sandbox: Sockets)", []),
            ("TW_TESTS: 10 passed, 1 failed, 2 errors, env-limited=0", PROVEN),
        ):
            with self.subTest(evidence):
                run, went_on = self._evaluate(evidence, proven)
                self.assertFalse(went_on)
                self.assertEqual(run.halt_code, "TESTS_FAILED")

    def test_proven_skips_continue_and_stay_visible(self, _bg):
        names = [f"a.B.test_{i}" for i in range(30)]
        evidence = "TW_TESTS: 3316 passed, 33 skipped, 0 failed, 0 errors, env-limited=30 (Sandbox: Sockets, in skipped enthalten)"
        scopes = {"scopes": [{"id": "backend", "label": "Backend", "paths": ["backend/"], "commands": ["python manage.py test"]}]}
        line = "TW_SCOPE[backend]: Ran 3349 tests in 188.469s OK (skipped=33)"
        for name, config in (("ohne Prüfbereiche", None), ("mit Prüfbereichen", scopes)):
            with self.subTest(name):
                run, went_on = self._evaluate(evidence, [], skipped=names, scopes=config, summary=f"{line}\n{evidence}")
                self.assertTrue(went_on)
                self.assertEqual(run.halt_code, "")
                self.assertIn("30 Test(s) übersprangen sich", self.notes)
                self.assertEqual(self.context["sandbox_limited"], 30)

    def test_unproven_skips_halt(self, _bg):
        names = ["a.B.test_a", "a.B.test_b"]
        good = "TW_TESTS: 10 passed, 2 skipped, 0 failed, 0 errors, env-limited=2 (Sandbox: Sockets)"
        for name, evidence, skipped in (
            ("Lauf ohne gespeicherten Beleg", good, None),
            ("Beleg weicht ab", good, names[:1]),
            ("ein Fehlschlag", good.replace("0 failed", "1 failed"), names),
        ):
            with self.subTest(name):
                run, went_on = self._evaluate(evidence, [], skipped=skipped)
                self.assertFalse(went_on)
                self.assertEqual(run.halt_code, "TESTS_FAILED")

    def test_without_ci_the_gap_is_named(self, _bg):
        project = Project.objects.create(name="Ohne CI")
        task = Task.objects.create(title="T", project=project, status="APPROVED")
        run = AutomationRun.objects.create(task=task, state="ACTIVE", step="CI_WAIT", context={"sandbox_limited": 2})
        missing = {"state": "no_commands", "message": "Kein Prüfbefehl.", "required": True}
        with patch("apps.ai_assistant.verify_runs.evidence_state", return_value=missing), \
                patch.object(automation, "_merge_halt", return_value="STOP") as halt:
            automation._verify_without_ci(run, task, 7, "a" * 40)
        self.assertIn("2 Test(s) konnten im KI-Lauf nicht laufen", halt.call_args.args[3])
        self.assertFalse(halt.call_args.kwargs["ci_green"])
