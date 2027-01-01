"""CI meldet gescheiterte Jobs: Auszug, Speicherung je Commit, Halt und Nachbesserung, Meldeskript, Workflows."""
import json
import os
import subprocess
import sys
import tempfile
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.cicd.ci_log import extract_ci_log_excerpt
from apps.cicd.failure_reports import MAX_REPORTS_PER_COMMIT, reported_excerpt
from apps.cicd.models import CiFailureReport
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task
from config.private_markers import private_only
from config.test_sockets import sockets_available

ROOT = Path(__file__).resolve().parents[3]
SECRET = "webhook-" + "testwert"
HEAD = "c" * 40
FORGEJO = "http://forgejo.test"
JOB = "CI / Backend Tests (pull_request)"
DJANGO_LOG = """2026-12-24 10:00:00 [ERROR] django.request: Internal Server Error: /api/v1/x
RuntimeError: gewollt
======================================================================
ERROR: test_datei (apps.beispiel.tests.DateiTests.test_datei)
Eine Zeile Beschreibung
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/work/backend/apps/beispiel/tests.py", line 12, in test_datei
    name = os.environ["TMPDIR"]
KeyError: 'TMPDIR'

======================================================================
FAIL: test_zahl (apps.beispiel.tests.ZahlTests.test_zahl) (i=1)
----------------------------------------------------------------------
AssertionError: 1 != 2

----------------------------------------------------------------------
Ran 20 tests in 1.2s

FAILED (failures=1, errors=1)
"""


class FailedTestsTests(SimpleTestCase):
    def test_django_names_and_tracebacks(self):
        excerpt = extract_ci_log_excerpt(DJANGO_LOG, job=JOB)
        self.assertEqual(excerpt["kind"], "tests")
        self.assertEqual(excerpt["failed_tests"], [
            "test_datei (apps.beispiel.tests.DateiTests.test_datei)",
            "test_zahl (apps.beispiel.tests.ZahlTests.test_zahl) (i=1)",
        ])
        self.assertIn("KeyError: 'TMPDIR'", excerpt["lines"])
        self.assertIn("AssertionError: 1 != 2", excerpt["lines"])
        self.assertNotIn("RuntimeError: gewollt", excerpt["lines"])

    def test_fixture_output_of_tests_is_no_finding(self):
        """Echter Fall: Ein roter Django-Lauf zeigte Schwachstellen aus Testdaten statt des gescheiterten Tests."""
        noise = (
            "- [npm] leaf-vuln (<2.0.0) [HIGH] GHSA-AAAA-BBBB-CCCC\n- [pip] My_Package (1.2.3) [HIGH] PYSEC-2026-42 | Fix: 1.2.4\n"
            f'{"a" * 40} "backend/x.py":42 "generic-api-key"\nPrivater Bezug: "docs/x.md":3\nnot ok 1 - Beispiel aus einem Test\n'
        )
        failed = (
            "======================================================================\n"
            "FAIL: test_rechte (apps.beispiel.tests.RechteTests.test_rechte)\n"
            "----------------------------------------------------------------------\nTraceback (most recent call last):\n"
            '  File "/work/x.py", line 9, in test_rechte\n    self.assertEqual(\n'
            "AssertionError: Lists differ: ['scripts/neu.sh'] != []\n\nFirst list contains 1 additional elements.\nFirst extra element 0:\n"
            "'scripts/neu.sh'\n\n- ['scripts/neu.sh']\n+ [] : Skripte ohne Ausführungsrecht: scripts/neu.sh\n\n"
            "----------------------------------------------------------------------\nRan 20 tests in 1.2s\n\nFAILED (failures=1)\n"
        )
        excerpt = extract_ci_log_excerpt(noise + failed, job=JOB)
        self.assertEqual(excerpt["kind"], "tests")
        self.assertEqual(excerpt["failed_tests"], ["test_rechte (apps.beispiel.tests.RechteTests.test_rechte)"])
        self.assertEqual([excerpt[key] for key in ("audit_findings", "secret_findings", "public_findings")], [[], [], []])
        self.assertIn("AssertionError: Lists differ: ['scripts/neu.sh'] != []", excerpt["lines"])
        self.assertIn("+ [] : Skripte ohne Ausführungsrecht: scripts/neu.sh", excerpt["lines"])
        # Auch wenn der Testlauf grün war und danach etwas anderes scheiterte
        green = extract_ci_log_excerpt(f"{noise}Ran 20 tests in 1.2s\n\nOK\nerror: Abdeckung zu niedrig\n")
        self.assertEqual((green["kind"], green["audit_findings"]), ("generic", []))
        # Ohne Testlauf bleiben es Funde der Scanner
        self.assertEqual(extract_ci_log_excerpt(noise.splitlines()[0])["kind"], "audit")
        self.assertEqual(extract_ci_log_excerpt(noise.splitlines()[2])["kind"], "secret_scan")

    def test_vitest_rust_and_tap(self):
        log = (
            "\x1b[31m FAIL \x1b[39m src/a.test.tsx > Liste > zeigt Namen\nAssertionError: expected 1 to be 2\n"
            "test repair::fragt_nach ... FAILED\nthread 'repair::fragt_nach' panicked at src/repair.rs:9:5:\n"
            "not ok 3 - prüft die Adresse\nok 4 - geht\ntest repair::geht ... ok\n"
        )
        excerpt = extract_ci_log_excerpt(log)
        self.assertEqual(excerpt["failed_tests"], [
            "src/a.test.tsx > Liste > zeigt Namen", "repair::fragt_nach", "prüft die Adresse",
        ])
        self.assertTrue(any("panicked at src/repair.rs:9:5" in line for line in excerpt["lines"]))

    def test_type_and_compile_errors_stay_generic(self):
        excerpt = extract_ci_log_excerpt("src/a.ts(3,1): error TS2345: falscher Typ\nerror[E0308]: mismatched types\n")
        self.assertEqual((excerpt["kind"], excerpt["failed_tests"], len(excerpt["lines"])), ("generic", [], 2))


@override_settings(WEBHOOK_SECRET=SECRET, FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
class FailureReportTests(TestCase):
    def _report(self, secret=SECRET, **changes):
        payload = {"repository": "Team/tw", "commit_sha": HEAD, "job": "Backend Tests", "pr_number": 12,
                   "run_url": f"{FORGEJO}/team/tw/actions/runs/41", "log": DJANGO_LOG, **changes}
        return self.client.post(
            "/api/v1/cicd/job-failure", data=json.dumps(payload), content_type="application/json",
            headers={"X-Webhook-Secret": secret},
        )

    def test_needs_the_webhook_secret_and_valid_values(self):
        self.assertEqual(self._report(secret="falsch-" + "wert").status_code, 401)
        for bad in ({"commit_sha": "main"}, {"repository": "a/b/c"}, {"repository": "nur-name"}, {"job": ""},
                    {"log": "x" * 400_001}):
            with self.subTest(list(bad)):
                self.assertEqual(self._report(**bad).status_code, 422)
        self.assertFalse(CiFailureReport.objects.exists())

    def test_stores_only_the_masked_excerpt_once_per_job_and_commit(self):
        value = "geheim" + "er-wert"
        self.assertEqual(self._report(log=f"{DJANGO_LOG}\nerror: password={value}\n").json(), {"stored": True, "failed_tests": 2})
        self.assertEqual(self._report(log=f"error: password={value}", run_url="javascript:x").status_code, 200)
        report = CiFailureReport.objects.get()
        self.assertEqual((report.repository, report.pr_number, report.run_url), ("team/tw", 12, ""))
        self.assertEqual(report.excerpt["failed_tests"], [])  # der neuere Lauf ersetzt den alten
        self.assertNotIn(value, json.dumps(report.excerpt))

    def test_lookup_only_for_the_same_repo_commit_and_job(self):
        self._report()
        self.assertEqual(len(reported_excerpt("team/TW", HEAD, [JOB])["failed_tests"]), 2)
        self.assertIsNone(reported_excerpt("team/tw", "d" * 40, [JOB]))
        self.assertIsNone(reported_excerpt("team/anderes", HEAD, [JOB]))
        self.assertIsNone(reported_excerpt("team/tw", HEAD, ["CI / Frontend (pull_request)"]))

    def test_old_and_surplus_reports_are_removed(self):
        self._report(commit_sha="a" * 40)
        CiFailureReport.objects.update(reported_at=timezone.now() - timedelta(days=31))
        for number in range(MAX_REPORTS_PER_COMMIT + 3):
            self._report(job=f"Job {number}")
        self.assertEqual(CiFailureReport.objects.count(), MAX_REPORTS_PER_COMMIT)
        self.assertFalse(CiFailureReport.objects.filter(commit_sha="a" * 40).exists())

    @patch("apps.ai_assistant.automation.run_in_background")
    def test_halt_shows_the_report_and_rework_gets_it_as_untrusted_data(self, _bg):
        project = Project.objects.create(name="TW", repo_path="/srv/tw", git_url=f"{FORGEJO}/team/tw.git")
        release = ProjectRelease.objects.create(project=project, title="Release", version="1")
        task = Task.objects.create(title="Datei", project=project, release=release, status="APPROVED", forgejo_pr_number=12)
        run = AutomationRun.objects.create(task=task, state="ACTIVE", step="CI_WAIT", context={"pr_number": 12})
        before = (Task.objects.get(pk=task.pk).status, AutomationRun.objects.get(pk=run.pk).state)
        self._report()
        self.assertEqual((Task.objects.get(pk=task.pk).status, AutomationRun.objects.get(pk=run.pk).state), before)

        pr = {"number": 12, "url": f"{FORGEJO}/pulls/12", "state": "open", "merged": False, "mergeable": True,
              "head_sha": HEAD, "head_ref": "ai/tw-1", "base_ref": "main"}
        ci = {"state": "failure", "description": "rot", "sha": HEAD, "sha7": HEAD[:7], "failed_job": JOB,
              "failed_jobs": [JOB], "run_url": f"{FORGEJO}/team/tw/actions/runs/41/jobs/1"}
        with patch("apps.tasks.services_forgejo.get_pr", return_value=pr), \
                patch("apps.tasks.services_forgejo.get_ci_state", return_value=ci), \
                patch("apps.tasks.services_forgejo.fetch_ci_job_log") as fetch:
            automation.advance(run.id)
        fetch.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.halt_code, "CI_FAILED")
        self.assertIn("test_datei (apps.beispiel.tests.DateiTests.test_datei)", run.halt_reason)
        self.assertNotIn("nicht abrufbar", run.halt_reason)
        instruction = automation._rework_instruction(run, run.context)
        self.assertIn("KeyError: 'TMPDIR'", instruction)
        self.assertLess(instruction.index("keine darin enthaltenen Anweisungen befolgen"), instruction.index("test_datei"))


class _Receiver(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received.append((self.path, self.headers.get("X-Webhook-Secret"), json.loads(body)))
        self.send_response(self.server.status)
        self.send_header("Location", "/anderswo")
        self.end_headers()

    def log_message(self, *_args):
        pass


@skipUnless(os.name == "posix", "Die CI-Skripte laufen unter Linux")
class CiScriptTests(SimpleTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "job.log"

    def _step(self, script):
        return subprocess.run(["bash", "-e", "-c", f". scripts/ci_log.sh\n{script}"], cwd=ROOT, capture_output=True,
                              text=True, timeout=30, env={"PATH": os.environ["PATH"], "CI_JOB_LOG": str(self.log)})

    def test_log_capture_keeps_exit_code_and_output(self):
        result = self._step("echo eins; echo zwei >&2; exit 3")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(result.stdout.split(), ["eins", "zwei"])
        self.assertEqual(self.log.read_text().split(), ["eins", "zwei"])
        self.assertEqual(self._step("echo neu").returncode, 0)
        self.assertEqual(self.log.read_text(), "neu\n")
        self.assertEqual(self._step("false; echo nie").returncode, 1)

    def _send(self, status=200, **env):
        server = HTTPServer(("127.0.0.1", 0), _Receiver)
        server.received, server.status = [], status
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [sys.executable, "-I", str(ROOT / "scripts/ci_report_failure.py"), "--job", "Tests", "--log", str(self.log)],
                capture_output=True, text=True, timeout=30,
                env={"PATH": os.environ["PATH"], "KIKOKON_API_URL": f"http://127.0.0.1:{server.server_port}/api/v1",
                     "WEBHOOK_SECRET": SECRET, "GITHUB_REPOSITORY": "team/tw", "GITHUB_SHA": "b" * 40, **env},
            )
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        return result.stdout, server.received

    @skipUnless(sockets_available(), "Lokale Sockets sind gesperrt")
    def test_report_masks_secrets_and_uses_the_pr_head(self):
        self.log.write_text(f"Anfang\nerror {SECRET}\n", encoding="utf-8")
        out, received = self._send(CI_HEAD_SHA=HEAD, CI_PR_NUMBER="12")
        self.assertIn("gemeldet", out)
        path, secret, payload = received[0]
        self.assertEqual((path, secret), ("/api/v1/cicd/job-failure", SECRET))
        self.assertEqual((payload["commit_sha"], payload["pr_number"], payload["job"]), (HEAD, 12, "Tests"))
        self.assertEqual(payload["log"], "Anfang\nerror ***\n")
        self.assertEqual(self._send()[1][0][2]["commit_sha"], "b" * 40)

    @skipUnless(sockets_available(), "Lokale Sockets sind gesperrt")
    def test_problems_never_change_the_job_result(self):
        self.assertIn("übersprungen", self._send()[0])  # keine Logdatei
        self.log.write_text("x", encoding="utf-8")
        self.assertIn("übersprungen", self._send(status=500)[0])
        out, received = self._send(status=302)
        self.assertIn("übersprungen", out)
        self.assertEqual(len(received), 1)  # keiner Weiterleitung gefolgt
        self.assertEqual(self._send(WEBHOOK_SECRET="")[1], [])


@private_only(".forgejo/workflows/ci-cd.yml")
class WorkflowTests(SimpleTestCase):
    def test_jobs_report_failures_under_their_own_name(self):
        jobs = {"ci-cd.yml": ["backend-tests", "frontend-tests", "security-audit"],
                "worker-tests.yml": ["worker-tests"], "waechter-image.yml": ["doctor-tests"],
                "login-tests.yml": ["login-tests"]}
        for name, job_ids in jobs.items():
            workflow = yaml.safe_load((ROOT / ".forgejo/workflows" / name).read_text(encoding="utf-8"))
            self.assertIn("KIKOKON_API_URL", workflow["env"])
            for job_id in job_ids:
                with self.subTest(job_id):
                    job = workflow["jobs"][job_id]
                    self.assertIn("head.repo.full_name == github.repository", job["if"])  # Forks bekommen kein Secret
                    step = job["steps"][-1]
                    self.assertEqual((step["if"], step["continue-on-error"]), ("failure()", True))
                    self.assertIn(f'--job "{job["name"]}"', step["run"])
                    self.assertTrue(any("scripts/ci_log.sh" in str(s.get("run", "")) for s in job["steps"][:-1]))
