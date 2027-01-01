"""Profil „organisation“: Worker nur mit API-Schlüssel oder Gateway (TW-820)."""
from datetime import timedelta
from secrets import token_bytes, token_urlsafe
from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.projects import secret_box
from apps.projects.models import Project
from apps.tasks.models import Task
from config.test_client import ApiReader

from . import router, worker_queue, worker_repair, worker_scaling, worker_selection
from .models import AgentExecutionRun, RetiredWorktree, Worker, WorkerQueueEntry
from .repo_context import build_concept_repo_context
from .sandbox_service import TaskWorktreeService, worker_for_worktree
from .worker_service import WorkerService
from .tests_worker_queue import QueueSetup

ADDRESS = "https://example.org"
OTHER = "https://other.example.org"
AUTH_INFO = "Abo-Token des Betreibers"
# Wie worker/src/http.rs: ohne und mit KIKOKON_WORKER_CLAUDE_TOKEN
API_KEY = {
    "capabilities": ["jobs", "opencode"], "claude_installed": True, "claude_authenticated": False, "claude_auth_info": "",
    "codex_installed": False, "agy_installed": False, "gemini_installed": False,
}
SUBSCRIPTION = {**API_KEY, "claude_authenticated": True, "claude_auth_info": AUTH_INFO}
# Python-Agent mit Abfrage, die noch läuft, sowie mit CLIs ohne Angabe zur Anmeldung
UNCLEAR = (
    {"capabilities": ["jobs", "opencode"]},
    {**API_KEY, "claude_auth_info": "wird geprüft"},
    {**API_KEY, "codex_installed": True},
    {**API_KEY, "agy_installed": True},
    {**API_KEY, "gemini_installed": True, "gemini_authenticated": False},
)


class AccessSetup:
    status = SUBSCRIPTION
    profile = "organisation"

    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(
            KIKOKON_PROFILE=self.profile, CLI_WORKER_ENABLED=True, WORKER_ALLOWED_URLS=[ADDRESS, OTHER],
        ))
        self.enterContext(patch.object(secret_box, "_load_keys", return_value=[token_bytes(32)]))
        self.calls = []
        self.statuses = {}
        self.asleep = set()
        case = self

        def request(client, method, path, **kwargs):
            case.calls.append((path, client.base_url))
            if client.base_url in case.asleep:
                raise requests.RequestException("Worker nicht erreichbar")
            if path == "/status":
                return 200, dict(case.statuses.get(client.base_url, case.status))
            return 200, {"state": "DONE", "success": True, "output": "ok"}

        self.enterContext(patch.object(WorkerService, "_request", request))
        self.enterContext(patch.object(WorkerService, "resolve_cli_profile", return_value=(None, "opencode", None)))
        self.wake = self.enterContext(patch.object(WorkerService, "wake", return_value={"is_awake": False}))

    def jobs(self):
        return [address for path, address in self.calls if path == "/jobs"]


class DirectCallTests(AccessSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.worker = Worker.objects.create(name="A", address=ADDRESS)

    def execute(self):
        return WorkerService().execute_cli(cli="opencode", prompt="Hallo")

    def assert_refused(self, result, reason):
        self.assertFalse(result["success"])
        for text in ("organisation", reason, "API-Schlüssel"):
            self.assertIn(text, result["error"])
        self.assertNotIn(AUTH_INFO, result["error"])
        self.assertEqual(self.jobs(), [])

    def test_subscription_starts_no_run(self):
        self.assert_refused(self.execute(), "Abo")
        self.worker.refresh_from_db()
        self.assertIn("Abo", self.worker.access_refusal)

    def test_api_key_runs(self):
        self.status = API_KEY
        self.assertTrue(self.execute()["success"])
        self.assertEqual(self.jobs(), [ADDRESS])

    def test_unclear_access_starts_no_run(self):
        for status in UNCLEAR:
            with self.subTest(status=status):
                self.status = status
                self.assert_refused(self.execute(), "nicht feststellbar")

    def test_other_profiles_are_unchanged(self):
        for profile in ("entwicklung", "heimserver"):
            for status in (SUBSCRIPTION, UNCLEAR[0]):
                with self.subTest(profile=profile), self.settings(KIKOKON_PROFILE=profile):
                    self.calls.clear()
                    self.status = status
                    self.assertTrue(self.execute()["success"])
                    self.assertEqual(self.jobs(), [ADDRESS])
                    self.worker.refresh_from_db()
                    self.assertEqual(self.worker.access_refusal, "")

    def test_sleeping_unchecked_worker_is_woken(self):
        self.asleep = {ADDRESS}
        self.execute()
        self.wake.assert_called_once()

    def test_sleeping_rejected_worker_is_not_woken_again(self):
        self.execute()
        self.asleep = {ADDRESS}
        self.assert_refused(self.execute(), "Abo")
        self.wake.assert_not_called()

    def test_changed_access_is_noticed_on_awake_worker(self):
        self.execute()
        self.status = API_KEY
        self.assertTrue(self.execute()["success"])

    def test_other_worker_takes_over(self):
        Worker.objects.create(name="B", address=OTHER, position=1)
        self.statuses[OTHER] = API_KEY
        self.execute()
        self.assertTrue(self.execute()["success"])
        self.assertEqual(self.jobs(), [OTHER])

    def test_health_answers(self):
        self.execute()
        self.assertEqual(self.client.get("/api/v1/health").status_code, 200)


class QueueTests(AccessSetup, QueueSetup, TestCase):
    def run_background(self):
        while self.background.call_args:
            function, *args = self.background.call_args.args
            options = self.background.call_args.kwargs
            self.background.reset_mock()
            function(*args, **options)

    def start(self):
        return self.enqueue("Frage", cli="opencode", auto_wake=True)

    def test_checked_subscription_worker_holds_run_with_reason(self):
        WorkerService(self.worker).get_status()
        run = self.start()
        self.background.assert_not_called()
        WorkerQueueEntry.objects.update(arrived_at=timezone.now() - timedelta(days=2))
        worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        self.assertIn("Abo", run.summary)
        self.assertEqual(self.jobs(), [])
        self.wake.assert_not_called()

    def test_waiting_run_starts_after_login_was_removed(self):
        WorkerService(self.worker).get_status()
        run = self.start()
        self.status = API_KEY
        worker_queue.tick()
        self.run_background()
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS", run.summary)

    def test_unchecked_worker_is_checked_before_start(self):
        run = self.start()
        self.run_background()
        worker_queue.tick()
        run.refresh_from_db()
        self.assertNotEqual(run.status, "SUCCESS")
        self.assertIn("Abo", run.summary)
        self.assertEqual(self.jobs(), [])
        self.wake.assert_not_called()

    def test_verify_run_passes_ready_for_start(self):
        run = self.start()
        WorkerQueueEntry.objects.filter(run=run).update(required_capability="verify")
        self.status = {**SUBSCRIPTION, "capabilities": ["jobs", "verify"]}
        run = AgentExecutionRun.objects.select_related("queue_entry", "worker").get(pk=run.pk)
        self.assertIsNotNone(worker_queue.ready_for_start(run, WorkerService(run.worker)))

    def test_outdated_result_defers_instead_of_failing(self):
        for label, status in (("Stand veraltet", API_KEY), ("nie geprüft", None)):
            with self.subTest(label):
                Worker.objects.update(access_state="", status_checked_at=None, reachable=None)
                if status:
                    self.status = status
                    WorkerService(self.worker).get_status()
                self.status = SUBSCRIPTION
                run = self.start()
                with patch.object(router, "_update_busy_run"):
                    self.run_background()
                run.refresh_from_db()
                self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"), run.summary)
                self.assertIn("speichern", run.summary)
                self.assertEqual(self.jobs(), [])
                AgentExecutionRun.objects.update(status="SUCCESS")
                WorkerQueueEntry.objects.all().delete()

    def test_verify_runs_do_not_depend_on_access(self):
        self.worker.access_state = "SUBSCRIPTION"
        for capability, accepted in (("verify", True), ("", False)):
            entry = WorkerQueueEntry(required_capability=capability)
            self.assertEqual(worker_selection.accepts_entry(self.worker, entry), accepted)

    def test_profile_test_names_reason(self):
        WorkerService(self.worker).get_status()
        with patch.object(router, "start_background_cli_run") as start, \
                patch.object(WorkerService, "resolve_cli_profile", return_value=({"id": "p"}, "opencode", None)):
            token = token_urlsafe()
            with self.settings(KIKOKON_API_TOKEN=token, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="po-test"):
                result = self.client.post(
                    "/api/v1/ai/worker/profiles/p/test", "{}", "application/json", HTTP_AUTHORIZATION=f"Bearer {token}",
                ).json()
        self.assertFalse(result["success"])
        self.assertIn("Abo", result["error"])
        start.assert_not_called()


@override_settings(FORGEJO_BASE_URL=ADDRESS)
class BoundRunTests(AccessSetup, QueueSetup, TestCase):
    client_class = ApiReader

    def setUp(self):
        super().setUp()
        Worker.objects.filter(pk=self.worker.pk).update(reachable=True, access_state="SUBSCRIPTION")
        self.other = Worker.objects.create(
            name="B", address=OTHER, position=1, reachable=True, repo_root="/data", capabilities=["jobs", "opencode"],
        )
        self.statuses[OTHER] = API_KEY
        self.enterContext(patch.object(router, "_ensure_task_ready_for_ai_implementation"))
        project = Project.objects.create(name="P", repo_path="/data/repo", git_url=f"{ADDRESS}/team/repo.git")
        self.task = Task.objects.create(title="T", project=project, status="IN_PROGRESS")
        worker_queue.bind_task(self.task, self.worker)
        self.run = self.enqueue(
            "Aufgabe", task=self.task, cli="opencode", auto_wake=True, use_repo_context=True,
            use_isolated_worktree=True, repo_override=project.repo_path,
        )

    def test_bound_run_waits_with_reason(self):
        worker_queue.tick()
        self.run.refresh_from_db()
        self.assertEqual((self.run.status, self.run.queue_entry.worker_id), ("PENDING", self.worker.pk))
        for text in ("Worker A", "speichern"):
            self.assertIn(text, self.run.summary)
        self.background.assert_not_called()

    def test_bound_run_can_restart_on_other_worker(self):
        waiting = self.client.get("/api/v1/automation/overview", role="PRODUCT_OWNER").json()["queue"]["waiting"]
        self.assertTrue(waiting[0]["can_restart"])
        with patch("apps.tasks.services_forgejo.get_branch_head", return_value="a" * 40):
            result = worker_repair.restart(self.run.pk, "po-test")
        self.assertEqual(result["worker_id"], self.other.pk)
        self.assertEqual(worker_for_worktree(self.task), self.other)
        self.assertEqual(RetiredWorktree.objects.get().worker, self.worker)


@override_settings(FORGEJO_BASE_URL=ADDRESS)
class SynchronousCallTests(AccessSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.auth = token_urlsafe()
        self.enterContext(override_settings(
            KIKOKON_API_TOKEN=self.auth, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="po-test",
        ))
        self.enterContext(patch.object(router, "_ensure_task_ready_for_ai_implementation"))
        self.worker = Worker.objects.create(name="A", address=ADDRESS, reachable=True)
        project = Project.objects.create(name="P", repo_path="/data/repo", git_url=f"{ADDRESS}/team/repo.git")
        self.task = Task.objects.create(title="T", project=project, status="IN_PROGRESS")
        self.prepared = []
        case = self

        def prepare(service, task, **kwargs):
            case.prepared.append(service.worker.name if service.worker else "A")
            return {"supported": True, "exists": True, "worktree_path": "/data/repo/.worktrees/t"}

        self.enterContext(patch.object(TaskWorktreeService, "prepare_worktree", prepare))
        self.enterContext(patch.object(TaskWorktreeService, "get_worktree_status", return_value={}))

    def call(self):
        return self.client.post(
            "/api/v1/ai/worker/execute",
            {"cli": "opencode", "prompt": "Frage", "task_id": str(self.task.pk), "use_repo_context": True},
            "application/json", HTTP_AUTHORIZATION=f"Bearer {self.auth}",
        )

    def test_rejected_first_worker_is_skipped_before_preparation(self):
        Worker.objects.filter(pk=self.worker.pk).update(access_state="SUBSCRIPTION")
        Worker.objects.create(name="B", address=OTHER, position=1, reachable=True, repo_root="/data")
        self.statuses[OTHER] = API_KEY
        response = self.call()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((self.prepared, self.jobs()), (["B"], [OTHER]))

    def test_rejected_only_worker_prepares_nothing(self):
        for state in ("", "SUBSCRIPTION"):
            with self.subTest(state=state):
                Worker.objects.update(access_state=state)
                response = self.call()
                self.assertEqual(response.status_code, 409, response.content)
                self.assertIn("Abo", response.json()["detail"])
                self.assertEqual((self.prepared, self.jobs()), ([], []))


class LegacyHostTests(AccessSetup, TestCase):
    """WORKER_HOST ohne Eintrag in der Worker-Verwaltung."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict("os.environ", {"WORKER_HOST": "example.org", "WORKER_PORT": "8099"}))
        self.enterContext(override_settings(WORKER_ALLOWED_URLS=["http://example.org:8099"]))

    def test_access_is_checked_before_each_run(self):
        result = WorkerService().execute_cli(cli="opencode", prompt="Hallo")
        self.assertIn("Abo", result["error"])
        self.assertEqual(self.jobs(), [])
        self.status = API_KEY
        self.assertTrue(WorkerService().execute_cli(cli="opencode", prompt="Hallo")["success"])
        self.assertEqual(self.jobs(), ["http://example.org:8099"])


class ScalingTests(AccessSetup, TestCase):
    def test_saving_reconfigured_switched_off_worker_brings_it_back(self):
        from apps.system_settings.models import SystemSettings

        worker = Worker.objects.create(
            name="A", address=ADDRESS, operating_state="OFF", state_automatic=True, access_state="UNKNOWN",
            capabilities=["jobs"],
        )
        run = AgentExecutionRun.objects.create(status="PENDING", phase="WARTET")
        WorkerQueueEntry.objects.create(run=run)
        config = SystemSettings.get_solo()
        config.worker_scaling_enabled = True
        config.worker_scaling_min, config.worker_scaling_max = 0, 1
        plan = worker_scaling._plan(config)
        self.assertEqual(plan.on, set())
        self.assertIn("speichern", " ".join(plan.warnings))
        token = token_urlsafe()
        with self.settings(KIKOKON_API_TOKEN=token, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="po-test"):
            response = self.client.patch(
                f"/api/v1/workers/{worker.pk}", {}, "application/json", HTTP_AUTHORIZATION=f"Bearer {token}",
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(worker_scaling._plan(config).on, {worker.pk})

    def test_health_operations_answers_with_rejected_worker(self):
        Worker.objects.create(name="A", address=ADDRESS, reachable=True, access_state="SUBSCRIPTION")
        AgentExecutionRun.objects.create(status="PENDING", phase="WARTET")
        WorkerQueueEntry.objects.create(run=AgentExecutionRun.objects.get())
        response = self.client.get("/api/v1/health/operations")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["workers_configured"], 1)

    def test_rejected_worker_is_not_switched_on_for_waiting_run(self):
        from apps.system_settings.models import SystemSettings

        Worker.objects.create(
            name="A", address=ADDRESS, operating_state="OFF", state_automatic=True, access_state="SUBSCRIPTION",
            capabilities=["jobs"],
        )
        run = AgentExecutionRun.objects.create(status="PENDING", phase="WARTET")
        WorkerQueueEntry.objects.create(run=run)
        config = SystemSettings.get_solo()
        config.worker_scaling_enabled = True
        config.worker_scaling_min, config.worker_scaling_max = 0, 1
        plan = worker_scaling._plan(config)
        self.assertEqual(plan.on, set())
        self.assertIn("Abo", " ".join(plan.warnings))


class ManagementTests(AccessSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.auth = token_urlsafe()
        self.enterContext(override_settings(
            KIKOKON_API_TOKEN=self.auth, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="po-test",
        ))

    def api(self, method, path="", data=None):
        import json

        response = self.client.generic(
            method, "/api/v1/workers" + path, json.dumps(data) if data is not None else "",
            content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.auth}",
        )
        self.assertLess(response.status_code, 300, response.content)
        return response.json()

    def test_create_checks_and_list_shows_reason(self):
        created = self.api("POST", data={"name": "A", "address": ADDRESS})
        self.assertIn("Abo", created["access_refusal"])
        self.assertIn("Abo", self.api("GET")[0]["access_refusal"])
        self.wake.assert_not_called()

    def test_save_checks_again(self):
        created = self.api("POST", data={"name": "A", "address": ADDRESS})
        self.asleep = {ADDRESS}
        self.assertEqual(self.api("PATCH", f"/{created['id']}", {"max_parallel": 2})["access_refusal"], "")
        self.wake.assert_not_called()

    def test_new_token_discards_old_result(self):
        created = self.api("POST", data={"name": "A", "address": ADDRESS})
        self.asleep = {ADDRESS}
        result = self.api("PUT", f"/{created['id']}/token", {"token": token_urlsafe()})
        self.assertEqual(result["access_refusal"], "")

    def test_worker_deleted_during_probe_is_no_server_error(self):
        worker = Worker.objects.create(name="A", address=ADDRESS)

        def delete(client, **kwargs):
            Worker.objects.all().delete()
            return {}

        with patch.object(WorkerService, "get_status", delete):
            response = self.client.patch(
                f"/api/v1/workers/{worker.pk}", {"max_parallel": 2}, "application/json",
                HTTP_AUTHORIZATION=f"Bearer {self.auth}",
            )
        self.assertEqual(response.status_code, 404, response.content)

    def test_other_profile_neither_probes_nor_rejects(self):
        with self.settings(KIKOKON_PROFILE="heimserver"):
            created = self.api("POST", data={"name": "A", "address": ADDRESS})
        self.assertEqual((created["access_refusal"], self.calls), ("", []))


class ConceptRoundTests(AccessSetup, TestCase):
    def test_round_is_not_bound_to_rejected_worker(self):
        Worker.objects.create(name="A", address=ADDRESS, access_state="SUBSCRIPTION")
        other = Worker.objects.create(name="B", address=OTHER, position=1, repo_root="/data")
        self.statuses[OTHER] = API_KEY
        project = Project.objects.create(name="P", repo_path="/data/repo", git_url=f"{ADDRESS}/team/repo.git")
        thread = SimpleNamespace(project=project)
        with self.settings(FORGEJO_BASE_URL=ADDRESS):
            build_concept_repo_context(thread, "Frage")
        self.assertEqual(thread.repo_context_worker, other)
