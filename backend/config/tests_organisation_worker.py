"""TW-760: Worker im Profil „organisation“ nur mit eigenem Schalter, Token und freigegebener Adresse."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest import skipUnless
from unittest.mock import patch

import yaml
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase, override_settings

from apps.ai_assistant import release_automation
from apps.ai_assistant.models import Worker
from apps.ai_assistant.worker_service import WorkerService
from apps.system_settings.models import SystemSettings
from config.profiles import load_config, validate_startup_config
from config.test_sockets import sockets_available
from config.tests_organisation_profile import BACKEND_DIR, REPO_ROOT, VALID_API_TOKEN, _valid_org_env

SWITCH = "ORGANISATION_WORKER_ENABLED"
WORKER_TOKEN = "org-worker-token-with-at-least-32-random-chars-2026"
OWN_TOKEN = "org-second-token-with-at-least-32-random-chars-2026"
ADDRESS = "https://worker.example.org:8099"

# Migriert eine leere Datenbank, trägt einen zweiten Worker ein und startet über die API einen Lauf.
USE_WORKER = """
import json, os, time
import django
django.setup()
from django.conf import settings
from django.core.management import call_command
from django.test import Client

assert settings.CLI_WORKER_ENABLED is True
assert (settings.WOL_ENABLED, settings.AUTO_MERGE_ENABLED, settings.STRICT_AUTH) == (False, False, True)
call_command("migrate", verbosity=0)
client = Client(headers={"Host": "threadweaver.example.org", "Authorization": "Bearer " + os.environ["KIKOKON_API_TOKEN"]})

def call(method, path, data=None):
    response = client.generic(method, "/api/v1" + path, json.dumps(data or {}), content_type="application/json", secure=True)
    return response.status_code, response.json()

result = {"health": call("GET", "/health")[0], "status": call("GET", "/ai/worker/status")[1]["agent_reachable"]}
code, worker = call("POST", "/workers", {
    "name": "Zweiter", "address": os.environ["WORKER_ALLOWED_URLS"], "token": os.environ["PROBE_TOKEN"]})
result["created"] = code
result["second_status"] = call("GET", "/ai/worker/status?worker_id=%s" % worker["id"])[1]["agent_reachable"]
code, started = call("POST", "/ai/worker/profiles/worker-claude/test")
result["start"] = code
deadline = time.time() + 60
while time.time() < deadline:
    run = call("GET", "/ai/runs/" + started["run_id"])[1]
    if run["status"] != "PENDING":
        break
    time.sleep(0.2)
result["run"] = run["status"]
result["wake"] = call("POST", "/ai/worker/wake")[0]
print("ERGEBNIS " + json.dumps(result))
"""


def _worker_env(testcase, **overrides) -> dict[str, str]:
    return _valid_org_env(testcase, **{
        SWITCH: "true", "WORKER_TOKEN": WORKER_TOKEN, "WORKER_ALLOWED_URLS": ADDRESS, **overrides,
    })


def _run_python(env: dict[str, str], code: str) -> subprocess.CompletedProcess:
    # SYSTEMROOT und TEMP braucht Python nur unter Windows.
    system = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "TEMP") if key in os.environ}
    with tempfile.TemporaryDirectory() as directory:
        return subprocess.run(
            [sys.executable, "-c", code], cwd=BACKEND_DIR, capture_output=True, encoding="utf-8", timeout=300,
            env={**system, "KIKOKON_DATA_DIR": directory, "PYTHONIOENCODING": "utf-8",
                 "DJANGO_SETTINGS_MODULE": "config.settings", **env},
        )


class _FakeWorker(BaseHTTPRequestHandler):
    def _answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        known = self.headers.get("Authorization") in (f"Bearer {WORKER_TOKEN}", f"Bearer {OWN_TOKEN}")
        # Wie der Rust-Worker mit API-Schlüssel, sonst lehnt das Profil den KI-Lauf ab (TW-820).
        body = {"/status": {"is_awake": True, "host": "worker", "mac": "", "capabilities": ["claude"], "claude_installed": True,
                            "claude_authenticated": False, "claude_auth_info": "", "codex_installed": False,
                            "agy_installed": False, "gemini_installed": False},
                "/execute": {"success": True, "output": "ok"}}.get(self.path, {})
        raw = json.dumps(body if known else {"error": "Token fehlt"}).encode()
        self.send_response(200 if known else 401)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = _answer

    def log_message(self, *args):
        pass


class OrganisationWorkerStartupTests(SimpleTestCase):
    def _errors(self, env: dict[str, str]) -> str:
        with self.assertRaises(ImproperlyConfigured) as caught:
            validate_startup_config(load_config(environ=env), environ=env)
        return str(caught.exception)

    def test_worker_without_switch_is_rejected_even_with_token_and_address(self):
        env = _worker_env(self, CLI_WORKER_ENABLED="true", **{SWITCH: None})
        message = self._errors(env)
        self.assertIn("CLI_WORKER_ENABLED", message)
        self.assertIn(SWITCH, message)
        result = _run_python(env, "import django; django.setup()")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)
        self.assertIn("CLI_WORKER_ENABLED", result.stderr)

    def test_default_stays_off(self):
        for value in (None, "", "false"):
            with self.subTest(value=value):
                config = load_config(environ=_worker_env(self, **{SWITCH: value}))
                validate_startup_config(config)
                self.assertFalse(config.has_capability("CLI_WORKER_ENABLED"))

    def test_explicitly_disabled_worker_wins_over_the_switch(self):
        config = load_config(environ=_valid_org_env(self, CLI_WORKER_ENABLED="false", **{SWITCH: "true"}))
        validate_startup_config(config)
        self.assertFalse(config.has_capability("CLI_WORKER_ENABLED"))

    def test_switch_token_and_address_are_enough(self):
        for extra in ({}, {"CLI_WORKER_ENABLED": "true"}):
            with self.subTest(extra=extra):
                config = load_config(environ=_worker_env(self, **extra))
                validate_startup_config(config)
                self.assertTrue(config.has_capability("CLI_WORKER_ENABLED"))

    def test_each_missing_or_unsafe_value_is_named_without_its_value(self):
        cases = [
            ("WORKER_TOKEN", None), ("WORKER_TOKEN", " "), ("WORKER_TOKEN", "kurzes-geheimnis"),
            ("WORKER_TOKEN", "change-me-" + "x" * 40), ("WORKER_TOKEN", "<token-des-workers-" + "x" * 40 + ">"),
            ("WORKER_ALLOWED_URLS", None), ("WORKER_ALLOWED_URLS", " , "),
            ("WORKER_ALLOWED_URLS", "worker.example.org:8099"), ("WORKER_ALLOWED_URLS", "https://po-test:geheim@example.org"),
            ("WORKER_ALLOWED_URLS", "<adresse-des-workers>"), ("WORKER_ALLOWED_URLS", f"{ADDRESS},https://example.org:port"),
        ]
        names = {"WORKER_TOKEN", "WORKER_ALLOWED_URLS"}
        for name, value in cases:
            with self.subTest(name=name, value=value):
                message = self._errors(_worker_env(self, **{name: value}))
                self.assertIn(name, message)
                self.assertNotIn((names - {name}).pop(), message)
                for secret in (WORKER_TOKEN, ADDRESS, *(part for part in (value or "").split(",") if part.strip())):
                    self.assertNotIn(secret, message)

    def test_unknown_switch_value_is_named_without_its_value(self):
        for extra in ({}, {"CLI_WORKER_ENABLED": "true"}, {"CLI_WORKER_ENABLED": "false"}):
            for value in ("on", "ein", "geheimer-tippfehler"):
                with self.subTest(value=value, extra=extra):
                    message = self._errors(_worker_env(self, **{SWITCH: value}, **extra))
                    (line,) = [line for line in message.splitlines() if line.startswith(f"- {SWITCH}")]
                    self.assertNotIn(value, line.split())
                    self.assertNotIn("geheimer-tippfehler", message)
        for value in ("True", "1", "yes", "False", "0", "no"):
            with self.subTest(value=value):
                validate_startup_config(load_config(environ=_worker_env(self, **{SWITCH: value})))
        validate_startup_config(load_config(environ={"KIKOKON_PROFILE": "heimserver", SWITCH: "on"}))

    def test_address_without_port_is_valid_and_message_does_not_demand_one(self):
        validate_startup_config(load_config(environ=_worker_env(self, WORKER_ALLOWED_URLS="https://worker.example.org")))
        self.assertNotIn("Port", self._errors(_worker_env(self, WORKER_ALLOWED_URLS="worker.example.org")))

    def test_process_names_all_missing_values(self):
        result = _run_python(_valid_org_env(self, **{SWITCH: "true"}), "import django; django.setup()")
        self.assertNotEqual(result.returncode, 0)
        for name in ("ImproperlyConfigured", "WORKER_TOKEN", "WORKER_ALLOWED_URLS"):
            self.assertIn(name, result.stderr)

    def test_switch_does_not_loosen_any_other_rule(self):
        for key, value in (
            ("WOL_ENABLED", "true"), ("AUTO_MERGE_ENABLED", "true"), ("STRICT_AUTH", "false"),
            ("ALLOW_HEADER_ROLES", "true"), ("SECRETS_KEY_FILE_ONLY", "false"), ("KIKOKON_SECRETS_KEY_FILE", ""),
        ):
            with self.subTest(key=key):
                self.assertIn(key, self._errors(_worker_env(self, **{key: value})))
        with_switch, without = load_config(environ=_worker_env(self)), load_config(environ=_valid_org_env(self))
        for key in ("WOL_ENABLED", "AUTO_MERGE_ENABLED", "STRICT_AUTH", "ALLOW_HEADER_ROLES", "SECRETS_KEY_FILE_ONLY"):
            self.assertEqual(with_switch.get(key), without.get(key), key)

    def test_other_profiles_ignore_the_switch(self):
        for profile in ("entwicklung", "heimserver"):
            for value in ("true", "false"):
                with self.subTest(profile=profile, value=value):
                    config = load_config(environ={"KIKOKON_PROFILE": profile, SWITCH: value})
                    validate_startup_config(config)
                    self.assertTrue(config.has_capability("CLI_WORKER_ENABLED"))
                    off = load_config(environ={
                        "KIKOKON_PROFILE": profile, SWITCH: value, "CLI_WORKER_ENABLED": "false"})
                    self.assertFalse(off.has_capability("CLI_WORKER_ENABLED"))

    @skipUnless(sockets_available(), "Sandbox does not permit local TCP servers")
    def test_backend_starts_and_worker_runs_a_job(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeWorker)
        server.seen = []
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = str(server.server_port)
        result = _run_python(_worker_env(
            self, WORKER_HOST="127.0.0.1", WORKER_PORT=port, WORKER_ALLOWED_URLS=f"http://127.0.0.1:{port}",
            KIKOKON_API_TOKEN=VALID_API_TOKEN, KIKOKON_API_TOKEN_ROLE="ADMIN", PROBE_TOKEN=OWN_TOKEN,
        ), USE_WORKER)
        self.assertEqual(result.returncode, 0, result.stderr)
        (line,) = [line for line in result.stdout.splitlines() if line.startswith("ERGEBNIS ")]
        self.assertEqual(json.loads(line.removeprefix("ERGEBNIS ")), {
            "health": 200, "status": True, "created": 201, "second_status": True,
            "start": 200, "run": "SUCCESS", "wake": 403,
        })
        self.assertIn(("/status", f"Bearer {WORKER_TOKEN}"), server.seen)
        self.assertIn(("/status", f"Bearer {OWN_TOKEN}"), server.seen)
        self.assertIn("/execute", [path for path, _ in server.seen])
        for secret in (WORKER_TOKEN, OWN_TOKEN):
            self.assertNotIn(secret, result.stdout + result.stderr)


@override_settings(
    KIKOKON_PROFILE="organisation", CLI_WORKER_ENABLED=True, WORKER_ALLOWED_URLS=[ADDRESS], WORKER_HOST="",
    WORKER_TOKEN=WORKER_TOKEN, KIKOKON_API_TOKEN=VALID_API_TOKEN, KIKOKON_API_TOKEN_ROLE="ADMIN",
)
class OrganisationWorkerRuntimeTests(TestCase):
    def setUp(self):
        # Kein Test hier darf das Netz erreichen, auch nicht für ein Weckpaket.
        self.socket = self.enterContext(patch("apps.ai_assistant.worker_service.socket.socket"))
        self.enterContext(patch("apps.ai_assistant.worker_service.requests.get", side_effect=OSError))
        self.worker = Worker.objects.create(
            name="W", address=ADDRESS, wol_mac="00:00:5e:00:53:01", wol_broadcast="192.0.2.255")

    def call(self, method, path, data=None, auth=True):
        headers = {"Authorization": f"Bearer {VALID_API_TOKEN}"} if auth else {}
        return self.client.generic(
            method, "/api/v1" + path, json.dumps(data or {}), content_type="application/json", headers=headers)

    def test_settings_cannot_switch_on_wake_or_auto_merge(self):
        cfg = SystemSettings.get_solo()
        cfg.release_auto_merge_enabled = True
        cfg.save()
        self.assertFalse(release_automation._auto_merge_allowed())
        self.assertEqual(self.call("PUT", "/settings/", {"release_auto_merge_enabled": True}).status_code, 403)
        saved = self.call("PUT", "/settings/", {"worker_host": "worker.example.org"})
        self.assertEqual(saved.status_code, 400)  # Nur in der Betriebskonfiguration freigegebene Ziele
        self.assertEqual(self.call("POST", "/settings/reset").status_code, 200)
        self.assertFalse(SystemSettings.get_solo().release_auto_merge_enabled)
        self.assertFalse(release_automation._auto_merge_allowed())

        updated = self.call("PATCH", f"/workers/{self.worker.pk}", {"wol_mac": "00:00:5e:00:53:02"})
        self.assertEqual(updated.status_code, 200)
        service = WorkerService(Worker.objects.get())
        self.assertFalse(service.can_wake())
        self.assertFalse(service.wake(wait_for_online=False)["success"])
        with self.assertRaisesRegex(ValueError, "deaktiviert"):
            service.send_magic_packet()
        self.assertEqual(self.call("POST", "/ai/worker/wake").status_code, 403)
        self.socket.assert_not_called()

    def test_strict_login_cannot_be_switched_off(self):
        self.assertEqual(self.call("POST", "/auth/protection", {"enabled": False}).status_code, 403)
        with patch.dict(os.environ, {"KIKOKON_WRITE_PROTECTION": "off"}):
            for method, path in (("GET", "/tasks"), ("POST", "/ai/worker/execute"), ("GET", "/workers")):
                with self.subTest(path=path):
                    self.assertEqual(self.call(method, path, auth=False).status_code, 401)

    def test_only_worker_locks_are_released(self):
        def profile_info():
            info = self.call("GET", "/settings/").json()["operating_profile"]
            return {item["key"] for item in info["locked_settings"]}, set(info["locked_fields"])

        keys, fields = profile_info()
        with override_settings(CLI_WORKER_ENABLED=False):
            locked_keys, locked_fields = profile_info()
        self.assertEqual(locked_keys - keys, {"CLI_WORKER_ENABLED"})
        self.assertEqual(
            locked_fields - fields,
            {"worker_host", "worker_idle_threshold_minutes", "ai_worker_profiles", "ai_worker_routes"},
        )
        self.assertLessEqual({"WOL_ENABLED", "AUTO_MERGE_ENABLED", "STRICT_AUTH"}, keys)
        self.assertEqual(fields, {"release_auto_merge_enabled", "write_protection"})

    def _assert_named(self, response, status, name, *values):
        self.assertEqual(response.status_code, status, response.content)
        text = json.dumps(response.json(), ensure_ascii=False)
        self.assertIn(name, text)
        for value in (WORKER_TOKEN, ADDRESS, *values):
            self.assertNotIn(value, text)

    def test_address_no_longer_allowed_is_named_and_health_stays_200(self):
        with override_settings(WORKER_ALLOWED_URLS=["https://other.example.org"]):
            for method, path, status in (
                ("GET", "/ai/worker/models?cli=claude", 503),
                ("POST", "/ai/worker/profiles/worker-claude/test", 503),
                ("GET", "/ai/worker/status", 200),
            ):
                with self.subTest(path=path):
                    if status == 200:
                        self._assert_named(self.call(method, path), status, "WORKER_ALLOWED_URLS")
                        continue
                    with self.assertLogs("kikokon.config", "WARNING") as logs:
                        self._assert_named(self.call(method, path), status, "WORKER_ALLOWED_URLS")
                    self.assertIn("WorkerAddressNotAllowed", logs.output[0])
                    self.assertNotIn(ADDRESS, logs.output[0])
            created = self.call("POST", "/workers", {"name": "X", "address": "https://third.example.org"})
            self._assert_named(created, 422, "WORKER_ALLOWED_URLS")
            self.assertEqual(self.call("GET", "/health", auth=False).status_code, 200)
            self.assertEqual(self.call("GET", "/health/operations", auth=False).status_code, 200)

    def test_unusable_key_file_is_named_and_health_stays_200(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key_file = directory / "secrets.key"
        key_file.write_text("a" * 40, encoding="utf-8")
        with override_settings(KIKOKON_SECRETS_KEY_FILE=str(key_file)):
            self.worker.set_token(OWN_TOKEN)
            self.worker.save()
            for content in ("b" * 40, None):  # falscher Schlüssel, danach fehlende Datei
                key_file.unlink() if content is None else key_file.write_text(content, encoding="utf-8")
                with self.subTest(content=content):
                    with self.assertLogs("kikokon.config", "WARNING") as logs:
                        self._assert_named(
                            self.call("GET", "/ai/worker/status"), 503, "KIKOKON_SECRETS_KEY_FILE", str(directory), OWN_TOKEN)
                    self.assertIn("SecretsKeyMissing" if content is None else "SecretDecryptError", logs.output[0])
                    self.assertNotIn(str(directory), logs.output[0])
                    self.assertNotIn(OWN_TOKEN, logs.output[0])
                    self.assertEqual(self.call("GET", "/health", auth=False).status_code, 200)
                    self.assertEqual(self.call("GET", "/health/operations", auth=False).status_code, 200)
            replaced = self.call("PUT", f"/workers/{self.worker.pk}/token", {"token": OWN_TOKEN})
            self._assert_named(replaced, 503, "KIKOKON_SECRETS_KEY_FILE", str(directory), OWN_TOKEN)

    def test_other_profiles_keep_their_messages(self):
        with override_settings(KIKOKON_PROFILE="heimserver", WORKER_ALLOWED_URLS=["https://other.example.org"]):
            status = self.call("GET", "/ai/worker/status").json()
            self.assertEqual(
                status["status_detail"], "Worker nicht erreichbar. Die Worker-Adresse ist nicht freigegeben.")
            self.client.raise_request_exception = False
            self.assertEqual(self.call("GET", "/ai/worker/models?cli=claude").status_code, 500)


class OrganisationWorkerExampleTests(TestCase):
    def _guide_example(self) -> dict[str, str]:
        guide = (REPO_ROOT / "docs/installation/organisation.md").read_text(encoding="utf-8")
        return yaml.safe_load(guide.split("## 4. ")[1].split("```yaml")[1].split("```")[0])

    def _template_example(self) -> dict[str, str]:
        """Die Vorlage, wie ein Betreiber sie nutzt: Worker-Zeilen einkommentiert, Schalter auf True."""
        text = (REPO_ROOT / "openshift/config-secrets.example.yaml").read_text(encoding="utf-8")
        text = text.replace("  # WORKER_", "  WORKER_")
        data = next(doc for doc in yaml.safe_load_all(text) if doc["kind"] == "ConfigMap")["data"]
        return {**{key: value for key, value in data.items() if key.startswith("WORKER_")}, SWITCH: "True"}

    def test_following_the_examples_sends_the_token_to_the_worker(self):
        for source in (self._guide_example, self._template_example):
            with self.subTest(source=source.__name__):
                config = load_config(environ=_valid_org_env(self, WORKER_TOKEN=WORKER_TOKEN, **source()))
                validate_startup_config(config)
                with override_settings(
                    KIKOKON_PROFILE="organisation", CLI_WORKER_ENABLED=config.has_capability("CLI_WORKER_ENABLED"),
                    WORKER_HOST=config.get_str("WORKER_HOST"), WORKER_PORT=config.get_int("WORKER_PORT"),
                    WORKER_ALLOWED_URLS=config.get_list("WORKER_ALLOWED_URLS"), WORKER_TOKEN=config.get_str("WORKER_TOKEN"),
                ):
                    service = WorkerService()
                    self.assertIn(service.base_url, config.get_list("WORKER_ALLOWED_URLS"))
                    self.assertEqual(service.auth_headers()["Authorization"], f"Bearer {WORKER_TOKEN}")


class OrganisationWorkerDocsTests(SimpleTestCase):
    def test_guide_and_example_name_switch_and_required_values(self):
        guide = (REPO_ROOT / "docs/installation/organisation.md").read_text(encoding="utf-8")
        example = (REPO_ROOT / "openshift/config-secrets.example.yaml").read_text(encoding="utf-8")
        for name in (SWITCH, "WORKER_TOKEN", "WORKER_ALLOWED_URLS"):
            with self.subTest(name=name):
                self.assertIn(name, guide)
                self.assertIn(name, example)
        config_map = next(doc for doc in yaml.safe_load_all(example) if doc["kind"] == "ConfigMap")
        self.assertEqual(config_map["data"][SWITCH], "False")
