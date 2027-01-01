"""TW-336: Release-Position getrennt von Thread-Position und Planschritt."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.projects.schemas import ReleaseAssignTasksIn
from apps.projects.services_release import assign_release_tasks, delete_release
from apps.tasks.models import Task
from apps.tasks.plan_order import release_tasks


class ReleasePositionModelTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Release-Position")
        self.r1 = ProjectRelease.objects.create(project=self.project, title="R1", version="1.0.0")
        self.r2 = ProjectRelease.objects.create(project=self.project, title="R2", version="1.1.0")

    def test_field_is_optional_and_empty_without_release(self):
        task = Task.objects.create(title="Ohne Release", project=self.project)
        self.assertIsNone(task.release_position)

    def test_new_assignments_are_appended_to_release_end(self):
        a = Task.objects.create(title="A", project=self.project, release=self.r1)
        b = Task.objects.create(title="B", project=self.project, release=self.r1)
        c = Task.objects.create(title="C", project=self.project)
        c.release = self.r1
        c.save(update_fields=["release", "updated_at"])
        positions = [Task.objects.get(pk=t.pk).release_position for t in (a, b, c)]
        self.assertEqual(positions, [1, 2, 3])

    def test_position_is_independent_from_thread_position_and_plan_step(self):
        task = Task.objects.create(title="A", project=self.project, release=self.r1, position=7, plan_step=9)
        self.assertEqual(task.release_position, 1)
        task.position = 1
        task.plan_step = 2
        task.save()
        task.refresh_from_db()
        self.assertEqual(task.release_position, 1)
        self.assertEqual((task.position, task.plan_step), (1, 2))

    def test_explicit_position_is_kept(self):
        task = Task.objects.create(title="A", project=self.project, release=self.r1, release_position=5)
        self.assertEqual(task.release_position, 5)

    def test_removing_release_resets_position(self):
        task = Task.objects.create(title="A", project=self.project, release=self.r1)
        task.release = None
        task.save(update_fields=["release"])
        task.refresh_from_db()
        self.assertIsNone(task.release_position)

    def test_switching_release_appends_to_new_release(self):
        Task.objects.create(title="X", project=self.project, release=self.r2)
        a = Task.objects.create(title="A", project=self.project, release=self.r1)
        Task.objects.create(title="B", project=self.project, release=self.r1)
        a = Task.objects.get(pk=a.pk)
        a.release = self.r2
        a.save()
        a.refresh_from_db()
        self.assertEqual(a.release_position, 2)

    def test_refresh_does_not_trigger_reassignment(self):
        a = Task.objects.create(title="A", project=self.project, release=self.r1)
        Task.objects.create(title="B", project=self.project, release=self.r1)
        Task.objects.filter(pk=a.pk).update(release=self.r2, release_position=1)
        a.refresh_from_db()
        a.title = "A2"
        a.save()
        a.refresh_from_db()
        self.assertEqual((a.release_id, a.release_position), (self.r2.id, 1))

    def test_deleting_release_resets_position(self):
        task = Task.objects.create(title="A", project=self.project, release=self.r1)
        self.r1.delete()
        task.refresh_from_db()
        self.assertIsNone(task.release_id)
        self.assertIsNone(task.release_position)


class ReleaseAssignmentPathTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Release-Pfade")
        self.r1 = ProjectRelease.objects.create(project=self.project, title="R1", version="1.0.0")
        self.r2 = ProjectRelease.objects.create(project=self.project, title="R2", version="1.1.0")

    def test_bulk_assignment_appends_and_removal_resets(self):
        existing = Task.objects.create(title="Bestand", project=self.project, release=self.r1)
        a = Task.objects.create(title="A", project=self.project)
        b = Task.objects.create(title="B", project=self.project)
        assign_release_tasks(self.r1, ReleaseAssignTasksIn(task_ids=[a.id, b.id]))
        positions = {t.pk: t.release_position for t in Task.objects.filter(release=self.r1)}
        self.assertEqual(positions[existing.pk], 1)
        self.assertEqual(sorted([positions[a.pk], positions[b.pk]]), [2, 3])

        assign_release_tasks(self.r1, ReleaseAssignTasksIn(task_ids=[a.id], mode="replace"))
        existing.refresh_from_db()
        b.refresh_from_db()
        self.assertIsNone(existing.release_position)
        self.assertIsNone(b.release_position)

    def test_bulk_move_between_releases_appends_to_target(self):
        Task.objects.create(title="Ziel", project=self.project, release=self.r2)
        a = Task.objects.create(title="A", project=self.project, release=self.r1)
        assign_release_tasks(self.r2, ReleaseAssignTasksIn(task_ids=[a.id]))
        a.refresh_from_db()
        self.assertEqual((a.release_id, a.release_position), (self.r2.id, 2))

    def test_delete_release_resets_positions(self):
        a = Task.objects.create(title="A", project=self.project, release=self.r1)
        delete_release(self.r1)
        a.refresh_from_db()
        self.assertIsNone(a.release_position)

    def test_task_api_update_handles_release_position(self):
        Task.objects.create(title="Ziel", project=self.project, release=self.r2)
        task = Task.objects.create(title="A", project=self.project, release=self.r1)
        url = f"/api/v1/tasks/{task.id}"
        response = self.client.put(url, {"release_id": str(self.r2.id)}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["release_position"], 2)
        response = self.client.put(url, {"release_id": None}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        task.refresh_from_db()
        self.assertIsNone(task.release_position)


class ReleaseOrderTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Release-Sortierung")
        self.release = ProjectRelease.objects.create(project=self.project, title="R1", version="1.0.0")

    def _task(self, title, **kwargs):
        task = Task.objects.create(title=title, project=self.project, release=self.release)
        Task.objects.filter(pk=task.pk).update(**{"release_position": None, **kwargs})
        return Task.objects.get(pk=task.pk)

    def test_positioned_tasks_first_then_deterministic_fallback(self):
        now = timezone.now()
        t_early = ProjectThread.objects.create(project=self.project, title="Früh", position=1)
        t_late = ProjectThread.objects.create(project=self.project, title="Spät", position=2)
        positioned_b = self._task("Pos 2", release_position=2, plan_step=1)
        positioned_a = self._task("Pos 1", release_position=1, plan_step=50)
        step2 = self._task("Schritt 2", plan_step=2)
        step1 = self._task("Schritt 1", plan_step=1)
        late_thread = self._task("Thread spät", thread=t_late, created_at=now - timedelta(days=5))
        early_thread = self._task("Thread früh", thread=t_early, created_at=now)
        older = self._task("Älter", created_at=now - timedelta(days=2))
        newer = self._task("Neuer", created_at=now - timedelta(days=1))
        same_a = self._task("Gleich A", created_at=now - timedelta(days=1))

        ordered = release_tasks(self.release)
        tail = sorted([newer, same_a], key=lambda t: str(t.pk))
        self.assertEqual(
            [t.pk for t in ordered],
            [t.pk for t in [positioned_a, positioned_b, step1, step2, early_thread, late_thread, older, *tail]],
        )
