"""TW-115: KI-Umsetzung erst ab Status IN_PROGRESS startbar (Grundlage für das Release-Gate)."""

import json
from unittest.mock import patch

from django.test import TestCase

from apps.ai_assistant.models import AgentExecutionRun
from apps.projects.models import ProjectRelease
from apps.tasks.models import Task


class AiImplementStatusGateTests(TestCase):
    def setUp(self):
        self.release = ProjectRelease.objects.create(title="Release", version="1")

    def _start(self, task, **extra):
        body = {
            "cli": "claude",
            "prompt": "Setze den Task um",
            "task_id": str(task.id),
            "agent_skill": "test-driven-development",
            "async_mode": True,
            **extra,
        }
        return self.client.post("/api/v1/ai/worker/execute", data=json.dumps(body), content_type="application/json")

    def test_rejects_start_in_todo_and_refinement(self):
        for status in ("TODO", "REFINEMENT"):
            with self.subTest(status=status):
                task = Task.objects.create(title=f"Task {status}", status=status, release=self.release)
                with patch("apps.ai_assistant.router.run_in_background") as bg:
                    r = self._start(task)
                self.assertEqual(r.status_code, 409, r.content)
                self.assertIn("In Bearbeitung", r.json()["detail"])
                bg.assert_not_called()
                self.assertFalse(AgentExecutionRun.objects.filter(task=task).exists())

    def test_rejected_start_does_not_persist_skill(self):
        task = Task.objects.create(title="Schärfung", status="REFINEMENT", required_skill="grill-me", release=self.release)
        r = self._start(task)
        self.assertEqual(r.status_code, 409)
        task.refresh_from_db()
        self.assertEqual(task.required_skill, "grill-me")

    def test_allows_start_in_progress(self):
        task = Task.objects.create(title="In Arbeit", status="IN_PROGRESS", release=self.release)
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            r = self._start(task)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["success"])
        bg.assert_called_once()

    def test_readonly_refinement_run_stays_allowed_in_refinement(self):
        """Nachschärfung (grill-me, ohne Worktree) gehört zur Schärfung und bleibt erlaubt."""
        task = Task.objects.create(title="Neu schärfen", status="REFINEMENT")
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            r = self._start(task, agent_skill="grill-me", allow_refinement_skill=True, use_isolated_worktree=False)
        self.assertEqual(r.status_code, 200, r.content)
        bg.assert_called_once()

    def test_refinement_skill_with_worktree_is_still_blocked_in_todo(self):
        task = Task.objects.create(title="Bereit", status="TODO", release=self.release)
        r = self._start(task, agent_skill="grill-me", allow_refinement_skill=True, use_isolated_worktree=True)
        self.assertEqual(r.status_code, 409)
