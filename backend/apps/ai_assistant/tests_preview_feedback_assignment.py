"""TW-322: Vorschau-Rückmeldungen zuordnen – eindeutige als Story-Hinweis + Screenshot, mehrdeutige in den PO-Eingang."""
import json
from base64 import b64decode
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from apps.ai_assistant.attachments import collect_ai_attachments
from apps.ai_assistant.models_preview import PreviewFeedback, PreviewShare, PreviewSlot
from apps.ai_assistant.task_comments import build_comment_section
from apps.collaboration.models import Comment, UserProfile
from apps.projects.models import Application, Project, ProjectApplication, ProjectStage
from apps.tasks.models import Task, TaskAttachment
from config import write_protection

BASE = "/api/v1/preview-shares"
PO_HEADERS = {"HTTP_AUTHORIZATION": "Bearer test-po-token"}
PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMQUDAAAACkAGE0Zn1yAAAAAElFTkSuQmCC"


@override_settings(
    KIKOKON_API_TOKEN="",
    KIKOKON_TRUSTED_PROXIES=[],
    SECURE_CONTENT_TYPE_NOSNIFF=False,
)
class PreviewFeedbackScreenshotTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.share_token = "a" * 43
        app = Application.objects.create(name="Preview")
        share = PreviewShare.objects.create(
            application=app,
            customer_label="Pilot",
            token_hash=sha256(cls.share_token.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(days=1),
        )
        cls.feedback = PreviewFeedback.objects.create(
            share=share, message="Rückmeldung", screenshot=b64decode(PNG_B64),
        )
        cls.url = f"{BASE}/feedback/{cls.feedback.pk}/screenshot"

    def test_anonymous_and_spoofed_requests_are_rejected_in_all_profiles(self):
        for profile in ("heimserver", "entwicklung", "organisation"):
            with self.settings(KIKOKON_PROFILE=profile):
                for headers in (
                    {},
                    {"HTTP_X_KIKOKON_USER": "po", "HTTP_X_KIKOKON_ROLE": "PRODUCT_OWNER"},
                    {"HTTP_X_KIKOKON_ROLE": "ADMIN", "HTTP_X_FORWARDED_USER": "admin"},
                    {"HTTP_AUTHORIZATION": f"Bearer {self.share_token}"},
                ):
                    with self.subTest(profile=profile, headers=headers):
                        self.assertEqual(self.client.get(self.url, **headers).status_code, 401)

    def test_anonymous_requests_are_rejected_with_write_protection(self):
        with self.settings(KIKOKON_PROFILE="heimserver"):
            write_protection.complete_initial_setup("admin", "-".join(("test", "password", "01")))
            write_protection.set_enabled(True)
            self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_only_authenticated_po_and_admin_can_read_png(self):
        for role, _ in UserProfile.ROLE_CHOICES:
            user = User.objects.create_user(username=role.lower())
            UserProfile.objects.create(user=user, role=role)
            self.client.force_login(user)
            for profile in ("heimserver", "entwicklung", "organisation"):
                with self.settings(KIKOKON_PROFILE=profile), self.subTest(role=role, profile=profile):
                    response = self.client.get(self.url, HTTP_X_KIKOKON_ROLE="ADMIN")
                    if profile == "organisation":  # Dort zählt keine lokale Sitzung (TW-853)
                        self.assertEqual(response.status_code, 401)
                    elif role in ("PRODUCT_OWNER", "ADMIN"):
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.content, b64decode(PNG_B64))
                        self.assertEqual(response["Content-Type"], "image/png")
                        self.assertEqual(response["Content-Disposition"], "inline")
                        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
                        self.assertEqual(response["Cache-Control"], "private, no-store")
                    else:
                        self.assertEqual(response.status_code, 403)
            self.client.logout()

    @override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="test-po-token",
                       KIKOKON_API_TOKEN_ROLE="PRODUCT_OWNER")
    def test_po_token_can_read_jpeg(self):
        image = BytesIO()
        Image.new("RGB", (1, 1)).save(image, format="JPEG")
        jpeg = image.getvalue()
        self.feedback.screenshot = jpeg
        self.feedback.save(update_fields=["screenshot"])

        response = self.client.get(self.url, **PO_HEADERS)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, jpeg)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(response["Content-Disposition"], "inline")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

        with self.settings(KIKOKON_API_TOKEN_ROLE="DEVELOPER"):
            self.assertEqual(self.client.get(self.url, **PO_HEADERS).status_code, 403)


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="test-po-token",
    KIKOKON_API_TOKEN_ROLE="PRODUCT_OWNER",
    KIKOKON_API_TOKEN_USER="morgan",
    DEPLOY_ALLOWED_HOSTS=["preview.test"],
    FORGEJO_BASE_URL="http://forgejo.test",
)
class PreviewFeedbackAssignmentTests(TestCase):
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
        self.story_a = Task.objects.create(
            title="Bestellungen anzeigen", project=self.project, application=self.app, ui_phase=Task.UiPhase.DUMMY,
        )
        self.story_b = Task.objects.create(
            title="Warenkorb bearbeiten", project=self.project, application=self.app, ui_phase=Task.UiPhase.DUMMY,
        )
        self.other_app = Application.objects.create(name="Fremd-App", dummy_profile="WEB_MOCK")
        self.other_task = Task.objects.create(
            title="Fremde Story", application=self.other_app, ui_phase=Task.UiPhase.DUMMY,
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

    def test_unambiguous_marker_feedback_creates_story_hint_with_screenshot(self):
        _, token, scope = self._create_stage_share("Erika Muster")
        resp = self._send_feedback(token, scope, {
            "message": "Bitte Spaltenüberschrift kürzen",
            "page": "/orders",
            "target": "main:nth-of-type(1) > h1:nth-of-type(1)",
            "markers": [self.story_a.task_key, self.story_a.task_key],
            "viewport": {"width": 1200, "height": 800},
            "area": {"x": 10, "y": 20, "width": 100, "height": 40},
            "screenshot": PNG_B64,
        })
        self.assertEqual(resp.status_code, 201, resp.content)

        fb = PreviewFeedback.objects.get()
        self.assertEqual(fb.status, PreviewFeedback.Status.ASSIGNED)
        self.assertEqual(fb.assigned_task_id, self.story_a.pk)
        self.assertIsNotNone(fb.assigned_comment_id)
        self.assertIsNotNone(fb.assigned_attachment_id)

        comment = Comment.objects.get(pk=fb.assigned_comment_id)
        self.assertEqual(comment.task_id, self.story_a.pk)
        self.assertEqual(comment.kind, Comment.KIND_HINT)
        self.assertFalse(comment.is_ai_agent)
        self.assertIn("Bitte Spaltenüberschrift kürzen", comment.content)
        self.assertIn("Erika Muster", comment.content)
        self.assertIn("/orders", comment.content)

        att = TaskAttachment.objects.get(pk=fb.assigned_attachment_id)
        self.assertEqual(att.task_id, self.story_a.pk)
        self.assertIn(f"/api/v1/tasks/attachments/{att.id}/file", comment.content)

        file_resp = self.client.get(f"/api/v1/tasks/attachments/{att.id}/file", **PO_HEADERS)
        self.assertEqual(file_resp.status_code, 200)
        self.assertEqual(b"".join(file_resp.streaming_content), b64decode(PNG_B64))

        # Geht als Hinweis + Bildanhang in zukünftige KI-Umsetzungen mit
        self.assertIn("Bitte Spaltenüberschrift kürzen", build_comment_section(self.story_a))
        ai_atts = collect_ai_attachments("", task=self.story_a)
        self.assertEqual([a["id"] for a in ai_atts], [str(att.id)])

        # Eindeutig übernommenes Feedback belegt nicht den offenen PO-Eingang
        inbox = self.client.get("/api/v1/collaboration/inbox", **PO_HEADERS).json()
        self.assertFalse(any(item["kind"] == "PREVIEW_FEEDBACK" for item in inbox["items"]))

    def test_pr_share_general_feedback_without_markers_assigns_to_pr_task(self):
        pr_task = Task.objects.create(
            title="PR-Vorschau-Story", project=self.project, application=self.app,
            ui_phase=Task.UiPhase.DUMMY, status="REVIEW", forgejo_pr_number=44,
        )
        slot = PreviewSlot.objects.create(
            task=pr_task, repo="team/web", repo_path="/repo", pr_number=44, status="ready", commit_sha="b" * 40,
        )
        pr = {"number": 44, "head_sha": slot.commit_sha, "state": "open", "merged": False}
        with (
            patch("apps.ai_assistant.preview_share_router.get_pr", return_value=pr),
            patch("apps.ai_assistant.pr_previews._worker", return_value={
                "success": True, "running": True, "slug": slot.slug, "commit_sha": slot.commit_sha,
                "preview_url": "http://preview.test:3101", "feedback_enabled": True,
            }),
        ):
            share_resp = self.client.post(
                f"{BASE}/pr/{pr_task.pk}",
                {"customer_label": "PR-Tester", "expires_at": (timezone.now() + timedelta(days=1)).isoformat()},
                content_type="application/json",
                **PO_HEADERS,
            )
        self.assertEqual(share_resp.status_code, 201, share_resp.content)
        frag = parse_qs(urlsplit(share_resp.json()["url"]).fragment)
        resp = self._send_feedback(
            frag["tw-feedback"][0], frag["tw-scope"][0],
            {"message": "Abstand im Formular vergrößern", "page": "/form"},
        )
        self.assertEqual(resp.status_code, 201, resp.content)

        fb = PreviewFeedback.objects.get()
        self.assertEqual(fb.status, PreviewFeedback.Status.ASSIGNED)
        self.assertEqual(fb.assigned_task_id, pr_task.pk)
        self.assertTrue(Comment.objects.filter(task=pr_task, kind=Comment.KIND_HINT, content__contains="Abstand im Formular vergrößern").exists())

    def test_ambiguous_feedback_goes_to_inbox_and_po_can_assign_or_dismiss(self):
        _, token, scope = self._create_stage_share("Pilot")

        # 1) Mehrdeutige Marker (zwei Stories) mit Screenshot
        r1 = self._send_feedback(token, scope, {
            "message": "Schriftgröße hier zu klein",
            "page": "/checkout",
            "markers": [self.story_a.task_key, self.story_b.task_key],
            "screenshot": PNG_B64,
        })
        self.assertEqual(r1.status_code, 201, r1.content)

        # 2) Allgemeine Rückmeldung ohne Marker auf Stage
        r2 = self._send_feedback(token, scope, {
            "message": "Kopfzeile wirkt unruhig",
            "page": "/",
        })
        self.assertEqual(r2.status_code, 201, r2.content)

        fbs = list(PreviewFeedback.objects.order_by("id"))
        self.assertEqual([fb.status for fb in fbs], [PreviewFeedback.Status.AMBIGUOUS, PreviewFeedback.Status.AMBIGUOUS])
        self.assertFalse(Comment.objects.exists())
        self.assertFalse(TaskAttachment.objects.exists())

        inbox_resp = self.client.get("/api/v1/collaboration/inbox", **PO_HEADERS)
        self.assertEqual(inbox_resp.status_code, 200)
        fb_items = {i["preview_feedback_id"]: i for i in inbox_resp.json()["items"] if i["kind"] == "PREVIEW_FEEDBACK"}
        self.assertEqual(set(fb_items.keys()), {fbs[0].id, fbs[1].id})

        first_item = fb_items[fbs[0].id]
        self.assertEqual(first_item["triage_status"], "NEW")
        self.assertTrue(first_item["can_assign_feedback"])
        self.assertTrue(first_item["can_approve"])
        self.assertTrue(first_item["preview_feedback_screenshot_url"])
        candidate_keys = [opt["task_key"] for opt in first_item["preview_feedback_stories"] if opt["is_candidate"]]
        self.assertEqual(candidate_keys, [self.story_a.task_key, self.story_b.task_key])
        all_story_ids = {opt["task_id"] for opt in first_item["preview_feedback_stories"]}
        self.assertNotIn(str(self.other_task.id), all_story_ids)

        # Screenshot-Endpunkt erfordert eine PO- oder ADMIN-Anmeldung
        self.assertEqual(self.client.get(first_item["preview_feedback_screenshot_url"]).status_code, 401)
        shot_resp = self.client.get(first_item["preview_feedback_screenshot_url"], **PO_HEADERS)
        self.assertEqual(shot_resp.status_code, 200)
        self.assertEqual(shot_resp.content, b64decode(PNG_B64))

        # Developer darf weder zuordnen noch verwerfen
        dev_inbox = self.client.get("/api/v1/collaboration/inbox", **self.dev_headers).json()
        dev_first = next(i for i in dev_inbox["items"] if i.get("preview_feedback_id") == fbs[0].id)
        self.assertFalse(dev_first["can_assign_feedback"])
        self.assertFalse(dev_first["can_approve"])
        self.assertEqual(
            self.client.post(
                f"{BASE}/feedback/{fbs[0].id}/assign",
                json.dumps({"task_id": str(self.story_b.id)}),
                content_type="application/json",
                **self.dev_headers,
            ).status_code,
            403,
        )

        # Fremde Anwendung darf nicht zugeordnet werden
        self.assertEqual(
            self.client.post(
                f"{BASE}/feedback/{fbs[0].id}/assign",
                json.dumps({"task_id": str(self.other_task.id)}),
                content_type="application/json",
                **PO_HEADERS,
            ).status_code,
            422,
        )

        # PO ordnet erstes Feedback story_b zu -> Comment + Screenshot entstehen an story_b
        assign_resp = self.client.post(
            f"{BASE}/feedback/{fbs[0].id}/assign",
            json.dumps({"task_id": str(self.story_b.id)}),
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(assign_resp.status_code, 200, assign_resp.content)
        fbs[0].refresh_from_db()
        self.assertEqual(fbs[0].status, PreviewFeedback.Status.ASSIGNED)
        self.assertEqual(fbs[0].assigned_task_id, self.story_b.pk)
        self.assertEqual(fbs[0].resolved_by, "morgan (API-Token)")
        self.assertTrue(Comment.objects.filter(task=self.story_b, kind=Comment.KIND_HINT, content__contains="Schriftgröße hier zu klein").exists())
        self.assertTrue(TaskAttachment.objects.filter(task=self.story_b).exists())

        # Doppelte Zuordnung wird mit 409 abgelehnt
        self.assertEqual(
            self.client.post(
                f"{BASE}/feedback/{fbs[0].id}/assign",
                json.dumps({"task_id": str(self.story_a.id)}),
                content_type="application/json",
                **PO_HEADERS,
            ).status_code,
            409,
        )

        # PO verwirft zweites Feedback über Posteingangs-Transition -> DONE
        second_item = fb_items[fbs[1].id]
        dismiss_resp = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            json.dumps({
                "item_id": second_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": second_item["version"],
            }),
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(dismiss_resp.status_code, 200, dismiss_resp.content)
        fbs[1].refresh_from_db()
        self.assertEqual(fbs[1].status, PreviewFeedback.Status.DISMISSED)

        # Aktiver Eingang ist nun leer von Preview-Feedback; include_completed=true zeigt beide in DONE
        after_active = self.client.get("/api/v1/collaboration/inbox", **PO_HEADERS).json()
        self.assertFalse(any(i["kind"] == "PREVIEW_FEEDBACK" for i in after_active["items"]))
        after_all = self.client.get("/api/v1/collaboration/inbox?include_completed=true", **PO_HEADERS).json()
        done_ids = {i.get("preview_feedback_id") for i in after_all["items"] if i["kind"] == "PREVIEW_FEEDBACK" and i["triage_status"] == "DONE"}
        self.assertEqual(done_ids, {fbs[0].id, fbs[1].id})

    def test_existing_pending_feedback_rows_are_processed_when_inbox_loads(self):
        share, _, _ = self._create_stage_share("Altbestand")
        fb_unique = PreviewFeedback.objects.create(
            share=share,
            message="Bereits gespeichertes eindeutiges Feedback",
            kind=PreviewFeedback.Kind.NOTE,
            context={"markers": [self.story_a.task_key], "page": "/alt"},
            screenshot=b64decode(PNG_B64),
        )
        fb_ambiguous = PreviewFeedback.objects.create(
            share=share,
            message="Bereits gespeichertes mehrdeutiges Feedback",
            kind=PreviewFeedback.Kind.NOTE,
            context={"markers": [self.story_a.task_key, self.story_b.task_key], "page": "/alt"},
        )

        inbox = self.client.get("/api/v1/collaboration/inbox", **PO_HEADERS).json()
        fb_unique.refresh_from_db()
        fb_ambiguous.refresh_from_db()

        self.assertEqual(fb_unique.status, PreviewFeedback.Status.ASSIGNED)
        self.assertEqual(fb_unique.assigned_task_id, self.story_a.pk)
        self.assertTrue(TaskAttachment.objects.filter(task=self.story_a).exists())
        self.assertTrue(Comment.objects.filter(task=self.story_a, kind=Comment.KIND_HINT, content__contains="Bereits gespeichertes eindeutiges Feedback").exists())

        self.assertEqual(fb_ambiguous.status, PreviewFeedback.Status.AMBIGUOUS)
        fb_items = [i for i in inbox["items"] if i["kind"] == "PREVIEW_FEEDBACK"]
        self.assertEqual([i["preview_feedback_id"] for i in fb_items], [fb_ambiguous.id])

    def test_jpeg_screenshot_and_recommendation_and_pr_marker_conflict(self):
        from base64 import b64encode

        buffer = BytesIO()
        Image.new("RGB", (1, 1)).save(buffer, format="JPEG")
        jpeg_b64 = b64encode(buffer.getvalue()).decode("ascii")

        _, token, scope = self._create_stage_share("JPEG-Tester")
        # 1) Eindeutiges Feedback mit JPEG-Screenshot
        r_jpg = self._send_feedback(token, scope, {
            "message": "Kontrast prüfen",
            "markers": [self.story_a.task_key],
            "screenshot": jpeg_b64,
        })
        self.assertEqual(r_jpg.status_code, 201, r_jpg.content)
        fb_jpg = PreviewFeedback.objects.get()
        att = TaskAttachment.objects.get(pk=fb_jpg.assigned_attachment_id)
        self.assertEqual(att.content_type, "image/jpeg")
        self.assertTrue(att.filename.endswith(".jpg"))
        shot_resp = self.client.get(f"{BASE}/feedback/{fb_jpg.id}/screenshot", **PO_HEADERS)
        self.assertEqual(shot_resp.status_code, 200)
        self.assertEqual(shot_resp["Content-Type"], "image/jpeg")

        # 2) Empfehlung („Passt so“) wird als Story-Hinweis übernommen, ohne Status/Dummy-State zu ändern
        initial_state = self.story_b.dummy_state.copy()
        r_rec = self._send_feedback(token, scope, {
            "kind": "recommendation",
            "story": self.story_b.task_key,
            "page": "/cart",
        })
        self.assertEqual(r_rec.status_code, 201, r_rec.content)
        self.story_b.refresh_from_db()
        self.assertEqual(self.story_b.dummy_state, initial_state)
        self.assertTrue(
            Comment.objects.filter(task=self.story_b, kind=Comment.KIND_HINT, content__contains="Passt so").exists()
        )

        # 3) PR-Share mit abweichendem Marker -> mehrdeutig in den PO-Eingang + Projektfilter
        pr_task = Task.objects.create(
            title="PR-Konflikt", project=self.project, application=self.app,
            ui_phase=Task.UiPhase.DUMMY, status="REVIEW", forgejo_pr_number=55,
        )
        pr_share = PreviewShare.objects.create(
            application=self.app, pr_task=pr_task, pr_number=55, customer_label="PR-Kunde",
            token_hash="a" * 64, expires_at=timezone.now() + timedelta(days=1),
        )
        fb_conflict = PreviewFeedback.objects.create(
            share=pr_share,
            message="Hinweis auf andere Story im PR",
            context={"markers": [self.story_a.task_key]},
        )
        other_project = Project.objects.create(name="Anderes Projekt")
        inbox_other = self.client.get(f"/api/v1/collaboration/inbox?project_id={other_project.id}", **PO_HEADERS).json()
        self.assertFalse(any(i.get("preview_feedback_id") == fb_conflict.id for i in inbox_other["items"]))

        inbox_match = self.client.get(f"/api/v1/collaboration/inbox?project_id={self.project.id}", **PO_HEADERS).json()
        conflict_item = next(i for i in inbox_match["items"] if i.get("preview_feedback_id") == fb_conflict.id)
        candidate_keys = {opt["task_key"] for opt in conflict_item["preview_feedback_stories"] if opt["is_candidate"]}
        self.assertEqual(candidate_keys, {self.story_a.task_key, pr_task.task_key})
