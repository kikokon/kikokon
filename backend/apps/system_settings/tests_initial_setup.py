"""TW-565: Erster Start – Admin-Konto anlegen, bis dahin nur lokal erreichbar oder per Einrichtungscode.

Testet alle Backend-Akzeptanzkriterien nach TDD:
1. Ohne eingerichtetes Admin-Konto: schreibende Aufrufe nur von 127.0.0.1/::1;
   fremde Adressen (auch hinter Proxy via X-Forwarded-For/X-Real-IP) werden mit 401 abgelehnt.
2. API-Token anlegen (und widerrufen) ist anonym nie möglich – auch nicht von 127.0.0.1 und
   auch nicht bei abgeschaltetem Schreibschutz.
3. Einmaliger Einrichtungscode aus dem Container-Log (nie in kikokon.log oder API-Antworten):
   erlaubt genau eine Ersteinrichtung auch über Proxy/Netz, verfällt danach sofort.
4. Ersteinrichtung (POST /api/v1/auth/setup): legt Admin-Benutzer (User + UserProfile ADMIN)
   mit Passwort an, aktiviert den Schreibschutz (Standard ein) und meldet die Sitzung als ADMIN an.
5. Umstieg bestehender Instanzen: bestehende API-Tokens bleiben ohne Aussperren nutzbar;
   bestehende Instanzen mit gesetztem Passwort brauchen keine Ersteinrichtung.
"""
from __future__ import annotations

import json
import os
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings as django_settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase, override_settings

from apps.collaboration.models import UserProfile
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from config import write_protection


ADMIN_PASSWORD = "".join(("start-", "admin-", "2026!"))
TOKEN_ROLE_LIST = ("ADMIN", "ARCHITECT", "DEVELOPER")


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
@patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
class InitialAdminSetupTests(TestCase):
    def setUp(self):
        self.task = Task.objects.create(title="Vorhandene Aufgabe")

    def _post(self, client: Client, path: str, body=None, headers=None, **extra):
        return client.post(
            path,
            data=json.dumps(body if body is not None else {}),
            content_type="application/json",
            headers={"Origin": "http://testserver", **(headers or {})},
            **extra,
        )

    # -- 1. Ausgangszustand & lokaler Schreibschutz vor Ersteinrichtung -----------------------

    def test_fresh_instance_requires_setup_and_defaults_write_protection_enabled_on_model(self):
        cfg = SystemSettings.get_solo()
        self.assertTrue(cfg.write_protection_enabled)

        local_status = self.client.get("/api/v1/auth/status").json()
        self.assertTrue(local_status["setup_required"])
        self.assertFalse(local_status["setup_code_required"])
        self.assertFalse(local_status["password_set"])
        self.assertFalse(local_status["write_protection"])

        remote_status = Client().get("/api/v1/auth/status", REMOTE_ADDR="192.0.2.50").json()
        self.assertTrue(remote_status["setup_required"])
        self.assertTrue(remote_status["setup_code_required"])

    def test_without_admin_account_writes_only_allowed_from_loopback(self):
        # 127.0.0.1 (IPv4-Loopback): erlaubt
        res_v4 = self._post(Client(), "/api/v1/tasks", {"title": "Lokal IPv4"}, REMOTE_ADDR="127.0.0.1")
        self.assertEqual(res_v4.status_code, 201, res_v4.content)

        # ::1 (IPv6-Loopback): erlaubt
        res_v6 = self._post(Client(), "/api/v1/tasks", {"title": "Lokal IPv6"}, REMOTE_ADDR="::1")
        self.assertEqual(res_v6.status_code, 201, res_v6.content)

        # Fremde IP: abgelehnt (401), auch mit gefälschten Admin-Headern
        spoofed = {"X-KIKokon-User": "admin", "X-KIKokon-Role": "ADMIN"}
        res_remote = self._post(
            Client(),
            "/api/v1/tasks",
            {"title": "Remote"},
            headers=spoofed,
            REMOTE_ADDR="192.0.2.50",
        )
        self.assertEqual(res_remote.status_code, 401)

        # Lokaler Proxy (REMOTE_ADDR=127.0.0.1), aber fremder Client in X-Forwarded-For / X-Real-IP: abgelehnt
        res_xff = self._post(
            Client(),
            "/api/v1/tasks",
            {"title": "Remote via XFF"},
            headers={**spoofed, "X-Forwarded-For": "192.0.2.50"},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(res_xff.status_code, 401)

        res_xreal = self._post(
            Client(),
            "/api/v1/tasks",
            {"title": "Remote via X-Real-IP"},
            headers={**spoofed, "X-Real-IP": "198.51.100.10"},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(res_xreal.status_code, 401)

        # Auch Aktivieren über /auth/protection von fremder Adresse ist vor Ersteinrichtung gesperrt
        res_remote_prot = self._post(
            Client(),
            "/api/v1/auth/protection",
            {"enabled": True},
            headers=spoofed,
            REMOTE_ADDR="192.0.2.50",
        )
        self.assertEqual(res_remote_prot.status_code, 401)

        # Lesezugriffe bleiben für die Ersteinrichtungs-UI erreichbar
        self.assertEqual(Client().get("/api/v1/health", REMOTE_ADDR="192.0.2.50").status_code, 200)
        self.assertEqual(Client().get("/api/v1/auth/status", REMOTE_ADDR="192.0.2.50").status_code, 200)

    # -- 2. Token anlegen ist anonym nie möglich ----------------------------------------------

    def test_creating_or_revoking_tokens_anonymously_is_never_allowed(self):
        spoofed_admin = {"X-KIKokon-User": "admin", "X-KIKokon-Role": "ADMIN"}

        # Vor Ersteinrichtung – selbst von 127.0.0.1 mit X-KIKokon-Role: ADMIN!
        for addr in ("127.0.0.1", "::1", "192.0.2.50"):
            with self.subTest(phase="before_setup", addr=addr):
                res = self._post(
                    Client(),
                    "/api/v1/auth/tokens",
                    {"name": "Anonym-Admin", "role": "ADMIN"},
                    headers=spoofed_admin,
                    REMOTE_ADDR=addr,
                )
                self.assertEqual(res.status_code, 401, res.content)
        self.assertEqual(SystemSettings.get_solo().api_tokens, [])

        # Nach Ersteinrichtung mit explizit abgeschaltetem Schreibschutz: anonym weiterhin 401
        existing = write_protection.create_token("Legitim", created_by="admin", role="DEVELOPER")
        write_protection.complete_initial_setup("admin", ADMIN_PASSWORD)
        write_protection.set_enabled(False)
        res_off = self._post(
            Client(),
            "/api/v1/auth/tokens",
            {"name": "Anonym-bei-aus", "role": "ADMIN"},
            headers=spoofed_admin,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(res_off.status_code, 401, res_off.content)
        res_revoke = Client().delete(
            f"/api/v1/auth/tokens/{existing['id']}",
            headers=spoofed_admin,
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(res_revoke.status_code, 401, res_revoke.content)

        # Selbst bei KIKOKON_WRITE_PROTECTION=off (Notausgang): anonymes Token-Anlegen bleibt 401
        with patch.dict(os.environ, {"KIKOKON_WRITE_PROTECTION": "off"}):
            res_forced = self._post(
                Client(),
                "/api/v1/auth/tokens",
                {"name": "Anonym-Notausgang", "role": "ADMIN"},
                headers=spoofed_admin,
                REMOTE_ADDR="127.0.0.1",
            )
            self.assertEqual(res_forced.status_code, 401, res_forced.content)

    # -- 3. Ersteinrichtung lokal & über einmaligen Einrichtungscode --------------------------

    def test_initial_setup_from_loopback_creates_admin_enables_protection_and_starts_session(self):
        browser = Client()
        res = self._post(
            browser,
            "/api/v1/auth/setup",
            {"username": "po-admin", "password": ADMIN_PASSWORD},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertFalse(data["setup_required"])
        self.assertTrue(data["write_protection"])
        self.assertTrue(data["password_set"])
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["username"], "po-admin")
        self.assertEqual(data["role"], "ADMIN")
        self.assertEqual(data["via"], "session")

        # Django-User & UserProfile mit Rolle ADMIN wurden angelegt
        user = User.objects.get(username="po-admin")
        self.assertTrue(user.check_password(ADMIN_PASSWORD))
        self.assertTrue(user.is_superuser)
        self.assertEqual(UserProfile.objects.get(user=user).role, "ADMIN")

        # Angemeldete Admin-Sitzung darf sofort schreiben und Tokens anlegen
        self.assertEqual(self._post(browser, "/api/v1/tasks", {"title": "Nach Setup"}).status_code, 201)
        tok = self._post(browser, "/api/v1/auth/tokens", {"name": "Worker", "role": "DEVELOPER"})
        self.assertEqual(tok.status_code, 200, tok.content)

        # Fremde (auch auf 127.0.0.1) sind ab jetzt ausgesperrt (Schreibschutz ist an)
        self.assertEqual(self._post(Client(), "/api/v1/tasks", {"title": "Fremd"}, REMOTE_ADDR="127.0.0.1").status_code, 401)

        # Zweiter Aufruf von /auth/setup schlägt mit 409 fehl
        second = self._post(
            Client(),
            "/api/v1/auth/setup",
            {"username": "attacker", "password": ADMIN_PASSWORD},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(second.status_code, 409)
        self.assertFalse(User.objects.filter(username="attacker").exists())

    def test_remote_initial_setup_requires_valid_one_time_code_and_never_leaks_to_log_file(self):
        out = StringIO()
        call_command("write_protection", "--ensure-setup-code", stdout=out)
        banner = out.getvalue()
        self.assertIn("Einrichtungscode", banner)

        # Code aus dem Container-Log (stdout) extrahieren
        code_line = [ln for ln in banner.splitlines() if "Einrichtungscode:" in ln]
        self.assertEqual(len(code_line), 1, banner)
        setup_code = code_line[0].split("Einrichtungscode:", 1)[1].strip()
        self.assertGreaterEqual(len(setup_code), 16)

        # Code steht NICHT im Klartext in der DB, NICHT in /api/v1/settings/, NICHT in kikokon.log
        cfg = SystemSettings.get_solo()
        self.assertTrue(cfg.setup_code_hash)
        self.assertNotEqual(cfg.setup_code_hash, setup_code)
        self.assertEqual(Client().get("/api/v1/settings/").status_code, 401)
        self.assertNotIn(setup_code, json.dumps(Client().get("/api/v1/auth/status").json()))
        log_path = Path(django_settings.LOG_FILE_PATH)
        if log_path.exists():
            self.assertNotIn(setup_code, log_path.read_text(encoding="utf-8", errors="replace"))

        # Ohne Code oder mit falschem Code über Docker-Proxy/Netz: 403
        no_code = self._post(
            Client(),
            "/api/v1/auth/setup",
            {"username": "remote-admin", "password": ADMIN_PASSWORD},
            REMOTE_ADDR="172.18.0.3",
        )
        self.assertEqual(no_code.status_code, 403)

        wrong_code = self._post(
            Client(),
            "/api/v1/auth/setup",
            {"username": "remote-admin", "password": ADMIN_PASSWORD, "setup_code": "falscher-code"},
            REMOTE_ADDR="172.18.0.3",
        )
        self.assertEqual(wrong_code.status_code, 403)

        # Mit gültigem einmaligen Code: 200
        remote_browser = Client()
        ok = self._post(
            remote_browser,
            "/api/v1/auth/setup",
            {"username": "remote-admin", "password": ADMIN_PASSWORD, "setup_code": setup_code},
            REMOTE_ADDR="172.18.0.3",
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertTrue(ok.json()["write_protection"])
        self.assertFalse(ok.json()["setup_required"])
        self.assertEqual(ok.json()["username"], "remote-admin")

        # Code ist sofort verbraucht und gelöscht
        cfg.refresh_from_db()
        self.assertEqual(cfg.setup_code_hash, "")

        # Wiederverwendung schlägt mit 409 fehl
        reuse = self._post(
            Client(),
            "/api/v1/auth/setup",
            {"username": "zweiter-admin", "password": ADMIN_PASSWORD, "setup_code": setup_code},
            REMOTE_ADDR="172.18.0.3",
        )
        self.assertEqual(reuse.status_code, 409)

    def test_initial_setup_validates_username_and_password_and_updates_existing_demo_admin(self):
        call_command("seed_demo", stdout=StringIO())
        # Zu kurzes Passwort -> 400
        short_pw = self._post(
            Client(),
            "/api/v1/auth/setup",
            {"username": "admin", "password": "kurz"},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(short_pw.status_code, 400)

        # Ungültiger Benutzername -> 400
        bad_user = self._post(
            Client(),
            "/api/v1/auth/setup",
            {"username": "admin mit leerzeichen", "password": ADMIN_PASSWORD},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(bad_user.status_code, 400)

        # Bestehender Demo-Admin aus seed_demo wird sauber übernommen
        ok = self._post(
            Client(),
            "/api/v1/auth/setup",
            {"username": "admin", "password": ADMIN_PASSWORD},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        admin_user = User.objects.get(username="admin")
        self.assertTrue(admin_user.check_password(ADMIN_PASSWORD))
        self.assertEqual(UserProfile.objects.get(user=admin_user).role, "ADMIN")

    # -- 4. Umstieg bestehender Instanzen ohne Aussperren -------------------------------------

    def test_existing_api_tokens_continue_working_without_lockout_even_before_setup(self):
        # Bestehende Instanz hatte bereits Tokens (z. B. aus 0.2.0), noch kein Admin-Passwort
        created = write_protection.create_token("Pi-Worker", created_by="admin", role="ARCHITECT")
        token = created["token"]

        # Token darf weiterhin von beliebiger Adresse schreiben
        res = self._post(
            Client(),
            "/api/v1/tasks",
            {"title": "Per Bestands-Token"},
            headers={"Authorization": f"Bearer {token}"},
            REMOTE_ADDR="192.0.2.77",
        )
        self.assertEqual(res.status_code, 201, res.content)

        # Bestehende Instanz mit eingerichtetem Admin-Konto braucht keine Ersteinrichtung
        write_protection.complete_initial_setup("admin", ADMIN_PASSWORD)
        write_protection.set_enabled(True)
        status = Client().get("/api/v1/auth/status", REMOTE_ADDR="192.0.2.77").json()
        self.assertFalse(status["setup_required"])
        self.assertTrue(status["write_protection"])

        # --ensure-setup-code gibt bei bereits eingerichteter Instanz keinen Code aus
        out = StringIO()
        call_command("write_protection", "--ensure-setup-code", stdout=out)
        self.assertNotIn("Einrichtungscode:", out.getvalue())

    def test_strict_auth_mode_does_not_require_local_initial_setup(self):
        with override_settings(INSTANCE_MODE="openshift", KIKOKON_API_TOKEN="x" * 36):
            status = Client().get("/api/v1/auth/status", REMOTE_ADDR="192.0.2.50").json()
            self.assertTrue(status["strict_auth"])
            self.assertFalse(status["setup_required"])
            self.assertFalse(status["setup_code_required"])
            res = self._post(
                Client(),
                "/api/v1/auth/setup",
                {"username": "admin", "password": ADMIN_PASSWORD},
                REMOTE_ADDR="127.0.0.1",
            )
            self.assertEqual(res.status_code, 403)
