import json
import os
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.projects.models import Application, Project, ProjectRelease, ProjectStage, ReleaseStageDeployment


@override_settings(RELEASE_DEPLOY_TARGETS="{}")
class DoctorRollbackTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="example", is_self=True)
        self.stage = ProjectStage.objects.create(project=self.project, name="prod", stage_type="production")

    def release(self, digit):
        return ProjectRelease.objects.create(
            project=self.project, version=f"v{digit}", title="Release", status="DEPLOYED_PROD",
            prod_commit_sha=digit * 40,
        )

    def deploy(self, release, status="UNVERIFIED", stage_role="PROD", **fields):
        release.deployed_prod_at = timezone.now()
        release.save(update_fields=["deployed_prod_at"])
        return ReleaseStageDeployment.objects.create(
            release=release, stage=self.stage, stage_role=stage_role, status=status, **fields,
        )

    def report(self):
        output = StringIO()
        call_command("doctor_rollback", "--json", stdout=output)
        return json.loads(output.getvalue())

    @patch("apps.projects.services_rollback.perform")
    @patch("apps.projects.services_rollback._migrations_between", return_value=[])
    @patch("apps.projects.services_rollback.image_exists", return_value=True)
    def test_watchtower_after_rollback_skips_duplicate_and_uses_preview(self, exists, migrations, perform):
        old, new = self.release("1"), self.release("2")
        for release in (old, new, old, old):
            self.deploy(release)
        with patch.dict(os.environ, {"CI_COMMIT_SHA": old.prod_commit_sha}):
            report = self.report()
        self.assertEqual(report["current"]["tag"], old.prod_commit_sha)
        self.assertEqual(report["previous"]["tag"], new.prod_commit_sha)
        self.assertEqual(report["previous"]["status"], "UNVERIFIED")
        self.assertEqual(report["level"], "NONE")
        exists.assert_called_once_with(new.prod_commit_sha)
        self.assertEqual(migrations.call_args.args[1:], (new.prod_commit_sha, old.prod_commit_sha))
        perform.assert_not_called()

    def test_digest_pair_uses_confirmed_predecessor_on_same_stage_and_application(self):
        def refs(digit):
            return {name: f"example.org:5000/{name}@sha256:{digit * 64}" for name in ("backend", "frontend")}

        old, new = self.release("1"), self.release("2")
        self.deploy(old, "CONFIRMED", image_refs=refs("1"))
        self.deploy(new, "CONFIRMED", image_refs=refs("2"))
        self.deploy(new, "CONFIRMED", image_refs=refs("2"))
        foreign = self.release("3")
        foreign.application = Application.objects.create(name="other")
        foreign.save()
        self.deploy(foreign, "CONFIRMED", image_refs=refs("3"))
        self.deploy(old, "CONFIRMED", stage_role="TEST", image_refs=refs("4"))
        with patch("apps.projects.services_rollback.preview") as preview:
            report = self.report()
        preview.assert_not_called()
        self.assertEqual(report["current"]["images"], refs("2"))
        self.assertEqual(report["previous"]["images"], refs("1"))
        self.assertEqual(report["result"], "ok")

    def test_pending_is_unconfirmed_and_blocks_recommendation(self):
        self.deploy(self.release("1"), "CONFIRMED")
        self.deploy(self.release("2"), "PENDING")
        with patch("apps.projects.services_rollback.preview") as preview:
            report = self.report()
        preview.assert_not_called()
        self.assertEqual(report["current"]["status"], "PENDING")
        self.assertEqual(report["result"], "nicht_pruefbar")

    def test_digest_pending_shows_last_confirmed_pair_without_recommending_it(self):
        pair = {name: f"example.org/{name}@sha256:{'1' * 64}" for name in ("backend", "frontend")}
        self.deploy(self.release("1"), "CONFIRMED", image_refs=pair)
        self.deploy(self.release("2"), "PENDING", image_refs={k: v.replace("1", "2") for k, v in pair.items()})
        report = self.report()
        self.assertEqual(report["current"]["status"], "PENDING")
        self.assertEqual(report["previous"]["images"], pair)
        self.assertEqual(report["result"], "nicht_pruefbar")

    @patch("apps.projects.services_rollback.image_exists", return_value=False)
    def test_missing_image_is_a_blocker(self, exists):
        self.deploy(self.release("1"))
        self.deploy(self.release("2"))
        with patch.dict(os.environ, {"CI_COMMIT_SHA": "2" * 40}):
            report = self.report()
        self.assertEqual(report["result"], "fehler")
        self.assertEqual(report["previous"]["tag"], "1" * 40)

    def test_inactive_stage_is_ignored(self):
        self.deploy(self.release("1"))
        self.stage.is_active = False
        self.stage.save()
        report = self.report()
        self.assertIsNone(report["current"])
        self.assertEqual(report["result"], "nicht_pruefbar")

    def test_partial_digest_pair_is_not_a_target(self):
        self.deploy(self.release("1"), "CONFIRMED", image_refs={"backend": "example.org/backend@sha256:" + "1" * 64})
        self.deploy(self.release("2"), "CONFIRMED", image_refs={
            name: f"example.org/{name}@sha256:{'2' * 64}" for name in ("backend", "frontend")
        })
        report = self.report()
        self.assertIsNone(report["previous"])
        self.assertEqual(report["result"], "nicht_pruefbar")

    @patch("apps.projects.services_rollback.image_exists", return_value=None)
    def test_legacy_releases_and_unreachable_registry(self, exists):
        for digit in ("1", "2"):
            release = self.release(digit)
            release.deployed_prod_at = timezone.now()
            release.save()
        with patch.dict(os.environ, {"CI_COMMIT_SHA": "2" * 40}):
            report = self.report()
        self.assertEqual(report["previous"]["tag"], "1" * 40)
        self.assertEqual(report["result"], "nicht_pruefbar")
        self.assertIn("Registry", report["reason"])

    @patch("apps.doctor.management.commands.doctor_rollback.database_reachable", side_effect=OperationalError)
    def test_unreachable_database(self, reachable):
        with patch.dict(os.environ, {"KIKOKON_IMAGE_TAG": "v2"}):
            report = self.report()
        self.assertEqual(report["configured_tag"], "v2")
        self.assertEqual(report["result"], "nicht_pruefbar")
        self.assertIsNone(report["previous"])

    @patch("apps.projects.services_rollback.image_exists", return_value=True)
    @patch("apps.projects.services_rollback._migrations_between", return_value=[])
    def test_preview_must_compare_against_the_current_release(self, migrations, exists):
        self.deploy(self.release("1"))
        self.deploy(self.release("2"))
        stale = self.release("3")
        stale.deployed_prod_at = timezone.now()
        stale.save()
        with patch.dict(os.environ, {"CI_COMMIT_SHA": ""}):
            report = self.report()
        self.assertEqual(report["result"], "nicht_pruefbar")
        self.assertIsNone(report["previous"])

    @patch("apps.projects.services_rollback.image_exists", return_value=True)
    @patch("apps.projects.services_rollback._migrations_between", return_value=[
        {"path": "app/migrations/0002.py", "level": "WARN", "ops": ["RemoveField"], "notes": []},
    ])
    def test_migration_warning_and_running_commit_mismatch(self, migrations, exists):
        self.deploy(self.release("1"))
        self.deploy(self.release("2"))
        with patch.dict(os.environ, {"CI_COMMIT_SHA": "2" * 40}):
            report = self.report()
        self.assertEqual(report["result"], "warnung")
        self.assertEqual(report["migrations"][0]["path"], "app/migrations/0002.py")
        with patch.dict(os.environ, {"CI_COMMIT_SHA": "3" * 40}):
            report = self.report()
        self.assertEqual(report["result"], "nicht_pruefbar")
        self.assertEqual(report["running_commit"], "3" * 40)
        self.assertIsNone(report["previous"])
