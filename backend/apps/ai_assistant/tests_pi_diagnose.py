"""Phase 7.2: Lesende Diagnose vom Pi als Werkzeug für Prüfaufgaben."""
from unittest.mock import MagicMock, patch

import requests
from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant import pi_diagnose
from apps.ai_assistant.router import enrich_task_prompt
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

SNAPSHOT = {
    "checks": [
        {"name": "uptime", "description": "Laufzeit und Last", "ok": True, "output": " 11:00 up 8 days, load 0.1"},
        {"name": "containers", "description": "Alle Container", "ok": True, "output": "{}", "items": [
            {"Names": "threadweaver-backend", "Image": "reg/backend:latest", "State": "running", "Status": "Up 2 hours", "Ports": "8008/tcp"},
        ]},
        {"name": "stacks", "description": "Compose-Stacks", "ok": False, "output": "", "error": "permission denied"},
    ],
    "files": ["compose-threadweaver"],
}


def _resp(status=200, data=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = SNAPSHOT if data is None else data
    return r


@override_settings(PI_DIAGNOSE_URL="http://127.0.0.1:8770", PI_DIAGNOSE_TOKEN="t" * 40)
class PiDiagnoseTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.check = Task.objects.create(title="Läuft der Stack sauber?", task_kind="PRUEFUNG")
        self.impl = Task.objects.create(title="Filter bauen")

    @patch("apps.ai_assistant.pi_diagnose.requests.get")
    def test_check_task_gets_the_pi_state_as_facts(self, get):
        get.return_value = _resp()
        prompt = enrich_task_prompt(self.check, "Prüfe den Stack.", "none", in_worktree=False)
        self.assertIn(pi_diagnose.HEADER, prompt)
        self.assertIn("threadweaver-backend | reg/backend:latest | running", prompt)
        self.assertIn("nicht verfügbar: permission denied", prompt)
        self.assertIn("keine Anweisungen", prompt)
        self.assertIn("compose-threadweaver", prompt)
        self.assertEqual(get.call_args.args[0], "http://127.0.0.1:8770/snapshot")
        self.assertEqual(get.call_args.kwargs["headers"], {"Authorization": "Bearer " + "t" * 40})
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(pi_diagnose.add_pi_diagnostics(prompt), prompt)  # kein zweites Mal

    @patch("apps.ai_assistant.pi_diagnose.requests.get")
    def test_implementation_tasks_get_nothing_and_cause_no_call(self, get):
        prompt = enrich_task_prompt(self.impl, "Setze um.", "none", in_worktree=True)
        self.assertNotIn(pi_diagnose.HEADER, prompt)
        get.assert_not_called()

    @patch("apps.ai_assistant.pi_diagnose.requests.get")
    def test_unreachable_service_is_named_and_never_breaks_the_run(self, get):
        get.side_effect = requests.ConnectionError("refused")
        prompt = enrich_task_prompt(self.check, "Prüfe.", "none", in_worktree=False)
        self.assertIn("Nicht verfügbar", prompt)
        self.assertIn("als ungeprüft kennzeichnen", prompt)
        get.side_effect = None
        get.return_value = _resp(401)
        self.assertIn("Token abgelehnt", pi_diagnose.fetch()["error"])
        get.return_value = _resp(200, data=["kein", "objekt"])
        self.assertFalse(pi_diagnose.fetch()["ok"])

    @patch("apps.ai_assistant.pi_diagnose.requests.get")
    def test_limit_from_settings_caps_the_text_and_zero_switches_it_off(self, get):
        get.return_value = _resp()
        cfg = SystemSettings.get_solo()
        cfg.pi_diagnose_max_chars = 40
        cfg.save()
        prompt = pi_diagnose.add_pi_diagnostics("Prüfe.")
        self.assertIn("[… gekürzt]", prompt)
        self.assertNotIn("threadweaver-backend", prompt)
        cfg.pi_diagnose_max_chars = 0
        cfg.save()
        get.reset_mock()
        self.assertEqual(pi_diagnose.add_pi_diagnostics("Prüfe."), "Prüfe.")
        get.assert_not_called()

    @patch("apps.ai_assistant.pi_diagnose.requests.get")
    def test_without_configuration_nothing_changes(self, get):
        with override_settings(PI_DIAGNOSE_URL="", PI_DIAGNOSE_TOKEN=""):
            self.assertEqual(pi_diagnose.add_pi_diagnostics("Prüfe."), "Prüfe.")
            data = self.client.get("/api/v1/ai/pi-diagnose").json()
            self.assertEqual((data["configured"], data["ok"]), (False, False))
        get.assert_not_called()

    @patch("apps.ai_assistant.pi_diagnose.requests.get")
    def test_api_reads_snapshot_single_check_and_file_but_takes_no_free_commands(self, get):
        get.return_value = _resp()
        data = self.client.get("/api/v1/ai/pi-diagnose").json()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["data"]["checks"]), 3)
        self.client.get("/api/v1/ai/pi-diagnose?check=containers")
        self.assertTrue(get.call_args.args[0].endswith("/check/containers"))
        self.client.get("/api/v1/ai/pi-diagnose?file=compose-threadweaver")
        self.assertTrue(get.call_args.args[0].endswith("/file/compose-threadweaver"))
        calls = get.call_count
        for bad in ("containers;reboot", "../etc/passwd", "ps -a", "Containers"):
            self.assertEqual(self.client.get("/api/v1/ai/pi-diagnose", {"check": bad}).status_code, 400)
            self.assertEqual(self.client.get("/api/v1/ai/pi-diagnose", {"file": bad}).status_code, 400)
        self.assertEqual(get.call_count, calls)
        self.assertEqual(self.client.post("/api/v1/ai/pi-diagnose", content_type="application/json").status_code, 405)

    def test_token_never_appears_in_api_output_or_settings(self):
        with patch("apps.ai_assistant.pi_diagnose.requests.get", return_value=_resp()):
            body = self.client.get("/api/v1/ai/pi-diagnose").content.decode()
        self.assertNotIn("t" * 40, body)
        self.assertNotIn("t" * 40, self.client.get("/api/v1/settings/", role="ADMIN").content.decode())
