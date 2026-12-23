"""TW-390: Rolle fest an Token und Sitzung binden."""
import importlib
import json
from unittest.mock import patch

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, RequestFactory, TestCase, override_settings

from apps.collaboration.models import UserProfile
from apps.projects.models import Project, ProjectThread
from apps.system_settings.models import RoleProfile, SystemSettings
from config import write_protection
from config.auth import KIKokonAuth

PASSWORD = "sicheres-passwort"


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
@patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
class TokenAndSessionRoleBindingTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.auth = KIKokonAuth()

        self.admin_user = User.objects.create(username="admin")
        UserProfile.objects.create(user=self.admin_user, display_name="Admin User", role="ADMIN")

        self.dev_user = User.objects.create(username="anna")
        UserProfile.objects.create(user=self.dev_user, display_name="Anna Dev", role="DEVELOPER")

        self.project = Project.objects.create(name="Sicherheitsprojekt")
        self.thread = ProjectThread.objects.create(
            project=self.project,
            title="Architektur-Gate",
            phase="ARCH_APPROVAL",
        )
        RoleProfile.objects.get_or_create(
            key="OPERATOR",
            defaults={"label": "Infrastruktur/Betrieb", "start_route": "/", "hidden_routes": []},
        )

    def _post(self, client, path, body=None, headers=None):
        return client.post(
            path,
            data=json.dumps(body if body is not None else {}),
            content_type="application/json",
            headers=headers or {},
        )

    def _put(self, client, path, body=None, headers=None):
        return client.put(
            path,
            data=json.dumps(body if body is not None else {}),
            content_type="application/json",
            headers=headers or {},
        )

    def _enable_protection(self, client=None):
        res = self._post(client or self.client, "/api/v1/auth/protection", {"enabled": True, "password": PASSWORD})
        self.assertEqual(res.status_code, 200, res.content)
        return res

    # -- 1. Token-Anlage: Standard DEVELOPER, wählbare Rolle, in Token-Liste sichtbar --------

    def test_create_token_defaults_to_developer_and_exposes_role_in_list(self):
        self._enable_protection()
        created = self._post(self.client, "/api/v1/auth/tokens", {"name": "Worker Standard"})
        self.assertEqual(created.status_code, 200, created.content)
        data = created.json()
        self.assertEqual(data["role"], "DEVELOPER")

        stored = SystemSettings.get_solo().api_tokens
        self.assertEqual(stored[0]["role"], "DEVELOPER")

        listed = self.client.get("/api/v1/auth/tokens").json()
        self.assertEqual(listed[0]["role"], "DEVELOPER")

    def test_create_token_allows_selecting_role_and_rejects_invalid_role(self):
        self._enable_protection()
        arch = self._post(self.client, "/api/v1/auth/tokens", {"name": "Architekt-Bot", "role": "ARCHITECT"})
        self.assertEqual(arch.status_code, 200, arch.content)
        self.assertEqual(arch.json()["role"], "ARCHITECT")

        invalid = self._post(self.client, "/api/v1/auth/tokens", {"name": "Ungültig", "role": "SUPERADMIN"})
        self.assertEqual(invalid.status_code, 400)

    # -- 2. DEVELOPER-Token kann sich per Header nicht zu ADMIN machen -----------------------

    def test_developer_token_cannot_escalate_to_admin_via_headers_or_creator_profile(self):
        self._enable_protection()
        # Auch wenn ein Admin-Nutzer den Token erstellt hat, zählt allein die feste Token-Rolle DEVELOPER
        created = write_protection.create_token("CI-Entwickler", created_by="admin", role="DEVELOPER")
        token = created["token"]

        request = self.factory.get(
            "/api/v1/tasks",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_KIKOKON_ROLE="ADMIN",
            HTTP_X_KIKOKON_USER="admin",
        )
        identity = self.auth(request)
        self.assertIsNotNone(identity)
        self.assertEqual(identity["role"], "DEVELOPER")
        self.assertEqual(request.tw_role, "DEVELOPER")

        # Kein Spoofing von X-KIKokon-User bei Token-Status
        status_res = Client().get(
            "/api/v1/auth/status",
            headers={
                "Authorization": f"Bearer {token}",
                "X-KIKokon-User": "spoofed-user",
                "X-KIKokon-Role": "ADMIN",
            },
        )
        self.assertEqual(status_res.status_code, 200)
        self.assertEqual(status_res.json()["username"], "admin")
        self.assertEqual(status_res.json()["role"], "DEVELOPER")

        # Rollenprofil-Bearbeitung (ADMIN) bleibt 403 trotz X-KIKokon-Role: ADMIN
        api_client = Client()
        rp_res = self._put(
            api_client,
            "/api/v1/settings/role-profiles/OPERATOR",
            {"label": "Gekapert", "start_route": "/", "hidden_routes": []},
            headers={
                "Authorization": f"Bearer {token}",
                "X-KIKokon-Role": "ADMIN",
                "X-KIKokon-User": "admin",
            },
        )
        self.assertEqual(rp_res.status_code, 403)

        # Architektur-Freigabe (ARCHITECT/ADMIN) bleibt 403 trotz X-KIKokon-Role: ADMIN
        arch_res = self._post(
            api_client,
            f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-architecture",
            headers={
                "Authorization": f"Bearer {token}",
                "X-KIKokon-Role": "ADMIN",
                "X-KIKokon-User": "admin",
            },
        )
        self.assertEqual(arch_res.status_code, 403)

    # -- 3. Sitzung ignoriert X-KIKokon-Role und X-KIKokon-User --------------------

    def test_session_ignores_role_and_user_headers(self):
        self._enable_protection()
        browser = Client()
        login_res = self._post(
            browser,
            "/api/v1/auth/login",
            {"username": "alex", "role": "DEVELOPER", "password": PASSWORD},
        )
        self.assertEqual(login_res.status_code, 200, login_res.content)
        self.assertEqual(login_res.json()["role"], "DEVELOPER")

        rp_res = self._put(
            browser,
            "/api/v1/settings/role-profiles/OPERATOR",
            {"label": "Gekapert", "start_route": "/", "hidden_routes": []},
            headers={"X-KIKokon-Role": "ADMIN", "X-KIKokon-User": "admin"},
        )
        self.assertEqual(rp_res.status_code, 403)

        arch_res = self._post(
            browser,
            f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-architecture",
            headers={"X-KIKokon-Role": "ARCHITECT", "X-KIKokon-User": "admin"},
        )
        self.assertEqual(arch_res.status_code, 403)

    def test_login_respects_user_profile_role_over_payload_role(self):
        self._enable_protection()
        browser = Client()
        login_res = self._post(
            browser,
            "/api/v1/auth/login",
            {"username": "anna", "role": "ADMIN", "password": PASSWORD},
        )
        self.assertEqual(login_res.status_code, 200, login_res.content)
        self.assertEqual(login_res.json()["role"], "DEVELOPER")

        rp_res = self._put(
            browser,
            "/api/v1/settings/role-profiles/OPERATOR",
            {"label": "Gekapert", "start_route": "/", "hidden_routes": []},
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(rp_res.status_code, 403)

    # -- 4. Fester KIKOKON_API_TOKEN nutzt konfigurierbare Rolle statt ADMIN/Header -----

    def test_fixed_api_token_role_defaults_to_developer_and_ignores_headers(self):
        self.assertEqual(getattr(settings, "KIKOKON_API_TOKEN_ROLE", None), "DEVELOPER")
        with override_settings(KIKOKON_API_TOKEN="fest-token", KIKOKON_API_TOKEN_ROLE="DEVELOPER"):
            req = self.factory.get(
                "/api/v1/tasks",
                HTTP_AUTHORIZATION="Bearer fest-token",
                HTTP_X_KIKOKON_ROLE="ADMIN",
                HTTP_X_KIKOKON_USER="admin",
            )
            identity = self.auth(req)
            self.assertIsNotNone(identity)
            self.assertEqual(identity["role"], "DEVELOPER")
            self.assertNotEqual(identity["username"], "admin")

            client = Client()
            rp_res = self._put(
                client,
                "/api/v1/settings/role-profiles/OPERATOR",
                {"label": "Gekapert", "start_route": "/", "hidden_routes": []},
                headers={
                    "Authorization": "Bearer fest-token",
                    "X-KIKokon-Role": "ADMIN",
                    "X-KIKokon-User": "admin",
                },
            )
            self.assertEqual(rp_res.status_code, 403)

    def test_fixed_api_token_uses_configured_role(self):
        with override_settings(KIKOKON_API_TOKEN="fest-token", KIKOKON_API_TOKEN_ROLE="ARCHITECT"):
            req = self.factory.get(
                "/api/v1/tasks",
                HTTP_AUTHORIZATION="Bearer fest-token",
                HTTP_X_KIKOKON_ROLE="ADMIN",
                HTTP_X_KIKOKON_USER="admin",
            )
            identity = self.auth(req)
            self.assertIsNotNone(identity)
            self.assertEqual(identity["role"], "ARCHITECT")

            client = Client()
            rp_res = self._put(
                client,
                "/api/v1/settings/role-profiles/OPERATOR",
                {"label": "Betrieb", "start_route": "/logs", "hidden_routes": []},
                headers={"Authorization": "Bearer fest-token", "X-KIKokon-Role": "DEVELOPER"},
            )
            self.assertEqual(rp_res.status_code, 403, rp_res.content)

    # -- 5. X-KIKokon-User nur im offenen Heimnetz-Modus ohne Schreibschutz -------------

    def test_user_header_allowed_only_in_open_homelab_without_write_protection(self):
        # Offen (Schreibschutz aus): X-KIKokon-User bleibt als Komfort erlaubt
        req_open = self.factory.get(
            "/api/v1/tasks",
            HTTP_X_KIKOKON_USER="DrLeitner",
            HTTP_X_KIKOKON_ROLE="ARCHITECT",
        )
        open_id = self.auth(req_open)
        self.assertEqual(open_id["username"], "DrLeitner")
        self.assertEqual(open_id["role"], "ARCHITECT")

        # Schreibschutz an (unangemeldeter Lese-Aufruf): Header werden ignoriert
        self._enable_protection()
        req_protected = self.factory.get(
            "/api/v1/tasks",
            HTTP_X_KIKOKON_USER="admin",
            HTTP_X_KIKOKON_ROLE="ADMIN",
        )
        prot_id = self.auth(req_protected)
        self.assertIsNotNone(prot_id)
        self.assertNotEqual(prot_id["username"], "admin")
        self.assertEqual(prot_id["role"], "DEVELOPER")

    # -- 6. Abwärtskompatible Migration: vorhandene Tokens erhalten ARCHITECT ----------------

    def test_migration_assigns_architect_to_existing_tokens_and_preserves_explicit_roles(self):
        cfg = SystemSettings.get_solo()
        cfg.api_tokens = [
            {"id": "legacy1", "name": "Alt-Token", "hash": "a" * 64, "created_at": "2026-12-01T10:00:00Z", "created_by": "morgan"},
            {"id": "new1", "name": "Dev-Token", "role": "DEVELOPER", "hash": "b" * 64, "created_at": "2026-12-20T10:00:00Z", "created_by": "morgan"},
        ]
        cfg.save(update_fields=["api_tokens"])

        migration_mod = importlib.import_module("apps.system_settings.migrations.0043_api_token_roles")
        migration_mod.backfill_api_token_roles(django_apps, None)

        cfg.refresh_from_db()
        by_id = {t["id"]: t for t in cfg.api_tokens}
        self.assertEqual(by_id["legacy1"]["role"], "ARCHITECT")
        self.assertEqual(by_id["new1"]["role"], "DEVELOPER")

    # -- 7. Architektur-Freigabe & Rollenprofile verlangen passende Rolle --------------------

    def test_architecture_approval_and_role_profiles_enforce_token_roles(self):
        self._enable_protection()
        dev_token = self._post(self.client, "/api/v1/auth/tokens", {"name": "Dev", "role": "DEVELOPER"}).json()["token"]
        arch_token = self._post(self.client, "/api/v1/auth/tokens", {"name": "Arch", "role": "ARCHITECT"}).json()["token"]
        admin_token = self._post(self.client, "/api/v1/auth/tokens", {"name": "Adm", "role": "ADMIN"}).json()["token"]

        client = Client()
        # DEVELOPER darf weder Rollenprofile ändern noch Architektur freigeben (auch nicht mit Header)
        self.assertEqual(
            self._put(
                client,
                "/api/v1/settings/role-profiles/OPERATOR",
                {"label": "Betrieb", "start_route": "/", "hidden_routes": []},
                headers={"Authorization": f"Bearer {dev_token}", "X-KIKokon-Role": "ADMIN"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self._post(
                client,
                f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-architecture",
                headers={"Authorization": f"Bearer {dev_token}", "X-KIKokon-Role": "ARCHITECT"},
            ).status_code,
            403,
        )

        # ARCHITECT darf Architektur freigeben; Rollenprofile erfordern ADMIN.
        self.assertEqual(
            self._put(
                client,
                "/api/v1/settings/role-profiles/OPERATOR",
                {"label": "Betrieb Arch", "start_route": "/logs", "hidden_routes": []},
                headers={"Authorization": f"Bearer {arch_token}"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self._post(
                client,
                f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-architecture",
                headers={"Authorization": f"Bearer {arch_token}"},
            ).status_code,
            200,
        )

        # ADMIN darf Rollenprofile ändern und Architektur freigeben
        thread2 = ProjectThread.objects.create(project=self.project, title="Arch-Gate 2", phase="ARCH_APPROVAL")
        self.assertEqual(
            self._put(
                client,
                "/api/v1/settings/role-profiles/OPERATOR",
                {"label": "Betrieb Admin", "start_route": "/logs", "hidden_routes": []},
                headers={"Authorization": f"Bearer {admin_token}"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self._post(
                client,
                f"/api/v1/projects/{self.project.id}/threads/{thread2.id}/approve-architecture",
                headers={"Authorization": f"Bearer {admin_token}"},
            ).status_code,
            200,
        )

    # -- 8. TW-399: Token- und Schreibschutz-Verwaltung nur für ADMIN / ARCHITECT ------------

    def test_non_admin_tokens_cannot_manage_tokens_or_write_protection(self):
        self._enable_protection()
        existing = self._post(
            self.client, "/api/v1/auth/tokens", {"name": "Bestehend", "role": "DEVELOPER"}
        ).json()
        existing_id = existing["id"]

        for forbidden_role in ("DEVELOPER", "PRODUCT_OWNER", "OPERATOR", "SECURITY"):
            with self.subTest(role=forbidden_role):
                actor_token = write_protection.create_token(
                    f"Actor-{forbidden_role}", created_by="admin", role=forbidden_role
                )["token"]
                count_before = len(SystemSettings.get_solo().api_tokens)
                headers = {
                    "Authorization": f"Bearer {actor_token}",
                    "X-KIKokon-Role": "ADMIN",
                    "X-KIKokon-User": "admin",
                }
                client = Client()

                create_res = self._post(
                    client,
                    "/api/v1/auth/tokens",
                    {"name": "Eskalation", "role": "ADMIN"},
                    headers=headers,
                )
                self.assertEqual(create_res.status_code, 403, create_res.content)

                revoke_existing_res = client.delete(
                    f"/api/v1/auth/tokens/{existing_id}", headers=headers
                )
                self.assertEqual(revoke_existing_res.status_code, 403, revoke_existing_res.content)

                revoke_missing_res = client.delete(
                    "/api/v1/auth/tokens/existiert-nicht", headers=headers
                )
                self.assertEqual(revoke_missing_res.status_code, 403, revoke_missing_res.content)

                disable_res = self._post(
                    client,
                    "/api/v1/auth/protection",
                    {"enabled": False},
                    headers=headers,
                )
                self.assertEqual(disable_res.status_code, 403, disable_res.content)

                change_pw_res = self._post(
                    client,
                    "/api/v1/auth/protection",
                    {"enabled": True, "password": "gekapert-passwort"},
                    headers=headers,
                )
                self.assertEqual(change_pw_res.status_code, 403, change_pw_res.content)

                self.assertTrue(write_protection.is_enabled())
                self.assertTrue(write_protection.verify_password(PASSWORD))
                self.assertFalse(write_protection.verify_password("gekapert-passwort"))
                stored_tokens = SystemSettings.get_solo().api_tokens
                self.assertEqual(len(stored_tokens), count_before)
                self.assertTrue(any(t["id"] == existing_id for t in stored_tokens))

    def test_non_admin_session_cannot_manage_tokens_or_write_protection(self):
        self._enable_protection()
        existing = self._post(
            self.client, "/api/v1/auth/tokens", {"name": "Geschützt", "role": "ARCHITECT"}
        ).json()
        existing_id = existing["id"]

        for username, requested_role, expected_role in (
            ("anna", "ADMIN", "DEVELOPER"),
            ("po_musterland", "PRODUCT_OWNER", "PRODUCT_OWNER"),
        ):
            with self.subTest(username=username):
                browser = Client()
                login_res = self._post(
                    browser,
                    "/api/v1/auth/login",
                    {"username": username, "role": requested_role, "password": PASSWORD},
                )
                self.assertEqual(login_res.status_code, 200, login_res.content)
                self.assertEqual(login_res.json()["role"], expected_role)

                spoofed = {"X-KIKokon-Role": "ADMIN", "X-KIKokon-User": "admin"}
                self.assertEqual(
                    self._post(
                        browser,
                        "/api/v1/auth/tokens",
                        {"name": "Session-Eskalation", "role": "ADMIN"},
                        headers=spoofed,
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    browser.delete(f"/api/v1/auth/tokens/{existing_id}", headers=spoofed).status_code,
                    403,
                )
                self.assertEqual(
                    self._post(
                        browser,
                        "/api/v1/auth/protection",
                        {"enabled": False},
                        headers=spoofed,
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self._post(
                        browser,
                        "/api/v1/auth/protection",
                        {"enabled": True, "password": "session-gekapert"},
                        headers=spoofed,
                    ).status_code,
                    403,
                )

                self.assertTrue(write_protection.is_enabled())
                self.assertTrue(write_protection.verify_password(PASSWORD))
                self.assertTrue(any(t["id"] == existing_id for t in SystemSettings.get_solo().api_tokens))

    def test_admin_and_architect_can_manage_tokens_and_write_protection(self):
        self._enable_protection()
        arch_token = self._post(
            self.client, "/api/v1/auth/tokens", {"name": "Arch", "role": "ARCHITECT"}
        ).json()["token"]
        admin_token = self._post(
            self.client, "/api/v1/auth/tokens", {"name": "Adm", "role": "ADMIN"}
        ).json()["token"]

        # ARCHITECT darf Tokens anlegen/widerrufen und Schreibschutz inkl. Passwort verwalten
        arch_headers = {"Authorization": f"Bearer {arch_token}", "X-KIKokon-Role": "DEVELOPER"}
        arch_created = self._post(
            Client(), "/api/v1/auth/tokens", {"name": "Von-Arch", "role": "DEVELOPER"}, headers=arch_headers
        )
        self.assertEqual(arch_created.status_code, 200, arch_created.content)
        self.assertEqual(
            Client().delete(f"/api/v1/auth/tokens/{arch_created.json()['id']}", headers=arch_headers).status_code,
            200,
        )
        self.assertEqual(
            self._post(
                Client(),
                "/api/v1/auth/protection",
                {"enabled": True, "password": "arch-passwort-123"},
                headers=arch_headers,
            ).status_code,
            200,
        )
        self.assertTrue(write_protection.verify_password("arch-passwort-123"))

        # ADMIN darf Tokens anlegen/widerrufen und Schreibschutz ausschalten
        admin_headers = {"Authorization": f"Bearer {admin_token}", "X-KIKokon-Role": "DEVELOPER"}
        admin_created = self._post(
            Client(), "/api/v1/auth/tokens", {"name": "Von-Admin", "role": "ADMIN"}, headers=admin_headers
        )
        self.assertEqual(admin_created.status_code, 200, admin_created.content)
        self.assertEqual(
            Client().delete(f"/api/v1/auth/tokens/{admin_created.json()['id']}", headers=admin_headers).status_code,
            200,
        )
        self.assertEqual(
            self._post(
                Client(), "/api/v1/auth/protection", {"enabled": False}, headers=admin_headers
            ).status_code,
            200,
        )
        self.assertFalse(write_protection.is_enabled())

    def test_fixed_api_token_enforces_role_for_token_and_protection_management(self):
        self._enable_protection()
        existing_id = self._post(
            self.client, "/api/v1/auth/tokens", {"name": "Bestand", "role": "DEVELOPER"}
        ).json()["id"]

        with override_settings(KIKOKON_API_TOKEN="fest-dev", KIKOKON_API_TOKEN_ROLE="DEVELOPER"):
            dev_headers = {"Authorization": "Bearer fest-dev", "X-KIKokon-Role": "ADMIN"}
            self.assertEqual(
                self._post(Client(), "/api/v1/auth/tokens", {"name": "Neu", "role": "ADMIN"}, headers=dev_headers).status_code,
                403,
            )
            self.assertEqual(
                Client().delete(f"/api/v1/auth/tokens/{existing_id}", headers=dev_headers).status_code,
                403,
            )
            self.assertEqual(
                self._post(Client(), "/api/v1/auth/protection", {"enabled": False}, headers=dev_headers).status_code,
                403,
            )

        with override_settings(KIKOKON_API_TOKEN="fest-admin", KIKOKON_API_TOKEN_ROLE="ADMIN"):
            admin_headers = {"Authorization": "Bearer fest-admin", "X-KIKokon-Role": "DEVELOPER"}
            created = self._post(
                Client(), "/api/v1/auth/tokens", {"name": "Via-Admin-Env", "role": "DEVELOPER"}, headers=admin_headers
            )
            self.assertEqual(created.status_code, 200, created.content)
            self.assertEqual(
                Client().delete(f"/api/v1/auth/tokens/{created.json()['id']}", headers=admin_headers).status_code,
                200,
            )
            self.assertEqual(
                self._post(Client(), "/api/v1/auth/protection", {"enabled": True}, headers=admin_headers).status_code,
                200,
            )
