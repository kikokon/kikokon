import json
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}
SHARED = {"status": "DONE", "files": ["backend/apps/tasks/router.py"], "symbols": []}


@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class ParallelDecisionTests(TestCase):
    client_class = ApiReader

    """„Bewusst parallel“ gilt für beide beteiligten Tasks (TH-29, A20)."""

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.running = self._task("Läuft schon", "IN_PROGRESS")
        self.task = self._task("Will starten")
        res = self.client.post(
            f"/api/v1/tasks/{self.task.id}/overlap/decision",
            data=json.dumps({
                "action": "PARALLEL", "task_ids": [str(self.running.id)], "reason": "Verschiedene Funktionen der Datei",
            }),
            content_type="application/json",
        )
        assert res.status_code == 200, res.content

    def _task(self, title, status="TODO"):
        return Task.objects.create(
            title=title, project=self.project, status=status, release=self.release, touch_surface=dict(SHARED)
        )

    def _move(self, task):
        return self.client.put(
            f"/api/v1/tasks/{task.id}", data=json.dumps({"status": "IN_PROGRESS"}), content_type="application/json"
        )

    def _state(self, task):
        return self.client.get(f"/api/v1/tasks/{task.id}/overlap").json()

    def test_decision_counts_for_both_tasks(self, _wt):
        self.assertEqual(self._move(self.task).status_code, 200)

        # Der andere Task fällt zurück und startet neu: Er braucht keine eigene Entscheidung mehr.
        Task.objects.filter(id=self.running.id).update(status="TODO")
        state = self._state(self.running)
        self.assertEqual([o["task_id"] for o in state["overlaps"]], [str(self.task.id)])
        self.assertEqual(state["unresolved_task_ids"], [])
        self.assertTrue(state["can_start"])
        self.assertEqual(self._move(self.running).status_code, 200)

    def test_decision_does_not_cover_a_third_task(self, _wt):
        self.assertEqual(self._move(self.task).status_code, 200)
        third = self._task("Dritter")
        state = self._state(third)
        self.assertEqual(sorted(state["unresolved_task_ids"]), sorted([str(self.task.id), str(self.running.id)]))
        self.assertEqual(self._move(third).status_code, 409)
