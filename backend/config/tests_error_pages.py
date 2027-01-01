"""TW-848: Die Oberfläche erkennt Antworten eines Filters vor KIKokon daran, dass sie nicht wie die eigenen aussehen."""
import json
import re
from pathlib import Path
from unittest import mock

from django.http import HttpResponse, JsonResponse
from django.test import Client, RequestFactory, SimpleTestCase, override_settings
from django.views import defaults
from ninja.errors import HttpError

from config.api import api, handle_csrf_failed, handle_proxy_access_denied
from config.auth import ProxyAccessDenied
from config.middleware import ApiErrorLoggingMiddleware

SOURCE = Path(__file__).resolve().parents[2] / "frontend/src/utils/blockedRequest.ts"


class OwnErrorPagesTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get("/api/v1/tasks")

    def test_frontend_knows_the_error_pages_of_django(self):
        """Ändert Django einen Titel, hielte die Oberfläche einen eigenen Fehler für eine Sperre."""
        source = SOURCE.read_text(encoding="utf-8")
        with override_settings(ALLOWED_HOSTS=["example.org"]):
            bad_request = Client().get("/api/v1/health", headers={"host": "fremd.example.org"})
        pages = {
            400: bad_request,
            404: Client(headers={"host": "localhost"}).get("/gibt-es-nicht"),
            500: defaults.server_error(self.request),
        }
        for status, response in pages.items():
            with self.subTest(status):
                self.assertEqual(response.status_code, status)
                title = re.search(r"<title>(.+)</title>", response.content.decode())[1]
                self.assertIn(f"[/<title>{re.escape(title).replace(chr(92) + ' ', ' ')}<\\/title>/, [{status}]]", source)

    def test_every_403_is_json_with_detail(self):
        for response in (
            handle_proxy_access_denied(self.request, ProxyAccessDenied(403, "Kein Zugang.")),
            handle_csrf_failed(self.request, None),
            api.on_exception(self.request, HttpError(403, "Rolle fehlt.")),
        ):
            self.assertEqual((response.status_code, response["Content-Type"].split(";")[0]), (403, "application/json"))
            self.assertIn(b'"detail"', response.content)

    def test_every_403_of_the_api_is_marked_as_own(self):
        """TW-863: `detail` senden auch andere Server. Am Kennzeichen erkennt die Oberfläche die eigene Begründung."""
        def answer(response, path="/api/v1/tasks"):
            return ApiErrorLoggingMiddleware(lambda _request: response)(RequestFactory().get(path))

        own = answer(JsonResponse({"code": "x", "detail": "Dafür fehlt dir die Rolle."}, status=403))
        self.assertEqual(json.loads(own.content), {"code": "x", "detail": "Dafür fehlt dir die Rolle.", "app": "kikokon"})
        self.assertIn("parsed.app === 'kikokon'", SOURCE.read_text(encoding="utf-8"))
        for response in (JsonResponse({"detail": "x"}, status=404), JsonResponse(["x"], status=403, safe=False),
                         HttpResponse("{", status=403, content_type="application/json"), HttpResponse('{"detail": "x"}', status=403)):
            before = response.content
            self.assertEqual(answer(response).content, before)

    def test_mark_arrives_through_the_whole_stack(self):
        with mock.patch("config.api.KIKokonAuth.authenticated_identity", side_effect=ProxyAccessDenied(403, "Kein Zugang.")):
            response = Client(headers={"host": "localhost"}).get("/api/v1/openapi.json")
        self.assertEqual((response.status_code, response.json()["detail"], response.json()["app"]), (403, "Kein Zugang.", "kikokon"))
        self.assertEqual(int(response["Content-Length"]), len(response.content))

    def test_bridge_and_frontend_use_the_same_words(self):
        bridge = (SOURCE.parents[3] / "docker/portal-bridge.sh").read_text(encoding="utf-8")
        answers = re.findall(r'return 403 "([^"]+)"', bridge)
        self.assertGreaterEqual(len(answers), 4)
        for answer in answers:
            self.assertTrue(answer.startswith("Kein Zugang: "), answer)
