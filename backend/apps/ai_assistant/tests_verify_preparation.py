"""TW-807: Lebenszeichen und Obergrenze für die Vorbereitung eines Prüflaufs."""
from contextlib import ExitStack
from datetime import timedelta
from threading import Event, Semaphore, current_thread
from types import SimpleNamespace
from unittest.mock import patch

from django.db import OperationalError
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

from . import router, verify_runs, worker_queue
from .models import AgentExecutionRun, VerifyRun, Worker, WorkerQueueEntry
from .worker_service import WorkerService

HEAD = "a" * 40
STATUS = {"is_awake": True, "agent_reachable": True, "capabilities": ["jobs", "verify"]}
WORKTREE = {"worktree_path": "/data/repo/work"}, {"commands": ["check"]}
PASSED = {"state": "DONE", "success": True, "output": f"TW_VERIFY_HEAD={HEAD}\nTW_VERIFY_DIRTY=0\nTW_VERIFY_OK"}


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class VerifyPreparationTests(TransactionTestCase):
    """Uhr und Lebenszeichen sind gesteuert: Keine Frist läuft in Echtzeit ab.

    Der Thread der Lebenszeichen greift nur auf die Datenbank zu, solange der Prüflauf in einem Aufruf an den Worker
    steht. Die gemeinsame Testdatenbank im Speicher verträgt keine gleichzeitigen Zugriffe.
    """

    def setUp(self):
        self.clock = 1000.0
        self.allowed, self.beaten = Semaphore(0), Semaphore(0)
        for name in ("run_in_background", "close_old_connections"):
            self.enterContext(patch.object(router, name))
        self.background = self.enterContext(patch.object(verify_runs, "run_in_background"))
        SystemSettings.get_solo()
        self.worker = Worker.objects.create(name="A", address="https://example.org", reachable=True)
        project = Project.objects.create(name="P", repo_path="/data/repo", verify_commands="check")
        self.task = Task.objects.create(title="T", project=project, status="APPROVED")
        worker_queue.bind_task(self.task, self.worker)
        self.run_ = verify_runs.start(self.task, HEAD)
        # Der Prüflauf wartete lange, bevor sein Platz frei wurde.
        old = timezone.now() - timedelta(minutes=20)
        VerifyRun.objects.update(created_at=old, heartbeat_at=old)
        self.background.reset_mock()

    def execute(self, prepare=None, **patches):
        """Führt den Prüflauf mit gemocktem Worker aus. Liefert die Aufrufe von start_job."""
        beat = verify_runs._KeepAlive.beat

        def beat_when_allowed(keep_alive):
            if current_thread() is not keep_alive._thread:
                return beat(keep_alive)
            while not self.allowed.acquire(timeout=0.01):
                if keep_alive._stop.is_set():
                    return False
            try:
                return beat(keep_alive)
            finally:
                self.beaten.release()

        with ExitStack() as stack:
            stack.enter_context(patch.object(verify_runs, "HEARTBEAT_SECONDS", 0.001))
            stack.enter_context(patch.object(verify_runs, "time", SimpleNamespace(monotonic=lambda: self.clock)))
            stack.enter_context(patch.object(verify_runs._KeepAlive, "beat", beat_when_allowed))
            stack.enter_context(patch.object(worker_queue, "ready_for_start", return_value=STATUS))
            stack.enter_context(patch.object(verify_runs, "_verify_worktree", side_effect=prepare or (lambda *_: WORKTREE)))
            stack.enter_context(patch("apps.ai_assistant.worker_service.worker_repo_path", return_value="/data/repo"))
            stack.enter_context(patch("apps.ai_assistant.worker_service.validate_worker_paths"))
            start = stack.enter_context(patch.object(WorkerService, "start_job", **(patches or {"return_value": PASSED})))
            verify_runs._execute(self.run_.pk)
        self.run_.refresh_from_db()
        return start

    def await_beat(self):
        self.allowed.release()
        self.assertTrue(self.beaten.acquire(timeout=30), "Kein Lebenszeichen")

    def assert_alive_after(self, seconds):
        """Zur späteren Uhrzeit kommen neue Lebenszeichen. Weder Warteschlange noch Abfrage beenden den Lauf."""
        later = timezone.now() + timedelta(seconds=seconds)
        with patch.object(timezone, "now", return_value=later):
            self.await_beat()
            self.assertEqual(VerifyRun.objects.get().heartbeat_at, later)
            with patch.object(WorkerService, "get_job", return_value=(404, {})):
                worker_queue.tick()
                router.reconcile_worker_runs()
                self.assertEqual(verify_runs.latest(self.task, HEAD).state, "RUNNING")
        self.assertEqual(AgentExecutionRun.objects.get().status, "PENDING")
        self.background.assert_not_called()

    def test_long_preparation_keeps_the_run_alive_and_starts_once(self):
        def prepare(*_):
            self.assert_alive_after(90)
            return WORKTREE

        start = self.execute(prepare)
        start.assert_called_once()
        self.assertEqual((self.run_.state, VerifyRun.objects.count()), ("PASSED", 1), self.run_.error)

    def test_long_start_request_keeps_the_run_alive(self):
        def post(*_args, **_kwargs):
            self.assert_alive_after(90)
            return PASSED

        self.execute(side_effect=post)
        self.assertEqual(self.run_.state, "PASSED", self.run_.error)

    def test_a_run_that_just_started_after_a_long_wait_is_not_lost(self):
        self.assertTrue(worker_queue.start_assigned(self.run_.execution_run))
        with patch.object(WorkerService, "get_job", return_value=(404, {})) as get_job:
            self.assertEqual(verify_runs.latest(self.task, HEAD).state, "RUNNING")
        get_job.assert_not_called()

    def test_an_interrupted_run_is_still_recognised_after_the_deadline(self):
        """Das Backend endet in der Vorbereitung: Es kommen keine Lebenszeichen mehr."""
        with self.assertRaises(KeyboardInterrupt):
            self.execute(KeyboardInterrupt)
        started = timezone.now()
        for seconds, status, state in ((50, "PENDING", "RUNNING"), (70, "WARNING", "FAILED")):
            with patch.object(timezone, "now", return_value=started + timedelta(seconds=seconds)):
                worker_queue.tick()
                self.assertEqual(AgentExecutionRun.objects.get().status, status)
                if status == "WARNING":
                    self.assertEqual(verify_runs.latest(self.task, HEAD).state, state)
        self.assertFalse(WorkerQueueEntry.objects.exists())

    def test_preparation_ends_at_the_limit_with_a_clear_reason_and_never_starts(self):
        seen, ended = [], Event()
        end = verify_runs._KeepAlive.end

        def end_and_tell(keep_alive):
            end(keep_alive)
            ended.set()  # erst nach dem Speichern

        def prepare(*_):
            self.await_beat()
            self.assertEqual(VerifyRun.objects.get().state, "RUNNING")
            self.clock += verify_runs.PREPARATION_LIMIT_SECONDS
            self.allowed.release()
            self.assertTrue(ended.wait(10), "Obergrenze ohne Wirkung")
            run = VerifyRun.objects.get()
            # Der Platz ist frei, obwohl der Aufruf an den Worker noch hängt.
            seen.append((run.state, run.error, WorkerQueueEntry.objects.exists()))
            return WORKTREE

        with patch.object(verify_runs._KeepAlive, "end", end_and_tell):
            start = self.execute(prepare)
        self.assertTrue(seen, "Die Obergrenze hat die hängende Vorbereitung nicht beendet")
        self.assertEqual((seen[0][0], seen[0][2]), ("FAILED", False))
        self.assertIn("Vorbereitung", seen[0][1])
        start.assert_not_called()
        self.assertEqual(self.run_.state, "FAILED")
        self.assertEqual(AgentExecutionRun.objects.get().status, "FAILED")

    def test_the_limit_never_ends_a_deferred_or_newly_started_run(self):
        """Die Frist läuft genau in dem Moment ab, in dem der Lauf zurückgestellt und neu begonnen wird."""
        for restarted in (False, True):
            with self.subTest(restarted=restarted):
                WorkerQueueEntry.objects.update(state=WorkerQueueEntry.State.ASSIGNED, worker=self.worker)
                AgentExecutionRun.objects.update(started_at=None)
                self.assertTrue(worker_queue.start_assigned(self.run_.execution_run))
                keep_alive = verify_runs._KeepAlive(self.run_)

                def expire():
                    keep_alive._stop.set()
                    self.assertTrue(worker_queue.defer_busy(self.run_.execution_run_id, reason="Worker belegt."))
                    if restarted:
                        AgentExecutionRun.objects.update(started_at=timezone.now() + timedelta(seconds=1))
                    return True

                with patch.object(verify_runs, "HEARTBEAT_SECONDS", 0), patch.object(keep_alive, "_expire", expire), \
                        patch.object(verify_runs.connections, "close_all"):
                    keep_alive._loop()
                self.run_.refresh_from_db()
                self.assertEqual(self.run_.state, "RUNNING", self.run_.error)
                self.assertFalse(keep_alive.beat(), "Ein alter Versuch hält den neuen nicht am Leben")

    def test_a_late_return_after_the_limit_never_ends_the_new_attempt(self):
        """Die Vorbereitung hing, bis der Lauf zurückgestellt und neu begonnen war. Dann erst kehrt sie zurück."""
        def prepare(*_):
            self.assertTrue(worker_queue.defer_busy(self.run_.execution_run_id, reason="Worker belegt."))
            AgentExecutionRun.objects.update(started_at=timezone.now() + timedelta(seconds=1))
            self.clock += verify_runs.PREPARATION_LIMIT_SECONDS
            return WORKTREE

        self.execute(prepare).assert_not_called()
        self.assertEqual(self.run_.state, "RUNNING", self.run_.error)

    def test_a_locked_database_does_not_lift_the_limit(self):
        """Auch eine länger gesperrte Datenbank beim Beenden hält die Überwachung nicht an."""
        self.assertTrue(worker_queue.start_assigned(self.run_.execution_run))
        keep_alive = verify_runs._KeepAlive(self.run_)
        end, calls = keep_alive.end, []

        def locked_first():
            calls.append(1)
            if len(calls) == 1:
                raise HttpError(503, "Die Datenbank ist gesperrt.") from OperationalError("database is locked")
            end()

        with patch.object(verify_runs, "HEARTBEAT_SECONDS", 0), patch.object(keep_alive, "_deadline", 0), \
                patch.object(keep_alive, "end", locked_first), patch.object(verify_runs.connections, "close_all"):
            keep_alive._loop()
        self.run_.refresh_from_db()
        self.assertEqual((len(calls), self.run_.state), (2, "FAILED"))
        self.assertIn("Vorbereitung", self.run_.error)

    def test_a_preparation_over_the_limit_is_ended_instead_of_deferred(self):
        def prepare(*_):
            Worker.objects.update(reachable=False)
            AgentExecutionRun.objects.update(
                started_at=timezone.now() - timedelta(seconds=verify_runs.PREPARATION_LIMIT_SECONDS),
            )
            raise verify_runs.VerifyError("Der Worker ist nicht erreichbar.")

        self.execute(prepare).assert_not_called()
        self.assertEqual(self.run_.state, "FAILED")
        self.assertIn("Vorbereitung", self.run_.error)
        self.assertEqual(AgentExecutionRun.objects.get().status, "FAILED")
        self.assertFalse(WorkerQueueEntry.objects.exists())

    def test_deferring_is_still_possible_in_time_and_after_the_start_request(self):
        late = timezone.now() - timedelta(seconds=verify_runs.PREPARATION_LIMIT_SECONDS)
        for started_at, job in ((timezone.now(), ""), (late, self.run_.job_id)):
            with self.subTest(job=bool(job)):
                WorkerQueueEntry.objects.update(state=WorkerQueueEntry.State.ASSIGNED, worker=self.worker)
                AgentExecutionRun.objects.update(started_at=started_at, worker_job_id=job)
                self.assertTrue(worker_queue.defer_busy(self.run_.execution_run_id, reason="Worker belegt."))
                self.assertEqual(AgentExecutionRun.objects.get().status, "PENDING")
                self.assertEqual(WorkerQueueEntry.objects.get().state, WorkerQueueEntry.State.WAITING)

    def test_a_sign_of_life_during_the_query_outweighs_an_old_answer(self):
        self.assertTrue(worker_queue.start_assigned(self.run_.execution_run))
        AgentExecutionRun.objects.update(started_at=timezone.now() - timedelta(minutes=5))

        def answer(*_args, **_kwargs):
            VerifyRun.objects.update(heartbeat_at=timezone.now())
            return 404, {}

        with patch.object(WorkerService, "get_job", side_effect=answer):
            self.assertEqual(verify_runs.latest(self.task, HEAD).state, "RUNNING")

    def test_the_limit_does_not_apply_to_the_start_and_the_checks(self):
        def post(*_args, **_kwargs):
            self.clock += verify_runs.PREPARATION_LIMIT_SECONDS
            self.await_beat()
            self.await_beat()  # Nach dem ersten hätte eine Obergrenze den Lauf beendet.
            return PASSED

        self.execute(side_effect=post)
        self.assertEqual(self.run_.state, "PASSED", self.run_.error)

    def test_a_cancelled_run_does_not_start_after_the_preparation(self):
        def prepare(*_):
            AgentExecutionRun.objects.update(status="CANCELLED")
            return WORKTREE

        self.execute(prepare).assert_not_called()

    def test_the_limit_fits_the_other_deadlines(self):
        # Vorbereitung und volles Zeitlimit zusammen gelten noch nicht als überfällig.
        self.assertLessEqual(verify_runs.PREPARATION_LIMIT_SECONDS, verify_runs.ORPHAN_GRACE_SECONDS)
        self.assertGreater(verify_runs.PREPARATION_LIMIT_SECONDS, router.RESUME_AFTER_SECONDS)
        self.assertLess(verify_runs.HEARTBEAT_SECONDS * 2, verify_runs.HEARTBEAT_STALE_SECONDS)
