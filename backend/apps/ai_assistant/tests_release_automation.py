"""TW-343: Sequenzieller Release-Automatiklauf – Release-Reihenfolge, Task-Pipeline, Halt mit Grund, Wiederaufnahme."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant import automation, release_automation
from apps.ai_assistant.models import (
    AgentExecutionRun,
    AgentQuestion,
    AutomationRun,
    ConceptAutomationRun,
    ReleaseAutomationRun,
)
from apps.cicd.services_forgejo import mark_pr_merged
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task, TaskLink

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}


@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class ReleaseAutomationTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="3.0")
        # Gespeicherte Release-Reihenfolge: Erster, Zweiter, Dritter
        self.first = self._task("Erster", 1)
        self.second = self._task("Zweiter", 2)
        self.third = self._task("Dritter", 3)
        # Das Zielbranch-Gate nach dem Merge (TW-344) prüft tests_release_build_gate; hier gilt es als grün
        gate = patch.object(release_automation, "_gate_step", return_value=None)
        gate.start()
        self.addCleanup(gate.stop)

    def _task(self, title, position, **extra):
        values = {"status": "TODO", "release": self.release, "release_position": position, **extra}
        return Task.objects.create(title=title, project=self.project, **values)

    def _start(self, **kwargs):
        return release_automation.start_run(self.release, actor="morgan", **kwargs)

    def _advance(self, run):
        outcome = release_automation.advance(run.id)
        run.refresh_from_db()
        return outcome, run

    def _child(self, task):
        return AutomationRun.objects.get(task=task)

    def _child_halts(self, task, code, reason, actions=("resume",), step="MERGE"):
        AutomationRun.objects.filter(task=task).update(
            state="HALTED", step=step, halt_code=code, halt_reason=reason, halt_actions=[*actions, "cancel"],
        )

    # -- Reihenfolge -------------------------------------------------------------------------

    def test_processes_tasks_in_stored_order_and_continues_only_after_the_merge(self, _wt, _cli, bg):
        run = self._start(profile_id="worker-claude", only_profile=True)
        self.assertEqual(bg.call_count, 1)
        with self.assertRaises(automation.AutomationError):
            self._start()  # höchstens ein offener Lauf je Release

        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.current_task_id), (automation.WAIT, self.first.id))
        child = self._child(self.first)
        self.assertEqual((child.profile_id, child.only_profile, child.triggered_by), ("worker-claude", True, "morgan"))
        self.assertEqual(run.current_run_id, child.id)
        self.assertFalse(AutomationRun.objects.exclude(task=self.first).exists())
        self.assertEqual(run.progress["total"], 3)
        self.assertEqual(run.progress["done"], 0)

        self._child_halts(self.first, "MERGE_READY", "PR #12 ist freigegeben.", ("merge", "resume"))
        Task.objects.filter(id=self.first.id).update(status="APPROVED", forgejo_pr_number=12)
        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "MERGE"))
        self.assertIn(self.first.task_key, run.halt_reason)
        self.assertIn("PR #12", run.halt_reason)
        self.assertEqual(release_automation.wake_waiting_runs(), 0)  # ohne Merge geht es nicht weiter
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())

        bg.reset_mock()
        self.assertTrue(mark_pr_merged(Task.objects.get(id=self.first.id)))
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")
        self.assertEqual(bg.call_count, 1)

        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.current_task_id), (automation.WAIT, self.second.id))
        self.assertEqual(run.progress["done"], 1)

    def test_dependencies_move_a_blocker_in_front_of_the_stored_position(self, _wt, _cli, _bg):
        TaskLink.objects.create(source_task=self.third, target_task=self.first, link_type="BLOCKS")
        run = self._start()
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.third.id)
        self.assertFalse(AutomationRun.objects.filter(task=self.first).exists())

    def test_waiting_on_an_open_task_outside_the_release_halts_with_reason(self, _wt, _cli, _bg):
        outside = Task.objects.create(title="Fremd", project=self.project, status="IN_PROGRESS")
        TaskLink.objects.create(source_task=outside, target_task=self.first, link_type="BLOCKS")
        run = self._start()
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "WAITING"))
        self.assertIn(outside.task_key, run.halt_reason)
        self.assertFalse(AutomationRun.objects.exists())
        release_automation.apply_action(run, "skip_task", actor="morgan")
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)
        self.assertEqual(run.context["skipped"], [str(self.first.id)])

    def test_target_task_halts_the_run(self, _wt, _cli, _bg):
        run = self._start(target_task=self.first)
        self._advance(run)
        Task.objects.filter(id=self.first.id).update(status="REVIEW", forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=self.first).update(state="DONE")
        outcome, run = self._advance(run)
        # TW-346: Laufgrenze erreicht, weitere Tasks offen → Halt (Fortsetzen mit neuer Grenze möglich)
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "TARGET_REACHED"))
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())

    # -- Tatsächlicher Zustand ---------------------------------------------------------------

    def test_existing_task_run_is_adopted(self, _wt, _cli, _bg):
        existing = automation.start_run(self.first, actor="morgan")
        run = self._start()
        _, run = self._advance(run)
        self.assertEqual(run.current_run_id, existing.id)
        self.assertEqual(AutomationRun.objects.filter(task=self.first).count(), 1)

    def test_running_cli_execution_is_awaited_without_starting_a_second(self, _wt, _cli, _bg):
        Task.objects.filter(id=self.first.id).update(status="IN_PROGRESS")
        AgentExecutionRun.objects.create(task=self.first, status="PENDING", title="manuell")
        run = self._start()
        outcome, run = self._advance(run)
        self.assertEqual(outcome, automation.WAIT)
        self.assertEqual(run.current_task_id, self.first.id)
        self.assertFalse(AutomationRun.objects.exists())
        self.assertEqual(AgentExecutionRun.objects.count(), 1)

    def test_open_pr_halts_and_merged_pr_is_taken_over(self, _wt, _cli, _bg):
        Task.objects.filter(id=self.first.id).update(status="REVIEW", forgejo_pr_number=7)
        run = self._start()
        open_pr = {"number": 7, "state": "open", "merged": False, "url": "http://forgejo/pr/7"}
        with patch("apps.tasks.services_forgejo.get_pr", return_value=open_pr):
            _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "PR_OPEN"))
        self.assertIn("PR #7", run.halt_reason)
        self.assertFalse(AutomationRun.objects.exists())  # kein zweiter PR, kein neuer Lauf

        release_automation.apply_action(run, "resume", actor="morgan")
        merged_pr = {**open_pr, "state": "closed", "merged": True}
        with patch("apps.tasks.services_forgejo.get_pr", return_value=merged_pr):
            _, run = self._advance(run)
        self.assertTrue(Task.objects.get(id=self.first.id).forgejo_pr_merged)
        self.assertEqual(run.current_task_id, self.second.id)
        self.assertFalse(AutomationRun.objects.filter(task=self.first).exists())

    def test_finished_task_run_with_open_task_is_not_restarted(self, _wt, _cli, _bg):
        run = self._start()
        self._advance(run)
        AutomationRun.objects.filter(task=self.first).update(state="DONE")
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TASK_UNSETTLED"))
        self.assertEqual(AutomationRun.objects.filter(task=self.first).count(), 1)

    # -- Halt mit sichtbarem Grund -----------------------------------------------------------

    def test_child_halts_are_shown_with_their_reason(self, _wt, _cli, _bg):
        cases = [
            ("CONFLICT", "PR #3 hat einen Konflikt mit dem Zielbranch.", "CONFLICT"),
            ("QUOTA", "Kontingent erschöpft.", "QUOTA"),
            ("PAUSED", "Task oder Projekt ist pausiert (Not-Aus).", "PAUSED"),
            ("RUN_FAILED", "Die Umsetzung ist fehlgeschlagen.", "TASK"),
        ]
        for child_code, reason, expected in cases:
            with self.subTest(child_code):
                ReleaseAutomationRun.objects.all().delete()
                AutomationRun.objects.all().delete()
                run = self._start()
                self._advance(run)
                self._child_halts(self.first, child_code, reason, step="EVALUATE")
                _, run = self._advance(run)
                self.assertEqual((run.state, run.halt_code), ("HALTED", expected))
                self.assertIn(reason, run.halt_reason)
                self.assertIn(self.first.task_key, run.halt_reason)

    def test_emergency_stop_halts_before_the_next_task(self, _wt, _cli, _bg):
        run = self._start()
        Project.objects.filter(id=self.project.id).update(is_paused=True)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "PAUSED"))
        self.assertIn("Not-Aus", run.halt_reason)
        self.assertFalse(AutomationRun.objects.exists())

    def test_pause_request_halts_between_two_tasks(self, _wt, _cli, _bg):
        run = self._start()
        self._advance(run)
        release_automation.request_pause(run, actor="morgan")
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")  # der laufende Task wird nicht unterbrochen
        Task.objects.filter(id=self.first.id).update(status="REVIEW", forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=self.first).update(state="DONE")
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "PAUSE_REQUESTED"))
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())
        release_automation.apply_action(run, "resume", actor="morgan")
        run.refresh_from_db()
        self.assertFalse(run.pause_requested)
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)

    def test_question_halts_shows_in_inbox_and_answer_wakes_the_release_run(self, _wt, _cli, bg):
        run = self._start()
        self._advance(run)
        Task.objects.filter(id=self.first.id).update(status="IN_PROGRESS")
        asking = AgentExecutionRun.objects.create(task=self.first, status="WARNING", title="fragt")
        AgentQuestion.objects.create(task=self.first, execution_run=asking, question="Soll alt_status bleiben?")
        AutomationRun.objects.filter(task=self.first).update(step="EVALUATE", execution_run=asking)
        automation.advance(self._child(self.first).id)
        self.assertEqual(self._child(self.first).halt_code, "QUESTION")

        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "QUESTION"))
        self.assertIn("Soll alt_status bleiben?", run.halt_reason)
        inbox = self.client.get("/api/v1/collaboration/inbox").json()
        self.assertTrue(any(i.get("kind") == "AI_QUESTION" for i in inbox["items"]))

        followup = AgentExecutionRun.objects.create(task=self.first, status="PENDING", title="Fortsetzung")
        self.assertTrue(automation.continue_after_answer(Task.objects.get(id=self.first.id), followup, "morgan"))
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")
        outcome, run = self._advance(run)
        self.assertEqual(outcome, automation.WAIT)
        self.assertEqual(AutomationRun.objects.filter(task=self.first).count(), 1)

    # -- Neustart und Statusabfragen ---------------------------------------------------------

    def test_restart_resumes_once_without_a_second_cli_run(self, _wt, _cli, bg):
        run = self._start()
        self._advance(run)
        executions = AgentExecutionRun.objects.count()
        bg.reset_mock()
        ReleaseAutomationRun.objects.filter(id=run.id).update(heartbeat_at=timezone.now() - timedelta(minutes=5))
        AutomationRun.objects.update(heartbeat_at=timezone.now())
        self.assertEqual(automation.resume_orphaned_automation_runs(), 1)
        self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
        self.assertEqual(bg.call_count, 1)
        _, run = self._advance(run)
        self.assertEqual(AutomationRun.objects.filter(task=self.first).count(), 1)
        self.assertEqual(AgentExecutionRun.objects.count(), executions)

    def test_restart_between_start_and_commit_adopts_the_task_run(self, _wt, _cli, _bg):
        run = self._start()
        self._advance(run)
        # Neustart, bevor der Verweis auf den Task-Lauf gespeichert war
        ReleaseAutomationRun.objects.filter(id=run.id).update(current_run=None, current_task=None)
        _, run = self._advance(run)
        self.assertEqual(run.current_run_id, self._child(self.first).id)
        self.assertEqual(AutomationRun.objects.count(), 1)

    def test_status_query_starts_nothing(self, _wt, _cli, bg):
        run = self._start()
        bg.reset_mock()
        data = release_automation.status(self.release)
        self.assertEqual(data["run"]["state"], "ACTIVE")
        self.assertEqual([t["task_id"] for t in data["tasks"]], [str(self.first.id), str(self.second.id), str(self.third.id)])
        self.assertFalse(AutomationRun.objects.exists())
        self.assertFalse(AgentExecutionRun.objects.exists())
        self.assertEqual(bg.call_count, 0)
        run.refresh_from_db()
        self.assertIsNone(run.current_task_id)

    def test_concept_run_on_the_same_task_halts_the_release_run(self, _wt, _cli, _bg):
        concept = ProjectThread.objects.create(project=self.project, title="K", thread_kind="CONCEPT")
        ConceptAutomationRun.objects.create(thread=concept, current_task=self.first)
        run = self._start(confirm_parallel=True)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TASK_CONFLICT"))
        self.assertIn("Konzepts", run.halt_reason)
        self.assertFalse(AutomationRun.objects.exists())
