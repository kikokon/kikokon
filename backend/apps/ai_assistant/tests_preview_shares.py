import json
from datetime import datetime, timedelta
from hashlib import sha256
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.git_server import GitServerError
from apps.projects.models import Application, Project, ProjectApplication, ProjectStage
from apps.projects.models_apex import ApexPreview
from apps.tasks.models import Task
from config import write_protection

from .models_preview import PreviewSlot

BASE = "/api/v1/preview-shares"
AUTH = {"HTTP_AUTHORIZATION": "Bearer test-po-token"}


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="test-po-token",
    KIKOKON_API_TOKEN_ROLE="PRODUCT_OWNER",
    DEPLOY_ALLOWED_HOSTS=["preview.test"],
    FORGEJO_BASE_URL="http://forgejo.test",
)
class PreviewShareTests(TestCase):
    def setUp(self):
        self.app = Application.objects.create(
            name="Preview", dummy_profile="WEB_MOCK", git_url="http://forgejo.test/team/web.git", repo_path="/repo",
        )
        self.stage = ProjectStage.objects.create(
            application=self.app, name="Vorschau", dummy_mode="all", target_url="http://preview.test:3100/",
        )
        self.endpoint = f"{BASE}/stage/{self.stage.pk}"
        self.payload = {
            "customer_label": "Pilot",
            "expires_at": (timezone.now() + timedelta(days=1)).isoformat(),
        }

    def create_share(self, endpoint=None):
        response = self.client.post(endpoint or self.endpoint, self.payload, content_type="application/json", **AUTH)
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        self.assertEqual(response["Cache-Control"], "no-store")
        fragment = parse_qs(urlsplit(data["url"]).fragment)
        self.scope = fragment["tw-scope"][0]
        return data, fragment["tw-feedback"][0]

    def feedback(self, token, body=None, *, scope=None):
        return self.client.post(
            f"{BASE}/feedback", body if body is not None else {"message": "Sieht gut aus"},
            content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_TW_PREVIEW_SCOPE=scope if scope is not None else self.scope,
        )

    def test_share_lifecycle_stores_only_hash_and_accepts_customer_feedback(self):
        from .models_preview import PreviewFeedback, PreviewShare

        self.assertEqual(self.client.get(self.endpoint).status_code, 401)
        dev_token = write_protection.create_token("dev", created_by="lead_dev", role="DEVELOPER")["token"]
        self.assertEqual(
            self.client.post(
                self.endpoint,
                self.payload,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {dev_token}",
                HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
            ).status_code,
            403,
        )
        data, token = self.create_share()
        self.assertEqual(urlsplit(data["url"]).netloc, "preview.test:3100")
        share = PreviewShare.objects.get()
        self.assertEqual(share.token_hash, sha256(token.encode()).hexdigest())
        self.assertEqual((share.application, share.stage, share.customer_label), (self.app, self.stage, "Pilot"))
        listed = self.client.get(self.endpoint, **AUTH).json()
        self.assertEqual(listed[0]["id"], data["id"])
        self.assertNotIn(token, json.dumps(listed))
        self.assertNotIn(share.token_hash, json.dumps(listed))
        self.assertEqual(self.feedback("invalid").status_code, 401)
        self.assertEqual(self.feedback(token, scope="other-preview").status_code, 401)
        self.assertEqual(self.feedback(token).status_code, 201)
        self.assertEqual(PreviewFeedback.objects.get(share=share).message, "Sieht gut aus")
        self.assertEqual(self.client.post(f"{BASE}/{data['id']}/revoke", content_type="application/json", **AUTH).status_code, 200)
        self.assertEqual(self.feedback(token).status_code, 401)

    def test_size_rate_expiry_and_inactive_stage(self):
        from .models_preview import PreviewShare

        _, token = self.create_share()
        self.assertEqual(self.feedback(token, {"message": "a" * 17000}).status_code, 413)
        self.assertEqual(self.feedback(token, {"message": "  "}).status_code, 422)
        for _ in range(10):
            self.assertEqual(self.feedback(token).status_code, 201)
        self.assertEqual(self.feedback(token).status_code, 429)
        with patch("apps.ai_assistant.preview_share_router.timezone.now", return_value=timezone.now() + timedelta(seconds=61)):
            self.assertEqual(self.feedback(token).status_code, 201)
        self.stage.is_active = False
        self.stage.save(update_fields=["is_active"])
        self.assertEqual(self.feedback(token).status_code, 401)
        self.stage.is_active = True
        self.stage.save(update_fields=["is_active"])
        PreviewShare.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.feedback(token).status_code, 401)

    def test_saves_context_and_screenshot(self):
        from base64 import b64decode
        from .models_preview import PreviewFeedback

        _, token = self.create_share()
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMQUDAAAACkAGE0Zn1yAAAAAElFTkSuQmCC"
        context = {
            "page": "/orders",
            "target": "main:nth-of-type(1) > button:nth-of-type(2)",
            "markers": ["TW-12", "TW-34", "TW-12"],
            "viewport": {"width": 1200, "height": 800},
            "area": {"x": 20, "y": 30, "width": 100, "height": 50},
        }
        response = self.feedback(token, {"message": "Hier fehlt ein Feld", **context, "screenshot": png})
        self.assertEqual(response.status_code, 201, response.content)
        feedback = PreviewFeedback.objects.get()
        self.assertEqual(feedback.context, context)
        self.assertEqual(bytes(feedback.screenshot), b64decode(png))
        invalid = self.feedback(token, {"message": "Test", **context, "screenshot": "PGh0bWw+"})
        self.assertEqual(invalid.status_code, 422)
        outside = {**context, "area": {"x": 1150, "y": 30, "width": 100, "height": 50}}
        self.assertEqual(self.feedback(token, {"message": "Test", **outside}).status_code, 422)

    def test_lists_preview_stories_and_saves_recommendation_without_approval(self):
        from .models_preview import PreviewFeedback

        story = Task.objects.create(title="Bestellungen", application=self.app, ui_phase=Task.UiPhase.DUMMY)
        Task.objects.create(title="Andere Anwendung", ui_phase=Task.UiPhase.DUMMY)
        Task.objects.create(title="Ohne Dummy", application=self.app)
        _, token = self.create_share()
        url = f"{BASE}/tw-stories.json"
        self.assertEqual(self.client.get(url).status_code, 401)
        response = self.client.get(url, HTTP_AUTHORIZATION=f"Bearer {token}", HTTP_X_TW_PREVIEW_SCOPE=self.scope)
        self.assertEqual(response.json(), {story.task_key: story.title})
        self.assertIn("no-store", response["Cache-Control"])
        initial = story.dummy_state.copy()

        recommendation = {"kind": "recommendation", "story": story.task_key, "page": "/orders"}
        self.assertEqual(self.feedback(token, recommendation).status_code, 201)
        feedback = PreviewFeedback.objects.get()
        self.assertEqual(feedback.kind, "recommendation")
        self.assertEqual(feedback.context["story"], story.task_key)
        self.assertEqual(self.feedback(token, {**recommendation, "story": "TW-99999"}).status_code, 422)
        story.refresh_from_db()
        self.assertEqual(story.dummy_state, initial)

    def test_rejects_regular_stage_and_unapproved_host(self):
        self.stage.dummy_mode = "off"
        self.stage.save(update_fields=["dummy_mode"])
        response = self.client.post(self.endpoint, self.payload, content_type="application/json", **AUTH)
        self.assertEqual(response.status_code, 409)
        self.stage.dummy_mode = "all"
        self.stage.target_url = "http://unapproved.test/"
        self.stage.save(update_fields=["dummy_mode", "target_url"])
        response = self.client.post(self.endpoint, self.payload, content_type="application/json", **AUTH)
        self.assertEqual(response.status_code, 409)

    def test_project_preview_stage_uses_primary_application(self):
        project = Project.objects.create(name="Pilotprojekt")
        ProjectApplication.objects.create(project=project, application=self.app, is_primary=True)
        self.stage.application = None
        self.stage.project = project
        self.stage.save(update_fields=["application", "project"])
        _, token = self.create_share()
        self.assertEqual(self.feedback(token).status_code, 201)

    def test_web_pr_link_uses_live_slot_and_stops_accepting_on_close(self):
        task = Task.objects.create(
            title="Preview", application=self.app, ui_phase=Task.UiPhase.DUMMY, status="REVIEW",
            forgejo_pr_number=12,
        )
        slot = PreviewSlot.objects.create(
            task=task, repo="team/web", repo_path="/repo", pr_number=12, status="ready", commit_sha="a" * 40,
        )
        pr = {"number": 12, "head_sha": slot.commit_sha, "state": "open", "merged": False}
        with (
            patch("apps.git_server.forgejo.pulls.get_pr", return_value=pr),
            patch("apps.ai_assistant.pr_previews._worker", return_value={
                "success": True, "running": True, "slug": slot.slug, "commit_sha": slot.commit_sha,
                "preview_url": "http://preview.test:3101", "feedback_enabled": False,
            }) as worker,
        ):
            endpoint = f"{BASE}/pr/{task.pk}"
            with patch("apps.git_server.forgejo.pulls.get_pr", side_effect=GitServerError("weg")):
                response = self.client.post(endpoint, self.payload, content_type="application/json", **AUTH)
            self.assertEqual((response.status_code, response.json()["detail"]), (409, "Die PR-Vorschau ist nicht erreichbar."))
            response = self.client.post(endpoint, self.payload, content_type="application/json", **AUTH)
            self.assertEqual(response.status_code, 409)
            worker.return_value["feedback_enabled"] = True
            data, token = self.create_share(endpoint)
            self.assertGreaterEqual(
                worker.call_args.args[1]["protected_until"], datetime.fromisoformat(self.payload["expires_at"]).timestamp(),
            )
        self.assertEqual(parse_qs(urlsplit(data["url"]).fragment)["tw-scope"], [slot.slug])
        self.assertEqual(self.feedback(token).status_code, 201)
        slot.cleanup_requested = True
        slot.save(update_fields=["cleanup_requested"])
        self.assertEqual(self.feedback(token).status_code, 401)
        slot.delete()
        listed = self.client.get(f"{BASE}/pr/{task.pk}", **AUTH).json()
        self.assertEqual([share["id"] for share in listed], [data["id"]])

    @patch.dict("os.environ", {"APEX_PREVIEW_APP_ID_BASE": "9100"})
    def test_apex_pr_link_binds_feedback_to_preview_and_commit(self):
        self.app.dummy_profile = "APEX"
        self.app.save(update_fields=["dummy_profile"])
        self.stage.name = "apextest"
        self.stage.deploy_kind = "apex"
        self.stage.target_url = "https://preview.test/ords/r/test/app/home"
        self.stage.save(update_fields=["name", "deploy_kind", "target_url"])
        task = Task.objects.create(
            title="APEX-Story", application=self.app, ui_phase=Task.UiPhase.DUMMY, status="REVIEW",
            forgejo_pr_number=12,
        )
        other = Task.objects.create(title="Andere Story", application=self.app, ui_phase=Task.UiPhase.DUMMY)
        preview = ApexPreview.objects.create(
            task=task, stage=self.stage, slot=0, app_id=9100, repo="team/web", pr_number=12,
            commit_sha="a" * 40, status="ready", next_attempt_at=timezone.now(),
        )
        endpoint = f"{BASE}/pr/{task.pk}"
        pr = {"number": 12, "head_sha": preview.commit_sha, "state": "open", "merged": False}
        with patch("apps.git_server.forgejo.pulls.get_pr", return_value=pr):
            data, token = self.create_share(endpoint)
        parts = urlsplit(data["url"])
        self.assertEqual(parts._replace(fragment="").geturl(), "https://preview.test/ords/f?p=9100")
        self.assertEqual(self.scope, f"twpr-{preview.pk.hex}-{preview.commit_sha}")
        response = self.client.get(
            f"{BASE}/tw-stories.json", HTTP_AUTHORIZATION=f"Bearer {token}", HTTP_X_TW_PREVIEW_SCOPE=self.scope,
        )
        self.assertEqual(response.json(), {task.task_key: task.title})
        self.assertEqual(self.feedback(token, scope=f"stage-{self.stage.pk.hex}").status_code, 401)
        self.assertEqual(self.feedback(token, {"kind": "recommendation", "story": other.task_key}).status_code, 422)
        self.assertEqual(self.feedback(token, {"kind": "recommendation", "story": task.task_key}).status_code, 201)
        self.assertEqual(self.client.get(endpoint, **AUTH).json()[0]["id"], data["id"])
        self.assertEqual(self.client.get(self.endpoint, **AUTH).json(), [])

        with patch("apps.git_server.forgejo.pulls.get_pr", return_value={**pr, "head_sha": "b" * 40}):
            response = self.client.post(endpoint, self.payload, content_type="application/json", **AUTH)
            self.assertEqual(response.status_code, 409)
        with patch("apps.git_server.forgejo.pulls.get_pr", return_value={**pr, "head_sha": None}):
            response = self.client.post(endpoint, self.payload, content_type="application/json", **AUTH)
            self.assertEqual(response.status_code, 409)
        with patch("apps.git_server.forgejo.pulls.get_pr", return_value={**pr, "state": "closed"}):
            response = self.client.post(endpoint, self.payload, content_type="application/json", **AUTH)
            self.assertEqual(response.status_code, 409)

        task.is_paused = True
        task.save(update_fields=["is_paused"])
        self.assertEqual(self.feedback(token).status_code, 401)
        task.is_paused = False
        task.save(update_fields=["is_paused"])
        self.assertEqual(self.feedback(token).status_code, 201)

        preview.commit_sha = "b" * 40
        preview.save(update_fields=["commit_sha"])
        self.assertEqual(self.feedback(token).status_code, 401)
        with patch("apps.git_server.forgejo.pulls.get_pr", return_value={**pr, "head_sha": preview.commit_sha}):
            _, new_token = self.create_share(endpoint)
        preview.cleanup_requested = True
        preview.save(update_fields=["cleanup_requested"])
        self.assertEqual(self.feedback(new_token).status_code, 401)
        preview.delete()
        self.assertEqual(self.feedback(new_token).status_code, 401)

    @patch.dict("os.environ", {"APEX_PREVIEW_APP_ID_BASE": "9100"})
    def test_share_for_project_apex_preview_without_application(self):
        project = Project.objects.create(name="APEX", git_url="http://forgejo.test/team/apex.git", repo_path="/repo")
        stage = ProjectStage.objects.create(
            project=project, name="apextest", deploy_kind="apex", target_url="https://preview.test/ords/f?p=100",
        )
        task = Task.objects.create(title="APEX-Änderung", project=project, status="REVIEW", forgejo_pr_number=12)
        preview = ApexPreview.objects.create(
            task=task, stage=stage, slot=0, app_id=9100, repo="team/apex", pr_number=12,
            commit_sha="a" * 40, status="ready", next_attempt_at=timezone.now(),
        )
        pr = {"number": 12, "head_sha": preview.commit_sha, "state": "open", "merged": False}
        with patch("apps.git_server.forgejo.pulls.get_pr", return_value=pr):
            _, token = self.create_share(f"{BASE}/pr/{task.pk}")
        self.assertEqual(self.feedback(token).status_code, 201)
