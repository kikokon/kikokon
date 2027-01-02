"""TW-887: „Berührungsfläche ermitteln“ läuft nur lesend, vom Anlegen bis zum Worker."""
import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import requests
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import router, worker_queue, worker_service
from apps.ai_assistant.models import AgentExecutionRun, Worker, WorkerQueueEntry
from apps.ai_assistant.worker_service import WorkerService
from apps.projects.models import Project
from apps.tasks.models import Task
from apps.tasks.overlap import AnalysisProfileError, start_analysis
from config.test_client import ApiReader

REPO = "/home/runner/tw"
WORKTREE = f"{REPO}-worktree"


@override_settings(WORKER_ALLOWED_URLS=["https://example.org", "https://other.example.org"])
class ReadOnlyAnalysisTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.enterContext(patch.object(router, "close_old_connections"))
        self.background = self.enterContext(patch.object(router, "run_in_background"))
        self.worker = self.add_worker("A", 1, ["jobs", "read_only", "check_checkout"])
        self.project = Project.objects.create(name="P", repo_path=REPO)
        self.task = Task.objects.create(title="Aufgabe", project=self.project, status="TODO")

    def add_worker(self, name, position, capabilities, **fields):
        return Worker.objects.create(
            name=name, position=position, address={"A": "https://example.org", "B": "https://other.example.org"}[name], reachable=True,
            capabilities=capabilities, status_checked_at=timezone.now(), **fields,
        )

    def execute(self, exists=True, found=None):
        """Führt den zuletzt gestarteten Hintergrundlauf aus und liefert den Auftrag an den Worker."""
        fn, *args = self.background.call_args.args
        ready = {"supported": True, "worktree_path": WORKTREE, "exists": True}
        status = {"is_awake": True, "agent_reachable": True, "capabilities": self.worker.capabilities}
        found = found or (ready if exists else {"supported": True, "exists": False, "worktree_path": WORKTREE})
        with patch.object(router.TaskWorktreeService, "prepare_worktree", return_value=ready) as self.prepare, \
                patch.object(router.TaskWorktreeService, "get_worktree_status", return_value=found), \
                patch.object(worker_service, "validate_worker_paths"), patch.object(worker_service, "check_execution_directory"), \
                patch.object(WorkerService, "get_status", return_value=status), \
                patch.object(WorkerService, "start_job", return_value={"state": "DONE", "success": True, "output": "{}"}) as start:
            fn(*args, **self.background.call_args.kwargs)
        return start.call_args.args[0] if start.called else None

    def test_worker_gets_a_reading_job_without_a_fresh_checkout(self):
        run = start_analysis(self.task)
        self.assertIs(run.resume_context["read_only"], True)
        body = self.execute()
        self.assertIs(body["read_only"], True)
        self.assertEqual(body["cwd"], WORKTREE)
        self.assertNotIn("check_checkout", body)
        run.refresh_from_db()
        self.assertIs(run.resume_context["read_only"], True)

    def test_existing_worktree_is_not_brought_up_to_date_first(self):
        """Das Vorbereiten holt den neuen Stand des Zweigs und änderte so den Worktree schon vor dem Modell."""
        start_analysis(self.task)
        self.assertEqual(self.execute()["cwd"], WORKTREE)
        self.prepare.assert_not_called()

    def test_missing_worktree_is_created(self):
        start_analysis(self.task)
        self.assertEqual(self.execute(exists=False)["cwd"], WORKTREE)
        self.prepare.assert_called_once()
        self.assertIs(self.prepare.call_args.kwargs["keep_head"], True)

    def test_answer_without_a_clear_state_is_not_taken_as_missing(self):
        start_analysis(self.task)
        self.assertIsNone(self.execute(found={"supported": True}))
        self.prepare.assert_not_called()

    def test_local_state_query_writes_nothing_either(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo, git = Path(tmp), router.TaskWorktreeService()._run_git
            (repo / "a.txt").write_text("a", encoding="utf-8")
            for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "x"]):
                self.assertEqual(git(repo, args).returncode, 0)
            os.utime(repo / "a.txt", (1, 1))
            before = (repo / ".git/index").read_bytes()
            for args in (["status", "--porcelain"], ["diff", "HEAD"]):
                self.assertEqual(git(repo, args).stdout, "")
            self.assertEqual((repo / ".git/index").read_bytes(), before)

    def remote(self, action, payload, *answers, reported=None):
        """Spricht mit dem Worker; `answers` sind dessen Antworten der Reihe nach, `reported` seine heutigen Fähigkeiten."""
        service = router.TaskWorktreeService(worker=self.worker)
        with patch("apps.ai_assistant.worker_service.validate_worker_paths"), \
                patch.object(WorkerService, "get_status", return_value={"capabilities": reported or self.worker.capabilities}), \
                patch.object(WorkerService, "post_json", side_effect=answers) as self.sent:
            return service._call_remote_worktree(action, {"repo_path": REPO, "slug": "tw-1", "branch": "ai/tw-1", **payload}, task=self.task, timeout=5)

    def test_error_while_asking_for_the_state_never_ends_in_preparing(self):
        """Ein Fehler sagt nichts darüber, ob der Worktree da ist. Vorbereiten holte sogar dann schon neue Stände."""
        for answer in ((500, {}), (404, {}), requests.ConnectionError("weg")):
            with self.subTest(answer=answer):
                start_analysis(self.task)
                self.assertIsNone(self.execute(found=self.remote("status", {}, answer)))
                self.prepare.assert_not_called()
        start_analysis(self.task)
        self.assertIsNone(self.execute(found={"supported": True, "exists": False, "unclear": True, "message": "Ordner fremd",
                                              "worktree_path": WORKTREE}))
        self.prepare.assert_not_called()

    def test_older_worker_is_not_asked_to_prepare_for_a_reading_run(self):
        """Ein Worker ohne diese Fähigkeit übergeht `keep_head` und zöge einen vorhandenen Worktree nach."""
        ready = (200, {"supported": True, "exists": True, "worktree_path": WORKTREE})
        answer = self.remote("prepare", {"keep_head": True}, ready)
        self.assertEqual((self.sent.call_count, answer["supported"]), (0, False))
        self.assertIn("keep_head", answer["message"])
        self.assertTrue(self.remote("prepare", {}, ready)["supported"])
        self.worker.capabilities = [*self.worker.capabilities, "keep_head"]
        self.assertTrue(self.remote("prepare", {"keep_head": True}, ready)["supported"])
        # Gespeichert ist noch der neue Stand, der Worker wurde inzwischen zurückgesetzt.
        self.assertFalse(self.remote("prepare", {"keep_head": True}, ready, reported=["jobs", "read_only"])["supported"])

    def test_empty_folder_of_the_repo_is_still_set_up(self):
        start_analysis(self.task)
        found = {"supported": False, "exists": False, "repo_missing": True, "message": "Repository noch nicht geklont."}
        self.assertEqual(self.execute(found=found)["cwd"], WORKTREE)

    def test_refused_state_query_is_not_a_missing_worktree(self):
        start_analysis(self.task)
        self.assertIsNone(self.execute(found={"supported": False, "exists": False, "message": "repo_path ungültig oder nicht erlaubt"}))
        self.prepare.assert_not_called()

    def test_worker_is_told_to_keep_the_worktree(self):
        for options, sent in (({"keep_head": True}, True), ({}, None)):
            with patch.object(router.TaskWorktreeService, "_call_remote_worktree", return_value={"supported": False}) as call:
                router.TaskWorktreeService(worker=self.worker).prepare_worktree(self.task, **options)
            self.assertIs(call.call_args.args[1].get("keep_head"), sent)

    def test_unclear_state_of_the_worktree_never_ends_in_preparing_it(self):
        """Nach einem Zeitlimit ist offen, ob der Worktree besteht. Der Lauf versucht es später wieder."""
        run = start_analysis(self.task)
        unclear = {"supported": False, "exists": False, "timed_out": True, "unclear": True, "message": "Zeitlimit"}
        self.assertIsNone(self.execute(found=unclear))
        self.prepare.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")

    def test_check_task_names_its_reason_and_ends_too(self):
        check = Task.objects.create(title="Prüfung", project=self.project, task_kind="PRUEFUNG")
        Worker.objects.update(capabilities=["jobs"])
        worker_queue.bind_task(check, self.worker)
        run = router.start_background_cli_run(
            task=check, cli="claude", prompt="Los", timeout_sec=60, auto_wake=False, use_repo_context=True,
            use_isolated_worktree=False, cwd=REPO, repo_override=REPO, actor="po-test",
        )
        WorkerQueueEntry.objects.update(arrived_at=timezone.now() - timedelta(days=30), held_at=None)
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")
        self.assertRegex(run.summary, "A.*read_only")

    def test_old_status_of_a_worker_does_not_refuse(self):
        """Der Worker kann inzwischen aktualisiert sein. Dann entscheidet die Warteschlange am neuen Status."""
        Worker.objects.update(capabilities=["jobs"], status_checked_at=timezone.now() - timedelta(hours=1))
        run = start_analysis(self.task)
        self.background.assert_not_called()
        with patch.object(WorkerService, "_request", return_value=(200, {"capabilities": ["jobs", "read_only"]})):
            WorkerService(self.worker)._record_status({"capabilities": ["jobs", "read_only"]})
            worker_queue.dispatch()
        self.background.assert_called_once()
        run.refresh_from_db()
        self.assertEqual(run.worker_id, self.worker.pk)

    def test_waiting_run_names_the_missing_capability_and_ends(self):
        Worker.objects.update(capabilities=[], status_checked_at=None, reachable=False)
        worker_queue.bind_task(self.task, self.worker)
        run = start_analysis(self.task)
        Worker.objects.update(capabilities=["jobs"], status_checked_at=timezone.now(), reachable=True)
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        self.assertRegex(run.summary, "A.*read_only")
        with transaction.atomic():
            Worker.objects.update(capabilities=["jobs", "read_only"])
            worker_queue.dispatch()
            run.refresh_from_db()
            self.assertNotIn("read_only", run.summary)
            transaction.set_rollback(True)
        self.background.reset_mock()
        WorkerQueueEntry.objects.update(arrived_at=timezone.now() - timedelta(days=30), held_at=None)
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")
        self.assertRegex(run.summary, "A.*read_only")
        self.background.assert_not_called()

    def test_stays_reading_after_waiting_and_restart(self):
        Worker.objects.update(reachable=False)
        run = start_analysis(self.task)
        self.background.assert_not_called()
        Worker.objects.update(reachable=True)
        worker_queue.tick()  # wie nach einem Neustart: nur die Datenbank kennt den Lauf
        self.assertTrue(worker_queue.defer_busy(run.pk))
        self.background.reset_mock()
        later = timezone.now() + timedelta(minutes=2)
        with patch.object(timezone, "now", return_value=later), patch.object(WorkerService, "_request", return_value=(200, {"capabilities": self.worker.capabilities})):
            worker_queue.tick()
        self.background.assert_called_once()
        self.assertIs(self.execute()["read_only"], True)

    def test_run_from_before_the_update_reads_only_too(self):
        run = start_analysis(self.task)
        AgentExecutionRun.objects.filter(pk=run.pk).update(resume_context={"timeout_sec": 600, "implementation_run": False})
        self.assertIs(self.execute()["read_only"], True)

    def test_worker_without_the_capability_is_skipped(self):
        Worker.objects.update(capabilities=["jobs"])
        second = self.add_worker("B", 2, ["jobs", "read_only"])
        self.assertEqual(start_analysis(self.task).worker_id, second.pk)

    def test_without_a_capable_worker_nothing_starts_and_the_reason_is_named(self):
        Worker.objects.update(capabilities=["jobs"])
        other = self.add_worker("B", 2, ["jobs", "read_only"])
        other.projects.add(Project.objects.create(name="Anderes"))
        self.worker.projects.add(self.project)
        with self.assertRaisesRegex(AnalysisProfileError, "A.*read_only"):
            start_analysis(self.task)
        response = self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/analyze", content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn("read_only", json.loads(response.content)["detail"])
        self.assertFalse(AgentExecutionRun.objects.exists())
        self.task.refresh_from_db()
        self.assertNotEqual((self.task.touch_surface or {}).get("status"), "RUNNING")

    def test_bound_worker_decides(self):
        self.add_worker("B", 2, ["jobs"])
        worker_queue.bind_task(self.task, Worker.objects.get(name="B"))
        with self.assertRaisesRegex(AnalysisProfileError, "B.*read_only"):
            start_analysis(self.task)

    def test_implementation_still_writes(self):
        self.task.status = "IN_PROGRESS"
        self.task.save()
        with patch.object(router, "_ensure_task_ready_for_ai_implementation"):
            run = router.start_background_cli_run(
                task=self.task, cli="claude", prompt="Los", timeout_sec=60, auto_wake=False, use_repo_context=True,
                use_isolated_worktree=True, cwd=REPO, repo_override=REPO, actor="po-test",
            )
            self.assertNotIn("read_only", run.resume_context)
            self.assertIs(self.execute()["read_only"], False)
