"""Phase 5.1: Wechsel nach „In Bearbeitung“ startet die Analyse selbst und führt den Wechsel danach aus."""
import json
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant.models import AgentExecutionRun
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from apps.tasks.overlap import store_analysis_result

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}
QUOTA = {"success": False, "error": "RESOURCE_EXHAUSTED (code 429): Individual quota reached."}


def _result(*files):
    return {"success": True, "output": "```json\n" + json.dumps({"files": list(files), "symbols": []}) + "\n```"}


@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class AutoStartTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.running = Task.objects.create(
            title="Filter reparieren",
            project=self.project,
            status="IN_PROGRESS",
            touch_surface={"status": "DONE", "files": ["backend/apps/tasks/router.py"], "symbols": []},
        )
        self.task = Task.objects.create(title="Statuswechsel", project=self.project, status="TODO", release=self.release)

    def _move(self, **extra):
        return self.client.put(
            f"/api/v1/tasks/{self.task.id}",
            data=json.dumps({"status": "IN_PROGRESS", **extra}),
            content_type="application/json",
            headers={"X-KIKokon-User": "morgan"},
        )

    def _task(self):
        self.task.refresh_from_db()
        return self.task

    def _comments(self):
        return list(Comment.objects.filter(task=self.task).values_list("content", flat=True))

    def test_move_without_analysis_starts_it_and_remembers_the_move(self, _wt, bg):
        res = self._move(title="Neuer Titel")
        self.assertEqual(res.status_code, 202, res.content)
        data = res.json()
        self.assertEqual(data["status"], "TODO")
        self.assertTrue(data["start_pending"])
        self.assertEqual(data["title"], "Neuer Titel")  # die übrigen Änderungen sind gespeichert
        surface = self._task().touch_surface
        self.assertEqual(surface["status"], "RUNNING")
        self.assertEqual(surface["pending_start"]["from_status"], "TODO")
        self.assertEqual(surface["pending_start"]["requested_by"], "morgan")
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task, status="PENDING").count(), 1)
        self.assertEqual(bg.call_args[0][-2], "touch_surface")

    def test_clean_result_moves_the_task(self, _wt, bg):
        self._move()
        store_analysis_result(self.task, _result("frontend/src/App.tsx"))
        task = self._task()
        self.assertEqual(task.status, "IN_PROGRESS")
        self.assertNotIn("pending_start", task.touch_surface)
        self.assertTrue(any("In Bearbeitung" in c and "morgan" in c for c in self._comments()))
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertFalse(state["surface"]["pending_start"])

    def test_overlap_keeps_the_task_and_names_the_reason(self, _wt, bg):
        self._move()
        store_analysis_result(self.task, _result("backend/apps/tasks/router.py"))
        task = self._task()
        self.assertEqual(task.status, "TODO")
        self.assertNotIn("pending_start", task.touch_surface)
        self.assertIn("Überschneidung", task.touch_surface["start_note"])
        self.assertTrue(any("Start nicht ausgeführt" in c for c in self._comments()))
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertIn("Überschneidung", state["surface"]["start_note"])
        self.assertEqual(len(state["unresolved_task_ids"]), 1)
        # Jetzt steht die Entscheidung an: Ein neuer Versuch meldet sie wie bisher und startet nichts.
        self.assertEqual(self._move().status_code, 409)
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 1)

    def test_failed_analysis_drops_the_move(self, _wt, bg):
        self._move()
        store_analysis_result(self.task, {"success": False, "error": "Timeout"})
        task = self._task()
        self.assertEqual(task.status, "TODO")
        self.assertEqual(task.touch_surface["status"], "FAILED")
        self.assertNotIn("pending_start", task.touch_surface)
        self.assertIn("fehlgeschlagen", task.touch_surface["start_note"])

    def test_orphaned_analysis_drops_the_move(self, _wt, bg):
        self._move()
        AgentExecutionRun.objects.filter(task=self.task).update(status="FAILED", summary="Neustart")
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertEqual(state["surface"]["status"], "FAILED")
        self.assertFalse(state["surface"]["pending_start"])
        self.assertIn("verworfen", state["surface"]["start_note"])
        self.assertNotIn("pending_start", self._task().touch_surface)

    def test_manual_move_in_between_wins(self, _wt, bg):
        self._move()
        Task.objects.filter(id=self.task.id).update(status="BLOCKED")
        store_analysis_result(self.task, _result("frontend/src/App.tsx"))
        self.assertEqual(self._task().status, "BLOCKED")
        self.assertEqual(self._comments(), [])

    def test_paused_task_is_not_started(self, _wt, bg):
        self._move()
        Task.objects.filter(id=self.task.id).update(is_paused=True)
        store_analysis_result(self.task, _result("frontend/src/App.tsx"))
        self.assertEqual(self._task().status, "TODO")
        self.assertIn("pausiert", self._task().touch_surface["start_note"])

    def test_release_closed_in_between_keeps_the_task(self, _wt, bg):
        self._move()
        ProjectRelease.objects.filter(id=self.release.id).update(status="RELEASED")
        store_analysis_result(self.task, _result("frontend/src/App.tsx"))
        self.assertEqual(self._task().status, "TODO")
        self.assertIn("Release", self._task().touch_surface["start_note"])

    def test_move_without_release_is_refused_before_anything_starts(self, _wt, bg):
        Task.objects.filter(id=self.task.id).update(release=None)
        self.assertEqual(self._move().status_code, 409)
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 0)

    def test_planning_skill_is_replaced_on_the_automatic_start(self, _wt, bg):
        Task.objects.filter(id=self.task.id).update(required_skill="brainstorming-design")
        self._move()
        store_analysis_result(self.task, _result("frontend/src/App.tsx"))
        self.assertEqual(self._task().status, "IN_PROGRESS")
        self.assertEqual(self._task().required_skill, "test-driven-development")
        self.assertTrue(any("Skill umgestellt" in c for c in self._comments()))

    def test_second_move_while_running_starts_no_second_analysis(self, _wt, bg):
        self._move()
        self.assertEqual(self._move().status_code, 202)
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 1)

    def test_move_attaches_to_an_analysis_that_already_runs(self, _wt, bg):
        self.assertEqual(self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/analyze", content_type="application/json").status_code, 200)
        self.assertNotIn("pending_start", self._task().touch_surface)
        self.assertEqual(self._move().status_code, 202)
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 1)
        store_analysis_result(self.task, _result("frontend/src/App.tsx"))
        self.assertEqual(self._task().status, "IN_PROGRESS")

    def test_other_running_ai_run_keeps_the_old_answer(self, _wt, bg):
        AgentExecutionRun.objects.create(task=self.task, title="x", status="PENDING", model_name="m", skill_used="none")
        res = self._move()
        self.assertEqual(res.status_code, 409)
        self.assertIn("Überschneidungsprüfung", res.json()["detail"])

    def test_blocker_is_reported_and_no_analysis_starts(self, _wt, bg):
        from apps.tasks.models import TaskLink

        TaskLink.objects.create(source_task=self.running, target_task=self.task, link_type="BLOCKS")
        res = self._move()
        self.assertEqual(res.status_code, 409)
        self.assertIn("wartet auf", res.json()["detail"])
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 0)

    def test_setting_off_keeps_the_manual_flow(self, _wt, bg):
        s = SystemSettings.get_solo()
        s.overlap_auto_start_enabled = False
        s.save()
        res = self._move()
        self.assertEqual(res.status_code, 409)
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 0)
        self.assertFalse(self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()["auto_start"])

    def test_quota_fallback_keeps_the_remembered_move(self, _wt, bg):
        s = SystemSettings.get_solo()
        s.ai_worker_profiles = [
            {"id": "worker-claude", "name": "Claude", "kind": "CLI", "adapter": "claude", "enabled": True},
            {"id": "worker-codex", "name": "Codex", "kind": "CLI", "adapter": "codex", "enabled": True},
        ]
        s.save()
        self._move()
        store_analysis_result(self.task, QUOTA)
        surface = self._task().touch_surface
        self.assertEqual(surface["status"], "RUNNING")
        self.assertTrue(surface["retry_of"])
        self.assertEqual(surface["pending_start"]["requested_by"], "morgan")
        store_analysis_result(self.task, _result("frontend/src/App.tsx"))
        self.assertEqual(self._task().status, "IN_PROGRESS")

    def test_analyze_then_start_with_a_chosen_profile(self, _wt, bg):
        res = self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/analyze?then_start=true", content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()["surface"]["pending_start"])
        store_analysis_result(self.task, _result("frontend/src/App.tsx"))
        self.assertEqual(self._task().status, "IN_PROGRESS")

    def test_analyze_then_start_attaches_to_a_running_analysis(self, _wt, bg):
        self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/analyze", content_type="application/json")
        res = self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/analyze?then_start=true", content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()["surface"]["pending_start"])
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 1)

    def test_analyze_then_start_needs_a_release(self, _wt, bg):
        Task.objects.filter(id=self.task.id).update(release=None)
        res = self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/analyze?then_start=true", content_type="application/json")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 0)

    def test_task_list_shows_the_pending_start(self, _wt, bg):
        self._move()
        rows = self.client.get(f"/api/v1/tasks?project_id={self.project.id}").json()
        rows = rows["items"] if isinstance(rows, dict) else rows
        mine = next(r for r in rows if r["id"] == str(self.task.id))
        self.assertTrue(mine["start_pending"])
