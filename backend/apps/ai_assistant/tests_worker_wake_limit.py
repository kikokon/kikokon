"""TW-743: Weckversuche je Worker begrenzen und Wiederholungen der Worktree-Vorbereitung beenden."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import sleep
from unittest import skipUnless
from unittest.mock import patch

import requests
from django.db import OperationalError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from pydantic import ValidationError

from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.system_settings.schemas import SystemSettingsIn
from apps.tasks.models import Task

from . import automation, router, verify_runs, worker_queue, worker_repair, worker_service
from .models import AgentExecutionRun, AutomationRun, VerifyRun, Worker, WorkerQueueEntry
from .worker_service import WorkerService

MACS = "00:00:5e:00:53:01", "00:00:5e:00:53:02"
CAPABILITIES = ["jobs", "read_only", "verify", "worktree_sync"]
AWAKE = 200, {"capabilities": CAPABILITIES}


class FakeTime:
    """Lässt das Warten auf den Agenten ohne echte Zeit verstreichen."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        self.now += 7
        return self.now

    monotonic = time

    def sleep(self, _seconds):
        pass


class WakeSetup:
    def setUp(self):
        self.jobs = []
        for module in (router, verify_runs):
            self.enterContext(patch.object(module, "run_in_background", side_effect=self.schedule))
        self.enterContext(patch.object(router, "close_old_connections"))
        self.enterContext(patch.object(automation, "run_in_background"))
        self.enterContext(patch.object(router, "_ensure_task_ready_for_ai_implementation"))
        self.enterContext(patch.object(worker_service, "time", FakeTime()))
        self.now = timezone.now()
        self.enterContext(patch.object(timezone, "now", side_effect=lambda: self.now))
        SystemSettings.get_solo()
        self.a, self.b = (
            Worker.objects.create(
                name=name, address=f"https://{name.lower()}.example.org", reachable=False, wol_mac=mac,
                repo_root="/data", capabilities=CAPABILITIES, status_checked_at=self.now, position=index,
            ) for index, (name, mac) in enumerate(zip("AB", MACS))
        )
        self.project = Project.objects.create(
            name="P", repo_path="/data/repo", git_url="https://example.org/team/repo.git", verify_commands="check",
        )
        self.reply = lambda path: (503, {})
        self.enterContext(patch.object(WorkerService, "_request", autospec=True, side_effect=self.request))
        self.packets = []
        self.enterContext(patch.object(WorkerService, "send_magic_packet", autospec=True, side_effect=self.packet))

    def schedule(self, fn, *args, **kwargs):
        self.jobs.append((fn, args, kwargs))

    def request(self, client, _method, path, **_kwargs):
        try:
            return self.reply(path)
        except requests.Timeout:
            if path != "/status":  # wie im echten Client
                client._update_worker(reachable=False)
            raise

    def packet(self, client):
        self.packets.append((client.worker.name, self.now))

    def packets_for(self, name):
        # Das Nachsenden gehört zum selben Weckversuch und trägt dieselbe Zeit.
        return sorted({at for worker, at in self.packets if worker == name})

    def enqueue(self, worker=None, **options):
        task = Task.objects.create(project=self.project, title="T", status="IN_PROGRESS")
        if worker:
            worker_queue.bind_task(task, worker)
        return router.start_background_cli_run(**{
            "task": task, "cli": "agy", "prompt": "Aufgabe", "timeout_sec": 90, "auto_wake": True,
            "use_repo_context": True, "use_isolated_worktree": True, "cwd": None,
            "repo_override": self.project.repo_path, "actor": "po-test", **options,
        })

    def execute(self):
        jobs, self.jobs[:] = list(self.jobs), []
        for fn, args, kwargs in jobs:
            fn(*args, **kwargs)

    def advance(self, seconds, step=10):
        for _ in range(seconds // step):
            worker_queue.tick()
            self.execute()
            self.now += timedelta(seconds=step)


@override_settings(WORKER_ALLOWED_URLS=["https://a.example.org", "https://b.example.org"], WOL_ENABLED=True,
                   FORGEJO_BASE_URL="https://example.org")
class WakeLimitTests(WakeSetup, TestCase):
    def assert_spaced(self, times, seconds=60):
        for before, after in zip(times, times[1:]):
            self.assertGreaterEqual((after - before).total_seconds(), seconds)

    def test_waiting_runs_share_one_attempt_per_interval(self):
        self.b.delete()
        for bound in (None, self.a):
            with self.subTest(bound=bool(bound)):
                self.packets.clear()
                runs = [self.enqueue(bound) for _ in range(5)]
                self.advance(600)
                times = self.packets_for("A")
                self.assertGreater(len(times), 5)  # Es wird weiter versucht.
                self.assert_spaced(times)
                for run in runs:
                    run.refresh_from_db()
                    self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"), run.summary)
                    router.cancel_run(run, "po-test")
                self.now += timedelta(minutes=5)

    def test_runs_without_worktree_share_the_attempt(self):
        self.b.delete()
        for _ in range(3):
            self.enqueue(use_repo_context=False, use_isolated_worktree=False)
        self.advance(300)
        self.assertGreater(len(self.packets_for("A")), 2)
        self.assert_spaced(self.packets_for("A"))

    def test_different_workers_do_not_slow_each_other(self):
        for worker in (self.a, self.b):
            self.enqueue(worker)
        self.advance(20)
        self.assertEqual((len(self.packets_for("A")), len(self.packets_for("B"))), (1, 1))

    def test_a_paused_worker_leaves_the_run_to_another_sleeping_one(self):
        self.enqueue(self.a)
        self.advance(10)
        self.enqueue()
        self.advance(20)
        self.assertEqual(len(self.packets_for("B")), 1)
        self.assertEqual(len(self.packets_for("A")), 1)

    def test_waiting_run_starts_when_the_worker_answers_during_the_pause(self):
        self.enqueue(self.a)
        self.advance(20)
        self.reply = lambda path: AWAKE
        self.a.refresh_from_db()
        WorkerService(self.a).get_status()
        worker_queue.tick()
        self.assertEqual(len(self.jobs), 1)

    def test_interval_is_configurable(self):
        SystemSettings.objects.update(worker_wake_interval_seconds=300)
        self.enqueue(self.a)
        self.enqueue(self.a)
        self.advance(600)
        self.assertEqual(len(self.packets_for("A")), 2)

    def test_the_interval_starts_with_the_attempt_not_with_the_deferral(self):
        """Der Weckaufruf wartet selbst bis zu 25 Sekunden. Der Weckabstand kommt nicht noch einmal obendrauf."""
        run = self.enqueue(self.a)
        self.advance(10)
        self.assertEqual(len(self.packets_for("A")), 1)
        AgentExecutionRun.objects.filter(pk=run.pk).update(poll_heartbeat_at=self.now + timedelta(seconds=15))
        self.now += timedelta(seconds=55)
        self.advance(10)
        self.assertEqual(len(self.packets_for("A")), 2)

    def test_the_wake_note_only_names_an_own_attempt(self):
        """Den Worker hat gerade ein anderer Lauf geweckt, dieser wartet nur mit."""
        run = self.enqueue(self.a)
        self.jobs.clear()
        AgentExecutionRun.objects.filter(pk=run.pk).update(worker=self.a, started_at=self.now)
        run = AgentExecutionRun.objects.get(pk=run.pk)
        self.assertTrue(WorkerService(self.a).claim_wake())
        result = WorkerService(self.a).execute_cli(
            cli="agy", prompt="Aufgabe", timeout_sec=90, auto_wake=True, task=run.task, execution_run=run,
        )
        self.assertTrue(result.get("busy"), result)
        run.refresh_from_db()
        self.assertEqual((run.phase, self.packets), ("WARTET", []))
        self.assertFalse(run.resume_context.get("wake_attempted"))

    def test_waking_by_hand_is_always_possible_and_counts_for_the_queue(self):
        for _ in range(2):
            WorkerService(self.a).wake(wait_for_online=False)
        self.assertEqual(len(self.packets), 2)
        self.enqueue(self.a)
        self.advance(30)
        self.assertEqual(len(self.packets), 2)

    def test_a_clock_set_back_does_not_block_waking(self):
        # Ohne Echtzeituhr kann die Systemzeit nach einem Neustart weit zurückspringen.
        Worker.objects.filter(pk=self.a.pk).update(last_wake_at=self.now + timedelta(days=30))
        self.enqueue(self.a)
        self.advance(20)
        self.assertEqual(len(self.packets_for("A")), 1)

    def test_a_slightly_older_clock_reading_gets_no_second_attempt(self):
        # Zwei Threads lesen die Uhr nacheinander, der frühere kommt zuletzt an die Reihe.
        client = WorkerService(self.a)
        self.assertTrue(client.claim_wake())
        self.now -= timedelta(seconds=1)
        self.assertFalse(client.claim_wake())

    # -- Prüfung offener Jobs ----------------------------------------------------------------

    def open_job(self):
        run = self.enqueue(self.a)
        AgentExecutionRun.objects.filter(pk=run.pk).update(
            worker=self.a, started_at=self.now, poll_heartbeat_at=self.now, worker_job_id=run.pk.hex,
        )
        WorkerQueueEntry.objects.update(state="ASSIGNED", worker=self.a)
        self.jobs.clear()
        return AgentExecutionRun.objects.select_related("worker").get(pk=run.pk)

    def probe(self, run):
        self.reply = lambda path: (_ for _ in ()).throw(requests.Timeout())
        self.now += timedelta(seconds=1)
        worker_repair.probe_job(run)
        return AgentExecutionRun.objects.select_related("worker").get(pk=run.pk)

    def test_open_job_checks_share_the_attempt(self):
        run = self.open_job()
        for _ in range(5):
            run = self.probe(run)
        self.assertEqual(len(self.packets_for("A")), 1)
        self.assertEqual(sum("Weck" in step["title"] for step in run.steps), 1)
        self.now += timedelta(seconds=60)
        self.probe(run)
        self.assertEqual(len(self.packets_for("A")), 2)

    def test_open_job_never_wakes_a_worker_switched_off_meanwhile(self):
        run = self.open_job()
        Worker.objects.filter(pk=self.a.pk).update(operating_state=Worker.OperatingState.OFF)
        with patch.object(WorkerService, "wake") as wake:
            run = self.probe(run)
        wake.assert_not_called()
        self.assertFalse(any("Weck" in step["title"] for step in run.steps))

    def test_open_job_names_only_an_attempt_that_happened(self):
        """Ein anderer Lauf hat gerade geweckt, oder die Reservierung scheitert: Dann ruft die Prüfung keinen Weckweg auf."""
        for blocked in (True, False):
            with self.subTest(blocked=blocked):
                self.packets.clear()
                Worker.objects.filter(pk=self.a.pk).update(last_wake_at=self.now if blocked else None)
                run = self.open_job()
                with patch.object(WorkerService, "claim_wake", autospec=True, side_effect=(
                    WorkerService.claim_wake if blocked else lambda _client: False
                )):
                    run = self.probe(run)
                self.assertEqual(self.packets, [])
                self.assertFalse(any("Weck" in step["title"] + step["detail"] for step in run.steps))
                self.assertNotIn(worker_queue.JOB_WAKE_SINCE, run.resume_context)
                run.task.delete()

    def test_open_job_names_no_attempt_when_the_worker_answers_before_it(self):
        run = self.open_job()

        def reply(path):
            if path.startswith("/jobs/"):
                raise requests.Timeout
            return AWAKE

        self.reply = reply
        worker_repair.probe_job(run)
        run.refresh_from_db()
        self.a.refresh_from_db()
        self.assertEqual(self.packets, [])
        self.assertFalse(any("Weck" in step["title"] + step["detail"] for step in run.steps))
        self.assertNotIn(worker_queue.JOB_WAKE_SINCE, run.resume_context)
        self.assertTrue(self.a.reachable, "Die spätere Antwort gilt.")

    def test_an_answer_about_a_job_ends_the_outage(self):
        Worker.objects.filter(pk=self.a.pk).update(wake_since=self.now, token_rejected=False)
        replies = iter([requests.Timeout(), (200, {"state": "RUNNING"}), (200, {"state": "DONE", "success": True})])

        def reply(_path):
            answer = next(replies)
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.reply = reply
        self.assertTrue(WorkerService(self.a).wait_for_job("a" * 32, 600)["success"])
        self.a.refresh_from_db()
        self.assertEqual((self.a.reachable, self.a.wake_since), (True, None))

    def test_a_run_changed_meanwhile_reserves_no_attempt(self):
        run = self.open_job()

        def finish(_path):
            AgentExecutionRun.objects.filter(pk=run.pk).update(status="CANCELLED")
            raise requests.Timeout

        self.reply = finish
        self.assertIsNone(worker_repair.probe_job(run))
        self.a.refresh_from_db()
        self.assertEqual((self.packets, self.a.last_wake_at), ([], None))

    def test_an_attempt_that_was_not_saved_does_not_wake(self):
        with patch.object(connection, "savepoint_commit", side_effect=[OperationalError("database is locked"), None]):
            self.assertFalse(WorkerService(self.a).claim_wake())
        self.a.refresh_from_db()
        self.assertIsNone(self.a.last_wake_at)
        self.assertTrue(WorkerService(self.a).claim_wake())

    def test_time_to_start_counts_from_the_first_attempt_until_the_worker_answers(self):
        first = self.now
        client = WorkerService(self.a)
        for _ in range(3):
            self.assertTrue(client.claim_wake())
            self.now += timedelta(seconds=60)
        client.wake(wait_for_online=False)
        self.a.refresh_from_db()
        self.assertEqual((self.a.wake_since, self.a.last_wake_at), (first, self.now))
        self.reply = lambda path: AWAKE
        client.get_status()
        self.a.refresh_from_db()
        self.assertEqual((self.a.wake_since, self.a.last_wake_at), (None, self.now))

    # -- Zeitüberschreitung der Vorbereitung -------------------------------------------------

    def timeout_on_prepare(self, awake=lambda: True):
        def reply(path):
            if path.startswith("/worktree/"):
                raise requests.Timeout("Zeitüberschreitung")
            return AWAKE if awake() else (503, {})

        self.reply = reply
        Worker.objects.update(reachable=True)

    def test_repeated_preparation_timeouts_end_the_run_and_halt_the_automation(self):
        self.timeout_on_prepare()
        run = self.enqueue(self.a)
        auto = AutomationRun.objects.create(
            task=run.task, state="ACTIVE", step="EVALUATE", execution_run=run, triggered_by="po-test",
        )
        self.advance(20)
        run.refresh_from_db()
        self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"), run.summary)
        self.advance(300)
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED", run.summary)
        self.assertIn("3-mal in Folge", run.summary)
        self.assertIn("Worktree", run.summary)
        self.assertFalse(WorkerQueueEntry.objects.exists())
        automation.advance(auto.pk)
        auto.refresh_from_db()
        self.assertEqual((auto.state, auto.halt_code), ("HALTED", "RUN_FAILED"))
        self.assertIn("3-mal in Folge", auto.halt_reason)

    def test_limit_is_configurable(self):
        SystemSettings.objects.update(worktree_prepare_max_timeouts=1)
        self.timeout_on_prepare()
        run = self.enqueue(self.a)
        self.advance(10)
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED", run.summary)

    def test_check_run_ends_after_repeated_preparation_timeouts(self):
        self.timeout_on_prepare()
        task = Task.objects.create(project=self.project, title="T", status="APPROVED")
        worker_queue.bind_task(task, self.a)
        run = verify_runs.start(task, "a" * 40)
        self.advance(300)
        run.refresh_from_db()
        self.assertEqual((run.state, VerifyRun.objects.count()), ("FAILED", 1))
        self.assertIn("3-mal in Folge", run.error)

    def cancelled_during_the_preparation(self, limit):
        SystemSettings.objects.update(worktree_prepare_max_timeouts=limit)
        self.timeout_on_prepare()
        run = self.enqueue(self.a)
        asked = []
        reply = self.reply

        def cancel_on_status(path):
            if path.startswith("/worktree/"):
                asked.append(path)
            elif asked:
                AgentExecutionRun.objects.filter(pk=run.pk).update(status="CANCELLED", summary="Abgebrochen")
            return reply(path)

        self.reply = cancel_on_status
        self.advance(10)
        self.assertTrue(asked)
        run.refresh_from_db()
        self.assertEqual((run.status, run.summary), ("CANCELLED", "Abgebrochen"))

    def test_a_run_cancelled_before_it_is_deferred_stays_cancelled(self):
        self.cancelled_during_the_preparation(3)

    def test_a_run_cancelled_at_the_last_timeout_stays_cancelled(self):
        self.cancelled_during_the_preparation(1)

    def test_the_reason_does_not_blame_one_worker_for_the_timeouts_of_another(self):
        run = self.enqueue()
        AgentExecutionRun.objects.filter(pk=run.pk).update(worker=self.b, resume_context={"prepare_timeouts": 2})
        run = AgentExecutionRun.objects.get(pk=run.pk)
        result = {"timed_out": True, "message": ""}
        self.reply = lambda path: AWAKE
        self.assertFalse(worker_queue.defer_failed_preparation(run, result))
        self.assertIn("zuletzt auf Worker B", result["message"])

    def test_sleeping_or_unreachable_worker_is_not_a_timeout(self):
        self.timeout_on_prepare(awake=lambda: False)
        run = self.enqueue(self.a)
        self.advance(900)
        run.refresh_from_db()
        self.assertEqual((run.status, run.phase), ("PENDING", "WARTET"), run.summary)
        self.assertEqual(run.queue_entry.worker_id, self.a.pk)
        self.assertFalse(run.resume_context.get("prepare_timeouts"))

    def test_only_consecutive_timeouts_count(self):
        run = self.enqueue(self.a)
        AgentExecutionRun.objects.filter(pk=run.pk).update(resume_context={"prepare_timeouts": 2})
        self.jobs.clear()
        WorkerQueueEntry.objects.update(state="WAITING")
        self.reply = lambda path: (
            (200, {"supported": True, "exists": True, "worktree_path": "/data/repo/work"})
            if path == "/worktree/prepare" else AWAKE
        )
        Worker.objects.update(reachable=True)
        with patch.object(WorkerService, "_post_job", return_value={"busy": True}):
            self.advance(10)
        run.refresh_from_db()
        self.assertEqual(run.worktree_path, "/data/repo/work", run.summary)
        self.assertFalse(run.resume_context.get("prepare_timeouts"))

    def test_settings_have_sensible_bounds(self):
        values = SystemSettings.default_values()
        self.assertEqual((values["worker_wake_interval_seconds"], values["worktree_prepare_max_timeouts"]), (60, 3))
        for fields in ({"worker_wake_interval_seconds": 29}, {"worker_wake_interval_seconds": 901},
                       {"worktree_prepare_max_timeouts": 0}, {"worktree_prepare_max_timeouts": 21}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                SystemSettingsIn(**fields)


@skipUnless(connection.vendor == "sqlite", "Prüft die Sperren von SQLite mit einer eigenen Datei.")
@override_settings(WORKER_ALLOWED_URLS=["https://a.example.org", "https://b.example.org"], WOL_ENABLED=True,
                   FORGEJO_BASE_URL="https://example.org")
class ConcurrentWakeTests(WakeSetup, TransactionTestCase):
    """Jeder Thread hat eine eigene Verbindung zu einer Datei, wie mehrere Prozesse im Betrieb.

    Die gemeinsame Testdatenbank im Speicher verträgt keine gleichzeitigen Schreiber.
    """

    def setUp(self):
        super().setUp()
        folder = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.file = str(Path(folder.name) / "db.sqlite3")
        with closing(sqlite3.connect(self.file)) as target:
            connection.ensure_connection()
            connection.connection.backup(target)

    def in_threads(self, *calls):
        def run(call):
            connections["default"] = connection.copy()
            connections["default"].settings_dict = {**connection.settings_dict, "NAME": self.file}
            try:
                return call()
            finally:
                connections["default"].close()

        with ThreadPoolExecutor(len(calls)) as pool:
            return [future.result(timeout=30) for future in [pool.submit(run, call) for call in calls]]

    def test_a_second_process_waits_for_an_attempt_that_is_not_saved_yet(self):
        """Erst lesen und getrennt schreiben würde hier zweimal wecken: Der zweite sähe noch den alten Zeitpunkt."""
        claimed, second_started = Event(), Event()

        def first():
            with transaction.atomic():
                result = WorkerService(self.a).claim_wake()
                claimed.set()
                second_started.wait(10)
                sleep(0.3)
            return result

        def second():
            self.assertTrue(claimed.wait(10))
            second_started.set()
            return WorkerService(self.a).claim_wake()

        self.assertEqual(self.in_threads(first, second), [True, False])

    def test_concurrent_wakes_send_one_attempt(self):
        """Mehrere Aufrufer sehen den schlafenden Worker gleichzeitig und wollen ihn alle wecken."""
        barrier = Barrier(4)

        def ensure():
            client = WorkerService(Worker.objects.get(pk=self.a.pk))
            barrier.wait(timeout=10)
            return bool(client.ensure_awake().get("wake_attempted"))

        with patch.object(WorkerService, "get_status", return_value={"is_awake": False}):
            for _ in range(5):
                self.assertEqual(sorted(self.in_threads(*[ensure] * 4)), [False, False, False, True])
                self.now += timedelta(seconds=60)
        self.assertEqual(len(self.packets_for("A")), 5)
