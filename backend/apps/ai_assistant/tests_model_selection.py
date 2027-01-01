"""Modellwahl je Worker-Profil: Prüfung, Übergabe an den Worker, Modellliste, „Profil testen“."""
import json
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from config.test_client import ApiReader
from django.test import TestCase

from apps.ai_assistant import worker_service as worker_module
from apps.ai_assistant.worker_service import WorkerService, profile_model_fields
from apps.ai_assistant.models import AgentExecutionRun
from apps.system_settings.models import SystemSettings, default_ai_worker_profiles
from apps.tasks.models import Task


def _resp(status=200, data=None):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = data if data is not None else {}
    return resp


def _profiles(**claude_fields):
    profiles = default_ai_worker_profiles()
    for profile in profiles:
        if profile["id"] == "worker-claude":
            profile.update(claude_fields)
    return profiles


class ProfileValidationTests(TestCase):
    def _put(self, profiles):
        return self.client.put(
            "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"}, data=json.dumps({"ai_worker_profiles": profiles}), content_type="application/json"
        )

    def test_model_fields_are_saved(self):
        resp = self._put(_profiles(model=" opus ", fallback_model="sonnet", reasoning_effort="HIGH"))
        self.assertEqual(resp.status_code, 200, resp.content)
        saved = next(p for p in SystemSettings.get_solo().ai_worker_profiles if p["id"] == "worker-claude")
        self.assertEqual(saved["model"], "opus")
        self.assertEqual(saved["fallback_model"], "sonnet")
        self.assertEqual(saved["reasoning_effort"], "high")

    def test_profiles_without_model_stay_valid(self):
        self.assertEqual(self._put(default_ai_worker_profiles()).status_code, 200)
        self.assertEqual(self._put(_profiles(model="")).status_code, 200)

    def test_two_profiles_with_the_same_adapter_are_allowed(self):
        profiles = _profiles(model="opus")
        profiles.append({**profiles[1], "id": "worker-claude-sonnet", "name": "Claude Sonnet", "model": "sonnet"})
        self.assertEqual(self._put(profiles).status_code, 200)

    def test_invalid_model_names_are_rejected(self):
        for bad in ("-x", "opus; rm -rf /", "a b", "$(id)", "x" * 81):
            resp = self._put(_profiles(model=bad))
            self.assertEqual(resp.status_code, 422, bad)
        self.assertEqual(self._put(_profiles(model="opus", fallback_model="--evil")).status_code, 422)
        self.assertEqual(self._put(_profiles(reasoning_effort="maximal")).status_code, 422)
        self.assertIn("ungültig", json.dumps(self._put(_profiles(model="a b")).json(), ensure_ascii=False))


class ProfileModelFieldsTests(TestCase):
    def test_only_set_fields_are_passed(self):
        self.assertEqual(profile_model_fields({"model": " opus ", "fallback_model": "", "reasoning_effort": None}), {"model": "opus"})
        self.assertEqual(profile_model_fields({"adapter": "claude"}), {})
        self.assertEqual(profile_model_fields(None), {})


@patch.object(worker_module, "JOB_POLL_SECONDS", 0)
class ModelPassThroughTests(TestCase):
    DONE = {"state": "DONE", "outcome": "OK", "success": True, "output": "ok", "exit_code": 0,
            "model": "claude-code-cli · claude-opus-5-5"}

    def setUp(self):
        settings = SystemSettings.get_solo()
        settings.ai_worker_profiles = _profiles(model="opus", fallback_model="sonnet")
        settings.save()

    def _execute(self, capabilities, cli="worker-claude"):
        status = {"is_awake": True, "capabilities": capabilities}
        with patch.object(WorkerService, "get_status", return_value=status), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.post.return_value = _resp(202, self.DONE)
            res = WorkerService().execute_cli(cli, "Hallo", timeout_sec=60)
        return res, req.post.call_args.kwargs["json"]

    def test_model_of_the_profile_goes_to_the_worker(self):
        res, body = self._execute(["jobs", "idle_exit", "model"])
        self.assertEqual(body["cli"], "claude")
        self.assertEqual(body["model"], "opus")
        self.assertEqual(body["fallback_model"], "sonnet")
        self.assertNotIn("reasoning_effort", body)
        # Der Lauf bekommt das Modell, das tatsächlich gearbeitet hat
        self.assertEqual(res["model"], "claude-code-cli · claude-opus-5-5")

    def test_profile_without_model_sends_none(self):
        _, body = self._execute(["jobs", "idle_exit", "model"], cli="worker-agy")
        self.assertNotIn("model", body)
        self.assertNotIn("fallback_model", body)

    def test_old_agent_gets_no_model(self):
        _, body = self._execute(["jobs", "idle_exit"])
        self.assertNotIn("model", body)
        _, body = self._execute([])
        self.assertNotIn("model", body)


class ReadOnlyPassThroughTests(TestCase):
    def test_task_kind_is_sent_on_both_worker_endpoints(self):
        for capabilities in (["read_only", "jobs"], ["read_only"]):
            for kind, read_only in (("PRUEFUNG", True), ("UMSETZUNG", False)):
                with self.subTest(capabilities=capabilities, kind=kind):
                    task = Task.objects.create(title="Aufgabe", task_kind=kind, status="IN_PROGRESS")
                    with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": capabilities}), \
                            patch.object(worker_module, "requests") as req:
                        req.post.return_value = _resp(202, ModelPassThroughTests.DONE)
                        result = WorkerService().execute_cli("claude", "Aufgabe", task=task)
                    self.assertTrue(result["success"], result)
                    self.assertIs(req.post.call_args.kwargs["json"]["read_only"], read_only)

    def test_check_task_cannot_run_on_an_old_agent(self):
        task = Task.objects.create(title="Prüfe", task_kind="PRUEFUNG", status="IN_PROGRESS")
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}), \
                patch.object(worker_module, "requests") as req:
            result = WorkerService().execute_cli("claude", "Prüfe", task=task)
        req.post.assert_not_called()
        self.assertFalse(result["success"])
        self.assertIn("Nur-Lese-Modus", result["error"])


class ModelListTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        cache.clear()

    def test_list_is_fetched_once_and_cached(self):
        status = {"is_awake": True, "capabilities": ["jobs", "model"]}
        agent = {"cli": "agy", "default": "", "error": "", "models": [{"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)"}]}
        with patch.object(WorkerService, "get_status", return_value=status), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.get.return_value = _resp(200, agent)
            first = self.client.get("/api/v1/ai/worker/models?cli=agy").json()
            second = self.client.get("/api/v1/ai/worker/models?cli=agy").json()
            self.assertEqual(req.get.call_count, 1)
            self.client.get("/api/v1/ai/worker/models?cli=agy&refresh=true")
            self.assertEqual(req.get.call_count, 2)
        self.assertEqual(first["models"], [{"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)"}])
        self.assertTrue(first["supported"])
        self.assertEqual(first, second)

    def test_sleeping_worker_is_not_woken_and_not_cached(self):
        with patch.object(WorkerService, "get_status", return_value={"is_awake": False}), \
                patch.object(WorkerService, "wake") as wake, \
                patch.object(worker_module, "requests") as req:
            data = self.client.get("/api/v1/ai/worker/models?cli=claude").json()
        wake.assert_not_called()
        req.get.assert_not_called()
        self.assertFalse(data["supported"])
        self.assertIn("schläft", data["error"])
        self.assertIsNone(cache.get(f"worker_models:{WorkerService().base_url}:claude"))

    def test_old_agent_asks_for_an_update(self):
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["jobs"]}):
            data = self.client.get("/api/v1/ai/worker/models?cli=claude").json()
        self.assertFalse(data["supported"])
        self.assertIn("aktualisieren", data["error"])

    def test_unknown_cli(self):
        data = self.client.get("/api/v1/ai/worker/models?cli=rm").json()
        self.assertEqual(data["models"], [])
        self.assertFalse(data["supported"])


class ProfileTestRunTests(TestCase):
    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "ADMIN"

    def test_test_run_is_started_in_the_background(self):
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            resp = self.client.post("/api/v1/ai/worker/profiles/worker-claude/test", content_type="application/json", HTTP_X_KIKOKON_USER="Morgan")
        data = resp.json()
        self.assertTrue(data["success"], data)
        run = AgentExecutionRun.objects.get(id=data["run_id"])
        self.assertEqual(run.status, "PENDING")
        self.assertIn("Profil testen", run.title)
        self.assertEqual(run.triggered_by, "Morgan")
        self.assertIsNone(run.task)
        # Der Lauf nutzt die Profil-ID, damit das Modell dieses Profils gilt (nicht das erste mit demselben Adapter)
        self.assertEqual(bg.call_args.args[3], "worker-claude")

    def test_unknown_or_disabled_profile_starts_nothing(self):
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            unknown = self.client.post("/api/v1/ai/worker/profiles/gibt-es-nicht/test", content_type="application/json").json()
            # Ein Adaptername ist keine Profil-ID
            adapter = self.client.post("/api/v1/ai/worker/profiles/claude/test", content_type="application/json").json()
            settings = SystemSettings.get_solo()
            settings.ai_worker_profiles = _profiles(enabled=False)
            settings.save()
            disabled = self.client.post("/api/v1/ai/worker/profiles/worker-claude/test", content_type="application/json").json()
        bg.assert_not_called()
        self.assertFalse(unknown["success"])
        self.assertFalse(adapter["success"])
        self.assertFalse(disabled["success"])
        self.assertIn("deaktiviert", disabled["error"])
        self.assertEqual(AgentExecutionRun.objects.count(), 0)
