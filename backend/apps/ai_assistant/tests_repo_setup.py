import importlib.util
import io
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from secrets import token_hex
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.projects.models import Project

from .models import TaskWorkerBinding, Worker
from .repo_context import build_concept_repo_context
from . import router, tests_worker_destinations, tests_worker_repo_paths, tests_workers_router
from .sandbox_service import TaskWorktreeService
from .worker_service import WorkerService


class RepoMigrationTests(TransactionTestCase):
    def test_existing_workers_enabled_and_new_workers_disabled(self):
        before = [("ai_assistant", "0038_worker_metrics")]
        after = [("ai_assistant", "0039_worker_repo_setup")]
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(
            MigrationExecutor(connection).loader.graph.leaf_nodes(),
        ))

        def migrate(target):
            executor = MigrationExecutor(connection)
            executor.migrate(target)
            return executor.loader.project_state(target).apps.get_model("ai_assistant", "Worker")

        old = migrate(before)
        address = "https://worker.example.org"
        original = old.objects.create(name="A", address=address)
        current = migrate(after)
        self.assertTrue(current.objects.get(pk=original.pk).auto_ensure_repo)
        self.assertFalse(current.objects.create(name="B", address=address).auto_ensure_repo)
        old = migrate(before)
        self.assertTrue(old.objects.create(name="C", address=address).pk)


@override_settings(WORKER_ALLOWED_URLS=["https://worker.example.org"], FORGEJO_BASE_URL="https://example.org")
class RepoRunTests(TestCase):
    execute = tests_worker_repo_paths.WorkerRepoPathTests.execute

    def setUp(self):
        tests_worker_repo_paths.WorkerRepoPathTests.setUp(self)
        self.other.auto_ensure_repo = True
        self.other.save()
        self.missing = Mock(status_code=200, json=lambda: {
            "supported": False, "exists": False, "message": "Dort liegt kein Git-Repository, und git_url fehlt.",
        })
        self.cloned = Mock(status_code=200, json=lambda: {"success": True, "cloned": True})
        self.done = Mock(status_code=200, json=lambda: {"success": True, "output": "Tests 1 passed"})

    def assert_one_clone(self):
        calls = [call for call in self.post.call_args_list if call.args[0].endswith("/repo/ensure")]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].kwargs["json"], {
            "repo_path": "/data/second/demo", "git_url": self.project.git_url,
        })

    def test_missing_worktree_repo(self):
        self.post.side_effect = [self.missing, self.cloned, self.post.return_value, self.done, self.post.return_value]
        run = self.execute(self.other)
        self.assertIn(run.status, ("SUCCESS", "WARNING"), run.summary)
        self.assertTrue(run.worktree_path)
        self.assert_one_clone()

    def test_missing_checkout_repo(self):
        self.get.return_value.json.return_value["capabilities"] = ["read_only", "check_checkout"]
        self.post.side_effect = [self.missing, self.cloned, self.done]
        with patch("apps.ai_assistant.worker_service.is_check_task", return_value=True):
            run = self.execute(self.other, worktree=False)
        self.assertEqual(run.status, "SUCCESS", run.summary)
        self.assert_one_clone()
        self.assertTrue(self.post.call_args.kwargs["json"]["check_checkout"])

    def test_switch_off_reports_missing_without_ensure(self):
        self.other.auto_ensure_repo = False
        self.other.save()
        self.post.side_effect = [self.missing]
        run = self.execute(self.other)
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(run.summary, "Repo demo fehlt auf Worker B")
        self.assertEqual(run.incidents, [])
        self.assertFalse(any(call.args[0].endswith("/repo/ensure") for call in self.post.call_args_list))

        self.other.projects.add(self.project)
        self.post.reset_mock()
        self.post.side_effect = [
            Mock(status_code=400, json=lambda: {"message": "Repository unter /data/second/demo noch nicht geklont."}),
        ]
        thread = SimpleNamespace(project=self.project)
        with patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}):
            build_concept_repo_context(thread, "Test")
        self.assertEqual(thread.repo_unavailable, "Repo demo fehlt auf Worker B")
        self.assertFalse(any(call.args[0].endswith("/repo/ensure") for call in self.post.call_args_list))

    def test_http_only_allowed_for_own_forgejo(self):
        with override_settings(FORGEJO_BASE_URL="http://example.org:3030"):
            self.project.git_url = "http://other.example.org:3030/team/demo.git"
            self.project.save()
            run = self.execute(self.other)
            self.assertEqual(run.status, "FAILED")
            self.post.assert_not_called()

            self.project.git_url = "http://example.org:3030/team/demo.git"
            self.project.save()
            self.post.side_effect = [self.missing, self.cloned, self.post.return_value, self.done, self.post.return_value]
            run = self.execute(self.other)
            self.assertIn(run.status, ("SUCCESS", "WARNING"), run.summary)
            self.assert_one_clone()

    def test_clone_failure_is_terminal(self):
        self.post.side_effect = [self.missing, Mock(status_code=400, json=lambda: {"error": "Git-Ziel gesperrt."})]
        run = self.execute(self.other)
        self.assertEqual(run.status, "FAILED")
        self.assertIn("Git-Ziel gesperrt.", run.summary)
        self.assertEqual(run.incidents, [])
        self.assertFalse(run.worktree_path)
        self.assert_one_clone()

        self.post.reset_mock()
        self.get.return_value.json.return_value["capabilities"] = ["read_only", "check_checkout"]
        self.post.side_effect = [self.missing, Mock(status_code=400, json=lambda: {"error": "Git-Ziel gesperrt."})]
        with patch("apps.ai_assistant.worker_service.is_check_task", return_value=True):
            check_run = self.execute(self.other, worktree=False)
        self.assertEqual(check_run.status, "FAILED")
        self.assertIn("Git-Ziel gesperrt.", check_run.summary)
        self.assertEqual(check_run.incidents, [])
        self.assert_one_clone()

    def assert_no_ensure(self):
        self.assertFalse(any(call.args[0].endswith("/repo/ensure") for call in self.post.call_args_list))

    def test_wrong_assignment(self):
        self.first.projects.add(self.project)
        self.post.side_effect = [self.missing]
        self.assertEqual(self.execute(self.other).status, "FAILED")
        self.assert_no_ensure()

        self.post.reset_mock()
        res = WorkerService(self.other).ensure_repo(
            self.project.git_url, "/data/second/demo", explicit=True, project=self.project,
        )
        self.assertFalse(res["success"])
        self.assert_no_ensure()

    def test_unapproved_urls(self):
        secret = token_hex(16)
        self.first.auto_ensure_repo = True
        self.first.save()
        captured: list[str] = []

        class Capture(logging.Handler):
            def emit(self, record):
                captured.append(self.format(record))

        handler = Capture()
        root = logging.getLogger()
        root.addHandler(handler)
        self.addCleanup(root.removeHandler, handler)
        for worker in (self.other, self.first):
            for url in ("https://other.example.org/team/demo.git", "http://example.org/team/demo.git",
                        f"https://po-test:{secret}@example.org/team/demo.git",
                        f"https://example.org/team/demo.git?token={secret}"):
                with self.subTest(worker=worker.name, url=url):
                    captured.clear()
                    self.post.reset_mock()
                    self.post.return_value = self.missing
                    self.project.git_url = url
                    self.project.save()
                    run = self.execute(worker)
                    self.assertEqual(run.status, "FAILED")
                    self.assert_no_ensure()
                    self.assertNotIn(secret, str(self.post.call_args_list))
                    self.assertNotIn(secret, str((run.steps, run.summary)))
                    self.assertNotIn(secret, "\n".join(captured))

    def test_bound_task_stays_on_worker_a_after_reassignment_to_b(self):
        addr_a = "https://worker-a.example.org"
        addr_b = "https://worker-b.example.org"
        with override_settings(WORKER_ALLOWED_URLS=[addr_a, addr_b]):
            Worker.objects.filter(pk=self.first.pk).update(address=addr_a, reachable=True, capabilities=["jobs"])
            Worker.objects.filter(pk=self.other.pk).update(address=addr_b, reachable=True, capabilities=["jobs"])
            self.first.refresh_from_db()
            self.other.refresh_from_db()
            TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
            self.other.projects.add(self.project)

            self.reply = {
                "supported": True, "exists": True, "success": True, "pushed": True, "message": "ok",
                "worktree_path": "/data/first/.kikokon-worktrees/custom-task",
            }
            status = TaskWorktreeService().get_worktree_status(self.task)
            self.assertTrue(status["exists"])
            self.assertEqual(self.post.call_args.args[0], f"{addr_a}/worktree/status")

            published = TaskWorktreeService().publish_branch(self.task, "Freigabe")
            self.assertTrue(published["success"])
            self.assertEqual(self.post.call_args.args[0], f"{addr_a}/worktree/publish")

            with patch.object(router, "run_in_background"):
                queued = router.start_background_cli_run(
                    task=self.task, cli="claude", prompt="Weiter", timeout_sec=60,
                    auto_wake=False, use_repo_context=True, use_isolated_worktree=True,
                    cwd=self.project.repo_path, repo_override=self.project.repo_path, actor="po-test",
                )
            queued.refresh_from_db()
            self.assertEqual(queued.worker_id, self.first.pk)

            self.post.reset_mock()
            self.post.side_effect = [self.post.return_value, self.done, self.post.return_value]
            run = self.execute(self.first)
            self.assertIn(run.status, ("SUCCESS", "WARNING"), run.summary)
            self.assertTrue(all(call.args[0].startswith(addr_a) for call in self.post.call_args_list))
            self.assert_no_ensure()

            self.post.reset_mock()
            self.post.side_effect = None
            discard = self.client.post(f"/api/v1/ai/worker/worktree/{self.task.id}/discard", content_type="application/json")
            self.assertEqual(discard.status_code, 200)
            self.assertTrue(discard.json()["success"])
            self.assertEqual(self.post.call_args.args[0], f"{addr_a}/worktree/discard")

            # Nur ein Klonauftrag an den nicht zugeordneten Worker A wird abgelehnt.
            self.first.auto_ensure_repo = True
            self.first.save()
            self.post.reset_mock()
            self.post.side_effect = [self.missing]
            failed = self.execute(self.first)
            self.assertEqual(failed.status, "FAILED")
            self.assert_no_ensure()

    def test_existing_repo_with_trailing_slash_or_external_url_runs_and_discards_without_ensure(self):
        self.first.auto_ensure_repo = True
        self.first.save()
        for worker, wt_path, url in (
            (self.first, "/data/first/.kikokon-worktrees/custom-task", "https://example.org/team/demo/"),
            (self.first, "/data/first/.kikokon-worktrees/custom-task", "https://other.example.org/team/demo.git"),
            (self.other, "/data/second/.kikokon-worktrees/demo-task", "https://example.org/team/demo/"),
        ):
            with self.subTest(worker=worker.name, url=url):
                TaskWorkerBinding.objects.filter(task=self.task).delete()
                TaskWorkerBinding.objects.create(task=self.task, worker=worker)
                self.project.git_url = url
                self.project.save()
                self.reply = {
                    "supported": True, "exists": True, "success": True, "message": "ok", "worktree_path": wt_path,
                }
                self.post.reset_mock()
                self.post.side_effect = [self.post.return_value, self.done, self.post.return_value]
                run = self.execute(worker)
                self.assertIn(run.status, ("SUCCESS", "WARNING"), run.summary)
                self.assert_no_ensure()

                self.post.side_effect = None
                discard = self.client.post(
                    f"/api/v1/ai/worker/worktree/{self.task.id}/discard", content_type="application/json",
                )
                self.assertEqual(discard.status_code, 200)
                self.assertTrue(discard.json()["success"])
                self.assert_no_ensure()

    def test_origin_unconfirmed_without_repo_root_is_confirmed(self):
        self.first.repo_root = ""
        self.first.auto_ensure_repo = False
        self.first.save()
        self.reply = {
            "supported": True, "exists": True, "worktree_path": "/data/first/.kikokon-worktrees/custom-task",
        }
        unconfirmed = Mock(status_code=200, json=lambda: {
            "supported": False, "exists": False, "code": "ORIGIN_UNCONFIRMED", "message": "Unbestätigt",
        })
        confirmed = Mock(status_code=200, json=lambda: {"success": True, "cloned": False})
        self.post.side_effect = [unconfirmed, confirmed, self.post.return_value]
        result = TaskWorktreeService(worker=self.first).prepare_worktree(self.task)
        self.assertTrue(result["exists"])
        self.assertEqual(result["worktree_path"], "/data/first/.kikokon-worktrees/custom-task")
        ensure_calls = [call for call in self.post.call_args_list if call.args[0].endswith("/repo/ensure")]
        self.assertEqual(len(ensure_calls), 1)
        self.assertEqual(ensure_calls[0].kwargs["json"], {
            "repo_path": "/data/first/custom", "git_url": self.project.git_url,
        })

    def test_missing_repo_root_reports_actionable_message_on_auto_ensure(self):
        self.first.repo_root = ""
        self.first.auto_ensure_repo = True
        self.first.save()
        self.post.side_effect = [self.missing]
        run = self.execute(self.first)
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(
            run.summary,
            "Repo demo fehlt auf Worker A. Für das automatische Anlegen bitte die Repo-Wurzel in der Worker-Verwaltung eintragen.",
        )
        self.assert_no_ensure()

    def test_concept_uses_assigned_worker(self):
        self.other.projects.add(self.project)
        self.post.side_effect = [
            Mock(status_code=400, json=lambda: {"error": "repo_path ungültig oder nicht erlaubt: /data/second/demo"}),
            self.cloned, Mock(status_code=200, json=lambda: {"success": True, "files": []}),
        ]
        thread = SimpleNamespace(project=self.project)
        with patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}):
            build_concept_repo_context(thread, "Test")
        self.assert_one_clone()
        self.assertFalse(thread.repo_unavailable)
        self.assertEqual(thread.repo_context_path, "/data/second/demo")


@override_settings(FORGEJO_BASE_URL="https://example.org", WORKER_ALLOWED_URLS=[tests_workers_router.ADDRESS])
class RepoAdminTests(TestCase):
    request = tests_workers_router.WorkersApiTests.request

    def setUp(self):
        tests_workers_router.WorkersApiTests.setUp(self)
        self.project = Project.objects.create(name="P", git_url="https://example.org/team/demo.git")
        self.worker.repo_root = "/data"
        self.worker.save()
        self.route = f"{self.path}/repos/{self.project.pk}"

    def test_admin_switch(self):
        self.assertFalse(self.request("GET")[0]["auto_ensure_repo"])
        self.assertTrue(self.request("PATCH", self.path, {"auto_ensure_repo": True})["auto_ensure_repo"])
        self.request("PATCH", self.path, {"auto_ensure_repo": "true"}, 422)

    def test_non_admin(self):
        with override_settings(KIKOKON_API_TOKEN_ROLE="PRODUCT_OWNER"):
            self.request("PATCH", self.path, {"auto_ensure_repo": True}, 403)
            self.request("POST", self.route, {}, status=403)
            self.request("GET", self.route, status=403)

    def test_manual_setup_and_timeout(self):
        with patch("apps.ai_assistant.router.run_in_background") as background:
            self.assertEqual(self.request("POST", self.route, {}, status=202)["status"], "RUNNING")
            self.request("POST", self.route, {}, status=202)
            background.assert_called_once()
            with patch("django.utils.timezone.now", return_value=timezone.now() + timezone.timedelta(minutes=10)):
                self.assertEqual(self.request("GET", self.route)["status"], "FAILED")

    def test_manual_setup_uses_first_path_with_switch_off(self):
        self.project.repo_path = "/data/custom"
        self.project.save()
        with patch("apps.ai_assistant.router.run_in_background") as background, patch(
            "requests.get", return_value=Mock(status_code=200, json=lambda: {"allowed_repo_roots": ["/data"]})
        ), patch("requests.post", return_value=Mock(status_code=200, json=lambda: {"success": True})) as post:
            self.request("POST", self.route, {}, status=202)
            fn, *args = background.call_args.args
            fn(*args)
            self.assertEqual(self.request("GET", self.route)["status"], "DONE")
            post.assert_called_once()
            self.assertEqual(post.call_args.kwargs["json"]["repo_path"], self.project.repo_path)

    def test_manual_setup_rejects_unassigned_worker(self):
        from .models import Worker

        Worker.objects.create(name="B", address=self.worker.address).projects.add(self.project)
        with patch("apps.ai_assistant.router.run_in_background") as background:
            self.request("POST", self.route, {}, status=422)
            background.assert_not_called()


@tests_worker_destinations.private_only("scripts/imac-worker/imac-worker-agent.py")
class RepoConcurrencyTests(SimpleTestCase):
    def setUp(self):
        scripts = Path(__file__).resolve().parents[3] / "scripts"
        spec = importlib.util.spec_from_file_location("imac_worker_destinations", scripts / "imac_worker_destinations.py")
        destinations = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(destinations)
        self.enterContext(patch.dict(sys.modules, {"imac_worker_destinations": destinations}))
        tests_worker_destinations.WorkerDestinationTests.setUp(self)

    def test_missing_repo_is_distinguishable_from_rejected_path(self):
        path = self.root / "missing"
        body = {"repo_path": str(path), "branch": "ai/test", "slug": "test"}
        expected = f"Repository unter {path} noch nicht geklont."
        self.assertEqual(self.preview.worktree_status(body)[1]["message"], expected)
        self.assertEqual(self.preview.repo_file_tree(body)[1]["message"], expected)
        body["repo_path"] = str(self.root.parent / "missing")
        self.assertIn("nicht erlaubt", self.preview.worktree_status(body)[1]["message"])

    def test_ensure_contract(self):
        path = self.root / "demo"
        body = {"repo_path": str(path), "git_url": "https://forgejo.example.org/team/demo.git"}

        def request():
            self.agent._tw_preview_routes = None
            handler = object.__new__(self.agent.WorkerHandler)
            raw = json.dumps(body).encode()
            handler.path = "/repo/ensure"
            handler.headers = {"Content-Length": str(len(raw))}
            handler.rfile = io.BytesIO(raw)
            handler._require_auth = Mock(return_value=True)
            handler._send_json = Mock()
            handler.do_POST()
            return handler._send_json.call_args.args

        with patch.object(self.agent, "reset_idle_minutes"), patch.object(self.agent.subprocess, "run") as git:
            path.mkdir()
            existing = path / "data"
            existing.write_text("Test")
            self.assertEqual(request()[0], 400)
            self.assertEqual(existing.read_text(), "Test")
            git.assert_not_called()
            existing.unlink()
            secret = token_hex(16)
            body["git_url"] = f"https://po-test:{secret}@forgejo.example.org/team/demo.git"
            status, response = request()
            self.assertEqual(status, 400)
            self.assertNotIn(secret, str(response))
            git.assert_not_called()
            body["git_url"] = "https://forgejo.example.org/team/demo.git"
            (path / ".git").mkdir()
            status, response = request()
            self.assertEqual(status, 200)
            self.assertTrue(response["success"])
            self.assertFalse(response["cloned"])
            self.assertEqual(response["repo_path"], str(path))

    def test_concurrent_clone(self):
        path = self.root / "demo"
        start = Barrier(2)
        overlap = Event()

        def clone():
            start.wait(timeout=3)
            return self.agent.ensure_repo_cloned(str(path), "https://forgejo.example.org/team/demo.git")

        def git(*args, **kwargs):
            if not overlap.wait(0.2):
                overlap.set()
            (path / ".git").mkdir(parents=True, exist_ok=True)
            return Mock(returncode=0)

        with patch.object(self.agent.subprocess, "run", side_effect=git) as run, ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(clone) for _ in range(2)]
            self.assertCountEqual([job.result()[1] for job in jobs], [True, False])
            run.assert_called_once()
