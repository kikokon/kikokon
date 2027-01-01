"""Phase 7.1 / TW-566: Schreibende API-Aufrufe brauchen eigenes Konto oder Token; Lesen bleibt im Heimnetz offen."""
import json
import os
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import Client, TestCase, override_settings

from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from config import write_protection

ADMIN_PASSWORD = "-".join(("sicheres", "admin", "passwort"))
USER_PASSWORD = "-".join(("sicheres", "nutzer", "passwort"))


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
@patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
class WriteProtectionTests(TestCase):
    def setUp(self):
        self.task = Task.objects.create(title="Bestehend")

    def _post(self, client, path, body=None, **headers):
        return client.post(path, data=json.dumps(body or {}), content_type="application/json",
                           headers={"Origin": "http://testserver", **headers})

    def _enable(self, client=None, username="admin", password=ADMIN_PASSWORD):
        return self._post(
            client or self.client,
            "/api/v1/auth/setup",
            {"username": username, "password": password},
        )

    def _create_task(self, client, **headers):
        return self._post(client, "/api/v1/tasks", {"title": "Neu"}, **headers)

    # -- Ausgangslage ------------------------------------------------------------------------

    def test_off_by_default_everything_works_as_before(self):
        status = self.client.get("/api/v1/auth/status").json()
        self.assertEqual((status["write_protection"], status["password_set"], status["authenticated"]), (False, False, False))
        self.assertEqual(self._create_task(Client()).status_code, 201)

    def test_enabling_needs_an_admin_account_with_reasonable_password_length(self):
        self.assertEqual(
            self._post(self.client, "/api/v1/auth/protection", {"enabled": True}, **{"X-KIKokon-Role": "ADMIN"}).status_code,
            400,
        )
        self.assertEqual(self._enable(password="kurz").status_code, 400)
        self.assertFalse(self.client.get("/api/v1/auth/status").json()["write_protection"])
        self.assertEqual(self._create_task(Client()).status_code, 201)

    # -- Eingeschaltet -----------------------------------------------------------------------

    def test_reads_and_writes_need_a_login(self):
        res = self._enable()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()["write_protection"])
        stranger = Client()
        self.assertEqual(stranger.get("/api/v1/tasks").status_code, 401)
        self.assertEqual(stranger.get(f"/api/v1/tasks/{self.task.id}").status_code, 401)
        self.assertEqual(stranger.get("/api/v1/health").status_code, 200)
        self.assertEqual(self._create_task(stranger).status_code, 401)
        self.assertEqual(stranger.put(f"/api/v1/tasks/{self.task.id}", data=json.dumps({"title": "x"}), content_type="application/json").status_code, 401)
        self.assertEqual(stranger.delete(f"/api/v1/tasks/{self.task.id}").status_code, 401)
        self.assertEqual(self._post(stranger, f"/api/v1/automation/tasks/{self.task.id}/start").status_code, 401)
        self.assertEqual(Task.objects.count(), 1)
        self.assertEqual(Task.objects.get().title, "Bestehend")

    def test_whoever_enables_it_is_logged_in_and_not_locked_out(self):
        self._enable()
        status = self.client.get("/api/v1/auth/status").json()
        self.assertEqual((status["authenticated"], status["via"]), (True, "session"))
        self.assertEqual(self._create_task(self.client).status_code, 201)

    def test_login_with_own_account_opens_writes_for_that_browser(self):
        self._enable()
        write_protection.create_account("po-test", USER_PASSWORD, role="PRODUCT_OWNER")
        browser = Client()
        wrong = self._post(browser, "/api/v1/auth/login", {"username": "po-test", "password": "falsch"})
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(self._create_task(browser).status_code, 401)
        ok = self._post(browser, "/api/v1/auth/login", {"username": "po-test", "password": USER_PASSWORD})
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual((ok.json()["authenticated"], ok.json()["username"], ok.json()["role"]), (True, "po-test", "PRODUCT_OWNER"))
        self.assertEqual(self._create_task(browser).status_code, 201)
        # Abmelden schließt wieder
        self._post(browser, "/api/v1/auth/logout")
        self.assertEqual(self._create_task(browser).status_code, 401)
        self.assertFalse(browser.get("/api/v1/auth/status").json()["authenticated"])

    def test_api_token_opens_writes_and_is_stored_only_as_a_hash(self):
        self._enable()
        created = self._post(self.client, "/api/v1/auth/tokens", {"name": "Claude am Worker"}).json()
        token = created["token"]
        self.assertTrue(token.startswith("tw_"))
        stored = SystemSettings.get_solo().api_tokens
        self.assertNotIn(token, json.dumps(stored))
        self.assertEqual(len(stored[0]["hash"]), 64)
        listed = self.client.get("/api/v1/auth/tokens").json()
        self.assertEqual([(t["name"], t.get("token")) for t in listed], [("Claude am Worker", None)])

        machine = Client()
        self.assertEqual(self._create_task(machine, Authorization=f"Bearer {token}").status_code, 201)
        self.assertEqual(self._create_task(machine, Authorization="Bearer tw_falsch").status_code, 401)
        self.assertEqual(machine.get("/api/v1/auth/status", headers={"Authorization": f"Bearer {token}"}).json()["via"], "token")
        # Widerruf wirkt sofort
        self.assertEqual(self.client.delete(f"/api/v1/auth/tokens/{created['id']}", HTTP_ORIGIN="http://testserver").status_code, 200)
        self.assertEqual(self._create_task(machine, Authorization=f"Bearer {token}").status_code, 401)
        self.assertEqual(self.client.delete("/api/v1/auth/tokens/gibtsnicht", HTTP_ORIGIN="http://testserver").status_code, 404)

    def test_changing_or_disabling_the_protection_needs_a_login_too(self):
        self._enable()
        stranger = Client()
        self.assertEqual(self._post(stranger, "/api/v1/auth/protection", {"enabled": False}).status_code, 401)
        self.assertEqual(self._post(stranger, "/api/v1/auth/tokens", {"name": "x"}).status_code, 401)
        self.assertEqual(stranger.get("/api/v1/auth/tokens").status_code, 401)
        self.assertTrue(SystemSettings.get_solo().write_protection_enabled)
        off = self._post(self.client, "/api/v1/auth/protection", {"enabled": False})
        self.assertEqual(off.status_code, 200)
        self.assertEqual(self._create_task(stranger).status_code, 201)

    def test_webhooks_health_and_client_log_stay_reachable(self):
        self._enable()
        stranger = Client()
        self.assertEqual(stranger.get("/api/v1/health").status_code, 200)
        self.assertNotEqual(self._post(stranger, "/api/v1/settings/logs/client", {"message": "x", "level": "ERROR"}).status_code, 401)
        # Webhooks umgehen den Schreibschutz, verlangen aber ihr eigenes WEBHOOK_SECRET (TW-394)
        webhook_secret = "-".join(("wp", "webhook", "secret"))
        with override_settings(WEBHOOK_SECRET=webhook_secret):
            self.assertEqual(
                self._post(stranger, "/api/v1/cicd/webhook", {"commit_sha": "a" * 40, "status": "SUCCESS"}).status_code,
                401,
            )
            self.assertNotEqual(
                self._post(
                    stranger,
                    "/api/v1/cicd/webhook",
                    {"commit_sha": "a" * 40, "status": "SUCCESS"},
                    **{"X-Webhook-Secret": webhook_secret},
                ).status_code,
                401,
            )

    def test_settings_api_never_exposes_or_accepts_the_secrets(self):
        self._enable()
        self._post(self.client, "/api/v1/auth/tokens", {"name": "x"})
        data = self.client.get("/api/v1/settings/").json()
        dumped = json.dumps(data)
        for secret in ("write_password_hash", "api_tokens", "pbkdf2", SystemSettings.get_solo().api_tokens[0]["hash"]):
            self.assertNotIn(secret, dumped)
        self.client.put("/api/v1/settings/", data=json.dumps({"write_protection_enabled": False, "write_password_hash": ""}),
                        content_type="application/json", HTTP_ORIGIN="http://testserver")
        cfg = SystemSettings.get_solo()
        self.assertTrue(cfg.write_protection_enabled and write_protection.has_admin_account())
        # „Auf Standard zurücksetzen“ schaltet den Schutz nicht ab
        self._post(self.client, "/api/v1/settings/reset")
        self.assertTrue(SystemSettings.get_solo().write_protection_enabled)

    # -- Notausgang --------------------------------------------------------------------------

    def test_environment_switch_and_command_turn_it_off_without_the_password(self):
        self._enable()
        stranger = Client()
        self.assertEqual(self._create_task(stranger).status_code, 401)
        with patch.dict(os.environ, {"KIKOKON_WRITE_PROTECTION": "off"}):
            status = stranger.get("/api/v1/auth/status").json()
            self.assertEqual((status["write_protection"], status["forced_off"]), (False, True))
            self.assertEqual(self._create_task(stranger).status_code, 201)
        self.assertEqual(self._create_task(stranger).status_code, 401)
        out = StringIO()
        call_command("write_protection", stdout=out)
        self.assertIn("Schreibschutz: an", out.getvalue())
        call_command("write_protection", "--off", stdout=out)
        self.assertEqual(self._create_task(stranger).status_code, 201)
        self.assertTrue(write_protection.has_admin_account())  # Admin-Konto bleibt für das Wiedereinschalten

    # -- Andere Betriebsarten ----------------------------------------------------------------

    def test_fixed_api_token_mode_stays_strict_for_reads_and_writes(self):
        fixed_tok = "-".join(("fest", "token"))
        with override_settings(KIKOKON_API_TOKEN=fixed_tok):
            anonymous = Client()
            self.assertEqual(anonymous.get("/api/v1/tasks").status_code, 401)
            self.assertEqual(anonymous.get("/api/v1/tasks", headers={"Authorization": f"Bearer {fixed_tok}"}).status_code, 200)

    def test_openshift_ignores_account_sessions_and_generated_tokens(self):
        self._enable()
        token = self._post(self.client, "/api/v1/auth/tokens", {"name": "x"}).json()["token"]
        with override_settings(INSTANCE_MODE="openshift"):
            self.assertEqual(self.client.get("/api/v1/tasks").status_code, 401)  # trotz Sitzung
            self.assertEqual(Client().get("/api/v1/tasks", headers={"Authorization": f"Bearer {token}"}).status_code, 401)
