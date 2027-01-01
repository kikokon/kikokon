"""Reihenfolge der Repo-Pfade und Verhalten ohne Pfad (TW-808)."""
import json
from datetime import timedelta
from secrets import token_urlsafe
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.projects.models import Project
from apps.projects.models_applications import Application, ProjectApplication
from apps.tasks.models import Task

from . import worker_bindings, worker_queue, worker_repair, workers_router
from .models import AgentExecutionRun, RetiredWorktree, TaskWorkerBinding, Worker
from .models_workers import WorkerRepoSetup
from .router import _run_worker_async
from .sandbox_service import TaskWorktreeService, WorktreeMergeBlock, check_merge_worktree
from .worker_service import WorkerRepoError, WorkerService, worker_repo_path

HEAD = "a" * 40
PR = {"number": 12, "url": "https://example.org/pulls/12", "state": "open", "merged": False,
      "mergeable": True, "head_sha": HEAD, "head_ref": "ai/tw-1", "base_ref": "main"}


class RepoPathCase(TestCase):
    def setUp(self):
        settings = override_settings(
            WORKER_ALLOWED_URLS=["https://worker.example.org"], FORGEJO_BASE_URL="https://example.org",
            FORGEJO_API_TOKEN=token_urlsafe(),
        )
        self.enterContext(settings)
        address = "https://worker.example.org"
        self.first = Worker.objects.create(name="A", position=1, address=address, repo_root="/data/repos")
        self.other = Worker.objects.create(name="B", position=2, address=address, repo_root="/data/second")
        self.app = Application.objects.create(
            name="Haupt", git_url="https://example.org/team/app.git", repo_path="/data/repos/app")
        self.project = Project.objects.create(
            name="Projekt", git_url="https://example.org/team/demo.git", repo_path="/data/repos/project")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        self.task = Task.objects.create(project=self.project, title="Test", status="IN_PROGRESS")
        self.post = self.enterContext(patch("requests.post"))
        self.get = self.enterContext(patch("requests.get"))

    def paths(self, app, project):
        Application.objects.filter(pk=self.app.pk).update(repo_path=app)
        Project.objects.filter(pk=self.project.pk).update(repo_path=project)
        self.app.refresh_from_db()
        self.task = Task.objects.get(pk=self.task.pk)

    def record_worktree(self, repo, worker=None, **values):
        directory, name = repo.rsplit("/", 1)
        slug = TaskWorktreeService.base_slug(self.task)
        return AgentExecutionRun.objects.create(
            task=self.task, worker=worker or self.first, status="COMPLETED",
            worktree_path=f"{directory}/.kikokon-worktrees/{name}-{slug}", **values,
        )


class RepoPathOrderTests(RepoPathCase):
    @override_settings(WORKER_ALLOWED_URLS=["https://worker.example.org", "https://other.example.org"])
    def test_retired_worktree_uses_saved_repo(self):
        Worker.objects.filter(pk=self.other.pk).update(address="https://other.example.org")
        worker_queue.bind_task(self.task, self.other)
        old = RetiredWorktree.objects.create(
            task=self.task, worker=self.first, address=self.first.address, repo_path="/data/repos/project",
            branch=TaskWorktreeService()._branch_name(self.task))
        self.fake_worker({old.repo_path, self.app.repo_path})
        token = worker_repair.cleanup(old.pk, "po-test", "")["confirmation"]
        worker_repair.cleanup(old.pk, "po-test", token)
        self.assertEqual(self.remote.call_args.args[1], "/worktree/discard")
        self.assertEqual(self.remote.call_args.args[2]["repo_path"], old.repo_path)
        self.assertEqual(self.trees, {self.app.repo_path})

    def test_binding_survives_path_change(self):
        worker_queue.bind_task(self.task, self.first)
        self.paths("/data/repos/new", "/data/repos/project")
        with self.subTest("Pfadwechsel"):
            self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/app")
        self.paths("", "")
        Application.objects.update(git_url="")
        Project.objects.update(git_url="")
        self.task = Task.objects.get(pk=self.task.pk)
        service = TaskWorktreeService(worker=self.first)
        targets = worker_bindings._targets(service, self.task, self.first)
        self.assertEqual({target.repo_path for target in targets}, {"/data/repos/app"})

    def test_invalid_binding_path_blocks_access(self):
        TaskWorkerBinding.objects.create(task=self.task, worker=self.first, repo_path="/data/second/app")
        with self.assertRaises(WorkerRepoError):
            worker_repo_path(self.first, self.task)
        service = TaskWorktreeService(worker=self.first)
        self.assertIn(None, worker_bindings._targets(service, self.task, self.first))

    def test_bound_discard_keeps_other_workers_record(self):
        worker_queue.bind_task(self.task, self.first)
        elsewhere = self.record_worktree("/data/second/app", worker=self.other)
        self.fake_worker({self.app.repo_path})
        worker_bindings.clean_up(self.task, TaskWorktreeService(), explicit=True)
        elsewhere.refresh_from_db()
        self.assertTrue(elsewhere.worktree_path)

    def test_discard_then_merge_without_repo(self):
        worker_queue.bind_task(self.task, self.first)
        run = self.record_worktree(self.app.repo_path)
        self.fake_worker({self.app.repo_path})
        result = worker_bindings.clean_up(self.task, TaskWorktreeService(), explicit=True)
        self.assertTrue(result["success"])
        self.paths("", "")
        Worker.objects.update(repo_root="")
        self.remote.reset_mock()
        self.assertIs(check_merge_worktree(self.task, HEAD), False)
        self.remote.assert_not_called()
        run.refresh_from_db()
        self.assertIsNone(run.worktree_path)

    def test_application_path_comes_first_then_the_project(self):
        for app, project, expected in (
            ("/data/repos/app", "/data/repos/project", "/data/repos/app"),
            ("/data/repos/app", "", "/data/repos/app"),
            ("", "/data/repos/project", "/data/repos/project"),
            ("", "", "/data/repos/app"),  # Repo-Wurzel und Name des Forgejo-Repos
        ):
            for explicit in (None, self.app):
                with self.subTest(app=app, project=project, explicit=bool(explicit)):
                    self.paths(app, project)
                    self.task.application = explicit
                    self.assertEqual(worker_repo_path(self.first, self.task), expected)

    def test_other_worker_and_secondary_application_are_unchanged(self):
        self.assertEqual(worker_repo_path(self.other, self.task), "/data/second/app")
        self.task.application = Application.objects.create(
            name="Neben", git_url="https://example.org/team/side.git", repo_path="/data/repos/side")
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/side")

    def test_existing_worktree_in_the_project_repo_stays_in_use(self):
        run = self.record_worktree("/data/repos/project")
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/project")
        for worker in (self.other, None):  # ohne Worker: Lauf aus der Zeit vor der Worker-Liste
            AgentExecutionRun.objects.filter(pk=run.pk).update(worker=worker)
            with self.subTest(worker=worker):
                expected = "/data/repos/app" if worker else "/data/repos/project"
                self.assertEqual(worker_repo_path(self.first, self.task), expected)
        AgentExecutionRun.objects.filter(pk=run.pk).update(worker=self.first, worktree_path=None)
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/app")

    def test_newest_worktree_decides(self):
        old = self.record_worktree("/data/repos/project")
        AgentExecutionRun.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(hours=1))
        self.record_worktree("/data/repos/app")
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/app")

    def test_unknown_place_keeps_the_project_repo(self):
        """Ein synchroner Lauf aus der Zeit vor dem Update hinterlässt nur eine Bindung."""
        binding = TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/project")
        self.assertEqual(worker_repo_path(self.other, self.task), "/data/second/app")
        binding.worker = self.other
        binding.save()
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/app")

    def test_new_binding_knows_its_repo(self):
        worker_queue.bind_task(self.task, self.first)
        self.assertEqual(TaskWorkerBinding.objects.get().repo_path, "/data/repos/app")
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/app")

    def test_prepared_worktree_updates_the_binding(self):
        binding = TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        self.post.return_value = Mock(status_code=200, json=lambda: {
            "supported": True, "exists": True, "worktree_path": "/data/repos/.kikokon-worktrees/project-tw-1"})
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "agent_reachable": True}):
            TaskWorktreeService(worker=self.first).prepare_worktree(self.task)
        binding.refresh_from_db()
        self.assertEqual(binding.repo_path, "/data/repos/project")

    def test_path_set_later_keeps_the_bound_worktree(self):
        self.paths("", "/data/repos/project")
        worker_queue.bind_task(self.task, self.first)
        self.paths("/data/repos/app", "/data/repos/project")
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/project")

    def test_discard_of_an_active_task_returns_to_the_application(self):
        self.fake_worker({"/data/repos/project"})
        for recorded in (True, False):
            with self.subTest(recorded=recorded):
                TaskWorkerBinding.objects.all().delete()
                AgentExecutionRun.objects.all().delete()
                if recorded:
                    self.record_worktree("/data/repos/project")
                TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
                self.trees = {"/data/repos/project"}
                self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/project")
                response = self.client.post(
                    f"/api/v1/ai/worker/worktree/{self.task.pk}/discard", content_type="application/json",
                    headers={"X-KIKokon-Role": "ADMIN"})
                self.assertTrue(response.json()["success"], response.content)
                self.assertEqual(self.trees, set())
                self.assertEqual(TaskWorkerBinding.objects.get().worker, self.first)
                self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/app")

    def test_failed_discard_keeps_the_project_repo(self):
        self.fake_worker({"/data/repos/project"}, discard=False)
        self.record_worktree("/data/repos/project")
        TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        worker_bindings.clean_up(self.task, TaskWorktreeService(), explicit=True)
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/project")

    def test_discard_without_a_binding_returns_to_the_application(self):
        self.fake_worker({"/data/repos/project"})
        for worker in (self.first, None):  # ohne Worker: Lauf aus der Zeit vor der Worker-Liste
            with self.subTest(worker=worker):
                AgentExecutionRun.objects.all().delete()
                run = self.record_worktree("/data/repos/project")
                AgentExecutionRun.objects.filter(pk=run.pk).update(worker=worker)
                self.trees = {"/data/repos/project"}
                response = self.client.post(
                    f"/api/v1/ai/worker/worktree/{self.task.pk}/discard", content_type="application/json",
                    headers={"X-KIKokon-Role": "ADMIN"})
                self.assertTrue(response.json()["success"], response.content)
                run.refresh_from_db()
                self.assertIsNone(run.worktree_path)
                self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/app")

    def test_discard_without_a_binding_keeps_worktrees_elsewhere(self):
        self.fake_worker({"/data/repos/project"})
        elsewhere = self.record_worktree("/data/second/app", worker=self.other)
        AgentExecutionRun.objects.filter(pk=elsewhere.pk).update(created_at=timezone.now() - timedelta(hours=1))
        run = self.record_worktree("/data/repos/project")
        worker_bindings.clean_up(self.task, TaskWorktreeService(), explicit=True)
        run.refresh_from_db()
        elsewhere.refresh_from_db()
        self.assertIsNone(run.worktree_path)
        self.assertTrue(elsewhere.worktree_path)

    def test_discard_without_a_binding_keeps_the_place_if_in_doubt(self):
        def nothing():
            pass

        def waiting():
            AgentExecutionRun.objects.create(task=self.task, worker=self.first, status="PENDING")

        def bound_meanwhile():
            TaskWorkerBinding.objects.create(task=self.task, worker=self.first)

        for success, meanwhile, kept in (
            (True, nothing, False), (False, nothing, True), (True, waiting, True), (True, bound_meanwhile, True),
        ):
            with self.subTest(success=success, meanwhile=meanwhile.__name__):
                TaskWorkerBinding.objects.all().delete()
                AgentExecutionRun.objects.all().delete()
                run = self.record_worktree("/data/repos/project")

                def discard(*_args, **_options):
                    meanwhile()
                    return {"success": success, "message": ""}

                with patch.object(TaskWorktreeService, "discard_worktree", side_effect=discard):
                    worker_bindings.clean_up(self.task, TaskWorktreeService(), explicit=True)
                run.refresh_from_db()
                self.assertEqual(bool(run.worktree_path), kept)

    def fake_worker(self, trees, discard=True):
        self.trees = trees

        def reply(client, path, payload, timeout):
            if path == "/worktree/discard":
                if discard:
                    self.trees.discard(payload["repo_path"])
                return 200, {"success": discard, "message": "" if discard else "Abgelehnt"}
            exists = payload["repo_path"] in self.trees
            return 200, {"supported": True, "exists": exists, "head_sha": HEAD if exists else ""}

        self.remote = self.enterContext(patch.object(WorkerService, "post_json", autospec=True, side_effect=reply))
        self.enterContext(patch.object(WorkerService, "get_status", return_value={
            "is_awake": True, "agent_reachable": True, "capabilities": []}))

    def test_worktree_of_a_similar_repo_does_not_count(self):
        self.record_worktree("/data/repos/project-old")
        self.assertEqual(worker_repo_path(self.first, self.task), "/data/repos/app")


class RepoPathHintTests(RepoPathCase):
    def hint(self):
        access = token_urlsafe()
        with override_settings(
            KIKOKON_API_TOKEN=access, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="po-test",
        ):
            response = self.client.get(
                f"/api/v1/projects/{self.project.pk}", headers={"Authorization": f"Bearer {access}"})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["repo_path_hint"]

    def test_hint_only_if_both_paths_differ(self):
        hint = self.hint()
        self.assertIn("/data/repos/app", hint)
        self.assertIn("/data/repos/project", hint)
        self.assertIn("Haupt", hint)
        for app, project in (
            ("/data/repos/app", "/data/repos/app/"), ("", "/data/repos/project"), ("/data/repos/app", ""), ("", ""),
        ):
            with self.subTest(app=app, project=project):
                self.paths(app, project)
                self.assertEqual(self.hint(), "")
        ProjectApplication.objects.all().delete()
        self.paths("/data/repos/app", "/data/repos/project")
        self.assertEqual(self.hint(), "")


class MissingRepoPathTests(RepoPathCase):
    def setUp(self):
        super().setUp()
        Worker.objects.update(repo_root="")
        self.first.refresh_from_db()
        self.paths("", "")

    def test_merge_needs_no_confirmation(self):
        self.assertIs(check_merge_worktree(self.task, HEAD), False)
        self.post.assert_not_called()

    def test_run_without_repo_does_not_lock_the_merge(self):
        worker_queue.bind_task(self.task, self.first)
        self.assertIs(check_merge_worktree(self.task, HEAD), False)

    def test_legacy_binding_started_without_repo(self):
        run = AgentExecutionRun.objects.create(
            task=self.task, worker=self.first, status="COMPLETED",
            resume_context={"start_tracked": True, "post_process": "", "worktree_path": "", "repo_override": ""})
        binding = TaskWorkerBinding.objects.create(task=self.task, worker=self.first, source_run=run, repo_path=None)
        self.assertIs(check_merge_worktree(self.task, HEAD), False)
        binding.refresh_from_db()
        self.assertEqual(binding.repo_path, "")

    def test_manual_merge_succeeds(self):
        Task.objects.filter(pk=self.task.pk).update(
            status="APPROVED", forgejo_pr_number=12,
            forgejo_pr_approval={"repo": "https://example.org/api/v1/repos/team/app", "number": 12,
                                 "head_sha": HEAD, "base": "main"},
        )
        with (
            patch("apps.tasks.services_forgejo.get_pr", return_value=PR),
            patch("apps.tasks.services_forgejo.get_pr_settled", return_value=PR),
            patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": "success", "description": ""}),
            patch("apps.tasks.services_forgejo.merge_pr") as merge,
            patch("apps.ai_assistant.router.run_in_background"),
            self.assertNoLogs("apps.cicd.services_forgejo", "ERROR"),
        ):
            response = self.client.post(
                f"/api/v1/ai/worker/worktree/{self.task.pk}/pr/merge", data=json.dumps({}),
                content_type="application/json", headers={"X-KIKokon-Role": "PRODUCT_OWNER", "X-KIKokon-User": "po-test"},
            )
        self.assertEqual(response.status_code, 200, response.content)
        merge.assert_called_once()

    def test_lock_stays_if_a_worktree_is_known_or_the_path_is_invalid(self):
        run = self.record_worktree("/data/repos/app")
        with self.assertRaises(WorktreeMergeBlock):
            check_merge_worktree(self.task, HEAD)
        run.delete()
        for state, checked_at in (("YES", timezone.now()), ("UNKNOWN", None), ("NO", None)):  # NO ist hier abgelaufen
            TaskWorkerBinding.objects.create(
                task=self.task, worker=self.first, unpublished=state, checked_at=checked_at)
            with self.subTest(state=state), self.assertRaises(WorktreeMergeBlock):
                check_merge_worktree(self.task, HEAD)
            TaskWorkerBinding.objects.all().delete()
        self.paths("/data/../app", "")
        with self.assertRaises(WorktreeMergeBlock):
            check_merge_worktree(self.task, HEAD)

    def assert_names_setting(self, message):
        self.assertIn("Worker A", message)
        self.assertIn("„Repo-Wurzel“", message)
        self.assertIn("Worker-Verwaltung", message)

    def test_missing_root_is_named_in_run_and_repo_setup(self):
        with self.assertRaises(WorkerRepoError) as caught:
            worker_repo_path(self.first, self.task)
        self.assert_names_setting(str(caught.exception))

        self.get.return_value = Mock(status_code=200, json=Mock(return_value={}))
        for auto in (False, True):
            with self.subTest(auto=auto):
                Worker.objects.update(auto_ensure_repo=auto)
                run = AgentExecutionRun.objects.create(task=self.task, worker=self.first, status="PENDING")
                with (
                    patch("apps.ai_assistant.router.close_old_connections"),
                    patch("apps.ai_assistant.router._ensure_task_ready_for_ai_implementation"),
                ):
                    _run_worker_async(run.id, self.task.id, "claude", "Test", 60, False, True, True, "", "", "")
                run.refresh_from_db()
                self.assertEqual(run.status, "FAILED")
                self.assert_names_setting(run.summary)

        started = timezone.now()
        setup = WorkerRepoSetup.objects.create(
            worker=self.first, project=self.project, status="RUNNING", started_at=started)
        with patch.object(workers_router, "close_old_connections"):
            workers_router._run_setup(setup.pk, started)
        setup.refresh_from_db()
        self.assertEqual(setup.status, "FAILED")
        self.assert_names_setting(setup.message)
