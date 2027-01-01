"""TW-656: Signierte Webhooks (X-Hub-Signature-256) an den drei CI/CD-Endpunkten annehmen."""
import hashlib
import hmac
import json
import secrets
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from config import auth

SECRET = secrets.token_hex(16)
OTHER_SECRET = secrets.token_hex(16)
FORGEJO_URL = "/api/v1/cicd/forgejo-webhook"
FAILURE_URL = "/api/v1/cicd/job-failure"
BUILD_URL = "/api/v1/cicd/webhook"
PAYLOADS = {
    FORGEJO_URL: {"action": "opened"},
    FAILURE_URL: {"repository": "team/app", "commit_sha": "a" * 40, "job": "Tests", "log": "x"},
    BUILD_URL: {
        "commit_sha": "a" * 40, "commit_message": "Test", "branch": "main",
        "workflow_name": "Forgejo", "status": "SUCCESS",
    },
}
BODIES = [(url, json.dumps(payload).encode()) for url, payload in PAYLOADS.items()]


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@override_settings(WEBHOOK_SECRET=SECRET, WEBHOOK_SECRET_OPTIONAL=False)
class WebhookSignatureTests(TestCase):
    def post(self, url, body: bytes, **headers):
        names = {"signature": "X-Hub-Signature-256", "secret": "X-Webhook-Secret"}
        return Client().post(
            url, data=body, content_type="application/json",
            headers={names[key]: value for key, value in headers.items()},
        )

    def test_valid_signature_is_accepted(self):
        for url, body in BODIES:
            with self.subTest(webhook=url):
                res = self.post(url, body, signature=sign(body))
                self.assertEqual(res.status_code, 200, res.content)

    def test_invalid_signatures_are_rejected(self):
        for url, body in BODIES:
            with self.subTest(webhook=url):
                valid = sign(body)
                cases = {
                    "anderes Secret": sign(body, OTHER_SECRET),
                    "ohne Präfix": valid.removeprefix("sha256="),
                    "anderes Verfahren": valid.replace("sha256=", "sha1="),
                    "abgeschnitten": valid[:-1],
                    "leer": "sha256=",
                    "Secret statt Signatur": SECRET,
                    "kein ASCII": "sha256=ü",
                }
                for name, signature in cases.items():
                    with self.subTest(case=name):
                        self.assertEqual(self.post(url, body, signature=signature).status_code, 401)

    def test_changed_body_is_rejected(self):
        for url, body in BODIES:
            with self.subTest(webhook=url):
                self.assertEqual(self.post(url, body + b" ", signature=sign(body)).status_code, 401)

    def test_without_configured_secret_even_a_signature_is_rejected(self):
        for url, body in BODIES:
            with self.subTest(webhook=url):
                for configured in ("", "   "):
                    with override_settings(WEBHOOK_SECRET=configured):
                        res = self.post(url, body, signature=sign(body, configured))
                    self.assertEqual(res.status_code, 401)

    def test_secret_header_still_works(self):
        for url, body in BODIES:
            with self.subTest(webhook=url):
                self.assertEqual(self.post(url, body, secret=SECRET).status_code, 200)
                self.assertEqual(self.post(url, body, secret=OTHER_SECRET).status_code, 401)
                self.assertEqual(self.post(url, body, secret="ü").status_code, 401)
                self.assertEqual(self.post(url, body, secret=SECRET[:-1]).status_code, 401)
                self.assertEqual(self.post(url, body, secret=SECRET + "0").status_code, 401)
                self.assertEqual(self.post(url, body).status_code, 401)

    def test_one_valid_proof_is_enough(self):
        for url, body in BODIES:
            with self.subTest(webhook=url):
                res = self.post(url, body, secret=SECRET, signature=sign(body, OTHER_SECRET))
                self.assertEqual(res.status_code, 200, res.content)
                res = self.post(url, body, secret=OTHER_SECRET, signature=sign(body))
                self.assertEqual(res.status_code, 200, res.content)

    def test_signature_is_checked_before_json_is_read(self):
        broken = b"{kein json"
        for url, _body in BODIES:
            with self.subTest(webhook=url):
                res = self.post(url, broken, signature=sign(broken, OTHER_SECRET))
                self.assertEqual(res.status_code, 401, res.content)
                self.assertEqual(self.post(url, broken).status_code, 401)
        for url in (FAILURE_URL, BUILD_URL):
            self.assertEqual(self.post(url, broken, signature=sign(broken)).status_code, 400)

    def test_comparison_uses_compare_digest(self):
        body = json.dumps(PAYLOADS[FORGEJO_URL]).encode()
        with patch.object(auth.hmac, "compare_digest", return_value=False) as compare:
            self.assertEqual(self.post(FORGEJO_URL, body, signature=sign(body)).status_code, 401)
        compare.assert_called_once_with(sign(body).encode(), sign(body).encode())

    @override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=10)
    def test_too_large_body_is_rejected_cleanly(self):
        for url, body in BODIES:
            with self.subTest(webhook=url):
                self.assertEqual(self.post(url, body, signature=sign(body)).status_code, 413)


@override_settings(WEBHOOK_SECRET=SECRET, WEBHOOK_SECRET_OPTIONAL=False)
class OtherWebhooksTests(TestCase):
    def test_other_webhooks_read_no_body_for_a_signature(self):
        """Der SBOM-Upload prüft die Größe, bevor er den Inhalt liest. Signaturen gelten dort nicht."""
        body = b'{"bomFormat": "CycloneDX"}'
        res = Client().post(
            "/api/v1/projects/sbom-upload", data=body, content_type="application/json",
            headers={"X-Hub-Signature-256": sign(body)},
        )
        self.assertEqual(res.status_code, 401)
