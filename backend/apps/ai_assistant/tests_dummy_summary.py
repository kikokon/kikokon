"""TW-311: Abstimmung am Dummy zusammenfassen – asynchroner KI-Vorschlag bei „Dummy freigeben“."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun
from apps.ai_assistant.router import _fail_run, _finish_worker_run
from apps.collaboration.models import Comment
from apps.projects.models import Application, Project, ProjectApplication
from apps.tasks.models import Task


def _profile(*_args, **_kwargs):
    return {"id": "worker-claude", "adapter": "claude", "kind": "CLI", "enabled": True}


class DummyApprovalSummaryTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Kundenportal")
        self.app = Application.objects.create(name="Portal", dummy_profile="WEB_MOCK")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        self.task = Task.objects.create(
            title="Bestellübersicht",
            description="## Akzeptanzkriterien\n- Tabelle mit Bestellungen anzeigen",
            project=self.project,
            application=self.app,
            ui_phase=Task.UiPhase.DUMMY,
            status="REVIEW",
            dummy_state={"round": 2},
            forgejo_pr_number=123,
            forgejo_pr_url="https://forgejo.test/pulls/123",
            forgejo_pr_merged=True,
        )

    def _approve(self, role="PRODUCT_OWNER"):
        return self.client.post(
            f"/api/v1/tasks/{self.task.pk}/dummy/approve",
            content_type="application/json",
            HTTP_X_KIKOKON_USER="morgan",
            HTTP_X_KIKOKON_ROLE=role,
        )

    @patch("apps.ai_assistant.dummy_summary.resolve_analysis_profile", side_effect=_profile)
    @patch("apps.ai_assistant.router.run_in_background")
    def test_approve_queues_async_summary_with_customer_comments_and_excludes_ai_precheck(self, mock_bg, _mock_profile):
        Comment.objects.create(
            task=self.task,
            author_name="Erika (Vorschau)",
            is_ai_agent=False,
            kind=Comment.KIND_HINT,
            content="**Vorschau-Rückmeldung** von **Erika** (PR #123)\n\nSuchfeld oben links platzieren.\n\n- Seite: `/orders`\n\n![Vorschau-Screenshot](/api/v1/tasks/attachments/00000000-0000-0000-0000-000000000001/file)",
        )
        Comment.objects.create(
            task=self.task,
            author_name="Pilotkunde (Vorschau)",
            is_ai_agent=False,
            kind=Comment.KIND_HINT,
            content="**Vorschau-Empfehlung („Passt so“)** von **Pilotkunde** (PR #123)\n\nFilterleiste passt.",
        )
        Comment.objects.create(
            task=self.task,
            author_name="KI-Umsetzung",
            is_ai_agent=True,
            kind=Comment.KIND_HINT,
            content="Interner KI-Bericht, nicht für Kundenabstimmung",
        )
        Comment.objects.create(
            task=self.task,
            author_name="morgan",
            is_ai_agent=False,
            kind=Comment.KIND_PRECHECK,
            content="Interne Vorprüfung: Welche Tabelle nutzen?",
        )

        resp = self._approve()
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["ui_phase"], "UMSETZUNG")
        self.assertEqual(body["status"], "TODO")
        self.assertFalse(body["has_active_ai_run"])
        self.assertFalse(body["has_ai_result"])

        summary = body["dummy_state"]["approval_summary"]
        self.assertEqual(summary["status"], "RUNNING")
        self.assertEqual(summary["round"], 2)
        self.assertEqual(summary["comment_count"], 2)
        run_id = summary["run_id"]

        run = AgentExecutionRun.objects.get(id=run_id)
        self.assertIsNone(run.task_id)
        self.assertEqual(run.queue_entry.project_id, self.project.id, "Sonst gilt die Projektzuordnung der Worker nicht.")
        self.assertEqual(run.status, "PENDING")
        self.assertIn("Runde 2", run.title)

        mock_bg.assert_called_once()
        prompt = mock_bg.call_args.args[4]
        self.assertIn("Am Dummy abgestimmt (Runde 2)", prompt)
        self.assertIn("Suchfeld oben links platzieren.", prompt)
        self.assertIn("Filterleiste passt.", prompt)
        self.assertNotIn("Interner KI-Bericht", prompt)
        self.assertNotIn("Interne Vorprüfung", prompt)
        self.assertNotIn("/api/v1/tasks/attachments/", prompt)

        # Abschluss des Worker-Laufs erzeugt den Vorschlag ohne Beschreibung direkt zu überschreiben
        _finish_worker_run(
            run.id,
            {
                "success": True,
                "cli": "claude",
                "model": "claude-sonnet",
                "output": "Hier ist die Zusammenfassung:\n\n```markdown\n### Am Dummy abgestimmt (Runde 2)\n\n- Suchfeld oben links auf `/orders` platzieren.\n- Filterleiste wie gezeigt beibehalten („Passt so“).\n```",
                "duration_ms": 320,
            },
            {"task_id": None, "cli": "worker-claude", "post_process": "dummy_approval_summary"},
        )

        detail = self.client.get(f"/api/v1/tasks/{self.task.pk}").json()
        self.assertFalse(detail["has_ai_result"])
        self.assertNotIn("Am Dummy abgestimmt", detail["description"])
        done_summary = detail["dummy_state"]["approval_summary"]
        self.assertEqual(done_summary["status"], "DONE")
        self.assertEqual(done_summary["round"], 2)
        self.assertTrue(done_summary["proposal"].startswith("## Am Dummy abgestimmt (Runde 2)"))
        self.assertIn("Suchfeld oben links", done_summary["proposal"])
        self.assertNotIn("Hier ist die Zusammenfassung", done_summary["proposal"])

    @patch("apps.ai_assistant.dummy_summary.resolve_analysis_profile", side_effect=_profile)
    @patch("apps.ai_assistant.router.run_in_background")
    def test_po_can_edit_and_apply_summary_to_description_or_discard(self, _mock_bg, _mock_profile):
        Comment.objects.create(task=self.task, author_name="Kunde", content="Spalte Status nach links.")
        self._approve()
        run_id = Task.objects.get(pk=self.task.pk).dummy_state["approval_summary"]["run_id"]
        _finish_worker_run(
            run_id,
            {"success": True, "cli": "claude", "output": "- Spalte Status nach links verschieben."},
            {"task_id": None, "cli": "worker-claude", "post_process": "dummy_approval_summary"},
        )

        # Nicht-PO darf nicht übernehmen
        forbidden = self.client.post(
            f"/api/v1/tasks/{self.task.pk}/dummy/summary/apply",
            {"text": "## Am Dummy abgestimmt (Runde 2)\n\n- Angepasst"},
            content_type="application/json",
            HTTP_X_KIKOKON_USER="dev",
            HTTP_X_KIKOKON_ROLE="DEVELOPER",
        )
        self.assertEqual(forbidden.status_code, 403)

        # Morgan passt Vorschlag an und übernimmt in die Beschreibung
        applied = self.client.post(
            f"/api/v1/tasks/{self.task.pk}/dummy/summary/apply",
            {"text": "## Am Dummy abgestimmt (Runde 2)\n\n- Spalte Status ganz nach links.\n- Export-Button ausblenden."},
            content_type="application/json",
            HTTP_X_KIKOKON_USER="morgan",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(applied.status_code, 200, applied.content)
        body = applied.json()
        self.assertIn("Tabelle mit Bestellungen anzeigen", body["description"])
        self.assertIn("## Am Dummy abgestimmt (Runde 2)", body["description"])
        self.assertIn("Export-Button ausblenden.", body["description"])
        self.assertNotIn("approval_summary", body["dummy_state"])

    @patch("apps.ai_assistant.dummy_summary.resolve_analysis_profile", side_effect=_profile)
    @patch("apps.ai_assistant.router.run_in_background")
    def test_failed_run_can_be_retried_and_discarded(self, _mock_bg, _mock_profile):
        Comment.objects.create(task=self.task, author_name="Kunde", content="Bitte Datum formatieren.")
        self._approve()
        run_id = Task.objects.get(pk=self.task.pk).dummy_state["approval_summary"]["run_id"]
        _fail_run(run_id, "worker-claude", RuntimeError("Worker schläft"))

        detail = self.client.get(f"/api/v1/tasks/{self.task.pk}").json()
        failed_summary = detail["dummy_state"]["approval_summary"]
        self.assertEqual(failed_summary["status"], "FAILED")
        self.assertIn("Worker schläft", failed_summary["error"])

        retried = self.client.post(
            f"/api/v1/tasks/{self.task.pk}/dummy/summary/retry",
            content_type="application/json",
            HTTP_X_KIKOKON_USER="morgan",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(retried.status_code, 200, retried.content)
        retry_summary = retried.json()["dummy_state"]["approval_summary"]
        self.assertEqual(retry_summary["status"], "RUNNING")
        self.assertNotEqual(retry_summary["run_id"], run_id)

        discarded = self.client.delete(
            f"/api/v1/tasks/{self.task.pk}/dummy/summary",
            HTTP_X_KIKOKON_USER="morgan",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(discarded.status_code, 200, discarded.content)
        self.assertNotIn("approval_summary", discarded.json()["dummy_state"])

    @patch("apps.ai_assistant.dummy_summary.resolve_analysis_profile", side_effect=_profile)
    @patch("apps.ai_assistant.router.run_in_background")
    def test_get_task_reconciles_finished_or_orphaned_summary_run(self, _mock_bg, _mock_profile):
        Comment.objects.create(task=self.task, author_name="Kunde", content="Farbe anpassen.")
        self._approve()
        task = Task.objects.get(pk=self.task.pk)
        run_id = task.dummy_state["approval_summary"]["run_id"]
        AgentExecutionRun.objects.filter(id=run_id).update(
            status="SUCCESS", summary="- Primärfarbe auf Blau umstellen.",
        )

        detail = self.client.get(f"/api/v1/tasks/{self.task.pk}").json()
        self.assertEqual(detail["dummy_state"]["approval_summary"]["status"], "DONE")
        self.assertIn("Primärfarbe auf Blau umstellen.", detail["dummy_state"]["approval_summary"]["proposal"])

        # Verwaiste Läufe ohne AgentExecutionRun oder abgelaufene Zeit werden sauber als FAILED markiert
        task.refresh_from_db()
        state = dict(task.dummy_state)
        state["approval_summary"] = {
            "status": "RUNNING",
            "round": 2,
            "run_id": "00000000-0000-0000-0000-000000000999",
            "started_at": (timezone.now() - timedelta(minutes=90)).isoformat(),
        }
        Task.objects.filter(pk=task.pk).update(dummy_state=state)
        detail2 = self.client.get(f"/api/v1/tasks/{self.task.pk}").json()
        self.assertEqual(detail2["dummy_state"]["approval_summary"]["status"], "FAILED")

    @patch("apps.ai_assistant.router.run_in_background")
    def test_approve_without_customer_comments_does_not_queue_summary_run(self, mock_bg):
        resp = self._approve()
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("approval_summary", resp.json()["dummy_state"])
        mock_bg.assert_not_called()
