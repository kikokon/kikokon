"""TW-341/TW-814: Aufgabenboard und Listenansicht nach Release filtern und sortieren."""
from datetime import datetime, timedelta, timezone as dt_timezone
from uuid import UUID

from django.test import TestCase
from config.test_client import ApiReader

from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.projects.models_applications import Application
from apps.tasks.models import Task


class TaskReleaseFilterTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Shop")
        self.app = Application.objects.create(name="Kasse")
        self.project_release = ProjectRelease.objects.create(project=self.project, title="Frühling", version="1.0.0")
        self.app_release = ProjectRelease.objects.create(application=self.app, title="Frühling", version="1.0.0")

    def test_release_options_name_project_and_application_releases_distinctly(self):
        rows = self.client.get("/api/v1/tasks/release-options").json()
        by_id = {row["id"]: row for row in rows}
        project_row = by_id[str(self.project_release.id)]
        app_row = by_id[str(self.app_release.id)]
        self.assertEqual((project_row["scope"], project_row["scope_name"]), ("PROJECT", "Shop"))
        self.assertEqual((app_row["scope"], app_row["scope_name"]), ("APPLICATION", "Kasse"))
        self.assertEqual(project_row["label"], "Projekt Shop · 1.0.0 – Frühling")
        self.assertEqual(app_row["label"], "Anwendung Kasse · 1.0.0 – Frühling")
        self.assertNotEqual(project_row["label"], app_row["label"])

    def test_release_filter_includes_projectless_application_tasks(self):
        loose = Task.objects.create(title="Kassenfehler", application=self.app, release=self.app_release)
        Task.objects.create(title="Anderes", project=self.project, release=self.project_release)
        rows = self.client.get(f"/api/v1/tasks?release_id={self.app_release.id}").json()
        self.assertEqual([r["id"] for r in rows], [str(loose.id)])
        self.assertIsNone(rows[0]["project_id"])

    def test_release_filter_returns_release_order_across_threads_and_status(self):
        t1 = ProjectThread.objects.create(project=self.project, title="A")
        t2 = ProjectThread.objects.create(project=self.project, title="B")
        a = Task.objects.create(title="A", project=self.project, thread=t1, status="DONE", release=self.project_release)
        b = Task.objects.create(title="B", project=self.project, thread=t2, status="TODO", release=self.project_release)
        c = Task.objects.create(title="C", project=self.project, thread=t1, status="IN_PROGRESS", release=self.project_release)
        Task.objects.filter(pk=a.pk).update(release_position=3)
        Task.objects.filter(pk=b.pk).update(release_position=1)
        Task.objects.filter(pk=c.pk).update(release_position=2)
        rows = self.client.get(f"/api/v1/tasks?release_id={self.project_release.id}").json()
        self.assertEqual([r["title"] for r in rows], ["B", "C", "A"])
        self.assertEqual([r["release_position"] for r in rows], [1, 2, 3])
        paged = self.client.get(f"/api/v1/tasks/paged?release_id={self.project_release.id}&limit=2").json()
        self.assertEqual([r["title"] for r in paged["items"]], ["B", "C"])


class TaskDefaultOrderTests(TestCase):
    """TW-814: Ohne Release gilt „neueste zuerst“, nicht die zufällige interne ID."""

    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Shop")
        start = datetime(2026, 1, 1, tzinfo=dt_timezone.utc)
        # (ID, Alter in Tagen): 2 und 7 sind gleich alt, sonst weicht die Reihenfolge der IDs vom Alter ab
        for number, day in ((5, 1), (1, 3), (7, 2), (2, 2), (9, 0), (3, 4)):
            task = Task.objects.create(id=UUID(int=number), title=str(number), project=self.project)
            Task.objects.filter(pk=task.pk).update(created_at=start + timedelta(days=day))
        self.expected = ["3", "1", "2", "7", "5", "9"]

    def _titles(self, path):
        data = self.client.get(f"/api/v1/tasks{path}").json()
        return [row["title"] for row in (data["items"] if isinstance(data, dict) else data)]

    def test_newest_first_then_id(self):
        self.assertEqual(self._titles(""), self.expected)
        self.assertEqual(self._titles(f"?project_id={self.project.id}&status=TODO"), self.expected)

    def test_limit_and_offset_cut_the_same_order(self):
        self.assertEqual(self._titles("?limit=2"), self.expected[:2])
        self.assertEqual(self._titles("?offset=4"), self.expected[4:])
        for path in ("", "/paged"):
            with self.subTest(path=path):
                pages = [self._titles(f"{path}?limit=2&offset={offset}") for offset in (0, 2, 4, 6)]
                self.assertEqual(sum(pages, []), self.expected)
