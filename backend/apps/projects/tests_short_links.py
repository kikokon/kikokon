"""Kurzlinks wie /TW-123, /TH-12, /DRAFT-13, /KASSE und /KASSE/DRAFT-13."""
from django.db import IntegrityError, transaction
from config.test_client import ApiReader
from django.test import TestCase

from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectThread
from apps.tasks.models import Task

URL = "/api/v1/short-links/resolve"


class ShortLinkResolveTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.shop = Project.objects.create(name="Kasse", short_key="KASSE")
        self.other = Project.objects.create(name="Lager")
        self.app = Application.objects.create(name="Etikettendruck", short_key="ETIKETT")

    def resolve(self, key):
        res = self.client.get(URL, {"key": key})
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def routes(self, key):
        return [hit["route"] for hit in self.resolve(key)]

    def test_task_and_thread_keys_open_their_dialogs(self):
        thread = ProjectThread.objects.create(project=self.shop, title="Beleg")
        task = Task.objects.create(title="Druck", project=self.shop)
        self.assertEqual(self.routes(task.task_key.lower()), [f"/tasks?task={task.id}"])
        self.assertEqual(self.routes(thread.thread_key), [f"/projects?project={self.shop.id}&thread={thread.id}"])
        self.assertEqual(self.resolve(task.task_key)[0]["title"], "Druck")

    def test_draft_in_two_projects_offers_both_and_scope_picks_one(self):
        a = ProjectRelease.objects.create(project=self.shop, version="DRAFT-1", title="Frühling")
        b = ProjectRelease.objects.create(project=self.other, version="DRAFT-1", title="Umbau")
        hits = self.resolve("draft-1")
        self.assertEqual({h["id"] for h in hits}, {str(a.id), str(b.id)})
        self.assertEqual({h["context"] for h in hits}, {"Kasse", "Lager"})
        self.assertEqual(self.routes("kasse/DRAFT-1"), [f"/projects?project={self.shop.id}&release={a.id}"])

    def test_scope_covers_releases_of_the_primary_application(self):
        ProjectApplication.objects.create(project=self.shop, application=self.app, is_primary=True)
        rel = ProjectRelease.objects.create(application=self.app, version="v1.4.0", title="Druck")
        self.assertEqual(self.routes("KASSE/V1.4.0"), [f"/applications?application={self.app.id}&release={rel.id}"])
        self.assertEqual(self.routes("ETIKETT/v1.4.0"), [f"/applications?application={self.app.id}&release={rel.id}"])

    def test_scope_does_not_open_things_of_another_project(self):
        task = Task.objects.create(title="Regal", project=self.other)
        self.assertEqual(self.resolve(f"KASSE/{task.task_key}"), [])
        self.assertEqual(self.resolve(f"UNBEKANNT/{task.task_key}"), [])

    def test_project_and_application_keys(self):
        self.assertEqual(self.routes("kasse"), [f"/projects?project={self.shop.id}"])
        self.assertEqual(self.routes("ETIKETT"), [f"/applications?application={self.app.id}"])

    def test_unknown_or_odd_keys_find_nothing(self):
        for key in ("TW-999999", "TW-99999999999999999999", "TH-0", "GIBTSNICHT", "", "/", "A/B/C", "x" * 300):
            self.assertEqual(self.resolve(key), [], key)


class DraftNameTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Kasse")
        self.rel = ProjectRelease.objects.create(project=self.project, version="DRAFT-1", title="Frühling")
        self.base = f"/api/v1/projects/{self.project.id}/releases"

    def assert_old_link_works(self):
        hits = self.client.get(URL, {"key": "DRAFT-1"}).json()
        self.assertEqual([h["id"] for h in hits], [str(self.rel.id)])

    def test_assigned_version_keeps_the_draft_link(self):
        res = self.client.post(f"{self.base}/{self.rel.id}/assign-version", {"custom_version": "v1.0.0"}, content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assert_old_link_works()
        # Eine zweite Umbenennung verliert den Entwurfsnamen nicht
        self.client.post(f"{self.base}/{self.rel.id}/assign-version", {"custom_version": "v1.0.1"}, content_type="application/json")
        self.assert_old_link_works()

    def test_edited_version_keeps_the_draft_link(self):
        res = self.client.put(f"{self.base}/{self.rel.id}", {"version": "v2.0.0"}, content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assert_old_link_works()

    def test_used_draft_numbers_are_not_given_out_again(self):
        from apps.projects.router import _next_draft_version_for_qs

        ProjectRelease.objects.filter(pk=self.rel.pk).update(version="v1.0.0", draft_version="DRAFT-1")
        self.assertEqual(_next_draft_version_for_qs(ProjectRelease.objects.all()), "DRAFT-2")


class ShortKeyValidationTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Kasse")

    def save(self, key, project=None):
        project = project or self.project
        return self.client.put(f"/api/v1/projects/{project.id}", {"name": project.name, "short_key": key}, content_type="application/json")

    def test_key_is_normalized_and_kept_by_older_clients(self):
        self.assertEqual(self.save(" kasse ").json()["short_key"], "KASSE")
        res = self.client.put(f"/api/v1/projects/{self.project.id}", {"name": "Kasse"}, content_type="application/json")
        self.assertEqual(res.json()["short_key"], "KASSE")
        self.assertEqual(self.save("").json()["short_key"], "")

    def test_invalid_and_reserved_keys_are_rejected(self):
        for key in ("K", "1KASSE", "KAS-SE", "ZULANGESKEY", "TH", "DRAFT", "TASKS", "SETTINGS", "API", "TW", "KÄSE"):
            self.assertEqual(self.save(key).status_code, 400, key)

    def test_tw_belongs_to_the_system_project(self):
        own = Project.objects.filter(is_self=True).first() or Project.objects.create(name="KIKokon", is_self=True)
        self.assertEqual(self.save("TW", own).status_code, 200)

    def test_key_is_unique_across_projects_and_applications(self):
        self.save("KASSE")
        body = {"name": "Etikettendruck", "short_key": "kasse"}
        res = self.client.post("/api/v1/projects/applications/", body, content_type="application/json")
        self.assertEqual(res.status_code, 409, res.content)
        res = self.client.post("/api/v1/projects/applications/", {**body, "short_key": "ETIKETT"}, content_type="application/json")
        self.assertEqual((res.status_code, res.json()["short_key"]), (201, "ETIKETT"))
        self.assertEqual(self.save("ETIKETT").status_code, 409)
        res = self.client.put(f"/api/v1/projects/applications/{res.json()['id']}", {"short_key": ""}, content_type="application/json")
        self.assertEqual(res.json()["short_key"], "")

    def test_database_refuses_duplicates_but_allows_empty(self):
        Project.objects.create(name="A")
        Project.objects.create(name="B", short_key="DOPPELT")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Project.objects.create(name="C", short_key="DOPPELT")
