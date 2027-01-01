"""TW-124: Dringende Änderungen – Vorziehen (Fall 1) und Release-Schnitt (Fall 2), erst nach Bestätigung."""
import datetime
import json

from django.test import TestCase
from config.test_client import ApiReader
from ninja.errors import HttpError

from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease
from apps.projects.services_release_merge import ensure_active_release
from apps.tasks.models import Task


class UrgentChangeTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="ThreadWeaver")
        self.a = ProjectRelease.objects.create(
            project=self.project, version="1.5.0", title="Herbst", order=1, goal="Export",
            target_date=datetime.date(2026, 12, 20), target_date_kind="FIXED", release_notes_user="alt",
        )
        self.b = ProjectRelease.objects.create(project=self.project, version="1.6.0", title="Winter", order=2)
        self.open_pr = Task.objects.create(
            project=self.project, release=self.a, title="Offener PR", status="APPROVED", forgejo_pr_number=7,
        )
        self.todo = Task.objects.create(project=self.project, release=self.a, title="Noch nicht begonnen", status="TODO")
        self.x = Task.objects.create(project=self.project, title="Dringender Fix", status="TODO", category="BUGFIX")
        self.url = f"/api/v1/projects/{self.project.id}/releases/{self.a.id}/urgent"

    def _merged(self, title="Schon gemergt"):
        return Task.objects.create(
            project=self.project, release=self.a, title=title, status="REVIEW", forgejo_pr_number=3, forgejo_pr_merged=True,
        )

    def _preview(self, task=None):
        return self.client.get(f"{self.url}?task_id={(task or self.x).id}")

    def _apply(self, action, **extra):
        return self.client.post(
            self.url, data=json.dumps({"task_id": str(self.x.id), "action": action, **extra}),
            content_type="application/json", headers={"X-KIKokon-User": "morgan"},
        )

    def _state(self):
        return {
            r.version: (r.order, sorted(r.tasks.values_list("title", flat=True)))
            for r in ProjectRelease.objects.filter(project=self.project)
        }

    # -- Vorschau ----------------------------------------------------------------------------

    def test_preview_recommends_advance_when_nothing_is_on_main_and_changes_nothing(self):
        before = self._state()
        data = self._preview().json()
        self.assertEqual(data["recommendation"], "ADVANCE")
        self.assertIn("noch nichts auf main", data["reason"])
        self.assertIn("fix (20.12.2026)", data["reason"])
        self.assertEqual([t["title"] for t in data["advance"]["moving"]], ["Dringender Fix"])
        self.assertCountEqual([t["title"] for t in data["advance"]["waiting"]], ["Offener PR", "Noch nicht begonnen"])
        self.assertEqual([t["title"] for t in data["advance"]["to_sync"]], ["Offener PR"])  # nur was schon einen PR hat
        self.assertEqual([r["version"] for r in data["shifted_releases"]], ["1.6.0"])
        self.assertEqual(self._state(), before)

    def test_preview_recommends_the_cut_when_tasks_are_already_merged(self):
        self._merged()
        data = self._preview().json()
        self.assertEqual(data["recommendation"], "CUT")
        self.assertIn("liegen schon auf main", data["reason"])
        self.assertIn("A1 diesen Termin", data["reason"])
        self.assertCountEqual([t["title"] for t in data["cut"]["a1"]], ["Schon gemergt", "Dringender Fix"])
        self.assertCountEqual([t["title"] for t in data["cut"]["a2"]], ["Offener PR", "Noch nicht begonnen"])
        self.assertEqual([t["title"] for t in data["cut"]["to_sync"]], ["Offener PR"])

    def test_soft_date_is_named_as_movable(self):
        ProjectRelease.objects.filter(pk=self.a.pk).update(target_date_kind="SOFT")
        self.assertIn("weich (20.12.2026)", self._preview().json()["reason"])

    # -- Vorziehen ---------------------------------------------------------------------------

    def test_advance_puts_the_new_release_before_a_and_as_prs_wait(self):
        res = self._apply("ADVANCE", version="1.4.1", title="Hotfix Export")
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        new = ProjectRelease.objects.get(version="1.4.1")
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.assertLess(new.order, self.a.order)
        self.assertEqual((new.order, self.a.order, self.b.order), (1, 2, 3))
        self.assertEqual((data["new_order"], data["release_order"]), (1, 2))
        self.assertEqual(list(new.tasks.values_list("title", flat=True)), ["Dringender Fix"])
        self.assertCountEqual(self.a.tasks.values_list("title", flat=True), ["Offener PR", "Noch nicht begonnen"])
        # Die PRs von A warten: Mergen darf nur das vorderste offene Release
        ensure_active_release(new)
        with self.assertRaises(HttpError) as ctx:
            ensure_active_release(self.a)
        self.assertIn("1.4.1", str(ctx.exception))
        self.assertIn("Dringender Fix", new.release_notes_user)

    def test_advance_without_version_uses_a_draft_version(self):
        self.assertEqual(self._apply("ADVANCE").status_code, 200)
        self.assertTrue(ProjectRelease.objects.filter(version="DRAFT-1", order=1).exists())

    # -- Schnitt -----------------------------------------------------------------------------

    def test_cut_keeps_exactly_merged_plus_x_in_a1_and_moves_the_rest(self):
        self._merged()
        res = self._apply("CUT", version="1.5.1")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()["kept"], res.json()["moved"]), (2, 2))
        a2 = ProjectRelease.objects.get(version="1.5.1")
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.assertCountEqual(self.a.tasks.values_list("title", flat=True), ["Schon gemergt", "Dringender Fix"])
        self.assertCountEqual(a2.tasks.values_list("title", flat=True), ["Offener PR", "Noch nicht begonnen"])
        self.assertEqual((self.a.order, a2.order, self.b.order), (1, 2, 3))
        self.assertEqual((a2.title, a2.goal, a2.base_release_id, a2.target_date), ("Herbst (Teil 2)", "Export", self.a.id, None))
        self.assertEqual(str(self.a.target_date), "2026-12-20")  # A1 behält den fixen Termin
        # Die Änderungsberichte beider sind angepasst
        self.assertNotEqual(self.a.release_notes_user, "alt")
        for expected, missing, notes in (
            ("Dringender Fix", "Offener PR", self.a.release_notes_user),
            ("Offener PR", "Dringender Fix", a2.release_notes_user),
        ):
            self.assertIn(expected, notes)
            self.assertNotIn(missing, notes)

    def test_cut_takes_x_out_of_another_open_release(self):
        self._merged()
        Task.objects.filter(pk=self.x.pk).update(release=self.b)
        ProjectRelease.objects.filter(pk=self.b.pk).update(release_notes_user="Dringender Fix steht hier")
        self.assertEqual(self._apply("CUT").status_code, 200)
        self.assertEqual(Task.objects.get(pk=self.x.pk).release_id, self.a.id)
        self.b.refresh_from_db()
        self.assertNotIn("Dringender Fix", self.b.release_notes_user)

    def test_ready_release_is_planned_again_after_the_cut(self):
        self._merged()
        Task.objects.filter(pk__in=[self.open_pr.pk, self.todo.pk]).delete()
        ProjectRelease.objects.filter(pk=self.a.pk).update(status="READY")
        self.assertEqual(self._apply("CUT").status_code, 200)
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, "PLANNED")

    # -- Schutz ------------------------------------------------------------------------------

    def test_invalid_requests_change_nothing(self):
        before = self._state()
        foreign = Task.objects.create(project=Project.objects.create(name="Fremd"), title="Fremd")
        merged = self._merged("X schon gemergt")
        before = self._state()
        self.assertEqual(self._preview(foreign).status_code, 400)
        self.assertEqual(self._preview(merged).status_code, 409)
        self.assertEqual(self._apply("VIELLEICHT").status_code, 400)
        self.assertEqual(self._apply("ADVANCE", version="1.6.0").status_code, 400)  # Version vergeben
        ProjectRelease.objects.filter(pk=self.a.pk).update(status="DEPLOYED_PROD")
        self.assertEqual(self._apply("CUT").status_code, 409)
        self.assertEqual(self._preview().status_code, 409)
        self.assertEqual(self._state(), before)
        self.assertEqual(ProjectRelease.objects.count(), 2)

    def test_failed_advance_rolls_back_the_new_order(self):
        res = self._apply("ADVANCE", version="1.6.0")
        self.assertEqual(res.status_code, 400)
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.assertEqual((self.a.order, self.b.order), (1, 2))
        self.assertIsNone(Task.objects.get(pk=self.x.pk).release_id)

    def test_release_without_order_gets_one_so_the_new_release_can_go_first(self):
        ProjectRelease.objects.filter(pk=self.a.pk).update(order=None)
        self.assertEqual(self._apply("ADVANCE", version="1.4.1").status_code, 200)
        new = ProjectRelease.objects.get(version="1.4.1")
        self.a.refresh_from_db()
        self.assertLess(new.order, self.a.order)


class ApplicationUrgentChangeTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.app = Application.objects.create(name="Anwendung")
        self.other_app = Application.objects.create(name="Andere Anwendung")
        self.project = Project.objects.create(name="Erstes Hauptprojekt")
        self.related = Project.objects.create(name="Zweites Hauptprojekt")
        for project in (self.project, self.related):
            ProjectApplication.objects.create(project=project, application=self.app, is_primary=True)
        self.a = ProjectRelease.objects.create(application=self.app, version="1.0.0", title="Patch", order=1, release_kind="PATCH")
        self.b = ProjectRelease.objects.create(project=self.related, version="DRAFT-2", title="Später", order=2)
        self.foreign_release = ProjectRelease.objects.create(application=self.other_app, version="1.1.0", title="Fremd", order=2)
        self.x = Task.objects.create(application=self.app, title="Dringend")
        self.todo = Task.objects.create(project=self.related, release=self.a, title="Offen")

    def _url(self, context, release=None):
        return f"/api/v1/projects/{context}/releases/{(release or self.a).id}/urgent"

    def _contexts(self):
        return (str(self.project.id), f"applications/{self.app.id}")

    def test_preview_in_both_contexts_accepts_application_tasks_and_rejects_foreign_targets(self):
        explicit = Task.objects.create(project=Project.objects.create(name="Explizites Ziel"), application=self.app, title="Explizit")
        override = Task.objects.create(project=self.project, application=self.other_app, title="Anderes Ziel")
        foreign = Task.objects.create(project=explicit.project, title="Fremd")
        for context in self._contexts():
            url = self._url(context)
            for task in (self.x, self.todo, explicit):
                with self.subTest(context=context, task=task.title):
                    response = self.client.get(url, {"task_id": str(task.id)})
                    self.assertEqual(response.status_code, 200, response.content)
                    self.assertEqual([r["release_id"] for r in response.json()["shifted_releases"]], [str(self.b.id)])
            for task in (override, foreign):
                with self.subTest(context=context, task=task.title):
                    self.assertEqual(self.client.get(url, {"task_id": str(task.id)}).status_code, 400)
                    self.assertEqual(self.client.post(url, {"task_id": str(task.id), "action": "ADVANCE"}, content_type="application/json").status_code, 400)
        self.assertEqual(ProjectRelease.objects.count(), 3)
        self.x.refresh_from_db()
        self.assertIsNone(self.x.release_id)

    def test_advance_projectless_release_from_application_context(self):
        url = self._url(self._contexts()[1])
        response = self.client.post(url, {"task_id": str(self.x.id), "action": "ADVANCE"}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        new = ProjectRelease.objects.get(pk=response.json()["new_release_id"])
        for release in (self.a, self.b, self.foreign_release):
            release.refresh_from_db()
        self.assertEqual((new.application_id, new.project_id, new.release_kind, new.version), (self.app.id, None, "PATCH", "DRAFT-3"))
        self.assertEqual((new.order, self.a.order, self.b.order, self.foreign_release.order), (1, 2, 3, 2))
        self.assertEqual(list(new.tasks.all()), [self.x])
        self.assertIn("Dringend", new.release_notes_user)
        ensure_active_release(new)
        with self.assertRaises(HttpError):
            ensure_active_release(self.a)

    def test_cut_projectless_release_from_project_context(self):
        merged = Task.objects.create(application=self.app, release=self.a, title="Gemergt", forgejo_pr_merged=True, status="REVIEW")
        self.x.release = self.b
        self.x.save(update_fields=["release"])
        url = self._url(self._contexts()[0])
        response = self.client.post(url, {"task_id": str(self.x.id), "action": "CUT", "version": "1.1.0"}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        new = ProjectRelease.objects.get(pk=response.json()["new_release_id"])
        self.assertEqual((new.application_id, new.project_id, new.base_release_id, new.order), (self.app.id, None, self.a.id, 2))
        self.assertCountEqual(new.tasks.all(), [self.todo])
        self.assertCountEqual(self.a.tasks.all(), [merged, self.x])
        self.b.refresh_from_db()
        self.assertEqual(self.b.order, 3)
        self.assertNotIn("Dringend", self.b.release_notes_user)
        merged.refresh_from_db()
        self.assertEqual(merged.status, "REVIEW")

    def test_legacy_project_release_uses_application_scope_for_new_version_and_order(self):
        legacy = ProjectRelease.objects.create(project=self.project, version="0.9.0", title="Alt")
        url = self._url(self._contexts()[1], legacy)
        rejected = self.client.post(url, {"task_id": str(self.x.id), "action": "ADVANCE", "version": self.a.version}, content_type="application/json")
        self.assertEqual(rejected.status_code, 400, rejected.content)
        legacy.refresh_from_db()
        self.assertIsNone(legacy.order)
        response = self.client.post(url, {"task_id": str(self.x.id), "action": "ADVANCE"}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        new = ProjectRelease.objects.get(pk=response.json()["new_release_id"])
        legacy.refresh_from_db()
        self.assertEqual((new.project_id, new.application_id, new.order, legacy.order), (self.project.id, self.app.id, 3, 4))
