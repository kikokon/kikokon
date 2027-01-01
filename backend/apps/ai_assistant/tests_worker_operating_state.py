"""TW-766: Worker leeren und absichtlich ausschalten."""
import json
import secrets
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

import requests
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.doctor import health
from apps.doctor.management.commands.doctor_check_db import worker_status
from apps.projects.code_map import _scan_via_worker
from apps.projects.models import Project, ProjectThread
from apps.tasks.models import Task
from config import write_protection

from . import automation, automation_overview, repo_context, router, verify_runs, worker_queue, worker_repair, worker_selection
from .models import AgentExecutionRun, AutomationRun, TaskWorkerBinding, Worker, WorkerQueueEntry
from .models_workers import WorkerDirectRun, WorkerRepoSetup
from .worker_service import WorkerService

ADDRESS_A = "https://a.example.org"
ADDRESS_B = "https://b.example.org"
MAC = "02:00:00:00:00:01"
ACTIVE, DRAINING, OFF = Worker.OperatingState.values
WAITING, ASSIGNED = WorkerQueueEntry.State.WAITING, WorkerQueueEntry.State.ASSIGNED


def status_reply(capabilities=("jobs",)):
    return Mock(status_code=200, json=Mock(return_value={
        "is_awake": True, "host": "", "mac": "", "capabilities": list(capabilities),
    }))


class MigrationTests(TransactionTestCase):
    def test_existing_workers_stay_active_and_old_version_can_still_insert(self):
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(
            MigrationExecutor(connection).loader.graph.leaf_nodes(),
        ))

        def migrate(name):
            executor = MigrationExecutor(connection)
            executor.migrate([("ai_assistant", name)])
            return executor.loader.project_state([("ai_assistant", name)]).apps.get_model("ai_assistant", "Worker")

        old = migrate("0040_worker_always_on")
        first = old.objects.create(name="A", address=ADDRESS_A)
        current = migrate("0041_worker_operating_state")
        self.assertEqual(current.objects.get(pk=first.pk).operating_state, ACTIVE)
        second = old.objects.create(name="B", address=ADDRESS_B)
        self.assertEqual(current.objects.get(pk=second.pk).operating_state, ACTIVE)


class StateSetup:
    def setUp(self):
        self.enterContext(override_settings(WORKER_ALLOWED_URLS=[ADDRESS_A, ADDRESS_B]))
        self.enterContext(patch.object(router, "close_old_connections"))
        self.enterContext(patch.object(worker_repair, "_open_polls", set()))
        self.background = self.enterContext(patch.object(router, "run_in_background"))
        self.magic = self.enterContext(patch("apps.ai_assistant.worker_service.socket.socket"))
        self.get = self.enterContext(patch("requests.get", side_effect=requests.ConnectionError()))
        self.a = self.worker("A", ADDRESS_A)

    def worker(self, name, address, **fields):
        return Worker.objects.create(**{
            "name": name, "address": address, "position": Worker.objects.count() + 1, "reachable": True,
            "wol_mac": MAC, "capabilities": ["jobs", "verify"], "status_checked_at": timezone.now(), **fields,
        })

    def task(self, worker=None):
        project = Project.objects.create(name="P")
        task = Task.objects.create(title="T", project=project, status="IN_PROGRESS")
        if worker:
            TaskWorkerBinding.objects.create(task=task, worker=worker)
        return task

    def enqueue(self, task=None, **options):
        return router.start_background_cli_run(**(dict(
            task=task, cli="agy", prompt="Test", timeout_sec=90, auto_wake=True, use_repo_context=False,
            use_isolated_worktree=False, cwd=None, repo_override=None, actor="po-test",
        ) | options))

    def set_state(self, worker, state):
        result = worker_queue.set_operating_state(worker.pk, state)
        worker.refresh_from_db()
        return result

    def execute(self, call=None):
        call = call or self.background.call_args
        fn, *args = call.args
        with patch.object(WorkerService, "_run_cli", return_value={"success": True, "output": "OK"}), \
                patch.object(worker_queue, "ready_for_start", return_value={"capabilities": ["jobs"]}):
            fn(*args, **call.kwargs)

    def entry(self, run):
        return WorkerQueueEntry.objects.get(run=run)


class StateTestCase(StateSetup, TestCase):
    pass


class DrainTests(StateTestCase):
    def test_unbound_runs_wait_and_bound_runs_finish(self):
        bound_task = self.task(self.a)
        self.set_state(self.a, DRAINING)
        free = self.enqueue()
        self.assertEqual((self.entry(free).state, self.entry(free).worker_id), (WAITING, None))
        self.background.assert_not_called()
        bound = self.enqueue(bound_task, read_only_refinement=True)
        self.assertEqual((self.entry(bound).state, self.entry(bound).worker_id), (ASSIGNED, self.a.pk))
        self.execute()
        bound.refresh_from_db()
        free.refresh_from_db()
        self.assertEqual(bound.status, "SUCCESS", bound.summary)
        self.assertEqual((free.status, free.worker_id), ("PENDING", None))
        self.background.assert_called_once()

    def test_run_assigned_before_draining_finishes(self):
        run = self.enqueue()
        self.set_state(self.a, DRAINING)
        self.execute()
        run.refresh_from_db()
        self.assertEqual((run.status, run.worker_id), ("SUCCESS", self.a.pk), run.summary)

    def test_rejected_unbound_run_does_not_return_to_draining_worker(self):
        run = self.enqueue()
        self.set_state(self.a, DRAINING)
        worker_queue.defer_busy(run.pk)
        worker_queue.dispatch()
        self.assertEqual((self.entry(run).state, self.entry(run).worker_id), (WAITING, None))

    def test_only_drained_worker_explains_the_wait_and_never_expires_the_run(self):
        self.set_state(self.a, DRAINING)
        run = self.enqueue()
        self.assertIn("A wird geleert", run.summary)
        long_ago = timezone.now() - timedelta(minutes=router.CLI_QUEUE_MAX_WAIT_MINUTES + 1)
        WorkerQueueEntry.objects.filter(run=run).update(arrived_at=long_ago)
        AgentExecutionRun.objects.filter(pk=run.pk).update(created_at=long_ago)
        worker_queue.tick()
        router.reconcile_stale_pending_runs()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING", run.summary)
        waiting = automation_overview.queue_view()["waiting"][0]
        self.assertIn("A wird geleert", waiting["wait_reason"])
        self.assertFalse(waiting["near_limit"])
        self.set_state(self.a, ACTIVE)
        run.refresh_from_db()
        self.assertEqual((run.status, self.entry(run).state), ("PENDING", ASSIGNED))
        self.assertNotIn("geleert", run.summary)

    def test_wait_limit_counts_again_after_the_drain(self):
        self.set_state(self.a, DRAINING)
        run = self.enqueue()
        long_ago = timezone.now() - timedelta(minutes=router.CLI_QUEUE_MAX_WAIT_MINUTES + 1)
        Worker.objects.filter(pk=self.a.pk).update(operating_state=ACTIVE, reachable=False, wol_mac="")
        self.b = self.worker("B", ADDRESS_B, reachable=False, wol_mac="")
        WorkerQueueEntry.objects.filter(run=run).update(arrived_at=long_ago)
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        WorkerQueueEntry.objects.filter(run=run).update(held_at=long_ago)
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.status, "WARNING")

    def test_other_worker_takes_over_new_runs(self):
        other = self.worker("B", ADDRESS_B)
        for state in (DRAINING, OFF):
            with self.subTest(state=state):
                self.set_state(self.a, state)
                run = self.enqueue()
                self.assertEqual(self.entry(run).worker_id, other.pk)
                AgentExecutionRun.objects.filter(pk=run.pk).update(status="SUCCESS")

    def test_verify_run_stays_on_the_bound_worker(self):
        task = self.task(self.a)
        self.set_state(self.a, DRAINING)
        with patch.object(verify_runs, "commands_for", return_value=["true"]):
            check = verify_runs.start(task, "a" * 40)
        self.assertEqual(self.entry(check.execution_run).state, ASSIGNED)

    def refused_verify_run(self, state, text):
        self.worker("B", ADDRESS_B)
        self.set_state(self.a, state)
        with patch.object(verify_runs, "commands_for", return_value=["true"]), \
                self.assertRaisesRegex(verify_runs.VerifyError, text) as refused:
            verify_runs.start(self.task(), "a" * 40)
        self.assertEqual(refused.exception.status, 409)
        self.assertFalse(verify_runs.VerifyRun.objects.exists())
        self.assertFalse(WorkerQueueEntry.objects.exists())

    def test_unbound_verify_run_is_refused_while_draining(self):
        self.refused_verify_run(DRAINING, "A wird geleert")

    def test_unbound_verify_run_is_refused_when_switched_off(self):
        self.refused_verify_run(OFF, "A ist absichtlich ausgeschaltet")

    def test_unbound_verify_run_checks_the_state_again_under_the_lock(self):
        lock = worker_queue.lock_queue

        def drain():
            Worker.objects.filter(pk=self.a.pk).update(operating_state=DRAINING)
            return lock()

        with patch.object(verify_runs, "commands_for", return_value=["true"]), \
                patch.object(worker_queue, "lock_queue", side_effect=drain), \
                self.assertRaisesRegex(verify_runs.VerifyError, "A wird geleert"):
            verify_runs.start(self.task(), "a" * 40)

    def halted_automation(self, state, text):
        self.set_state(self.a, state)
        task = self.task()
        run = AutomationRun.objects.create(task=task, state="ACTIVE", step="CI")
        with patch.object(verify_runs, "commands_for", return_value=["true"]), \
                patch.object(verify_runs, "evidence_state", return_value={"state": "missing", "required": True}):
            result = automation._verify_without_ci(run, task, 7, "a" * 40)
        run.refresh_from_db()
        self.assertEqual((result, run.state, run.halt_code), (automation.STOP, "HALTED", "VERIFY_FAILED"))
        self.assertIn(text, run.halt_reason)
        self.assertIn("resume", run.halt_actions)

    def test_automation_halts_while_draining(self):
        self.halted_automation(DRAINING, "A wird geleert")

    def test_automation_halts_when_switched_off(self):
        self.halted_automation(OFF, "A ist absichtlich ausgeschaltet")

    def test_restart_never_picks_a_draining_worker(self):
        other = self.worker("B", ADDRESS_B)
        self.set_state(other, DRAINING)
        task = self.task(self.a)
        run = self.enqueue(task)
        entry = self.entry(run)
        entry.worker, entry.worker_bound = None, True
        workers = list(Worker.objects.all())
        slots = {self.a.pk: 0, other.pk: 1}
        self.assertIsNone(worker_selection.select_worker(entry, workers, slots))

    def test_waiting_runs_do_not_poll_a_draining_worker(self):
        self.set_state(self.a, DRAINING)
        Worker.objects.filter(pk=self.a.pk).update(reachable=False)
        self.enqueue()
        worker_queue.tick()
        self.get.assert_not_called()


class SwitchOffTests(StateTestCase):
    def post(self, action):
        return self.client.post(
            f"/api/v1/ai/worker/{action}", content_type="application/json", HTTP_X_KIKOKON_ROLE="ADMIN",
        ).status_code

    def refused(self, text):
        with self.assertRaisesRegex(worker_queue.WorkerStillInUse, text):
            self.set_state(self.a, OFF)
        self.a.refresh_from_db()
        self.assertNotEqual(self.a.operating_state, OFF)

    def test_running_and_bound_waiting_runs_prevent_switching_off(self):
        run = self.enqueue()
        self.refused("KI-Lauf")
        AgentExecutionRun.objects.filter(pk=run.pk).update(status="SUCCESS")
        task = self.task(self.a)
        Worker.objects.filter(pk=self.a.pk).update(busy_until_next_status=True)
        bound = self.enqueue(task)
        self.assertEqual(self.entry(bound).state, WAITING)
        self.refused("wartet")
        AgentExecutionRun.objects.filter(pk=bound.pk).update(status="FAILED")
        self.set_state(self.a, OFF)

    def test_unbound_waiting_run_does_not_prevent_switching_off(self):
        run = self.enqueue()
        worker_queue.defer_busy(run.pk)
        self.assertEqual(run.queue_entry.run.worker_id, self.a.pk)
        self.set_state(self.a, OFF)
        self.assertEqual(self.entry(run).state, WAITING)

    def test_direct_call_prevents_switching_off_until_it_ends(self):
        def call(*args, **kwargs):
            self.refused("KI-Aufruf")
            return {"success": True, "output": "OK"}

        with patch.object(WorkerService, "_run_cli", side_effect=call) as run_cli:
            WorkerService().execute_cli(cli="agy", prompt="Test")
        run_cli.assert_called_once()
        self.set_state(self.a, OFF)

    def test_running_repo_setup_prevents_switching_off_until_its_time_limit(self):
        setup = WorkerRepoSetup.objects.create(
            worker=self.a, project=Project.objects.create(name="P"), started_at=timezone.now(), status="RUNNING",
        )
        self.refused("Repo")
        self.set_state(self.a, DRAINING)
        self.refused("Repo")
        WorkerRepoSetup.objects.filter(pk=setup.pk).update(started_at=timezone.now() - timedelta(days=1))
        self.set_state(self.a, OFF)

    def test_unconfirmed_direct_call_keeps_the_worker_until_its_time_limit(self):
        with patch.object(WorkerService, "_run_cli", return_value={"success": False, "unconfirmed": True}):
            WorkerService().execute_cli(cli="agy", prompt="Test", timeout_sec=60)
        self.refused("KI-Aufruf")
        WorkerDirectRun.objects.update(expires_at=timezone.now())
        self.set_state(self.a, OFF)

    def test_bound_run_waits_with_reason_and_never_wakes(self):
        task = self.task(self.a)
        self.set_state(self.a, OFF)
        run = self.enqueue(task)
        worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual((run.status, self.entry(run).state), ("PENDING", WAITING))
        self.assertIn("absichtlich ausgeschaltet", run.summary)
        self.assertTrue(automation_overview.queue_view()["waiting"][0]["can_restart"])
        self.background.assert_not_called()
        self.magic.assert_not_called()
        self.get.assert_not_called()
        self.set_state(self.a, ACTIVE)
        self.assertEqual(self.entry(run).state, ASSIGNED)

    def test_no_path_wakes_or_sleeps_a_switched_off_worker(self):
        Worker.objects.update(capabilities=["self_update"])
        stale = WorkerService(Worker.objects.get(pk=self.a.pk))
        self.set_state(self.a, OFF)
        client = WorkerService()
        self.assertFalse(client.can_wake())
        for result in (client.wake(), client.ensure_awake(), client.sleep()):
            self.assertFalse(result.get("agent_reachable") or result.get("success"))
            self.assertIn("absichtlich ausgeschaltet", result["message"])
        with self.assertRaisesRegex(ValueError, "absichtlich"):
            stale.send_magic_packet()
        with self.assertRaisesRegex(worker_selection.SpecialWorkerError, "absichtlich"):
            worker_selection.special_worker("self_update")
        self.assertEqual(self.post("wake"), 409)
        self.assertEqual(self.post("sleep"), 409)
        shown = router.get_worker_status(Mock())
        self.assertEqual((shown["is_awake"], shown["operating_state"]), (False, OFF))
        self.magic.assert_not_called()
        self.get.assert_not_called()


class AlarmTests(StateSetup, TransactionTestCase):
    """Die Health-Prüfung liest unter PostgreSQL in eigenem Thread nur abgeschlossene Daten."""

    def setUp(self):
        super().setUp()
        self.background.side_effect = lambda fn, *args, **kwargs: fn(*args, **kwargs)
        Worker.objects.filter(pk=self.a.pk).update(always_on=True)

    def metrics(self):
        token = secrets.token_urlsafe()
        with override_settings(KIKOKON_METRICS_TOKEN=token):
            return self.client.get(
                "/api/v1/metrics", HTTP_AUTHORIZATION=f"Bearer {token}",
            ).content.decode().splitlines()

    def test_switched_off_worker_raises_no_alarm_and_normal_operation_checks_again(self):
        worker_queue.tick()
        self.assertIn('kikokon_worker_up{worker="A"} 0', self.metrics())
        self.assertIn('kikokon_worker_always_on{worker="A"} 1', self.metrics())
        self.assertIs(health.worker_online(), False)

        self.set_state(self.a, OFF)
        self.get.reset_mock()
        # Eine schon laufende Abfrage darf den Ausfall nicht nachträglich melden.
        Worker.objects.filter(pk=self.a.pk).update(reachable=False)
        worker_queue.tick()
        self.get.assert_not_called()
        output = self.metrics()
        self.assertFalse([line for line in output if line.startswith("kikokon_worker_up{")])
        self.assertIn('kikokon_worker_always_on{worker="A"} 0', output)
        self.assertEqual(health.worker_online(), "disabled")
        self.assertEqual(worker_status()["stufe"], "ok")
        self.get.assert_not_called()

        self.set_state(self.a, ACTIVE)
        self.assertIsNone(self.a.reachable)
        worker_queue.tick()
        self.get.assert_called_once()
        self.assertIn('kikokon_worker_up{worker="A"} 0', self.metrics())
        self.assertIn('kikokon_worker_always_on{worker="A"} 1', self.metrics())

    def test_draining_worker_is_still_monitored(self):
        self.set_state(self.a, DRAINING)
        worker_queue.tick()
        self.assertIn('kikokon_worker_up{worker="A"} 0', self.metrics())
        self.assertIn('kikokon_worker_always_on{worker="A"} 1', self.metrics())


class DirectCallTests(StateTestCase):
    def call(self, client=None, **kwargs):
        used = []

        def run(client, **options):
            used.append((client.worker.name, options.get("cwd")))
            return {"success": True, "output": "OK"}

        with patch.object(WorkerService, "_run_cli", autospec=True, side_effect=run):
            result = (client or WorkerService()).execute_cli(cli="agy", prompt="Test", **kwargs)
        self.assertFalse(WorkerDirectRun.objects.exists())
        return result, used

    def test_normal_operation_keeps_the_first_worker(self):
        self.worker("B", ADDRESS_B)
        self.assertEqual(self.call(cwd="/repos/demo")[1], [("A", "/repos/demo")])

    def test_moves_to_an_accepting_worker_with_its_own_repo_path(self):
        self.worker("B", ADDRESS_B, repo_root="/work")
        project = Project.objects.create(name="P", git_url="https://example.org/team/demo.git", repo_path="/repos/demo")
        self.set_state(self.a, DRAINING)
        with patch("apps.tasks.services_forgejo.parse_forgejo_repo", return_value=("", "team", "demo")):
            _, used = self.call(cwd="/repos/demo", project=project)
        self.assertEqual(used, [("B", "/work/demo")])

    def test_respects_project_assignment(self):
        self.worker("B", ADDRESS_B)
        project = Project.objects.create(name="P")
        project.workers.add(self.a)
        self.set_state(self.a, DRAINING)
        result, used = self.call(project=project)
        self.assertEqual(used, [])
        self.assertIn("A wird geleert", result["error"])

    def test_without_accepting_worker_names_the_reason(self):
        for state, text in ((DRAINING, "A wird geleert"), (OFF, "A ist absichtlich ausgeschaltet")):
            self.set_state(self.a, state)
            result, used = self.call()
            self.assertEqual((result["success"], used), (False, []))
            self.assertIn(text, result["error"])
            image = WorkerService().render_design_html(html="<p></p>")
            self.assertIn(text, image["error"])

    def test_bound_task_may_still_use_a_draining_worker(self):
        task = self.task(self.a)
        self.set_state(self.a, DRAINING)
        self.assertEqual(self.call(WorkerService(self.a), task=task)[1], [("A", None)])
        # Eine feste Wahl ohne Bindung gilt nicht als gebunden.
        self.assertEqual(self.call(WorkerService(self.a))[1], [])

    def test_special_calls_skip_closed_workers_but_keep_bound_ones(self):
        Worker.objects.update(capabilities=["preview"])
        self.set_state(self.a, DRAINING)
        self.get.side_effect = lambda *args, **kwargs: status_reply(["preview"])
        with self.assertRaises(worker_selection.SpecialWorkerError) as caught:
            worker_selection.special_worker("preview")
        self.assertIn("A wird geleert", str(caught.exception))
        self.assertTrue(caught.exception.sleeping)  # Vorschauen versuchen es später erneut.
        self.assertEqual(worker_selection.special_worker("preview", bound=self.a)[0].worker_id, self.a.pk)
        other = self.worker("B", ADDRESS_B, capabilities=["preview"])
        self.assertEqual(worker_selection.special_worker("preview")[0].worker_id, other.pk)

    def audit(self, task=None):
        used = []

        def run_audit(client, **kwargs):
            used.append(client.worker_id)
            return {"success": True, "output": "VERDICT: APPROVED", "model": "po-test"}

        status = {"is_awake": True, "claude_authenticated": True}
        with patch.object(WorkerService, "audit_changes_via_cli", autospec=True, side_effect=run_audit), \
                patch.object(WorkerService, "get_status", autospec=True, side_effect=lambda client, **kwargs: (
                    {"is_awake": False} if client.is_off else status
                )), patch.object(WorkerService, "wake", autospec=True, return_value={}) as wake, \
                patch.object(router, "run_in_background", side_effect=lambda fn, *args: fn(*args)), \
                patch.object(router, "close_old_connections"), patch.object(router, "_preparation_heartbeat"), \
                patch("apps.ai_assistant.claude_service.ClaudeAuditService.is_configured", return_value=False), \
                patch("apps.ai_assistant.gemini_service.GeminiAuditService.is_configured", return_value=False), \
                patch("apps.ai_assistant.litellm_service.LiteLLMService.is_configured", return_value=False):
            response = self.client.post("/api/v1/ai/claude-audit", json.dumps({
                "target_name": "a.py", "code_content": "x = 1", "task_id": str(task.pk) if task else None,
            }), content_type="application/json", HTTP_X_KIKOKON_ROLE="ADMIN")
        self.assertEqual(response.status_code, 200, response.content)
        wake.assert_not_called()
        return used

    def test_audit_moves_to_an_accepting_worker_unless_the_task_is_bound(self):
        other = self.worker("B", ADDRESS_B)
        self.assertEqual(self.audit(), [self.a.pk])
        bound = self.task(self.a)
        self.set_state(self.a, DRAINING)
        self.assertEqual(self.audit(bound), [self.a.pk])
        self.assertEqual(self.audit(self.task()), [other.pk])
        self.set_state(self.a, OFF)
        self.assertEqual(self.audit(), [other.pk])
        self.set_state(other, OFF)
        self.assertEqual(self.audit(), [])

    def test_code_scan_needs_an_accepting_worker(self):
        self.set_state(self.a, DRAINING)
        result = _scan_via_worker("/repos/demo", 100, auto_wake=True)
        self.assertFalse(result["success"])
        self.assertIn("A wird geleert", result["message"])
        self.get.assert_not_called()

    def test_model_list_of_a_switched_off_worker(self):
        self.set_state(self.a, OFF)
        result = WorkerService(self.a).list_models("claude", refresh=True)
        self.assertIn("absichtlich ausgeschaltet", result["error"])
        self.get.assert_not_called()

    def test_concept_is_not_bound_to_a_closed_worker(self):
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P", repo_path="/repos/demo"), title="K", thread_kind="CONCEPT",
        )
        for state in (DRAINING, OFF):
            self.set_state(self.a, state)
            repo_context.build_concept_repo_context(thread, "Frage")
            self.assertIsNone(getattr(thread, "repo_context_worker", None))
        self.magic.assert_not_called()

    def test_held_concept_round_waits_and_keeps_its_job_alive(self):
        old = (timezone.now() - timedelta(minutes=14)).isoformat()
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="K", thread_kind="CONCEPT",
            concept_job={"status": "RUNNING", "started_at": old},
        )
        self.set_state(self.a, DRAINING)
        seen = []

        def wait(_seconds):
            thread.refresh_from_db()
            seen.append(thread.concept_job)
            if len(seen) == 2:
                worker_queue.set_operating_state(self.a.pk, ACTIVE)

        with patch.object(worker_queue.time, "sleep", side_effect=wait), \
                patch.object(WorkerService, "_run_cli", return_value={"success": True, "output": "OK"}):
            result = worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        self.assertTrue(result["success"], result)
        self.assertGreater(seen[1]["started_at"], old)
        self.assertIn("A wird geleert", seen[1]["wait_reason"])
        thread.refresh_from_db()
        self.assertNotIn("wait_reason", thread.concept_job)


class StateApiTests(StateTestCase):
    def setUp(self):
        super().setUp()
        self.path = f"/api/v1/workers/{self.a.pk}/state"

    def put(self, state, token="", **headers):
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return self.client.put(
            self.path, json.dumps({"operating_state": state}), content_type="application/json", **headers,
        )

    def test_only_admin_may_change_the_state(self):
        for role in ("ARCHITECT", "PRODUCT_OWNER", "SECURITY", "OPERATOR", "DEVELOPER", "ADMIN"):
            expected = 200 if role == "ADMIN" else 403
            with self.subTest(role=role):
                token = write_protection.create_token(f"t-{role}", created_by="po-test", role=role)["token"]
                self.assertEqual(self.put(DRAINING, token).status_code, expected)
                self.a.refresh_from_db()
                self.assertEqual(self.a.operating_state, DRAINING if role == "ADMIN" else ACTIVE)
        self.assertEqual(self.put(OFF).status_code, 401)

    def test_state_errors_and_settings_route(self):
        admin = write_protection.create_token("t-admin", created_by="po-test", role="ADMIN")["token"]
        self.assertEqual(self.put("KAPUTT", admin).status_code, 422)
        run = self.enqueue()
        refused = self.put(OFF, admin)
        self.assertEqual(refused.status_code, 409)
        self.assertIn("geleert", refused.content.decode())
        AgentExecutionRun.objects.filter(pk=run.pk).update(status="SUCCESS")
        self.assertEqual(self.put(OFF, admin).json()["operating_state"], OFF)
        # Der Zustand hat nur einen Weg, der die Sperre und offene Läufe beachtet.
        patched = self.client.patch(
            f"/api/v1/workers/{self.a.pk}", json.dumps({"operating_state": ACTIVE}), content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {admin}",
        )
        self.assertEqual(patched.status_code, 422)


class RaceSetup(StateSetup):
    """Zwei Threads mit eigenen Verbindungen, auf SQLite über eine Datei."""

    def setUp(self):
        super().setUp()
        self.file_db = None
        if connection.vendor == "sqlite":
            # Die In-Memory-Datenbank der Tests kennt kein Warten auf Sperren.
            path = Path(self.enterContext(TemporaryDirectory(ignore_cleanup_errors=True))) / "state.sqlite3"
            with closing(sqlite3.connect(path)) as target:
                connection.connection.backup(target)
                target.execute("PRAGMA journal_mode=WAL")
            self.file_db = connection.copy()
            self.file_db.settings_dict["NAME"] = str(path)
            self.addCleanup(connections.__setitem__, "default", connections["default"])
            connections["default"] = self.file_db
            self.addCleanup(self.file_db.close)

    def in_thread(self, operation):
        def execute():
            if self.file_db is not None:
                connections["default"] = self.file_db.copy()
            try:
                return operation()
            finally:
                connections["default"].close()

        return execute

    def race(self, module, name, first, second):
        """Hält `first` in `module.name` an, während `second` startet. Die Sperre muss `second` warten lassen."""
        original = getattr(module, name)
        inside, finished = Event(), Event()
        overtaken = []

        def pause(*args, **kwargs):
            if not inside.is_set():
                inside.set()
                overtaken.append(finished.wait(0.5))
            return original(*args, **kwargs)

        def follow():
            self.assertTrue(inside.wait(5))
            try:
                return second()
            finally:
                finished.set()

        with patch.object(module, name, side_effect=pause), ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.in_thread(first)), pool.submit(self.in_thread(follow))]
            results = [future.exception(timeout=20) or future.result() for future in futures]
        self.assertEqual(overtaken, [False], "Der zweite Vorgang lief trotz Sperre durch.")
        return results


class ConcurrentStateTests(RaceSetup, TransactionTestCase):
    """Vergabe und Umschalten gleichzeitig."""

    def switch(self, state):
        return lambda: worker_queue.set_operating_state(self.a.pk, state)

    def test_assignment_first_then_switching_off_sees_the_run(self):
        _, refused = self.race(worker_selection, "select_worker", self.enqueue, self.switch(OFF))
        self.assertIsInstance(refused, worker_queue.WorkerStillInUse)
        self.assertEqual(Worker.objects.get(pk=self.a.pk).operating_state, ACTIVE)
        self.assertEqual(WorkerQueueEntry.objects.get().state, ASSIGNED)

    def test_switching_first_then_assignment_starts_nothing(self):
        for state in (DRAINING, OFF):
            with self.subTest(state=state):
                Worker.objects.filter(pk=self.a.pk).update(operating_state=ACTIVE, reachable=True)
                AgentExecutionRun.objects.all().delete()
                _, run = self.race(worker_queue, "_open_work", self.switch(state), self.enqueue)
                self.assertIsInstance(run, AgentExecutionRun)
                self.assertEqual(WorkerQueueEntry.objects.get().state, WAITING)
                self.assertEqual(Worker.objects.get(pk=self.a.pk).operating_state, state)
        self.background.assert_not_called()

    def test_direct_call_and_switching_off(self):
        def claim():
            return worker_queue.claim_direct_run(WorkerService(), timeout_sec=60)

        _, refused = self.race(worker_queue, "_direct_target", claim, self.switch(OFF))
        self.assertIsInstance(refused, worker_queue.WorkerStillInUse)
        WorkerDirectRun.objects.all().delete()
        _, rejected = self.race(worker_queue, "_open_work", self.switch(OFF), claim)
        self.assertIsInstance(rejected, worker_selection.WorkerClosed)
        self.assertFalse(WorkerDirectRun.objects.exists())
