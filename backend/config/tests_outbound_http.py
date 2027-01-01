from unittest.mock import MagicMock, patch

import requests
from django.test import SimpleTestCase, override_settings

from apps.ai_assistant.inventory_context import InventoryError, MAX_INVENTORY_BYTES, fetch_raw
from apps.compliance.catalog_import import CatalogImportError, MAX_CATALOG_BYTES, fetch_catalog_from_repo
from apps.projects.design_import import DesignImportError, MAX_BUNDLE_BYTES, fetch_design_file_from_repo
from config.outbound_http import CredentialedRequestError, credentialed_request


BASE = "https://git.example.org"
REPO = f"{BASE}/example/repo.git"
HEADERS = {"Authorization": "token test-token"}


@override_settings(FORGEJO_BASE_URL=BASE, FORGEJO_API_TOKEN="test-token")
class CredentialedRequestTests(SimpleTestCase):
    def test_redirect_is_blocked_without_second_http_request(self):
        response = requests.Response()
        response.status_code = 302
        response.headers["Location"] = "https://other.example.org/collect"
        response._content = b""
        response._content_consumed = True
        def send_response(request, **kwargs):
            response.request = request
            response.url = request.url
            return response

        with patch("requests.adapters.HTTPAdapter.send", side_effect=send_response) as send:
            with self.assertRaisesMessage(CredentialedRequestError, "HTTP-Weiterleitung (HTTP 302)"):
                credentialed_request(requests.get, f"{BASE}/api/v1/repos/example/repo", headers=HEADERS, timeout=5)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0].headers["Authorization"], HEADERS["Authorization"])

    def test_foreign_destinations_are_rejected_before_request(self):
        method = MagicMock()
        for url in (
            "https://other.example.org/api",
            "http://git.example.org/api",
            "https://git.example.org:8443/api",
            "https://git.example.org@other.example.org/api",
            "https://git.example.org.evil.example.org/api",
        ):
            with self.subTest(url=url), self.assertRaises(CredentialedRequestError):
                credentialed_request(method, url, headers=HEADERS, timeout=5)
        method.assert_not_called()

    def test_importers_abort_stream_as_soon_as_limit_is_exceeded(self):
        for fetch, error, limit in (
            (fetch_catalog_from_repo, CatalogImportError, MAX_CATALOG_BYTES),
            (fetch_design_file_from_repo, DesignImportError, MAX_BUNDLE_BYTES),
            (fetch_raw, InventoryError, MAX_INVENTORY_BYTES),
        ):
            with self.subTest(fetch=fetch.__name__):
                response = MagicMock(status_code=200, encoding="utf-8")

                def chunks():
                    for _ in range(limit // (64 * 1024)):
                        yield b"a" * (64 * 1024)
                    yield b"b"
                    self.fail("Download wurde trotz Überschreitung fortgesetzt.")

                response.iter_content.return_value = chunks()
                with patch("requests.get", return_value=response) as get:
                    with self.assertRaisesMessage(error, "Größengrenze"):
                        fetch(REPO, "docs/example.md")
                get.assert_called_once()
                self.assertTrue(get.call_args.kwargs["stream"])
                self.assertFalse(get.call_args.kwargs["allow_redirects"])
                response.close.assert_called_once()

    def test_importers_report_redirect(self):
        for fetch, error in (
            (fetch_catalog_from_repo, CatalogImportError),
            (fetch_design_file_from_repo, DesignImportError),
            (fetch_raw, InventoryError),
        ):
            with self.subTest(fetch=fetch.__name__):
                response = MagicMock(status_code=302)
                with patch("requests.get", return_value=response) as get:
                    with self.assertRaisesMessage(error, "HTTP-Weiterleitung (HTTP 302)"):
                        fetch(REPO, "docs/example.md")
                get.assert_called_once()
                response.close.assert_called_once()
