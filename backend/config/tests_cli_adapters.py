"""TW-571: Die CLI-Adapter der Worker-Profile stehen an einer Stelle (config/cli_adapters.py), inkl. OpenCode."""
import ast
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from config.test_client import ApiReader
from django.test import TestCase

from apps.ai_assistant import worker_service as worker_module
from apps.ai_assistant.worker_service import WorkerService
from apps.system_settings.models import SystemSettings, default_ai_worker_profiles
from config.cli_adapters import CLI_ADAPTER_IDS, CLI_ADAPTER_ALIASES

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_SRC = BACKEND_DIR.parent / "frontend" / "src"
CENTRAL_FILE = BACKEND_DIR / "config" / "cli_adapters.py"

OPENCODE_PROFILE = {
    "id": "worker-opencode", "name": "OpenCode", "kind": "CLI", "target": "Worker", "adapter": "opencode",
    "enabled": True, "purposes": ["IMPLEMENTATION", "CODE_REVIEW", "CUSTOM"], "model": "anthropic/claude-sonnet-5-5",
}
DONE = {"state": "DONE", "outcome": "OK", "success": True, "output": "ok", "exit_code": 0, "model": "opencode"}


def _resp(status=200, data=None):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = data if data is not None else {}
    return resp


def _hardwired_lists(source: str) -> list[int]:
    """Zeilen mit Literalen (Tupel/Liste/Menge/Dict-Schlüssel), die nur aus CLI-Kennungen bestehen (mind. 3)."""
    known = set(CLI_ADAPTER_IDS) | set(CLI_ADAPTER_ALIASES)
    hits = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            elements = node.elts
        elif isinstance(node, ast.Dict):
            elements = [k for k in node.keys if k is not None]
        else:
            continue
        values = [e.value for e in elements if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if len(values) == len(elements) and len(set(values) & set(CLI_ADAPTER_IDS)) >= 3 and set(values) <= known:
            hits.append(node.lineno)
    return hits


class SingleSourceTests(TestCase):
    client_class = ApiReader

    def test_opencode_is_a_known_adapter(self):
        for adapter in ("agy", "claude", "gemini", "codex", "opencode"):
            self.assertIn(adapter, CLI_ADAPTER_IDS)

    def test_no_other_hardwired_cli_list_in_the_backend(self):
        offenders = []
        for path in (BACKEND_DIR / "apps").rglob("*.py"):
            if "migrations" in path.parts or path.name.startswith("tests"):
                continue
            for line in _hardwired_lists(path.read_text(encoding="utf-8")):
                offenders.append(f"{path.relative_to(BACKEND_DIR)}:{line}")
        for path in (BACKEND_DIR / "config").glob("*.py"):
            if path == CENTRAL_FILE or path.name.startswith("tests"):
                continue
            for line in _hardwired_lists(path.read_text(encoding="utf-8")):
                offenders.append(f"{path.relative_to(BACKEND_DIR)}:{line}")
        self.assertEqual(offenders, [], "Fest verdrahtete CLI-Liste außerhalb von config/cli_adapters.py")

    def test_settings_page_has_no_own_adapter_list(self):
        if not FRONTEND_SRC.exists():
            self.skipTest("Frontend nicht im Checkout")
        areas = sorted((FRONTEND_SRC / "components" / "settings").glob("*.ts*"))
        self.assertIn("WorkerSettings.tsx", [path.name for path in areas])
        for path in [FRONTEND_SRC / "pages" / "SettingsPage.tsx", *areas]:
            with self.subTest(path=path.name):
                source = path.read_text(encoding="utf-8")
                self.assertFalse("AI_CLI_ADAPTER_OPTIONS = [" in source, f"{path.name} hat eine eigene Adapterliste")
                self.assertFalse("value: 'codex'" in source, f"{path.name} hat eine eigene Adapterliste")

    def test_adapters_endpoint_lists_the_central_adapters(self):
        resp = self.client.get("/api/v1/ai/worker/adapters")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        self.assertEqual([a["value"] for a in data], list(CLI_ADAPTER_IDS))
        opencode = next(a for a in data if a["value"] == "opencode")
        self.assertEqual(opencode["label"], "OpenCode CLI")
        self.assertEqual(opencode["required_capability"], "opencode")


class OpenCodeProfileTests(TestCase):
    def setUp(self):
        cache.clear()
        settings = SystemSettings.get_solo()
        settings.ai_worker_profiles = default_ai_worker_profiles() + [dict(OPENCODE_PROFILE)]
        settings.save()

    def _put(self, profiles):
        return self.client.put(
            "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"},
            data=json.dumps({"ai_worker_profiles": profiles}), content_type="application/json",
        )

    def test_opencode_profile_can_be_saved_with_model(self):
        resp = self._put(default_ai_worker_profiles() + [dict(OPENCODE_PROFILE)])
        self.assertEqual(resp.status_code, 200, resp.content)
        saved = next(p for p in SystemSettings.get_solo().ai_worker_profiles if p["id"] == "worker-opencode")
        self.assertEqual(saved["adapter"], "opencode")
        self.assertEqual(saved["model"], "anthropic/claude-sonnet-5-5")

    def test_unknown_adapter_is_still_rejected(self):
        bad = dict(OPENCODE_PROFILE, adapter="evilcli")
        self.assertEqual(self._put(default_ai_worker_profiles() + [bad]).status_code, 422)

    def test_opencode_profile_is_selectable_for_runs(self):
        ids = [p["id"] for p in WorkerService().list_cli_profiles("IMPLEMENTATION")]
        self.assertIn("worker-opencode", ids)
        profile, adapter, error = WorkerService().resolve_cli_profile("worker-opencode", "IMPLEMENTATION")
        self.assertIsNone(error)
        self.assertEqual(adapter, "opencode")

    def test_overlap_analysis_accepts_opencode_profiles(self):
        from apps.tasks.overlap import cli_profiles

        settings = SystemSettings.get_solo()
        settings.ai_worker_profiles = [dict(OPENCODE_PROFILE, purposes=["ANALYSIS"])]
        settings.save()
        self.assertEqual([p["id"] for p in cli_profiles()], ["worker-opencode"])

    def _execute(self, capabilities, cli="worker-opencode"):
        status = {"is_awake": True, "capabilities": capabilities}
        with patch.object(WorkerService, "get_status", return_value=status), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.post.return_value = _resp(202, DONE)
            res = WorkerService().execute_cli(cli, "Hallo", timeout_sec=60)
        return res, req

    def test_backend_sends_cli_opencode_with_model(self):
        res, req = self._execute(["jobs", "model", "opencode"])
        self.assertTrue(res["success"], res)
        body = req.post.call_args.kwargs["json"]
        self.assertEqual(body["cli"], "opencode")
        self.assertEqual(body["model"], "anthropic/claude-sonnet-5-5")

    def test_run_is_refused_when_worker_lacks_opencode(self):
        res, req = self._execute(["jobs", "model", "codex"])
        req.post.assert_not_called()
        self.assertFalse(res["success"])
        self.assertIn("OpenCode", res["error"])
        self.assertIn("nicht", res["error"])

    def test_existing_adapters_need_no_capability(self):
        for cli in ("worker-claude", "worker-agy", "worker-codex", "worker-gemini", "imac-claude"):
            with self.subTest(cli=cli):
                res, req = self._execute(["jobs"], cli=cli)
                self.assertTrue(res["success"], res)
                req.post.assert_called()

    def test_model_list_is_requested_for_opencode(self):
        status = {"is_awake": True, "capabilities": ["model", "opencode"]}
        with patch.object(WorkerService, "get_status", return_value=status), \
                patch.object(worker_module, "requests") as req:
            req.get.return_value = _resp(200, {"models": [{"id": "anthropic/x"}], "default": "anthropic/x"})
            res = WorkerService().list_models("opencode")
        self.assertTrue(res["supported"], res)
        self.assertEqual(req.get.call_args.kwargs["params"], {"cli": "opencode"})


class WorkerStatusOpenCodeTests(TestCase):
    client_class = ApiReader

    BASE = {"is_awake": True, "host": "worker.example.org", "mac": ""}

    def test_status_passes_opencode_fields_through(self):
        reported = {"capabilities": ["jobs", "opencode", "cancel"], "opencode_installed": True, "opencode_version": "1.2.3"}
        with patch.object(WorkerService, "get_status", return_value={**self.BASE, **reported}):
            resp = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        self.assertIs(data["opencode_installed"], True)
        self.assertEqual(data["opencode_version"], "1.2.3")
        self.assertIn("opencode", data["capabilities"])

    def test_status_without_opencode_defaults_to_not_installed(self):
        with patch.object(WorkerService, "get_status", return_value=dict(self.BASE)):
            data = self.client.get("/api/v1/ai/worker/status").json()
        self.assertIs(data["opencode_installed"], False)
        self.assertEqual(data["opencode_version"], "")
