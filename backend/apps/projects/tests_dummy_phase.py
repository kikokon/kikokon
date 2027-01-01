from django.db import IntegrityError, transaction
from config.test_client import ApiReader
from django.test import TestCase

from apps.cicd.services_forgejo import recalculate_release_readiness
from apps.projects.models import Project, ProjectRelease, ProjectStage
from apps.projects.models_applications import Application
from apps.projects.services_release import build_user_release_notes_draft
from apps.tasks.models import Task


class DummyConfigurationTests(TestCase):
    client_class = ApiReader

    def test_application_profile_is_optional_and_round_trips(self):
        from config import write_protection

        admin_token = write_protection.create_token("Dummy-Admin", created_by="admin", role="ADMIN")["token"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        response = self.client.post("/api/v1/projects/applications/", {"name": "Klick-Dummy-App"}, content_type="application/json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["dummy_profile"], "NONE")
        url = f"/api/v1/projects/applications/{response.json()['id']}"
        response = self.client.put(url, {"dummy_profile": "WEB_MOCK"}, content_type="application/json", headers=admin_headers)
        self.assertEqual(response.status_code, 200)
        response = self.client.put(url, {"description": "Bestehender Client"}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(url).json()["dummy_profile"], "WEB_MOCK")

    def test_configuration_and_prod_guard_for_both_stage_apis(self):
        project = Project.objects.create(name="Klick-Dummy-Projekt")
        application = Application.objects.create(name="Klick-Dummy-App")
        for collection_url, create_url in (
            (f"/api/v1/projects/{project.pk}/stages", f"/api/v1/projects/{project.pk}/stages/"),
            (f"/api/v1/projects/applications/{application.pk}/stages", f"/api/v1/projects/applications/{application.pk}/stages"),
        ):
            with self.subTest(url=collection_url):
                response = self.client.post(create_url, {"name": "Test"}, content_type="application/json")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["dummy_mode"], "off")
                self.assertEqual(response.json()["dummy_task_numbers"], [])
                stage_id = response.json()["id"]
                url = f"{collection_url}/{stage_id}"
                response = self.client.put(
                    url, {"name": "Test", "dummy_mode": "list", "dummy_task_numbers": [300]}, content_type="application/json",
                )
                self.assertEqual(response.status_code, 200)
                response = self.client.put(url, {"name": "Test neu"}, content_type="application/json")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["dummy_mode"], "list")
                self.assertEqual(response.json()["dummy_task_numbers"], [300])

                for production in ({"role": "PROD"}, {"stage_type": "production"}):
                    response = self.client.post(
                        create_url, {"name": "Prod", "dummy_mode": "all", **production}, content_type="application/json",
                    )
                    self.assertEqual(response.status_code, 400)
                    response = self.client.put(url, {"name": "Test neu", **production}, content_type="application/json")
                    self.assertEqual(response.status_code, 400)
                stage = ProjectStage.objects.get(pk=stage_id)
                self.assertEqual((stage.role, stage.stage_type, stage.dummy_mode), ("TEST", "dev", "list"))
                response = self.client.put(
                    url, {"name": "Test neu", "role": "PROD", "dummy_mode": "off"}, content_type="application/json",
                )
                self.assertEqual(response.status_code, 200)

    def test_database_rejects_enabling_dummy_mode_on_prod(self):
        stage = ProjectStage.objects.create(name="Prod", stage_type="production")
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProjectStage.objects.filter(pk=stage.pk).update(dummy_mode="all")
        stage.refresh_from_db()
        self.assertEqual(stage.dummy_mode, "off")

    def test_merged_dummy_remains_open_and_appears_in_preview_notes(self):
        app = Application.objects.create(name="Klick-Dummy-App")
        release = ProjectRelease.objects.create(application=app, version="1", title="Release")
        task = Task.objects.create(
            release=release, ui_phase="DUMMY", status="REVIEW", forgejo_pr_merged=True,
            title="Vorschau der Suche", category="FEATURE_FULLSTACK",
        )
        Task.objects.create(release=release, title="Fehlerbehebung", category="BUGFIX", status="DONE")

        recalculate_release_readiness(release)
        release.refresh_from_db()
        self.assertEqual(release.status, "PLANNED")
        notes = build_user_release_notes_draft(release)
        self.assertIn("## Vorschau-Funktionen (auf Prod aus)\n- **Vorschau der Suche**", notes)
        self.assertIn("## Sicherheit & Stabilität\n- **Fehlerbehebung**", notes)
        self.assertNotIn("## Was ist neu?", notes)

        Task.objects.filter(pk=task.pk).update(ui_phase="UMSETZUNG")
        recalculate_release_readiness(release)
        release.refresh_from_db()
        self.assertEqual(release.status, "READY")
