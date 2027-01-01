"""Tests für [TW-640] Worker-Trennung im Status, Wake und Sleep melden."""
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.system_settings.models import SystemSettings
from config.test_client import ApiReader


def _awake_response(extra=None):
    resp = MagicMock()
    resp.status_code = 200
    payload = {
        "is_awake": True,
        "host": "192.0.2.183",
        "mac": "00:00:5e:00:53:01",
        "cpu_temp_c": 42.0,
        "idle_minutes": 1,
        "idle_threshold_minutes": 15,
        "claude_installed": True,
        "claude_version": "2.1",
        "claude_authenticated": True,
        "claude_auth_info": "",
        "gemini_installed": True,
        "gemini_version": "0.68",
        "gemini_authenticated": True,
        "gemini_auth_info": "",
    }
    if extra:
        payload.update(extra)
    resp.json.return_value = payload
    return resp


@override_settings(
    CLI_WORKER_ENABLED=True,
    WOL_ENABLED=True,
    WORKER_HOST="192.0.2.183",
    WORKER_MAC="00:00:5e:00:53:01",
    WORKER_BROADCAST="192.0.2.255",
)
class WorkerStatusDisconnectedApiTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(override_settings(DATA_DIR=directory.name))
        self.enterContext(patch.dict(os.environ, KIKOKON_DOCTOR_LOG=str(Path(directory.name) / "doctor.jsonl")))

    def _doctor_worker(self, *args):
        output = StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command("doctor_worker", *args, stdout=output)

    @patch("apps.ai_assistant.worker_service.requests.get")
    def test_status_reports_disconnected_after_disconnect_and_false_after_reconnect_when_awake(self, mock_get):
        mock_get.return_value = _awake_response({"disconnected": False})

        self._doctor_worker("disconnect")
        resp = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["is_awake"])
        self.assertTrue(data["disconnected"])

        self._doctor_worker("reconnect")
        resp = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["is_awake"])
        self.assertFalse(data["disconnected"])

    @patch("apps.ai_assistant.worker_service.WorkerService._probe_host_reachable", return_value=False)
    @patch("apps.ai_assistant.worker_service.requests.get", side_effect=OSError("offline"))
    def test_status_reports_disconnected_when_worker_sleeping_or_unreachable(self, _mock_get, mock_probe):
        self._doctor_worker("disconnect")

        resp_sleep = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp_sleep.status_code, 200)
        self.assertFalse(resp_sleep.json()["is_awake"])
        self.assertFalse(resp_sleep.json()["host_reachable"])
        self.assertTrue(resp_sleep.json()["disconnected"])

        mock_probe.return_value = True
        resp_host = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp_host.status_code, 200)
        self.assertFalse(resp_host.json()["is_awake"])
        self.assertTrue(resp_host.json()["host_reachable"])
        self.assertTrue(resp_host.json()["disconnected"])

        self._doctor_worker("reconnect")
        resp_reconnected = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp_reconnected.status_code, 200)
        self.assertFalse(resp_reconnected.json()["disconnected"])

    @patch("apps.ai_assistant.worker_service.requests.post")
    @patch("apps.ai_assistant.worker_service.requests.get")
    def test_wake_and_sleep_preserve_disconnected_flag(self, mock_get, mock_post):
        mock_get.return_value = _awake_response()
        sleep_resp = MagicMock()
        sleep_resp.status_code = 200
        mock_post.return_value = sleep_resp

        self._doctor_worker("disconnect")

        wake = self.client.post("/api/v1/ai/worker/wake?wait_for_online=false", content_type="application/json")
        self.assertEqual(wake.status_code, 200)
        self.assertTrue(wake.json()["status"]["disconnected"])

        sleep = self.client.post("/api/v1/ai/worker/sleep", content_type="application/json")
        self.assertEqual(sleep.status_code, 200)
        self.assertFalse(sleep.json()["status"]["is_awake"])
        self.assertTrue(sleep.json()["status"]["disconnected"])

        self._doctor_worker("reconnect")

        wake_reconnected = self.client.post(
            "/api/v1/ai/worker/wake?wait_for_online=false", content_type="application/json"
        )
        self.assertEqual(wake_reconnected.status_code, 200)
        self.assertFalse(wake_reconnected.json()["status"]["disconnected"])

        sleep_reconnected = self.client.post("/api/v1/ai/worker/sleep", content_type="application/json")
        self.assertEqual(sleep_reconnected.status_code, 200)
        self.assertFalse(sleep_reconnected.json()["status"]["disconnected"])

    @patch("apps.ai_assistant.worker_service.WorkerService.send_magic_packet")
    @patch("apps.ai_assistant.worker_service.WorkerService._probe_host_reachable", return_value=False)
    @patch("apps.ai_assistant.worker_service.requests.get", side_effect=OSError("offline"))
    def test_wake_and_sleep_preserve_disconnected_when_worker_asleep(self, _mock_get, _mock_probe, _mock_wol):
        self._doctor_worker("disconnect")

        wake = self.client.post("/api/v1/ai/worker/wake?wait_for_online=false", content_type="application/json")
        self.assertEqual(wake.status_code, 200)
        self.assertFalse(wake.json()["status"]["is_awake"])
        self.assertTrue(wake.json()["status"]["disconnected"])

        sleep = self.client.post("/api/v1/ai/worker/sleep", content_type="application/json")
        self.assertEqual(sleep.status_code, 200)
        self.assertFalse(sleep.json()["status"]["is_awake"])
        self.assertTrue(sleep.json()["status"]["disconnected"])

    @patch("apps.ai_assistant.worker_service.time.sleep")
    @patch("apps.ai_assistant.worker_service.WorkerService.send_magic_packet")
    @patch("apps.ai_assistant.worker_service.WorkerService._probe_host_reachable", return_value=False)
    @patch("apps.ai_assistant.worker_service.requests.get")
    def test_wake_wait_for_online_preserves_disconnected_after_coming_awake(
        self, mock_get, _mock_probe, _mock_wol, _mock_sleep
    ):
        mock_get.side_effect = [OSError("offline"), _awake_response()]
        self._doctor_worker("disconnect")

        wake = self.client.post("/api/v1/ai/worker/wake?wait_for_online=true", content_type="application/json")
        self.assertEqual(wake.status_code, 200)
        body = wake.json()
        self.assertTrue(body["success"])
        self.assertTrue(body["status"]["is_awake"])
        self.assertTrue(body["status"]["disconnected"])

    @patch("apps.ai_assistant.worker_service.requests.get")
    def test_status_disconnected_is_false_without_settings_row_and_does_not_create_one(self, mock_get):
        SystemSettings.objects.all().delete()
        mock_get.return_value = _awake_response()

        resp = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["disconnected"])
        self.assertFalse(SystemSettings.objects.exists())

    @override_settings(WORKER_HOST="")
    @patch("apps.ai_assistant.worker_service.requests.get")
    def test_status_disconnected_is_false_without_configured_worker_host(self, mock_get):
        SystemSettings.objects.update_or_create(pk=1, defaults={"worker_disconnected": True, "worker_host": ""})

        resp = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["disconnected"])
        mock_get.assert_not_called()

    @override_settings(CLI_WORKER_ENABLED=False)
    @patch("apps.ai_assistant.worker_service.requests.get")
    def test_status_disconnected_is_false_when_cli_worker_disabled(self, mock_get):
        SystemSettings.objects.update_or_create(pk=1, defaults={"worker_disconnected": True})

        resp = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["disconnected"])
        mock_get.assert_not_called()
