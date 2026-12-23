from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import Application, ProjectApplication
from apps.tasks.models import CodeSnippet, Task


class TaskReleaseGateTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Release-Gate")
        self.task = Task.objects.create(title="Task", project=self.project)

    def _update(self, **data):
        return self.client.put(f"/api/v1/tasks/{self.task.id}", data, content_type="application/json")

    def test_update_only_assigns_planned_or_ready_releases_without_status_change(self):
        for release_status, _ in ProjectRelease.STATUS_CHOICES:
            with self.subTest(release_status=release_status):
                release = ProjectRelease.objects.create(
                    project=self.project, title=release_status, version=release_status, status=release_status
                )
                previous_release_id = self.task.release_id
                response = self._update(release_id=str(release.id))
                self.task.refresh_from_db()
                if release_status in ("PLANNED", "READY"):
                    self.assertEqual(response.status_code, 200, response.content)
                    self.assertEqual(self.task.release_id, release.id)
                else:
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertEqual(self.task.release_id, previous_release_id)
                self.assertEqual(self.task.status, "TODO")

        response = self._update(release_id=None)
        self.assertEqual(response.status_code, 200, response.content)
        self.task.refresh_from_db()
        self.assertIsNone(self.task.release_id)

    def test_update_preserves_existing_protected_release(self):
        release = ProjectRelease.objects.create(project=self.project, title="Historisch", version="1")
        for release_status, prod_at, task_status in (
            ("PLANNED", None, "DONE"),
            ("DEPLOYED_PROD", None, "TODO"),
            ("PLANNED", timezone.now(), "TODO"),
        ):
            ProjectRelease.objects.filter(pk=release.pk).update(status=release_status, deployed_prod_at=prod_at)
            Task.objects.filter(pk=self.task.pk).update(release=release, status=task_status)
            for data in ({"title": "Bearbeitet"}, {"release_id": str(release.id)}):
                with self.subTest(release_status=release_status, prod_at=prod_at, task_status=task_status, data=data):
                    response = self._update(**data)
                    self.assertEqual(response.status_code, 200, response.content)
                    self.assertEqual(response.json()["release_id"], str(release.id))

    def test_update_blocks_removal_and_reassignment_of_protected_release(self):
        app = Application.objects.create(name="Anwendung")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        target = ProjectRelease.objects.create(application=app, title="Ziel", version="2")
        for owner in ({"project": self.project}, {"application": app}):
            source = ProjectRelease.objects.create(**owner, title="Historisch", version="1")
            for release_status, prod_at, task_status in (
                ("PLANNED", None, "DONE"),
                ("DEPLOYED_PROD", None, "TODO"),
                ("READY", timezone.now(), "TODO"),
            ):
                ProjectRelease.objects.filter(pk=source.pk).update(status=release_status, deployed_prod_at=prod_at)
                Task.objects.filter(pk=self.task.pk).update(release=source, status=task_status)
                for release_id in (None, str(target.id)):
                    with self.subTest(owner=owner, release_status=release_status, prod_at=prod_at,
                                      task_status=task_status, release_id=release_id):
                        response = self._update(release_id=release_id, status="BLOCKED", title="Geändert")
                        self.assertEqual(response.status_code, 400, response.content)
                        self.assertIn(self.task.task_key, response.json()["detail"])
                        self.assertIn("DONE" if task_status == "DONE" else "Prod", response.json()["detail"])
                        self.task.refresh_from_db()
                        self.assertEqual(self.task.release_id, source.id)
                        self.assertEqual(self.task.status, task_status)
                        self.assertEqual(self.task.title, "Task")

    def test_delete_preserves_protected_release_assignments_and_snippets(self):
        app = Application.objects.create(name="Anwendung")
        for owner in ({"project": self.project}, {"application": app}):
            release = ProjectRelease.objects.create(**owner, title="Historisch", version="1")
            for release_status, prod_at, task_status, reason in (
                ("PLANNED", None, "DONE", "DONE"),
                ("DEPLOYED_PROD", None, "TODO", "Prod"),
                ("READY", timezone.now(), "TODO", "Prod"),
            ):
                with self.subTest(owner=owner, release_status=release_status, task_status=task_status):
                    ProjectRelease.objects.filter(pk=release.pk).update(status=release_status, deployed_prod_at=prod_at)
                    task = Task.objects.create(**owner, title="Historischer Task", release=release, status=task_status)
                    snippet = CodeSnippet.objects.create(task=task, title="Nachweis", code_content="test")
                    response = self.client.delete(f"/api/v1/tasks/{task.id}")
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertIn(task.task_key, response.json()["detail"])
                    self.assertIn(reason, response.json()["detail"])
                    task.refresh_from_db()
                    self.assertEqual(task.release_id, release.id)
                    self.assertEqual(task.status, task_status)
                    self.assertTrue(task.snippets.filter(pk=snippet.pk).exists())

    def test_delete_allows_unprotected_tasks_and_cascades_snippets(self):
        for release_status, task_status in (
            (None, "TODO"),
            (None, "DONE"),
            ("PLANNED", "TODO"),
            ("READY", "REVIEW"),
            ("DEPLOYED_TEST", "TODO"),
        ):
            with self.subTest(release_status=release_status, task_status=task_status):
                release = None
                if release_status:
                    release = ProjectRelease.objects.create(
                        project=self.project, title=release_status, version=release_status, status=release_status
                    )
                task = Task.objects.create(project=self.project, title="Löschbar", release=release, status=task_status)
                snippet = CodeSnippet.objects.create(task=task, title="Snippet", code_content="test")
                response = self.client.delete(f"/api/v1/tasks/{task.id}")
                self.assertEqual(response.status_code, 200, response.content)
                self.assertTrue(response.json()["success"])
                self.assertFalse(Task.objects.filter(pk=task.pk).exists())
                self.assertFalse(CodeSnippet.objects.filter(pk=snippet.pk).exists())
                if release:
                    self.assertTrue(ProjectRelease.objects.filter(pk=release.pk).exists())

    def test_update_validates_release_against_effective_target(self):
        app = Application.objects.create(name="Hauptanwendung")
        override = Application.objects.create(name="Ziel-Anwendung")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        release = ProjectRelease.objects.create(application=app, title="Hauptanwendung", version="1")
        target_release = ProjectRelease.objects.create(application=override, title="Ziel-Anwendung", version="1")
        self.assertEqual(self._update(release_id=str(release.id)).status_code, 200)

        for release_id in (str(uuid4()), str(target_release.id)):
            with self.subTest(release_id=release_id):
                response = self._update(release_id=release_id)
                self.assertEqual(response.status_code, 400, response.content)
                self.task.refresh_from_db()
                self.assertEqual(self.task.release_id, release.id)

        response = self._update(application_id=str(override.id), release_id=str(target_release.id))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["release_id"], str(target_release.id))

    def test_create_rejects_deployed_release(self):
        release = ProjectRelease.objects.create(
            project=self.project, title="Test", version="1", status="DEPLOYED_TEST"
        )
        response = self.client.post("/api/v1/tasks", {
            "title": "Neuer Task", "project_id": str(self.project.id), "release_id": str(release.id),
        }, content_type="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(Task.objects.filter(title="Neuer Task").exists())

    def test_transition_checks_every_release_status(self):
        for release_status in (None, *(status for status, _ in ProjectRelease.STATUS_CHOICES)):
            with self.subTest(release_status=release_status):
                release = None
                if release_status:
                    release = ProjectRelease.objects.create(
                        project=self.project, title=release_status, version=release_status, status=release_status
                    )
                Task.objects.filter(pk=self.task.pk).update(status="TODO", release=release)
                response = self._update(status="IN_PROGRESS")
                if release_status in ("PLANNED", "READY"):
                    self.assertEqual(response.status_code, 200, response.content)
                else:
                    self.assertEqual(response.status_code, 409, response.content)
                    self.assertEqual(response.json()["code"], "release_required")
                    self.task.refresh_from_db()
                    self.assertEqual(self.task.status, "TODO")

    def test_transition_uses_release_from_same_request(self):
        release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task.release = release
        self.task.save()
        for release_id in (None, str(uuid4())):
            with self.subTest(release_id=release_id):
                response = self._update(status="IN_PROGRESS", release_id=release_id)
                self.assertEqual(response.status_code, 409, response.content)
                self.assertEqual(response.json()["code"], "release_required")
                self.task.refresh_from_db()
                self.assertEqual(self.task.release_id, release.id)
        Task.objects.filter(pk=self.task.pk).update(release=None)
        response = self._update(status="IN_PROGRESS", release_id=str(release.id))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["release_id"], str(release.id))

    def test_paused_task_still_requires_release_for_transition(self):
        self.task.is_paused = True
        self.task.save()
        response = self._update(status="IN_PROGRESS")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "release_required")

    def test_existing_in_progress_task_can_be_edited_without_release(self):
        Task.objects.filter(pk=self.task.pk).update(status="IN_PROGRESS")
        for data in ({"title": "Bearbeitet"}, {"status": "IN_PROGRESS"}):
            with self.subTest(data=data):
                response = self._update(**data)
                self.assertEqual(response.status_code, 200, response.content)

    def test_direct_creation_in_progress_requires_release(self):
        data = {"title": "Direkt begonnen", "status": "IN_PROGRESS"}
        response = self.client.post("/api/v1/tasks", data, content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "release_required")
        self.assertFalse(Task.objects.filter(title=data["title"]).exists())
        release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        data.update(project_id=str(self.project.id), release_id=str(release.id))
        response = self.client.post("/api/v1/tasks", data, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
