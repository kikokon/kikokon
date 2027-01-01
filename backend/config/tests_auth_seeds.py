"""Tests für TW-428: Landes-Startdaten und Beispielbenutzer auslagern."""
from __future__ import annotations

import io
from pathlib import Path

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase

from apps.collaboration.models import UserProfile
from apps.tasks.models import Task
from config.private_markers import find_private
from config.auth import (
    DEFAULT_DEMO_USERNAME,
    DEFAULT_ROLE_MAP,
    ROLE_PRECEDENCE,
    KIKokonAuth,
)

AUTH_MODULE_PATH = Path(__file__).resolve().parent / "auth.py"

# Landes- und Personennamen prüft zusätzlich config.private_markers (TW-439).
FORBIDDEN_AUTH_NAMES: tuple[str, ...] = (
    "leitner",
    "steiner",
    "kerschbaumer",
    "landesarchitekt",
    "alex",
)



class AuthNeutralityTests(TestCase):
    def test_auth_module_contains_no_region_or_personal_names(self):
        source = AUTH_MODULE_PATH.read_text(encoding="utf-8").lower()
        for forbidden in FORBIDDEN_AUTH_NAMES:
            self.assertNotIn(
                forbidden,
                source,
                f"Verbotener Landes- oder Personenname {forbidden!r} in backend/config/auth.py gefunden.",
            )
        self.assertEqual(find_private(source), [])

    def test_default_role_map_covers_all_neutral_demo_roles(self):
        self.assertEqual(set(DEFAULT_ROLE_MAP.values()), set(ROLE_PRECEDENCE))
        self.assertEqual(
            KIKokonAuth._resolve_user_identity(DEFAULT_DEMO_USERNAME, fallback_role="")["role"],
            "ARCHITECT",
        )
        expected_neutral_roles = {
            "admin": "ADMIN",
            "architekt": "ARCHITECT",
            "product_owner": "PRODUCT_OWNER",
            "security": "SECURITY",
            "operator": "OPERATOR",
            "lead_dev": "DEVELOPER",
        }
        for username, expected_role in expected_neutral_roles.items():
            with self.subTest(username=username):
                identity = KIKokonAuth._resolve_user_identity(username, fallback_role="")
                self.assertEqual(identity["username"], username)
                self.assertEqual(identity["role"], expected_role)



class SeedUsersAndPublicExcludeTests(TestCase):
    def test_seed_demo_registers_six_neutral_demo_users_idempotently(self):
        call_command("seed_demo", stdout=io.StringIO())
        call_command("seed_demo", stdout=io.StringIO())

        expected = {
            "product_owner": "PRODUCT_OWNER",
            "architekt": "ARCHITECT",
            "lead_dev": "DEVELOPER",
            "admin": "ADMIN",
            "operator": "OPERATOR",
            "security": "SECURITY",
        }
        for username, expected_role in expected.items():
            user = User.objects.get(username=username)
            self.assertFalse(user.has_usable_password())
            profile = UserProfile.objects.get(user=user)
            self.assertEqual(profile.role, expected_role)
            identity = KIKokonAuth._resolve_user_identity(username, fallback_role="")
            self.assertEqual(identity["role"], expected_role)
            lowered = f"{username} {profile.display_name}".lower()
            for forbidden in FORBIDDEN_AUTH_NAMES:
                self.assertNotIn(forbidden, lowered)
            self.assertEqual(find_private(lowered), [])

    def test_invalid_command_name_still_raises(self):
        with self.assertRaises(CommandError):
            call_command("nonexistent_seed_command_tw428")
