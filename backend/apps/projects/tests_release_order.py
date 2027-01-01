"""TW-337: Release-Reihenfolge per API bearbeiten (Projekt- und Anwendungsreleases)."""
import json
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase
from config.test_client import ApiReader

from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectThread
from apps.projects.services_release_merge import merge_release
from apps.tasks.models import Task, TaskLink


class ReleaseOrderApiMixin:
    client_class = ApiReader

    """Gemeinsame Fälle; die Unterklassen legen den Release-Kontext fest."""

    def url(self, release=None):
        raise NotImplementedError

    def list_url(self):
        raise NotImplementedError

    def make_task(self, title, **kwargs):
        raise NotImplementedError

    def setUp(self):
        self.project = Project.objects.create(name="Reihenfolge")
        self.setup_context()
        self.a = self.make_task("A")
        self.b = self.make_task("B")
        self.c = self.make_task("C")

    def load(self):
        resp = self.client.get(self.list_url())
        self.assertEqual(resp.status_code, 200, resp.content)
        return next(r for r in resp.json() if r["id"] == str(self.release.id))

    def put(self, task_ids, order_version):
        return self.client.put(
            self.url(),
            data=json.dumps({"task_ids": [str(i) for i in task_ids], "order_version": order_version}),
            content_type="application/json",
        )

    def test_release_output_contains_positions_and_version(self):
        rel = self.load()
        self.assertEqual([t["id"] for t in rel["tasks"]], [str(self.a.id), str(self.b.id), str(self.c.id)])
        self.assertEqual([t["release_position"] for t in rel["tasks"]], [1, 2, 3])
        # TW-258: TW-Schlüssel für Historie und Gesamt-Changelog
        self.assertEqual([t["task_key"] for t in rel["tasks"]], [self.a.task_key, self.b.task_key, self.c.task_key])
        self.assertTrue(all(t["task_key"] for t in rel["tasks"]))
        self.assertTrue(rel["order_version"])
        self.assertEqual(rel["order_warnings"], [])

    def test_order_is_saved_and_returned_identically_after_reload(self):
        version = self.load()["order_version"]
        resp = self.put([self.c.id, self.a.id, self.b.id], version)
        self.assertEqual(resp.status_code, 200, resp.content)
        expected = [str(self.c.id), str(self.a.id), str(self.b.id)]
        self.assertEqual([t["id"] for t in resp.json()["tasks"]], expected)
        rel = self.load()
        self.assertEqual([t["id"] for t in rel["tasks"]], expected)
        self.assertEqual([t["release_position"] for t in rel["tasks"]], [1, 2, 3])
        self.assertEqual(rel["order_version"], resp.json()["order_version"])
        self.assertNotEqual(rel["order_version"], version)

    def assert_rejected(self, task_ids, status=400, version=None):
        version = version or self.load()["order_version"]
        before = list(Task.objects.filter(release=self.release).order_by("release_position").values_list("id", flat=True))
        resp = self.put(task_ids, version)
        self.assertEqual(resp.status_code, status, resp.content)
        after = list(Task.objects.filter(release=self.release).order_by("release_position").values_list("id", flat=True))
        self.assertEqual(before, after)
        return resp.json()["detail"]

    def test_duplicate_ids_are_rejected(self):
        self.assertIn("Doppelt", self.assert_rejected([self.a.id, self.a.id, self.b.id, self.c.id]))

    def test_foreign_and_unknown_ids_are_rejected(self):
        other = Task.objects.create(project=self.project, title="Fremd")
        detail = self.assert_rejected([self.a.id, self.b.id, self.c.id, other.id])
        self.assertIn("Nicht in diesem Release", detail)
        self.assertIn(other.task_key, detail)
        self.assertIn("Nicht in diesem Release", self.assert_rejected([self.a.id, self.b.id, self.c.id, uuid4()]))

    def test_missing_ids_are_rejected(self):
        detail = self.assert_rejected([self.a.id, self.b.id])
        self.assertIn("Fehlend", detail)
        self.assertIn(self.c.task_key, detail)

    def test_stale_concurrent_change_is_rejected(self):
        version = self.load()["order_version"]
        self.assertEqual(self.put([self.b.id, self.a.id, self.c.id], version).status_code, 200)
        self.assert_rejected([self.c.id, self.b.id, self.a.id], status=409, version=version)
        # Ein inzwischen zugeordneter Task macht den alten Stand ebenfalls ungültig.
        version = self.load()["order_version"]
        self.make_task("D")
        self.assert_rejected([self.a.id, self.b.id, self.c.id], status=409, version=version)

    def test_contradicting_order_is_saved_with_task_link_warning(self):
        TaskLink.objects.create(source_task=self.a, target_task=self.b, link_type="BLOCKS")
        resp = self.put([self.b.id, self.a.id, self.c.id], self.load()["order_version"])
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual([t["id"] for t in body["tasks"]], [str(self.b.id), str(self.a.id), str(self.c.id)])
        b_out = body["tasks"][0]
        self.assertEqual(len(b_out["order_conflicts"]), 1)
        self.assertIn(self.a.task_key, b_out["order_conflicts"][0])
        self.assertIn("Position 2", b_out["order_conflicts"][0])
        self.assertEqual(len(body["order_warnings"]), 1)
        self.assertIn(self.b.task_key, body["order_warnings"][0])
        # Task-Ausgabe zeigt Position und Konflikt ebenso.
        task_out = self.client.get(f"/api/v1/tasks/{self.b.id}").json()
        self.assertEqual(task_out["release_position"], 1)
        self.assertEqual(task_out["release_order_conflicts"], b_out["order_conflicts"])
        listed = {t["id"]: t for t in self.client.get(f"/api/v1/tasks?release_id={self.release.id}").json()}
        self.assertEqual(listed[str(self.b.id)]["release_order_conflicts"], b_out["order_conflicts"])
        self.assertEqual(listed[str(self.a.id)]["release_order_conflicts"], [])

    def test_settled_predecessor_is_no_conflict(self):
        TaskLink.objects.create(source_task=self.a, target_task=self.b, link_type="BLOCKS")
        Task.objects.filter(pk=self.a.pk).update(forgejo_pr_merged=True)
        body = self.put([self.b.id, self.a.id, self.c.id], self.load()["order_version"]).json()
        self.assertEqual(body["order_warnings"], [])

    def test_blocking_thread_is_considered(self):
        base = ProjectThread.objects.create(project=self.project, title="Basis", position=1)
        later = ProjectThread.objects.create(project=self.project, title="Aufbau", position=2)
        later.blocked_by.add(base)
        Task.objects.filter(pk=self.a.pk).update(thread=base)
        Task.objects.filter(pk=self.c.pk).update(thread=later)
        body = self.put([self.c.id, self.b.id, self.a.id], self.load()["order_version"]).json()
        c_out = body["tasks"][0]
        self.assertEqual(len(c_out["order_conflicts"]), 1)
        self.assertIn(self.a.task_key, c_out["order_conflicts"][0])
        self.assertIn("Thread", c_out["order_conflicts"][0])

    def test_merge_list_uses_saved_release_order(self):
        version = self.load()["order_version"]
        self.put([self.c.id, self.a.id, self.b.id], version)
        seen = []
        with patch("apps.projects.services_release_merge._merge_release_task", side_effect=lambda t, r: seen.append(t.id)), \
                patch("apps.projects.services_release_merge.recalculate_release_readiness"):
            merge_release(self.release)
        self.assertEqual(seen, [self.c.id, self.a.id, self.b.id])

    def test_merge_list_still_puts_open_predecessors_first(self):
        TaskLink.objects.create(source_task=self.a, target_task=self.c, link_type="BLOCKS")
        self.put([self.c.id, self.b.id, self.a.id], self.load()["order_version"])
        seen = []
        with patch("apps.projects.services_release_merge._merge_release_task", side_effect=lambda t, r: seen.append(t.id)), \
                patch("apps.projects.services_release_merge.recalculate_release_readiness"):
            merge_release(self.release)
        self.assertEqual(seen, [self.a.id, self.c.id, self.b.id])


class ProjectReleaseOrderApiTests(ReleaseOrderApiMixin, TestCase):
    def setup_context(self):
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="R1")

    def url(self):
        return f"/api/v1/projects/{self.project.id}/releases/{self.release.id}/order"

    def list_url(self):
        return f"/api/v1/projects/{self.project.id}/releases/"

    def make_task(self, title, **kwargs):
        return Task.objects.create(project=self.project, release=self.release, title=title, **kwargs)


class ApplicationReleaseOrderApiTests(ReleaseOrderApiMixin, TestCase):
    def setup_context(self):
        self.app = Application.objects.create(name="App-Reihenfolge")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        self.release = ProjectRelease.objects.create(application=self.app, version="2.0.0", title="A1")

    def url(self):
        return f"/api/v1/projects/applications/{self.app.id}/releases/{self.release.id}/order"

    def list_url(self):
        return f"/api/v1/projects/applications/{self.app.id}/releases"

    def make_task(self, title, **kwargs):
        return Task.objects.create(
            project=self.project, application=self.app, release=self.release, title=title, **kwargs
        )

    def test_release_of_other_application_is_not_found(self):
        other = Application.objects.create(name="Andere")
        resp = self.client.put(
            f"/api/v1/projects/applications/{other.id}/releases/{self.release.id}/order",
            data=json.dumps({"task_ids": [], "order_version": "x"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 404)
