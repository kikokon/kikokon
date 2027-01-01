"""TW-395: Dateien (Anhänge & Entwurfsbilder) nur mit Anmeldung ausliefern + SVG-Sandbox-Header."""
import json
import struct
import zlib
from pathlib import Path
from unittest.mock import patch

from django.conf import settings as django_settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from apps.ai_assistant.models_mockup import DesignMockup
from apps.collaboration.models import UserProfile
from apps.tasks.models import Task, TaskAttachment
from config import write_protection

PASSWORD = "sicheres-passwort"
SPOOFED_HEADERS = {
    "X-KIKokon-User": "admin",
    "X-KIKokon-Role": "ADMIN",
    "X-Forwarded-User": "admin",
    "X-Forwarded-Role": "ADMIN",
}
SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script><rect width="10" height="10"/></svg>'


def _make_png(width: int = 2, height: int = 2) -> bytes:
    raw_rows = b"".join(b"\x00" + b"\x10\x20\x30" * width for _ in range(height))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw_rows)) + chunk(b"IEND", b"")


PNG_BYTES = _make_png()


@patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
class FileDeliveryAuthAndSvgHardeningTests(TestCase):
    def setUp(self):
        self.task = Task.objects.create(title="Dateischutz-Test")
        self.png_att = self._create_attachment("screenshot.png", "image/png", PNG_BYTES)
        self.svg_att = self._create_attachment("diagram.svg", "image/svg+xml", SVG_BYTES)
        self.mockup = DesignMockup.objects.create(
            task=self.task,
            title="Entwurfsbild",
            width=2,
            height=2,
            png_bytes=PNG_BYTES,
            render_status=DesignMockup.RenderStatus.READY,
        )
        self.user = User.objects.create_user(username="anna", password="test-password-123")

    def _create_attachment(self, filename: str, content_type: str, payload: bytes) -> TaskAttachment:
        ext = Path(filename).suffix.lower() or ".png"
        att = TaskAttachment(
            task=self.task,
            filename=filename,
            content_type=content_type,
            stored_name="",
            size_bytes=len(payload),
        )
        att_dir = Path(django_settings.DATA_DIR) / "attachments"
        att_dir.mkdir(parents=True, exist_ok=True)
        stored_name = f"{att.id}{ext}"
        (att_dir / stored_name).write_bytes(payload)
        att.stored_name = stored_name
        att.save()
        return att

    def _read_body(self, response) -> bytes:
        if getattr(response, "streaming", False):
            return b"".join(response.streaming_content)
        return response.content

    @property
    def png_url(self) -> str:
        return f"/api/v1/tasks/attachments/{self.png_att.id}/file"

    @property
    def svg_url(self) -> str:
        return f"/api/v1/tasks/attachments/{self.svg_att.id}/file"

    @property
    def mockup_url(self) -> str:
        return f"/api/v1/design-mockups/{self.mockup.id}/image"

    # -- 1. Pflichtanmeldung: beide Endpunkte liefern ohne Anmeldung 401 ----------------------

    @override_settings(INSTANCE_MODE="openshift", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
    def test_openshift_rejects_unauthenticated_attachment_and_mockup_downloads_with_401(self):
        client = Client()
        for url in (self.png_url, self.svg_url, self.mockup_url):
            with self.subTest(url=url):
                res = client.get(url, headers=SPOOFED_HEADERS)
                self.assertEqual(res.status_code, 401)

    @override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="strict-api-token", KIKOKON_TRUSTED_PROXIES=[])
    def test_configured_api_token_profile_rejects_unauthenticated_downloads_with_401(self):
        client = Client()
        for url in (self.png_url, self.svg_url, self.mockup_url):
            with self.subTest(url=url):
                res = client.get(url, headers=SPOOFED_HEADERS)
                self.assertEqual(res.status_code, 401)

    # -- 2. Authentifizierter Abruf: Sitzungs-Cookie (<img>), Token und vertrauter Proxy -----

    @override_settings(
        INSTANCE_MODE="openshift", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=["10.0.0.10"], KIKOKON_PROXY_SECRET="s" * 32,
    )
    def test_openshift_allows_trusted_proxy_but_no_django_session_for_images(self):
        UserProfile.objects.create(user=self.user, role="DEVELOPER")
        proxy_client = Client()
        proxy_headers = {"X-Forwarded-User": "anna", "X-KIKokon-Proxy-Secret": "s" * 32}
        att_res = proxy_client.get(self.png_url, headers=proxy_headers, REMOTE_ADDR="10.0.0.10")
        self.assertEqual(att_res.status_code, 200)
        self.assertEqual(self._read_body(att_res), PNG_BYTES)

        mockup_res = proxy_client.get(self.mockup_url, headers=proxy_headers, REMOTE_ADDR="10.0.0.10")
        self.assertEqual(mockup_res.status_code, 200)
        self.assertEqual(self._read_body(mockup_res), PNG_BYTES)

        session_client = Client()
        session_client.force_login(self.user)
        for url in (self.png_url, self.mockup_url):
            self.assertEqual(session_client.get(url).status_code, 401)
        with override_settings(INSTANCE_MODE="raspberry-pi"):  # im Heimbetrieb wie bisher
            for url in (self.png_url, self.mockup_url):
                self.assertEqual(self._read_body(session_client.get(url)), PNG_BYTES)

    @override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="strict-api-token", KIKOKON_TRUSTED_PROXIES=[])
    def test_strict_token_profile_allows_bearer_token_and_browser_session_cookie(self):
        token_client = Client()
        auth_headers = {"Authorization": "Bearer strict-api-token"}
        att_res = token_client.get(self.png_url, headers=auth_headers)
        self.assertEqual(att_res.status_code, 200)
        self.assertEqual(self._read_body(att_res), PNG_BYTES)

        mockup_res = token_client.get(self.mockup_url, headers=auth_headers)
        self.assertEqual(mockup_res.status_code, 200)
        self.assertEqual(self._read_body(mockup_res), PNG_BYTES)

        # Browser-Sitzungs-Cookie über /api/v1/auth/login (so laden <img>-Tags ohne Authorization-Header)
        write_protection.complete_initial_setup("admin", PASSWORD)
        write_protection.set_enabled(True)
        browser = Client()
        login_res = browser.post(
            "/api/v1/auth/login",
            data=json.dumps({"username": "admin", "password": PASSWORD}),
            content_type="application/json",
        )
        self.assertEqual(login_res.status_code, 200)

        att_cookie = browser.get(self.png_url)
        self.assertEqual(att_cookie.status_code, 200)
        self.assertEqual(self._read_body(att_cookie), PNG_BYTES)

        mockup_cookie = browser.get(self.mockup_url)
        self.assertEqual(mockup_cookie.status_code, 200)
        self.assertEqual(self._read_body(mockup_cookie), PNG_BYTES)

    # -- 3. Heimnetz: Anmeldung auch bei abgeschaltetem Schreibschutz ------------------------

    @override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
    def test_homelab_files_require_authentication_with_or_without_write_protection(self):
        client = Client()
        self.assertEqual(client.get(self.png_url).status_code, 401)
        self.assertEqual(client.get(self.mockup_url).status_code, 401)

        write_protection.complete_initial_setup("admin", PASSWORD)
        write_protection.set_enabled(True)

        stranger = Client()
        self.assertEqual(stranger.get(self.png_url).status_code, 401)
        self.assertEqual(stranger.get(self.mockup_url).status_code, 401)

    def test_ticket_attachments_require_admin(self):
        from apps.servicedesk.models import ServiceDeskTicket

        ticket = ServiceDeskTicket.objects.create(helix_ticket_id="ticket-test", title="Ticket")
        self.png_att.ticket = ticket
        self.png_att.task = None
        self.png_att.save()
        self.client.force_login(self.user)
        urls = (f"/api/v1/tasks/attachments?ticket_id={ticket.pk}", self.png_url)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(User.objects.create(username="admin-test", is_superuser=True))
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200)

    # -- 4. SVG-Härtung: Content-Disposition: attachment & Content-Security-Policy: sandbox --

    @override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
    def test_svg_attachment_sets_attachment_disposition_and_sandbox_csp(self):
        self.client.force_login(self.user)
        res = self.client.get(self.svg_url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self._read_body(res), SVG_BYTES)
        self.assertIn("image/svg+xml", res.headers.get("Content-Type", "").lower())
        disposition = res.headers.get("Content-Disposition", "")
        self.assertTrue(
            disposition.lower().startswith("attachment"),
            f"Erwartet Content-Disposition: attachment, erhalten: {disposition!r}",
        )
        self.assertEqual(res.headers.get("Content-Security-Policy"), "sandbox")

    @override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
    def test_svg_uploaded_via_api_with_generic_mime_or_svg_mime_gets_hardened_headers(self):
        self.client.force_login(self.user)
        self.client.defaults["HTTP_ORIGIN"] = "http://testserver"
        # Fall A: .svg-Datei mit generischem MIME-Typ
        generic_svg = SimpleUploadedFile("vector.svg", SVG_BYTES, content_type="application/octet-stream")
        up_a = self.client.post(
            "/api/v1/tasks/attachments",
            {"file": generic_svg, "task_id": str(self.task.id)},
        )
        self.assertEqual(up_a.status_code, 200, up_a.content)
        res_a = self.client.get(up_a.json()["url"])
        self.assertEqual(res_a.status_code, 200)
        self.assertTrue(res_a.headers.get("Content-Disposition", "").lower().startswith("attachment"))
        self.assertEqual(res_a.headers.get("Content-Security-Policy"), "sandbox")
        self._read_body(res_a)

        # Fall B: image/svg+xml mit nicht-.svg-Dateiendung
        disguised_svg = SimpleUploadedFile("preview.png", SVG_BYTES, content_type="image/svg+xml")
        up_b = self.client.post(
            "/api/v1/tasks/attachments",
            {"file": disguised_svg, "task_id": str(self.task.id)},
        )
        self.assertEqual(up_b.status_code, 200, up_b.content)
        res_b = self.client.get(up_b.json()["url"])
        self.assertEqual(res_b.status_code, 200)
        self.assertTrue(res_b.headers.get("Content-Disposition", "").lower().startswith("attachment"))
        self.assertEqual(res_b.headers.get("Content-Security-Policy"), "sandbox")
        self._read_body(res_b)

    @override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
    def test_png_attachment_remains_inline_without_sandbox_csp(self):
        self.client.force_login(self.user)
        res = self.client.get(self.png_url)
        self.assertEqual(res.status_code, 200)
        self._read_body(res)
        self.assertEqual(res.headers.get("Content-Type"), "image/png")
        self.assertFalse(res.headers.get("Content-Disposition", "").lower().startswith("attachment"))
        self.assertIsNone(res.headers.get("Content-Security-Policy"))
