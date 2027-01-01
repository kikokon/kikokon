"""TW-806: Token unlesbar oder Adresse gesperrt. Klare Meldung statt HTTP 500, die übrigen Worker arbeiten weiter."""
import json
import os
import secrets
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.ai_assistant import (
    automation, repo_context, router, verify_runs, worker_queue, worker_repair, worker_selection, workers_router,
)
from apps.ai_assistant.models import AgentExecutionRun, VerifyRun, Worker, WorkerQueueEntry
from apps.ai_assistant.models_workers import WorkerAddressNotAllowed, WorkerRepoSetup, WorkerTokenUnreadable
from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.ai_assistant.worker_service import WorkerService
from apps.doctor import health
from apps.doctor.management.commands import doctor_check_db
from apps.projects.models import Project, ProjectThread
from apps.tasks.models import Task
from config.test_client import ApiReader

BROKEN, HEALTHY = "https://broken.example.org", "https://healthy.example.org"
GUIDE = Path(settings.BASE_DIR).parent / "docs/installation/worker.md"


@override_settings(
    WORKER_ALLOWED_URLS=[BROKEN, HEALTHY], WORKER_HOST="", CLI_WORKER_ENABLED=True,
    FORGEJO_BASE_URL="https://git.example.org",
)
class WorkerConfigProblemTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "ADMIN"
        self.client.raise_request_exception = False
        self.key, self.token = secrets.token_hex(24), secrets.token_urlsafe(24)
        self._use_key(self.key)
        self.enterContext(patch.object(router, "close_old_connections"))
        self.background = self.enterContext(patch.object(router, "run_in_background"))
        self.get = self.enterContext(patch("requests.get", side_effect=AssertionError("Netzaufruf")))
        self.post = self.enterContext(patch("requests.post", side_effect=AssertionError("Netzaufruf")))
        self.worker = Worker(
            name="Werkstatt", address=BROKEN, position=1, reachable=True, capabilities=["jobs", "verify"],
            wol_mac="00:00:5e:00:53:01",
        )
        self.worker.set_token(self.token)
        self.worker.save()
        self.project = Project.objects.create(
            name="Test", repo_path="/srv/repos/test", verify_commands="npm test", git_url="https://git.example.org/team/test.git",
        )
        self.task = Task.objects.create(title="Test", project=self.project, refined_at_commit="a" * 40, status="IN_PROGRESS")

    def _use_key(self, key):
        self.enterContext(patch.dict(os.environ, {"KIKOKON_SECRETS_KEY": key, "KIKOKON_SECRETS_KEY_FILE": ""}))

    def _break(self, kind):
        self.enterContext(override_settings(WORKER_ALLOWED_URLS=[HEALTHY] if kind == "Adresse" else [BROKEN, HEALTHY]))
        self.new_key = {"Schlüssel geändert": secrets.token_hex(24), "Schlüssel fehlt": ""}.get(kind, self.key)
        self._use_key(self.new_key)

    def _second(self):
        return Worker.objects.create(
            name="Ersatz", address=HEALTHY, position=2, reachable=True, capabilities=["jobs", "verify"], repo_root="/srv/repos",
        )

    def _assert_clean(self, text):
        for secret in (self.token, self.key, getattr(self, "new_key", ""), self.worker.token_enc, BROKEN,
                       "broken.example.org", self.worker.wol_mac):
            if secret:
                self.assertNotIn(secret, text)

    def _assert_named(self, text, kind):
        self.assertIn("Werkstatt", text)
        self.assertIn({
            "Adresse": "WORKER_ALLOWED_URLS", "Schlüssel fehlt": "KIKOKON_SECRETS_KEY",
            "Schlüssel geändert": "in der Worker-Verwaltung ersetzen",
        }[kind], text)
        self._assert_clean(text)

    def _enqueue(self, **options):
        run = router.start_background_cli_run(**({
            "task": None, "cli": "agy", "prompt": "Prüfen", "timeout_sec": 90, "auto_wake": False, "use_repo_context": False,
            "use_isolated_worktree": False, "cwd": None, "repo_override": None, "actor": "po-test",
        } | options))
        run.refresh_from_db()
        return run

    def test_status_and_models_name_worker_and_remedy(self):
        for kind in ("Schlüssel geändert", "Schlüssel fehlt", "Adresse"):
            for always_on in (False, True):
                Worker.objects.update(always_on=always_on)
                with self.subTest(kind=kind, always_on=always_on):
                    self._break(kind)
                    for path, field in (
                        ("status", "status_detail"), (f"status?worker_id={self.worker.pk}", "status_detail"),
                        ("models?cli=claude", "error"), ("models?cli=claude&refresh=true", "error"),
                        (f"models?cli=claude&worker_id={self.worker.pk}", "error"),
                    ):
                        response = self.client.get(f"/api/v1/ai/worker/{path}")
                        self.assertEqual(response.status_code, 200, (path, response.content))
                        self._assert_named(response.json()[field], kind)
                        self._assert_clean(response.content.decode())
                        if field == "status_detail":
                            self.assertFalse(response.json()["agent_reachable"])

    def test_off_worker_reports_unreadable_token_before_cached_models(self):
        Worker.objects.update(operating_state=Worker.OperatingState.OFF, state_automatic=True)
        cache.set(f"worker_models:{self.worker.pk}:{BROKEN}:claude", {
            "cli": "claude", "models": [{"id": "po-test", "label": "po-test"}],
            "default": "po-test", "supported": True, "error": "",
        })
        self._break("Schlüssel geändert")
        for path, field in (("status?", "status_detail"), ("models?cli=claude&", "error"),
                            ("models?cli=claude&refresh=true&", "error")):
            with self.subTest(path=path):
                response = self.client.get(f"/api/v1/ai/worker/{path}worker_id={self.worker.pk}")
                self.assertEqual(response.status_code, 200)
                self._assert_named(response.json()[field], "Schlüssel geändert")
                if field == "status_detail":
                    self.assertEqual(response.json()["operating_state"], Worker.OperatingState.OFF)

    def test_worker_management_names_the_problem(self):
        for kind in ("Schlüssel geändert", "Schlüssel fehlt", "Adresse"):
            with self.subTest(kind=kind):
                self._break(kind)
                access = secrets.token_urlsafe()
                with override_settings(
                    KIKOKON_API_TOKEN=access, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="po-test",
                ):
                    rows = self.client.get("/api/v1/workers", headers={"Authorization": f"Bearer {access}"}).json()
                self._assert_named(rows[0]["access_refusal"], kind)

    def test_stored_answer_does_not_contradict_the_problem(self):
        """Der Stand der letzten Abfrage kann älter sein als die Störung (TW-857)."""
        access = secrets.token_urlsafe()
        for stored in ({"reachable": True, "token_rejected": False}, {"reachable": False, "token_rejected": True}):
            for kind in ("Schlüssel geändert", "Adresse"):
                with self.subTest(stored=stored, kind=kind):
                    self._break("Nichts")
                    Worker.objects.update(**stored)
                    for expected in (stored, {"reachable": False, "token_rejected": False}):
                        with override_settings(
                            KIKOKON_API_TOKEN=access, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="po-test",
                        ):
                            headers = {"Authorization": f"Bearer {access}"}
                            row = self.client.get("/api/v1/workers", headers=headers).json()[0]
                            card = self.client.get("/api/v1/automation/overview", headers=headers).json()["workers"][0]
                        for shown in (row, card):
                            self.assertEqual({key: shown[key] for key in expected}, expected)
                        self._break(kind)

    def test_health_and_doctor_agree(self):
        self.enterContext(patch.object(health.connections, "close_all"))
        for always_on in (True, False):
            for kind in ("Schlüssel geändert", "Adresse"):
                with self.subTest(kind=kind, always_on=always_on):
                    self._break("Nichts")
                    Worker.objects.update(always_on=always_on, reachable=True, token_rejected=False)
                    self._break(kind)
                    for rejected in (False, True):
                        Worker.objects.update(token_rejected=rejected)
                        states = health._worker_states()
                        online = health._probe_worker_online(states)
                        self.assertIs(online, False)
                        self.assertEqual(health._worker_counts(states, online), {
                            "workers_configured": 1, "workers_reachable": 0, "workers_sleeping": 0,
                            "workers_token_rejected": 0,
                        })
                        found = doctor_check_db.worker_status()
                        self.assertEqual((found["meldung"], found["stufe"], found["runbook"]),
                                         ("Worker nicht erreichbar", "nicht_pruefbar", "konfiguration"))
                        self.assertNotIn("token_rejected", found)

    def test_replacing_the_token_repairs_the_worker(self):
        self._break("Schlüssel geändert")
        self.assertTrue(self.worker.config_problem)
        self.worker.set_token("neues-testtoken")
        self.worker.save()
        self.assertEqual(self.worker.config_problem, "")
        self.assertEqual(WorkerService().auth_headers()["Authorization"], "Bearer neues-testtoken")

    def test_other_routes_answer_without_server_error(self):
        for kind in ("Schlüssel geändert", "Adresse"):
            self._break(kind)
            for path, field in (
                (f"tasks/{self.task.pk}/freshness", "message"), (f"ai/worker/worktree/{self.task.pk}", "message"),
                (f"ai/worker/repo-health?project_id={self.project.pk}", "message"),
            ):
                with self.subTest(kind=kind, path=path):
                    response = self.client.get(f"/api/v1/{path}")
                    self.assertEqual(response.status_code, 200, response.content)
                    self._assert_named(response.json()[field], kind)
            with self.subTest(kind=kind, path="unbehandelt"):
                response = self.client.post(f"/api/v1/ai/worker/worktree/{self.task.pk}/approve", "{}", "application/json")
                self.assertNotEqual(response.status_code, 500, response.content)
                self._assert_clean(response.content.decode())

    def test_freshness_does_not_show_the_address_of_an_unreachable_worker(self):
        self.post.side_effect = requests.ConnectionError(f"Verbindung zu {BROKEN} abgelehnt")
        with patch.object(WorkerService, "display_status", return_value={"is_awake": True}):
            message = self.client.get(f"/api/v1/tasks/{self.task.pk}/freshness").json()["message"]
        self.assertIn("Worker nicht erreichbar", message)
        self._assert_clean(message)

    def test_run_waits_and_names_the_problem(self):
        for kind in ("Schlüssel geändert", "Schlüssel fehlt", "Adresse"):
            with self.subTest(kind=kind):
                # Der Schlüssel schützt auch die Startangaben, deshalb erst danach stören
                run = self._enqueue() if kind == "Adresse" else None
                self._break(kind)
                if run is None:
                    run = AgentExecutionRun.objects.create(status="PENDING")
                    WorkerQueueEntry.objects.create(run=run, start_parameters_enc="test")
                else:
                    WorkerQueueEntry.objects.filter(run=run).update(state="WAITING", worker=None)
                    AgentExecutionRun.objects.filter(pk=run.pk).update(worker=None)
                worker_queue.dispatch()
                run.refresh_from_db()
                self.assertEqual(run.status, "PENDING")
                self._assert_named(run.summary, kind)

    def test_run_names_blocked_address_and_closed_worker(self):
        other = self._second()
        Worker.objects.filter(pk=other.pk).update(operating_state=Worker.OperatingState.OFF)
        self._break("Adresse")
        run = AgentExecutionRun.objects.create(status="PENDING")
        WorkerQueueEntry.objects.create(run=run, start_parameters_enc="test")
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        self.assertIn("Ersatz ist absichtlich ausgeschaltet", run.summary)
        self._assert_named(run.summary, "Adresse")

    def test_direct_and_special_calls_name_blocked_address_and_closed_worker(self):
        other = self._second()
        Worker.objects.filter(pk=other.pk).update(operating_state=Worker.OperatingState.OFF)
        self._break("Adresse")
        with self.subTest(call="cli"):
            result = WorkerService().execute_cli(cli="claude", prompt="Test", timeout_sec=10)
            self.assertIn("Ersatz ist absichtlich ausgeschaltet", result["error"])
            self._assert_named(result["error"], "Adresse")
        with self.subTest(call="preview"):
            with self.assertRaises(worker_selection.SpecialWorkerError) as caught:
                worker_selection.special_worker("preview")
            self.assertIn("Ersatz ist absichtlich ausgeschaltet", str(caught.exception))
            self._assert_named(str(caught.exception), "Adresse")

    def test_direct_run_fails_with_the_reason(self):
        for kind in ("Schlüssel geändert", "Adresse"):
            with self.subTest(kind=kind):
                client = WorkerService()
                self._break(kind)
                result = client.execute_cli(cli="claude", prompt="Test", timeout_sec=10)
                self.assertFalse(result["success"])
                self._assert_named(result["error"], kind)

    def test_profile_check_does_not_need_the_worker(self):
        self._break("Adresse")
        self.assertTrue(automation.validate_profile("")[1])
        self.assertTrue(automation.profile_name(""))

    def test_verify_run_names_the_problem(self):
        for kind in ("Schlüssel geändert", "Adresse"):
            with self.subTest(kind=kind):
                self._break(kind)
                run = VerifyRun.objects.create(task=self.task, head_sha="a" * 40, commands="npm test", job_id=secrets.token_hex(8))
                verify_runs._execute(run.pk)
                run.refresh_from_db()
                self.assertEqual(run.state, "FAILED")
                self._assert_named(run.error, kind)
                state = verify_runs.evidence_state(self.task, "b" * 40, "none")
                self.assertNotEqual(state["state"], "passed")

    def test_running_job_keeps_its_slot_and_names_the_problem(self):
        run = AgentExecutionRun.objects.create(status="PENDING", worker=self.worker, worker_job_id="job-1")
        self._break("Schlüssel fehlt")
        self.assertIsNone(worker_repair.probe_job(run))
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        self._assert_named(run.steps[-1]["detail"], "Schlüssel fehlt")

    def _job_during_outage(self, kind, *, ends=True):
        """Der Job läuft, dann ist die Konfiguration gestört. Liefert Uhr und Antworten für die Abfrageschleife."""
        clock = SimpleNamespace(now=0.0, sleeps=0)

        def sleep(seconds):
            clock.now += seconds
            clock.sleeps += 1
            if clock.sleeps == 1:
                self._break(kind)
            elif clock.sleeps == 4 and ends:
                self._use_key(self.key)
                self.enterContext(override_settings(WORKER_ALLOWED_URLS=[BROKEN, HEALTHY]))

        def reply(*args, **kwargs):
            done = {"state": "DONE", "success": False, "error": "Testende"} if clock.sleeps else {"state": "RUNNING"}
            return Mock(status_code=200, json=lambda: done)

        self.get.side_effect = reply
        self.enterContext(patch("apps.ai_assistant.worker_service.time", SimpleNamespace(
            monotonic=lambda: clock.now, sleep=sleep, time=lambda: clock.now)))
        return clock

    def test_running_job_survives_a_short_problem(self):
        for kind in ("Schlüssel fehlt", "Schlüssel geändert", "Adresse"):
            with self.subTest(kind=kind):
                clock = self._job_during_outage(kind)
                data = WorkerService(self.worker).wait_for_job("job-1", 600)
                self.assertEqual((data["state"], data.get("error"), clock.sleeps), ("DONE", "Testende", 4))
                self.assertNotIn("unconfirmed", data)

    def test_running_job_stays_open_after_a_long_problem(self):
        for kind in ("Schlüssel fehlt", "Adresse"):
            with self.subTest(kind=kind), patch.object(WorkerService, "send_magic_packet") as wake:
                self._use_key(self.key)
                self.enterContext(override_settings(WORKER_ALLOWED_URLS=[BROKEN, HEALTHY]))
                self._job_during_outage(kind, ends=False)
                data = WorkerService(self.worker).wait_for_job("job-1", 600)
                self.assertIs(data["unconfirmed"], True)
                self._assert_named(data["error"], kind)
                wake.assert_not_called()

    def test_verify_run_stays_open_during_a_problem(self):
        for ends, state in ((True, "FAILED"), (False, "RUNNING")):
            with self.subTest(ends=ends):
                self._use_key(self.key)
                Worker.objects.update(repo_root="/srv/repos")
                execution = AgentExecutionRun.objects.create(
                    task=self.task, status="PENDING", worker=self.worker, started_at=timezone.now())
                run = VerifyRun.objects.create(
                    task=self.task, head_sha="a" * 40, commands="npm test", job_id=secrets.token_hex(8),
                    execution_run=execution, worktree_path="/srv/repos/.kikokon-worktrees/test-tw-1",
                )
                self._job_during_outage("Schlüssel fehlt", ends=ends)
                with (
                    patch.object(worker_queue, "start_assigned", return_value=True),
                    patch.object(worker_queue, "ready_for_start", return_value={
                        "is_awake": True, "agent_reachable": True, "capabilities": ["jobs", "verify"]}),
                    patch.object(WorkerService, "start_job", return_value={"state": "RUNNING"}),
                ):
                    verify_runs._execute(run.pk)
                run.refresh_from_db()
                execution.refresh_from_db()
                self.assertEqual(run.state, state, run.error)
                self.assertEqual(execution.status, "FAILED" if ends else "PENDING")
                if ends:
                    self.assertEqual(run.error, "Testende")
                else:
                    self._assert_named(execution.steps[-1]["detail"], "Schlüssel fehlt")

    def test_older_run_without_queue_entry_stays_open_when_resumed(self):
        run = AgentExecutionRun.objects.create(
            status="PENDING", worker=self.worker, worker_job_id="job-1", started_at=timezone.now())
        self._break("Adresse")
        router._resume_run_async(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING", run.summary)
        self._assert_named(run.steps[-1]["detail"], "Adresse")

    def test_overdue_run_can_be_cancelled(self):
        for kind in ("Schlüssel fehlt", "Adresse"):
            with self.subTest(kind=kind):
                run = AgentExecutionRun.objects.create(
                    status="PENDING", worker=self.worker, worker_job_id="job-1", started_at=timezone.now())
                self._break(kind)
                with self.assertRaises(HttpError) as caught:
                    router.cancel_run(run, "po-test")
                self._assert_named(str(caught.exception), kind)
                run.started_at -= timedelta(days=2)
                run.save(update_fields=["started_at"])
                self.assertTrue(router.cancel_run(run, "po-test")["cancelled"])

    def test_never_checked_worker_names_the_address(self):
        self._break("Adresse")
        for reachable in (None, False):
            for others in (False, True):
                with self.subTest(reachable=reachable, others=others):
                    Worker.objects.exclude(pk=self.worker.pk).delete()
                    Worker.objects.update(reachable=reachable, capabilities=[], status_checked_at=None)
                    if others:  # gesund, aber ohne die nötige Fähigkeit
                        self._second()
                        Worker.objects.filter(name="Ersatz").update(status_checked_at=timezone.now())
                    entry = WorkerQueueEntry(
                        project_id=self.project.pk, required_capability="read_only", run=AgentExecutionRun(task=None))
                    workers = list(Worker.objects.prefetch_related("projects"))
                    slots = worker_selection.free_slots(workers)
                    worker, reason = worker_selection.selection(entry, workers, slots)
                    self.assertIsNone(worker)
                    self._assert_named(reason, "Adresse")
        Worker.objects.filter(name="Ersatz").update(capabilities=["read_only"])
        workers = list(Worker.objects.prefetch_related("projects"))
        self.assertEqual(worker_selection.selection(entry, workers, slots)[0].name, "Ersatz")

    def test_other_worker_takes_over(self):
        second = self._second()
        for kind in ("Schlüssel geändert", "Adresse"):
            with self.subTest(kind=kind):
                self._break(kind)
                run = self._enqueue()
                self.assertEqual((run.worker, run.queue_entry.state), (second, "ASSIGNED"))
                AgentExecutionRun.objects.filter(pk=run.pk).update(status="SUCCESS")
                with patch.object(WorkerService, "_run_cli", autospec=True, return_value={"success": True}) as run_cli:
                    result = WorkerService().execute_cli(
                        cli="claude", prompt="Test", timeout_sec=10, cwd="/srv/repos/test", project=self.project,
                    )
                self.assertTrue(result["success"], result)
                client, options = run_cli.call_args.args[0], run_cli.call_args.kwargs
                self.assertEqual(client.worker, second)
                self.assertTrue(options["cwd"].startswith("/srv/repos/"))
                self.assertTrue(automation.validate_profile("")[1])

    def test_repo_context_and_repo_setup_name_the_problem(self):
        Worker.objects.update(repo_root="/srv/repos")
        for kind in ("Schlüssel geändert", "Adresse"):
            with self.subTest(kind=kind):
                self._break(kind)
                thread = ProjectThread(project=self.project, title="Test")
                self._assert_named(repo_context.build_concept_repo_context(thread, "Test"), kind)
                self._assert_named(thread.repo_unavailable, kind)
                started = timezone.now()
                setup, _ = WorkerRepoSetup.objects.update_or_create(
                    worker=self.worker, project=self.project,
                    defaults={"status": "RUNNING", "message": "", "started_at": started},
                )
                with patch.object(workers_router, "close_old_connections"):
                    workers_router._run_setup(setup.pk, started)
                setup.refresh_from_db()
                self.assertEqual(setup.status, "FAILED")
                self._assert_named(setup.message, kind)

    def test_status_polling_continues_with_the_next_worker(self):
        second = self._second()
        Worker.objects.update(reachable=False)
        run = AgentExecutionRun.objects.create(status="PENDING")
        WorkerQueueEntry.objects.create(run=run, start_parameters_enc="test")
        for kind in ("Schlüssel geändert", "Adresse"):
            with self.subTest(kind=kind):
                self._break(kind)
                with patch.object(WorkerService, "_request", autospec=True, side_effect=ValueError) as request:
                    worker_repair.refresh_waiters()
                self.assertIn(second.pk, [call.args[0].worker_id for call in request.call_args_list])

    def test_special_calls_use_the_next_worker(self):
        second = self._second()
        Worker.objects.update(capabilities=["preview"])
        for kind in ("Schlüssel geändert", "Adresse"):
            with self.subTest(kind=kind):
                self._break(kind)
                with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "capabilities": ["preview"]}):
                    client, _ = worker_selection.special_worker("preview")
                    self.assertEqual(client.worker, second)
                    preview = TaskWorktreeService()._direct_preview_worker(None, None, None)
                    self.assertEqual(preview.worker, second)
                    with self.assertRaises(worker_selection.SpecialWorkerError) as error:
                        worker_selection.special_worker("preview", bound=self.worker)
                self._assert_named(str(error.exception), kind)

    def test_logs_contain_no_secrets(self):
        for kind, expected in (("Schlüssel geändert", WorkerTokenUnreadable), ("Adresse", WorkerAddressNotAllowed)):
            with self.subTest(kind=kind):
                client = WorkerService(self.worker)
                run = AgentExecutionRun.objects.create(title="T", status="PENDING")
                self._break(kind)
                with self.assertLogs(level="WARNING") as logs:
                    if kind != "Adresse":
                        client.get_status()
                    router._fail_run(run.pk, "claude", expected("Meldung"))
                    with self.assertRaises(expected) as error:
                        client.auth_headers()
                    self.client.post("/api/v1/ai/worker/wake", "{}", "application/json")
                self._assert_named(str(error.exception), kind)
                self._assert_clean("\n".join(logs.output))

    def test_disturbed_worker_is_not_woken(self):
        for kind in ("Schlüssel fehlt", "Adresse"):
            for always_on in (False, True):
                with self.subTest(kind=kind, always_on=always_on), patch.object(WorkerService, "send_magic_packet") as send, \
                        patch("apps.ai_assistant.worker_service.time.sleep") as sleep:
                    self._break(kind)
                    Worker.objects.update(always_on=always_on, operating_state="DRAINING")
                    response = self.client.post("/api/v1/ai/worker/wake", "{}", "application/json")
                    self.assertEqual(response.status_code, 409 if always_on else 200, response.content)
                    if not always_on:
                        self.assertFalse(response.json()["success"])
                        self.assertEqual(response.json()["status"]["operating_state"], "DRAINING")
                        self._assert_named(response.json()["message"], kind)
                        self._assert_clean(response.content.decode())
                    self.assertIs(WorkerService().wake()["status"]["always_on"], always_on)
                    send.assert_not_called()
                    sleep.assert_not_called()

    def test_unhandled_problem_is_no_server_error(self):
        self._break("Adresse")
        with patch.object(WorkerService, "wake", side_effect=lambda **options: WorkerService(self.worker)):
            response = self.client.post("/api/v1/ai/worker/wake", "{}", "application/json")
        self.assertEqual(response.status_code, 503, response.content)
        self._assert_named(json.loads(response.content)["detail"], "Adresse")

    @skipUnless(GUIDE.is_file(), "Anleitung nicht im Paket")
    def test_guide_explains_the_token_change(self):
        guide = " ".join(GUIDE.read_text(encoding="utf-8").split())
        self.assertIn("## Token wechseln", guide)
        self.assertIn("wirkt ein neues `WORKER_TOKEN` im Stack nicht mehr", guide)
        self.assertIn("gilt nur für den zuerst angelegten Worker", guide)
        self.assertIn("Jeder weitere Worker braucht ein eigenes Token", guide)
        self.assertIn("Worker-Verwaltung", guide)
