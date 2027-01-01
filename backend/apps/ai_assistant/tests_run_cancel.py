"""Tests für TW-572: Laufenden KI-Lauf auf dem Worker abbrechen (TDD)."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant import router
from apps.ai_assistant.models import (
    AgentExecutionRun,
    AutomationRun,
    ConceptAutomationRun,
    ReleaseAutomationRun,
)
from apps.ai_assistant.router import _finish_worker_run
from apps.ai_assistant.run_outcome import classify_run
from apps.ai_assistant.worker_service import WorkerService
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task


def _runtime_token() -> str:
    return "-".join(("worker", "cancel", "auth", "01"))


def _role_headers(role: str, user: str) -> dict:
    return {"HTTP_X_KIKOKON_ROLE": role, "HTTP_X_KIKOKON_USER": user}


def _mock_response(status_code: int, payload: dict):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.text = str(payload)
    return resp


class ClassifyCancelledRunTests(TestCase):
    def test_classify_run_treats_abgebrochen_as_cancelled_not_failed_or_success(self):
        verdict = classify_run(
            ok=False,
            cli_outcome="ABGEBROCHEN",
            output="",
            write_run=True,
            has_changes=True,
        )
        self.assertEqual(verdict["status"], "CANCELLED")
        self.assertEqual(verdict["cli_outcome"], "ABGEBROCHEN")
        self.assertFalse(verdict["usable"])


class CancelExecutionRunTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(
            name="Cancel-Projekt",
            repo_path="/repos/demo",
        )
        self.task = Task.objects.create(
            project=self.project,
            title="Hängender KI-Lauf",
            status="IN_PROGRESS",
        )
        self.run = AgentExecutionRun.objects.create(
            task=self.task,
            title="KI-Umsetzung",
            model_name="worker-claude-cli",
            skill_used="test-driven-development",
            status="PENDING",
            phase="LAEUFT",
            started_at=timezone.now(),
            worker_job_id="job-cancel-123",
            steps=[{"step_index": 1, "type": "STARTED", "title": "Gestartet", "detail": ""}],
        )
        cfg = SystemSettings.get_solo()
        cfg.worker_host = "192.0.2.10"
        cfg.worker_port = 8099
        cfg.save()

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_roles_other_than_po_and_admin_receive_403_without_calling_worker(self, mock_post):
        for role in ("DEVELOPER", "ARCHITECT", "OPERATOR", "SECURITY"):
            res = self.client.post(
                f"/api/v1/ai/runs/{self.run.id}/cancel",
                content_type="application/json",
                **_role_headers(role, f"user-{role.lower()}"),
            )
            self.assertEqual(res.status_code, 403, f"Rolle {role} sollte 403 erhalten")
        mock_post.assert_not_called()

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_po_cancels_running_job_with_worker_token_clean_state_and_audit_log(self, mock_post):
        mock_post.return_value = _mock_response(
            200,
            {
                "job_id": "job-cancel-123",
                "state": "DONE",
                "outcome": "CANCELLED",
                "duration_ms": 4200,
                "changed_files_count": 2,
            },
        )
        with self.assertLogs("kikokon.api", level="INFO") as logs:
            res = self.client.post(
                f"/api/v1/ai/runs/{self.run.id}/cancel",
                content_type="application/json",
                **_role_headers("PRODUCT_OWNER", "po-user"),
            )

        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertTrue(body["cancelled"])
        self.assertEqual(body["state"], "CANCELLED")

        # Worker-Endpunkt mit Worker-Token aufgerufen (ohne capabilities-Prüfung)
        mock_post.assert_called_once()
        called_url = mock_post.call_args.args[0]
        called_headers = mock_post.call_args.kwargs["headers"]
        self.assertEqual(called_url, "http://192.0.2.10:8099/jobs/job-cancel-123/cancel")
        self.assertEqual(called_headers.get("Authorization"), f"Bearer {_runtime_token()}")

        # Sauberer Endzustand am Lauf (nicht FAILED, nicht SUCCESS)
        self.run.refresh_from_db()
        self.assertEqual(self.run.status, "CANCELLED")
        self.assertEqual(self.run.cli_outcome, "ABGEBROCHEN")
        self.assertEqual(self.run.phase, "")
        self.assertEqual(self.run.cancelled_by, "po-user")
        self.assertIsNotNone(self.run.cancelled_at)
        self.assertEqual(self.run.total_duration_ms, 4200)
        self.assertEqual(self.run.steps[-1]["type"], "CANCELLED")
        self.assertIn("po-user", self.run.steps[-1]["detail"])

        # API-Antwort liefert abgebrochenen Lauf inkl. Zeitpunkt & Benutzer
        self.assertEqual(body["run"]["status"], "CANCELLED")
        self.assertEqual(body["run"]["cli_outcome"], "ABGEBROCHEN")
        self.assertEqual(body["run"]["cancelled_by"], "po-user")
        self.assertTrue(body["run"]["cancelled_at"])

        # Audit-Log enthält Lauf, Job, Benutzer und Zeitpunkt
        audit_joined = "\n".join(logs.output)
        self.assertIn(str(self.run.id), audit_joined)
        self.assertIn("job-cancel-123", audit_joined)
        self.assertIn("po-user", audit_joined)

        # Task bleibt in seinem Status und kann neu gestartet werden
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "IN_PROGRESS")
        detail = self.client.get(f"/api/v1/tasks/{self.task.id}", role="PRODUCT_OWNER", username="po-user")
        self.assertEqual(detail.status_code, 200)
        self.assertFalse(detail.json()["has_active_ai_run"])

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_admin_can_cancel_even_without_cancel_capability(self, mock_post):
        mock_post.return_value = _mock_response(
            200, {"job_id": "job-cancel-123", "state": "DONE", "outcome": "CANCELLED"}
        )
        # get_status wird gar nicht erst abgefragt; auch ohne capability "cancel" wird der Aufruf versucht
        with patch("apps.ai_assistant.worker_service.WorkerService.get_status") as mock_status:
            res = self.client.post(
                f"/api/v1/ai/runs/{self.run.id}/cancel",
                content_type="application/json",
                **_role_headers("ADMIN", "admin-user"),
            )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()["cancelled"])
        mock_status.assert_not_called()
        mock_post.assert_called_once()
        self.run.refresh_from_db()
        self.assertEqual(self.run.status, "CANCELLED")
        self.assertEqual(self.run.cancelled_by, "admin-user")

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_worker_404_keeps_run_unchanged_without_error(self, mock_post):
        mock_post.return_value = _mock_response(404, {"error": "Job nicht gefunden."})
        res = self.client.post(
            f"/api/v1/ai/runs/{self.run.id}/cancel",
            content_type="application/json",
            **_role_headers("PRODUCT_OWNER", "po-user"),
        )
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertFalse(body["cancelled"])
        self.assertEqual(body["state"], "NOT_FOUND")
        self.assertIn("404", body["message"])

        self.run.refresh_from_db()
        self.assertEqual(self.run.status, "PENDING")
        self.assertEqual(self.run.cli_outcome, "")
        self.assertIsNone(self.run.cancelled_at)
        self.assertEqual(self.run.cancelled_by, "")
        self.assertEqual(len(self.run.steps), 1)

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_worker_already_finished_keeps_run_unchanged_without_error(self, mock_post):
        mock_post.return_value = _mock_response(
            200, {"job_id": "job-cancel-123", "state": "DONE", "outcome": "OK", "success": True}
        )
        res = self.client.post(
            f"/api/v1/ai/runs/{self.run.id}/cancel",
            content_type="application/json",
            **_role_headers("PRODUCT_OWNER", "po-user"),
        )
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertFalse(body["cancelled"])
        self.assertEqual(body["state"], "ALREADY_FINISHED")
        self.assertIn("bereits beendet", body["message"])

        self.run.refresh_from_db()
        self.assertEqual(self.run.status, "PENDING")
        self.assertIsNone(self.run.cancelled_at)
        self.assertEqual(len(self.run.steps), 1)

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_finish_worker_run_does_not_overwrite_cancelled_run(self, mock_post):
        mock_post.return_value = _mock_response(
            200, {"job_id": "job-cancel-123", "state": "DONE", "outcome": "CANCELLED"}
        )
        res = self.client.post(
            f"/api/v1/ai/runs/{self.run.id}/cancel",
            content_type="application/json",
            **_role_headers("PRODUCT_OWNER", "po-user"),
        )
        self.assertEqual(res.status_code, 200)
        # Hintergrund-Polling trifft kurz danach mit outcome=CANCELLED ein
        _finish_worker_run(
            self.run.id,
            {"success": False, "cli_outcome": "ABGEBROCHEN", "error": "cancelled", "output": "", "duration_ms": 1200},
            {"task_id": str(self.task.id), "cli": "claude", "write_run": True},
        )
        self.run.refresh_from_db()
        self.assertEqual(self.run.status, "CANCELLED")
        self.assertEqual(self.run.cli_outcome, "ABGEBROCHEN")
        self.assertEqual(self.run.cancelled_by, "po-user")
        self.assertIsNotNone(self.run.cancelled_at)

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_cancel_halts_active_task_and_release_automation_runs_instead_of_starting_next_task(self, mock_post):
        release = ProjectRelease.objects.create(project=self.project, version="v1.0.0", title="Release 1")
        self.task.release = release
        self.task.release_position = 1
        self.task.save(update_fields=["release", "release_position"])
        next_task = Task.objects.create(
            project=self.project,
            release=release,
            release_position=2,
            title="Nächster Task im Release",
            status="TODO",
        )
        auto_run = AutomationRun.objects.create(
            task=self.task,
            state="ACTIVE",
            step="EVALUATE",
            execution_run=self.run,
            triggered_by="po-user",
        )
        release_run = ReleaseAutomationRun.objects.create(
            release=release,
            state="ACTIVE",
            current_task=self.task,
            current_run=auto_run,
            triggered_by="po-user",
        )
        mock_post.return_value = _mock_response(
            200, {"job_id": "job-cancel-123", "state": "DONE", "outcome": "CANCELLED"}
        )

        res = self.client.post(
            f"/api/v1/ai/runs/{self.run.id}/cancel",
            content_type="application/json",
            **_role_headers("PRODUCT_OWNER", "po-user"),
        )
        self.assertEqual(res.status_code, 200, res.content)

        auto_run.refresh_from_db()
        self.assertEqual(auto_run.state, "HALTED")
        self.assertEqual(auto_run.halt_code, "RUN_CANCELLED")
        self.assertIn("abgebrochen", auto_run.halt_reason.lower())
        self.assertIn("po-user", auto_run.halt_reason)
        self.assertIn("retry_run", auto_run.halt_actions)

        release_run.refresh_from_db()
        self.assertEqual(release_run.state, "HALTED")
        self.assertEqual(release_run.halt_code, "RUN_CANCELLED")
        self.assertIn("abgebrochen", release_run.halt_reason.lower())
        # Der nächste Task wurde NICHT gestartet
        self.assertEqual(release_run.current_task_id, self.task.id)
        next_task.refresh_from_db()
        self.assertEqual(next_task.status, "TODO")
        self.assertFalse(AutomationRun.objects.filter(task=next_task).exists())

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_cancel_halts_active_concept_automation_run(self, mock_post):
        thread = ProjectThread.objects.create(project=self.project, title="Konzept Abbruch")
        self.task.thread = thread
        self.task.save(update_fields=["thread"])
        next_task = Task.objects.create(
            project=self.project,
            thread=thread,
            title="Zweiter Konzept-Task",
            status="TODO",
        )
        auto_run = AutomationRun.objects.create(
            task=self.task,
            state="ACTIVE",
            step="EVALUATE",
            execution_run=self.run,
            triggered_by="po-user",
        )
        concept_run = ConceptAutomationRun.objects.create(
            thread=thread,
            state="ACTIVE",
            current_task=self.task,
            current_run=auto_run,
            triggered_by="po-user",
        )
        mock_post.return_value = _mock_response(
            200, {"job_id": "job-cancel-123", "state": "DONE", "outcome": "CANCELLED"}
        )

        res = self.client.post(
            f"/api/v1/ai/runs/{self.run.id}/cancel",
            content_type="application/json",
            **_role_headers("ADMIN", "admin-user"),
        )
        self.assertEqual(res.status_code, 200, res.content)

        concept_run.refresh_from_db()
        self.assertEqual(concept_run.state, "HALTED")
        self.assertIn("abgebrochen", concept_run.halt_reason.lower())
        self.assertEqual(concept_run.current_task_id, self.task.id)
        next_task.refresh_from_db()
        self.assertEqual(next_task.status, "TODO")

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_already_finished_db_run_and_active_ai_run_id_on_task(self, mock_post):
        detail_running = self.client.get(
            f"/api/v1/tasks/{self.task.id}",
            role="PRODUCT_OWNER", username="po-user",
        )
        self.assertEqual(detail_running.status_code, 200)
        self.assertEqual(detail_running.json()["active_ai_run_id"], str(self.run.id))

        self.run.status = "SUCCESS"
        self.run.phase = ""
        self.run.save(update_fields=["status", "phase"])
        res = self.client.post(
            f"/api/v1/ai/runs/{self.run.id}/cancel",
            content_type="application/json",
            **_role_headers("PRODUCT_OWNER", "po-user"),
        )
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertFalse(body["cancelled"])
        self.assertEqual(body["state"], "ALREADY_FINISHED")
        mock_post.assert_not_called()

        detail_after = self.client.get(
            f"/api/v1/tasks/{self.task.id}",
            role="PRODUCT_OWNER", username="po-user",
        )
        self.assertIsNone(detail_after.json()["active_ai_run_id"])

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_a_job_still_being_stopped_keeps_the_run_open_before_and_after_the_reserve(self, mock_post):
        mock_post.return_value = _mock_response(503, {"error": "Prozesse laufen noch.", "code": "JOB_STOPPING"})
        for hours in (0, 48):
            with self.subTest(hours=hours):
                AgentExecutionRun.objects.filter(pk=self.run.pk).update(started_at=timezone.now() - timedelta(hours=hours))
                res = self.client.post(
                    f"/api/v1/ai/runs/{self.run.id}/cancel",
                    content_type="application/json",
                    **_role_headers("PRODUCT_OWNER", "po-user"),
                )
                self.assertEqual(res.status_code, 200)
                self.assertEqual((res.json()["cancelled"], res.json()["state"]), (False, "STOPPING"))
                self.assertIn("Neustart des Worker-Rechners", res.json()["message"])
                self.run.refresh_from_db()
                self.assertEqual((self.run.status, self.run.cancelled_at), ("PENDING", None))
        # Die Abfrage läuft weiter und übernimmt das Ende, sobald der Worker es meldet.
        with patch.object(WorkerService, "get_job", return_value=(200, {"state": "DONE", "outcome": "CANCELLED", "success": False})), \
                patch.object(router, "run_in_background", side_effect=lambda fn, *args: fn(*args)):
            router.resume_orphaned_job_runs()
        self.run.refresh_from_db()
        self.assertEqual(self.run.cli_outcome, "ABGEBROCHEN")

    @override_settings(WORKER_HOST="192.0.2.10", WORKER_PORT=8099, WORKER_TOKEN=_runtime_token())
    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_worker_401_returns_502_and_keeps_run_unchanged(self, mock_post):
        mock_post.return_value = _mock_response(401, {"error": "Unauthorized"})
        res = self.client.post(
            f"/api/v1/ai/runs/{self.run.id}/cancel",
            content_type="application/json",
            **_role_headers("PRODUCT_OWNER", "po-user"),
        )
        self.assertEqual(res.status_code, 502)
        self.run.refresh_from_db()
        self.assertEqual(self.run.status, "PENDING")
        self.assertIsNone(self.run.cancelled_at)
