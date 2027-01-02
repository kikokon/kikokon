"""TW-334: API-Parität für Release-Metadaten und geschützte Löschung."""
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.projects.models import (
    ApexJob, Application, ContainerJob, Project, ProjectApplication, ProjectRelease, ProjectStage, ReleaseStageDeployment,
)
from apps.tasks.models import Task


class ReleaseMetadataTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="Projekt")
        self.application = Application.objects.create(name="Anwendung")
        self.app_project = Project.objects.create(name="Anwendungsprojekt")
        ProjectApplication.objects.create(project=self.app_project, application=self.application, is_primary=True)

    def _contexts(self, **fields):
        defaults = {"version": "DRAFT-1", "title": "Entwurf", **fields}
        project_release = ProjectRelease.objects.create(project=self.project, **defaults)
        app_release = ProjectRelease.objects.create(application=self.application, **defaults)
        return (
            (project_release, f"/api/v1/projects/{self.project.id}/releases/{project_release.id}", self.project),
            (app_release, f"/api/v1/projects/applications/{self.application.id}/releases/{app_release.id}", self.app_project),
        )

    def _put(self, url: str, payload: dict, expected_status: int = 200) -> dict:
        response = self.client.put(url, payload, content_type="application/json")
        self.assertEqual(response.status_code, expected_status, response.content)
        return response.json()

    def test_metadata_fields_and_nullable_values_are_handled_equally(self):
        base = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Basis")
        for release, url, _ in self._contexts(constraints="Bestehend"):
            with self.subTest(url=url):
                payload = {
                    "title": "Neuer Titel", "version": "2.0.0", "goal": "Neue Funktionen",
                    "order": 3, "target_date": "2027-01-15", "target_date_kind": "SOFT",
                    "constraints": None, "target_structure": "  Ordner und App-Grenzen  ",
                    "process_diagram": "  flowchart TD  ", "target_branch": "release/2.0",
                    "base_release_id": str(base.id), "release_notes_user": "Änderungsbericht",
                    "prod_commit_sha": "A" * 40, "status": "READY",
                }
                body = self._put(url, payload)
                expected = {**payload, "constraints": "Bestehend", "target_structure": "Ordner und App-Grenzen",
                            "process_diagram": "flowchart TD", "prod_commit_sha": "a" * 40}
                for field, value in expected.items():
                    self.assertEqual(body[field], value, field)
                self.assertEqual(body["id"], str(release.id))
                self.assertEqual(body["project_id"], str(release.project_id) if release.project_id else None)
                body = self._put(url, {"order": None, "target_date": None, "base_release_id": None, "title": None})
                for field in ("order", "target_date", "base_release_id"):
                    self.assertIsNone(body[field])
                self.assertEqual(body["title"], "Neuer Titel")

    def test_shared_validation_rejects_invalid_changes(self):
        for release, url, _ in self._contexts():
            with self.subTest(url=url):
                for invalid_base in (release.id, uuid4()):
                    body = self._put(url, {"base_release_id": str(invalid_base), "title": "Ungültig"}, 400)
                    self.assertIn("Basis-Release", body["detail"])
                self._put(url, {"status": "UNKNOWN"}, 422)
                self._put(url, {"order": -1}, 422)
                ProjectRelease.objects.create(project_id=release.project_id, application_id=release.application_id,
                                              version="2.0.0", title="Andere Version")
                body = self._put(url, {"version": "2.0.0", "title": "Ungültig"}, 409)
                self.assertIn("2.0.0", body["detail"])
                release.refresh_from_db()
                self.assertEqual(release.title, "Entwurf")
                self.assertEqual(release.version, "DRAFT-1")

    def test_status_timestamps_and_title_change_preserve_history(self):
        for release, url, task_project in self._contexts():
            with self.subTest(url=url):
                task = Task.objects.create(project=task_project, title="Gemergter Task", release=release,
                                           status="REVIEW", forgejo_pr_merged=True)
                stage = ProjectStage.objects.create(project_id=release.project_id, application_id=release.application_id,
                                                    name="Test")
                deployment = ReleaseStageDeployment.objects.create(release=release, stage=stage, deployed_image="test:1")
                test_body = self._put(url, {"status": "DEPLOYED_TEST"})
                prod_body = self._put(url, {"version": "v1.0.0", "status": "DEPLOYED_PROD", "prod_commit_sha": "f" * 40})
                self.assertIsNotNone(test_body["deployed_test_at"])
                self.assertIsNotNone(prod_body["deployed_prod_at"])
                self.assertEqual(prod_body["deployed_test_at"], test_body["deployed_test_at"])
                renamed = self._put(url, {"title": "Umbenannt"})
                for key in ("id", "version", "status", "created_at", "deployed_test_at", "deployed_prod_at",
                            "prod_commit_sha", "stage_deployments", "tasks"):
                    self.assertEqual(renamed[key], prod_body[key], key)
                self.assertEqual(renamed["title"], "Umbenannt")
                self.assertEqual(self._put(url, {"status": "DEPLOYED_PROD"})["deployed_prod_at"], renamed["deployed_prod_at"])
                task.refresh_from_db()
                self.assertEqual(task.release_id, release.id)
                self.assertEqual(task.status, "REVIEW")
                deployment.refresh_from_db()
                self.assertEqual(deployment.deployed_image, "test:1")

    def test_notes_draft_uses_new_title_and_owner_with_or_without_project(self):
        for release, url, task_project in self._contexts():
            with self.subTest(url=url):
                Task.objects.create(project=task_project, release=release, title="Neuer Bericht")
                self._put(url, {"title": "Neues Release"})
                response = self.client.post(f"{url}/release-notes-draft", content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content)
                notes = response.json()["release_notes_user"]
                self.assertIn("Neues Release", notes)
                self.assertIn(release.owner_name, notes)
                self.assertIn("Neuer Bericht", notes)
                release.refresh_from_db()
                self.assertEqual(release.release_notes_user, notes)

    def test_delete_draft_keeps_tasks_and_other_releases(self):
        for release, url, task_project in self._contexts(order=2, git_tag="draft-tag"):
            with self.subTest(url=url):
                task = Task.objects.create(project=task_project, release=release, title="Offener Task", status="REVIEW")
                other = ProjectRelease.objects.create(project_id=release.project_id, application_id=release.application_id,
                                                      version="DRAFT-2", title="Anderes Release", order=3)
                response = self.client.delete(url)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json(), {"success": True})
                self.assertFalse(ProjectRelease.objects.filter(pk=release.pk).exists())
                task.refresh_from_db()
                self.assertIsNone(task.release_id)
                self.assertEqual(task.status, "REVIEW")
                self.assertEqual(task.project_id, task_project.id)
                other.refresh_from_db()
                self.assertEqual(other.order, 3)
                self.assertEqual(self.client.delete(url).status_code, 404)

    def test_wrong_context_rejects_update_and_delete(self):
        foreign_project = Project.objects.create(name="Fremdprojekt")
        foreign_app = Application.objects.create(name="Fremdanwendung")
        for release, _, _ in self._contexts():
            for url in (f"/api/v1/projects/{foreign_project.id}/releases/{release.id}",
                        f"/api/v1/projects/applications/{foreign_app.id}/releases/{release.id}"):
                with self.subTest(url=url):
                    self._put(url, {"title": "Falsch"}, 404)
                    self.assertEqual(self.client.delete(url).status_code, 404)
                    release.refresh_from_db()
                    self.assertEqual(release.title, "Entwurf")

    def test_app_release_can_also_be_edited_and_deleted_via_primary_project(self):
        release = ProjectRelease.objects.create(application=self.application, version="DRAFT-1", title="Patch")
        url = f"/api/v1/projects/{self.app_project.id}/releases/{release.id}"
        self.assertEqual(self._put(url, {"title": "Neuer Patch"})["title"], "Neuer Patch")
        self.assertEqual(self.client.delete(url).status_code, 200)
        self.assertFalse(ProjectRelease.objects.filter(pk=release.pk).exists())

    def test_application_without_any_project_supports_full_metadata_lifecycle(self):
        app = Application.objects.create(name="Eigenständige Anwendung")
        url = f"/api/v1/projects/applications/{app.id}/releases"
        response = self.client.post(url, {"title": "Entwurf"}, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        created = response.json()
        detail_url = f"{url}/{created['id']}"
        updated = self._put(detail_url, {"title": "Neue Version"})
        self.assertEqual(updated["version"], created["version"])
        self.assertIsNone(updated["project_id"])
        self.assertEqual(self.client.delete(detail_url).status_code, 200)

    def test_delete_rejects_completed_tasks_without_detaching_other_tasks(self):
        for release, url, task_project in self._contexts():
            with self.subTest(url=url):
                open_task = Task.objects.create(project=task_project, release=release, title="Offen")
                done_task = Task.objects.create(project=task_project, release=release, title="Erledigt", status="DONE")
                response = self.client.delete(url)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn(done_task.task_key, response.json()["detail"])
                self.assertEqual(set(release.tasks.values_list("pk", flat=True)), {open_task.pk, done_task.pk})

    def test_delete_protects_deployment_history_even_without_deployed_status(self):
        for release, url, task_project in self._contexts():
            task = Task.objects.create(project=task_project, release=release, title="Offen")
            stage = ProjectStage.objects.create(project_id=release.project_id, application_id=release.application_id,
                                                name="Test")
            now = timezone.now()
            for field, value, reset in (
                ("status", "DEPLOYED_TEST", "PLANNED"), ("status", "DEPLOYED_PROD", "PLANNED"),
                ("deployed_test_at", now, None), ("deployed_prod_at", now, None),
                ("prod_commit_sha", "a" * 40, ""),
                ("rollback", {"at": now.isoformat()}, {}), ("backmerge", {"state": "MERGED"}, {}),
            ):
                with self.subTest(url=url, field=field, value=value):
                    ProjectRelease.objects.filter(pk=release.pk).update(**{field: value})
                    self.assertEqual(self.client.delete(url).status_code, 400)
                    ProjectRelease.objects.filter(pk=release.pk).update(**{field: reset})
            stage.current_release_version = release.version
            stage.save(update_fields=["current_release_version"])
            self.assertEqual(self.client.delete(url).status_code, 400)
            stage.current_release_version = ""
            stage.save(update_fields=["current_release_version"])
            deployment = ReleaseStageDeployment.objects.create(release=release, stage=stage, status="PENDING")
            self.assertEqual(self.client.delete(url).status_code, 400)
            deployment.refresh_from_db()
            self.assertEqual(deployment.release_id, release.id)
            task.refresh_from_db()
            self.assertEqual(task.release_id, release.id)

    def test_delete_protects_deploy_jobs_without_stage_deployment(self):
        for release, url, _ in self._contexts():
            stage = ProjectStage.objects.create(project_id=release.project_id, application_id=release.application_id,
                                                name="Test")
            for model, kind in ((ApexJob, "IMPORT"), (ContainerJob, "DEPLOY")):
                with self.subTest(url=url, kind=kind):
                    job = model.objects.create(stage=stage, release=release, kind=kind)
                    response = self.client.delete(url)
                    self.assertEqual(response.status_code, 400, response.content)
                    job.refresh_from_db()
                    self.assertEqual(job.release_id, release.id)
                    job.delete()

    def test_delete_protects_base_release(self):
        for release, url, _ in self._contexts():
            with self.subTest(url=url):
                derived = ProjectRelease.objects.create(project_id=release.project_id, application_id=release.application_id,
                                                        version="DRAFT-2", title="Hotfix", base_release=release)
                response = self.client.delete(url)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn("Basis", response.json()["detail"])
                derived.refresh_from_db()
                self.assertEqual(derived.base_release_id, release.id)

    def test_delete_rolls_back_task_detachment_when_delete_fails(self):
        for release, url, task_project in self._contexts():
            with self.subTest(url=url):
                task = Task.objects.create(project=task_project, release=release, title="Offen")
                with patch.object(ProjectRelease, "delete", side_effect=RuntimeError("Löschfehler")):
                    with self.assertRaises(RuntimeError):
                        self.client.delete(url)
                task.refresh_from_db()
                self.assertEqual(task.release_id, release.id)
                self.assertTrue(ProjectRelease.objects.filter(pk=release.pk).exists())

    def test_delete_rolls_back_task_detachment_when_deployment_protects_release(self):
        for release, url, task_project in self._contexts():
            with self.subTest(url=url):
                task = Task.objects.create(project=task_project, release=release, title="Offen")
                stage = ProjectStage.objects.create(project_id=release.project_id, application_id=release.application_id,
                                                    name="Test")
                deployment = ReleaseStageDeployment.objects.create(release=release, stage=stage)
                reason = self._put(url, {})["delete_block_reason"]
                # Simuliert einen Nachweis, den die vorherige Prüfung noch nicht gesehen hat.
                with patch("apps.projects.services_release._has_deployment_history", return_value=False):
                    response = self.client.delete(url)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json()["detail"], reason)
                task.refresh_from_db()
                self.assertEqual(task.release_id, release.pk)
                deployment.refresh_from_db()
                self.assertEqual(deployment.release_id, release.pk)
                self.assertTrue(ProjectRelease.objects.filter(pk=release.pk).exists())

    def test_release_list_exposes_same_deletion_reason_as_delete(self):
        for release, url, task_project in self._contexts():
            with self.subTest(url=url):
                self.assertEqual(self._put(url, {})["delete_block_reason"], "")
                Task.objects.create(project=task_project, release=release, title="Erledigt", status="DONE")
                reason = self._put(url, {})["delete_block_reason"]
                response = self.client.delete(url)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(reason, response.json()["detail"])
                self.assertIn("DONE", reason)

    def test_application_task_filter_uses_effective_target(self):
        other = Application.objects.create(name="Andere Anwendung")
        direct = Task.objects.create(application=self.application, title="Direkt")
        implicit = Task.objects.create(project=self.app_project, title="Hauptanwendung")
        explicit = Task.objects.create(project=self.project, application=self.application, title="Explizit")
        Task.objects.create(project=self.app_project, application=other, title="Andere Zielanwendung")
        Task.objects.create(project=self.project, title="Anderes Projekt")
        response = self.client.get("/api/v1/tasks", {"application_id": str(self.application.id)})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual({row["id"] for row in response.json()}, {str(t.id) for t in (direct, implicit, explicit)})
