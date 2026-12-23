"""TW-394: Eingehende Webhooks ohne gesetztes WEBHOOK_SECRET mit HTTP 401 ablehnen.

Ausnahme nur bei ausdrücklichem Entwicklungs-Schalter WEBHOOK_SECRET_OPTIONAL=true.
Beim Start erscheint eine Warnung im Log, wenn WEBHOOK_SECRET fehlt.
"""
import json
import logging
from pathlib import Path
from unittest import skipUnless

from django.apps import apps
from django.conf import settings
from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.projects.models import Project

REPO_ROOT = Path(__file__).resolve().parents[3]
CI_WORKFLOW_PATH = REPO_ROOT / ".forgejo" / "workflows" / "ci-cd.yml"
FRONTEND_METRICS_SCRIPT = REPO_ROOT / "frontend" / "scripts" / "ci-test-metrics.mjs"
SECURITY_AUDIT_SCRIPT = REPO_ROOT / "scripts" / "ci_security_audit.py"
# TW-499: Die Betriebshinweise (Portainer, Forgejo) stehen in der deutschen Fassung.
README_PATH = REPO_ROOT / "README.de.md"


class WebhookSecretEnforcementTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.project = Project.objects.create(name="ThreadWeaver Self", is_self=True)

    def _webhook_requests(self):
        return [
            (
                "/api/v1/cicd/forgejo-webhook",
                {"action": "opened"},
                {"X-Forgejo-Event": "ping"},
                200,
            ),
            (
                "/api/v1/cicd/webhook",
                {
                    "commit_sha": "a" * 40,
                    "commit_message": "Webhook Test",
                    "branch": "main",
                    "workflow_name": "Forgejo",
                    "status": "SUCCESS",
                },
                {},
                200,
            ),
            (
                "/api/v1/projects/test-metrics",
                {
                    "project_id": str(self.project.id),
                    "backend_tests_total": 10,
                    "backend_tests_passed": 10,
                },
                {},
                200,
            ),
            (
                "/api/v1/projects/sbom-metrics",
                {
                    "project_id": str(self.project.id),
                    "scanner": "trivy",
                    "components_total": 12,
                },
                {},
                200,
            ),
            (
                "/api/v1/servicedesk/webhook/helix",
                {
                    "helix_ticket_id": "INC-TW394-1",
                    "title": "Webhook Test Ticket",
                    "description": "Beschreibung",
                    "auto_reproduce_with_ai": False,
                },
                {},
                201,
            ),
            (
                "/api/v1/servicedesk/webhook/generic",
                {
                    "external_ticket_id": "GEN-TW426-1",
                    "title": "Generisches Webhook Test Ticket",
                    "description": "Beschreibung",
                    "auto_reproduce_with_ai": False,
                },
                {},
                201,
            ),
        ]

    def _post(self, url: str, payload: dict, headers: dict | None = None):
        return self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            headers=headers or {},
        )

    def test_default_webhook_secret_optional_is_false(self):
        self.assertTrue(hasattr(settings, "WEBHOOK_SECRET_OPTIONAL"))
        self.assertFalse(settings.WEBHOOK_SECRET_OPTIONAL)

    @override_settings(WEBHOOK_SECRET="", WEBHOOK_SECRET_OPTIONAL=False)
    def test_all_five_webhooks_reject_with_401_without_configured_secret(self):
        for url, payload, base_headers, _expected_ok in self._webhook_requests():
            with self.subTest(webhook=url, header="none"):
                res = self._post(url, payload, headers=base_headers)
                self.assertEqual(res.status_code, 401, f"{url}: {res.content}")
            with self.subTest(webhook=url, header="arbitrary"):
                res = self._post(
                    url,
                    payload,
                    headers={**base_headers, "X-Webhook-Secret": "irgendein-wert"},
                )
                self.assertEqual(res.status_code, 401, f"{url}: {res.content}")

    @override_settings(WEBHOOK_SECRET="   ", WEBHOOK_SECRET_OPTIONAL=False)
    def test_whitespace_only_secret_is_treated_as_missing_and_rejected(self):
        for url, payload, base_headers, _expected_ok in self._webhook_requests():
            with self.subTest(webhook=url):
                res = self._post(
                    url,
                    payload,
                    headers={**base_headers, "X-Webhook-Secret": "   "},
                )
                self.assertEqual(res.status_code, 401, f"{url}: {res.content}")

    @override_settings(WEBHOOK_SECRET="", WEBHOOK_SECRET_OPTIONAL=True)
    def test_all_five_webhooks_keep_legacy_behavior_with_dev_optional_flag(self):
        for url, payload, base_headers, expected_ok in self._webhook_requests():
            with self.subTest(webhook=url):
                res = self._post(url, payload, headers=base_headers)
                self.assertEqual(res.status_code, expected_ok, f"{url}: {res.content}")

    @override_settings(WEBHOOK_SECRET="streng-geheim-394", WEBHOOK_SECRET_OPTIONAL=True)
    def test_configured_secret_is_still_enforced_even_if_optional_flag_is_true(self):
        for url, payload, base_headers, expected_ok in self._webhook_requests():
            with self.subTest(webhook=url, case="missing"):
                self.assertEqual(self._post(url, payload, headers=base_headers).status_code, 401)
            with self.subTest(webhook=url, case="wrong"):
                res = self._post(
                    url,
                    payload,
                    headers={**base_headers, "X-Webhook-Secret": "falsch"},
                )
                self.assertEqual(res.status_code, 401)
            with self.subTest(webhook=url, case="valid"):
                res = self._post(
                    url,
                    payload,
                    headers={**base_headers, "X-Webhook-Secret": "streng-geheim-394"},
                )
                self.assertEqual(res.status_code, expected_ok, f"{url}: {res.content}")


class WebhookSecretStartupWarningTests(SimpleTestCase):
    @override_settings(WEBHOOK_SECRET="", WEBHOOK_SECRET_OPTIONAL=False)
    def test_logs_warning_when_webhook_secret_is_missing(self):
        from config.auth import warn_if_webhook_secret_missing

        with self.assertLogs("config.auth", level="WARNING") as captured:
            warned = warn_if_webhook_secret_missing()
        self.assertTrue(warned)
        joined = "\n".join(captured.output)
        self.assertIn("WEBHOOK_SECRET", joined)
        self.assertIn("401", joined)

    @override_settings(WEBHOOK_SECRET="", WEBHOOK_SECRET_OPTIONAL=True)
    def test_logs_warning_when_webhook_secret_missing_with_optional_flag(self):
        from config.auth import warn_if_webhook_secret_missing

        with self.assertLogs("config.auth", level="WARNING") as captured:
            warned = warn_if_webhook_secret_missing()
        self.assertTrue(warned)
        joined = "\n".join(captured.output)
        self.assertIn("WEBHOOK_SECRET_OPTIONAL", joined)

    @override_settings(WEBHOOK_SECRET="produktives-secret", WEBHOOK_SECRET_OPTIONAL=False)
    def test_logs_no_warning_when_webhook_secret_is_set(self):
        from config.auth import warn_if_webhook_secret_missing

        with self.assertNoLogs("config.auth", level=logging.WARNING):
            warned = warn_if_webhook_secret_missing()
        self.assertFalse(warned)

    @override_settings(WEBHOOK_SECRET="", WEBHOOK_SECRET_OPTIONAL=False)
    def test_app_ready_emits_startup_warning(self):
        app_config = apps.get_app_config("system_settings")
        with self.assertLogs("config.auth", level="WARNING") as captured:
            app_config.ready()
        self.assertTrue(any("WEBHOOK_SECRET" in line for line in captured.output))


@skipUnless(CI_WORKFLOW_PATH.exists() and README_PATH.exists(), "Workflow oder README nicht vorhanden")
class WebhookSecretCiAndDocsTests(SimpleTestCase):
    def test_ci_workflow_sends_webhook_secret_via_env_on_all_webhook_calls(self):
        import yaml

        workflow = yaml.safe_load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"))
        jobs = workflow.get("jobs", {})

        # 1. backend-tests -> /api/v1/projects/test-metrics
        backend_steps = jobs["backend-tests"]["steps"]
        backend_test_step = next(s for s in backend_steps if "/api/v1/projects/test-metrics" in s.get("run", ""))
        self.assertEqual(backend_test_step.get("env", {}).get("WEBHOOK_SECRET"), "${{ secrets.WEBHOOK_SECRET }}")
        self.assertIn("X-Webhook-Secret", backend_test_step["run"])

        # 2. frontend-tests -> scripts/ci-test-metrics.mjs -> /api/v1/projects/test-metrics
        frontend_steps = jobs["frontend-tests"]["steps"]
        frontend_test_step = next(s for s in frontend_steps if "ci-test-metrics.mjs" in s.get("run", ""))
        self.assertEqual(frontend_test_step.get("env", {}).get("WEBHOOK_SECRET"), "${{ secrets.WEBHOOK_SECRET }}")
        self.assertIn("X-Webhook-Secret", FRONTEND_METRICS_SCRIPT.read_text(encoding="utf-8"))

        # 3. security-audit -> scripts/ci_security_audit.py -> /api/v1/projects/sbom-metrics
        audit_steps = jobs["security-audit"]["steps"]
        audit_step = next(s for s in audit_steps if "ci_security_audit.py" in s.get("run", ""))
        self.assertEqual(audit_step.get("env", {}).get("WEBHOOK_SECRET"), "${{ secrets.WEBHOOK_SECRET }}")
        audit_script_src = SECURITY_AUDIT_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("/projects/sbom-metrics", audit_script_src)
        self.assertIn("KIKOKON_API_URL", audit_script_src)
        self.assertIn("X-Webhook-Secret", audit_script_src)

        # 4. build-hotfix & build-and-push -> /api/v1/cicd/webhook (via env + JSON/fetch)
        for job_name in ("build-hotfix", "build-and-push"):
            with self.subTest(job=job_name):
                steps = jobs[job_name]["steps"]
                notify_step = next(s for s in steps if "/api/v1/cicd/webhook" in s.get("run", ""))
                self.assertEqual(notify_step.get("env", {}).get("WEBHOOK_SECRET"), "${{ secrets.WEBHOOK_SECRET }}")
                self.assertIn("X-Webhook-Secret", notify_step["run"])
                self.assertNotIn("${{ secrets.WEBHOOK_SECRET }}", notify_step["run"])

    def test_readme_contains_rollout_hint_for_portainer_and_forgejo_ci(self):
        readme = README_PATH.read_text(encoding="utf-8")
        self.assertIn("WEBHOOK_SECRET", readme)
        self.assertIn("WEBHOOK_SECRET_OPTIONAL", readme)
        self.assertIn("Portainer", readme)
        self.assertIn("Forgejo", readme)
