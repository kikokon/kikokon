import json
import threading
import time
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import router as ai_router
from apps.ai_assistant.models import AgentExecutionRun
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task


class CliQueueTests(TestCase):
    def test_queue_slot_is_exclusive(self):
        import tempfile

        events = []

        def worker(name):
            with ai_router.cli_queue_slot():
                events.append(("start", name))
                time.sleep(0.2)
                events.append(("end", name))

        with tempfile.TemporaryDirectory() as tmp, override_settings(DATA_DIR=tmp):
            threads = [threading.Thread(target=worker, args=(n,)) for n in ("a", "b")]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        # Kein Überlappen: auf jedes start folgt das end desselben Laufs
        self.assertEqual(events[0][1], events[1][1])
        self.assertEqual([e[0] for e in events], ["start", "end", "start", "end"])

    def test_waiting_run_is_not_reconciled_as_stale(self):
        now = timezone.now()
        waiting = AgentExecutionRun.objects.create(title="wartet", status="PENDING", model_name="worker-agy-cli", skill_used="none", summary="")
        running = AgentExecutionRun.objects.create(title="läuft", status="PENDING", model_name="worker-agy-cli", skill_used="none", summary="", started_at=now - timedelta(minutes=30))
        AgentExecutionRun.objects.filter(id__in=[waiting.id, running.id]).update(created_at=now - timedelta(minutes=60))
        ai_router.reconcile_stale_pending_runs()
        waiting.refresh_from_db()
        running.refresh_from_db()
        # Der laufende ist seit 30 Min. gestartet -> verwaist; danach läuft nichts mehr,
        # also gilt auch der seit 60 Min. wartende als verwaist (Thread nach Neustart weg).
        self.assertEqual(running.status, "WARNING")
        self.assertEqual(waiting.status, "WARNING")

    def test_waiting_run_behind_active_run_stays_pending(self):
        now = timezone.now()
        AgentExecutionRun.objects.create(title="läuft", status="PENDING", model_name="m", skill_used="none", summary="", started_at=now - timedelta(minutes=5))
        waiting = AgentExecutionRun.objects.create(title="wartet", status="PENDING", model_name="m", skill_used="none", summary="")
        AgentExecutionRun.objects.filter(id=waiting.id).update(created_at=now - timedelta(minutes=60))
        ai_router.reconcile_stale_pending_runs()
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, "PENDING")

    def test_second_run_is_marked_as_queued(self):
        project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        t1 = Task.objects.create(title="Eins", project=project)
        t2 = Task.objects.create(title="Zwei", project=project)
        with patch("apps.ai_assistant.router.run_in_background"):
            r1 = ai_router.start_background_cli_run(task=t1, cli="agy", prompt="x", timeout_sec=10, auto_wake=False, use_repo_context=True, use_isolated_worktree=True, cwd=None, repo_override=None, actor="")
            r2 = ai_router.start_background_cli_run(task=t2, cli="agy", prompt="x", timeout_sec=10, auto_wake=False, use_repo_context=True, use_isolated_worktree=True, cwd=None, repo_override=None, actor="")
        self.assertEqual(r1.steps[0]["title"], "Worker gestartet")
        self.assertEqual(r2.steps[0]["title"], "In Warteschlange")


class SyncWithMainTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(title="Rollenprofile", project=self.project, status="IN_PROGRESS", release=release)

    def _sync(self):
        return self.client.post(f"/api/v1/ai/worker/worktree/{self.task.id}/sync", data="{}", content_type="application/json")

    @patch("apps.ai_assistant.router.run_in_background")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status")
    def test_sync_starts_queued_merge_run(self, status, bg):
        status.return_value = {"supported": True, "exists": True, "base_branch": "main"}
        r = self._sync()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "PENDING")
        bg.assert_called_once()
        prompt = bg.call_args.args[4]
        self.assertIn("git merge origin/main", prompt)
        self.assertIn("Nicht pushen", prompt)
        run = AgentExecutionRun.objects.get(id=r.json()["run_id"])
        self.assertTrue(run.title.startswith("Mit main abgleichen"))
        # Während der Lauf wartet, kein zweiter
        self.assertEqual(self._sync().status_code, 409)

    @patch("apps.ai_assistant.router.run_in_background")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status")
    def test_sync_prompt_is_project_neutral_without_verify_commands(self, status, bg):
        status.return_value = {"supported": True, "exists": True, "base_branch": "main"}
        self.assertEqual(self._sync().status_code, 200)
        prompt = bg.call_args.args[4]
        self.assertNotIn("manage.py", prompt)
        self.assertNotIn("npm run verify", prompt)
        self.assertNotIn("Django", prompt)
        self.assertIn("keine automatischen Prüfbefehle hinterlegt", prompt)

    @patch("apps.ai_assistant.router.run_in_background")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status")
    def test_sync_prompt_uses_verify_commands_of_the_project(self, status, bg):
        status.return_value = {"supported": True, "exists": True, "base_branch": "main"}
        project = self.task.project
        project.verify_commands = "pio test\n\n  npm test  "
        project.save()
        self.assertEqual(self._sync().status_code, 200)
        prompt = bg.call_args.args[4]
        self.assertIn("`pio test`", prompt)
        self.assertIn("`npm test`", prompt)
        self.assertNotIn("keine automatischen Prüfbefehle", prompt)

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status")
    def test_sync_without_worktree_is_400(self, status):
        status.return_value = {"supported": True, "exists": False}
        self.assertEqual(self._sync().status_code, 400)

    def test_sync_paused_task_is_423(self):
        Task.objects.filter(id=self.task.id).update(is_paused=True)
        self.assertEqual(self._sync().status_code, 423)
