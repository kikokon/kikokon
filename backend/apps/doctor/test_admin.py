import json
import os
from getpass import GetPassWarning
from io import StringIO
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from config import write_protection


class DoctorAdminTests(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.log = Path(directory) / "doctor.jsonl"
        self.enterContext(patch.dict(os.environ, KIKOKON_DOCTOR_LOG=str(self.log)))
        self.username = "-".join(("po", "test", token_urlsafe(8)))
        self.password = token_urlsafe(24)
        self.account = write_protection.create_account(
            self.username, self.password, role="ADMIN", is_active=False,
        )
        self.confirm = self.enterContext(patch("builtins.input", return_value="ja"))
        self.prompt = self.enterContext(patch("getpass.getpass"))

    def command(self, *args):
        output = StringIO()
        call_command("doctor_admin", *args, stdout=output, stderr=StringIO())
        return json.loads(output.getvalue())

    def test_password_argument_rejected_before_prompt_or_write(self):
        with self.assertRaisesRegex(CommandError, "unrecognized arguments"):
            self.command("--unlock", self.username, "--password", token_urlsafe(24))
        self.confirm.assert_not_called()
        self.prompt.assert_not_called()
        self.assertFalse(User.objects.get(pk=self.account["id"]).is_active)

    def test_unlock_with_new_password_logs_only_fixed_message(self):
        new_password = token_urlsafe(24)
        self.prompt.side_effect = [new_password, new_password]
        with self.assertLogs("kikokon.api", level="INFO") as audit:
            report = self.command("--unlock", self.username, "--set-password")
        self.assertEqual(report["message"], "Konto entsperrt")
        self.assertEqual(self.prompt.call_count, 2)
        self.assertIsNotNone(write_protection.authenticate_account(self.username, new_password))
        self.assertIsNone(write_protection.authenticate_account(self.username, self.password))
        protocol = self.log.read_text()
        self.assertEqual(json.loads(protocol)["message"], "Konto entsperrt")
        self.assertEqual(len(audit.output), 1)
        self.assertIn("[AUDIT] doctor_admin", audit.output[0])
        for value in (self.username, self.password, new_password):
            self.assertNotIn(value, protocol)
            self.assertNotIn(value, audit.output[0])

    def test_count_only_locked_admins_and_reject_other_accounts(self):
        other = write_protection.create_account("po-test-" + token_urlsafe(12), self.password, is_active=False)
        active = write_protection.create_account("po-test-" + token_urlsafe(12), self.password, role="ADMIN")
        legacy = User.objects.create(username="po-test-" + token_urlsafe(12), is_superuser=True, is_active=False)
        self.assertEqual(self.command(), {"locked_admins": 2})
        self.assertFalse(self.log.exists())
        for name in (other["username"], active["username"]):
            with self.assertRaisesRegex(CommandError, "gesperrtes Admin-Konto"):
                self.command("--unlock", name)
        self.confirm.assert_not_called()
        self.assertFalse(User.objects.get(pk=other["id"]).is_active)
        legacy.refresh_from_db()
        self.assertFalse(legacy.is_active)

    def test_dry_run_skips_confirmation_password_and_logs(self):
        with self.assertNoLogs("kikokon.api", level="INFO"):
            report = self.command("--unlock", self.username, "--set-password", "--dry-run")
        self.assertTrue(report["dry_run"])
        self.confirm.assert_not_called()
        self.prompt.assert_not_called()
        self.assertFalse(self.log.exists())
        self.assertFalse(User.objects.get(pk=self.account["id"]).is_active)

    def test_declined_confirmation_leaves_account_locked(self):
        self.confirm.return_value = "nein"
        with self.assertNoLogs("kikokon.api", level="INFO"), self.assertRaises(SystemExit) as error:
            self.command("--unlock", self.username, "--set-password")
        self.assertEqual(error.exception.code, 4)
        self.prompt.assert_not_called()
        self.assertFalse(User.objects.get(pk=self.account["id"]).is_active)

    def test_unlock_preserves_existing_password(self):
        self.command("--unlock", self.username)
        self.confirm.assert_called_once()
        self.prompt.assert_not_called()
        self.assertIsNotNone(write_protection.authenticate_account(self.username, self.password))

    def test_mismatched_passwords_leave_account_locked(self):
        self.prompt.side_effect = [token_urlsafe(24), token_urlsafe(24)]
        with self.assertRaisesRegex(CommandError, "stimmen nicht überein"):
            self.command("--unlock", self.username, "--set-password")
        user = User.objects.get(pk=self.account["id"])
        self.assertFalse(user.is_active)
        self.assertTrue(user.check_password(self.password))

    def test_password_prompt_requires_hidden_input(self):
        self.prompt.side_effect = GetPassWarning
        with self.assertRaisesRegex(CommandError, "verdeckte Eingabe"):
            self.command("--unlock", self.username, "--set-password")
        self.assertFalse(User.objects.get(pk=self.account["id"]).is_active)

    def test_role_change_during_confirmation_prevents_unlock(self):
        def demote():
            write_protection.update_account(self.account["id"], role="DEVELOPER")
            return "ja"

        self.confirm.side_effect = demote
        with self.assertRaisesRegex(CommandError, "gesperrtes Admin-Konto"):
            self.command("--unlock", self.username)
        self.assertFalse(User.objects.get(pk=self.account["id"]).is_active)
        self.assertFalse(self.log.exists())
