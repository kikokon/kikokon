"""TW-566 (Befund S4): Eigene Konten mit fester Rolle, Admin-Kontenverwaltung und Fail-Closed bei DB-Fehler."""
from __future__ import annotations

import importlib
import json
import os
from io import StringIO
from unittest.mock import patch

from django.apps import apps as django_apps
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import OperationalError
from django.test import Client, TestCase, override_settings

from apps.collaboration.models import UserProfile
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from config import write_protection


def _pw(*parts: str) -> str:
    return "-".join(parts)


ADMIN_PW = _pw("adm", "pass", "2026!")
DEV_PW = _pw("dev", "pass", "2026!")
PO_PW = _pw("po", "pass", "2026!")
ALT_PW = _pw("alt", "pass", "2026!")


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
@patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
class AccountAuthAndFailClosedTests(TestCase):
    def setUp(self):
        self.task = Task.objects.create(title="Bestehende Aufgabe")

    def _req(self, client: Client, method: str, path: str, body=None, headers=None, **extra):
        payload = json.dumps(body) if body is not None else ""
        return client.generic(
            method,
            path,
            data=payload,
            content_type="application/json",
            headers={"Origin": "http://testserver", **(headers or {})},
            **extra,
        )

    def _setup_admin(self, username: str = "po-admin", password: str = ADMIN_PW) -> Client:
        client = Client()
        res = self._req(
            client,
            "POST",
            "/api/v1/auth/setup",
            {"username": username, "password": password},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(res.status_code, 200, res.content)
        return client

    # -- 1. Anmeldung nur mit eigenem Konto; Rolle fest aus dem Konto -------------------------

    def test_login_rejects_unknown_user_and_seeded_user_without_password(self):
        self._setup_admin("po-admin", ADMIN_PW)
        call_command("seed_demo", stdout=StringIO())

        browser = Client()
        # Unbekannter Name mit Admin-Passwort und gewählter Rolle ADMIN -> 401
        unknown = self._req(
            browser,
            "POST",
            "/api/v1/auth/login",
            {"username": "unbekannt-test", "role": "ADMIN", "password": ADMIN_PW},
        )
        self.assertEqual(unknown.status_code, 401, unknown.content)
        self.assertEqual(self._req(browser, "POST", "/api/v1/tasks", {"title": "Blockiert"}).status_code, 401)

        # Demo-Nutzer ohne eigenes Passwort -> 401, auch mit Admin-Passwort
        seeded = self._req(
            browser,
            "POST",
            "/api/v1/auth/login",
            {"username": "architekt", "role": "ADMIN", "password": ADMIN_PW},
        )
        self.assertEqual(seeded.status_code, 401, seeded.content)

    def test_login_uses_own_hashed_password_and_account_role_ignoring_payload_role(self):
        admin_client = self._setup_admin("po-admin", ADMIN_PW)
        created = self._req(
            admin_client,
            "POST",
            "/api/v1/auth/accounts",
            {
                "username": "dev-test",
                "display_name": "Dev Test",
                "role": "DEVELOPER",
                "password": DEV_PW,
            },
        )
        self.assertEqual(created.status_code, 200, created.content)

        # Passwort ist gehasht gespeichert, nie im Klartext
        dev_user = User.objects.get(username="dev-test")
        self.assertNotEqual(dev_user.password, DEV_PW)
        self.assertTrue(dev_user.check_password(DEV_PW))

        # Admin-Passwort gilt NICHT für dev-test (kein gemeinsames Passwort mehr)
        browser = Client()
        wrong_pw = self._req(
            browser,
            "POST",
            "/api/v1/auth/login",
            {"username": "dev-test", "password": ADMIN_PW},
        )
        self.assertEqual(wrong_pw.status_code, 401)

        # Eigenes Passwort meldet an; mitgesendete Rolle ADMIN wird ignoriert
        ok = self._req(
            browser,
            "POST",
            "/api/v1/auth/login",
            {"username": "dev-test", "role": "ADMIN", "password": DEV_PW},
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        data = ok.json()
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["username"], "dev-test")
        self.assertEqual(data["role"], "DEVELOPER")
        self.assertEqual(self._req(browser, "POST", "/api/v1/tasks", {"title": "Dev-Aufgabe"}).status_code, 201)

        # Kein Zugriff auf Admin-Kontoverwaltung trotz versuchter Rollenwahl
        self.assertEqual(self._req(browser, "GET", "/api/v1/auth/accounts").status_code, 403)

    # -- 2. Kontoverwaltung ausschließlich für ADMIN ------------------------------------------

    def test_only_admin_may_list_create_change_role_or_lock_accounts(self):
        admin_client = self._setup_admin("po-admin", ADMIN_PW)
        target = self._req(
            admin_client,
            "POST",
            "/api/v1/auth/accounts",
            {"username": "po-test", "display_name": "PO Test", "role": "PRODUCT_OWNER", "password": PO_PW},
        ).json()
        target_id = target["id"]

        # Anonym (auch mit gefälschten Admin-Headern) -> 401
        spoofed = {"X-KIKokon-User": "po-admin", "X-KIKokon-Role": "ADMIN"}
        anon = Client()
        self.assertEqual(self._req(anon, "GET", "/api/v1/auth/accounts", headers=spoofed).status_code, 401)
        self.assertEqual(
            self._req(
                anon,
                "POST",
                "/api/v1/auth/accounts",
                {"username": "anon-user", "role": "ADMIN", "password": ALT_PW},
                headers=spoofed,
            ).status_code,
            401,
        )
        self.assertEqual(
            self._req(
                anon,
                "PATCH",
                f"/api/v1/auth/accounts/{target_id}",
                {"role": "ADMIN"},
                headers=spoofed,
            ).status_code,
            401,
        )

        # Auch bei KIKOKON_WRITE_PROTECTION=off bleibt anonyme Kontoverwaltung 401
        with patch.dict(os.environ, {"KIKOKON_WRITE_PROTECTION": "off"}):
            self.assertEqual(
                self._req(
                    Client(),
                    "POST",
                    "/api/v1/auth/accounts",
                    {"username": "notausgang-user", "role": "ADMIN", "password": ALT_PW},
                    headers=spoofed,
                ).status_code,
                401,
            )

        # Jede andere Rolle inkl. ARCHITECT -> 403
        for forbidden_role in ("ARCHITECT", "DEVELOPER", "PRODUCT_OWNER", "OPERATOR", "SECURITY"):
            with self.subTest(role=forbidden_role):
                tok = write_protection.create_token(f"tok-{forbidden_role}", created_by="po-admin", role=forbidden_role)[
                    "token"
                ]
                headers = {"Authorization": f"Bearer {tok}", "X-KIKokon-Role": "ADMIN"}
                c = Client()
                self.assertEqual(self._req(c, "GET", "/api/v1/auth/accounts", headers=headers).status_code, 403)
                self.assertEqual(
                    self._req(
                        c,
                        "POST",
                        "/api/v1/auth/accounts",
                        {"username": f"u-{forbidden_role.lower()}", "role": "DEVELOPER", "password": ALT_PW},
                        headers=headers,
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self._req(
                        c,
                        "PATCH",
                        f"/api/v1/auth/accounts/{target_id}",
                        {"is_active": False},
                        headers=headers,
                    ).status_code,
                    403,
                )

    def test_admin_can_change_role_and_lock_account_with_immediate_session_effect(self):
        admin_client = self._setup_admin("po-admin", ADMIN_PW)
        created = self._req(
            admin_client,
            "POST",
            "/api/v1/auth/accounts",
            {"username": "po-test", "display_name": "PO Test", "role": "PRODUCT_OWNER", "password": PO_PW},
        )
        self.assertEqual(created.status_code, 200, created.content)
        account_id = created.json()["id"]

        # Passwort-Hash taucht nie in der Kontenliste auf
        listed = self._req(admin_client, "GET", "/api/v1/auth/accounts")
        self.assertEqual(listed.status_code, 200)
        dumped = json.dumps(listed.json())
        self.assertNotIn("pbkdf2", dumped)
        self.assertNotIn(PO_PW, dumped)

        # po-test meldet sich an
        user_browser = Client()
        login_res = self._req(
            user_browser,
            "POST",
            "/api/v1/auth/login",
            {"username": "po-test", "password": PO_PW},
        )
        self.assertEqual(login_res.status_code, 200)
        self.assertEqual(login_res.json()["role"], "PRODUCT_OWNER")

        # Admin ändert Rolle auf DEVELOPER -> sofort wirksam in laufender Sitzung
        role_res = self._req(
            admin_client,
            "PATCH",
            f"/api/v1/auth/accounts/{account_id}",
            {"role": "DEVELOPER"},
        )
        self.assertEqual(role_res.status_code, 200, role_res.content)
        self.assertEqual(role_res.json()["role"], "DEVELOPER")
        self.assertEqual(user_browser.get("/api/v1/auth/status").json()["role"], "DEVELOPER")

        # Admin sperrt Konto -> laufende Sitzung verliert sofort Schreibrecht; neuer Login 401
        lock_res = self._req(
            admin_client,
            "PATCH",
            f"/api/v1/auth/accounts/{account_id}",
            {"is_active": False},
        )
        self.assertEqual(lock_res.status_code, 200, lock_res.content)
        self.assertFalse(lock_res.json()["is_active"])
        self.assertFalse(user_browser.get("/api/v1/auth/status").json()["authenticated"])
        self.assertEqual(self._req(user_browser, "POST", "/api/v1/tasks", {"title": "Gesperrt"}).status_code, 401)
        self.assertEqual(
            self._req(Client(), "POST", "/api/v1/auth/login", {"username": "po-test", "password": PO_PW}).status_code,
            401,
        )

        # Admin entsperrt Konto und setzt neues Passwort -> Login klappt nur mit neuem Passwort
        unlock_res = self._req(
            admin_client,
            "PATCH",
            f"/api/v1/auth/accounts/{account_id}",
            {"is_active": True, "password": ALT_PW},
        )
        self.assertEqual(unlock_res.status_code, 200, unlock_res.content)
        self.assertEqual(
            self._req(Client(), "POST", "/api/v1/auth/login", {"username": "po-test", "password": PO_PW}).status_code,
            401,
        )
        self.assertEqual(
            self._req(Client(), "POST", "/api/v1/auth/login", {"username": "po-test", "password": ALT_PW}).status_code,
            200,
        )

    def test_last_active_admin_cannot_be_locked_or_demoted(self):
        admin_client = self._setup_admin("po-admin", ADMIN_PW)
        admin_user = User.objects.get(username="po-admin")

        self.assertEqual(
            self._req(admin_client, "PATCH", f"/api/v1/auth/accounts/{admin_user.id}", {"is_active": False}).status_code,
            400,
        )
        self.assertEqual(
            self._req(admin_client, "PATCH", f"/api/v1/auth/accounts/{admin_user.id}", {"role": "DEVELOPER"}).status_code,
            400,
        )
        admin_user.refresh_from_db()
        self.assertTrue(admin_user.is_active)
        self.assertEqual(UserProfile.objects.get(user=admin_user).role, "ADMIN")

        # Zweites Admin-Konto anlegen -> danach darf das erste geändert werden
        second = self._req(
            admin_client,
            "POST",
            "/api/v1/auth/accounts",
            {"username": "admin-2", "role": "ADMIN", "password": ALT_PW},
        )
        self.assertEqual(second.status_code, 200, second.content)
        second_id = second.json()["id"]
        self.assertEqual(
            self._req(admin_client, "PATCH", f"/api/v1/auth/accounts/{second_id}", {"is_active": False}).status_code,
            200,
        )

    # -- 3. Umstieg: gemeinsames Schreib-Passwort -> Admin-Konto ------------------------------

    def test_migration_converts_legacy_shared_write_password_to_admin_account_without_lockout(self):
        # Ausgangslage 0.2.0: gemeinsames Schreib-Passwort gesetzt, bestehender API-Token vorhanden
        legacy_token = write_protection.create_token("Pi-Worker", created_by="admin", role="ARCHITECT")["token"]
        cfg = SystemSettings.get_solo()
        cfg.write_password_hash = make_password(ADMIN_PW)
        cfg.write_protection_enabled = True
        cfg.admin_username = ""
        cfg.save()

        migration_mod = importlib.import_module(
            "apps.system_settings.migrations.0060_migrate_write_password_to_admin_account"
        )
        migration_mod.migrate_write_password_to_admin_account(django_apps, None)

        cfg.refresh_from_db()
        self.assertEqual(cfg.write_password_hash, "")
        self.assertEqual(cfg.admin_username, "admin")
        self.assertTrue(cfg.write_protection_enabled)

        # Admin-Konto hat den bisherigen Passwort-Hash übernommen
        admin_user = User.objects.get(username="admin")
        self.assertTrue(admin_user.is_active)
        self.assertTrue(admin_user.check_password(ADMIN_PW))
        self.assertEqual(UserProfile.objects.get(user=admin_user).role, "ADMIN")

        # Anmeldung als admin mit bisherigem Passwort klappt sofort als ADMIN
        browser = Client()
        login_res = self._req(browser, "POST", "/api/v1/auth/login", {"username": "admin", "password": ADMIN_PW})
        self.assertEqual(login_res.status_code, 200, login_res.content)
        self.assertEqual(login_res.json()["role"], "ADMIN")

        # Bestehender API-Token bleibt ohne Aussperren mit Rolle ARCHITECT nutzbar
        tok_status = Client().get("/api/v1/auth/status", headers={"Authorization": f"Bearer {legacy_token}"}).json()
        self.assertEqual((tok_status["authenticated"], tok_status["via"], tok_status["role"]), (True, "token", "ARCHITECT"))
        self.assertEqual(
            self._req(
                Client(),
                "POST",
                "/api/v1/tasks",
                {"title": "Via Bestands-Token"},
                headers={"Authorization": f"Bearer {legacy_token}"},
            ).status_code,
            201,
        )

    # -- 4. Fail-Closed bei Datenbankfehler & Warnung beim Notausgang -------------------------

    def test_database_error_fails_closed_for_writes_and_login(self):
        self._setup_admin("po-admin", ADMIN_PW)
        spoofed = {"X-KIKokon-User": "po-admin", "X-KIKokon-Role": "ADMIN"}

        with patch("config.write_protection._read", side_effect=OperationalError("db locked")):
            with self.assertLogs("config.write_protection", level="ERROR"):
                self.assertTrue(write_protection.is_enabled())
                self.assertTrue(write_protection.is_setup_complete())
                self.assertFalse(write_protection.is_setup_required())

            res = self._req(
                Client(),
                "POST",
                "/api/v1/tasks",
                {"title": "Darf bei DB-Fehler nicht durch"},
                headers=spoofed,
                REMOTE_ADDR="127.0.0.1",
            )
            self.assertEqual(res.status_code, 401, res.content)

            setup_res = self._req(
                Client(),
                "POST",
                "/api/v1/auth/setup",
                {"username": "hijack", "password": ADMIN_PW},
                REMOTE_ADDR="127.0.0.1",
            )
            self.assertIn(setup_res.status_code, (409, 503))

        with patch("config.write_protection.authenticate_account", side_effect=OperationalError("db locked")):
            login_res = self._req(
                Client(),
                "POST",
                "/api/v1/auth/login",
                {"username": "po-admin", "password": ADMIN_PW},
            )
            self.assertEqual(login_res.status_code, 503)

    def test_emergency_env_switch_logs_clear_warning_and_bypasses_write_protection(self):
        self._setup_admin("po-admin", ADMIN_PW)
        with patch.dict(os.environ, {"KIKOKON_WRITE_PROTECTION": "off"}):
            with self.assertLogs("config.write_protection", level="WARNING") as captured:
                self.assertFalse(write_protection.is_enabled())
                self.assertTrue(write_protection.warn_if_forced_off())
            combined = "\n".join(captured.output)
            self.assertIn("KIKOKON_WRITE_PROTECTION", combined)

            # Schreibzugriffe sind im bewussten Notausgang möglich
            res = self._req(Client(), "POST", "/api/v1/tasks", {"title": "Notausgang-Aufgabe"})
            self.assertEqual(res.status_code, 201, res.content)

    def test_management_command_unlock_restores_locked_account(self):
        admin_client = self._setup_admin("po-admin", ADMIN_PW)
        created = self._req(
            admin_client,
            "POST",
            "/api/v1/auth/accounts",
            {"username": "po-test", "role": "PRODUCT_OWNER", "password": PO_PW},
        ).json()
        self._req(admin_client, "PATCH", f"/api/v1/auth/accounts/{created['id']}", {"is_active": False})
        self.assertFalse(User.objects.get(username="po-test").is_active)

        out = StringIO()
        call_command("write_protection", "--unlock", "po-test", stdout=out)
        self.assertTrue(User.objects.get(username="po-test").is_active)
        self.assertIn("entsperrt", out.getvalue().lower())
