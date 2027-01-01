import secrets
from io import StringIO
from unittest.mock import patch

import requests
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from apps.projects import secret_box
from apps.projects.models import ProjectStage

from . import schemas
from .models import Worker
from .worker_service import WorkerService


FIRST = "https://first.example.org"
SECOND = "https://second.example.org"


@override_settings(WORKER_ALLOWED_URLS=[FIRST, SECOND], WORKER_TOKEN=secrets.token_urlsafe())
class WorkerCredentialTests(TestCase):
    def setUp(self):
        self.old_key = secrets.token_bytes(32)
        self.keys = self.enterContext(patch("apps.projects.secret_box._load_keys", return_value=[self.old_key]))
        self.token = secrets.token_urlsafe()
        self.worker = Worker(name="A", address=FIRST)
        self.worker.set_token(self.token)
        self.worker.save()

    def test_encrypted_storage_and_read_schema(self):
        worker = Worker.objects.get(pk=self.worker.pk)
        self.assertNotIn(self.token, worker.token_enc)
        self.assertEqual(worker.get_token(), self.token)
        data = schemas.WorkerOut.model_validate(worker).model_dump()
        self.assertEqual(data["token_set"], True)
        self.assertEqual(data["token_set_at"], worker.token_set_at)
        self.assertNotIn("token_enc", data)
        self.assertNotIn(worker.token_enc, str(data))
        self.assertNotIn(self.token, str(data))

    def test_address_change_clears_token_even_on_partial_save(self):
        client = WorkerService(self.worker)
        self.worker.address = SECOND
        self.worker.save(update_fields=["address"])
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.token_enc, "")
        self.assertIsNone(self.worker.token_set_at)
        self.assertFalse(schemas.WorkerOut.model_validate(self.worker).token_set)
        self.assertNotIn("Authorization", WorkerService(self.worker).auth_headers())
        with self.assertRaises(ValidationError):
            client.auth_headers()

    def test_queryset_address_change_clears_token(self):
        Worker.objects.filter(pk=self.worker.pk).update(address=SECOND)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.token_enc, "")
        self.assertIsNone(self.worker.token_set_at)

    def test_worker_error_response_hides_reflected_credentials(self):
        with patch("requests.post") as post:
            post.return_value.status_code = 500
            post.return_value.json.return_value = {"error": f"{FIRST} Authorization: Bearer {self.token}"}
            result = WorkerService(self.worker).cancel_job("job-test")
        for secret in (self.token, "Authorization", FIRST, "first.example.org"):
            self.assertNotIn(secret, str(result))

    def test_unapproved_address_is_rejected(self):
        self.worker.address = "https://other.example.org"
        with self.assertRaises(ValidationError) as error:
            self.worker.save()
        self.assertNotIn(self.worker.address, str(error.exception))

    def test_revoked_approval_blocks_request(self):
        with override_settings(WORKER_ALLOWED_URLS=[]), patch("requests.get") as get:
            with self.assertRaises(ValidationError):
                WorkerService(self.worker)
            get.assert_not_called()

    def test_each_worker_sends_only_its_own_token(self):
        other = Worker(name="B", address=SECOND)
        other_token = secrets.token_urlsafe()
        other.set_token(other_token)
        other.save()
        with patch("requests.get") as get:
            get.return_value.status_code = 200
            get.return_value.json.return_value = {}
            for worker, token in [(self.worker, self.token), (other, other_token)]:
                WorkerService(worker).get_status()
                self.assertEqual(get.call_args.args[0], worker.address + "/status")
                self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], f"Bearer {token}")
                self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_request_failure_hides_credentials_and_address(self):
        client = WorkerService(self.worker)
        failure = requests.ConnectionError(f"{FIRST} Authorization: Bearer {self.token}")
        with patch("requests.post", side_effect=failure), self.assertLogs(level="WARNING") as logs:
            result = client.cancel_job("job-test")
        self.assertEqual(result["outcome"], "UNREACHABLE")
        for secret in (self.token, "Authorization", FIRST, "first.example.org"):
            self.assertNotIn(secret, str(result))
            self.assertNotIn(secret, str(logs.output))

    def test_rotation_checks_and_reencrypts_worker_token(self):
        new_key = secrets.token_bytes(32)
        self.keys.return_value = [new_key, self.old_key]
        with self.assertRaisesRegex(CommandError, "1 von 1"):
            call_command("rotate_secrets_key", verify=True)
        output = StringIO()
        call_command("rotate_secrets_key", dry_run=True, stdout=output)
        self.assertIn("1 von 1", output.getvalue())
        self.assertEqual(Worker.objects.get(pk=self.worker.pk).token_enc, self.worker.token_enc)
        call_command("rotate_secrets_key", stdout=StringIO())
        self.keys.return_value = [new_key]
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.get_token(), self.token)
        call_command("rotate_secrets_key", verify=True, stdout=StringIO())

    def test_start_failures_report_safe_reason(self):
        client = WorkerService(self.worker)
        for exception, reason in [(requests.Timeout, "Zeitüberschreitung"), (requests.ConnectionError, "nicht erreichbar")]:
            for path, capabilities in [("/execute", []), ("/jobs", ["jobs"])]:
                with self.subTest(path=path, exception=exception):
                    failure = exception(f"{FIRST} Authorization: Bearer {self.token}")
                    status = {"is_awake": True, "capabilities": capabilities}
                    with (
                        patch.object(client, "get_status", return_value=status),
                        patch.object(client, "resolve_cli_profile", return_value=(None, "claude", None)),
                        patch("requests.post", side_effect=failure) as post,
                        self.assertLogs(level="WARNING") as logs,
                    ):
                        result = client.execute_cli(cli="claude", prompt="Test")
                    self.assertEqual(post.call_args.args[0], FIRST + path)
                    self.assertIn(reason, result["error"])
                    if exception is requests.Timeout:
                        self.assertEqual(result["cli_outcome"], "ZEITLIMIT")
                    for secret in (self.token, FIRST, client.host, "Authorization"):
                        self.assertNotIn(secret, str(result))
                        self.assertNotIn(secret, str(logs.output))

    def test_unreachable_status_does_not_warn(self):
        client = WorkerService(self.worker)
        with patch("requests.get", side_effect=requests.ConnectionError), self.assertNoLogs(level="WARNING"):
            status = client.get_status()
        self.assertFalse(status["agent_reachable"])

    def test_failed_job_preserves_content_and_masks_token_everywhere(self):
        client = WorkerService(self.worker)
        content = f"{client.host}/authorization.py"
        reflected = f"{content} {self.token}"
        with patch("requests.get") as get:
            get.return_value.status_code = 200
            get.return_value.json.return_value = {
                "state": "DONE",
                "success": False,
                "output": reflected,
                "changed_files": [content, reflected],
                "check_reports": [{"output": reflected}],
                "incidents": [{self.token: reflected}],
                "error": f"{FIRST} {reflected}",
                "message": reflected,
                "status_detail": reflected,
            }
            result = client.wait_for_job("job-test", 10)
        self.assertNotIn(self.token, str(result))
        self.assertEqual(result["output"], f"{content} ***")
        self.assertEqual(result["changed_files"], [content, f"{content} ***"])
        self.assertEqual(result["check_reports"], [{"output": f"{content} ***"}])
        self.assertEqual(result["incidents"], [{"***": f"{content} ***"}])
        for field in ("error", "message", "status_detail"):
            self.assertNotIn(client.host, result[field])
            self.assertNotIn("authorization", result[field])

    @override_settings(WORKER_ALLOWED_URLS=[SECOND])
    def test_clear_token_but_reject_replacement_after_revocation(self):
        fields = ["token_enc", "token_set_at"]
        self.worker.set_token("")
        self.worker.save(update_fields=fields)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.get_token(), "")
        self.assertIsNone(self.worker.token_set_at)
        with self.assertRaises(ValidationError):
            self.worker.set_token(secrets.token_urlsafe())
            self.worker.save(update_fields=fields)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.get_token(), "")
        with override_settings(WORKER_ALLOWED_URLS=[], WORKER_HOST=""):
            self.worker.set_token(secrets.token_urlsafe())
            with self.assertRaises(ValidationError):
                self.worker.save()

    @override_settings(WORKER_ALLOWED_URLS=[SECOND])
    def test_rotation_with_revoked_approval(self):
        password = secrets.token_urlsafe()
        stage = ProjectStage.objects.create(name="Test", apex_password_enc=secret_box.encrypt_text(password))
        new_key = secrets.token_bytes(32)
        self.keys.return_value = [new_key, self.old_key]
        call_command("rotate_secrets_key", stdout=StringIO())
        self.keys.return_value = [new_key]
        stage.refresh_from_db()
        worker = Worker.objects.get(pk=self.worker.pk)
        self.assertEqual(secret_box.decrypt_text(stage.apex_password_enc), password)
        self.assertEqual(worker.get_token(), self.token)
        self.assertEqual(worker.address, FIRST)
        self.assertEqual(worker.token_set_at, self.worker.token_set_at)
        with patch("requests.get") as get, self.assertRaises(ValidationError):
            WorkerService(worker).get_status()
        get.assert_not_called()
