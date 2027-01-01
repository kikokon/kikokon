"""TW-310: Async KI-Zuordnungsvorschlag (nutzt touch_surface), Task-Anlage und Mehrfachzuordnung für PreviewFeedback."""
import json
from base64 import b64decode
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun
from apps.ai_assistant.models_preview import PreviewFeedback, PreviewShare
from apps.ai_assistant.router import _finish_worker_run
from apps.collaboration.models import Comment
from apps.projects.models import Application, Project, ProjectApplication, ProjectStage
from apps.tasks.models import Task, TaskAttachment
from config import write_protection

BASE = "/api/v1/preview-shares"
PO_HEADERS = {
    "HTTP_AUTHORIZATION": "Bearer test-po-token",
}
PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMQUDAAAACkAGE0Zn1yAAAAAElFTkSuQmCC"


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="test-po-token",
    KIKOKON_API_TOKEN_ROLE="PRODUCT_OWNER",
    KIKOKON_API_TOKEN_USER="morgan",
    DEPLOY_ALLOWED_HOSTS=["preview.test"],
    FORGEJO_BASE_URL="http://forgejo.test",
)
class PreviewFeedbackAiAndActionsTests(TestCase):
    def setUp(self):
        dev_token = write_protection.create_token("dev", created_by="lead_dev", role="DEVELOPER")["token"]
        self.dev_headers = {"HTTP_AUTHORIZATION": f"Bearer {dev_token}"}
        self.project = Project.objects.create(name="Kundenportal")
        self.app = Application.objects.create(
            name="Portal-Web", dummy_profile="WEB_MOCK", git_url="http://forgejo.test/team/web.git", repo_path="/repo",
        )
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        self.stage = ProjectStage.objects.create(
            application=self.app, name="Vorschau", dummy_mode="all", target_url="http://preview.test:3100/",
        )
        self.story_checkout = Task.objects.create(
            title="Checkout-Formular",
            project=self.project,
            application=self.app,
            ui_phase=Task.UiPhase.DUMMY,
            status="REVIEW",
            forgejo_pr_number=101,
            forgejo_pr_merged=False,
            touch_surface={
                "status": "DONE",
                "files": ["frontend/src/pages/CheckoutPage.tsx", "frontend/src/components/CartSummary.tsx"],
                "symbols": ["CheckoutPage::renderPaymentStep"],
                "note": "Kassen-Ansicht mit Zahlungsauswahl",
            },
        )
        self.story_nav = Task.objects.create(
            title="Kopfzeile und Navigation",
            project=self.project,
            application=self.app,
            ui_phase=Task.UiPhase.DUMMY,
            status="IN_PROGRESS",
            forgejo_pr_number=102,
            forgejo_pr_merged=False,
            touch_surface={
                "status": "DONE",
                "files": ["frontend/src/components/TopNavbar.tsx"],
                "symbols": ["TopNavbar::HeaderMenu"],
                "note": "Globale Kopfzeile",
            },
        )
        self.other_app = Application.objects.create(name="Fremd-App", dummy_profile="WEB_MOCK")
        self.other_task = Task.objects.create(
            title="Fremde Story",
            application=self.other_app,
            ui_phase=Task.UiPhase.DUMMY,
            forgejo_pr_number=201,
            touch_surface={"status": "DONE", "files": ["other/Page.tsx"]},
        )

    def _create_stage_share(self, label="Pilotkunde"):
        resp = self.client.post(
            f"{BASE}/stage/{self.stage.pk}",
            {"customer_label": label, "expires_at": (timezone.now() + timedelta(days=1)).isoformat()},
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        frag = parse_qs(urlsplit(resp.json()["url"]).fragment)
        return PreviewShare.objects.get(pk=resp.json()["id"]), frag["tw-feedback"][0], frag["tw-scope"][0]

    def _send_feedback(self, token, scope, payload):
        return self.client.post(
            f"{BASE}/feedback",
            payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_TW_PREVIEW_SCOPE=scope,
        )

    @patch("apps.ai_assistant.router.run_in_background")
    def test_ambiguous_feedback_starts_async_ai_job_using_touch_surface_and_exposes_suggestion(self, mock_bg):
        _, token, scope = self._create_stage_share("Erika")
        resp = self._send_feedback(token, scope, {
            "message": "Der Bezahlen-Button ist abgeschnitten",
            "page": "/checkout",
            "target": "button.pay-now",
            "screenshot": PNG_B64,
        })
        self.assertEqual(resp.status_code, 201, resp.content)

        fb = PreviewFeedback.objects.get()
        self.assertEqual(fb.status, PreviewFeedback.Status.AMBIGUOUS)
        self.assertEqual(fb.ai_suggestion_status, PreviewFeedback.AiSuggestionStatus.RUNNING)
        self.assertIsNotNone(fb.ai_run_id)
        self.assertEqual(
            fb.ai_run.queue_entry.project_id, self.story_checkout.project_id,
            "Sonst gilt die Projektzuordnung der Worker nicht.",
        )

        # Prompt an den Worker enthält Seite, Text sowie touch_surface der offenen Dummy-PRs der Anwendung (nicht fremder Apps)
        mock_bg.assert_called_once()
        prompt = mock_bg.call_args.args[4]
        self.assertIn("/checkout", prompt)
        self.assertIn("Der Bezahlen-Button ist abgeschnitten", prompt)
        self.assertIn("frontend/src/pages/CheckoutPage.tsx", prompt)
        self.assertIn("CheckoutPage::renderPaymentStep", prompt)
        self.assertIn(self.story_checkout.task_key, prompt)
        self.assertNotIn(self.other_task.task_key, prompt)

        # Abschluss des Worker-Laufs speichert Vorschlag und Begründung
        ai_output = (
            "Analyse abgeschlossen.\n```json\n"
            + json.dumps({
                "task_key": self.story_checkout.task_key,
                "reason": "Seite /checkout und CheckoutPage.tsx aus touch_surface passen direkt zum Bezahlen-Button.",
            })
            + "\n```"
        )
        _finish_worker_run(
            fb.ai_run_id,
            {"success": True, "cli": "claude", "model": "claude-test", "output": ai_output, "duration_ms": 250},
            {"task_id": None, "cli": "worker-claude", "post_process": "preview_feedback_suggestion"},
        )

        fb.refresh_from_db()
        self.assertEqual(fb.ai_suggestion_status, PreviewFeedback.AiSuggestionStatus.DONE)
        self.assertEqual(fb.ai_suggested_task_id, self.story_checkout.pk)
        self.assertIn("CheckoutPage.tsx", fb.ai_suggestion_reason)

        inbox = self.client.get("/api/v1/collaboration/inbox", **PO_HEADERS).json()
        item = next(i for i in inbox["items"] if i.get("preview_feedback_id") == fb.id)
        self.assertEqual(item["preview_feedback_ai_status"], "done")
        self.assertEqual(item["preview_feedback_ai_task_id"], str(self.story_checkout.id))
        self.assertEqual(item["preview_feedback_ai_task_key"], self.story_checkout.task_key)
        self.assertEqual(item["preview_feedback_ai_task_title"], self.story_checkout.title)
        self.assertIn("CheckoutPage.tsx", item["preview_feedback_ai_reason"])

    @patch("apps.ai_assistant.router.run_in_background")
    def test_failed_ai_suggestion_can_be_retried_and_invalid_key_is_rejected(self, mock_bg):
        _, token, scope = self._create_stage_share("Pilot")
        self._send_feedback(token, scope, {"message": "Farbkontrast prüfen", "page": "/"})
        fb = PreviewFeedback.objects.get()

        # Halluzinierter oder fremder Task-Key darf nicht als Vorschlag gespeichert werden
        _finish_worker_run(
            fb.ai_run_id,
            {
                "success": True,
                "cli": "claude",
                "output": f'```json\n{{"task_key": "{self.other_task.task_key}", "reason": "Fremde App"}}\n```',
            },
            {"task_id": None, "cli": "worker-claude", "post_process": "preview_feedback_suggestion"},
        )
        fb.refresh_from_db()
        self.assertEqual(fb.ai_suggestion_status, PreviewFeedback.AiSuggestionStatus.FAILED)
        self.assertIsNone(fb.ai_suggested_task_id)

        # Developer darf keinen erneuten KI-Lauf anstoßen
        self.assertEqual(self.client.post(f"{BASE}/feedback/{fb.id}/suggest", content_type="application/json", **self.dev_headers).status_code, 403)

        # PO kann Vorschlag erneut anstoßen
        retry_resp = self.client.post(f"{BASE}/feedback/{fb.id}/suggest", content_type="application/json", **PO_HEADERS)
        self.assertEqual(retry_resp.status_code, 200, retry_resp.content)
        fb.refresh_from_db()
        self.assertEqual(fb.ai_suggestion_status, PreviewFeedback.AiSuggestionStatus.RUNNING)
        self.assertEqual(AgentExecutionRun.objects.count(), 2)

        # Wenn ein Lauf bereits auf SUCCESS steht (z. B. nach Server-Neustart), übernimmt der Inbox-Abruf das Ergebnis
        AgentExecutionRun.objects.filter(pk=fb.ai_run_id).update(
            status="SUCCESS",
            summary='```json\n{"task_key": null, "reason": "Übergreifendes Farbthema ohne einzelne Story."}\n```',
        )
        inbox = self.client.get("/api/v1/collaboration/inbox", **PO_HEADERS).json()
        item = next(i for i in inbox["items"] if i.get("preview_feedback_id") == fb.id)
        self.assertEqual(item["preview_feedback_ai_status"], "done")
        self.assertIsNone(item["preview_feedback_ai_task_id"])
        self.assertIn("Übergreifendes Farbthema", item["preview_feedback_ai_reason"])

    @patch("apps.ai_assistant.router.run_in_background")
    def test_po_can_create_new_task_from_feedback_and_assign_multiple_stories(self, _mock_bg):
        _, token, scope = self._create_stage_share("Kunde A")
        self._send_feedback(token, scope, {
            "message": "Bitte einheitliche Schriftart für alle Überschriften nutzen",
            "page": "/overview",
            "screenshot": PNG_B64,
        })
        self._send_feedback(token, scope, {
            "message": "Abstand zwischen Header und Checkout-Box anpassen",
            "page": "/checkout",
            "markers": [self.story_checkout.task_key, self.story_nav.task_key],
            "screenshot": PNG_B64,
        })
        fb_new_task, fb_multi = list(PreviewFeedback.objects.order_by("id"))

        # 1) Developer darf keinen Task aus Feedback anlegen
        self.assertEqual(
            self.client.post(
                f"{BASE}/feedback/{fb_new_task.id}/create-task",
                json.dumps({"title": "Typografie vereinheitlichen"}),
                content_type="application/json",
                **self.dev_headers,
            ).status_code,
            403,
        )

        # 2) PO legt eigenen Task aus übergreifendem Feedback an
        create_resp = self.client.post(
            f"{BASE}/feedback/{fb_new_task.id}/create-task",
            json.dumps({"title": "Typografie vereinheitlichen", "task_kind": "PRUEFUNG"}),
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(create_resp.status_code, 201, create_resp.content)
        created_data = create_resp.json()
        new_task = Task.objects.get(pk=created_data["task_id"])
        self.assertEqual(new_task.task_kind, "PRUEFUNG")
        self.assertEqual(new_task.title, "Typografie vereinheitlichen")
        self.assertEqual(new_task.application_id, self.app.pk)
        self.assertEqual(new_task.project_id, self.project.pk)
        self.assertIn("einheitliche Schriftart", new_task.description)
        self.assertIn("/overview", new_task.description)
        att = TaskAttachment.objects.get(pk=created_data["attachment_id"])
        self.assertEqual(att.task_id, new_task.pk)
        self.assertEqual(b"".join(self.client.get(f"/api/v1/tasks/attachments/{att.id}/file", **PO_HEADERS).streaming_content), b64decode(PNG_B64))

        fb_new_task.refresh_from_db()
        self.assertEqual(fb_new_task.status, PreviewFeedback.Status.TASK_CREATED)
        self.assertEqual(fb_new_task.assigned_task_id, new_task.pk)
        self.assertEqual(fb_new_task.resolved_by, "morgan (API-Token)")

        # Doppelte Aktion wird mit 409 abgewiesen
        self.assertEqual(
            self.client.post(
                f"{BASE}/feedback/{fb_new_task.id}/assign",
                json.dumps({"task_id": str(self.story_checkout.id)}),
                content_type="application/json",
                **PO_HEADERS,
            ).status_code,
            409,
        )

        # 3) PO hängt übergreifendes Feedback an beide betroffenen Stories gleichzeitig
        multi_resp = self.client.post(
            f"{BASE}/feedback/{fb_multi.id}/assign",
            json.dumps({"task_ids": [str(self.story_checkout.id), str(self.story_nav.id)]}),
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(multi_resp.status_code, 200, multi_resp.content)
        multi_data = multi_resp.json()
        self.assertEqual(set(multi_data["assigned_task_keys"]), {self.story_checkout.task_key, self.story_nav.task_key})
        self.assertTrue(Comment.objects.filter(task=self.story_checkout, kind=Comment.KIND_HINT, content__contains="Header und Checkout-Box").exists())
        self.assertTrue(Comment.objects.filter(task=self.story_nav, kind=Comment.KIND_HINT, content__contains="Header und Checkout-Box").exists())
        self.assertTrue(TaskAttachment.objects.filter(task=self.story_checkout).exists())
        self.assertTrue(TaskAttachment.objects.filter(task=self.story_nav).exists())

        # Beide Feedbacks sind im aktiven Eingang erledigt, in include_completed=true sichtbar
        active = self.client.get("/api/v1/collaboration/inbox", **PO_HEADERS).json()
        self.assertFalse(any(i["kind"] == "PREVIEW_FEEDBACK" for i in active["items"]))
        completed = self.client.get("/api/v1/collaboration/inbox?include_completed=true", **PO_HEADERS).json()
        done_map = {i["preview_feedback_id"]: i for i in completed["items"] if i["kind"] == "PREVIEW_FEEDBACK"}
        self.assertEqual(done_map[fb_new_task.id]["triage_status"], "DONE")
        self.assertEqual(done_map[fb_multi.id]["triage_status"], "DONE")

        # Bereits mit Task erledigtes Feedback darf nicht per Inbox-Transition wieder geöffnet werden
        reopen_resp = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            json.dumps({
                "item_id": done_map[fb_new_task.id]["id"],
                "target_status": "NEW",
                "expected_version": done_map[fb_new_task.id]["version"],
            }),
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(reopen_resp.status_code, 403)
