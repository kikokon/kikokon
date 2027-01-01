from django.db.models.deletion import ProtectedError
from config.test_client import ApiReader
from django.test import TestCase

from .models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage, ReleaseStageDeployment


class ReleaseHistoryDeletionTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="Projekt")
        self.stage = ProjectStage.objects.create(project=self.project, name="Test")
        self.project_url = f"/api/v1/projects/{self.project.pk}"
        self.stage_url = f"{self.project_url}/stages/{self.stage.pk}"

    def test_project_with_release_can_be_archived_but_not_deleted(self):
        release = ProjectRelease.objects.create(project=self.project, version="1.0", title="Planung")
        response = self.client.delete(self.project_url)
        self.assertEqual(response.status_code, 409)
        self.assertIn("archivieren", response.json()["detail"])
        with self.assertRaises(ProtectedError):
            Project.objects.filter(pk=self.project.pk).delete()

        response = self.client.put(self.project_url, {"name": self.project.name, "status": "ARCHIVED"}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ARCHIVED")
        self.assertEqual(self.client.delete(self.project_url).status_code, 409)
        self.assertTrue(ProjectRelease.objects.filter(pk=release.pk, project=self.project).exists())
        self.assertTrue(ProjectStage.objects.filter(pk=self.stage.pk).exists())

    def test_stage_protects_all_deployment_attempts_even_after_deactivation(self):
        release = ProjectRelease.objects.create(project=self.project, version="1.0", title="Release")
        for status in ReleaseStageDeployment.Status.values:
            ReleaseStageDeployment.objects.create(release=release, stage=self.stage, status=status)

        response = self.client.delete(self.stage_url)
        self.assertEqual(response.status_code, 409)
        self.assertIn("deaktivieren", response.json()["detail"])
        with self.assertRaises(ProtectedError):
            self.stage.delete()

        response = self.client.put(self.stage_url, {"name": self.stage.name, "is_active": False}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_active"])
        self.assertEqual(self.client.delete(self.stage_url).status_code, 409)
        history = self.client.get(f"{self.project_url}/releases/").json()[0]["stage_deployments"]
        self.assertCountEqual([row["status"] for row in history], ReleaseStageDeployment.Status.values)
        self.assertTrue(all(row["stage_id"] == str(self.stage.pk) for row in history))

    def test_release_protects_all_deployment_attempts_from_direct_deletion(self):
        for status in ReleaseStageDeployment.Status.values:
            with self.subTest(status=status):
                release = ProjectRelease.objects.create(project=self.project, version=status, title="Release")
                deployment = ReleaseStageDeployment.objects.create(release=release, stage=self.stage, status=status)

                response = self.client.delete(f"{self.project_url}/releases/{release.pk}")
                self.assertEqual(response.status_code, 400)
                self.assertIn("Deployment-Nachweise", response.json()["detail"])
                with self.assertRaises(ProtectedError):
                    release.delete()
                with self.assertRaises(ProtectedError):
                    ProjectRelease.objects.filter(pk=release.pk).delete()

                self.assertTrue(ProjectRelease.objects.filter(pk=release.pk).exists())
                deployment.refresh_from_db()
                self.assertEqual(deployment.release_id, release.pk)
                self.assertEqual(deployment.status, status)

    def test_project_deletion_cannot_cascade_into_application_release_history(self):
        app = Application.objects.create(name="Anwendung")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        release = ProjectRelease.objects.create(application=app, version="1.0", title="Release")
        deployment = ReleaseStageDeployment.objects.create(release=release, stage=self.stage)

        self.assertEqual(self.client.delete(self.project_url).status_code, 409)
        with self.assertRaises(ProtectedError):
            self.project.delete()
        self.assertTrue(ReleaseStageDeployment.objects.filter(pk=deployment.pk, stage=self.stage, release=release).exists())

    def test_application_owned_stage_is_protected_through_project_api(self):
        app = Application.objects.create(name="Anwendung")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        stage = ProjectStage.objects.create(application=app, name="Prod", role="PROD")
        release = ProjectRelease.objects.create(application=app, version="1.0", title="Release")
        deployment = ReleaseStageDeployment.objects.create(release=release, stage=stage)

        self.assertEqual(self.client.delete(f"{self.project_url}/stages/{stage.pk}").status_code, 409)
        # Projekt löschen ist erlaubt, da die anwendungseigenen Datensätze erhalten bleiben.
        self.assertEqual(self.client.delete(self.project_url).status_code, 200)
        self.assertTrue(ReleaseStageDeployment.objects.filter(pk=deployment.pk, stage=stage, release=release).exists())

    def test_legacy_stage_deployment_markers_block_deletion_without_history_rows(self):
        for markers in (
            {"current_release_version": "1.0", "deployed_image": ""},
            {"current_release_version": "", "deployed_image": "sha256:abc"},
        ):
            with self.subTest(markers=markers):
                ProjectStage.objects.filter(pk=self.stage.pk).update(**markers)
                self.assertEqual(self.client.delete(self.stage_url).status_code, 409)
                self.assertEqual(self.client.delete(self.project_url).status_code, 409)
                self.stage.refresh_from_db()
                for field, value in markers.items():
                    self.assertEqual(getattr(self.stage, field), value)

    def test_project_and_stage_without_history_can_still_be_deleted(self):
        self.assertEqual(self.client.delete(self.stage_url).status_code, 200)
        self.assertFalse(ProjectStage.objects.filter(pk=self.stage.pk).exists())
        stage = ProjectStage.objects.create(project=self.project, name="Neu")
        self.assertEqual(self.client.delete(self.project_url).status_code, 200)
        self.assertFalse(Project.objects.filter(pk=self.project.pk).exists())
        self.assertFalse(ProjectStage.objects.filter(pk=stage.pk).exists())

    def test_seed_replaces_only_empty_or_outdated_architectural_rules(self):
        try:
            from apps.projects.management.commands import seed_kikokon_self as seed
        except ImportError:
            self.skipTest("Privater Befehl seed_kikokon_self ist im öffentlichen Export nicht enthalten.")

        self.assertNotIn("pytest", seed.ARCHITECTURAL_RULES.lower())
        project = seed.seed_kikokon_self_project()
        self.assertEqual(project.architectural_rules, seed.ARCHITECTURAL_RULES)
        own = "Eigene Regel: Pytest & Playwright E2E Tests nur im Nebenprojekt."
        cases = [("", seed.ARCHITECTURAL_RULES), (own, own)]
        cases += [(old, seed.ARCHITECTURAL_RULES) for old in seed.OUTDATED_ARCHITECTURAL_RULES]
        for before, after in cases:
            with self.subTest(before=before):
                Project.objects.filter(pk=project.pk).update(architectural_rules=before)
                self.assertEqual(seed.seed_kikokon_self_project().architectural_rules, after)

    def test_preview_seed_preserves_existing_stage_and_deployment(self):
        try:
            from apps.projects.management.commands.seed_kikokon_self import (
                seed_kikokon_self_project,
            )
        except ImportError:
            self.skipTest("Privater Befehl seed_kikokon_self ist im öffentlichen Export nicht enthalten.")

        project, _ = Project.objects.get_or_create(
            pk="00000000-0000-0000-0000-000000000001", defaults={"name": "ThreadWeaver", "is_self": True},
        )
        stage, _ = ProjectStage.objects.get_or_create(project=project, name="worker-teststage")
        release = ProjectRelease.objects.create(project=project, version="test-release", title="Release")
        deployment = ReleaseStageDeployment.objects.create(release=release, stage=stage)
        old_stage, _ = ProjectStage.objects.get_or_create(project=project, name="raspberry-pi")
        old_deployment = ReleaseStageDeployment.objects.create(release=release, stage=old_stage)

        seed_kikokon_self_project()
        seed_kikokon_self_project()

        self.assertEqual(ProjectStage.objects.get(project=project, name="worker-teststage").pk, stage.pk)
        self.assertTrue(ReleaseStageDeployment.objects.filter(pk=deployment.pk, stage=stage, release=release).exists())
        self.assertTrue(ReleaseStageDeployment.objects.filter(pk=old_deployment.pk, stage=old_stage).exists())
        self.assertFalse(ProjectStage.objects.filter(project=project, name="local-pc").exists())
