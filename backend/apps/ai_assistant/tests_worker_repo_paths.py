from secrets import token_hex
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings

from apps.projects.models import Project
from apps.projects.models_applications import Application
from apps.tasks.models import Task

from . import automation
from .models import AgentExecutionRun, Worker
from .router import _resume_run_async, _run_worker_async
from .sandbox_service import TaskWorktreeService, worker_for_worktree
from .worker_service import WorkerService


@override_settings(WORKER_ALLOWED_URLS=["https://worker.example.org"], FORGEJO_BASE_URL="https://example.org")
class WorkerRepoPathTests(TestCase):
    def setUp(self):
        address = "https://worker.example.org"
        self.other = Worker.objects.create(name="B", position=2, address=address, repo_root="/data/second")
        self.first = Worker.objects.create(name="A", position=1, address=address, repo_root="/data/first")
        self.project = Project.objects.create(
            name="Projekt", git_url="https://example.org/team/demo.git", repo_path="/data/first/custom",
        )
        self.task = Task.objects.create(project=self.project, title="Test", status="IN_PROGRESS")
        self.enterContext(patch("apps.ai_assistant.router.close_old_connections"))
        self.enterContext(patch("apps.ai_assistant.router._ensure_task_ready_for_ai_implementation"))
        self.get = self.enterContext(patch("requests.get"))
        self.post = self.enterContext(patch("requests.post"))
        self.get.return_value = Mock(status_code=200, json=Mock(return_value={"allowed_repo_roots": ["/data"]}))
        self.reply = {
            "supported": True, "exists": True, "worktree_path": "/data/second/.kikokon-worktrees/demo-task",
        }
        self.post.return_value = Mock(status_code=200, json=lambda: self.reply)

    def execute(self, worker, *, worktree=True):
        run = AgentExecutionRun.objects.create(task=self.task, worker=worker, status="PENDING")
        _run_worker_async(
            run.id, self.task.id, "claude", "Test", 60, False, True, worktree,
            self.project.repo_path, self.project.repo_path, "",
        )
        run.refresh_from_db()
        return run

    def test_first_in_list_uses_project_path_without_clone_url(self):
        self.reply["worktree_path"] = "/data/first/.kikokon-worktrees/custom-task"
        TaskWorktreeService(worker=self.first).get_worktree_status(self.task)
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "/data/first/custom")
        TaskWorktreeService(worker=self.first).prepare_worktree(self.task)
        self.assertNotIn("git_url", self.post.call_args.kwargs["json"])

    def test_other_worker_uses_forgejo_name_and_saves_worktree_on_run(self):
        self.post.side_effect = [
            self.post.return_value,
            Mock(status_code=200, json=lambda: {"success": True, "output": "Tests 1 passed"}),
            self.post.return_value,
        ]
        run = self.execute(self.other)
        prepare, cli, status = self.post.call_args_list
        for request in (prepare, cli, status):
            self.assertEqual(request.kwargs["json"]["repo_path"], "/data/second/demo")
            self.assertNotIn("git_url", request.kwargs["json"])
        self.assertEqual(run.worker, self.other)
        self.assertEqual(run.worktree_path, "/data/second/.kikokon-worktrees/demo-task")
        self.assertEqual(cli.kwargs["json"]["cwd"], run.worktree_path)
        self.assertIn("Repository (Worker): /data/second/demo", cli.kwargs["json"]["prompt"])
        self.assertEqual(worker_for_worktree(self.task), self.other)
        self.project.refresh_from_db()
        self.assertEqual(self.project.repo_path, "/data/first/custom")

    def test_missing_project_path_uses_first_root(self):
        self.project.repo_path = ""
        self.project.save(update_fields=["repo_path"])
        self.reply["worktree_path"] = "/data/first/.kikokon-worktrees/demo-task"
        TaskWorktreeService(worker=self.first).get_worktree_status(self.task)
        self.assertEqual(self.post.call_args.kwargs.get("json", {}).get("repo_path"), "/data/first/demo")

    def test_automation_can_start_without_project_path(self):
        self.project.repo_path = ""
        self.project.save(update_fields=["repo_path"])
        self.assertIsNone(automation.start_block_reason(self.task))

    def test_configured_worker_does_not_request_a_clone(self):
        WorkerService(self.first).ensure_repo(self.project.git_url, self.project.repo_path)
        self.post.assert_not_called()

    def test_first_worker_rejects_project_path_outside_root(self):
        self.project.repo_path = "/data/first-other/demo"
        self.project.save(update_fields=["repo_path"])
        self.assertEqual(self.execute(self.first).status, "FAILED")
        self.post.assert_not_called()

    def test_missing_repo_on_status_is_reported_with_forgejo_name(self):
        self.reply = {
            "supported": False, "exists": False, "message": "Repository unter /data/first/custom noch nicht geklont.",
        }
        status = TaskWorktreeService(worker=self.first).get_worktree_status(self.task)
        self.assertEqual(status["message"], "Repo demo fehlt auf Worker A")
        self.assertFalse(status["exists"])

    def test_missing_repo_during_final_status_releases_the_worktree(self):
        self.post.side_effect = [
            self.post.return_value,
            Mock(status_code=200, json=lambda: {"success": True, "output": "Tests 1 passed"}),
            Mock(status_code=200, json=lambda: {
                "supported": False, "exists": False, "message": "Repository unter /data/second/demo noch nicht geklont.",
            }),
        ]
        run = self.execute(self.other)
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(run.summary, "Repo demo fehlt auf Worker B")
        self.assertEqual(run.incidents, [])
        self.assertIsNone(worker_for_worktree(self.task))

    def test_read_only_checkout_uses_worker_path_and_does_not_clone(self):
        self.get.return_value.json.return_value["capabilities"] = ["read_only", "check_checkout"]
        self.reply = {"success": False, "error": "Dort liegt kein Git-Repository, und git_url fehlt."}
        with patch("apps.ai_assistant.worker_service.is_check_task", return_value=True):
            run = self.execute(self.other, worktree=False)
        self.post.assert_called_once()
        body = self.post.call_args.kwargs["json"]
        self.assertTrue(body["check_checkout"])
        self.assertEqual(body["cwd"], "/data/second/demo")
        self.assertNotIn("git_url", body)
        self.assertEqual(run.summary, "Repo demo fehlt auf Worker B")
        self.assertEqual(run.incidents, [])
        self.assertIsNone(worker_for_worktree(self.task))

    def test_traversal_in_repo_name_is_rejected_before_post(self):
        self.project.git_url = "https://example.org/team/.."
        self.project.save(update_fields=["git_url"])
        self.assertEqual(self.execute(self.other).status, "FAILED")
        self.post.assert_not_called()

    def test_root_outside_worker_allowlist_is_rejected_before_post(self):
        self.get.return_value.json.return_value = {"allowed_repo_roots": ["/data/second-other"]}
        self.assertEqual(self.execute(self.other).status, "FAILED")
        self.post.assert_not_called()

    def test_missing_repo_stops_before_cli_without_incident_or_binding(self):
        for message in (
            "Dort liegt kein Git-Repository, und git_url fehlt.",
            "Kein Git-Repository unter /data/second/demo und keine git_url übergeben.",
        ):
            with self.subTest(message=message):
                self.post.reset_mock()
                self.reply = {"supported": False, "exists": False, "message": message}
                run = self.execute(self.other)
                self.assertEqual(run.status, "FAILED")
                self.assertEqual(run.summary, "Repo demo fehlt auf Worker B")
                self.assertEqual(run.incidents, [])
                self.assertFalse(run.worktree_path)
                self.assertIsNone(worker_for_worktree(self.task))
                self.post.assert_called_once()
                self.assertNotIn("git_url", self.post.call_args.kwargs["json"])

    def test_rejected_repo_is_not_reported_as_missing(self):
        message = "repo_path ungültig oder nicht erlaubt: /data/second/demo"
        self.reply = {"supported": False, "exists": False, "message": message}
        run = self.execute(self.other)
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(run.summary, message)
        self.post.assert_called_once()

    def test_worktree_outside_root_is_not_saved_or_sent(self):
        self.reply["worktree_path"] = "/data/second/../outside"
        run = self.execute(self.other)
        self.assertEqual(run.status, "FAILED")
        self.assertFalse(run.worktree_path)
        self.post.assert_called_once()

    def test_confirm_existing_origin_and_retry_prepare_once(self):
        unconfirmed = Mock(status_code=200, json=lambda: {
            "supported": False, "exists": False, "code": "ORIGIN_UNCONFIRMED", "message": "Unbestätigt",
        })
        confirmed = Mock(status_code=200, json=lambda: {"success": True, "cloned": False})
        for retry in (self.post.return_value, unconfirmed):
            with self.subTest(retry=retry):
                self.post.reset_mock()
                self.post.side_effect = [unconfirmed, confirmed, retry]
                result = TaskWorktreeService(worker=self.other).prepare_worktree(self.task)
                self.assertEqual(self.post.call_count, 3)
                prepare, ensure, repeat = self.post.call_args_list
                self.assertTrue(prepare.args[0].endswith("/worktree/prepare"))
                self.assertNotIn("git_url", prepare.kwargs["json"])
                self.assertTrue(ensure.args[0].endswith("/repo/ensure"))
                self.assertEqual(ensure.kwargs["json"], {
                    "repo_path": "/data/second/demo", "git_url": self.project.git_url,
                })
                self.assertEqual(prepare, repeat)
                self.assertEqual(result, retry.json())

    def test_changed_origin_is_reported_without_ensure(self):
        message = ("Die Adresse von origin wurde im Klon geändert. Der Worker holt und veröffentlicht dort "
                   "nichts, bis ein Auftrag mit git_url sie wieder herstellt.")
        self.reply = {"supported": False, "exists": False, "message": message}
        run = self.execute(self.other)
        self.assertEqual(run.summary, message)
        self.post.assert_called_once()
        self.assertNotIn("git_url", self.post.call_args.kwargs["json"])

    def test_confirm_uses_target_application_and_stops_if_ensure_fails(self):
        app = Application.objects.create(name="Ziel", git_url="https://example.org/team/target.git")
        self.task.application = app
        self.task.save(update_fields=["application"])
        self.reply = {"supported": False, "code": "ORIGIN_UNCONFIRMED", "message": "Unbestätigt"}
        self.post.side_effect = [
            self.post.return_value,
            Mock(status_code=400, json=lambda: {"success": False, "error": "Server nicht freigegeben."}),
        ]
        run = self.execute(self.other)
        self.assertEqual(run.status, "FAILED")
        self.assertIn("Server nicht freigegeben.", run.summary)
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(self.post.call_args.kwargs["json"], {
            "repo_path": "/data/second/target", "git_url": app.git_url,
        })

    def test_credentials_never_reach_worker_log_or_error(self):
        secret = token_hex(16)
        self.reply = {"supported": False, "exists": False, "code": "ORIGIN_UNCONFIRMED", "message": "Unbestätigt"}
        for kind, url in (
            ("userinfo", f"https://po-test:{secret}@example.org/team/demo.git"),
            ("query", f"https://example.org/team/demo.git?token={secret}"),
        ):
            with self.subTest(kind=kind):
                self.project.git_url = url
                self.project.save(update_fields=["git_url"])
                self.post.reset_mock()
                with self.assertNoLogs(level="WARNING"):
                    run = self.execute(self.first)
                self.assertEqual(run.status, "FAILED")
                self.assertIn("Zugangsdaten", run.summary)
                self.post.assert_called_once()
                self.assertNotIn(secret, str(self.post.call_args_list))
                self.assertNotIn(secret, str((run.steps, run.summary)))

    def test_python_agent_missing_directory_on_start_and_resume(self):
        message = "Repository oder Arbeitsverzeichnis existiert nicht."
        self.get.return_value.json.return_value["capabilities"] = ["read_only", "check_checkout", "jobs"]
        for worktree in (False, True):
            for resume in (False, True):
                with self.subTest(worktree=worktree, resume=resume):
                    self.post.reset_mock()
                    error = Mock(status_code=400, json=lambda: {"error": message})
                    self.post.side_effect = ([self.post.return_value] if worktree else []) + [
                        Mock(status_code=200, json=lambda: {"state": "RUNNING"}) if resume else error,
                    ]
                    with (
                        patch("apps.ai_assistant.worker_service.is_check_task", return_value=True),
                        patch.object(WorkerService, "wait_for_job", return_value={"success": False, "error": message}),
                    ):
                        if resume:
                            with patch("apps.ai_assistant.router._finish_worker_run"):
                                run = self.execute(self.other, worktree=worktree)
                            _resume_run_async(run.id)
                            run.refresh_from_db()
                        else:
                            run = self.execute(self.other, worktree=worktree)
                    body = next(
                        call.kwargs["json"] for call in self.post.call_args_list if call.args[0].endswith("/jobs")
                    )
                    self.assertEqual(body["cwd"] == body["repo_path"], not worktree)
                    self.assertEqual(run.status, "FAILED")
                    self.assertEqual(run.summary, message if worktree else "Repo demo fehlt auf Worker B")
                    self.assertEqual(run.incidents, [])
                    self.assertIsNone(worker_for_worktree(self.task))
