from contextlib import nullcontext
from unittest.mock import patch

from django.test import TestCase

from apps.ai_assistant.models import AgentExecutionRun
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task


WORKER_RESULT = {"success": True, "cli": "claude", "model": "claude", "output": "", "duration_ms": 1}


class AiReleaseGateTests(TestCase):
    def setUp(self):
        project = Project.objects.create(name="Release-Gate", repo_path="/fake/repo")
        self.releases = {
            status: ProjectRelease.objects.create(project=project, title=status, version=status, status=status)
            for status, _ in ProjectRelease.STATUS_CHOICES
        }
        self.task = Task.objects.create(title="Task", project=project, status="IN_PROGRESS", release=self.releases["PLANNED"])

    def _execute(self, **extra):
        body = {"cli": "claude", "prompt": "Umsetzen", "task_id": str(self.task.pk), **extra}
        return self.client.post("/api/v1/ai/worker/execute", body, content_type="application/json")

    def _sync(self):
        return self.client.post(f"/api/v1/ai/worker/worktree/{self.task.pk}/sync")

    @patch("apps.ai_assistant.router.run_in_background")
    @patch("apps.ai_assistant.router.WorkerService.execute_cli")
    def test_explicit_foreign_repository_is_rejected(self, execute, background):
        for async_mode in (False, True):
            response = self._execute(
                async_mode=async_mode, use_repo_context=True, use_isolated_worktree=False,
                cwd="/fake/foreign",
            )
            self.assertEqual(response.status_code, 403, response.content)
        execute.assert_not_called()
        background.assert_not_called()

    @patch("apps.ai_assistant.router.run_in_background")
    @patch("apps.ai_assistant.router.WorkerService.execute_cli", return_value=WORKER_RESULT)
    def test_status_and_release_matrix(self, execute, background):
        for task_status, _ in Task.STATUS_CHOICES:
            for release_status in (None, *self.releases):
                for async_mode in (False, True):
                    with self.subTest(task_status=task_status, release_status=release_status, async_mode=async_mode):
                        Task.objects.filter(pk=self.task.pk).update(status=task_status, release=self.releases.get(release_status))
                        execute.reset_mock()
                        background.reset_mock()
                        response = self._execute(async_mode=async_mode)
                        if task_status == "IN_PROGRESS" and release_status in ("PLANNED", "READY"):
                            self.assertEqual(response.status_code, 200, response.content)
                            (background if async_mode else execute).assert_called_once()
                            AgentExecutionRun.objects.filter(task=self.task).delete()
                        else:
                            self.assertEqual(response.status_code, 409, response.content)
                            if release_status in ("PLANNED", "READY"):
                                self.assertIn("In Bearbeitung", response.json()["detail"])
                            else:
                                self.assertEqual(response.json()["code"], "release_required")
                            execute.assert_not_called()
                            background.assert_not_called()
                            self.assertFalse(AgentExecutionRun.objects.filter(task=self.task).exists())

    @patch("apps.ai_assistant.router.run_in_background")
    def test_refinement_requires_explicit_permission_and_no_worktree(self, background):
        Task.objects.filter(pk=self.task.pk).update(status="REFINEMENT", release=None, required_skill="grill-me")
        for allow, worktree in ((False, False), (True, True), (True, False)):
            with self.subTest(allow=allow, worktree=worktree):
                response = self._execute(async_mode=True, allow_refinement_skill=allow, use_isolated_worktree=worktree)
                self.assertEqual(response.status_code, 200 if allow and not worktree else 409, response.content)
        background.assert_called_once()

    @patch("apps.ai_assistant.router.run_in_background")
    def test_refinement_cannot_bypass_gate_with_explicit_worktree_path(self, background):
        Task.objects.filter(pk=self.task.pk).update(status="REFINEMENT", release=None)
        response = self._execute(
            async_mode=True, agent_skill="grill-me", allow_refinement_skill=True, use_isolated_worktree=False,
            use_repo_context=True, cwd="/fake/.threadweaver-worktrees/repo-tw-1",
        )
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "release_required")
        background.assert_not_called()

    @patch("apps.ai_assistant.router.run_in_background")
    @patch("apps.ai_assistant.router.TaskWorktreeService.get_worktree_status")
    def test_sync_checks_status_and_release_before_worktree_access(self, worktree, background):
        Task.objects.filter(pk=self.task.pk).update(status="REVIEW")
        response = self._sync()
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn("In Bearbeitung", response.json()["detail"])
        Task.objects.filter(pk=self.task.pk).update(status="IN_PROGRESS", release=self.releases["DEPLOYED_PROD"])
        response = self._sync()
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "release_required")
        worktree.assert_not_called()
        background.assert_not_called()

    @patch("apps.ai_assistant.router.cli_queue_slot", side_effect=nullcontext)
    @patch("apps.ai_assistant.router.TaskWorktreeService.prepare_worktree")
    @patch("apps.ai_assistant.router.WorkerService.execute_cli", return_value=WORKER_RESULT)
    @patch("apps.ai_assistant.router.run_in_background")
    def test_queue_rechecks_status_and_release_before_writes(self, background, execute, prepare, _slot):
        for sync in (False, True):
            for changed in ("task_status", "release_status", "release_removed"):
                with self.subTest(sync=sync, changed=changed):
                    release = self.releases["PLANNED"]
                    ProjectRelease.objects.filter(pk=release.pk).update(status="PLANNED")
                    Task.objects.filter(pk=self.task.pk).update(status="IN_PROGRESS", release=release)
                    if sync:
                        with patch("apps.ai_assistant.router.TaskWorktreeService.get_worktree_status", return_value={"exists": True}):
                            response = self._sync()
                    else:
                        response = self._execute(async_mode=True, use_repo_context=True)
                    self.assertEqual(response.status_code, 200, response.content)
                    if changed == "task_status":
                        Task.objects.filter(pk=self.task.pk).update(status="REVIEW")
                    elif changed == "release_status":
                        ProjectRelease.objects.filter(pk=release.pk).update(status="DEPLOYED_PROD")
                    else:
                        Task.objects.filter(pk=self.task.pk).update(release=None)
                    worker, *args = background.call_args.args
                    worker(*args)
                    run = AgentExecutionRun.objects.get(pk=response.json()["run_id"])
                    self.assertEqual(run.status, "FAILED")
                    self.assertIsNone(run.started_at)
                    if changed == "task_status":
                        self.assertIn("In Bearbeitung", run.summary)
                    else:
                        self.assertEqual(run.steps[-1]["code"], "release_required")
                    execute.assert_not_called()
                    prepare.assert_not_called()

    @patch("apps.ai_assistant.router.cli_queue_slot", side_effect=nullcontext)
    @patch("apps.ai_assistant.router.TaskWorktreeService.prepare_worktree", return_value={})
    @patch("apps.ai_assistant.router.WorkerService.execute_cli", return_value=WORKER_RESULT)
    @patch("apps.ai_assistant.router.run_in_background")
    def test_queue_allows_refinement_and_overlap_analysis_without_release(self, background, execute, _prepare, _slot):
        Task.objects.filter(pk=self.task.pk).update(status="REFINEMENT", release=None)
        response = self._execute(
            async_mode=True, agent_skill="grill-me", allow_refinement_skill=True, use_isolated_worktree=False
        )
        self.assertEqual(response.status_code, 200, response.content)
        worker, *args = background.call_args.args
        worker(*args)
        self.assertEqual(AgentExecutionRun.objects.get(pk=response.json()["run_id"]).status, "SUCCESS")
        with patch("apps.ai_assistant.router.POST_PROCESSORS", {"touch_surface": lambda task, result: None}):
            response = self.client.post(f"/api/v1/tasks/{self.task.pk}/overlap/analyze")
            self.assertEqual(response.status_code, 200, response.content)
            worker, *args = background.call_args.args
            worker(*args)
        self.assertEqual(execute.call_count, 2)
