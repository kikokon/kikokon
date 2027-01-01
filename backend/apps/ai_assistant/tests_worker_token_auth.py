"""Tests für [TW-392] Token-Pflicht für den Worker-Agenten.

Deckt ab:
- Alle Backend-Aufrufstellen (worker_service.py und übrige Worker-Aufrufe) senden Bearer-Token.
- Lokaler Worker-Agent-Server lehnt alle POSTs sowie Job-/Modell-/Worktree-Abfragen ohne/mit falschem
  Token mit 401 ab (konstante Zeit via hmac.compare_digest), lässt /status aber ohne Token zu.
- Eingebundene Preview-Routen prüfen das Token ebenfalls eigenständig (und senden es bei _build_job).
- Ohne konfiguriertes Worker-Token: Warnung, ausschließlich GET /status bleibt erreichbar (TW-461).
- Installationsskript legt die Token-Datei mit Rechten 0600 an, ohne den Wert auszugeben;
  Anleitung beschreibt Reihenfolge Backend vor Worker.
"""
import importlib.util
import io
import json
import os
import stat
import subprocess
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock, skipUnless
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from django.test import SimpleTestCase, TestCase, override_settings

from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.repo_context import build_concept_repo_context
from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.cicd.services import deploy_staging_on_worker, promote_staging_on_worker
from apps.projects import code_map, services_apex, services_container
from apps.tasks.overlap import _call_worker_changes_since
from config.test_sockets import sockets_available

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENT_PATH = REPO_ROOT / "scripts" / "imac-worker" / "imac-worker-agent.py"
PREVIEW_ROUTES_PATH = REPO_ROOT / "scripts" / "imac_worker_preview_routes.py"
INSTALL_AGENT_SCRIPT = REPO_ROOT / "scripts" / "install-worker-agent.sh"
INSTALL_PREVIEW_SCRIPT = REPO_ROOT / "scripts" / "install-worker-preview-routes.sh"
SERVICE_UNIT_PATH = REPO_ROOT / "scripts" / "imac-worker" / "imac-worker-agent.service"
SETUP_DOC_PATH = REPO_ROOT / "docs" / "worker-setup.md"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_response(status_code: int = 200, payload=None):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload if payload is not None else {"success": True}
    resp.raise_for_status.return_value = None
    return resp


class _FakeHandler:
    def __init__(self, path: str, body=None, headers=None):
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        self.path = path
        self.headers = {"Content-Length": str(len(raw)), **(headers or {})}
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.status = None
        self.sent_headers = {}

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.sent_headers[key] = value

    def end_headers(self):
        pass

    def json(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class BackendWorkerTokenHeaderTests(TestCase):
    """Alle Backend-Aufrufe an den Worker senden WORKER_TOKEN als Bearer-Header."""

    TOKEN = "tw-test-worker-secret-0123456789abcdef"
    EXPECTED_AUTH = f"Bearer {TOKEN}"

    def _assert_bearer(self, mock_call, label: str):
        self.assertTrue(mock_call.called, f"{label}: HTTP-Aufruf wurde nicht ausgelöst")
        headers = mock_call.call_args.kwargs.get("headers") or {}
        self.assertEqual(headers.get("Authorization"), self.EXPECTED_AUTH, f"{label}: Bearer-Token fehlt")

    @override_settings(WORKER_TOKEN=TOKEN, WORKER_HOST="worker.test", FORGEJO_BASE_URL="http://forgejo.example.org")
    def test_worker_service_sends_token_on_all_endpoints(self):
        worker = WorkerService()
        worker.base_url = "http://worker.test:8099"

        # 1. GET /status
        with mock.patch("apps.ai_assistant.worker_service.requests.get", return_value=_fake_response(200, {
            "is_awake": True, "agent_version": "1", "host": "", "mac": "", "claude_installed": True,
        })) as m_get:
            res = worker.get_status()
            self.assertTrue(res["is_awake"])
            self._assert_bearer(m_get, "get_status")

        # 2. POST /sleep
        with (
            mock.patch.object(worker, "get_status", return_value={"is_awake": True, "capabilities": ["cli_versions"]}),
            mock.patch("apps.ai_assistant.worker_service.requests.post", return_value=_fake_response(200, {"success": True})) as m_post,
        ):
            res = worker.sleep()
            self.assertTrue(res["success"])
            self._assert_bearer(m_post, "sleep")

        # 3. POST /repo/ensure
        with mock.patch("apps.ai_assistant.worker_service.requests.post", return_value=_fake_response(200, {"success": True})) as m_post:
            worker.ensure_repo("http://forgejo.example.org/team/repo.git", "/srv/repos/demo")
            self._assert_bearer(m_post, "ensure_repo")

        # 4. POST /execute (Fallback-Weg ohne jobs-Capability)
        with (
            mock.patch("apps.ai_assistant.worker_service.check_ai_execution_guard", return_value=None),
            mock.patch.object(worker, "resolve_cli_profile", return_value=({"id": "claude", "adapter": "claude"}, "claude", None)),
            mock.patch.object(worker, "get_status", return_value={"is_awake": True, "agent_reachable": True, "capabilities": []}),
            mock.patch("apps.ai_assistant.attachments.collect_ai_attachments", return_value=[]),
            mock.patch("apps.ai_assistant.worker_service.PromptLog.objects.create"),
            mock.patch("apps.ai_assistant.worker_service.requests.post", return_value=_fake_response(200, {"success": True, "output": "ok"})) as m_post,
        ):
            res = worker.execute_cli(cli="claude", prompt="hi", auto_wake=False)
            self.assertTrue(res["success"])
            self._assert_bearer(m_post, "execute_cli (/execute)")

        # 5. GET /models
        with (
            mock.patch.object(worker, "get_status", return_value={"is_awake": True, "capabilities": ["model"]}),
            mock.patch("apps.ai_assistant.worker_service.requests.get", return_value=_fake_response(200, {"models": [{"id": "opus", "label": "Opus"}]})) as m_get,
        ):
            res = worker.list_models("claude", refresh=True)
            self.assertTrue(res["supported"])
            self._assert_bearer(m_get, "list_models")

        # 6. POST /jobs
        with mock.patch("apps.ai_assistant.worker_service.requests.post", return_value=_fake_response(202, {"state": "RUNNING", "job_id": "j1"})) as m_post:
            res = worker.start_job({"cli": "claude", "prompt": "hi"})
            self.assertEqual(res["state"], "RUNNING")
            self._assert_bearer(m_post, "start_job")

        # 7. GET /jobs/{id}
        with mock.patch("apps.ai_assistant.worker_service.requests.get", return_value=_fake_response(200, {"state": "DONE", "success": True, "output": "ok"})) as m_get:
            res = worker.wait_for_job("job-12345678", timeout_sec=10)
            self.assertEqual(res["state"], "DONE")
            self._assert_bearer(m_get, "wait_for_job")

        # 8. POST /design/render
        with (
            mock.patch.object(worker, "get_status", return_value={"is_awake": True, "agent_reachable": True}),
            mock.patch("apps.ai_assistant.worker_service.requests.post", return_value=_fake_response(200, {"success": True, "png_b64": "AA=="})) as m_post,
        ):
            res = worker.render_design_html(html="<h1>Test</h1>", auto_wake=False)
            self.assertTrue(res["success"])
            self._assert_bearer(m_post, "render_design_html")

    @override_settings(WORKER_TOKEN=TOKEN, WORKER_HOST="worker.test")
    def test_wait_for_job_fails_fast_on_401(self):
        worker = WorkerService()
        worker.base_url = "http://worker.test:8099"
        with (
            mock.patch("apps.ai_assistant.worker_service.JOB_POLL_SECONDS", 0),
            mock.patch("apps.ai_assistant.worker_service.JOB_RESULT_GRACE_SECONDS", 0),
            mock.patch("apps.ai_assistant.worker_service.requests.get", return_value=_fake_response(401, {"error": "Unauthorized"})) as m_get,
        ):
            res = worker.wait_for_job("job-12345678", timeout_sec=0.05)
        self.assertEqual(m_get.call_count, 1)
        self.assertEqual(res["state"], "DONE")
        self.assertFalse(res["success"])
        self.assertIn("401", res["error"])

    @override_settings(WORKER_TOKEN="")
    def test_no_authorization_header_when_token_unset(self):
        with mock.patch.dict(os.environ, {"WORKER_TOKEN": ""}, clear=False):
            worker = WorkerService()
            self.assertNotIn("Authorization", worker.auth_headers())
            # TW-505: nur noch der KIKokon-Header, kein alter Header mehr parallel.
            self.assertEqual(worker.auth_headers(), {"X-KIKokon-Worker-Protocol": "1"})

    @override_settings(
        WORKER_TOKEN=TOKEN,
        WORKER_HOST="worker.test",
        DEPLOY_ALLOWED_HOSTS=["worker.test", "192.0.2.183"],
        REGISTRY_BASE_URL="http://registry.test:3030",
        REGISTRY_NAMESPACE="team",
    )
    def test_other_backend_worker_callers_send_token(self):
        # 1. sandbox_service._call_remote_worktree
        with mock.patch("apps.ai_assistant.sandbox_service.requests.post", return_value=_fake_response(200, {"supported": True, "success": True})) as m_post:
            TaskWorktreeService()._call_remote_worktree("status", {"repo_path": "/home/runner/repos/demo"})
            self._assert_bearer(m_post, "sandbox_service._call_remote_worktree")

        # 2. sandbox_service.repo_health
        with (
            mock.patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}),
            mock.patch("apps.ai_assistant.sandbox_service.requests.post", return_value=_fake_response(200, {"supported": True})) as m_post,
        ):
            TaskWorktreeService().repo_health("/home/runner/repos/demo")
            self._assert_bearer(m_post, "sandbox_service.repo_health")

        # 3. repo_context (/repo/file-tree und /repo/read-files)
        project = SimpleNamespace(repo_path="/home/runner/repos/demo", git_url="")
        thread = SimpleNamespace(project=project, title="Auth", description="Token")
        tree_resp = _fake_response(200, {"success": True, "commit_sha": "a" * 40, "files": [{"path": "backend/config/auth.py"}]})
        read_resp = _fake_response(200, {"success": True, "files": [{"path": "backend/config/auth.py", "content": "x = 1"}]})
        with (
            mock.patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}),
            mock.patch("apps.ai_assistant.repo_context.requests.post", side_effect=[tree_resp, read_resp]) as m_post,
        ):
            build_concept_repo_context(thread, "auth")
            self.assertEqual(m_post.call_count, 2)
            for idx, call in enumerate(m_post.call_args_list):
                headers = call.kwargs.get("headers") or {}
                self.assertEqual(headers.get("Authorization"), self.EXPECTED_AUTH, f"repo_context call #{idx + 1}")

        # 4. projects.code_map._scan_via_worker
        with (
            mock.patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}),
            mock.patch("requests.post", return_value=_fake_response(200, {"success": True, "files": []})) as m_post,
        ):
            code_map._scan_via_worker("/home/runner/repos/demo", 100)
            self._assert_bearer(m_post, "code_map._scan_via_worker")

        # 5. projects.services_apex._worker_post
        fake_worker = SimpleNamespace(
            base_url="http://worker.test:8099",
            get_status=lambda timeout=1.5: {"is_awake": True, "capabilities": ["apex", "container_tests"]},
        )
        with mock.patch("apps.projects.services_apex.requests.post", return_value=_fake_response(200, {"success": True})) as m_post:
            services_apex._worker_post("/apex/ping", {"source_dir": "apex"}, timeout=10, worker=fake_worker)
            self._assert_bearer(m_post, "services_apex._worker_post")

        # 6. projects.services_container._worker_post
        with mock.patch("apps.projects.services_container.requests.post", return_value=_fake_response(200, {"success": True})) as m_post:
            services_container._worker_post("/container/smoke", {"base_url": "http://x"}, timeout=10, worker=fake_worker)
            self._assert_bearer(m_post, "services_container._worker_post")

        # 7. cicd.services.deploy_staging_on_worker
        with mock.patch("apps.cicd.services.requests.post", return_value=_fake_response(200, {"success": True})) as m_post:
            deploy_staging_on_worker(worker=fake_worker)
            self._assert_bearer(m_post, "cicd.deploy_staging_on_worker")

        # 8. cicd.services.promote_staging_on_worker
        with mock.patch("apps.cicd.services.requests.post", return_value=_fake_response(200, {"success": True})) as m_post:
            promote_staging_on_worker(worker=fake_worker)
            self._assert_bearer(m_post, "cicd.promote_staging_on_worker")

        # 9. tasks.overlap._call_worker_changes_since
        with (
            mock.patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}),
            mock.patch("requests.post", return_value=_fake_response(200, {"success": True, "files": []})) as m_post,
        ):
            _call_worker_changes_since("/home/runner/repos/demo", "a" * 40)
            self._assert_bearer(m_post, "overlap._call_worker_changes_since")


class VerifyRunsWorkerTokenTest(TestCase):
    """verify_runs.reconcile sendet WORKER_TOKEN bei GET /jobs/{id}."""

    @override_settings(WORKER_TOKEN="verify-run-token-123", WORKER_HOST="worker.test")
    def test_verify_runs_reconcile_sends_bearer_token(self):
        from datetime import timedelta
        from django.utils import timezone
        from apps.ai_assistant.models import VerifyRun
        from apps.ai_assistant.verify_runs import reconcile
        from apps.projects.models import Project
        from apps.tasks.models import Task

        project = Project.objects.create(name="P")
        task = Task.objects.create(project=project, title="T")
        old = timezone.now() - timedelta(minutes=10)
        run = VerifyRun.objects.create(
            task=task,
            head_sha="a" * 40,
            job_id="verify-job-1234",
            state="RUNNING",
            heartbeat_at=old,
        )
        VerifyRun.objects.filter(pk=run.pk).update(created_at=old, heartbeat_at=old)
        run.refresh_from_db()

        with mock.patch("requests.get", return_value=_fake_response(200, {"state": "RUNNING"})) as m_get:
            reconcile(run)
        self.assertTrue(m_get.called)
        headers = m_get.call_args.kwargs.get("headers") or {}
        self.assertEqual(headers.get("Authorization"), "Bearer verify-run-token-123")


@skipUnless(AGENT_PATH.exists() and PREVIEW_ROUTES_PATH.exists(), "scripts/ nicht vorhanden")
@skipUnless(sockets_available(), "Lokale TCP-Server in der Sandbox gesperrt")
class WorkerAgentHttpServerAuthTests(SimpleTestCase):
    """Tests mit echtem lokalem HTTP-Server für imac-worker-agent.py und imac_worker_preview_routes.py."""

    TOKEN = "super-geheimer-worker-token-9876543210"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.token_file = self.tmp_dir / "worker-token"
        self.token_file.write_text(self.TOKEN + "\n", encoding="utf-8")
        os.chmod(self.token_file, 0o600)

        self.agent = _load_module("worker_agent_auth_test", AGENT_PATH)
        self.preview = _load_module("imac_worker_preview_routes_auth_test", PREVIEW_ROUTES_PATH)
        self.agent._tw_preview_routes = self.preview
        self.agent.JOBS_DIR = self.tmp_dir / "jobs"
        self.agent.JOBS_DIR.mkdir(parents=True, exist_ok=True)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.agent.WorkerHandler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _request(self, method: str, path: str, body=None, token=None, raw_auth=None):
        headers = {}
        if raw_auth is not None:
            headers["Authorization"] = raw_auth
        elif token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_status_works_without_token_and_returns_state(self):
        env = {"WORKER_TOKEN": "", "WORKER_TOKEN_FILE": str(self.token_file)}
        with mock.patch.dict(os.environ, env, clear=False):
            status, payload = self._request("GET", "/status")
        self.assertEqual(status, 200)
        self.assertTrue(payload["is_awake"])
        self.assertIn("agent_version", payload)
        self.assertNotIn("token", json.dumps(payload).lower())

    def test_status_names_a_rejected_token_and_stays_complete(self):
        """TW-857: Nur so erkennt KIKokon am Python-Worker ein falsches Token."""
        with mock.patch.dict(os.environ, {"WORKER_TOKEN": "test-nur-lokal"}, clear=False):
            full = self._request("GET", "/status", token="test-nur-lokal")[1]
            wrong = self._request("GET", "/status", token="falsch")[1]
        self.assertNotIn("authorized", full)
        self.assertIs(wrong["authorized"], False)
        self.assertIn("agent_version", wrong)

    def test_status_prefix_bypass_is_rejected_without_token(self):
        env = {"WORKER_TOKEN": "", "WORKER_TOKEN_FILE": str(self.token_file)}
        with mock.patch.dict(os.environ, env, clear=False):
            status, _ = self._request("GET", "/status-extra")
            self.assertEqual(status, 401)
            status, _ = self._request("GET", "/status/jobs/12345678")
            self.assertEqual(status, 401)

    def test_post_and_job_and_worktree_endpoints_reject_missing_or_wrong_token(self):
        env = {"WORKER_TOKEN": "", "WORKER_TOKEN_FILE": str(self.token_file)}
        post_paths = [
            "/sleep",
            "/repo/ensure",
            "/repo/handbook-base",
            "/worktree/status",
            "/worktree/prepare",
            "/worktree/handbook",
            "/worktree/preview/status",
            "/staging/deploy",
            "/jobs",
            "/execute",
            "/unknown-route",
        ]
        get_paths = [
            "/jobs/abcdef12",
            "/models?cli=claude",
            "/worktree/status",
        ]
        with mock.patch.dict(os.environ, env, clear=False):
            for path in post_paths:
                code_missing, _ = self._request("POST", path, body={})
                self.assertEqual(code_missing, 401, f"POST {path} ohne Token muss 401 liefern")
                code_wrong, _ = self._request("POST", path, body={}, token="falscher-token")
                self.assertEqual(code_wrong, 401, f"POST {path} mit falschem Token muss 401 liefern")
                code_scheme, _ = self._request("POST", path, body={}, raw_auth=f"Basic {self.TOKEN}")
                self.assertEqual(code_scheme, 401, f"POST {path} mit falschem Schema muss 401 liefern")
            for path in get_paths:
                code_missing, _ = self._request("GET", path)
                self.assertEqual(code_missing, 401, f"GET {path} ohne Token muss 401 liefern")
                code_wrong, _ = self._request("GET", path, token="falscher-token")
                self.assertEqual(code_wrong, 401, f"GET {path} mit falschem Token muss 401 liefern")

    def test_valid_token_allows_sleep_jobs_and_preview_routes(self):
        env = {"WORKER_TOKEN": "", "WORKER_TOKEN_FILE": str(self.token_file)}
        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch.object(self.agent, "touch_pi_arp"),
            mock.patch.object(self.agent.subprocess, "Popen") as m_popen,
            mock.patch.object(
                self.preview._preview_slots,
                "get_preview_status",
                return_value={"supported": True, "success": True, "running": False, "slots": []},
            ),
        ):
            # Sleep klappt mit gültigem Token (Wake/Sleep aus ThreadWeaver)
            code, data = self._request("POST", "/sleep", body={}, token=self.TOKEN)
            self.assertEqual(code, 200)
            self.assertTrue(data["success"])
            self.assertTrue(m_popen.called)

            # Preview-Route klappt mit gültigem Token
            code, data = self._request("POST", "/worktree/preview/status", body={}, token=self.TOKEN)
            self.assertEqual(code, 200)
            self.assertTrue(data["success"])

            # Job-Abfrage klappt mit gültigem Token (404 statt 401 für unbekannte ID)
            code, _ = self._request("GET", "/jobs/abcdef12", token=self.TOKEN)
            self.assertEqual(code, 404)

    def test_constant_time_comparison_is_used(self):
        env = {"WORKER_TOKEN": self.TOKEN, "WORKER_TOKEN_FILE": ""}
        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch.object(self.agent.hmac, "compare_digest", wraps=self.agent.hmac.compare_digest) as m_cmp,
        ):
            code, _ = self._request("GET", "/jobs/abcdef12", token=self.TOKEN)
            self.assertEqual(code, 404)
            self.assertTrue(m_cmp.called, "Agent muss hmac.compare_digest für den Token-Vergleich verwenden")

    def test_preview_routes_standalone_reject_without_token_and_accept_valid(self):
        env = {"WORKER_TOKEN": "", "WORKER_TOKEN_FILE": str(self.token_file)}
        with mock.patch.dict(os.environ, env, clear=False):
            unauth = _FakeHandler("/worktree/preview/status", {})
            self.assertTrue(self.preview.handle_post(unauth))
            self.assertEqual(unauth.status, 401)

            wrong = _FakeHandler("/worktree/preview/status", {}, headers={"Authorization": "Bearer wrong"})
            self.assertTrue(self.preview.handle_post(wrong))
            self.assertEqual(wrong.status, 401)

            with mock.patch.object(
                self.preview._preview_slots,
                "get_preview_status",
                return_value={"supported": True, "success": True, "running": False, "slots": []},
            ):
                valid = _FakeHandler("/worktree/preview/status", {}, headers={"Authorization": f"Bearer {self.TOKEN}"})
                self.assertTrue(self.preview.handle_post(valid))
                self.assertEqual(valid.status, 200)

    def test_preview_routes_internal_build_job_sends_token(self):
        env = {"WORKER_TOKEN": "", "WORKER_TOKEN_FILE": str(self.token_file), "WORKER_PORT": str(self.port)}
        captured = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"state":"RUNNING"}'

        def fake_urlopen(req, timeout=5):
            captured.append(req.get_header("Authorization"))
            return _Resp()

        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch.object(self.preview.urllib.request, "urlopen", side_effect=fake_urlopen),
        ):
            self.preview._build_job("a" * 32)
            self.preview._build_job("a" * 32, {"cli": "verify"})
        self.assertEqual(captured, [f"Bearer {self.TOKEN}", f"Bearer {self.TOKEN}"])


@skipUnless(AGENT_PATH.exists() and PREVIEW_ROUTES_PATH.exists(), "scripts/ nicht vorhanden")
class WorkerMissingTokenTests(SimpleTestCase):
    def setUp(self):
        self.agent = _load_module("worker_agent_missing_token_test", AGENT_PATH)
        self.preview = _load_module("imac_worker_preview_missing_token_test", PREVIEW_ROUTES_PATH)
        self.agent._tw_preview_routes = self.preview
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.token_file = Path(tmp.name) / "worker-token"
        env = mock.patch.dict(os.environ, {"WORKER_TOKEN": "", "WORKER_TOKEN_FILE": str(self.token_file)})
        env.start()
        self.addCleanup(env.stop)

    def test_unconfigured_token_warns_and_rejects_protected_requests(self):
        with (
            mock.patch("sys.stdout", io.StringIO()) as buf,
            mock.patch.object(self.agent, "build_status_payload", return_value={"is_awake": True}),
            mock.patch.object(self.agent, "job_view", return_value=None) as job_view,
            mock.patch.object(self.agent, "touch_pi_arp") as touch_pi,
            mock.patch.object(self.agent.subprocess, "Popen") as popen,
        ):
            for file_exists in (False, True):
                if file_exists:
                    self.token_file.write_text(" \n", encoding="utf-8")
                    self.token_file.chmod(0o600)
                for method, path, expected in (
                    ("GET", "/status", 200), ("GET", "/jobs/abcdef12", 401),
                    ("POST", "/sleep", 401), ("POST", "/status", 401),
                ):
                    for headers in ({}, {"Authorization": "Bearer arbitrary-token"}):
                        with self.subTest(file_exists=file_exists, method=method, path=path, headers=headers):
                            handler = object.__new__(self.agent.WorkerHandler)
                            handler.path = path
                            handler.headers = headers
                            handler._send_json = mock.Mock()
                            getattr(handler, f"do_{method}")()
                            self.assertEqual(handler._send_json.call_args.args[0], expected)
            job_view.assert_not_called()
            touch_pi.assert_not_called()
            popen.assert_not_called()
        self.assertIn("WARNUNG", buf.getvalue().upper())

    def test_preview_routes_standalone_reject_unconfigured_token(self):
        with mock.patch.object(self.preview, "dispatch", return_value=(200, {})) as dispatch:
            for headers in ({}, {"Authorization": "Bearer arbitrary-token"}):
                handler = _FakeHandler("/worktree/preview/status", {}, headers=headers)
                self.assertTrue(self.preview.handle_post(handler))
                self.assertEqual(handler.status, 401)
            dispatch.assert_not_called()


@skipUnless(INSTALL_AGENT_SCRIPT.exists() and SETUP_DOC_PATH.exists(), "scripts/ oder docs/ nicht vorhanden")
class WorkerTokenInstallAndDocsTests(SimpleTestCase):
    """Prüft Installationsskript (Token-Datei 0600, keine Ausgabe des Werts), Service-Unit und Doku."""

    def test_install_script_creates_600_token_file_without_printing_value(self):
        script_text = INSTALL_AGENT_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("WORKER_TOKEN", script_text)
        self.assertIn("0600", script_text)

        # Funktion aus dem Skript isoliert im Temp-Verzeichnis testen (ohne systemd/Agent-Neustart)
        with tempfile.TemporaryDirectory() as tmp:
            token_path = Path(tmp) / "cfg" / "worker-token"
            # 1) Automatische Erzeugung ohne vorgegebenen Token
            cmd = (
                f'TOKEN_FILE="{token_path}" bash -c \''
                f'set -euo pipefail; '
                f'source "{INSTALL_AGENT_SCRIPT}" --source-only; '
                f'ensure_worker_token_file\''
            )
            res = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"stderr={res.stderr} stdout={res.stdout}")
            self.assertTrue(token_path.is_file())
            generated = token_path.read_text(encoding="utf-8").strip()
            self.assertGreaterEqual(len(generated), 32)
            self.assertEqual(stat.S_IMODE(token_path.stat().st_mode), 0o600)
            self.assertNotIn(generated, res.stdout)
            self.assertNotIn(generated, res.stderr)

            # 2) Idempotenter zweiter Lauf behält bestehenden Token bei und gibt ihn nicht aus
            res2 = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, check=False)
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertEqual(token_path.read_text(encoding="utf-8").strip(), generated)
            self.assertNotIn(generated, res2.stdout)
            self.assertNotIn(generated, res2.stderr)

            # 3) Explizit übergebenes WORKER_TOKEN wird mit 0600 geschrieben und nicht ausgegeben
            explicit = "explicit-secret-token-value-1234567890"
            env = {**os.environ, "WORKER_TOKEN": explicit}
            res3 = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(res3.returncode, 0, res3.stderr)
            self.assertEqual(token_path.read_text(encoding="utf-8").strip(), explicit)
            self.assertEqual(stat.S_IMODE(token_path.stat().st_mode), 0o600)
            self.assertNotIn(explicit, res3.stdout)
            self.assertNotIn(explicit, res3.stderr)

    def test_systemd_unit_and_docs_cover_token_and_rollout_order(self):
        unit = SERVICE_UNIT_PATH.read_text(encoding="utf-8")
        self.assertIn("WORKER_TOKEN_FILE", unit)

        doc = SETUP_DOC_PATH.read_text(encoding="utf-8")
        self.assertIn("WORKER_TOKEN", doc)
        self.assertIn("600", doc)
        self.assertIn("Backend", doc)
        self.assertIn("Worker", doc)
        # Reihenfolge Backend vor Worker explizit beschrieben
        self.assertRegex(doc, r"Backend.*vor.*Worker")
