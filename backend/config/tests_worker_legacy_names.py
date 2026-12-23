"""TW-493: Übergangsaliase für Worker-Namen und Datenmigration mit Rückweg."""
import importlib

from django.test import SimpleTestCase, TestCase

from config import legacy_names
from config.legacy_names import canonical_profile_id, same_profile_id, worker_env


class WorkerEnvAliasTests(SimpleTestCase):
    def test_new_name_wins(self):
        env = {"WORKER_HOST": "worker.example.org", "IMAC_WORKER_HOST": "old.example.org"}
        self.assertEqual(worker_env("HOST", environ=env), "worker.example.org")

    def test_legacy_name_is_read_and_logged(self):
        legacy_names._warned.discard("IMAC_WORKER_PORT")
        with self.assertLogs("kikokon.config", level="WARNING") as logs:
            self.assertEqual(worker_env("WORKER_PORT", environ={"IMAC_WORKER_PORT": "8099"}), "8099")
        self.assertIn(legacy_names.WORKER_LEGACY_REMOVAL_DATE, logs.output[0])

    def test_default_when_nothing_set(self):
        self.assertEqual(worker_env("MAC", "x", environ={}), "x")


class ProfileIdAliasTests(SimpleTestCase):
    def test_legacy_ids_map_to_worker_ids(self):
        for old, new in legacy_names.LEGACY_PROFILE_IDS.items():
            self.assertEqual(canonical_profile_id(old.upper()), new)
            self.assertTrue(same_profile_id(old, new))

    def test_custom_ids_unchanged(self):
        self.assertEqual(canonical_profile_id("mein-profil"), "mein-profil")
        self.assertFalse(same_profile_id("", ""))


class SettingsMigrationRoundTripTests(TestCase):
    def test_forwards_and_backwards(self):
        migration = importlib.import_module("apps.system_settings.migrations.0049_worker_neutral_names")

        class Row:
            ai_worker_profiles = [
                {"id": "imac-claude", "target": "iMac"},
                {"id": "eigenes", "target": "iMac"},
                {"id": "imac-agy", "target": "iMac"},
                {"id": "worker-agy", "target": "Worker"},
            ]
            ai_worker_routes = {"implementation": "imac-claude", "concept": "eigenes"}
            approved_credential_targets = {"imac_worker_host": True}

        row = Row()
        updates = migration._convert(row, migration.PROFILE_IDS, migration.TARGETS, migration.APPROVAL_KEYS)
        ids = [p["id"] for p in updates["ai_worker_profiles"]]
        # worker-agy existiert schon -> imac-agy bleibt (keine doppelten IDs); eigene Profile unverändert
        self.assertEqual(ids, ["worker-claude", "eigenes", "imac-agy", "worker-agy"])
        self.assertEqual(updates["ai_worker_profiles"][0]["target"], "Worker")
        self.assertEqual(updates["ai_worker_profiles"][1]["target"], "iMac")
        self.assertEqual(updates["ai_worker_routes"], {"implementation": "worker-claude", "concept": "eigenes"})
        self.assertEqual(updates["approved_credential_targets"], {"worker_host": True})

        row.ai_worker_profiles = updates["ai_worker_profiles"][:2]
        row.ai_worker_routes = updates["ai_worker_routes"]
        row.approved_credential_targets = updates["approved_credential_targets"]
        back = migration._convert(
            row,
            {n: o for o, n in migration.PROFILE_IDS.items()},
            {n: o for o, n in migration.TARGETS.items()},
            {n: o for o, n in migration.APPROVAL_KEYS.items()},
        )
        self.assertEqual(back["ai_worker_profiles"][0], {"id": "imac-claude", "target": "iMac"})
        self.assertEqual(back["ai_worker_routes"]["implementation"], "imac-claude")
        self.assertEqual(back["approved_credential_targets"], {"imac_worker_host": True})
