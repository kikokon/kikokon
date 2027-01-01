"""Phase 5.4: Nachbesserung auf dem bestehenden Worktree ohne neue Startkette."""
import json
from unittest.mock import patch

from django.test import TestCase

from apps.ai_assistant.models import AgentExecutionRun
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink
from apps.tasks.overlap import overlap_state, start_block_reason
from apps.tasks.rework import recheck_after_run

ROUTER = "backend/apps/tasks/router.py"
MODELS = "backend/apps/tasks/models.py"
SCHEMAS = "backend/apps/tasks/schemas.py"
STATUS = "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status"


def _worktrees(by_task):
    """Worktree-Status je Task-ID; nicht genannte Tasks haben keinen Worktree."""

    def status(self, task, repo_path_override=None):
        files = by_task.get(str(task.id))
        if files is None:
            return {"supported": True, "exists": False, "changed_files": []}
        return {"supported": True, "exists": True, "has_changes": bool(files), "changed_files": list(files)}

    return status


class ReworkTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        # Der Task war schon in Arbeit und liegt zur Prüfung vor
        self.task = Task.objects.create(
            title="Statuswechsel",
            project=self.project,
            status="REVIEW",
            release=self.release,
            touch_surface={"status": "DONE", "files": [ROUTER], "symbols": []},
        )
        # Inzwischen arbeitet ein anderer Task an derselben Datei – ohne Entscheidung
        self.other = Task.objects.create(
            title="Filter reparieren",
            project=self.project,
            status="IN_PROGRESS",
            touch_surface={"status": "DONE", "files": [ROUTER, SCHEMAS], "symbols": []},
        )
        self.files = {str(self.task.id): [ROUTER]}
        patcher = patch(STATUS, _worktrees(self.files))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _move(self, status="IN_PROGRESS"):
        return self.client.put(
            f"/api/v1/tasks/{self.task.id}",
            data=json.dumps({"status": status}),
            content_type="application/json",
            headers={"X-KIKokon-User": "morgan"},
        )

    def _task(self):
        self.task.refresh_from_db()
        return self.task

    # --- Start der Nachbesserung -------------------------------------------------

    def test_rework_starts_without_new_decision(self):
        state = overlap_state(self.task)
        self.assertEqual(state["unresolved_task_ids"], [str(self.other.id)])
        self.assertTrue(state["rework"]["eligible"])
        self.assertTrue(state["can_start"])
        self.assertIsNone(start_block_reason(self.task))

        res = self._move()
        self.assertEqual(res.status_code, 200, res.content)
        task = self._task()
        self.assertEqual(task.status, "IN_PROGRESS")
        rework = task.touch_surface["rework"]
        self.assertEqual(rework["baseline_files"], [ROUTER])
        self.assertEqual(rework["by"], "morgan")
        self.assertEqual(rework["from_status"], "REVIEW")
        self.assertFalse(AgentExecutionRun.objects.filter(task=task).exists())  # keine neue Analyse

    def test_baseline_contains_files_changed_beyond_the_estimate(self):
        self.files[str(self.task.id)] = [ROUTER, MODELS]
        self._move()
        self.assertEqual(self._task().touch_surface["rework"]["baseline_files"], [ROUTER, MODELS])

    def test_approved_task_with_pull_request_is_rework_even_if_worker_is_down(self):
        Task.objects.filter(id=self.task.id).update(status="APPROVED", forgejo_pr_number=12)
        with patch(STATUS, side_effect=RuntimeError("Worker schläft")):
            res = self._move()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self._task().touch_surface["rework"]["baseline_files"], [ROUTER])

    def test_first_start_still_needs_the_decision(self):
        Task.objects.filter(id=self.task.id).update(status="TODO")
        self.task.refresh_from_db()
        self.assertFalse(overlap_state(self.task)["rework"]["eligible"])
        res = self._move()
        self.assertEqual(res.status_code, 409, res.content)
        self.assertNotIn("rework", self._task().touch_surface)

    def test_review_without_any_work_is_not_rework(self):
        self.files.clear()  # kein Worktree, kein PR, kein Lauf mit Änderungen
        self.assertFalse(overlap_state(self.task)["rework"]["eligible"])
        self.assertEqual(self._move().status_code, 409)

    def test_review_without_analysis_is_not_rework(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"overlap_auto_start_enabled": False})
        Task.objects.filter(id=self.task.id).update(touch_surface={})
        self.assertEqual(self._move().status_code, 409)

    def test_blocker_still_stops_rework(self):
        TaskLink.objects.create(source_task=self.other, target_task=self.task, link_type="BLOCKS")
        self.task.refresh_from_db()
        state = overlap_state(self.task)
        self.assertTrue(state["rework"]["eligible"])
        self.assertFalse(state["can_start"])
        res = self._move()
        self.assertEqual(res.status_code, 409, res.content)
        self.assertIn("wartet auf", res.json()["detail"])

    def test_setting_switches_the_rule_off(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"overlap_rework_skip_enabled": False})
        self.assertFalse(overlap_state(self.task)["rework"]["eligible"])
        self.assertEqual(self._move().status_code, 409)

    def test_check_task_is_never_rework(self):
        Task.objects.filter(id=self.task.id).update(task_kind="PRUEFUNG")
        self.task.refresh_from_db()
        self.assertFalse(overlap_state(self.task)["rework"]["eligible"])

    # --- Nachprüfung nach dem Lauf ----------------------------------------------

    def test_unchanged_surface_needs_no_recheck(self):
        self._move()
        info = recheck_after_run(self._task())
        self.assertEqual(info["added_files"], [])
        self.assertEqual(info["note"], "")
        self.assertTrue(info["checked_at"])
        self.assertFalse(Comment.objects.filter(task=self.task).exists())
        self.assertEqual(self._task().touch_surface["files"], [ROUTER])

    def test_grown_surface_is_rechecked_and_reported(self):
        self._move()
        self.files[str(self.task.id)] = [ROUTER, SCHEMAS, MODELS]
        info = recheck_after_run(self._task())
        self.assertEqual(info["added_files"], [MODELS, SCHEMAS])
        self.assertIn("Überschneidung", info["note"])
        self.assertEqual(info["overlap_task_ids"], [str(self.other.id)])
        task = self._task()
        self.assertEqual(task.touch_surface["files"], [ROUTER, MODELS, SCHEMAS])
        comment = Comment.objects.get(task=self.task)
        self.assertIn("Nachprüfung nach der Nachbesserung", comment.content)
        self.assertIn(SCHEMAS, comment.content)
        state = overlap_state(task)
        self.assertEqual(state["rework"]["note"], info["note"])
        self.assertTrue(state["rework"]["active"])
        self.assertEqual(state["unresolved_task_ids"], [str(self.other.id)])

    def test_second_run_does_not_report_the_same_growth_again(self):
        self._move()
        self.files[str(self.task.id)] = [ROUTER, SCHEMAS]
        recheck_after_run(self._task())
        info = recheck_after_run(self._task())
        self.assertEqual(info["added_files"], [])
        self.assertEqual(Comment.objects.filter(task=self.task).count(), 1)

    def test_growth_without_overlap_only_extends_the_surface(self):
        self._move()
        self.files[str(self.task.id)] = [ROUTER, MODELS]
        info = recheck_after_run(self._task())
        self.assertEqual(info["added_files"], [MODELS])
        self.assertEqual(info["note"], "")
        self.assertFalse(Comment.objects.filter(task=self.task).exists())
        self.assertEqual(self._task().touch_surface["files"], [ROUTER, MODELS])

    def test_growth_in_already_decided_pair_is_not_reported(self):
        Task.objects.filter(id=self.other.id).update(
            overlap_decision={"history": [{"action": "PARALLEL", "task_ids": [str(self.task.id)]}]}
        )
        self._move()
        self.files[str(self.task.id)] = [ROUTER, SCHEMAS]
        info = recheck_after_run(self._task())
        self.assertEqual(info["note"], "")
        self.assertFalse(Comment.objects.filter(task=self.task).exists())

    def test_new_doc_file_is_only_a_hint(self):
        Task.objects.filter(id=self.other.id).update(
            touch_surface={"status": "DONE", "files": ["README.md"], "symbols": []}
        )
        self._move()
        self.files[str(self.task.id)] = [ROUTER, "README.md"]
        info = recheck_after_run(self._task())
        self.assertEqual(info["added_files"], ["README.md"])
        self.assertEqual(info["note"], "")

    def test_no_recheck_without_rework_or_without_worker(self):
        self.assertIsNone(recheck_after_run(self.task))  # normaler Lauf: nichts zu tun
        self._move()
        with patch(STATUS, side_effect=RuntimeError("Worker schläft")):
            self.assertIsNone(recheck_after_run(self._task()))
        self.assertNotIn("checked_at", self._task().touch_surface["rework"])

    def test_finished_write_run_triggers_the_recheck(self):
        from apps.ai_assistant import router as ai_router

        self._move()
        self.files[str(self.task.id)] = [ROUTER, SCHEMAS]
        run = AgentExecutionRun.objects.create(
            title="Lauf", status="PENDING", model_name="worker-claude-cli", skill_used="none", summary="", task=self.task
        )
        ctx = {"task_id": str(self.task.id), "cli": "claude", "timeout_sec": 900, "post_process": None,
               "actor": "morgan", "repo_override": "/home/runner/tw", "implementation": False, "write_run": True}
        ai_router._finish_worker_run(run.id, {"success": True, "cli_outcome": "OK", "output": "fertig"}, ctx)
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS")
        self.assertTrue(any(s["title"] == "Überschneidung nach der Nachbesserung" for s in run.steps))
        self.assertEqual(self._task().touch_surface["rework"]["added_files"], [SCHEMAS])
