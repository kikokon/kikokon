"""TW-227: Release „Tasks zuordnen“ ergänzt (add) statt die Liste still zu ersetzen."""
import json
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease
from apps.tasks.models import Task


class ReleaseAssignTasksModeTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Release-Zuordnung")
        self.release = ProjectRelease.objects.create(project=self.project, version="0.2.0", title="Draft")
        self.t1 = Task.objects.create(project=self.project, title="Eins", release=self.release)
        self.t2 = Task.objects.create(project=self.project, title="Zwei", release=self.release)
        self.t3 = Task.objects.create(project=self.project, title="Drei")

    def _post(self, payload, release=None):
        rel = release or self.release
        return self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{rel.id}/tasks",
            data=json.dumps(payload),
            content_type="application/json",
        )

    def _release_ids(self, rel=None):
        return set(Task.objects.filter(release=rel or self.release).values_list("id", flat=True))

    def test_without_mode_adds_without_removing(self):
        resp = self._post({"task_ids": [str(self.t3.id)]})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id, self.t3.id})
        body = resp.json()
        self.assertEqual(body["added_task_keys"], [self.t3.task_key])
        self.assertEqual(body["removed_task_keys"], [])
        self.assertEqual(body["tasks_total"], 3)

    def test_add_is_idempotent_for_already_assigned_tasks(self):
        resp = self._post({"task_ids": [str(self.t1.id)], "mode": "add"})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["added_task_keys"], [])
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})

    def test_replace_removes_only_deselected(self):
        resp = self._post({"task_ids": [str(self.t1.id), str(self.t3.id)], "mode": "replace"})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self._release_ids(), {self.t1.id, self.t3.id})
        body = resp.json()
        self.assertEqual(body["added_task_keys"], [self.t3.task_key])
        self.assertEqual(body["removed_task_keys"], [self.t2.task_key])

    def test_replace_blocks_removal_from_prod_release(self):
        self.release.status = "DEPLOYED_PROD"
        self.release.deployed_prod_at = timezone.now()
        self.release.save()
        resp = self._post({"task_ids": [str(self.t1.id)], "mode": "replace"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn(self.t2.task_key, resp.json()["detail"])
        self.assertIn("ausgerollt", resp.json()["detail"])
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})

    def test_replace_blocks_removal_when_only_prod_timestamp_set(self):
        self.release.deployed_prod_at = timezone.now()
        self.release.save()
        resp = self._post({"task_ids": [], "mode": "replace"})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})

    def test_replace_blocks_removal_of_done_task_and_changes_nothing(self):
        self.t2.status = "DONE"
        self.t2.save()
        resp = self._post({"task_ids": [str(self.t3.id)], "mode": "replace"})
        self.assertEqual(resp.status_code, 400)
        detail = resp.json()["detail"]
        self.assertIn(self.t2.task_key, detail)
        self.assertNotIn(self.t1.task_key + ",", detail)
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})

    def test_add_to_prod_release_is_rejected(self):
        self.release.status = "DEPLOYED_PROD"
        self.release.save()
        resp = self._post({"task_ids": [str(self.t3.id)]})
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertIn("geplantes oder bereites Release", resp.json()["detail"])
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})

    def test_existing_prod_assignment_is_idempotent(self):
        self.release.status = "DEPLOYED_PROD"
        self.release.save()
        resp = self._post({"task_ids": [str(self.t1.id)]})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["added_task_keys"], [])
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})

    def test_invalid_mode_is_rejected(self):
        resp = self._post({"task_ids": [], "mode": "wipe"})
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})

    def test_create_from_base_rolls_back_protected_assignments_and_allows_retry(self):
        url = f"/api/v1/projects/{self.project.id}/releases/"
        payload = {
            "version": "0.2.1", "title": "Nachfolger",
            "task_ids": [str(self.t1.id), str(self.t2.id)],
            "release_notes_user": "Änderungsbericht der Basis",
        }
        for status, prod_at, task_status in (
            ("PLANNED", None, "DONE"),
            ("DEPLOYED_PROD", None, "TODO"),
            ("PLANNED", timezone.now(), "TODO"),
        ):
            with self.subTest(status=status, prod_at=prod_at, task_status=task_status):
                ProjectRelease.objects.filter(pk=self.release.pk).update(status=status, deployed_prod_at=prod_at)
                Task.objects.filter(pk=self.t2.pk).update(status=task_status)
                response = self.client.post(url, payload, content_type="application/json")
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn(self.t2.task_key, response.json()["detail"])
                self.assertEqual(ProjectRelease.objects.filter(project=self.project).count(), 1)
                self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})

        ProjectRelease.objects.filter(pk=self.release.pk).update(status="PLANNED", deployed_prod_at=None)
        response = self.client.post(url, payload, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        created = ProjectRelease.objects.get(pk=response.json()["id"])
        self.assertEqual(created.release_notes_user, payload["release_notes_user"])
        self.assertEqual(response.json()["release_notes_user"], payload["release_notes_user"])
        self.assertEqual(response.json()["tasks_total"], 2)
        self.assertEqual(self._release_ids(created), {self.t1.id, self.t2.id})
        self.assertEqual(self._release_ids(), set())

    def test_create_with_invalid_task_id_leaves_no_release(self):
        response = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/",
            {"version": "0.2.1", "title": "Nachfolger", "task_ids": [str(self.t1.id), str(uuid4())]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(ProjectRelease.objects.filter(project=self.project).count(), 1)
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})


class ApplicationReleaseAssignTasksModeTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="App-Projekt")
        self.app = Application.objects.create(name="App")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        self.release = ProjectRelease.objects.create(application=self.app, version="1.0.1", title="Patch", release_kind="PATCH")
        self.t1 = Task.objects.create(project=self.project, title="Eins", release=self.release)
        self.t2 = Task.objects.create(project=self.project, title="Zwei")

    def _post(self, context, task_ids, mode="add", release=None):
        rel = release or self.release
        return self.client.post(
            f"/api/v1/projects/{context}/releases/{rel.id}/tasks",
            {"task_ids": [str(task_id) for task_id in task_ids], "mode": mode},
            content_type="application/json",
        )

    def _contexts(self):
        return (f"applications/{self.app.id}", str(self.project.id))

    def _release_ids(self):
        return set(self.release.tasks.values_list("id", flat=True))

    def test_application_endpoint_defaults_to_add(self):
        resp = self.client.post(
            f"/api/v1/projects/applications/{self.app.id}/releases/{self.release.id}/tasks",
            data=json.dumps({"task_ids": [str(self.t2.id)]}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(
            set(Task.objects.filter(release=self.release).values_list("id", flat=True)), {self.t1.id, self.t2.id}
        )
        self.assertEqual(resp.json()["added_task_keys"], [self.t2.task_key])

    def test_both_contexts_can_add_and_remove_application_tasks(self):
        other_project = Project.objects.create(name="Zweites Hauptprojekt")
        ProjectApplication.objects.create(project=other_project, application=self.app, is_primary=True)
        direct = Task.objects.create(application=self.app, title="Projektlos")
        related = Task.objects.create(project=other_project, title="Zugehöriges Projekt")
        foreign_project = Project.objects.create(name="Projekt mit explizitem Anwendungsziel")
        explicit = Task.objects.create(project=foreign_project, application=self.app, title="Explizites Ziel")
        for context in self._contexts():
            with self.subTest(context=context):
                response = self._post(context, [direct.id, related.id, explicit.id])
                self.assertEqual(response.status_code, 200, response.content)
                self.assertCountEqual(response.json()["added_task_keys"], [direct.task_key, related.task_key, explicit.task_key])
                self.assertEqual(self._release_ids(), {self.t1.id, direct.id, related.id, explicit.id})
                response = self._post(context, [self.t1.id], mode="replace")
                self.assertEqual(response.status_code, 200, response.content)
                self.assertCountEqual(response.json()["removed_task_keys"], [direct.task_key, related.task_key, explicit.task_key])
                self.assertEqual(self._release_ids(), {self.t1.id})

    def test_invalid_assignments_reject_entire_replace(self):
        other_app = Application.objects.create(name="Fremdanwendung")
        foreign_project = Project.objects.create(name="Fremdprojekt")
        ProjectApplication.objects.create(project=foreign_project, application=self.app, is_primary=False)
        override = Task.objects.create(project=self.project, application=other_app, title="Anderes Ziel")
        foreign = Task.objects.create(project=foreign_project, title="Nur beteiligtes Projekt")
        unowned = Task.objects.create(title="Ohne Ziel")
        for context in self._contexts():
            missing_id = uuid4()
            for invalid_id, label in ((override.id, override.task_key), (foreign.id, foreign.task_key),
                                      (unowned.id, unowned.task_key), (missing_id, str(missing_id))):
                with self.subTest(context=context, invalid_id=invalid_id):
                    response = self._post(context, [self.t2.id, invalid_id], mode="replace")
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertIn(label, response.json()["detail"])
                    self.assertEqual(self._release_ids(), {self.t1.id})

    def test_both_contexts_accept_legacy_project_release_for_application_task(self):
        legacy = ProjectRelease.objects.create(project=self.project, version="0.9.0", title="Projekt-Release")
        task = Task.objects.create(application=self.app, title="Projektlos")
        for context in self._contexts():
            with self.subTest(context=context):
                response = self._post(context, [task.id], release=legacy)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["added_task_keys"], [task.task_key])
                response = self._post(context, [], mode="replace", release=legacy)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["removed_task_keys"], [task.task_key])

    def test_both_contexts_enforce_open_target_release_and_protected_removal(self):
        for context in self._contexts():
            with self.subTest(context=context):
                ProjectRelease.objects.filter(pk=self.release.pk).update(status="DEPLOYED_TEST")
                response = self._post(context, [self.t2.id])
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(self._release_ids(), {self.t1.id})
                ProjectRelease.objects.filter(pk=self.release.pk).update(status="READY")
                Task.objects.filter(pk=self.t1.pk).update(status="DONE")
                response = self._post(context, [self.t2.id], mode="replace")
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn(self.t1.task_key, response.json()["detail"])
                self.assertEqual(self._release_ids(), {self.t1.id})
                response = self._post(context, [self.t2.id])
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})
                response = self._post(context, [self.t1.id], mode="replace")
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(self._release_ids(), {self.t1.id})

    def test_moving_tasks_preserves_protected_source_assignments(self):
        source = ProjectRelease.objects.create(application=self.app, version="1.0.0", title="Alt")
        task = Task.objects.create(project=self.project, release=source, title="Historisch")
        for context in self._contexts():
            for status, prod_at, task_status in (
                ("PLANNED", None, "DONE"),
                ("DEPLOYED_PROD", None, "TODO"),
                ("PLANNED", timezone.now(), "TODO"),
            ):
                with self.subTest(context=context, status=status, prod_at=prod_at, task_status=task_status):
                    ProjectRelease.objects.filter(pk=source.pk).update(status=status, deployed_prod_at=prod_at)
                    Task.objects.filter(pk=task.pk).update(status=task_status)
                    response = self._post(context, [self.t2.id, task.id], mode="replace")
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertIn(task.task_key, response.json()["detail"])
                    self.assertEqual(self._release_ids(), {self.t1.id})
                    task.refresh_from_db()
                    self.assertEqual(task.release_id, source.id)

    def test_unprotected_task_can_move_between_releases(self):
        source = ProjectRelease.objects.create(application=self.app, version="0.9.0", title="Alt")
        self.t2.release = source
        self.t2.save()
        response = self._post(str(self.project.id), [self.t2.id])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._release_ids(), {self.t1.id, self.t2.id})

    def test_projectless_patch_creation_assigns_tasks_and_rolls_back_invalid_requests(self):
        app = Application.objects.create(name="Eigenständige Anwendung")
        task = Task.objects.create(application=app, title="Patch-Task")
        url = f"/api/v1/projects/applications/{app.id}/releases"
        data = {"version": "1.0.1", "title": "Patch", "release_kind": "PATCH", "task_ids": [str(task.id), str(self.t2.id)]}
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(ProjectRelease.objects.filter(application=app).exists())
        task.refresh_from_db()
        self.assertIsNone(task.release_id)
        data["task_ids"] = [str(task.id)]
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["tasks_total"], 1)
        task.refresh_from_db()
        self.assertEqual(str(task.release_id), response.json()["id"])
