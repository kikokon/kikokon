import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import timedelta
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import skipUnless
from unittest.mock import Mock, call, patch

from django.db import OperationalError, connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectThread
from apps.tasks import rework
from apps.tasks.models import Task, TaskAttachment, TaskLink

from . import router, verify_runs, worker_queue, worker_selection
from .models import AgentExecutionRun, AgentQuestion, VerifyRun, WorkerQueueEntry
from .tests_worker_queue import QueueSetup

IMAGE = {"name": "ui-audit/tasks.png", "kind": "image", "data_b64": "Qmls"}
REPORT = {"name": "ui-audit/BERICHT.md", "kind": "text", "content": "Bericht"}


class SQLiteFileSetup(QueueSetup):
    """Eigene Datenbankdatei, damit getrennte Verbindungen sich wie im Betrieb verhalten."""

    def setUp(self):
        super().setUp()
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "queue.sqlite3"
        # Django verwendet im Test standardmäßig eine In-Memory-Datenbank mit Shared Cache.
        with closing(sqlite3.connect(self.path)) as target:
            connection.connection.backup(target)
            target.execute("PRAGMA journal_mode=WAL")
        db = connection.copy()
        db.settings_dict["NAME"] = str(self.path)
        self.addCleanup(connections.__setitem__, "default", connections["default"])
        connections["default"] = db
        self.addCleanup(db.close)


@skipUnless(connection.vendor == "sqlite", "SQLite-Sperren")
@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class SQLiteQueueTests(SQLiteFileSetup, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.sleep = self.enterContext(patch.object(worker_queue.time, "sleep"))
        self.run_cli = router.WorkerService.execute_cli
        self.execute_cli = self.enterContext(patch.object(
            router.WorkerService, "execute_cli", return_value={"success": True, "output": "OK"},
        ))

    def start(self, scheduled=None):
        scheduled = scheduled or self.background.call_args
        fn, *args = scheduled.args
        fn(*args, **scheduled.kwargs)

    def test_start_acquires_write_lock_before_reading_settings(self):
        run = self.enqueue("Start")
        first = []
        with closing(sqlite3.connect(self.path, timeout=0)) as writer:
            def compete(execute, sql, params, many, context):
                if connection.in_atomic_block and not first:
                    first.append(sql)
                    writer.execute("UPDATE ai_assistant_worker SET max_parallel = 2")
                    if sql.startswith("SELECT"):
                        result = execute(sql, params, many, context)
                        writer.commit()
                        return result
                    writer.commit()
                return execute(sql, params, many, context)

            with connection.execute_wrapper(compete):
                self.start()
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS", run.summary)
        self.assertTrue(first[0].startswith("UPDATE"), first[0])
        self.sleep.assert_not_called()
        self.execute_cli.assert_called_once()

    def test_short_lock_rolls_back_started_step_and_sends_only_once(self):
        run = self.enqueue("Start")
        append = router._append_step

        def append_then_lock(*args, **kwargs):
            append(*args, **kwargs)
            if args[1] == "STARTED" and not self.sleep.called:
                raise OperationalError("database is locked")

        with patch.object(router, "_append_step", side_effect=append_then_lock):
            self.start()
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS", run.summary)
        self.assertEqual([step["type"] for step in run.steps].count("STARTED"), 1)
        self.sleep.assert_called_once_with(0.01)
        self.execute_cli.assert_called_once()

    def test_short_lock_while_assigning_default_worker(self):
        run = self.enqueue("Start")
        AgentExecutionRun.objects.filter(pk=run.pk).update(worker=None)
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("UPDATE ai_assistant_worker SET max_parallel = 2")
            self.sleep.side_effect = lambda delay: writer.commit()
            with connection.cursor() as cursor:
                cursor.execute("PRAGMA busy_timeout=0")
            self.start()
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS", run.summary)
        self.assertEqual(run.worker_id, self.worker.pk)
        self.sleep.assert_called_once_with(0.01)
        self.execute_cli.assert_called_once()

    def test_start_exhausts_retries_and_reports_lock(self):
        run = self.enqueue("Start")
        with patch.object(router, "worker_start_block_reason", side_effect=OperationalError("database is locked")) as check:
            self.start()
        self.assertEqual(check.call_count, 5)
        self.assertEqual(self.sleep.call_args_list, [call(0.01), call(0.02), call(0.03), call(0.04)])
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")
        self.assertIn("Datenbank ist gesperrt", run.summary)
        self.execute_cli.assert_not_called()

    def test_lock_during_worktree_context_save_does_not_repeat_preparation(self):
        project = Project.objects.create(name="P", repo_path="example")
        task = Task.objects.create(project=project, title="Aufgabe")
        run = self.enqueue(
            "Start", task=task, read_only_refinement=True, use_repo_context=True,
            use_isolated_worktree=True, repo_override=project.repo_path,
        )
        worktree = {"supported": True, "worktree_path": "arbeitskopie"}

        def lock_context(execute, sql, params, many, context):
            if sql.startswith("UPDATE") and worktree["worktree_path"] in params and not self.sleep.called:
                raise OperationalError("database is locked")
            return execute(sql, params, many, context)

        with (
            connection.execute_wrapper(lock_context),
            patch.object(router.TaskWorktreeService, "_raw_repo_path", return_value=project.repo_path),
            patch.object(router.TaskWorktreeService, "prepare_worktree", return_value=worktree) as prepare,
        ):
            self.start()
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS", run.summary)
        self.assertEqual(run.worktree_path, worktree["worktree_path"])
        self.sleep.assert_called_once_with(0.01)
        prepare.assert_called_once()
        self.execute_cli.assert_called_once()

    def test_concept_enqueues_after_short_lock(self):
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT",
        )
        lock_queue = worker_queue.lock_queue

        def lock_once():
            if not self.sleep.called:
                raise OperationalError("database is locked")
            return lock_queue()

        with patch.object(worker_queue, "lock_queue", side_effect=lock_once):
            result = worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        self.assertTrue(result["success"])
        self.sleep.assert_called_once_with(0.01)
        self.execute_cli.assert_called_once()

    def test_enqueue_rolls_back_run_and_scheduled_callback(self):
        enqueue = worker_queue.enqueue
        self.background.side_effect = lambda *args, **kwargs: transaction.on_commit(
            lambda: self.execute_cli(*args, **kwargs)
        )

        def enqueue_then_lock(*args, **kwargs):
            entry = enqueue(*args, **kwargs)
            if not self.sleep.called:
                raise OperationalError("database table is locked: queue")
            return entry

        with patch.object(worker_queue, "enqueue", side_effect=enqueue_then_lock):
            run = self.enqueue("Einreihen")
        self.assertEqual(AgentExecutionRun.objects.count(), 1)
        self.assertEqual(WorkerQueueEntry.objects.get().run_id, run.pk)
        self.execute_cli.assert_called_once()
        self.sleep.assert_called_once_with(0.01)

    def test_enqueue_exhausts_retries_without_leaving_a_run(self):
        with patch.object(worker_queue, "enqueue", side_effect=OperationalError("database is locked")) as enqueue:
            with self.assertRaisesRegex(HttpError, "Datenbank ist gesperrt"):
                self.enqueue("Einreihen")
        self.assertEqual(enqueue.call_count, 5)
        self.assertFalse(AgentExecutionRun.objects.exists())
        self.background.assert_not_called()

    def test_other_errors_and_nested_transactions_are_not_retried(self):
        for message in ("no such table", "database is locked"):
            with self.subTest(message=message), patch.object(
                worker_queue, "enqueue", side_effect=OperationalError(message),
            ) as enqueue:
                with self.assertRaises(OperationalError), transaction.atomic():
                    self.enqueue("Einreihen")
                enqueue.assert_called_once()
        with patch.object(worker_queue, "enqueue", side_effect=OperationalError("no such table")) as enqueue:
            with self.assertRaisesRegex(OperationalError, "no such table"):
                self.enqueue("Einreihen")
            enqueue.assert_called_once()
        self.sleep.assert_not_called()

    def test_lock_after_handoff_never_restarts_job(self):
        run = self.enqueue("Start")
        self.execute_cli.side_effect = OperationalError("database is locked")
        self.start()
        self.execute_cli.assert_called_once()
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")

    def unconfirmed(self, **kwargs):
        kwargs["on_job_started"](kwargs["job_id"], None)
        return {"success": False, "unconfirmed": True, "error": "Jobstart unbestätigt."}

    def test_competing_write_while_recording_open_job_keeps_slot(self):
        run = self.enqueue("Start")
        raced = []
        with closing(sqlite3.connect(self.path, timeout=0)) as writer:
            def compete(execute, sql, params, many, context):
                result = execute(sql, params, many, context)
                if (self.execute_cli.called and not raced and connection.in_atomic_block
                        and sql.startswith("SELECT") and "agentexecutionrun" in sql):
                    raced.append(sql)
                    writer.execute("UPDATE ai_assistant_worker SET name = 'B'")
                    writer.commit()
                return result

            self.execute_cli.side_effect = self.unconfirmed
            with connection.execute_wrapper(compete):
                self.start()
        run.refresh_from_db()
        self.assertTrue(raced)
        self.assertEqual((run.status, run.worker_job_id), ("PENDING", run.pk.hex), run.summary)
        self.assertEqual([step["title"] for step in run.steps].count("Jobabschluss offen"), 1)
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_lasting_lock_while_recording_open_job_keeps_slot(self):
        run = self.enqueue("Start")
        self.execute_cli.side_effect = self.unconfirmed
        append = router._append_step

        def locked(*args, **kwargs):
            if kwargs.get("code") == "WORKER_REPAIR":
                raise OperationalError("database is locked")
            return append(*args, **kwargs)

        with patch.object(router, "_append_step", side_effect=locked):
            self.start()
        run.refresh_from_db()
        self.assertEqual((run.status, run.worker_job_id), ("PENDING", run.pk.hex), run.summary)
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_short_lock_while_recording_open_concept_keeps_slot(self):
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT",
        )
        self.execute_cli.return_value = {"success": False, "unconfirmed": True, "error": "Jobstart unbestätigt."}
        append = router._append_step

        def locked(*args, **kwargs):
            if kwargs.get("code") == "WORKER_REPAIR" and not self.sleep.called:
                raise OperationalError("database is locked")
            return append(*args, **kwargs)

        with patch.object(router, "_append_step", side_effect=locked):
            worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        run = AgentExecutionRun.objects.get()
        self.assertEqual((run.status, run.worker_job_id), ("PENDING", run.pk.hex), run.summary)
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    @staticmethod
    def stores_job(sql):
        """Vormerken und Bestätigen des Jobs, nicht das Speichern des ganzen Laufs am Ende."""
        changes = sql.partition("WHERE")[0]
        return sql.startswith("UPDATE") and '"worker_job_id"' in changes and '"title"' not in changes

    @contextmanager
    def job_storage_locked(self, times, *, when=lambda: True):
        """Sperrt das Speichern des Jobs für die ersten `times` Versuche."""
        blocked = []

        def lock(execute, sql, params, many, context):
            if when() and len(blocked) < times and self.stores_job(sql):
                blocked.append(sql)
                raise OperationalError("database is locked")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(lock):
            yield blocked

    @contextmanager
    def real_client(self, reply):
        """Echter Weg bis zum Worker-Aufruf. `reply` beantwortet den Jobstart."""
        self.execute_cli.side_effect = lambda **kwargs: self.run_cli(router.WorkerService(self.worker), **kwargs)
        client = router.WorkerService
        with patch.object(client, "_post_job", side_effect=reply) as sent, \
                patch.object(client, "get_status", return_value={"is_awake": True, "capabilities": ["jobs", "verify"]}), \
                patch.object(client, "resolve_cli_profile", return_value=(None, "agy", None)), \
                patch.object(client, "wait_for_job", return_value={
                    "state": "DONE", "success": True, "output": "Fertig",
                }):
            yield sent

    def open_reply(self, body):
        self.accepted = True
        return {"success": False, "unconfirmed": True, "error": "Jobstart unbestätigt."}

    def assert_open(self, run, job_id):
        run.refresh_from_db()
        self.assertEqual((run.status, run.worker_job_id), ("PENDING", job_id), run.summary)
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)
        self.assertTrue(WorkerQueueEntry.objects.filter(run=run).exists())

    def test_long_lock_while_storing_unconfirmed_start(self):
        run = self.enqueue("Start")
        self.accepted = False
        with self.real_client(self.open_reply), \
                self.job_storage_locked(12, when=lambda: self.accepted) as blocked:
            self.start()
        self.assertEqual(len(blocked), 12)
        self.assert_open(run, run.pk.hex)
        self.assertIn("start_open_since", run.resume_context)

    def test_unconfirmed_start_never_fails_when_storing_is_given_up(self):
        run = self.enqueue("Start")
        self.accepted = False
        with self.real_client(self.open_reply), self.job_storage_locked(10**6, when=lambda: self.accepted):
            self.start()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING", run.summary)
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 0)

    def test_long_lock_while_storing_confirmed_start_keeps_following(self):
        run = self.enqueue("Start")
        self.accepted = False

        def reply(body):
            self.accepted = True
            return {"state": "RUNNING"}

        with self.real_client(reply), self.job_storage_locked(12, when=lambda: self.accepted):
            self.start()
        run.refresh_from_db()
        self.assertEqual((run.status, run.summary, run.worker_job_id), ("SUCCESS", "Fertig", run.pk.hex))

    def test_long_lock_while_storing_unconfirmed_concept(self):
        for times in (12, 10**6):
            with self.subTest(times=times):
                AgentExecutionRun.objects.all().delete()
                thread = ProjectThread.objects.create(
                    project=Project.objects.create(name=f"P{times}"), title="Konzept", thread_kind="CONCEPT",
                )
                self.accepted = False
                with self.real_client(self.open_reply), self.job_storage_locked(times, when=lambda: self.accepted):
                    worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
                run = AgentExecutionRun.objects.get()
                self.assert_open(run, run.pk.hex)

    def test_long_lock_while_storing_unconfirmed_verification(self):
        for times in (12, 10**6):
            with self.subTest(times=times):
                AgentExecutionRun.objects.all().delete()
                run = self.enqueue("Prüfen")
                verify = VerifyRun.objects.create(
                    task=Task.objects.create(title="Prüfung"), execution_run=run, job_id="job-test",
                    worktree_path="arbeitsbaum", commands="npm test", heartbeat_at=timezone.now(), timeout_sec=90,
                )
                self.accepted = False
                with self.real_client(self.open_reply), \
                        self.job_storage_locked(times, when=lambda: self.accepted), \
                        patch.object(worker_queue, "ready_for_start", return_value={
                            "is_awake": True, "capabilities": ["verify"],
                        }), patch("apps.ai_assistant.worker_service.worker_repo_path", return_value="repo"), \
                        patch("apps.ai_assistant.worker_service.validate_worker_paths"):
                    verify_runs._execute(verify.pk)
                verify.refresh_from_db()
                self.assertEqual(verify.state, "RUNNING", verify.error)
                self.assert_open(run, "job-test")

    def in_own_connection(self, operation):
        """Wie der Watchdog: eigener Thread, eigene Verbindung."""
        db = connections["default"]

        def work():
            connections["default"] = db.copy()
            try:
                return operation()
            finally:
                connections["default"].close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(work).result(timeout=60)

    def cleanup(self):
        """Allgemeine Bereinigung samt der Wiederaufnahmen, die sie anstößt."""
        self.background.reset_mock()
        worker_queue.tick()
        for scheduled in self.background.call_args_list:
            if scheduled.args[0] is router._resume_run_async:
                self.start(scheduled)

    @contextmanager
    def cleanup_before_storing(self, *, after, operation=None, reply=None):
        """Echte Schreibsperre ab dem Senden. Endet sie, kommt die Bereinigung vor dem nächsten Speicherversuch."""
        now, self.offset, self.cleaned = timezone.now, timedelta(), 0
        with closing(sqlite3.connect(self.path, timeout=0, isolation_level=None)) as writer:
            def send(body):
                with connection.cursor() as cursor:
                    cursor.execute("PRAGMA busy_timeout=0")
                writer.execute("BEGIN IMMEDIATE")
                return reply or {"success": False, "unconfirmed": True, "error": "Jobstart unbestätigt."}

            def sleep(delay):
                if delay == worker_queue.JOB_POLL_SECONDS and writer.in_transaction:
                    writer.rollback()
                    self.offset = timedelta(seconds=after)
                    self.in_own_connection(operation or self.cleanup)
                    self.cleaned += 1

            self.sleep.side_effect = sleep
            with patch.object(timezone, "now", side_effect=lambda: now() + self.offset), self.real_client(send), \
                    patch.object(router.WorkerService, "get_job", return_value=(404, {})) as self.get_job:
                yield

    def assert_slot_kept_until_grace(self, run, job_id, *, release=None):
        self.assertEqual(self.cleaned, 1)
        self.assert_open(run, job_id)
        # Die Karenz endet auch hier. Der Platz bleibt nicht ewig belegt.
        self.offset += timedelta(seconds=worker_queue.JOB_POLL_SECONDS + 180)
        (release or self.cleanup)()
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED", run.summary)
        self.assertEqual(worker_selection.free_slots([self.worker])[self.worker.pk], 1)

    def test_cleanup_between_storage_attempts_keeps_slot(self):
        run = self.enqueue("Start")
        with self.cleanup_before_storing(after=70):
            self.start()
            self.assert_slot_kept_until_grace(run, run.pk.hex)

    def test_cleanup_between_storage_attempts_keeps_concept_slot(self):
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT",
        )
        with self.cleanup_before_storing(after=70):
            worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
            run = AgentExecutionRun.objects.get()
            self.assert_slot_kept_until_grace(run, run.pk.hex)

    def verification(self):
        run = self.enqueue("Prüfen")
        verify = VerifyRun.objects.create(
            task=Task.objects.create(title="Prüfung"), execution_run=run, job_id="job-test",
            worktree_path="arbeitsbaum", commands="npm test", heartbeat_at=timezone.now(), timeout_sec=90,
        )
        # Der Prüflauf hat vor dem Start lange auf einen Platz gewartet.
        VerifyRun.objects.filter(pk=verify.pk).update(created_at=timezone.now() - timedelta(minutes=10))
        return run, verify

    @contextmanager
    def ready_verification(self):
        with patch.object(worker_queue, "ready_for_start", return_value={"is_awake": True, "capabilities": ["verify"]}), \
                patch("apps.ai_assistant.worker_service.worker_repo_path", return_value="repo"), \
                patch("apps.ai_assistant.worker_service.validate_worker_paths"):
            yield

    def test_cleanup_between_storage_attempts_keeps_verification_slot(self):
        def reconcile():
            verify_runs.reconcile(VerifyRun.objects.get())

        for name, after, operation in (("allgemein", 70, self.cleanup), ("reconcile", 50, reconcile)):
            with self.subTest(name), self.ready_verification():
                AgentExecutionRun.objects.all().delete()
                VerifyRun.objects.all().delete()
                run, verify = self.verification()
                with self.cleanup_before_storing(after=after, operation=operation):
                    verify_runs._execute(verify.pk)
                    verify.refresh_from_db()
                    self.assertEqual(verify.state, "RUNNING", verify.error)
                    self.assert_slot_kept_until_grace(run, "job-test", release=operation)

    def test_start_during_lookup_keeps_verification_open(self):
        run, verify = self.verification()
        old = timezone.now() - timedelta(minutes=5)
        AgentExecutionRun.objects.filter(pk=run.pk).update(started_at=old, poll_heartbeat_at=old)
        VerifyRun.objects.filter(pk=verify.pk).update(heartbeat_at=old)

        def lookup(client, job_id, timeout=10):
            # Der Startthread merkt den Job vor, während die Abfrage noch unterwegs ist.
            started = AgentExecutionRun.objects.get(pk=run.pk)
            self.in_own_connection(lambda: worker_queue.note_start(started, "job-test"))
            return 404, {}

        with patch.object(router.WorkerService, "get_job", autospec=True, side_effect=lookup):
            verify_runs.reconcile(VerifyRun.objects.get(pk=verify.pk))
        verify.refresh_from_db()
        self.assertEqual(verify.state, "RUNNING", verify.error)
        self.assert_open(run, "job-test")

    def test_resend_after_lookup_keeps_verification_open(self):
        run, verify = self.verification()
        old = timezone.now() - timedelta(minutes=5)
        AgentExecutionRun.objects.filter(pk=run.pk).update(
            started_at=old, poll_heartbeat_at=old, worker_job_id="job-test",
            resume_context={"start_open_since": old.isoformat()},
        )
        VerifyRun.objects.filter(pk=verify.pk).update(heartbeat_at=old)
        conclude = verify_runs.conclude

        def resend(*args, **kwargs):
            started = AgentExecutionRun.objects.get(pk=run.pk)
            self.in_own_connection(lambda: worker_queue.note_start(started, "job-test"))
            return conclude(*args, **kwargs)

        with patch.object(router.WorkerService, "get_job", return_value=(404, {})), \
                patch.object(verify_runs, "conclude", side_effect=resend):
            verify_runs.reconcile(VerifyRun.objects.get(pk=verify.pk))
        verify.refresh_from_db()
        self.assertEqual(verify.state, "RUNNING", verify.error)
        self.assert_open(run, "job-test")

    def test_lock_while_finishing_verification_never_splits_the_result(self):
        for failures, saved in ((1, True), (10**6, False)):
            with self.subTest(failures=failures):
                AgentExecutionRun.objects.all().delete()
                VerifyRun.objects.all().delete()
                run, verify = self.verification()
                AgentExecutionRun.objects.filter(pk=run.pk).update(started_at=timezone.now(), worker_job_id="job-test")
                blocked = []

                def lock(execute, sql, params, many, context):
                    if len(blocked) < failures and sql.startswith("UPDATE") and "agentexecutionrun" in sql:
                        blocked.append(sql)
                        raise OperationalError("database is locked")
                    return execute(sql, params, many, context)

                with connection.execute_wrapper(lock):
                    try:
                        verify_runs._fail(VerifyRun.objects.get(pk=verify.pk), "Abgelehnt")
                    except HttpError:
                        self.assertFalse(saved)
                run.refresh_from_db()
                verify.refresh_from_db()
                self.assertEqual((run.status, verify.state), ("FAILED", "FAILED") if saved else ("PENDING", "RUNNING"))

    def test_split_verification_result_is_repaired(self):
        run, verify = self.verification()
        AgentExecutionRun.objects.filter(pk=run.pk).update(started_at=timezone.now(), worker_job_id="job-test")
        VerifyRun.objects.filter(pk=verify.pk).update(state="FAILED", error="Abgelehnt")
        worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual((run.status, run.summary), ("FAILED", "Abgelehnt"))
        self.assertFalse(WorkerQueueEntry.objects.filter(run=run).exists())

    def finishing(self, run):
        """Zählt die Nachbearbeitungen und lässt während der ersten den zweiten Abschluss laufen."""
        AgentExecutionRun.objects.filter(pk=run.pk).update(
            started_at=timezone.now(), poll_heartbeat_at=timezone.now(), worker_job_id=run.pk.hex,
        )
        result = {"success": True, "output": "Fertig"}
        context = {"cli": "agy", "post_process": "zaehlen"}
        return lambda: router._finish_worker_run(run.pk, result, context)

    def test_only_one_thread_finishes_a_run(self):
        run = self.enqueue("Start")
        finish, processed = self.finishing(run), []
        fail = OperationalError("Verbindung getrennt")

        def process(run, result):
            processed.append(result)
            if len(processed) == 1:
                self.in_own_connection(finish)
                self.in_own_connection(lambda: router._fail_run(run.pk, "agy", fail))

        with patch.dict(router.RUN_POST_PROCESSORS, {"zaehlen": process}):
            finish()
            finish()
            router._fail_run(run.pk, "agy", fail)
        self.assertEqual(len(processed), 1)
        run.refresh_from_db()
        self.assertEqual((run.status, run.summary, run.phase), ("SUCCESS", "Fertig", ""))

    def test_second_thread_is_refused_before_the_first_side_effect(self):
        run = self.enqueue("Start")
        finish, evaluated = self.finishing(run), []
        classify = router.classify_run

        def evaluate(**kwargs):
            evaluated.append(kwargs)
            if len(evaluated) == 1:
                self.in_own_connection(finish)
            return classify(**kwargs)

        with patch.object(router, "classify_run", side_effect=evaluate), \
                patch.dict(router.RUN_POST_PROCESSORS, {"zaehlen": lambda *args: None}):
            finish()
        self.assertEqual(len(evaluated), 1)

    def test_crash_while_finishing_is_taken_over_after_the_lease(self):
        class Crash(BaseException):
            pass

        run = self.enqueue("Start")
        finish = self.finishing(run)
        with patch.object(router, "classify_run", side_effect=Crash), self.assertRaises(Crash):
            finish()
        now = timezone.now()
        done = (200, {"state": "DONE", "success": True, "output": "Fertig"})
        for after, status in ((120, "PENDING"), (router.FINISH_LEASE_SECONDS + 61, "SUCCESS")):
            with patch.object(timezone, "now", return_value=now + timedelta(seconds=after)), \
                    patch.object(router.WorkerService, "get_job", return_value=done) as get_job:
                self.cleanup()
            run.refresh_from_db()
            self.assertEqual((run.status, get_job.called), (status, status == "SUCCESS"), run.summary)

    def test_late_owner_neither_saves_nor_processes_again(self):
        for error in (None, RuntimeError("Abbruch")):
            with self.subTest(error=error):
                AgentExecutionRun.objects.all().delete()
                run = self.enqueue("Start")
                finish, processed, evaluated = self.finishing(run), [], []
                AgentExecutionRun.objects.filter(pk=run.pk).update(
                    resume_context={"cli": "agy", "post_process": "zaehlen"},
                )
                now, offset = timezone.now, [timedelta()]
                classify = router.classify_run

                def evaluate(**kwargs):
                    evaluated.append(kwargs)
                    if len(evaluated) == 1:  # Der erste Thread hängt, bis ein anderer übernommen und abgeschlossen hat.
                        offset[0] = timedelta(seconds=router.FINISH_LEASE_SECONDS + 61)
                        self.in_own_connection(self.cleanup)
                        if error:
                            raise error
                    return classify(**kwargs)

                done = (200, {"state": "DONE", "success": True, "output": "Zweiter"})
                with patch.object(timezone, "now", side_effect=lambda: now() + offset[0]), \
                        patch.object(router, "classify_run", side_effect=evaluate), \
                        patch.object(router.WorkerService, "get_job", return_value=done), \
                        patch.dict(router.RUN_POST_PROCESSORS, {"zaehlen": lambda run, result: processed.append(result)}):
                    finish()
                run.refresh_from_db()
                self.assertEqual((run.status, run.summary, run.phase), ("SUCCESS", "Zweiter", ""))
                self.assertEqual(len(processed), 1)

    def test_locked_postprocessing_keeps_the_saved_result(self):
        for error, status in ((OperationalError("database is locked"), "SUCCESS"), (RuntimeError("Abbruch"), "FAILED")):
            with self.subTest(status):
                AgentExecutionRun.objects.all().delete()
                run = self.enqueue("Start")
                finish, calls = self.finishing(run), []
                AgentExecutionRun.objects.filter(pk=run.pk).update(resume_context={"post_process": "zaehlen"})

                def process(run, result):
                    calls.append(result["success"])
                    if result["success"]:
                        raise error

                with patch.dict(router.RUN_POST_PROCESSORS, {"zaehlen": process}):
                    finish()
                run.refresh_from_db()
                self.assertEqual((run.status, calls), (status, [True, False]))  # Der Auftraggeber erfährt den Fehler.

    def test_cancel_while_finishing_is_not_overwritten(self):
        run = self.enqueue("Start")
        finish, processed = self.finishing(run), []
        classify = router.classify_run

        def evaluate(**kwargs):
            self.in_own_connection(lambda: router._mark_execution_run_cancelled(run.pk, actor="po-test"))
            return classify(**kwargs)

        with patch.object(router, "classify_run", side_effect=evaluate), \
                patch.dict(router.RUN_POST_PROCESSORS, {"zaehlen": lambda *args: processed.append(args)}):
            finish()
        run.refresh_from_db()
        self.assertEqual((run.status, processed), ("CANCELLED", []))

    @contextmanager
    def result_locked(self, table, column):
        """Sperrt das Speichern eines Ergebnisses, bis `self.locked` endet."""
        self.locked = True

        def lock(execute, sql, params, many, context):
            changes = sql.partition("WHERE")[0]
            if self.locked and sql.startswith("UPDATE") and f'"{table}"' in changes and f'"{column}"' in changes:
                raise OperationalError("database is locked")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(lock):
            yield

    def later(self, seconds, view):
        """Der Watchdog nach dem Ende der Sperre. Der Worker nennt das Ergebnis noch einmal."""
        self.locked = False
        now = timezone.now() + timedelta(seconds=seconds)
        with patch.object(timezone, "now", return_value=now), \
                patch.object(router.WorkerService, "get_job", return_value=(200, view)):
            self.cleanup()

    def test_locked_result_of_a_run_is_fetched_again(self):
        run = self.enqueue("Start")
        with self.real_client(lambda body: {"state": "RUNNING"}), \
                self.result_locked("ai_assistant_agentexecutionrun", "test_evidence"):
            self.start()
            self.assert_open(run, run.pk.hex)
            self.later(70, {"state": "DONE", "success": True, "output": "Fertig"})
        run.refresh_from_db()
        self.assertEqual((run.status, run.summary), ("SUCCESS", "Fertig"))

    def finish_twice(self, result, context=None, **task_fields):
        """Das Ergebnis ist fertig ausgewertet, aber nicht zu speichern. Danach holt die Wiederaufnahme es erneut ab."""
        fields = {"status": "IN_PROGRESS", "project": Project.objects.create(name="P"), **task_fields}
        task = Task.objects.create(title="Aufgabe", **fields)
        run = self.enqueue("Start")
        self.finishing(run)
        context = {"cli": "agy", "task_id": str(task.pk), **(context or {})}
        AgentExecutionRun.objects.filter(pk=run.pk).update(task=task, resume_context=context)
        result = {"success": True, **result}
        with self.result_locked("ai_assistant_agentexecutionrun", "test_evidence"), \
                patch.object(router.TaskWorktreeService, "get_worktree_status", return_value={}):
            router._finish_worker_run(run.pk, result, context)
            self.assert_open(run, run.pk.hex)
            self.assertFalse(Comment.objects.exists())
            self.later(70, {"state": "DONE", **result})
        run.refresh_from_db()
        task.refresh_from_db()
        return task, run

    def titles(self, run):
        return [step["title"] for step in run.steps]

    def test_locked_result_never_repeats_reports(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        with override_settings(DATA_DIR=directory), \
                patch("config.upload_validation.validate_upload", return_value="image/png"):
            task, run = self.finish_twice(
                {"output": "Geprüft", "check_reports": [REPORT, IMAGE]}, task_kind="PRUEFUNG",
            )
        self.assertEqual(run.status, "SUCCESS")
        attachment = TaskAttachment.objects.get(task=task)
        self.assertEqual([path.name for path in (directory / "attachments").iterdir()], [attachment.stored_name])
        result, report = Comment.objects.filter(task=task).order_by("created_at")
        self.assertIn("Geprüft", result.content)
        self.assertIn(str(attachment.pk), report.content)
        self.assertEqual(self.titles(run).count("Prüfberichte am Task gespeichert"), 1)

    def test_locked_result_never_repeats_followups(self):
        items = [{"title": "Neu", "description": "Text"}, {"title": "Hinweis", "priority": "LOW"}]
        task, run = self.finish_twice(
            {"output": f"```folgetasks\n{json.dumps(items)}\n```"}, {"implementation": True},
        )
        self.assertEqual(run.status, "SUCCESS")
        self.assertEqual(TaskLink.objects.get(source_task=task).target_task.title, "Neu")
        comment = Comment.objects.get()
        self.assertIn("Neu", comment.content)
        self.assertIn("Hinweis", comment.content)
        self.assertEqual(self.titles(run).count("1 Folgetask(s) angelegt"), 1)

    def test_locked_result_keeps_the_overlap_note(self):
        surface = {"status": "DONE", "files": ["a.py"], rework.KEY: {"baseline_files": ["a.py"]}}
        overlap = {"task_id": "1", "task_key": "TW-1", "title": "Andere", "files": ["b.py"], "hint_only": False}
        in_transaction = []

        def read(task):
            in_transaction.append(connection.in_atomic_block)
            return ["a.py", "b.py"]

        with patch.object(rework, "_actual_files", side_effect=read), \
                patch("apps.tasks.overlap.check_applies", return_value=True), \
                patch("apps.tasks.overlap.find_overlaps", side_effect=lambda task: read(task) and [overlap]):
            task, run = self.finish_twice({"output": "Fertig"}, {"write_run": True}, touch_surface=surface)
        self.assertEqual(Comment.objects.filter(task=task).count(), 1)
        self.assertIn("TW-1", task.touch_surface[rework.KEY]["note"])
        self.assertIn("Überschneidung nach der Nachbesserung", self.titles(run))
        self.assertNotIn(True, in_transaction)  # Der Worker wird nie mit gesperrter Datenbank gefragt.

    def test_repeated_saving_starts_from_the_unchanged_run_and_task(self):
        question = '```rueckfrage\n{"question": "Welche Variante?"}\n```'
        for output, title, status in (
            (question, "Wartet auf Antwort", "IN_PROGRESS"),
            ("ALREADY_DONE: Schon da", "Anforderung ist bereits umgesetzt – Task zur Prüfung (Duplikat?)", "REVIEW"),
        ):
            with self.subTest(status):
                task = Task.objects.create(
                    title=title, status="IN_PROGRESS", project=Project.objects.create(name=status),
                )
                AgentExecutionRun.objects.all().delete()
                run = self.enqueue("Start")
                self.finishing(run)
                AgentExecutionRun.objects.filter(pk=run.pk).update(task=task)
                context = {"cli": "agy", "task_id": str(task.pk), "implementation": True}
                failed = []

                def fail_once():
                    if not failed:
                        failed.append(True)
                        raise OperationalError("database is locked")

                atomic = transaction.Atomic.__exit__

                def commit(block, exc_type, exc, traceback):
                    saved = AgentExecutionRun.objects.filter(pk=run.pk).exclude(status="PENDING").exists() \
                        if exc_type is None and not failed else False
                    if saved:
                        try:
                            fail_once()
                        except OperationalError as error:
                            atomic(block, type(error), error, error.__traceback__)
                            raise
                    return atomic(block, exc_type, exc, traceback)

                with patch.object(transaction.Atomic, "__exit__", commit):
                    router._finish_worker_run(run.pk, {"success": True, "output": output}, context)
                run.refresh_from_db()
                task.refresh_from_db()
                self.assertEqual((failed, run.status, task.status), ([True], "WARNING", status))
                self.assertEqual(self.titles(run).count(title), 1)
                self.assertEqual(run.summary.count("RÜCKFRAGE:"), 1 if output == question else 0)
        self.assertEqual(AgentQuestion.objects.filter(status="OPEN").count(), 1)

    def passed(self, verify):
        VerifyRun.objects.filter(pk=verify.pk).update(head_sha="a" * 40)
        output = f"TW_VERIFY_HEAD={'a' * 40}\nTW_VERIFY_DIRTY=0\nTW_VERIFY_OK"
        return {"state": "DONE", "success": True, "output": output}

    def test_locked_result_of_a_verification_never_becomes_a_failure(self):
        run, verify = self.verification()
        view = self.passed(verify)
        fail = verify_runs._fail

        def unlock_then_fail(*args, **kwargs):
            self.locked = False  # Die Sperre endet, bevor der Fehler verbucht würde.
            return fail(*args, **kwargs)

        with self.ready_verification(), self.real_client(lambda body: {"state": "RUNNING"}), \
                patch.object(router.WorkerService, "wait_for_job", return_value=view), \
                patch.object(verify_runs, "_fail", side_effect=unlock_then_fail), \
                self.result_locked("ai_assistant_verifyrun", "finished_at"):
            verify_runs._execute(verify.pk)
            verify.refresh_from_db()
            self.assertEqual(verify.state, "RUNNING", verify.error)
            self.assert_open(run, "job-test")
            self.later(70, view)
        run.refresh_from_db()
        verify.refresh_from_db()
        self.assertEqual((run.status, verify.state), ("SUCCESS", "PASSED"), verify.error)

    def test_locked_result_of_an_overdue_verification_never_becomes_a_failure(self):
        run, verify = self.verification()
        view = self.passed(verify)
        old = timezone.now() - timedelta(minutes=10)
        VerifyRun.objects.filter(pk=verify.pk).update(heartbeat_at=old, execution_run=None)
        fail = verify_runs._fail

        def unlock_then_fail(*args, **kwargs):
            self.locked = False
            return fail(*args, **kwargs)

        with patch.object(router.WorkerService, "get_job", return_value=(200, view)), \
                patch.object(verify_runs, "_fail", side_effect=unlock_then_fail), \
                self.result_locked("ai_assistant_verifyrun", "finished_at"):
            verify_runs.reconcile(VerifyRun.objects.get(pk=verify.pk))
            verify.refresh_from_db()
            self.assertEqual(verify.state, "RUNNING", verify.error)
            self.locked = False
            verify_runs.reconcile(VerifyRun.objects.get(pk=verify.pk))
        verify.refresh_from_db()
        self.assertEqual(verify.state, "PASSED", verify.error)

    def test_one_locked_verification_does_not_stop_the_watchdog(self):
        run, verify = self.verification()
        old = timezone.now() - timedelta(minutes=5)
        AgentExecutionRun.objects.filter(pk=run.pk).update(
            started_at=old, poll_heartbeat_at=old, worker_job_id="job-test",
        )
        VerifyRun.objects.filter(pk=verify.pk).update(heartbeat_at=old)
        with patch.object(router.WorkerService, "get_job", return_value=(200, self.passed(verify))), \
                self.result_locked("ai_assistant_verifyrun", "finished_at"), \
                patch.object(router, "reconcile_worker_runs") as next_step:
            worker_queue.tick()
        next_step.assert_called_once()

    def test_locked_binding_after_success_keeps_the_result(self):
        task = Task.objects.create(title="Aufgabe", project=Project.objects.create(name="P"))
        run = self.enqueue("Start", task=task, read_only_refinement=True)
        locked = [OperationalError("database is locked")] * 6
        with self.real_client(lambda body: {"state": "RUNNING"}), \
                patch.object(worker_queue, "bind_task", side_effect=[None, *locked, None]):
            self.start()
        run.refresh_from_db()
        self.assertEqual((run.status, run.summary), ("SUCCESS", "Fertig"))

    def test_locked_result_of_a_concept_still_returns_the_answer(self):
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT",
        )
        blocked = []

        def lock(execute, sql, params, many, context):
            if len(blocked) < 12 and sql.startswith("UPDATE") and '"summary"' in sql.partition("WHERE")[0]:
                blocked.append(sql)
                raise OperationalError("database is locked")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(lock), \
                patch.object(worker_queue, "finish", side_effect=HttpError(503, "Die Datenbank ist gesperrt.")):
            result = worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        self.assertEqual((result["success"], result["output"], len(blocked)), (True, "OK", 12))
        self.assertEqual(AgentExecutionRun.objects.get().status, "SUCCESS")

    def test_locked_result_of_a_git_sync_is_saved_later(self):
        task = Task.objects.create(title="Aufgabe", project=Project.objects.create(name="P"))
        run = self.enqueue("Abgleich", task=task)
        service = Mock(worker=self.worker)
        service.release_base_branch.return_value = ""
        service.sync_branch.return_value = {"success": True, "head_sha": "a" * 40, "has_changes": False}
        locked = [OperationalError("database is locked")] * 6
        with patch.object(worker_queue, "bind_task", side_effect=[*locked, None]):
            self.assertFalse(router._sync_before_cli(run.pk, task, "repo", "main", "agy", service))
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS")
        service.sync_branch.assert_called_once()

    def test_verification_is_noted_before_every_send(self):
        run, verify = self.verification()
        noted = []

        def reply(body):
            run.refresh_from_db()
            noted.append((run.worker_job_id, run.resume_context.get("start_open_since")))
            return {"busy": True} if len(noted) == 1 else {"state": "RUNNING"}

        now, ticks = timezone.now(), count(1)  # Die Uhr unter Windows ist für zwei schnelle Versuche zu grob.
        with self.ready_verification(), self.real_client(reply), \
                patch.object(router.WorkerService, "_post_job", side_effect=reply), \
                patch.object(timezone, "now", side_effect=lambda: now + timedelta(milliseconds=next(ticks))):
            verify_runs._execute(verify.pk)
        self.assertEqual([job_id for job_id, _ in noted], ["job-test", "job-test"])
        self.assertLess(noted[0][1], noted[1][1])  # Die Karenz zählt ab dem letzten Versuch.
        run.refresh_from_db()
        self.assertNotIn("start_open_since", run.resume_context)

    def test_interrupted_verification_is_not_sent(self):
        run, verify = self.verification()

        def interrupt(*args):
            AgentExecutionRun.objects.filter(pk=run.pk).update(status="WARNING")
            return {"is_awake": True, "capabilities": ["verify"]}

        with self.ready_verification(), self.real_client(self.open_reply) as sent, \
                patch.object(worker_queue, "ready_for_start", side_effect=interrupt):
            verify_runs._execute(verify.pk)
        sent.assert_not_called()

    def test_lock_after_accepted_start_keeps_following_the_job(self):
        run = self.enqueue("Start")
        accepted = []

        def post(body):
            accepted.append(body["job_id"])
            return {"state": "RUNNING"}

        with self.real_client(post), self.job_storage_locked(10**6, when=lambda: accepted):
            self.start()
        run.refresh_from_db()
        self.assertEqual(accepted, [run.pk.hex])
        self.assertEqual((run.status, run.summary), ("SUCCESS", "Fertig"))

    def test_lock_before_sending_never_starts_a_job(self):
        run = self.enqueue("Start")
        with self.real_client(AssertionError) as sent, self.job_storage_locked(10**6):
            self.start()
        sent.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")
        self.assertIn("nicht vorgemerkt", run.summary)

    def test_lock_in_commit_callback_never_repeats_enqueue(self):
        def schedule(*args, **kwargs):
            transaction.on_commit(self.execute_cli)

        self.background.side_effect = schedule
        self.execute_cli.side_effect = OperationalError("database is locked")
        with self.assertRaisesRegex(OperationalError, "database is locked"):
            self.enqueue("Einreihen")
        self.assertEqual(AgentExecutionRun.objects.count(), 1)
        self.execute_cli.assert_called_once()
        self.sleep.assert_not_called()

    def test_dispatch_retries_locked_queue_check(self):
        with patch.object(WorkerQueueEntry.objects, "exists", side_effect=[
            OperationalError("database table is locked: queue"), False,
        ]) as exists:
            worker_queue.dispatch()
        self.assertEqual(exists.call_count, 2)
        self.sleep.assert_called_once_with(0.01)

    def concurrently(self, operation, inputs):
        barrier = Barrier(2)
        db = connections["default"]

        def execute(value):
            connections["default"] = db.copy()
            first = True

            def synchronize(execute, sql, params, many, context):
                nonlocal first
                if first and connection.in_atomic_block:
                    first = False
                    barrier.wait(timeout=5)
                return execute(sql, params, many, context)

            try:
                with connection.execute_wrapper(synchronize):
                    return operation(value)
            finally:
                connections["default"].close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(execute, inputs))

    def test_concurrent_enqueues_on_file(self):
        runs = self.concurrently(self.enqueue, ["Eins", "Zwei"])
        ids = [run.pk for run in runs]
        self.assertCountEqual(WorkerQueueEntry.objects.values_list("run_id", flat=True), ids)
        self.background.assert_called_once()

    def test_concurrent_starts_on_file(self):
        self.worker.max_parallel = 2
        self.worker.save(update_fields=["max_parallel"])
        self.enqueue("Eins")
        self.enqueue("Zwei")
        self.concurrently(self.start, self.background.call_args_list)
        self.assertEqual(self.execute_cli.call_count, 2)
        self.assertEqual(AgentExecutionRun.objects.filter(status="SUCCESS").count(), 2)
        self.sleep.assert_not_called()
