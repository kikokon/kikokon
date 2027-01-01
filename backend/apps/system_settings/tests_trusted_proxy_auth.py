"""TW-389: Identitäts-Header (X-Forwarded-User/Role/Groups) nur von vertrauten Proxys annehmen."""
import json
import re
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, RequestFactory, TestCase, override_settings

from apps.collaboration.models import UserProfile
from apps.tasks.models import Task
from config.auth import KIKokonAuth, ProxyAccessDenied

PASSWORD = "sicheres-passwort"
PROXY_SECRET = "test-proxy-geheimnis-0123456789-abcdef"
NGINX_CONF_PATH = Path(__file__).resolve().parents[3] / "docker" / "nginx.conf"


class TrustedProxyAuthTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.auth = KIKokonAuth()
        self.task = Task.objects.create(title="Bestehend")

        self.dev_user = User.objects.create(username="anna")
        UserProfile.objects.create(user=self.dev_user, display_name="Anna Dev", role="DEVELOPER")

        self.po_user = User.objects.create(username="paula")
        UserProfile.objects.create(user=self.po_user, display_name="Paula PO", role="PRODUCT_OWNER")

    def _post(self, client, path, body=None, headers=None, **extra):
        return client.post(
            path,
            data=json.dumps(body or {}),
            content_type="application/json",
            headers={"Origin": "http://testserver", **(headers or {})},
            **extra,
        )

    # -- 1. Standard ohne vertraute Proxys: alle X-Forwarded-*-Header werden ignoriert --------

    def test_trusted_proxies_setting_is_empty_by_default(self):
        self.assertEqual(getattr(settings, "KIKOKON_TRUSTED_PROXIES", None), [])

    @override_settings(INSTANCE_MODE="openshift", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
    def test_without_trusted_proxies_openshift_ignores_forwarded_headers(self):
        res = self.client.get(
            "/api/v1/tasks",
            headers={
                "X-Forwarded-User": "paula",
                "X-Forwarded-Role": "ADMIN",
                "X-Forwarded-Groups": "tw-admins",
            },
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(res.status_code, 401)

    @override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
    @patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
    def test_without_trusted_proxies_forwarded_headers_cannot_bypass_write_protection(self):
        res = self._post(self.client, "/api/v1/auth/setup", {"username": "admin", "password": PASSWORD})
        self.assertEqual(res.status_code, 200)

        stranger = Client()
        blocked = self._post(
            stranger,
            "/api/v1/tasks",
            {"title": "Eingeschleust"},
            headers={
                "X-Forwarded-User": "admin",
                "X-Forwarded-Role": "ADMIN",
                "X-Forwarded-Groups": "tw-admins",
            },
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(blocked.status_code, 401)
        self.assertEqual(Task.objects.count(), 1)

    @override_settings(
        INSTANCE_MODE="local-pc",
        KIKOKON_API_TOKEN="",
        KIKOKON_TRUSTED_PROXIES=[],
        KIKOKON_PROXY_GROUP_ROLES={"tw-admins": "ADMIN"},
    )
    def test_without_trusted_proxies_homelab_ignores_all_forwarded_identity_headers(self):
        request = self.factory.get(
            "/api/v1/tasks",
            REMOTE_ADDR="127.0.0.1",
            HTTP_X_FORWARDED_USER="spoofed_admin",
            HTTP_X_FORWARDED_ROLE="ADMIN",
            HTTP_X_FORWARDED_GROUPS="tw-admins",
        )
        identity = self.auth(request)
        self.assertIsNone(identity)

    # -- 2. Mit vertrauter Proxy-Adresse ------------------------------------------------------

    @override_settings(
        INSTANCE_MODE="openshift",
        KIKOKON_API_TOKEN="",
        KIKOKON_TRUSTED_PROXIES=["10.0.0.10"],
        KIKOKON_PROXY_SECRET=PROXY_SECRET,
    )
    def test_untrusted_source_ip_is_rejected_even_with_spoofed_x_forwarded_for(self):
        res = self.client.get(
            "/api/v1/tasks",
            headers={
                "X-Forwarded-User": "anna",
                "X-Forwarded-Role": "ADMIN",
                "X-Forwarded-For": "10.0.0.10",
            },
            REMOTE_ADDR="10.0.0.99",
        )
        self.assertEqual(res.status_code, 401)

    @override_settings(
        INSTANCE_MODE="openshift",
        KIKOKON_API_TOKEN="",
        KIKOKON_TRUSTED_PROXIES=["10.0.0.10"],
        KIKOKON_PROXY_SECRET=PROXY_SECRET,
    )
    def test_trusted_proxy_accepts_user_and_reads_role_from_profile_ignoring_forwarded_role(self):
        request = self.factory.get(
            "/api/v1/tasks",
            REMOTE_ADDR="10.0.0.10",
            HTTP_X_KIKOKON_PROXY_SECRET=PROXY_SECRET,
            HTTP_X_FORWARDED_USER="anna",
            HTTP_X_FORWARDED_ROLE="ADMIN",
        )
        identity = self.auth(request)
        self.assertIsNotNone(identity)
        self.assertEqual(identity["username"], "anna")
        self.assertEqual(identity["display_name"], "Anna Dev")
        self.assertEqual(identity["role"], "DEVELOPER")
        self.assertEqual(request.tw_username, "anna")
        self.assertEqual(request.tw_role, "DEVELOPER")

    @override_settings(
        INSTANCE_MODE="openshift",
        KIKOKON_API_TOKEN="",
        KIKOKON_TRUSTED_PROXIES=["10.128.0.0/14"],
        KIKOKON_PROXY_SECRET=PROXY_SECRET,
    )
    def test_trusted_proxy_cidr_enforces_profile_role_on_api_endpoint(self):
        # Anna hat Rolle DEVELOPER im Profil -> X-Forwarded-Role: ADMIN darf keine PO/ADMIN-Aktion erlauben
        denied = self._post(
            self.client,
            f"/api/v1/tasks/{self.task.id}/dummy/summary/retry",
            {},
            headers={"X-Forwarded-User": "anna", "X-Forwarded-Role": "ADMIN"},
            REMOTE_ADDR="10.129.0.45",
            HTTP_X_KIKOKON_PROXY_SECRET=PROXY_SECRET,
        )
        self.assertEqual(denied.status_code, 403)

        # Paula hat Rolle PRODUCT_OWNER im Profil -> passiert die Rollenprüfung (409 wegen Task-Phase, nicht 401/403)
        allowed = self._post(
            self.client,
            f"/api/v1/tasks/{self.task.id}/dummy/summary/retry",
            {},
            headers={"X-Forwarded-User": "paula", "X-Forwarded-Role": "DEVELOPER"},
            REMOTE_ADDR="10.129.0.45",
            HTTP_X_KIKOKON_PROXY_SECRET=PROXY_SECRET,
        )
        self.assertEqual(allowed.status_code, 409)

    @override_settings(
        INSTANCE_MODE="openshift",
        KIKOKON_API_TOKEN="",
        KIKOKON_TRUSTED_PROXIES=["10.0.0.10"],
        KIKOKON_PROXY_SECRET=PROXY_SECRET,
    )
    def test_trusted_proxy_unknown_user_is_denied_despite_forwarded_role(self):
        request = self.factory.get(
            "/api/v1/tasks",
            REMOTE_ADDR="10.0.0.10",
            HTTP_X_KIKOKON_PROXY_SECRET=PROXY_SECRET,
            HTTP_X_FORWARDED_USER="neuling",
            HTTP_X_FORWARDED_ROLE="ADMIN",
        )
        with self.assertRaises(ProxyAccessDenied):
            self.auth(request)

    @override_settings(
        INSTANCE_MODE="openshift",
        KIKOKON_API_TOKEN="",
        KIKOKON_TRUSTED_PROXIES=["10.0.0.10"],
        KIKOKON_PROXY_SECRET=PROXY_SECRET,
        KIKOKON_PROXY_GROUP_ROLES={"tw-po": "PRODUCT_OWNER", "tw-admins": "ADMIN"},
        KIKOKON_PROXY_ROLE_SOURCE="profile",
    )
    def test_trusted_proxy_uses_group_mapping_for_user_without_profile_and_prefers_profile_if_present(self):
        req_group = self.factory.get(
            "/api/v1/tasks",
            REMOTE_ADDR="10.0.0.10",
            HTTP_X_KIKOKON_PROXY_SECRET=PROXY_SECRET,
            HTTP_X_FORWARDED_USER="neuling",
            HTTP_X_FORWARDED_ROLE="ADMIN",
            HTTP_X_FORWARDED_GROUPS="devs, tw-po",
        )
        identity_group = self.auth(req_group)
        self.assertIsNotNone(identity_group)
        self.assertEqual(identity_group["username"], "neuling")
        self.assertEqual(identity_group["role"], "PRODUCT_OWNER")

        # Profil-Rolle von Anna (DEVELOPER) bleibt führend vor Gruppen-Fallback
        req_profile = self.factory.get(
            "/api/v1/tasks",
            REMOTE_ADDR="10.0.0.10",
            HTTP_X_KIKOKON_PROXY_SECRET=PROXY_SECRET,
            HTTP_X_FORWARDED_USER="anna",
            HTTP_X_FORWARDED_GROUPS="tw-admins",
        )
        identity_profile = self.auth(req_profile)
        self.assertIsNotNone(identity_profile)
        self.assertEqual(identity_profile["role"], "DEVELOPER")

    # -- 3. nginx-Konfiguration leert alle drei Header vor proxy_pass -------------------------

    def test_nginx_conf_clears_forwarded_identity_headers_before_proxy_pass(self):
        content = NGINX_CONF_PATH.read_text(encoding="utf-8")
        for loc in ("/api/", "/media/"):
            block = re.search(rf"location\s+{re.escape(loc)}\s*\{{(?P<body>[^}}]*)\}}", content, re.DOTALL)
            self.assertIsNotNone(block, f"location {loc} fehlt in docker/nginx.conf")
            body = block.group("body")

            proxy_pass_pos = body.find("proxy_pass")
            self.assertGreater(proxy_pass_pos, 0)
            before_proxy_pass = body[:proxy_pass_pos]

            for header in ("X-Forwarded-User", "X-Forwarded-Role", "X-Forwarded-Groups"):
                pattern = rf'proxy_set_header\s+{re.escape(header)}\s+""\s*;'
                self.assertRegex(
                    before_proxy_pass,
                    pattern,
                    f"{header} muss in location {loc} vor proxy_pass auf leer gesetzt werden.",
                )

    # -- 4. Bestehende Browser-Anmeldung und API-Token bleiben unverändert --------------------

    @override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=["127.0.0.1"])
    @patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
    def test_browser_session_and_generated_api_token_work_unchanged(self):
        self.assertEqual(
            self._post(self.client, "/api/v1/auth/setup", {"username": "admin", "password": PASSWORD}).status_code,
            200,
        )
        token = self._post(self.client, "/api/v1/auth/tokens", {"name": "Worker"}).json()["token"]

        self.po_user.set_password(PASSWORD)
        self.po_user.save(update_fields=["password"])
        browser = Client()
        login_res = self._post(browser, "/api/v1/auth/login", {"username": "paula", "password": PASSWORD})
        self.assertEqual(login_res.status_code, 200)
        self.assertEqual(
            self._post(
                browser,
                "/api/v1/tasks",
                {"title": "Browser Task"},
                headers={"X-Forwarded-User": "", "X-Forwarded-Role": "", "X-Forwarded-Groups": ""},
            ).status_code,
            201,
        )

        api_client = Client()
        self.assertEqual(
            self._post(api_client, "/api/v1/tasks", {"title": "Token Task"}, headers={"Authorization": f"Bearer {token}"}).status_code,
            201,
        )

    @override_settings(INSTANCE_MODE="openshift", KIKOKON_API_TOKEN="fest-secret", KIKOKON_TRUSTED_PROXIES=[])
    def test_fixed_api_token_works_unchanged(self):
        client = Client()
        self.assertEqual(client.get("/api/v1/tasks").status_code, 401)
        self.assertEqual(
            client.get("/api/v1/tasks", headers={"Authorization": "Bearer fest-secret"}).status_code,
            200,
        )
        self.assertEqual(
            client.get("/api/v1/tasks", headers={"X-API-Key": "fest-secret"}).status_code,
            200,
        )
