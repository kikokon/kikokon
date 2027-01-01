"""TW-339: Task-Abhängigkeiten (TaskLink „blockiert“, blockierende Threads) beim Start durchsetzen."""
import json

from django.test import TestCase

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.system_settings.models import SystemSettings
from apps.tasks.auto_start import finish_pending_start
from apps.tasks.models import Task, TaskLink
from apps.tasks.plan_order import dependency_block_reason


class StartDependencyTests(TestCase):
    def setUp(self):
        cfg = SystemSettings.get_solo()
        cfg.overlap_check_enabled = False
        cfg.save()
        self.project = Project.objects.create(name="Abhängigkeiten", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="R", version="1.0.0")
        self.thread = ProjectThread.objects.create(project=self.project, title="Nachfolger-Thread")
        self.pred = Task.objects.create(title="Vorgänger", project=self.project, status="TODO", release=self.release)
        self.task = Task.objects.create(
            title="Nachfolger", project=self.project, thread=self.thread, status="TODO", release=self.release
        )

    def _move(self):
        return self.client.put(
            f"/api/v1/tasks/{self.task.id}", data=json.dumps({"status": "IN_PROGRESS"}), content_type="application/json"
        )

    def _block(self):
        TaskLink.objects.create(source_task=self.pred, target_task=self.task, link_type="BLOCKS")

    def _label(self, task):
        task.refresh_from_db()
        return task.task_key or task.title

    def test_open_task_dependency_blocks_manual_start_without_overlap_check(self):
        self._block()
        response = self._move()
        self.assertEqual(response.status_code, 409)
        self.assertIn(self._label(self.pred), response.json()["detail"])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "TODO")

    def test_open_thread_dependency_blocks_manual_start(self):
        blocker = ProjectThread.objects.create(project=self.project, title="Basis-Thread")
        self.pred.thread = blocker
        self.pred.save()
        self.thread.blocked_by.add(blocker)
        response = self._move()
        self.assertEqual(response.status_code, 409)
        self.assertIn(blocker.thread_key or blocker.title, response.json()["detail"])
        self.assertIn("Thread", response.json()["detail"])

    def test_merged_predecessor_in_review_settles_dependency(self):
        self._block()
        self.pred.status = "REVIEW"
        self.pred.forgejo_pr_merged = True
        self.pred.save()
        self.assertEqual(self._move().status_code, 200)
        self.pred.refresh_from_db()
        self.assertEqual(self.pred.status, "REVIEW")

    def test_stored_order_alone_creates_no_dependency(self):
        """Release-Position und Planschritt sind nur Empfehlung: ohne Verknüpfung kein Startstopp."""
        Task.objects.filter(pk=self.pred.pk).update(release_position=1, plan_step=1)
        Task.objects.filter(pk=self.task.pk).update(release_position=2, plan_step=2)
        self.task.refresh_from_db()
        self.assertIsNone(dependency_block_reason(self.task))
        self.assertEqual(self._move().status_code, 200)

    def test_deferred_start_stays_when_dependency_open(self):
        self._block()
        started = finish_pending_start(
            self.task, {"status": "IN_PROGRESS", "from_status": "TODO", "requested_by": "po"}, analysis_ok=True
        )
        self.assertFalse(started)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "TODO")
        self.assertIn(self._label(self.pred), self.task.touch_surface["start_note"])

    def test_automation_halts_on_thread_dependency_without_overlap_check(self):
        blocker = ProjectThread.objects.create(project=self.project, title="Basis-Thread")
        self.pred.thread = blocker
        self.pred.save()
        self.thread.blocked_by.add(blocker)
        run = AutomationRun.objects.create(task=self.task, step="OVERLAP")
        automation._step_overlap(run, self.task)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BLOCKED"))
        self.assertIn(blocker.thread_key or blocker.title, run.halt_reason)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "TODO")
