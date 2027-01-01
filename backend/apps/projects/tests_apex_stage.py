"""TW-177 PR 1: Deploy-Art an der Stage und verschlüsselte APEX-Zugangsdaten."""
import io
import json
import os
import zipfile
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from config.test_client import ApiReader
from django.test import Client, TestCase, override_settings

from apps.projects import secret_box
from apps.projects.apex import connection_payload
from apps.projects.apex_fields import inspect_wallet, validate_source_dir
from apps.projects.models import Project, ProjectStage

KEY = "k" * 40
TNSNAMES = """apextest_high = (description= (address=(protocol=tcps)(port=1522)(host=adb.eu-frankfurt-1.oraclecloud.com)))
apextest_low = (description= (address=(protocol=tcps)(port=1522)(host=adb.eu-frankfurt-1.oraclecloud.com)))
apextest_tp = (description= (address=(protocol=tcps)(port=1522)(host=adb.eu-frankfurt-1.oraclecloud.com)))
"""


def make_wallet(files=None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in (files or {"tnsnames.ora": TNSNAMES, "cwallet.sso": "x", "sqlnet.ora": "y"}).items():
            zf.writestr(name, content)
    return buf.getvalue()


@patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
class SecretBoxTests(TestCase):
    def test_roundtrip_and_random_nonce(self):
        a, b = secret_box.encrypt_text("geheim"), secret_box.encrypt_text("geheim")
        self.assertNotEqual(a, b)
        self.assertNotIn("geheim", a)
        self.assertEqual(secret_box.decrypt_text(a), "geheim")
        data = os.urandom(5000)
        self.assertEqual(secret_box.decrypt_bytes(secret_box.encrypt_bytes(data)), data)

    def test_tampering_and_wrong_key_are_detected(self):
        token = secret_box.encrypt_text("geheim")
        broken = token[:-6] + ("A" if token[-6] != "A" else "B") + token[-5:]
        with self.assertRaises(secret_box.SecretDecryptError):
            secret_box.decrypt_text(broken)
        with patch.dict(os.environ, {secret_box.KEY_ENV: "x" * 40}):
            with self.assertRaises(secret_box.SecretDecryptError):
                secret_box.decrypt_text(token)

    def test_missing_or_short_key(self):
        with patch.dict(os.environ, {secret_box.KEY_ENV: "kurz"}):
            self.assertFalse(secret_box.key_configured())
            with self.assertRaises(secret_box.SecretsKeyMissing):
                secret_box.encrypt_text("x")


class ApexFieldTests(TestCase):
    def test_wallet_aliases(self):
        self.assertEqual(inspect_wallet(make_wallet()), ["apextest_high", "apextest_low", "apextest_tp"])

    def test_wallet_rejects_garbage(self):
        for data in (b"", b"kein zip", make_wallet({"readme.txt": "x"}), make_wallet({"../tnsnames.ora": TNSNAMES})):
            with self.assertRaises(ValueError):
                inspect_wallet(data)

    def test_source_dir(self):
        self.assertEqual(validate_source_dir(""), "apex")
        self.assertEqual(validate_source_dir("db/apex/"), "db/apex")
        for bad in ("../x", "/abs", "a/../b", "a b", "a\\b"):
            with self.assertRaises(ValueError):
                validate_source_dir(bad)


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
@patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
class ApexStageApiTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        from config import write_protection

        admin_token = write_protection.create_token("Apex-Admin", created_by="admin", role="ADMIN")["token"]
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {admin_token}"
        self.project = Project.objects.create(name="Kundenportal APEX")
        self.stage = ProjectStage.objects.create(project=self.project, name="apextest", stage_type="staging")

    def _put_stage(self, body):
        return self.client.put(
            f"/api/v1/projects/{self.project.id}/stages/{self.stage.id}",
            data=json.dumps({"name": "apextest", **body}),
            content_type="application/json",
        )

    def _upload(self, **data):
        return self.client.post(f"/api/v1/apex/stages/{self.stage.id}/credentials", data=data)

    def test_default_stays_docker(self):
        res = self.client.get(f"/api/v1/apex/stages/{self.stage.id}").json()
        self.assertEqual(res["deploy_kind"], "docker")
        self.assertFalse(res["ready"])

    def test_set_apex_fields_and_validation(self):
        res = self._put_stage({
            "deploy_kind": "apex", "apex_db_user": "APP_DEPLOY", "apex_workspace": "KUNDEN",
            "apex_app_id": 100, "apex_parsing_schema": "KUNDEN", "apex_source_dir": "apex",
        })
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual((body["deploy_kind"], body["apex_app_id"], body["apex_password_set"]), ("apex", 100, False))
        self.assertEqual(self._put_stage({"apex_db_user": "x; drop user"}).status_code, 422)
        self.assertEqual(self._put_stage({"apex_source_dir": "../etc"}).status_code, 422)
        self.assertEqual(self._put_stage({"deploy_kind": "ftp"}).status_code, 422)
        # Teil-Update lässt die übrigen Werte stehen; 0 löscht die App-ID
        self.assertEqual(self._put_stage({"apex_app_id": 0}).json()["apex_db_user"], "APP_DEPLOY")
        self.stage.refresh_from_db()
        self.assertIsNone(self.stage.apex_app_id)

    def test_credentials_are_encrypted_and_never_returned(self):
        self._put_stage({"deploy_kind": "apex", "apex_db_user": "APP_DEPLOY", "apex_app_id": 100})
        wallet = SimpleUploadedFile("Wallet_apextest.zip", make_wallet(), content_type="application/zip")
        res = self._upload(db_password="Sehr-Geheim-123", wallet_password="Wallet-Geheim-9", wallet=wallet)
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertTrue(body["password_set"] and body["wallet_set"] and body["wallet_password_set"] and body["ready"])
        self.assertEqual(body["wallet_aliases"], ["apextest_high", "apextest_low", "apextest_tp"])
        self.stage.refresh_from_db()
        self.assertEqual(self.stage.apex_tns_alias, "apextest_low")
        for raw in (self.stage.apex_password_enc, self.stage.apex_wallet_password_enc):
            self.assertTrue(raw.startswith(secret_box.PREFIX))
            self.assertNotIn("Geheim", raw)
        for url in (f"/api/v1/apex/stages/{self.stage.id}", f"/api/v1/projects/{self.project.id}"):
            text = self.client.get(url).content.decode()
            self.assertNotIn("Geheim", text)
            self.assertNotIn(secret_box.PREFIX, text)
        payload = connection_payload(self.stage)
        self.assertEqual((payload["db_password"], payload["wallet_password"]), ("Sehr-Geheim-123", "Wallet-Geheim-9"))
        # Nur das Passwort ändern: Wallet bleibt
        self.assertTrue(self._upload(db_password="Neu-123456").json()["wallet_set"])
        # Löschen
        res = self.client.delete(f"/api/v1/apex/stages/{self.stage.id}/credentials").json()
        self.assertFalse(res["password_set"] or res["wallet_set"] or res["ready"])

    def test_without_key_nothing_is_stored(self):
        with patch.dict(os.environ, {secret_box.KEY_ENV: ""}):
            res = self._upload(db_password="Sehr-Geheim-123")
            self.assertEqual(res.status_code, 409)
            self.assertIn(secret_box.KEY_ENV, res.json()["detail"])
            self.assertFalse(self.client.get(f"/api/v1/apex/stages/{self.stage.id}").json()["secrets_key_configured"])
        self.stage.refresh_from_db()
        self.assertEqual(self.stage.apex_password_enc, "")

    def test_bad_wallet_is_rejected(self):
        res = self._upload(wallet=SimpleUploadedFile("x.zip", b"nope"))
        self.assertEqual(res.status_code, 400)
        self.stage.refresh_from_db()
        self.assertEqual(self.stage.apex_wallet_enc, "")

    def test_write_protection_applies(self):
        from config import write_protection

        write_protection.complete_initial_setup("admin", "-".join(("sicheres", "passwort")))
        res = Client().post(f"/api/v1/apex/stages/{self.stage.id}/credentials", data={"db_password": "x"})
        self.assertEqual(res.status_code, 401)
        self.assertEqual(Client().get(f"/api/v1/apex/stages/{self.stage.id}").status_code, 401)
