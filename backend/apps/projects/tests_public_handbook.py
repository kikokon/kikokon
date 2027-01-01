from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from config.test_client import ApiReader
from .models import Project, ProjectThread


class PublicHandbookTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        project = Project.objects.create(name="Testprojekt")
        self.thread = ProjectThread.objects.create(project=project, title="Thema")
        self.url = f"/api/v1/projects/{project.pk}/threads/"
        self.detail = f"{self.url}{self.thread.pk}"

    def write(self, method, url, role, **data):
        return method(url, data, content_type="application/json", HTTP_X_KIKOKON_ROLE=role)

    def test_default_is_off_in_model_and_api(self):
        self.assertIs(self.thread.public_handbook, False)
        self.assertIs(self.client.get(self.url).json()[0]["public_handbook"], False)
        created = self.write(self.client.post, self.url, "PRODUCT_OWNER", title="Neu")
        self.assertIs(created.json()["public_handbook"], False)

    def test_po_and_admin_can_change_value_and_omission_or_null_preserves_it(self):
        for role, value in [("PRODUCT_OWNER", True), ("ADMIN", False)]:
            response = self.write(self.client.put, self.detail, role, title="Thema", public_handbook=value)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertIs(response.json()["public_handbook"], value)
            for fields in ({}, {"public_handbook": None}):
                response = self.write(self.client.put, self.detail, role, title="Umbenannt", **fields)
                self.assertIs(response.json()["public_handbook"], value)
                self.thread.refresh_from_db()
                self.assertIs(self.thread.public_handbook, value)

    def test_only_po_and_admin_can_change_publication(self):
        for role in ("DEVELOPER", "ARCHITECT"):
            response = self.write(self.client.put, self.detail, role, title="Geändert", public_handbook=True)
            self.assertEqual(response.status_code, 403)
            self.thread.refresh_from_db()
            self.assertEqual(self.thread.title, "Thema")
            self.assertIs(self.thread.public_handbook, False)
        response = self.write(self.client.put, self.detail, "ARCHITECT", title="Neu", public_handbook=False)
        self.assertEqual(response.status_code, 200)

    def test_create_checks_publication_role(self):
        for role, status in [("ARCHITECT", 403), ("ADMIN", 200)]:
            response = self.write(self.client.post, self.url, role, title="Neu", public_handbook=True)
            self.assertEqual(response.status_code, status)
        self.assertIs(response.json()["public_handbook"], True)

    def test_switch_only_writes_handbook_flag(self):
        self.thread.training_markdown = "Schulung"
        self.thread.save()
        for role, status in [("DEVELOPER", 403), ("ARCHITECT", 403), ("PRODUCT_OWNER", 200)]:
            response = self.write(self.client.patch, self.detail, role, public_handbook=True)
            self.assertEqual(response.status_code, status)
        self.thread.refresh_from_db()
        self.assertIs(self.thread.public_handbook, True)
        self.assertEqual(self.thread.training_markdown, "Schulung")


class PublicHandbookMigrationTests(TransactionTestCase):
    def test_existing_threads_stay_private(self):
        before = [("projects", "0071_concept_context_paths")]
        after = [("projects", "0072_thread_public_handbook")]
        executor = MigrationExecutor(connection)
        try:
            executor.migrate(before)
            apps = executor.loader.project_state(before).apps
            project = apps.get_model("projects", "Project").objects.create(name="Bestand")
            thread = apps.get_model("projects", "ProjectThread").objects.create(
                project=project, title="Bestand", status="COMPLETED"
            )
            executor = MigrationExecutor(connection)
            executor.migrate(after)
            self.assertIs(ProjectThread.objects.get(pk=thread.pk).public_handbook, False)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
