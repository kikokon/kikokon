"""TW-569 (Befund S5): Schutz vor Schreibzugriffen fremder Webseiten (Origin/Referer, nur JSON, CSRF, Cookie-Flags)."""
from __future__ import annotations

import json
import re
import secrets
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from config.tests_organisation_profile import _valid_org_env
from apps.system_settings.tests_permissions_matrix import collect_registered_endpoints
from apps.tasks.models import Task
from apps.tasks.tests_file_delivery_auth import PNG_BYTES
from config import write_protection
from config.api import api as kikokon_api
from config.profiles import load_config, validate_startup_config

ADMIN_PW = secrets.token_urlsafe(24)
DEV_PW = secrets.token_urlsafe(24)
NGINX_CONF_PATH = Path(__file__).resolve().parents[3] / "docker" / "nginx.conf"



# Ausdrückliche Liste aller Datei-Upload-Endpunkte, die multipart/form-data annehmen dürfen.
EXPECTED_MULTIPART_ENDPOINTS = {
    ("POST", "/tasks/attachments"),
    ("POST", "/whiteboards/{board_id}/scene"),
    ("POST", "/ai/extract-document"),
    ("POST", "/design-mockups/{mockup_id}/upload-image"),
    ("POST", "/compliance/check-catalogs/import-file"),
    ("POST", "/projects/design-guides/import-file"),
    ("POST", "/projects/design-guides/{guide_id}/tokens"),
    ("POST", "/apex/stages/{stage_id}/credentials"),
    ("POST", "/container/stages/{stage_id}/secrets"),
    ("POST", "/projects/sbom-upload"),
}


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="",
    KIKOKON_TRUSTED_PROXIES=[],
    CORS_ALLOWED_ORIGINS=[],
    CSRF_TRUSTED_ORIGINS=[],
)
@patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
class WriteOriginJsonCsrfTests(TestCase):
    def setUp(self):
        write_protection.complete_initial_setup("admin", ADMIN_PW)
        write_protection.set_enabled(True)
        write_protection.create_account("dev-s5", DEV_PW, role="DEVELOPER")
        self.admin_token = write_protection.create_token("S5-Admin-Tok", created_by="admin", role="ADMIN")["token"]
        self.dev_token = write_protection.create_token("S5-Dev-Tok", created_by="admin", role="DEVELOPER")["token"]
        self.task = Task.objects.create(title="Ausgangs-Task")

    def test_foreign_origin_cannot_write_with_existing_session(self):
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.post(
            "/api/v1/auth/login", {"username": "admin", "password": ADMIN_PW},
            content_type="application/json", headers={"Origin": "http://testserver"},
        ).status_code, 200)
        response = browser.post(
            "/api/v1/tasks", {"title": "Fremder Zugriff"}, content_type="application/json",
            headers={"Origin": "https://foreign.example.org"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Task.objects.count(), 1)

    def _logged_in_browser(self, username: str = "admin", password: str = ADMIN_PW) -> tuple[Client, str]:
        """Erstellt einen echten Browser-Client mit aktiver CSRF-Prüfung, Anmeldung und CSRF-Cookie."""
        browser = Client(enforce_csrf_checks=True)
        status_res = browser.get("/api/v1/auth/status")
        self.assertEqual(status_res.status_code, 200)
        self.assertIn(settings.CSRF_COOKIE_NAME, browser.cookies)
        old_token = browser.cookies[settings.CSRF_COOKIE_NAME].value

        login_res = browser.post(
            "/api/v1/auth/login",
            data=json.dumps({"username": username, "password": password}),
            content_type="application/json",
            headers={
                "Origin": "http://testserver",
                "X-CSRFToken": browser.cookies[settings.CSRF_COOKIE_NAME].value,
            },
        )
        self.assertEqual(login_res.status_code, 200, login_res.content)
        self.assertIn(settings.SESSION_COOKIE_NAME, browser.cookies)
        self.assertIn(settings.CSRF_COOKIE_NAME, browser.cookies)
        self.assertNotEqual(old_token, browser.cookies[settings.CSRF_COOKIE_NAME].value)
        return browser, browser.cookies[settings.CSRF_COOKIE_NAME].value

    # -- 1. Fremde Origin / Referer werden abgelehnt -----------------------------------------

    def test_foreign_origin_rejected_with_session_cookie_and_valid_csrf(self):
        browser, csrf_token = self._logged_in_browser()
        res = browser.post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Von fremder Seite"}),
            content_type="application/json",
            headers={
                "Origin": "https://evil.example",
                "X-CSRFToken": csrf_token,
            },
        )
        self.assertEqual(res.status_code, 403, res.content)
        self.assertEqual(Task.objects.count(), 1)

    def test_null_origin_and_foreign_referer_rejected_with_session_cookie(self):
        browser, csrf_token = self._logged_in_browser()

        res_null = browser.post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Null-Origin"}),
            content_type="application/json",
            headers={"Origin": "null", "X-CSRFToken": csrf_token},
        )
        self.assertEqual(res_null.status_code, 403, res_null.content)

        res_ref = browser.post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Fremder Referer"}),
            content_type="application/json",
            headers={"Referer": "https://evil.example/angriff.html", "X-CSRFToken": csrf_token},
        )
        self.assertEqual(res_ref.status_code, 403, res_ref.content)
        self.assertEqual(Task.objects.count(), 1)

    def test_missing_origin_and_referer_rejected_for_session_cookie_write(self):
        browser, csrf_token = self._logged_in_browser()
        res = browser.post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Ohne Origin/Referer"}),
            content_type="application/json",
            headers={"X-CSRFToken": csrf_token},
        )
        self.assertEqual(res.status_code, 403, res.content)
        self.assertEqual(Task.objects.count(), 1)

    def test_same_origin_and_configured_allowed_origin_and_referer_succeed_with_csrf(self):
        browser, csrf_token = self._logged_in_browser()

        # Standard: eigene Adresse (http://testserver)
        res_same = browser.post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Eigene Origin"}),
            content_type="application/json",
            headers={"Origin": "http://testserver", "X-CSRFToken": csrf_token},
        )
        self.assertEqual(res_same.status_code, 201, res_same.content)

        # Eigener Referer ohne Origin
        res_ref = browser.put(
            f"/api/v1/tasks/{self.task.id}",
            data=json.dumps({"title": "Eigener Referer"}),
            content_type="application/json",
            headers={"Referer": "http://testserver/tasks", "X-CSRFToken": csrf_token},
        )
        self.assertEqual(res_ref.status_code, 200, res_ref.content)

        # Konfigurierte Origin aus CSRF_TRUSTED_ORIGINS
        with override_settings(CSRF_TRUSTED_ORIGINS=["https://ui.example.org"]):
            res_cfg = browser.post(
                "/api/v1/tasks",
                data=json.dumps({"title": "Konfigurierte Origin"}),
                content_type="application/json",
                headers={"Origin": "https://ui.example.org", "X-CSRFToken": csrf_token},
            )
            self.assertEqual(res_cfg.status_code, 201, res_cfg.content)

            # Anderer Port derselben Domain bleibt gesperrt
            res_wrong_port = browser.post(
                "/api/v1/tasks",
                data=json.dumps({"title": "Falscher Port"}),
                content_type="application/json",
                headers={"Origin": "https://ui.example.org:8443", "X-CSRFToken": csrf_token},
            )
            self.assertEqual(res_wrong_port.status_code, 403, res_wrong_port.content)

    def test_foreign_origin_rejected_even_when_write_protection_disabled_or_on_login(self):
        # Login von fremder Origin -> 403
        res_login = Client(enforce_csrf_checks=True).post(
            "/api/v1/auth/login",
            data=json.dumps({"username": "admin", "password": ADMIN_PW}),
            content_type="application/json",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(res_login.status_code, 403, res_login.content)

        # Schreibschutz aus -> fremde Origin trotzdem 403
        write_protection.set_enabled(False)
        res_open = Client(enforce_csrf_checks=True).post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Fremd trotz offenem Schutz"}),
            content_type="application/json",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(res_open.status_code, 403, res_open.content)

    # -- 2. CSRF-Token-Pflicht bei Sitzungs-Cookie -------------------------------------------

    def test_session_cookie_write_without_or_wrong_csrf_token_is_rejected(self):
        browser, _ = self._logged_in_browser()

        # Ohne X-CSRFToken -> 403
        res_missing = browser.post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Ohne CSRF"}),
            content_type="application/json",
            headers={"Origin": "http://testserver"},
        )
        self.assertEqual(res_missing.status_code, 403, res_missing.content)
        self.assertEqual(res_missing.json().get("code"), "csrf_failed")

        # Falsches X-CSRFToken -> 403
        res_wrong = browser.put(
            f"/api/v1/tasks/{self.task.id}",
            data=json.dumps({"title": "Falsches CSRF"}),
            content_type="application/json",
            headers={"Origin": "http://testserver", "X-CSRFToken": secrets.token_hex(16)},
        )
        self.assertEqual(res_wrong.status_code, 403, res_wrong.content)

        # DELETE ohne CSRF -> 403
        res_delete = browser.delete(
            f"/api/v1/tasks/{self.task.id}",
            content_type="application/json",
            headers={"Origin": "http://testserver"},
        )
        self.assertEqual(res_delete.status_code, 403, res_delete.content)

        # Logout mit Sitzungs-Cookie ohne CSRF -> 403
        res_logout = browser.post(
            "/api/v1/auth/logout",
            data=json.dumps({}),
            content_type="application/json",
            headers={"Origin": "http://testserver"},
        )
        self.assertEqual(res_logout.status_code, 403, res_logout.content)
        self.assertEqual(Task.objects.count(), 1)

    def test_cookie_alone_never_suffices_even_with_bogus_bearer_header(self):
        browser, _ = self._logged_in_browser()
        res = browser.post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Gefälschter Bearer + Cookie"}),
            content_type="application/json",
            headers={
                "Origin": "http://testserver",
                "Authorization": f"Bearer {secrets.token_urlsafe(24)}",
            },
        )
        self.assertEqual(res.status_code, 403, res.content)
        self.assertEqual(Task.objects.count(), 1)

    # -- 3. Nur application/json (außer ausdrücklich gekennzeichnete Datei-Uploads) ----------

    def test_form_and_text_content_types_rejected_with_415_for_session_and_bearer(self):
        browser, csrf_token = self._logged_in_browser()

        for ctype, body in (
            ("application/x-www-form-urlencoded", "title=Formular"),
            ("text/plain", '{"title":"TextPlain"}'),
            ("multipart/form-data; boundary=xyz", "--xyz\r\nContent-Disposition: form-data; name=\"title\"\r\n\r\nMulti\r\n--xyz--\r\n"),
        ):
            with self.subTest(content_type=ctype):
                res_sess = browser.post(
                    "/api/v1/tasks",
                    data=body,
                    content_type=ctype,
                    headers={"Origin": "http://testserver", "X-CSRFToken": csrf_token},
                )
                self.assertEqual(res_sess.status_code, 415, res_sess.content)

                res_tok = Client(enforce_csrf_checks=True).post(
                    "/api/v1/tasks",
                    data=body,
                    content_type=ctype,
                    headers={"Authorization": f"Bearer {self.dev_token}"},
                )
                self.assertEqual(res_tok.status_code, 415, res_tok.content)

        # Login lehnt Formular-Content-Type ebenfalls mit 415 ab
        res_login_form = Client(enforce_csrf_checks=True).post(
            "/api/v1/auth/login",
            data=f"username=admin&password={ADMIN_PW}",
            content_type="application/x-www-form-urlencoded",
            headers={"Origin": "http://testserver"},
        )
        self.assertEqual(res_login_form.status_code, 415, res_login_form.content)
        self.assertEqual(Task.objects.count(), 1)

    def test_marked_file_upload_accepts_multipart_only_with_csrf_and_allowed_origin(self):
        browser, csrf_token = self._logged_in_browser()

        def _upload_payload():
            return {
            "file": SimpleUploadedFile("shot.png", PNG_BYTES, content_type="image/png"),
                "task_id": str(self.task.id),
            }

        # Ohne CSRF -> 403
        res_no_csrf = browser.post(
            "/api/v1/tasks/attachments",
            data=_upload_payload(),
            headers={"Origin": "http://testserver"},
        )
        self.assertEqual(res_no_csrf.status_code, 403, res_no_csrf.content)

        # Fremde Origin trotz CSRF -> 403
        res_foreign = browser.post(
            "/api/v1/tasks/attachments",
            data=_upload_payload(),
            headers={"Origin": "https://evil.example", "X-CSRFToken": csrf_token},
        )
        self.assertEqual(res_foreign.status_code, 403, res_foreign.content)

        # Form-urlencoded auf Upload-Endpunkt -> 415
        res_urlencoded = browser.post(
            "/api/v1/tasks/attachments",
            data=f"task_id={self.task.id}",
            content_type="application/x-www-form-urlencoded",
            headers={"Origin": "http://testserver", "X-CSRFToken": csrf_token},
        )
        self.assertEqual(res_urlencoded.status_code, 415, res_urlencoded.content)

        # Mit CSRF und erlaubter Origin -> 200
        res_ok = browser.post(
            "/api/v1/tasks/attachments",
            data=_upload_payload(),
            headers={"Origin": "http://testserver", "X-CSRFToken": csrf_token},
        )
        self.assertEqual(res_ok.status_code, 200, res_ok.content)

    def test_all_and_only_documented_upload_endpoints_allow_multipart(self):
        from config.write_security import get_operation_multipart_policy

        endpoints = collect_registered_endpoints(kikokon_api)
        marked = set()
        for ep in endpoints:
            if not ep.is_write:
                continue
            policy = get_operation_multipart_policy(ep.operation.view_func)
            if policy is not None:
                marked.add(ep.key)
        self.assertEqual(marked, EXPECTED_MULTIPART_ENDPOINTS)

    # -- 4. Bearer-Token braucht kein CSRF und kein Origin -----------------------------------

    def test_valid_bearer_takes_precedence_over_cookie_but_cannot_log_out_session(self):
        browser, _ = self._logged_in_browser()
        headers = {"Authorization": f"Bearer {self.dev_token}"}
        response = browser.post(
            "/api/v1/tasks", {"title": "Token"}, content_type="application/json", headers=headers,
        )
        self.assertEqual(response.status_code, 201, response.content)
        response = browser.post(
            "/api/v1/auth/logout", {}, content_type="application/json",
            headers={**headers, "Origin": "http://testserver"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(browser.get("/api/v1/auth/status").json()["authenticated"])

    def test_bearer_token_works_without_csrf_and_without_origin(self):
        machine = Client(enforce_csrf_checks=True)
        res_create = machine.post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Per Bearer-Token"}),
            content_type="application/json",
            headers={"Authorization": f"Bearer {self.dev_token}"},
        )
        self.assertEqual(res_create.status_code, 201, res_create.content)
        created_id = res_create.json()["id"]

        # DELETE ohne Content-Type und ohne Body mit Bearer-Token funktioniert für bestehende Skripte
        res_del = machine.delete(
            f"/api/v1/tasks/{created_id}",
            headers={"Authorization": f"Bearer {self.admin_token}"},
        )
        self.assertEqual(res_del.status_code, 200, res_del.content)

        # Bearer-Token + fremde Origin wird dennoch abgelehnt
        res_foreign = machine.post(
            "/api/v1/tasks",
            data=json.dumps({"title": "Bearer + fremde Origin"}),
            content_type="application/json",
            headers={
                "Authorization": f"Bearer {self.dev_token}",
                "Origin": "https://evil.example",
            },
        )
        self.assertEqual(res_foreign.status_code, 403, res_foreign.content)

    # -- 5. Sitzungs-Cookie-Flags: SameSite=Lax/Strict, HttpOnly, Secure hinter HTTPS --------

    @override_settings(SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"))
    def test_session_cookie_attributes_http_and_https(self):
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertIn(settings.SESSION_COOKIE_SAMESITE, ("Lax", "Strict"))
        self.assertIn(settings.CSRF_COOKIE_SAMESITE, ("Lax", "Strict"))

        # Über HTTP (Heimnetz): HttpOnly + SameSite=Lax, nicht Secure
        http_client = Client(enforce_csrf_checks=True)
        res_http = http_client.post(
            "/api/v1/auth/login",
            data=json.dumps({"username": "admin", "password": ADMIN_PW}),
            content_type="application/json",
            headers={"Origin": "http://testserver"},
        )
        self.assertEqual(res_http.status_code, 200)
        sess_http = res_http.cookies[settings.SESSION_COOKIE_NAME]
        csrf_http = res_http.cookies[settings.CSRF_COOKIE_NAME]
        self.assertTrue(sess_http["httponly"])
        self.assertIn(sess_http["samesite"], ("Lax", "Strict"))
        self.assertFalse(bool(sess_http["secure"]))
        self.assertIn(csrf_http["samesite"], ("Lax", "Strict"))

        # Hinter HTTPS-Proxy (X-Forwarded-Proto: https): automatisch Secure=True auf Session & CSRF
        https_client = Client(enforce_csrf_checks=True)
        res_https = https_client.post(
            "/api/v1/auth/login",
            data=json.dumps({"username": "admin", "password": ADMIN_PW}),
            content_type="application/json",
            headers={
                "Host": "testserver",
                "Origin": "https://testserver",
                "X-Forwarded-Proto": "https",
            },
        )
        self.assertEqual(res_https.status_code, 200, res_https.content)
        sess_https = res_https.cookies[settings.SESSION_COOKIE_NAME]
        csrf_https = res_https.cookies[settings.CSRF_COOKIE_NAME]
        self.assertTrue(sess_https["httponly"])
        self.assertIn(sess_https["samesite"], ("Lax", "Strict"))
        self.assertTrue(bool(sess_https["secure"]))
        self.assertTrue(bool(csrf_https["secure"]))

    def test_organisation_profile_rejects_http_csrf_trusted_origins(self):
        cfg = load_config(
            environ=_valid_org_env(self, CSRF_TRUSTED_ORIGINS="http://app.example.org")
        )
        with self.assertRaisesRegex(ImproperlyConfigured, "CSRF_TRUSTED_ORIGINS"):
            validate_startup_config(cfg)

    def test_nginx_conf_preserves_http_host_port_for_origin_matching(self):
        content = NGINX_CONF_PATH.read_text(encoding="utf-8")
        block = re.search(r"location\s+/api/\s*\{(?P<body>.*?)^\s*\}", content, re.DOTALL | re.MULTILINE)
        self.assertIsNotNone(block)
        self.assertRegex(block.group("body"), r"proxy_set_header\s+Host\s+\$http_host\s*;")
