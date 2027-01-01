"""TW-514: Auszug aus dem Log eines fehlgeschlagenen CI-Jobs (gitleaks, pip-audit/npm audit, sonst Fehlerzeilen).

Die Fixtures enthalten keine echten Zugangsdaten: Alle Werte, die wie Zugangsdaten aussehen, werden zur
Laufzeit zusammengesetzt, damit weder der Secret-Scan dieses Repos noch ein Log sie im Klartext sieht.
"""
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase, override_settings

from apps.cicd.ci_log import extract_ci_log_excerpt, format_excerpt, redact
from apps.projects.models import Project
from apps.tasks.models import Task
from apps.tasks.services_forgejo import ForgejoSyncError, fetch_ci_job_log

FORGEJO = "http://forgejo.test"
COMMIT_A = "1a2b3c4d" + "a" * 32
COMMIT_B = "5e6f7a8b" + "b" * 32
# Zur Laufzeit gebaute Testwerte (nie als Literal im Repo)
FAKE_PASSWORD = "".join(["Pw", "-", "test", "-", "4711", "x"])
FAKE_BEARER = "".join(["eyJ", "hbGciOi", "JIUzI1Ni", "abc123"])
FAKE_URL = "https://" + "ci-user" + ":" + FAKE_PASSWORD + "@" + "example.org/repo.git"


def _ts(line: str) -> str:
    return f"2026-12-24T09:15:01.1234567Z {line}"


def gitleaks_verbose_fixture() -> str:
    """Native gitleaks-Ausgabe (--verbose) mit zwei Funden; Finding/Secret tragen die Testwerte."""
    return "\n".join([
        _ts("Secret-Scan (gitleaks v8.30.1): Pruefe 2 Commit(s) (abc..def) ..."),
        _ts(f"Finding:     password = \"{FAKE_PASSWORD}\""),
        _ts(f"Secret:      {FAKE_PASSWORD}"),
        _ts("RuleID:      generic-api-key"),
        _ts("Entropy:     3.912"),
        _ts("File:        backend/apps/tasks/tests_login.py"),
        _ts("Line:        42"),
        _ts(f"Commit:      {COMMIT_A}"),
        _ts("Author:      Test"),
        _ts("Email:       test@example.org"),
        _ts("Date:        2026-12-23T10:00:00Z"),
        _ts(f"Fingerprint: {COMMIT_A}:backend/apps/tasks/tests_login.py:generic-api-key:42"),
        _ts(""),
        _ts(f"Finding:     Authorization: Bearer {FAKE_BEARER}"),
        _ts(f"Secret:      {FAKE_BEARER}"),
        _ts("RuleID:      jwt"),
        _ts("File:        backend/apps/ai_assistant/tests_incidents.py"),
        _ts("Line:        7"),
        _ts(f"Commit:      {COMMIT_B}"),
        _ts(""),
        _ts(f"git clone {FAKE_URL} failed"),
        _ts("Secret-Scan: Neue moegliche Zugangsdaten gefunden."),
        _ts("Process completed with exit code 1."),
    ])


def report_fixture() -> str:
    """Ausgabe von scripts/ci_secret_report.py (Format der CI)."""
    return "\n".join([
        _ts("Secret-Scan (gitleaks v8.30.1): Pruefe 3 Commit(s) (abc..def) ..."),
        _ts(f'{COMMIT_A} "backend/apps/tasks/tests_login.py":42 "generic-api-key"'),
        _ts(f'{COMMIT_B} "backend/x y.py":3'),
        _ts("Secret-Scan: Neue moegliche Zugangsdaten gefunden."),
    ])


def audit_fixture() -> str:
    return "\n".join([
        _ts("FEHLER: 2 Sicherheitsluecke(n) der Stufe HIGH/CRITICAL ohne gueltige Ausnahme gefunden:"),
        _ts("  - [pip] django (5.2.1) [HIGH] CVE-2026-12345, GHSA-abcd-efgh-ijkl | Fix: 5.2.9"),
        _ts("  - [npm] vite (7.0.0) [CRITICAL] CVE-2026-54321"),
        _ts("Abhilfe: Paket aktualisieren oder eine bewertete Ausnahme hinterlegen."),
    ])


def public_scan_fixture() -> str:
    """Ausgabe von scripts/ci_public_scan.py (Format der CI „Öffentlichen Export prüfen“, TW-590)."""
    return "\n".join([
        _ts("Roadmap-Stand 2026-12-26 geprüft (letztes Release v1.0.0 vom 2026-12-20)."),
        _ts('Privater Bezug: "backend/apps/ai_assistant/tests_demo.py":42'),
        _ts('Privater Bezug: "backend/apps/ai_assistant/tests_demo.py":57'),
        _ts('Privater Bezug im Pfad: "backend/apps/tasks/tests_priv_pfad.py"'),
        _ts("Export abgebrochen: Der Exportbaum enthält private Bezüge (siehe oben)."),
        _ts("Process completed with exit code 1."),
    ])


class CiLogExcerptTests(SimpleTestCase):
    def _assert_no_secrets(self, value):
        text = str(value)
        for secret in (FAKE_PASSWORD, FAKE_BEARER, "ci-user:"):
            self.assertNotIn(secret, text)

    def test_gitleaks_verbose_output_is_structured_and_values_are_masked(self):
        excerpt = extract_ci_log_excerpt(gitleaks_verbose_fixture(), job="Secret-Scan & CVE Audit")
        self.assertEqual(excerpt["kind"], "secret_scan")
        self.assertEqual(
            [(f["file"], f["line"], f["rule"], f["commit"], f["value"]) for f in excerpt["secret_findings"]],
            [
                ("backend/apps/tasks/tests_login.py", 42, "generic-api-key", COMMIT_A, "***"),
                ("backend/apps/ai_assistant/tests_incidents.py", 7, "jwt", COMMIT_B, "***"),
            ],
        )
        self.assertEqual(excerpt["secret_findings"][0]["commit7"], COMMIT_A[:7])
        self._assert_no_secrets(excerpt)
        self.assertNotIn("test@example.org", str(excerpt))  # keine Autorendaten
        self.assertTrue(any("exit code 1" in line for line in excerpt["lines"]))

    def test_ci_report_lines_with_and_without_rule(self):
        excerpt = extract_ci_log_excerpt(report_fixture())
        self.assertEqual(
            [(f["commit"], f["file"], f["line"], f["rule"]) for f in excerpt["secret_findings"]],
            [(COMMIT_A, "backend/apps/tasks/tests_login.py", 42, "generic-api-key"), (COMMIT_B, "backend/x y.py", 3, "")],
        )
        self.assertFalse(any(COMMIT_A in line for line in excerpt["lines"]))  # nur strukturiert, nicht doppelt

    def test_gitleaks_json_report_in_log(self):
        import json

        report = json.dumps([{
            "Commit": COMMIT_A, "File": "a.env", "StartLine": 2, "RuleID": "generic-api-key",
            "Secret": FAKE_PASSWORD, "Match": f"KEY={FAKE_PASSWORD}",
        }])
        excerpt = extract_ci_log_excerpt(_ts(report))
        self.assertEqual(excerpt["secret_findings"][0]["file"], "a.env")
        self._assert_no_secrets(excerpt)

    def test_audit_findings_name_package_version_and_cve(self):
        excerpt = extract_ci_log_excerpt(audit_fixture())
        self.assertEqual(excerpt["kind"], "audit")
        self.assertEqual(excerpt["audit_findings"][0], {
            "ecosystem": "pip", "package": "django", "version": "5.2.1", "severity": "HIGH",
            "ids": ["CVE-2026-12345", "GHSA-ABCD-EFGH-IJKL"], "fix": "5.2.9",
        })
        self.assertEqual(excerpt["audit_findings"][1]["ids"], ["CVE-2026-54321"])
        text = format_excerpt(excerpt)
        self.assertIn("django 5.2.1", text)
        self.assertIn("CVE-2026-12345", text)

    def test_generic_log_keeps_error_lines_masked_without_timestamps(self):
        log = "\n".join([
            _ts("Collecting packages"),
            _ts(f"curl -H 'Authorization: Bearer {FAKE_BEARER}' {FAKE_URL}"),
            _ts("AssertionError: 3 != 4"),
            _ts(f"FORGEJO_API_TOKEN={FAKE_PASSWORD} python manage.py test failed"),
            _ts("FAILED (failures=1)"),
        ])
        excerpt = extract_ci_log_excerpt(log)
        self.assertEqual(excerpt["kind"], "generic")
        self.assertIn("AssertionError: 3 != 4", excerpt["lines"])
        self.assertIn("FAILED (failures=1)", excerpt["lines"])
        self.assertFalse(any(line.startswith("2026-") for line in excerpt["lines"]))
        self._assert_no_secrets(excerpt)
        self._assert_no_secrets(format_excerpt(excerpt))

    def test_format_excerpt_for_prompt_masks_and_explains_history_case(self):
        excerpt = extract_ci_log_excerpt(gitleaks_verbose_fixture(), job="Secret-Scan")
        text = format_excerpt(excerpt)
        self.assertIn("backend/apps/tasks/tests_login.py:42", text)
        self.assertIn("generic-api-key", text)
        self.assertIn(COMMIT_A[:7], text)
        self.assertIn("Testwerte zur Laufzeit zusammensetzen", text)
        self._assert_no_secrets(text)
        excerpt["history_only"] = True
        self.assertIn("früheren Commit", format_excerpt(excerpt))

    def test_redact_covers_header_url_and_assignment(self):
        out = redact(f"Authorization: Bearer {FAKE_BEARER} {FAKE_URL} PASSWORD={FAKE_PASSWORD}")
        self._assert_no_secrets(out)

    def test_public_scan_log_is_structured_with_file_and_line(self):
        excerpt = extract_ci_log_excerpt(public_scan_fixture(), job="Öffentlichen Export prüfen / public-export")
        self.assertEqual(excerpt["kind"], "public_scan")
        self.assertEqual(
            excerpt["public_findings"],
            [
                {"file": "backend/apps/ai_assistant/tests_demo.py", "line": 42},
                {"file": "backend/apps/ai_assistant/tests_demo.py", "line": 57},
                {"file": "backend/apps/tasks/tests_priv_pfad.py", "line": None},
            ],
        )
        text = format_excerpt(excerpt)
        self.assertIn("backend/apps/ai_assistant/tests_demo.py:42", text)
        self.assertIn("backend/apps/ai_assistant/tests_demo.py:57", text)
        self.assertIn("backend/apps/tasks/tests_priv_pfad.py", text)
        self.assertIn("po-test", text)


def _log_resp(status: int, text: str = "", content_type: str = "text/plain; charset=utf-8"):
    resp = MagicMock()
    resp.status_code = status
    resp.headers = {"Content-Type": content_type}
    resp.iter_content.return_value = [text.encode("utf-8")]
    resp.text = text
    return resp


def _json_resp(status: int, payload):
    resp = MagicMock()
    resp.status_code = status
    resp.headers = {"Content-Type": "application/json"}
    resp.json.return_value = payload
    return resp


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="test-token-value")
class FetchCiJobLogTests(TestCase):
    def setUp(self):
        project = Project.objects.create(name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git")
        self.task = Task.objects.create(title="CI", project=project, forgejo_pr_number=12)

    @patch("apps.tasks.services_forgejo.requests")
    def test_job_log_route_from_status_link_is_read_only(self, req):
        req.get.return_value = _log_resp(200, report_fixture())
        text = fetch_ci_job_log(self.task, f"{FORGEJO}/team/tw/actions/runs/41/jobs/2", "CI / Secret-Scan (pull_request)")
        self.assertIn(COMMIT_A, text)
        url = req.get.call_args.args[0]
        self.assertEqual(url, f"{FORGEJO}/team/tw/actions/runs/41/jobs/2/logs")
        req.post.assert_not_called()

    @patch("apps.tasks.services_forgejo.requests")
    def test_falls_back_to_actions_api_and_picks_failed_job_by_name(self, req):
        req.get.side_effect = [
            _log_resp(200, "<!DOCTYPE html><title>Anmelden</title>", content_type="text/html"),
            _json_resp(200, {"jobs": [
                {"id": 7, "name": "backend-tests", "conclusion": "success"},
                {"id": 8, "name": "Secret-Scan & CVE Audit", "conclusion": "failure"},
            ]}),
            _log_resp(200, audit_fixture()),
        ]
        text = fetch_ci_job_log(
            self.task, f"{FORGEJO}/team/tw/actions/runs/41/jobs/1", "CI / Secret-Scan & CVE Audit (pull_request)",
        )
        self.assertIn("CVE-2026-12345", text)
        urls = [call.args[0] for call in req.get.call_args_list]
        self.assertEqual(urls[1], f"{FORGEJO}/api/v1/repos/team/tw/actions/runs/41/jobs")
        self.assertEqual(urls[2], f"{FORGEJO}/api/v1/repos/team/tw/actions/jobs/8/logs")

    @patch("apps.tasks.services_forgejo.requests")
    def test_foreign_links_are_not_fetched(self, req):
        for url in ("http://evil.test/team/tw/actions/runs/1/jobs/0", f"{FORGEJO}/other/repo/actions/runs/1/jobs/0", ""):
            with self.subTest(url=url), self.assertRaises(ForgejoSyncError):
                fetch_ci_job_log(self.task, url)
        req.get.assert_not_called()
