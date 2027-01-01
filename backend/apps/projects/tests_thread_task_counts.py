"""Task-Zähler am Thread, aus denen das Aufgabenboard „abgeschlossen“ ableitet."""
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from apps.projects.models import Project, ProjectThread
from apps.projects.router import _serialize_thread
from apps.tasks.models import Task


class ThreadTaskCountTests(TestCase):
    def test_closed_count_excludes_done_and_needs_no_query_when_prefetched(self):
        project = Project.objects.create(name="Test")
        thread = ProjectThread.objects.create(project=project, title="Faden")
        for status in ("TODO", "DONE", "CLOSED", "WONT_DO"):
            Task.objects.create(title=status, project=project, thread=thread, status=status)
        out = _serialize_thread(ProjectThread.objects.get(id=thread.id))
        self.assertEqual((out.task_count, out.completed_task_count, out.closed_task_count), (4, 2, 2))

        prefetched = ProjectThread.objects.prefetch_related("tasks", "blocked_by").get(id=thread.id)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(_serialize_thread(prefetched).closed_task_count, 2)
        self.assertFalse([q for q in queries if "tasks_task" in q["sql"]])
