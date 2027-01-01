from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant import router as ai_router
from apps.ai_assistant.freshness import (
    FRESHNESS_HEADER,
    add_freshness_check,
    extract_redesign_reason,
)
from apps.ai_assistant.models import AgentExecutionRun
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task


class FreshnessHelperTests(TestCase):
    def test_add_is_idempotent(self):
        once = add_freshness_check("Setze den Task um.")
        self.assertIn(FRESHNESS_HEADER, once)
        self.assertEqual(add_freshness_check(once), once)

    def test_extract_reason(self):
        self.assertIsNone(extract_redesign_reason("Alles umgesetzt, Tests grün."))
        self.assertIsNone(extract_redesign_reason("Ich habe NEEDS_REDESIGN: nicht gebraucht."))  # nicht am Zeilenanfang
        out = "Analyse …\n\nNEEDS_REDESIGN: Modell RoleProfile existiert bereits mit anderem Schema.\nEmpfehlung: Task neu schärfen."
        self.assertEqual(
            extract_redesign_reason(out),
            "Modell RoleProfile existiert bereits mit anderem Schema.\nEmpfehlung: Task neu schärfen.",
        )
        self.assertEqual(extract_redesign_reason("**NEEDS_REDESIGN:** Route /inbox gibt es nicht mehr."), "Route /inbox gibt es nicht mehr.")


class _FlowBase(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(title="Rollenprofile", project=self.project, status="IN_PROGRESS", release=release)

    def _execute(self, **extra):
        body = {"cli": "claude", "prompt": "Task: Rollenprofile", "async_mode": True, "task_id": str(self.task.id),
                "use_repo_context": True, "use_isolated_worktree": True, "agent_skill": "test-driven-development"}
        body.update(extra)
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            r = self.client.post("/api/v1/ai/worker/execute", data=body, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        return bg.call_args.args

    def _finish(self, output):
        args = self._execute()
        run_id = args[1]
        with patch("apps.ai_assistant.router.WorkerService.execute_cli",
                   return_value={"success": True, "output": output, "duration_ms": 10, "model": "worker-claude-cli"}), \
             patch("apps.ai_assistant.router.TaskWorktreeService.prepare_worktree", return_value={"supported": False}):
            ai_router._run_worker_async(*args[1:])
        return AgentExecutionRun.objects.get(id=run_id)


class FreshnessFlowTests(_FlowBase):
    client_class = ApiReader

    def test_implementation_prompt_contains_freshness_check(self):
        args = self._execute()
        self.assertIn(FRESHNESS_HEADER, args[4])

    def test_prompt_without_repo_context_has_no_check(self):
        args = self._execute(use_repo_context=False)
        self.assertNotIn(FRESHNESS_HEADER, args[4])

    def test_redesign_marker_sends_task_back_to_refinement(self):
        run = self._finish("Geprüft.\nNEEDS_REDESIGN: RoleProfile ist bereits mit anderem Schema in main.")
        self.task.refresh_from_db()
        self.assertEqual(run.status, "WARNING")
        self.assertTrue(run.summary.startswith("NEEDS_REDESIGN: RoleProfile"))
        self.assertEqual(run.steps[-1]["type"], "NEEDS_REDESIGN")
        self.assertEqual(self.task.status, "REFINEMENT")
        comment = Comment.objects.get(task=self.task, is_ai_agent=True)
        self.assertIn("?", comment.content)  # erscheint als KI-Rückfrage im Posteingang
        self.assertIn("RoleProfile ist bereits", comment.content)
        # Kein „KI-Code vorhanden“ / „KI-Nachbesserung“ für einen abgebrochenen Lauf
        detail = self.client.get(f"/api/v1/tasks/{self.task.id}").json()
        self.assertFalse(detail["has_ai_result"])

    def test_normal_run_stays_success(self):
        run = self._finish("Umgesetzt.\n\nAbweichungen von der Beschreibung:\n- Datei heißt jetzt roles.py")
        self.task.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS")
        self.assertEqual(self.task.status, "IN_PROGRESS")
        self.assertFalse(Comment.objects.filter(task=self.task).exists())


class AlreadyDoneTests(_FlowBase):
    client_class = ApiReader

    """Duplikat-Task: Die KI darf melden, dass es das schon gibt."""

    def test_marker_parsing(self):
        from apps.ai_assistant.freshness import extract_stop_outcome

        self.assertEqual(
            extract_stop_outcome("Geprüft.\nALREADY_DONE: Sortier-Reset steckt seit #111 in utils/tableSort.ts."),
            ("ALREADY_DONE", "Sortier-Reset steckt seit #111 in utils/tableSort.ts."),
        )
        # Der zuletzt genannte Marker zählt
        self.assertEqual(
            extract_stop_outcome("NEEDS_REDESIGN: erst unklar\nALREADY_DONE: doch schon vorhanden")[0],
            "ALREADY_DONE",
        )

    def test_already_done_moves_task_to_review_with_question(self):
        run = self._finish("Analyse …\n**ALREADY_DONE:** Rollenprofile gibt es bereits (TW-79, apps/system_settings).")
        self.task.refresh_from_db()
        self.assertEqual(run.status, "WARNING")
        self.assertTrue(run.summary.startswith("ALREADY_DONE: Rollenprofile gibt es bereits"))
        self.assertEqual(run.steps[-1]["type"], "ALREADY_DONE")
        self.assertEqual(self.task.status, "REVIEW")
        comment = Comment.objects.get(task=self.task, is_ai_agent=True)
        self.assertIn("Duplikat", comment.content)
        self.assertIn("?", comment.content)
        detail = self.client.get(f"/api/v1/tasks/{self.task.id}").json()
        self.assertFalse(detail["has_ai_result"])
