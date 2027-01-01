"""TW-75: Modell für die KI-Aufbereitung eines Service-Desk-Tickets wählbar, Analyse abschaltbar."""
import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun
from apps.projects.models import Project
from apps.servicedesk import router as sd
from apps.servicedesk.models import ServiceDeskTicket
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task


class TicketAnalysisProfileTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/repos/tw")

    def _send(self, **extra):
        body = {"external_ticket_id": f"INC{ServiceDeskTicket.objects.count():06d}", "title": "Fehler", "description": "geht nicht",
                "project_id": str(self.project.id), **extra}
        with override_settings(WEBHOOK_SECRET="servicedesk-profile-secret"):
            return self.client.post(
                "/api/v1/servicedesk/webhook/generic",
                json.dumps(body),
                content_type="application/json",
                headers={"X-Webhook-Secret": "servicedesk-profile-secret"},
            )

    def test_without_choice_and_route_the_old_order_stays(self):
        clis, label, error = sd.resolve_ticket_analysis("")
        self.assertEqual((clis, error), ([("agy", 300), ("claude", 180)], ""))
        self.assertIn("Antigravity", label)
        res = self._send()
        self.assertEqual(res.status_code, 201, res.content)
        self.assertIn("Antigravity", res.json()["ai_reproduction_analysis"])
        self.assertTrue(res.json()["ai_reproduction_analysis"].startswith("⏳"))

    def test_choice_at_the_ticket_wins_over_the_route_and_is_named(self):
        cfg = SystemSettings.get_solo()
        cfg.ai_worker_routes = {**(cfg.ai_worker_routes or {}), "SERVICEDESK": "worker-gemini"}
        cfg.save()
        self.assertEqual(sd.resolve_ticket_analysis("")[0], [("worker-gemini", 300)])
        clis, label, error = sd.resolve_ticket_analysis("worker-claude")
        self.assertEqual((clis, label, error), ([("worker-claude", 300)], "Claude Code CLI", ""))
        res = self._send(ai_profile_id="worker-claude")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertIn("Claude Code CLI", res.json()["ai_reproduction_analysis"])

    def test_unknown_or_disabled_choice_is_rejected_and_creates_nothing(self):
        cfg = SystemSettings.get_solo()
        cfg.ai_worker_profiles = [{**p, "enabled": p["id"] != "worker-codex"} for p in cfg.ai_worker_profiles]
        cfg.save()
        for bad in ("gibt-es-nicht", "worker-codex"):
            res = self._send(ai_profile_id=bad)
            self.assertEqual(res.status_code, 400, res.content)
        self.assertEqual((ServiceDeskTicket.objects.count(), Task.objects.count()), (0, 0))
        # eine kaputte Route in den Einstellungen verhindert kein Ticket: altes Verhalten
        cfg.ai_worker_routes = {**cfg.ai_worker_routes, "SERVICEDESK": "worker-codex"}
        cfg.save()
        self.assertEqual(sd.resolve_ticket_analysis("")[0], sd.LEGACY_ANALYSIS_CLIS)
        self.assertEqual(self._send().status_code, 201)

    def test_legacy_fallback_marker_matches_old_and_new_label(self):
        # TW-492: Tickets, deren Analyse noch mit dem alten Label gestartet wurde, behalten den Claude-Fallback
        self.assertIn(sd.LEGACY_ANALYSIS_MARKER, sd.LEGACY_ANALYSIS_LABEL)
        self.assertIn(sd.LEGACY_ANALYSIS_MARKER, "⏳ Analyse läuft mit Antigravity CLI (bei Fehlschlag Claude Code CLI)")
        self.assertTrue(sd.LEGACY_ANALYSIS_LABEL.startswith("Google Antigravity CLI"))

    def test_analysis_can_be_switched_off(self):
        with patch("apps.servicedesk.router.resolve_ticket_analysis") as resolve:
            res = self._send(auto_reproduce_with_ai=False, ai_profile_id="gibt-es-nicht")
        self.assertEqual(res.status_code, 201, res.content)
        resolve.assert_not_called()
        self.assertEqual(res.json()["ai_reproduction_analysis"], "")

    def test_analysis_is_queued_as_an_ai_run_with_status_and_shows_up_under_ai_runs(self):
        res = self._send(ai_profile_id="worker-claude", **{}).json()
        ticket = ServiceDeskTicket.objects.get(id=res["id"])
        run = AgentExecutionRun.objects.get(task=ticket.created_task)
        self.assertEqual((run.status, run.model_name, run.skill_used), ("PENDING", "worker-claude-cli", "systematic-debugging"))
        self.assertTrue(run.title.startswith(f"Service-Desk-Analyse {ticket.helix_ticket_id}"))
        self.assertIn("KI-Läufe", ticket.ai_reproduction_analysis)
        listed = self.client.get("/api/v1/ai/runs").json()
        rows = listed if isinstance(listed, list) else listed.get("items", [])
        self.assertIn(str(run.id), [r["id"] for r in rows])
        # ohne Analyse entsteht kein Lauf
        other = self._send(auto_reproduce_with_ai=False).json()
        self.assertFalse(AgentExecutionRun.objects.filter(task_id=other["created_task_id"]).exists())

    def _finish(self, ticket, result):
        """Schließt den eingereihten Lauf so ab, wie es der Worker-Thread tut."""
        from apps.ai_assistant.router import _finish_worker_run

        run = AgentExecutionRun.objects.filter(task=ticket.created_task, status="PENDING").latest("created_at")
        _finish_worker_run(run.id, result, {"task_id": str(ticket.created_task_id), "cli": "x", "post_process": "servicedesk_ticket"})
        run.refresh_from_db()
        ticket.refresh_from_db()
        return run

    def test_finished_run_writes_the_result_to_ticket_and_task_and_names_the_model(self):
        ticket = ServiceDeskTicket.objects.get(id=self._send(ai_profile_id="worker-claude").json()["id"])
        run = self._finish(ticket, {"success": True, "output": "Ursache gefunden.", "model": "claude-code-cli · opus", "duration_ms": 900})
        self.assertEqual(run.status, "SUCCESS")
        self.assertTrue(ticket.ai_reproduction_analysis.startswith("_Analyse mit claude-code-cli · opus_"))
        self.assertIn("Ursache gefunden.", ticket.created_task.description)

    def test_chosen_profile_that_fails_is_not_replaced_by_another_model(self):
        ticket = ServiceDeskTicket.objects.get(id=self._send(ai_profile_id="worker-agy").json()["id"])
        run = self._finish(ticket, {"success": False, "error": "Kontingent erschöpft", "cli": "agy"})
        self.assertEqual(run.status, "FAILED")
        self.assertIn("Kontingent erschöpft", ticket.ai_reproduction_analysis)
        self.assertEqual(AgentExecutionRun.objects.filter(task=ticket.created_task).count(), 1)

    def test_old_order_starts_one_second_run_with_claude_when_a_repo_is_known(self):
        ticket = ServiceDeskTicket.objects.get(id=self._send().json()["id"])
        self._finish(ticket, {"success": False, "error": "Timeout", "cli": "agy"})
        runs = AgentExecutionRun.objects.filter(task=ticket.created_task).order_by("created_at")
        self.assertEqual([r.status for r in runs], ["FAILED", "PENDING"])
        self.assertIn("zweiter Versuch", runs[1].title)
        self.assertEqual(runs[1].model_name, "worker-claude-cli")
        self.assertTrue(ticket.ai_reproduction_analysis.startswith("⏳"))
        # auch der zweite Versuch scheitert: kein dritter
        self._finish(ticket, {"success": False, "error": "Timeout", "cli": "claude"})
        self.assertEqual(AgentExecutionRun.objects.filter(task=ticket.created_task).count(), 2)
        self.assertIn("konnte nicht abgeschlossen werden", ticket.ai_reproduction_analysis)

        # ohne Repo kein zweiter Versuch, wie bisher
        Project.objects.filter(id=self.project.id).update(repo_path="")
        ticket = ServiceDeskTicket.objects.get(id=self._send().json()["id"])
        self._finish(ticket, {"success": False, "error": "Timeout", "cli": "agy"})
        self.assertEqual(AgentExecutionRun.objects.filter(task=ticket.created_task).count(), 1)

    def test_ticket_without_an_open_run_no_longer_claims_to_be_running(self):
        waiting = self._send().json()
        orphan = self._send().json()
        old = timezone.now() - timedelta(minutes=45)
        ServiceDeskTicket.objects.filter(id__in=[waiting["id"], orphan["id"]]).update(updated_at=old)
        # der Lauf des einen Tickets wartet noch in der Schlange, der des anderen ist weg (Neustart)
        AgentExecutionRun.objects.filter(task_id=orphan["created_task_id"]).update(status="FAILED")
        listed = {t["id"]: t for t in self.client.get("/api/v1/servicedesk/tickets", role="ADMIN").json()}
        self.assertTrue(listed[waiting["id"]]["ai_reproduction_analysis"].startswith("⏳"))
        self.assertIn("nicht abgeschlossen", listed[orphan["id"]]["ai_reproduction_analysis"])

    def test_settings_accept_the_service_desk_route(self):
        cfg = SystemSettings.get_solo()
        routes = {**cfg.ai_worker_routes, "SERVICEDESK": "worker-claude"}
        res = self.client.put("/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"}, data=json.dumps({"ai_worker_routes": routes}), content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["ai_worker_routes"]["SERVICEDESK"], "worker-claude")
