"""Wartung (TW-826): Einschalten, „bereit“, Neustart, Promote, Rollen und die übrigen Startwege."""
import json
import os
import sqlite3
from contextlib import closing
from contextvars import ContextVar
from datetime import timedelta
from io import StringIO
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from unittest import skipUnless
from unittest.mock import Mock, patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.collaboration.models import Comment
from apps.projects import concept_router
from apps.projects.models import Project, ProjectRelease, ProjectStage, ProjectThread
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from config.test_client import ApiReader

from . import automation, maintenance, router, verify_runs, worker_bindings, worker_queue, worker_repair
from .claude_service import ClaudeAuditService
from .gemini_service import GeminiAuditService
from .litellm_service import LiteLLMService
from .models import ActiveWork, AgentExecutionRun, AutomationRun, Maintenance, MaintenanceCheck, Worker, WorkerQueueEntry
from .models_workers import WorkerDirectRun
from .services import OllamaService
from .tests_worker_queue import QueueSetup
from .worker_service import WorkerService

URL = "/api/v1/maintenance"
WAITING, ASSIGNED = WorkerQueueEntry.State.WAITING, WorkerQueueEntry.State.ASSIGNED
ONLINE = {"is_awake": True, "reachable": True, "active_jobs": 0}


def ask(status):
    """Beantwortet die offene Frage an jeden Worker sofort."""
    MaintenanceCheck.objects.update(asked_at=None)
    with patch.object(WorkerService, "get_status", return_value=status), \
            patch.object(WorkerService, "can_wake", return_value=False), \
            patch("django.db.close_old_connections"), \
            patch.object(router, "run_in_background", side_effect=lambda fn, *args: fn(*args)):
        maintenance.check_workers()


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class ReadyTests(QueueSetup, TestCase):
    def states(self):
        return [(worker["name"], worker["state"]) for worker in maintenance.status()["workers"]]

    def test_running_run_finishes_and_only_then_kikokon_is_ready(self):
        run, waiting = self.enqueue("Eins"), self.enqueue("Zwei")
        maintenance.begin("Update", actor="po-test")
        ask(ONLINE)
        status = maintenance.status()
        self.assertFalse(status["ready"])
        self.assertEqual((len(status["running"]), status["running"][0]["worker"], status["waiting"]), (1, "A", 1))
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")

        AgentExecutionRun.objects.filter(pk=run.pk).update(status="SUCCESS")
        worker_queue.finish(run.pk)
        self.assertEqual(WorkerQueueEntry.objects.get(run=waiting).state, WAITING)
        # Die Antwort von vorhin zählt nicht: Da lief noch etwas.
        self.assertFalse(maintenance.status()["ready"])
        ask(ONLINE)
        self.assertTrue(maintenance.status()["ready"])

    def test_unreachable_worker_is_named_instead_of_ready(self):
        maintenance.begin()
        ask({"is_awake": False})
        self.assertEqual(self.states(), [("A", "UNREACHABLE")])
        self.assertFalse(maintenance.status()["ready"])

    def test_sleeping_worker_is_woken_within_the_wake_interval_only(self):
        maintenance.begin("Update")
        with patch.object(WorkerService, "get_status", return_value={}), \
                patch.object(WorkerService, "can_wake", return_value=True), \
                patch.object(WorkerService, "wake", return_value={}) as wake, \
                patch("django.db.close_old_connections"), \
                patch.object(router, "run_in_background", side_effect=lambda fn, *args: fn(*args)):
            Worker.objects.update(last_wake_at=timezone.now())
            for last, calls in ((timezone.now(), 0), (None, 1), (None, 1)):
                Worker.objects.update(last_wake_at=last)
                MaintenanceCheck.objects.update(asked_at=None)
                maintenance.check_workers()
                self.assertEqual(wake.call_count, calls)
        wake.assert_called_once_with(wait_for_online=True, limited=True)

    def test_every_worker_must_answer(self):
        Worker.objects.create(name="B", address="https://example.org", max_parallel=1)
        maintenance.begin()
        ask(ONLINE)
        MaintenanceCheck.objects.filter(worker__name="B").update(answered_at=None)
        self.assertEqual(self.states(), [("A", "READY"), ("B", "WAITING")])
        self.assertFalse(maintenance.status()["ready"])

    def test_unknown_job_count_never_confirms_idle(self):
        maintenance.begin()
        for data in ({}, {"active_jobs": False}, {"active_jobs": -1}, {"active_jobs": "0"}):
            with self.subTest(data=data):
                ask({"is_awake": True, "reachable": True, **data})
                self.assertFalse(maintenance.status()["ready"])
                self.assertIn("unbekannt", maintenance.status()["workers"][0]["text"])

    def test_idle_confirmation_expires_while_another_worker_is_busy(self):
        Worker.objects.create(name="B", address="https://example.org", max_parallel=1)
        maintenance.begin()
        ask(ONLINE)
        MaintenanceCheck.objects.filter(worker__name="B").update(active_jobs=1)
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(minutes=1)):
            self.assertEqual(self.states()[0], ("A", "WAITING"))
            with patch.object(WorkerService, "get_status", side_effect=[{}, ONLINE]), \
                    patch.object(WorkerService, "can_wake", return_value=False), \
                    patch("django.db.close_old_connections"), \
                    patch.object(router, "run_in_background", side_effect=lambda fn, *args: fn(*args)):
                maintenance.check_workers()
            self.assertEqual(self.states(), [("A", "UNREACHABLE"), ("B", "READY")])
            self.assertFalse(maintenance.status()["ready"])

    def test_worker_with_jobs_is_busy(self):
        maintenance.begin()
        ask({**ONLINE, "active_jobs": 2})
        self.assertEqual(self.states(), [("A", "BUSY")])
        self.assertFalse(maintenance.status()["ready"])
        ask(ONLINE)
        self.assertTrue(maintenance.status()["ready"])

    def test_answers_from_an_earlier_maintenance_do_not_count(self):
        maintenance.begin()
        ask(ONLINE)
        self.assertTrue(maintenance.status()["ready"])
        maintenance.end()
        maintenance.begin()
        self.assertFalse(maintenance.status()["ready"])

    def test_direct_call_and_other_work_delay_ready(self):
        with maintenance.work("KI-Aufruf"):
            maintenance.begin()
            ask(ONLINE)
            self.assertEqual([item["label"] for item in maintenance.status()["running"]], ["KI-Aufruf"])
            with maintenance.work("Folgeschritt"):  # Laufende Arbeit darf zu Ende gehen.
                pass
        ask(ONLINE)
        self.assertTrue(maintenance.status()["ready"])
        WorkerDirectRun.objects.create(worker=self.worker, expires_at=timezone.now() + timedelta(minutes=1))
        self.assertFalse(maintenance.status()["ready"])

    def test_expired_permit_cannot_start_anything_new(self):
        with maintenance.work("Lang"):
            maintenance.begin()
            ActiveWork.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
            maintenance.current_permit().expires_at = timezone.now() - timedelta(seconds=1)
            with self.assertRaises(maintenance.MaintenanceActive):
                with maintenance.work("Neu"):
                    self.fail("Beginnt nach „bereit“")

    def test_switched_off_worker_is_not_asked(self):
        Worker.objects.update(operating_state=Worker.OperatingState.OFF)
        maintenance.begin()
        ask({"is_awake": False})
        self.assertTrue(maintenance.status()["ready"])


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class SwitchTests(QueueSetup, TestCase):
    def test_begin_stores_reason_person_start_and_audits(self):
        self.enqueue("Eins")
        waiting = self.enqueue("Zwei")
        with self.assertLogs("kikokon.api", level="INFO") as logs:
            row = maintenance.begin("  Neue\nPlatte ", actor="po-test")
        self.assertEqual((row.reason, row.actor, row.source), ("Neue Platte", "po-test", "APP"))
        self.assertAlmostEqual(row.started_at, timezone.now(), delta=timedelta(seconds=30))
        self.assertIn("action=on", logs.output[0])
        self.assertTrue(SystemSettings.automation_is_paused())
        waiting.refresh_from_db()
        self.assertIn("Neue Platte", waiting.summary)
        with self.assertRaises(maintenance.AlreadyActive):
            maintenance.begin("Zweite")

        with self.assertLogs("kikokon.api", level="INFO") as logs:
            maintenance.end(actor="admin-test")
        self.assertIn("action=off", logs.output[0])
        row.refresh_from_db()
        self.assertEqual(row.ended_by, "admin-test")
        waiting.refresh_from_db()
        self.assertNotIn("Wartung", waiting.summary)

    def test_old_doctor_switch_survives_the_update_and_gets_details(self):
        SystemSettings.get_solo()
        since = timezone.now() - timedelta(hours=2)
        SystemSettings.objects.update(automation_paused=True, updated_at=since)
        self.assertTrue(maintenance.status()["active"])
        maintenance.tick()
        row = Maintenance.objects.get()
        self.assertEqual((row.source, row.started_at, row.ended_at), ("DOCTOR", since, None))
        maintenance.tick()
        self.assertEqual(Maintenance.objects.count(), 1)
        # Ein älterer Doctor löst nur den Schalter.
        SystemSettings.objects.update(automation_paused=False)
        maintenance.tick()
        self.assertIsNotNone(Maintenance.objects.get().ended_at)
        self.assertFalse(maintenance.status()["active"])

    def test_restart_keeps_maintenance_and_order_of_waiting_runs(self):
        maintenance.begin("Promote")
        runs = [self.enqueue(name) for name in ("Eins", "Zwei")]
        WorkerQueueEntry.objects.update(arrived_at=timezone.now() - timedelta(days=2))
        first = WorkerQueueEntry.objects.get(run=runs[0])
        WorkerQueueEntry.objects.filter(pk=first.pk).update(arrived_at=timezone.now() - timedelta(days=3))
        for _ in range(3):  # Nach dem Neustart läuft nur der Watchdog.
            maintenance.tick()
            worker_queue.tick()
            router.reconcile_stale_pending_runs()
        self.assertTrue(maintenance.is_active())
        self.assertEqual(set(WorkerQueueEntry.objects.values_list("state", flat=True)), {WAITING})
        maintenance.end()
        first.refresh_from_db()
        self.assertEqual(first.state, ASSIGNED)
        router.reconcile_stale_pending_runs()
        self.assertEqual(AgentExecutionRun.objects.filter(status="PENDING").count(), 2)

    def test_assigned_run_continues_after_a_restart(self):
        run = self.enqueue("Eins")
        maintenance.begin()
        seen = []
        maintenance.continues_run(lambda run_id: seen.append(run_id))(run.pk)
        self.assertEqual(seen, [run.pk])
        AgentExecutionRun.objects.filter(pk=run.pk).update(status="SUCCESS")
        maintenance.continues_run(lambda run_id: self.fail("Beendeter Lauf begann neu"))(run.pk)

    def test_reminder_once_and_never_an_automatic_end(self):
        SystemSettings.get_solo()
        SystemSettings.objects.update(maintenance_reminder_hours=3)
        maintenance.begin("Lang")
        Maintenance.objects.update(started_at=timezone.now() - timedelta(hours=2, minutes=59))
        with patch("apps.notifications.service.emit") as emit:
            maintenance.tick()
            emit.assert_not_called()
            self.assertFalse(maintenance.status()["overdue"])
            Maintenance.objects.update(started_at=timezone.now() - timedelta(days=30))
            maintenance.tick()
            maintenance.tick()
        emit.assert_called_once()
        self.assertTrue(maintenance.status()["overdue"])
        self.assertTrue(maintenance.is_active())

    def test_reminder_reaches_the_notification_service(self):
        from apps.notifications.models import NotificationEvent

        SystemSettings.get_solo()
        SystemSettings.objects.update(notify_enabled=True)
        maintenance.begin("Lang")
        Maintenance.objects.update(started_at=timezone.now() - timedelta(days=1))
        maintenance.tick()
        event = NotificationEvent.objects.get()
        self.assertEqual((event.lauf_typ, event.code), ("wartung", "MAINTENANCE"))
        self.assertIn("Wartung", event.payload["titel"])
        maintenance.end()
        self.assertEqual(NotificationEvent.objects.filter(art="halt_ende").count(), 1)


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class RefusalTests(QueueSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.project = Project.objects.create(name="P", repo_path="repo")
        self.task = Task.objects.create(project=self.project, title="Test", status="TODO")
        maintenance.begin("Umbau", actor="po-test")

    def refused(self, call):
        with self.assertRaises(HttpError) as stopped:
            call()
        self.assertEqual(stopped.exception.status_code, 423)
        self.assertIn("Umbau", str(stopped.exception))

    def test_model_providers(self):
        with patch("requests.post") as post:
            for call in (
                lambda: LiteLLMService().chat_completion(prompt="x"),
                lambda: LiteLLMService().chat_completion_meta(messages=[]),
                lambda: ClaudeAuditService().audit_changes("a", "b"),
                lambda: GeminiAuditService().audit_changes("a", "b"),
                lambda: OllamaService().execute_prompt("x"),
            ):
                self.refused(call)
            post.assert_not_called()

    def test_merges_name_the_reason(self):
        from apps.projects.services_release_merge import merge_release
        from apps.tasks.services_forgejo import merge_pr

        release = ProjectRelease.objects.create(project=self.project, title="R", version="1.0.0")
        with patch("requests.post") as post:
            self.refused(lambda: router.merge_approved_pull_request(self.task))
            self.refused(lambda: merge_release(release))
            self.refused(lambda: merge_pr(self.task, "a" * 40))
            post.assert_not_called()

    def test_cleanup_rests(self):
        self.refused(lambda: worker_bindings.clean_up(self.task, Mock()))
        self.refused(lambda: worker_repair.cleanup(uuid4(), "po-test", ""))
        with patch.object(worker_bindings, "_check") as check, patch.object(worker_bindings, "_unrecorded", create=True):
            worker_bindings.tick()
        check.assert_not_called()

    def test_automation_waits_before_every_step_and_shows_why(self):
        run = AutomationRun.objects.create(task=self.task, step="MERGE")
        with patch.dict(automation.STEP_FUNCTIONS, {"MERGE": Mock(side_effect=AssertionError("Schritt lief"))}):
            self.assertEqual(automation.advance(run.pk), automation.WAIT)
        run.refresh_from_db()
        self.assertEqual((run.state, run.step), ("ACTIVE", "MERGE"))
        self.assertIn("Umbau", automation.serialize(run)["wait_reason"])
        maintenance.end()
        self.assertEqual(automation.serialize(run)["wait_reason"], "")

    def test_comment_ai_answers_with_the_reason(self):
        from apps.collaboration.services import trigger_ai_response

        comment = Comment.objects.create(task=self.task, author_name="po-test", content="@claude Frage")
        with patch("requests.post") as post:
            trigger_ai_response(comment, self.task, None, ["claude"])
        post.assert_not_called()
        hint = Comment.objects.exclude(pk=comment.pk).get()
        self.assertIn("Umbau", hint.content)

    def test_verify_without_worker_row_waits(self):
        Worker.objects.all().delete()
        Project.objects.update(verify_commands="true")
        self.task.refresh_from_db()
        with patch.object(verify_runs, "run_in_background") as background, \
                patch.object(verify_runs, "_verify_worktree") as prepare:
            run = verify_runs.start(self.task, "a" * 40)
            run.refresh_from_db()
            self.assertIn("Umbau", run.execution_run.summary)
            background.assert_not_called()
            prepare.assert_not_called()
            maintenance.end()
            background.assert_called_once_with(verify_runs._execute, run.pk)

    def test_verify_without_worker_row_waits_if_maintenance_begins_meanwhile(self):
        Worker.objects.all().delete()
        Project.objects.update(verify_commands="true")
        maintenance.end()
        self.task.refresh_from_db()

        def prepare(*_):
            maintenance.begin("Umbau")
            return {"worktree_path": "/data/repo/work"}, {"commands": ["true"]}

        with patch.object(verify_runs, "run_in_background") as background, \
                patch.object(verify_runs, "_verify_worktree", side_effect=prepare):
            run = verify_runs.start(self.task, "a" * 40)
            background.assert_not_called()
        run.refresh_from_db()
        # Der Stand kann sich bis zum Ende der Wartung ändern. Die Vorbereitung läuft dann erneut.
        self.assertEqual((run.state, run.worktree_path), ("RUNNING", ""))
        self.assertIn("Umbau", run.execution_run.summary)


class PromoteTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="KIKokon", is_self=True)
        self.release = ProjectRelease.objects.create(project=self.project, title="R", version="1.0.0")
        self.stage = ProjectStage.objects.create(project=self.project, name="prod", stage_type="production")
        maintenance.begin("Promote")

    def promote(self, success, commit=""):
        from apps.projects.router import execute_release_deploy
        from apps.projects.schemas import ReleaseDeployOut

        self.release.prod_commit_sha = commit
        out = ReleaseDeployOut(success=success, message="", release_version="1.0.0", release_status="", stage_name="prod",
                               outcome="UNVERIFIED" if success else "FAILED")
        with patch("apps.projects.router.deploy_release", return_value=out), \
                patch("apps.projects.router.release_stage_target_block_reason", return_value=None):
            execute_release_deploy(self.release, self.stage)

    def test_end_is_suggested_only_once_the_new_version_runs(self):
        with patch.dict(os.environ, CI_COMMIT_SHA="a" * 40):
            self.promote(True, "b" * 40)
            self.assertFalse(maintenance.status()["suggest_end"])
        with patch.dict(os.environ, CI_COMMIT_SHA="b" * 40):  # Nach dem Neustart
            maintenance.tick()
            status = maintenance.status()
        self.assertTrue(status["active"] and status["suggest_end"])

    def test_failed_promote_keeps_maintenance_without_suggestion(self):
        with patch.dict(os.environ, CI_COMMIT_SHA="a" * 40):
            self.promote(False)
            status = maintenance.status()
        self.assertTrue(status["active"])
        self.assertEqual((status["suggest_end"], status["promote_state"]), (False, "FAILED"))
        for commit in ("", "c" * 40):  # Auch ein Neustart mit unbekanntem oder anderem Stand ändert daran nichts.
            with patch.dict(os.environ, CI_COMMIT_SHA=commit):
                maintenance.tick()
                self.assertFalse(maintenance.status()["suggest_end"])
                self.assertTrue(maintenance.is_active())

    def test_other_applications_do_not_suggest_anything(self):
        self.project.is_self = False
        self.project.save()
        self.promote(True, "b" * 40)
        self.assertEqual(maintenance.status()["promote_state"], "")

    @override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
    def test_promote_and_rollback_call_reach_the_worker_also_with_scaling(self):
        from apps.cicd.services import promote_staging_on_worker

        Worker.objects.create(name="A", address="https://example.org", max_parallel=1)
        SystemSettings.objects.update(worker_scaling_enabled=True)
        answer = Mock(status_code=200, json=lambda: {"success": True, "message": "ok"})
        with patch("apps.cicd.services.requests.post", return_value=answer) as post, \
                patch("apps.cicd.services.validate_deploy_url"), \
                patch("apps.cicd.services._registry_prefix", return_value="registry.example.org/po-test"), \
                patch.object(WorkerService, "get_status", return_value=ONLINE):
            result = promote_staging_on_worker()
        self.assertTrue(result["success"], result)
        post.assert_called_once()


class ApiTests(TestCase):
    client_class = ApiReader

    def call(self, path="", role="PRODUCT_OWNER", body=None):
        return self.client.post(
            f"{URL}{path}", json.dumps(body or {}), content_type="application/json", HTTP_X_KIKOKON_ROLE=role,
        )

    def test_only_product_owner_and_admin_switch(self):
        for role in ("DEVELOPER", "ARCHITECT", "REVIEWER", "VIEWER"):
            with self.subTest(role=role):
                self.assertEqual(self.call(role=role, body={"reason": "Update"}).status_code, 403)
                self.assertEqual(self.call("/end", role=role).status_code, 403)
        self.assertFalse(maintenance.is_active())
        for role in ("PRODUCT_OWNER", "ADMIN"):
            with self.subTest(role=role):
                self.assertEqual(self.call(role=role, body={"reason": "Update"}).status_code, 200)
                self.assertEqual(self.call(role=role, body={"reason": "Update"}).status_code, 409)
                self.assertEqual(self.call("/end", role=role).json()["active"], False)

    def test_everyone_sees_the_state(self):
        self.assertFalse(self.client.get(URL, role="DEVELOPER").json()["active"])
        self.call(body={"reason": "Update"})
        data = self.client.get(URL, role="DEVELOPER").json()
        self.assertEqual((data["active"], data["reason"]), (True, "Update"))
        self.assertTrue(data["started_at"])

    def test_reason_is_required(self):
        self.assertEqual(self.call(body={"reason": "  "}).status_code, 422)
        self.assertFalse(maintenance.is_active())

    def test_promote_dialog_sees_running_work_before_the_maintenance(self):
        AgentExecutionRun.objects.create(status="PENDING", title="Umsetzung", started_at=timezone.now())
        self.assertEqual(self.client.get(URL).json()["running"], [])
        data = self.client.get(f"{URL}?running=true").json()
        self.assertEqual((data["active"], [item["label"] for item in data["running"]]), (False, ["Umsetzung"]))

    def test_health_stays_green_and_waiting_runs_raise_no_alarm(self):
        maintenance.begin()
        run = AgentExecutionRun.objects.create(status="PENDING")
        WorkerQueueEntry.objects.create(run=run)
        WorkerQueueEntry.objects.update(arrived_at=timezone.now() - timedelta(days=1))
        self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
        token = token_urlsafe(32)
        with override_settings(KIKOKON_METRICS_TOKEN=token):
            text = self.client.get("/api/v1/metrics", HTTP_AUTHORIZATION=f"Bearer {token}").content.decode()
        self.assertIn("\nkikokon_maintenance_active 1\n", text)
        self.assertIn("\nkikokon_queue_length 0\n", text)
        self.assertIn("\nkikokon_queue_oldest_age_seconds 0\n", text)


class DoctorTests(TestCase):
    def test_doctor_uses_the_same_switch_and_row(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, KIKOKON_DOCTOR_LOG=str(Path(directory) / "x")), \
                patch("apps.doctor.protocol.append"):
            for action, paused in (("pause", True), ("pause", True), ("resume", False)):
                output = StringIO()
                call_command("doctor_automation", action, stdout=output)
                self.assertIs(json.loads(output.getvalue())["paused"], paused)
                self.assertIs(maintenance.is_active(), paused)
        row = Maintenance.objects.get()
        self.assertEqual((row.source, row.actor, row.ended_by), ("DOCTOR",) + ("kikokon doctor",) * 2)


class ConceptTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P")
        self.thread = ProjectThread.objects.create(project=self.project, title="Konzept", thread_kind="CONCEPT")
        self.turn = self.enterContext(patch.object(concept_router.svc, "run_turn"))

    def job(self):
        self.thread.refresh_from_db()
        return self.thread.concept_job

    def start(self, background):
        with patch.object(concept_router, "run_in_background", side_effect=background):
            concept_router._start_job(self.thread.id, "message", "Frage", "po-test", token="nutzer", use_repo=True)

    def test_round_waits_with_reason_and_continues_afterwards(self):
        maintenance.begin("Umbau")

        def after(_seconds):
            self.assertEqual(self.job()["status"], "RUNNING")
            self.assertIn("Umbau", concept_router._job_view(self.thread)["wait_reason"])
            self.assertNotIn("resume", concept_router._job_view(self.thread))
            self.assertNotIn("nutzer", json.dumps(self.thread.concept_job))
            self.turn.assert_not_called()
            maintenance.end()

        with patch.object(concept_router.time, "sleep", side_effect=after) as sleep:
            self.start(lambda fn, *args: fn(*args))
        sleep.assert_called_once()
        self.turn.assert_called_once()
        self.assertEqual(self.job()["status"], "DONE")

    def test_restart_before_background_thread(self):
        maintenance.begin("Umbau")
        self.start(Mock())
        job = self.job()
        self.assertIn("resume", job)
        self.assertNotIn("nutzer", json.dumps(job))
        self.assertIn("Umbau", job["wait_reason"])
        maintenance.end()
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(days=1)), \
                patch.object(concept_router, "run_in_background", side_effect=lambda fn, *args: fn(*args)):
            self.assertEqual(concept_router.resume_waiting_jobs(), 1)
        self.assertEqual(self.turn.call_args.kwargs["user_token"], "nutzer")

    def test_waiting_round_survives_a_restart(self):
        class Restart(BaseException):
            pass

        maintenance.begin()
        with patch.object(concept_router.time, "sleep", side_effect=Restart), self.assertRaises(Restart):
            self.start(lambda fn, *args: fn(*args))
        self.assertEqual(concept_router.resume_waiting_jobs(), 0)  # Der andere Prozess lebt vielleicht noch.
        job = self.job()
        job["started_at"] = (timezone.now() - timedelta(days=2)).isoformat()
        ProjectThread.objects.update(concept_job=job)
        self.assertEqual(concept_router._job_view(self.thread)["status"], "RUNNING")
        maintenance.end()
        with patch.object(concept_router, "run_in_background", side_effect=lambda fn, *args: fn(*args)):
            self.assertEqual(concept_router.resume_waiting_jobs(), 1)
        self.turn.assert_called_once()
        self.assertEqual(self.turn.call_args.args[1], "Frage")
        self.assertEqual(self.turn.call_args.kwargs["user_token"], "nutzer")
        self.assertEqual(self.job()["status"], "DONE")


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class ConceptQueueTests(QueueSetup, TestCase):
    def test_later_run_waits_for_sleeping_round(self):
        thread = ProjectThread.objects.create(project=Project.objects.create(name="P"), thread_kind="CONCEPT")
        maintenance.begin()
        with patch.object(concept_router, "run_in_background") as background:
            concept_router._start_job(thread.pk, "message", "Frage", "po-test")
        later = self.enqueue("Danach")
        # Grobe Uhren liefern für beide sonst denselben Zeitpunkt.
        WorkerQueueEntry.objects.filter(run=later).update(arrived_at=timezone.now() + timedelta(seconds=1))
        maintenance.end()
        self.assertEqual(WorkerQueueEntry.objects.get(run=later).state, WAITING)

        def turn(th, *args, **kwargs):
            worker_queue.dispatch()
            self.assertEqual(WorkerQueueEntry.objects.get(run=later).state, WAITING)
            worker_queue.execute_concept(th, cli="agy", actor="po-test", prompt="Frage", cwd=None)

        fn, *args = background.call_args.args
        with patch.object(concept_router.svc, "run_turn", side_effect=turn), \
                patch.object(WorkerService, "execute_cli", return_value={"success": True}) as execute, \
                patch.object(worker_queue.time, "sleep", side_effect=AssertionError):
            fn(*args)
        execute.assert_called_once()
        worker_queue.dispatch()
        self.assertEqual(WorkerQueueEntry.objects.get(run=later).state, ASSIGNED)

    def held_round(self, **job):
        """Eine während der Wartung angenommene Runde. Liefert Thread und den Aufruf ihres Hintergrund-Threads."""
        thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), thread_kind="CONCEPT", ai_provider="worker-agy",
        )
        maintenance.begin()
        with patch.object(concept_router, "run_in_background") as background:
            concept_router._start_job(thread.pk, "message", "Frage", "po-test")
        thread.refresh_from_db()
        thread.concept_job = {**thread.concept_job, **job}
        thread.save(update_fields=["concept_job"])
        return thread, background.call_args.args

    def run_round(self, call, **execute):
        def turn(th, *args, **kwargs):
            worker_queue.execute_concept(th, cli="agy", actor="po-test", prompt="Frage", cwd=None)

        fn, *args = call
        with patch.object(concept_router.svc, "run_turn", side_effect=turn), \
                patch.object(WorkerService, "execute_cli", return_value={"success": True}) as cli, \
                patch.object(worker_queue.time, "sleep", side_effect=AssertionError):
            fn(*args)
        return cli

    def test_round_does_not_expire_after_a_long_maintenance(self):
        old = (timezone.now() - timedelta(hours=8)).isoformat()
        thread, call = self.held_round()
        job = {**thread.concept_job, "resume": {**thread.concept_job["resume"], "since": old}}
        ProjectThread.objects.filter(pk=thread.pk).update(concept_job=job)
        maintenance.end()
        self.run_round(call).assert_called_once()
        thread.refresh_from_db()
        self.assertEqual(thread.concept_job["status"], "DONE", thread.concept_job)

    def test_round_interrupted_before_it_is_queued_is_resumed(self):
        class Restart(BaseException):
            pass

        thread, (fn, *args) = self.held_round()
        maintenance.end()
        with patch.object(concept_router.svc, "run_turn", side_effect=Restart), self.assertRaises(Restart):
            fn(*args)
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(minutes=5)), \
                patch.object(concept_router, "run_in_background") as background:
            self.assertEqual(concept_router.resume_waiting_jobs(), 1)
        self.run_round(background.call_args.args).assert_called_once()
        thread.refresh_from_db()
        self.assertEqual(thread.concept_job["status"], "DONE", thread.concept_job)
        self.assertNotIn("resume", thread.concept_job)

    def test_later_run_waits_for_a_round_interrupted_long_ago(self):
        self.held_round(started_at=(timezone.now() - timedelta(hours=1)).isoformat())
        later = self.enqueue("Danach")
        WorkerQueueEntry.objects.filter(run=later).update(arrived_at=timezone.now() + timedelta(seconds=1))
        maintenance.end()
        self.assertEqual(WorkerQueueEntry.objects.get(run=later).state, WAITING)
        # Kommt die Runde trotzdem nicht zurück, hält sie die Warteschlange nicht für immer auf.
        with patch.object(worker_queue, "PROCESS_STARTED", timezone.now() - timedelta(hours=1)):
            Maintenance.objects.update(ended_at=timezone.now() - timedelta(minutes=11))
            worker_queue.dispatch()
        self.assertEqual(WorkerQueueEntry.objects.get(run=later).state, ASSIGNED)

    def test_round_in_the_queue_does_not_delay_ready_and_keeps_its_place(self):
        project = Project.objects.create(name="P")
        thread = ProjectThread.objects.create(
            project=project, title="Konzept", thread_kind="CONCEPT",
            concept_job={"status": "RUNNING", "kind": "message", "input": "Frage", "runner": "r", "started_at": timezone.now().isoformat()},
        )
        thread.maintenance_wait = concept_router._WaitingRound(thread.pk, "r", None, False)
        seen = []

        def wait(_seconds):
            seen.append(maintenance.open_items())
            run = WorkerQueueEntry.objects.get().run_id
            self.assertEqual(ProjectThread.objects.get().concept_job["resume"]["run_id"], str(run))
            maintenance.end()

        with maintenance.work("KI-Runde im Konzept"):
            maintenance.begin("Umbau")
            with patch.object(worker_queue.time, "sleep", side_effect=wait), \
                    patch.object(WorkerService, "execute_cli", return_value={"success": True, "output": "ok"}) as execute:
                result = worker_queue.execute_concept(thread, cli="agy", actor="po-test", prompt="Frage", cwd=None)
        self.assertEqual(seen, [[]])
        self.assertTrue(result["success"], result)
        execute.assert_called_once()
        self.assertNotIn("resume", ProjectThread.objects.get().concept_job)

    def test_restart_takes_over_the_place_in_the_queue(self):
        run = AgentExecutionRun.objects.create(status="PENDING", phase="WARTET")
        entry = WorkerQueueEntry.objects.create(run=run)
        arrived = timezone.now() - timedelta(days=1)
        WorkerQueueEntry.objects.filter(pk=entry.pk).update(arrived_at=arrived)
        self.assertEqual(worker_queue.withdraw_concept(str(run.pk)), arrived)
        run.refresh_from_db()
        self.assertEqual((run.status, WorkerQueueEntry.objects.count()), ("WARNING", 0))


class DeadlineTests(TestCase):
    """Wartefristen ruhen in der Wartung und beginnen danach neu."""

    def setUp(self):
        self.old = timezone.now() - timedelta(days=2)

    def expired(self, overdue):
        self.assertTrue(overdue(), "vor der Wartung")
        maintenance.begin("Umbau")
        self.assertFalse(overdue(), "in der Wartung")
        maintenance.end()
        self.assertFalse(overdue(), "gleich nach der Wartung")
        Maintenance.objects.update(started_at=self.old, ended_at=self.old + timedelta(hours=1))
        self.assertTrue(overdue(), "lange nach der Wartung")

    def test_wait_for_ci(self):
        run = AutomationRun(context={"ci_wait_started_at": self.old.isoformat()})
        self.expired(lambda: automation._ci_wait_elapsed(run) > 3600)

    def test_runs_without_a_place_in_the_queue(self):
        run = AgentExecutionRun.objects.create(status="PENDING")
        AgentExecutionRun.objects.update(created_at=self.old)
        self.expired(lambda: router.stale_pending_runs(timezone.now()).filter(pk=run.pk).exists())

    def test_waiting_verify_run(self):
        from .models import VerifyRun

        task = Task.objects.create(project=Project.objects.create(name="P"), title="T")

        def overdue():
            AgentExecutionRun.objects.all().delete()
            execution = AgentExecutionRun.objects.create(task=task, status="PENDING", phase="WARTET")
            run = VerifyRun.objects.create(task=task, head_sha="a" * 40, job_id="b" * 32, execution_run=execution, timeout_sec=60)
            WorkerQueueEntry.objects.create(run=execution)
            WorkerQueueEntry.objects.update(arrived_at=self.old)
            verify_runs.end_overdue_waits(timezone.now())
            run.refresh_from_db()
            return run.state == "FAILED"

        self.expired(overdue)

    def test_release_run_waiting_for_the_build(self):
        from . import release_automation
        from .models import ReleaseAutomationRun

        project = Project.objects.create(name="P")
        release = ProjectRelease.objects.create(project=project, title="R", version="1.0.0")
        task = Task.objects.create(project=project, title="T")
        gate = {"task_id": str(task.pk), "waiting_since": self.old.isoformat(), "reason": "Build läuft",
                "target_branch": "main"}

        def overdue():
            ReleaseAutomationRun.objects.all().delete()
            run = ReleaseAutomationRun.objects.create(release=release, state="ACTIVE", current_task=task, context={"build_gate": gate})
            with patch.object(release_automation, "_evaluate_gate", return_value=("WAIT", "Build läuft", {})):
                release_automation._gate_step(run)
            run.refresh_from_db()
            return run.halt_code == "BUILD_MISSING"

        self.expired(overdue)


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class OtherStartTests(QueueSetup, TestCase):
    def setUp(self):
        super().setUp()
        maintenance.begin("Umbau")

    def test_repo_setup_is_refused_before_saving(self):
        from .models_workers import WorkerRepoSetup

        project = Project.objects.create(name="P", repo_path="repo", git_url="https://example.org/po-test/repo.git")
        token = token_urlsafe(32)
        with override_settings(KIKOKON_API_TOKEN=token, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="admin-test"):
            response = self.client.post(
                f"/api/v1/workers/{self.worker.pk}/repos/{project.pk}", "{}", content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )
        self.assertEqual(response.status_code, 423, response.content)
        self.assertFalse(WorkerRepoSetup.objects.exists())

    def test_audit_is_refused_before_saving(self):
        response = self.client.post(
            "/api/v1/ai/claude-audit", json.dumps({"target_name": "a.py", "code_content": "x = 1"}), content_type="application/json",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(response.status_code, 423, response.content)
        self.assertFalse(AgentExecutionRun.objects.exists())

    def test_audit_begun_before_the_maintenance_finishes(self):
        from . import code_audit

        now = timezone.now()
        run = AgentExecutionRun.objects.create(status="PENDING", started_at=now, title="Sicherheits-Audit", audit={"files": []})
        permits = []
        with patch.object(code_audit, "_execute", side_effect=lambda *_: permits.append(maintenance.current_permit())), \
                patch.object(router, "close_old_connections"), patch.object(router, "_preparation_heartbeat"):
            code_audit._run(run.pk, "x", "", None, None, "", "")
        self.assertIsNotNone(permits[0])

    def test_previews_stay_queued(self):
        from apps.projects import services_apex_preview

        from . import pr_previews

        with patch.object(pr_previews, "_check_slot") as slot, patch.object(services_apex_preview, "_run") as apex:
            pr_previews._run(1)
            services_apex_preview.run(1)
            slot.assert_not_called()
            apex.assert_not_called()
            maintenance.end()
            pr_previews._run(1)
            services_apex_preview.run(1)
        slot.assert_called_once()
        apex.assert_called_once()

    def test_worktree_changes_name_the_reason_and_send_nothing(self):
        from .sandbox_service import TaskWorktreeService

        task = Task.objects.create(project=Project.objects.create(name="P", repo_path="repo"), title="T")
        with patch("requests.post") as post:
            result = TaskWorktreeService(worker=self.worker)._request_worktree("prepare", {}, task=task)
        post.assert_not_called()
        self.assertIn("Umbau", result["message"])

    def test_grooming_is_refused_before_saving(self):
        project = Project.objects.create(name="P")
        response = self.client.post(
            "/api/v1/grooming/sessions", json.dumps({"project_id": str(project.pk)}), content_type="application/json",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(response.status_code, 423, response.content)
        self.assertIn("Umbau", response.json()["detail"])


@skipUnless(connection.vendor == "sqlite", "SQLite-Sperren")
@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class CatchUpTests(QueueSetup, TestCase):
    """Was in der Wartung ruht, läuft danach, egal wer sie beendet und ob der Server dazwischen neu startet."""

    def setUp(self):
        from apps.projects import dummy_stage

        super().setUp()
        self.stages = dummy_stage
        self.project = Project.objects.create(name="P")
        self.stage = ProjectStage.objects.create(project=self.project, name="Vorschau", role="TEST", dummy_mode="all")
        self.deploy = self.enterContext(patch.object(
            dummy_stage, "execute_stage_deploy", return_value=Mock(success=True, message=""),
        ))
        self.enterContext(patch.object(dummy_stage, "_stages_for_build", return_value=[self.stage]))
        self.background_previews = self.enterContext(patch.object(
            dummy_stage, "run_in_background", side_effect=lambda fn, *args: fn(*args),
        ))

    def report_build(self):
        from apps.cicd.models import BuildRun

        build = BuildRun.objects.create(branch="main", status="SUCCESS", commit_sha="a" * 40)
        self.stages.schedule_preview_stage_refresh_for_build(build)

    def merge_dummy(self):
        task = Task.objects.create(project=self.project, title="T", ui_phase="DUMMY")
        self.stages.schedule_preview_stage_refresh(task)

    def end_by_app(self):
        maintenance.end()

    def end_by_app_and_restart(self):
        self.background_previews.side_effect = None  # Der Prozess endet, bevor sein Thread beginnt.
        maintenance.end()
        self.background_previews.side_effect = lambda fn, *args: fn(*args)

    def end_by_doctor(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, KIKOKON_DOCTOR_LOG=str(Path(directory) / "x")), \
                patch("apps.doctor.protocol.append"):
            call_command("doctor_automation", "resume", stdout=StringIO())

    def end_by_old_doctor(self):
        SystemSettings.objects.update(automation_paused=False)

    def begin_by_app(self):
        maintenance.begin("Umbau")

    def begin_by_old_doctor(self):
        SystemSettings.objects.update(automation_paused=True)

    def server_ticks(self):
        for _ in range(3):
            maintenance.tick()

    def test_previews_are_refreshed_once_however_the_maintenance_ends(self):
        for begin in (self.begin_by_app, self.begin_by_old_doctor):
            for end in (self.end_by_app, self.end_by_app_and_restart, self.end_by_doctor, self.end_by_old_doctor):
                for postpone in (self.report_build, self.merge_dummy):
                    with self.subTest(begin=begin.__name__, end=end.__name__, postpone=postpone.__name__):
                        self.deploy.reset_mock()
                        begin()
                        postpone()
                        postpone()
                        self.server_ticks()
                        self.deploy.assert_not_called()
                        end()
                        self.server_ticks()
                        self.deploy.assert_called_once_with(self.stage)

    def test_failed_preview_is_retried_after_claim_expires(self):
        maintenance.begin()
        self.report_build()
        self.deploy.side_effect = [Mock(success=False, message="Fehler"), Mock(success=True, message="")]
        maintenance.end()
        maintenance.tick()
        self.deploy.assert_called_once()
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(hours=1)):
            self.server_ticks()
        self.assertEqual(self.deploy.call_count, 2)

    def test_interrupted_catch_up_is_repeated(self):
        class Restart(BaseException):
            pass

        maintenance.begin()
        self.report_build()
        self.deploy.side_effect = Restart
        with self.assertRaises(Restart):
            maintenance.end()
        self.deploy.side_effect = None
        maintenance.tick()
        self.deploy.assert_called_once()  # Der andere Prozess arbeitet vielleicht noch.
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(hours=1)):
            self.server_ticks()
        self.assertEqual(self.deploy.call_count, 2)

    def test_next_maintenance_keeps_what_is_still_open(self):
        maintenance.begin()
        self.report_build()
        with patch.object(self.stages, "run_in_background") as background:
            maintenance.end()
        maintenance.begin()
        fn, *args = background.call_args.args
        fn(*args)
        self.deploy.assert_not_called()
        maintenance.end()
        self.deploy.assert_called_once_with(self.stage)

    def test_build_reported_during_the_catch_up_is_not_lost(self):
        def again(_stage):
            self.deploy.side_effect = None
            maintenance.begin()
            with patch.object(maintenance, "current_permit"), patch.object(maintenance, "_permit", ContextVar("andere", default=None)):
                self.report_build()  # Der Webhook läuft in einem anderen Thread ohne Erlaubnis.
            return Mock(success=True, message="")

        maintenance.begin()
        self.report_build()
        self.deploy.side_effect = again
        maintenance.end()
        self.assertEqual(self.deploy.call_count, 1)
        maintenance.end()
        self.assertEqual(self.deploy.call_count, 2)

    def test_deleted_stage_is_dropped(self):
        maintenance.begin()
        self.report_build()
        self.stage.delete()
        maintenance.end()
        self.deploy.assert_not_called()
        self.background_previews.reset_mock()
        maintenance.tick()
        self.background_previews.assert_not_called()

    def test_reminder_is_closed_however_the_maintenance_ends(self):
        from apps.notifications.models import NotificationEvent

        SystemSettings.get_solo()
        SystemSettings.objects.update(notify_enabled=True)
        for end in (self.end_by_app, self.end_by_doctor, self.end_by_old_doctor):
            with self.subTest(end=end.__name__):
                NotificationEvent.objects.all().delete()
                maintenance.begin("Lang")
                Maintenance.objects.filter(ended_at=None).update(started_at=timezone.now() - timedelta(days=1))
                maintenance.tick()
                end()
                self.server_ticks()
                self.assertEqual(NotificationEvent.objects.filter(art="halt_ende").count(), 1)

    def test_waiting_work_starts_however_the_maintenance_ends(self):
        for end in (self.end_by_app, self.end_by_doctor, self.end_by_old_doctor):
            with self.subTest(end=end.__name__):
                AgentExecutionRun.objects.all().delete()
                maintenance.begin()
                run = self.enqueue("Eins")
                end()
                maintenance.tick()
                worker_queue.tick()
                self.assertEqual(WorkerQueueEntry.objects.get(run=run).state, ASSIGNED)


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class ConcurrentSwitchTests(QueueSetup, TransactionTestCase):
    """Eigene Verbindungen auf einer SQLite-Datei: Einschalten und Start entscheiden unter derselben Sperre."""

    def setUp(self):
        super().setUp()
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "wartung.sqlite3"
        SystemSettings.get_solo()
        with closing(sqlite3.connect(self.path)) as target:
            connection.connection.backup(target)
            target.execute("PRAGMA journal_mode=WAL")
        db = connection.copy()
        db.settings_dict["NAME"] = str(self.path)
        self.addCleanup(connections.__setitem__, "default", connections["default"])
        connections["default"] = db
        self.addCleanup(db.close)

    def parallel(self, *operations):
        barrier, results = Barrier(len(operations)), [None] * len(operations)

        def call(index, operation):
            own = connection.copy()
            own.settings_dict["NAME"] = str(self.path)
            connections["default"] = own
            try:
                barrier.wait(timeout=10)
                results[index] = operation()
            except Exception as exc:  # noqa: BLE001 - der Test wertet den Fehler aus
                results[index] = exc
            finally:
                own.close()

        threads = [Thread(target=call, args=item) for item in enumerate(operations)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        return results

    def test_no_permit_is_granted_after_the_switch(self):
        for attempt in range(15):
            with self.subTest(attempt=attempt):
                ActiveWork.objects.all().delete()

                def start():
                    permit = maintenance.Permit("Start")
                    permit.begin()
                    return "begonnen"

                def switch():
                    maintenance.begin("Test")
                    return ActiveWork.objects.count()

                started, seen = self.parallel(start, switch)
                if started == "begonnen":
                    self.assertEqual(seen, 1, "Der Start war beim Einschalten nicht sichtbar")
                else:
                    self.assertIsInstance(started, maintenance.MaintenanceActive)
                    self.assertEqual(ActiveWork.objects.count(), 0)
                maintenance.end(dispatch=False)

    def test_no_slot_is_assigned_after_the_switch(self):
        for attempt in range(10):
            with self.subTest(attempt=attempt):
                WorkerQueueEntry.objects.all().delete()
                AgentExecutionRun.objects.all().delete()
                run = AgentExecutionRun.objects.create(status="PENDING", phase="WARTET")
                WorkerQueueEntry.objects.create(run=run)

                def switch():
                    maintenance.begin("Test")
                    return WorkerQueueEntry.objects.get(run=run).state

                _, seen = self.parallel(worker_queue.dispatch, switch)
                self.assertEqual(WorkerQueueEntry.objects.get(run=run).state, seen)
                worker_queue.dispatch()
                self.assertEqual(WorkerQueueEntry.objects.get(run=run).state, seen)
                maintenance.end(dispatch=False)
