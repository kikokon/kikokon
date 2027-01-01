"""TW-709: Einheitliches Zeitlimit, Verwaist-Frist nach Lauflimit, Neustart-Wiederaufnahme, klare Zeitlimit-Meldung."""
import json
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from apps.ai_assistant import automation, router as ai_router
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun
from apps.ai_assistant.run_outcome import classify_run
from apps.ai_assistant.worker_service import WorkerService
from apps.doctor import runs as doctor_runs
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from config.test_client import ApiReader


class WorkerExecuteTimeoutTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="R1", version="1.0")
        self.task = Task.objects.create(
            title="Zeitlimit-Task",
            project=self.project,
            release=self.release,
            status="IN_PROGRESS",
        )
        cfg = SystemSettings.get_solo()
        cfg.automation_run_timeout_minutes = 60
        cfg.save(update_fields=["automation_run_timeout_minutes"])

    def _post_execute(self, body):
        return self.client.post(
            "/api/v1/ai/worker/execute",
            data=json.dumps(body),
            content_type="application/json",
        )

    @patch("apps.ai_assistant.router.run_in_background")
    def test_dialog_omitting_timeout_uses_configured_setting(self, bg):
        resp = self._post_execute({
            "cli": "claude",
            "prompt": "Bitte umsetzen",
            "task_id": str(self.task.id),
            "use_repo_context": True,
            "use_isolated_worktree": True,
            "agent_skill": "test-driven-development",
            "async_mode": True,
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertTrue(resp.json()["success"])
        bg.assert_called_once()
        # _run_worker_async(run_id, task_id, cli, prompt, timeout_sec, ...)
        timeout_sec = bg.call_args.args[5]
        self.assertEqual(timeout_sec, 3600)
        run = AgentExecutionRun.objects.get(id=resp.json()["run_id"])
        self.assertEqual((run.resume_context or {}).get("timeout_sec"), 3600)

    @patch("apps.ai_assistant.router.run_in_background")
    def test_higher_timeout_in_request_is_capped_to_setting(self, bg):
        resp = self._post_execute({
            "cli": "claude",
            "prompt": "Bitte umsetzen",
            "timeout_sec": 7200,
            "task_id": str(self.task.id),
            "use_repo_context": True,
            "use_isolated_worktree": True,
            "agent_skill": "test-driven-development",
            "async_mode": True,
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(bg.call_args.args[5], 3600)

    @patch("apps.ai_assistant.router.run_in_background")
    def test_sync_run_uses_configured_setting(self, bg):
        run, _ = ai_router.start_sync_run(self.task, self.project.repo_path, "main", cli="claude")
        bg.assert_called_once()
        self.assertEqual(bg.call_args.args[5], 3600)
        self.assertEqual((run.resume_context or {}).get("timeout_sec"), 3600)

    @patch("apps.ai_assistant.router.run_in_background")
    def test_refinement_keeps_its_own_timeout_limit(self, bg):
        # Auch bei 60 Min. Einstellung bleibt die Schärfung bei ihrem eigenen Limit (900 s)
        resp = self._post_execute({
            "cli": "claude",
            "prompt": "Nachschärfen",
            "timeout_sec": 900,
            "task_id": str(self.task.id),
            "use_repo_context": True,
            "use_isolated_worktree": False,
            "agent_skill": "grill-me",
            "allow_refinement_skill": True,
            "async_mode": True,
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(bg.call_args.args[5], 900)

        # Auch bei kleinerer Einstellung (10 Min.) behält die Schärfung ihre 900 s
        AgentExecutionRun.objects.all().delete()
        bg.reset_mock()
        cfg = SystemSettings.get_solo()
        cfg.automation_run_timeout_minutes = 10
        cfg.save(update_fields=["automation_run_timeout_minutes"])
        resp2 = self._post_execute({
            "cli": "claude",
            "prompt": "Nachschärfen",
            "timeout_sec": 900,
            "task_id": str(self.task.id),
            "use_repo_context": True,
            "use_isolated_worktree": False,
            "agent_skill": "grill-me",
            "allow_refinement_skill": True,
            "async_mode": True,
        })
        self.assertEqual(resp2.status_code, 200, resp2.content)
        self.assertEqual(bg.call_args.args[5], 900)


class StaleLimitAndRestartTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.task = Task.objects.create(title="Langer Lauf", project=self.project, status="IN_PROGRESS")
        cfg = SystemSettings.get_solo()
        cfg.automation_run_timeout_minutes = 60
        cfg.save(update_fields=["automation_run_timeout_minutes"])

    def _check_db_laeufe(self):
        stdout = StringIO()
        with patch("apps.ai_assistant.worker_service.is_cli_worker_enabled", return_value=True), \
                patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={
                    "is_awake": True, "agent_reachable": True,
                }), \
                patch("apps.projects.secret_box.key_configured", return_value=True):
            try:
                call_command("doctor_check_db", "--json", stdout=stdout)
            except SystemExit:
                pass
        report = json.loads(stdout.getvalue())
        return {p["id"]: p for p in report["punkte"]}["laeufe"]

    def test_fifty_minute_run_is_not_stale_at_sixty_minute_setting_including_doctor(self):
        now = timezone.now()
        run = AgentExecutionRun.objects.create(
            task=self.task,
            title="Langer Lauf",
            status="PENDING",
            phase="LAEUFT",
            model_name="worker-claude-cli",
            skill_used="none",
            started_at=now - timedelta(minutes=50),
            resume_context={"cli": "claude", "timeout_sec": 3600, "write_run": True},
        )
        AgentExecutionRun.objects.filter(pk=run.pk).update(created_at=now - timedelta(minutes=50))

        # Weder stale_pending_runs noch reconcile noch doctor/runs noch doctor_check_db melden ihn als verwaist
        self.assertEqual(list(ai_router.stale_pending_runs(now)), [])
        self.assertEqual(ai_router.reconcile_stale_pending_runs(), 0)
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")

        doctor_ki_runs = dict(doctor_runs.stale_runs(now))["KI"]
        self.assertEqual(list(doctor_ki_runs), [])

        def only_reads(execute, sql, params, many, context):
            self.assertIn(sql.split()[0].upper(), {"SELECT", "PRAGMA"})
            return execute(sql, params, many, context)

        with connection.execute_wrapper(only_reads):
            laeufe_point = self._check_db_laeufe()
        self.assertEqual(laeufe_point["stufe"], "ok")

        # Auch am Task gilt der laufende 50-Minuten-Lauf noch als aktiv
        task_detail = self.client.get(f"/api/v1/tasks/{self.task.id}").json()
        self.assertTrue(task_detail["has_active_ai_run"])
        self.assertEqual(task_detail["active_ai_run_id"], str(run.id))

    def test_run_exceeding_limit_plus_reserve_without_heartbeat_is_stale_everywhere(self):
        now = timezone.now()
        run = AgentExecutionRun.objects.create(
            task=self.task,
            title="Verwaister langer Lauf",
            status="PENDING",
            phase="LAEUFT",
            model_name="worker-claude-cli",
            skill_used="none",
            started_at=now - timedelta(minutes=66),
            resume_context={"cli": "claude", "timeout_sec": 3600, "write_run": True},
        )
        AgentExecutionRun.objects.filter(pk=run.pk).update(created_at=now - timedelta(minutes=66))

        self.assertEqual(list(ai_router.stale_pending_runs(now).values_list("id", flat=True)), [run.id])
        self.assertEqual(list(dict(doctor_runs.stale_runs(now))["KI"].values_list("id", flat=True)), [run.id])
        laeufe_point = self._check_db_laeufe()
        self.assertEqual(laeufe_point["stufe"], "warnung")

        self.assertEqual(ai_router.reconcile_stale_pending_runs(), 1)
        run.refresh_from_db()
        self.assertEqual(run.status, "WARNING")
        self.assertEqual(run.cli_outcome, "UNTERBROCHEN")

    def test_backend_restart_during_long_run_resumes_with_remaining_time(self):
        now = timezone.now()
        run = AgentExecutionRun.objects.create(
            task=self.task,
            title="Langer Lauf mit Neustart",
            status="PENDING",
            phase="LAEUFT",
            model_name="worker-claude-cli",
            skill_used="none",
            started_at=now - timedelta(minutes=40),
            worker_job_id="job-long-60",
            poll_heartbeat_at=now - timedelta(minutes=5),
            resume_context={
                "task_id": str(self.task.id),
                "cli": "claude",
                "timeout_sec": 3600,
                "write_run": True,
                "repo_override": self.project.repo_path,
            },
        )
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            self.assertEqual(ai_router.reconcile_stale_pending_runs(), 0)
        bg.assert_called_once_with(ai_router._resume_run_async, run.id)

        done = {
            "state": "DONE",
            "outcome": "OK",
            "success": True,
            "output": "Nach Neustart abgeschlossen",
            "exit_code": 0,
            "duration_ms": 2700000,
            "model": "worker-claude-cli",
        }
        with patch.object(WorkerService, "wait_for_job", return_value=done) as wait, \
                patch.object(ai_router.TaskWorktreeService, "get_worktree_status", return_value={"exists": True, "has_changes": True}):
            ai_router._resume_run_async(run.id)

        wait.assert_called_once()
        self.assertEqual(wait.call_args.args[0], "job-long-60")
        remaining_sec = wait.call_args.args[1]
        # 60 Min. - 40 Min. = ~1200 s Restzeit
        self.assertGreater(remaining_sec, 1100)
        self.assertLessEqual(remaining_sec, 1210)
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS")


class TimeoutMessageTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="R1", version="1.0")
        self.task = Task.objects.create(
            title="Meldung-Task",
            project=self.project,
            release=self.release,
            status="IN_PROGRESS",
        )
        cfg = SystemSettings.get_solo()
        cfg.automation_run_timeout_minutes = 45
        cfg.automation_timeout_completion_enabled = False
        cfg.save(update_fields=["automation_run_timeout_minutes", "automation_timeout_completion_enabled"])

    def _finish_timeout(self, *, has_changes: bool, output: str = ""):
        run = AgentExecutionRun.objects.create(
            task=self.task,
            title="Umsetzung",
            status="PENDING",
            phase="LAEUFT",
            model_name="worker-claude-cli",
            skill_used="none",
            resume_context={"cli": "claude", "timeout_sec": 2700, "write_run": True},
        )
        ctx = {
            "task_id": str(self.task.id),
            "cli": "claude",
            "timeout_sec": 2700,
            "post_process": None,
            "actor": "po-test",
            "repo_override": self.project.repo_path,
            "implementation": False,
            "write_run": True,
        }
        res = {
            "success": False,
            "output": output,
            "error": "Zeitüberschreitung nach 2700s",
            "cli_outcome": "ZEITLIMIT",
            "exit_code": None,
            "changed_files_count": 3 if has_changes else 0,
            "duration_ms": 2700000,
        }
        with patch.object(
            ai_router.TaskWorktreeService,
            "get_worktree_status",
            return_value={"exists": True, "has_changes": has_changes},
        ):
            ai_router._finish_worker_run(run.id, res, ctx)
        run.refresh_from_db()
        return run

    def test_timeout_with_changes_has_clear_message_and_no_test_evidence(self):
        verdict = classify_run(
            ok=False, cli_outcome="ZEITLIMIT", output="", write_run=True, has_changes=True, timeout_sec=2700,
        )
        self.assertEqual(verdict["status"], "WARNING")
        self.assertFalse(verdict["usable"])
        combined = f"{verdict['title']}. {verdict['detail']}"
        self.assertIn("Zeitlimit von 45 Minuten erreicht. Der Stand im Worktree bleibt erhalten.", combined)
        self.assertIn("Ergebnis prüfen", combined)
        self.assertIn("fortsetzen", combined)
        self.assertIn("freigeben", combined)

        # Selbst wenn Teilausgaben eine Testzeile enthalten, zählt ein Zeitlimit nicht als Testnachweis
        run = self._finish_timeout(has_changes=True, output="Ran 10 tests in 0.5s\n\nOK\n")
        self.assertEqual(run.status, "WARNING")
        self.assertEqual(run.cli_outcome, "ZEITLIMIT")
        self.assertEqual(run.test_evidence, "")
        self.assertIn("Zeitlimit von 45 Minuten erreicht. Der Stand im Worktree bleibt erhalten.", run.summary)

        # Sichtbar am Task (TaskDetailOut.last_run_notice)
        detail = self.client.get(f"/api/v1/tasks/{self.task.id}").json()
        notice = detail.get("last_run_notice")
        self.assertIsNotNone(notice)
        self.assertEqual(notice["cli_outcome"], "ZEITLIMIT")
        self.assertTrue(notice["worktree_has_changes"])
        self.assertIn("Zeitlimit von 45 Minuten erreicht. Der Stand im Worktree bleibt erhalten.", notice["message"])

        # Sichtbar beim Halt des Automatiklaufs
        auto = AutomationRun.objects.create(
            task=self.task, state="ACTIVE", step="EVALUATE", execution_run=run, driver_token="tok",
        )
        automation._step_evaluate(auto, self.task)
        auto.refresh_from_db()
        self.assertEqual(auto.state, "HALTED")
        self.assertIn("Zeitlimit von 45 Minuten erreicht. Der Stand im Worktree bleibt erhalten.", auto.halt_reason)
        self.assertIn("Ergebnis prüfen", auto.halt_reason)

    def test_timeout_without_changes_explains_no_changes_in_backend_task_and_automation(self):
        run = self._finish_timeout(has_changes=False)
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(run.cli_outcome, "ZEITLIMIT")
        self.assertFalse(run.worktree_has_changes)
        self.assertIn("Zeitlimit von 45 Minuten erreicht", run.summary)
        self.assertIn("keine Änderungen", run.summary)

        detail = self.client.get(f"/api/v1/tasks/{self.task.id}").json()
        notice = detail.get("last_run_notice")
        self.assertIsNotNone(notice)
        self.assertEqual(notice["cli_outcome"], "ZEITLIMIT")
        self.assertIs(notice["worktree_has_changes"], False)
        self.assertIn("Zeitlimit von 45 Minuten erreicht", notice["message"])
        self.assertIn("keine Änderungen", notice["message"])

        auto = AutomationRun.objects.create(
            task=self.task, state="ACTIVE", step="EVALUATE", execution_run=run, driver_token="tok",
        )
        automation._step_evaluate(auto, self.task)
        auto.refresh_from_db()
        self.assertEqual(auto.state, "HALTED")
        self.assertIn("Zeitlimit von 45 Minuten erreicht", auto.halt_reason)
        self.assertIn("keine Änderungen", auto.halt_reason)
