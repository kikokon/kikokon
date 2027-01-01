"""TW-313 (D1): Entwurfsbilder aus dem Design Guide – HTML aus Tokens, Headless-PNG, E-Paper-Graustufen & Feedback-Pins."""
import base64
import json
import struct
import zlib
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant.models import AgentExecutionRun
from apps.ai_assistant.router import _finish_worker_run, enrich_task_prompt
from apps.ai_assistant.skills_registry import BUILTIN_SKILLS
from apps.collaboration.models import Comment
from apps.projects.models import Application, DesignGuide, Project, ProjectApplication
from apps.tasks.models import Task
from config.private_markers import private_only

PO_HEADERS = {
    "HTTP_X_KIKOKON_USER": "morgan",
    "HTTP_X_KIKOKON_ROLE": "PRODUCT_OWNER",
}


def _make_rgb_png(width: int, height: int, rgb: tuple[int, int, int] = (200, 50, 20)) -> bytes:
    """Erzeugt ein valides 8-Bit-RGB-PNG (color_type=2) ohne externe Bibliotheken."""
    raw_rows = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw_rows)) + chunk(b"IEND", b"")


def _worker_profile(*_args, **_kwargs):
    return {"id": "worker-claude", "adapter": "claude", "kind": "CLI", "enabled": True}


class DesignMockupSkillAndPromptTests(TestCase):
    def test_dummy_images_skill_and_prompt_omit_switch_and_include_tokens_and_epaper(self):
        self.assertIn("dummy-images", BUILTIN_SKILLS)
        guide = DesignGuide.objects.create(
            name="E-Paper-Guide",
            tokens_version="1.4.0",
            tokens_json={
                "color": {
                    "primary": {"$value": "#111111"},
                    "accent": {"$value": "{color.primary}"},
                },
                "font": {"size": {"base": {"$value": "16px"}}},
            },
        )
        app = Application.objects.create(
            name="Stall-Display",
            dummy_profile=Application.DummyProfile.IMAGES,
            design_guide=guide,
        )
        task = Task.objects.create(
            application=app,
            task_number=701,
            title="E-Paper Stalltemperatur anzeigen",
            ui_phase=Task.UiPhase.DUMMY,
        )

        prompt = enrich_task_prompt(task, "Entwurfsbild erstellen.", "none", in_worktree=True)
        self.assertIn("SKILL: ENTWURFSBILDER AUS DEM DESIGN GUIDE", prompt)
        self.assertIn("E-Paper-Guide", prompt)
        self.assertIn("#111111", prompt)
        self.assertIn("Kein Schalter", prompt)
        self.assertIn("Graustufen", prompt)
        # Das Schutzgeländer sperrt den Browser-Container im KI-Lauf; gerendert wird in der Galerie
        self.assertNotIn("tw-design-render", prompt)
        self.assertIn("Nicht selbst rendern", prompt)
        self.assertIn("```html-Codeblock", prompt)
        self.assertNotIn("data-tw-story", prompt)
        self.assertNotIn("MSW", prompt)


class DesignMockupTokenHtmlAndPngTests(TestCase):
    def test_token_css_and_epaper_grayscale_png_conversion(self):
        from apps.ai_assistant.design_mockups import (
            build_token_css,
            enrich_html_with_tokens,
            png_info,
            png_to_grayscale,
        )

        guide = DesignGuide.objects.create(
            name="Landes-Tokens",
            tokens_version="2.0.0",
            tokens_json={
                "color": {
                    "brand": {"$value": "#1b6b3a"},
                    "buttonBg": {"$value": "{color.brand}"},
                },
                "spacing": {"md": {"$value": "16px"}},
            },
        )
        css = build_token_css(guide)
        self.assertIn("--color-brand: #1b6b3a;", css)
        self.assertIn("--color-button-bg: #1b6b3a;", css)
        self.assertIn("--spacing-md: 16px;", css)

        html = enrich_html_with_tokens(
            '<div style="background:var(--color-brand)">Hallo</div>',
            guide,
            width=800,
            height=480,
            grayscale=True,
            title="E-Paper Test",
        )
        self.assertIn("<!DOCTYPE html>", html)
        self.assertIn("--color-brand: #1b6b3a;", html)
        self.assertIn("grayscale(100%)", html)
        self.assertIn("width: 800px", html)

        color_png = _make_rgb_png(4, 3, (220, 40, 10))
        self.assertEqual(png_info(color_png), {"width": 4, "height": 3, "color_type": 2, "bit_depth": 8})
        gray_png = png_to_grayscale(color_png)
        self.assertEqual(png_info(gray_png), {"width": 4, "height": 3, "color_type": 0, "bit_depth": 8})


@override_settings(WORKER_URL="http://worker.test:8099")
class DesignMockupApiAndGalleryTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.guide = DesignGuide.objects.create(
            name="ESP32-Guide",
            tokens_version="1.0.0",
            tokens_json={"color": {"fg": {"$value": "#000000"}, "bg": {"$value": "#ffffff"}}},
        )
        self.project = Project.objects.create(name="SmartStall")
        self.app = Application.objects.create(
            name="Stall-EPaper",
            dummy_profile=Application.DummyProfile.IMAGES,
            design_guide=self.guide,
        )
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        self.task = Task.objects.create(
            project=self.project,
            application=self.app,
            task_number=710,
            title="E-Paper Übersicht 800x480",
            ui_phase=Task.UiPhase.DUMMY,
        )

    @patch("apps.ai_assistant.design_mockups.WorkerService.render_design_html")
    def test_create_render_epaper_grayscale_and_feedback_pins_flow(self, mock_render):
        rgb_png = _make_rgb_png(800, 480, (120, 180, 60))
        mock_render.return_value = {
            "success": True,
            "width": 800,
            "height": 480,
            "grayscale": True,
            "png_b64": base64.b64encode(rgb_png).decode("ascii"),
        }

        created = self.client.post(
            "/api/v1/design-mockups/",
            {
                "task_id": str(self.task.pk),
                "title": "Stall-Display Hauptansicht",
                "target_kind": "epaper",
                "width": 800,
                "height": 480,
                "html_source": '<main style="color:var(--color-fg)">21,4 °C</main>',
                "render_now": True,
            },
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(created.status_code, 201, created.content)
        body = created.json()
        self.assertTrue(body["grayscale"])
        self.assertEqual(body["render_status"], "ready")
        self.assertEqual(body["width"], 800)
        self.assertEqual(body["height"], 480)
        self.assertEqual(body["tokens_version"], "1.0.0")
        self.assertTrue(body["image_url"].endswith(f"/api/v1/design-mockups/{body['id']}/image"))

        # Worker received token-enriched HTML with exact size and grayscale=True
        call_kwargs = mock_render.call_args.kwargs
        self.assertEqual(call_kwargs["width"], 800)
        self.assertEqual(call_kwargs["height"], 480)
        self.assertTrue(call_kwargs["grayscale"])
        self.assertIn("--color-fg: #000000;", call_kwargs["html"])

        # Served image is a valid 8-bit grayscale PNG
        img_resp = self.client.get(f"/api/v1/design-mockups/{body['id']}/image")
        self.assertEqual(img_resp.status_code, 200)
        self.assertEqual(img_resp["Content-Type"], "image/png")
        from apps.ai_assistant.design_mockups import png_info

        self.assertEqual(png_info(img_resp.content)["color_type"], 0)

        # Place Feedback-Pin on image -> creates Task Comment & increments pin_number
        pin_resp = self.client.post(
            f"/api/v1/design-mockups/{body['id']}/pins",
            {"x_pct": 25.0, "y_pct": 60.0, "message": "Schriftgröße Temperatur vergrößern", "kind": "note"},
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(pin_resp.status_code, 201, pin_resp.content)
        pin = pin_resp.json()
        self.assertEqual(pin["pin_number"], 1)
        self.assertEqual(pin["status"], "open")
        self.assertTrue(
            Comment.objects.filter(
                task=self.task,
                kind=Comment.KIND_HINT,
                content__icontains="Schriftgröße Temperatur vergrößern",
            ).exists()
        )

        # Resolve pin
        resolve_resp = self.client.patch(
            f"/api/v1/design-mockups/{body['id']}/pins/{pin['id']}",
            {"status": "resolved"},
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(resolve_resp.status_code, 200)
        self.assertEqual(resolve_resp.json()["status"], "resolved")

        # Approve IMAGES task without Forgejo PR -> switches to UMSETZUNG and attaches mockup PNG for AI
        approve_resp = self.client.post(f"/api/v1/tasks/{self.task.pk}/dummy/approve", content_type="application/json", **PO_HEADERS)
        self.assertEqual(approve_resp.status_code, 200, approve_resp.content)
        self.assertEqual(approve_resp.json()["ui_phase"], "UMSETZUNG")

        from apps.ai_assistant.attachments import collect_ai_attachments

        atts = collect_ai_attachments("", task=self.task)
        self.assertEqual(len(atts), 1)
        self.assertIn("Stall-Display", atts[0]["filename"])

        # UMSETZUNG prompt references approved mockup and omits switch removal / tw-dummy-check
        self.task.refresh_from_db()
        impl_prompt = enrich_task_prompt(self.task, "Umsetzen.", "test-driven-development", in_worktree=True)
        self.assertIn("Abgenommene Entwurfsbilder", impl_prompt)
        self.assertIn("Stall-Display Hauptansicht", impl_prompt)
        self.assertNotIn("tw-dummy-check", impl_prompt)

        # Pin validation & delete
        bad_pin = self.client.post(
            f"/api/v1/design-mockups/{body['id']}/pins",
            {"x_pct": 120.0, "y_pct": 10.0, "message": "Außerhalb"},
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(bad_pin.status_code, 422)
        del_pin = self.client.delete(f"/api/v1/design-mockups/{body['id']}/pins/{pin['id']}", **PO_HEADERS)
        self.assertEqual(del_pin.status_code, 200)

    def test_upload_epaper_png_converts_to_grayscale_and_reconciles_failed_ai_run(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from apps.ai_assistant.design_mockups import png_info
        from apps.ai_assistant.models_mockup import DesignMockup

        created = self.client.post(
            "/api/v1/design-mockups/",
            {
                "task_id": str(self.task.pk),
                "title": "Upload E-Paper",
                "target_kind": "epaper",
                "width": 296,
                "height": 128,
            },
            content_type="application/json",
            **PO_HEADERS,
        ).json()
        rgb_file = SimpleUploadedFile("epaper.png", _make_rgb_png(296, 128, (255, 80, 10)), content_type="image/png")
        up = self.client.post(
            f"/api/v1/design-mockups/{created['id']}/upload-image",
            {"file": rgb_file},
            **PO_HEADERS,
        )
        self.assertEqual(up.status_code, 200, up.content)
        img_resp = self.client.get(f"/api/v1/design-mockups/{created['id']}/image")
        self.assertEqual(png_info(img_resp.content), {"width": 296, "height": 128, "color_type": 0, "bit_depth": 8})

        failed_run = AgentExecutionRun.objects.create(title="Gen Fail", status="FAILED", summary="Worker offline")
        DesignMockup.objects.filter(pk=created["id"]).update(render_status="generating", ai_run=failed_run)
        reconciled = self.client.get(f"/api/v1/design-mockups/{created['id']}", role="PRODUCT_OWNER").json()
        self.assertEqual(reconciled["render_status"], "failed")
        self.assertIn("Worker offline", reconciled["render_error"])

    @patch("apps.ai_assistant.design_mockups.WorkerService.render_design_html")
    @patch("apps.ai_assistant.design_mockups.resolve_analysis_profile", side_effect=_worker_profile)
    @patch("apps.ai_assistant.router.run_in_background")
    def test_async_ai_generate_mockup_produces_html_and_renders_png(self, _mock_bg, _mock_prof, mock_render):
        mock_render.return_value = {
            "success": True,
            "width": 600,
            "height": 800,
            "grayscale": False,
            "png_b64": base64.b64encode(_make_rgb_png(600, 800, (10, 80, 140))).decode("ascii"),
        }
        gen = self.client.post(
            "/api/v1/design-mockups/generate",
            {
                "task_id": str(self.task.pk),
                "title": "Benachrichtigungs-Mail",
                "target_kind": "email",
                "width": 600,
                "height": 800,
                "instructions": "E-Mail mit Bestellstatus und Testdaten",
            },
            content_type="application/json",
            **PO_HEADERS,
        )
        self.assertEqual(gen.status_code, 202, gen.content)
        data = gen.json()
        self.assertEqual(data["render_status"], "generating")
        run_id = data["ai_run_id"]
        self.assertIsNotNone(run_id)

        run = AgentExecutionRun.objects.get(id=run_id)
        self.assertEqual(run.queue_entry.project_id, self.task.project_id, "Sonst gilt die Projektzuordnung der Worker nicht.")
        _finish_worker_run(
            run.id,
            {
                "success": True,
                "cli": "claude",
                "model": "worker-claude-cli",
                "output": "```html\n<!DOCTYPE html><html><body><h1>E-Mail Entwurf</h1></body></html>\n```",
                "duration_ms": 1200,
            },
            dict(run.resume_context),
        )

        detail = self.client.get(f"/api/v1/design-mockups/{data['id']}", role="PRODUCT_OWNER").json()
        self.assertEqual(detail["render_status"], "ready")
        self.assertIn("<h1>E-Mail Entwurf</h1>", detail["html_source"])
        self.assertIn("--color-fg: #000000;", detail["html_source"])
        self.assertEqual(detail["width"], 600)
        self.assertEqual(detail["height"], 800)


class WorkerDesignRenderRouteTests(TestCase):
    @private_only("scripts/imac_worker_preview_routes.py")
    def test_worker_design_render_route_converts_epaper_grayscale_and_validates(self):
        import sys
        from pathlib import Path

        scripts_dir = str(Path(__file__).resolve().parents[3] / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import imac_worker_preview_routes as routes

        self.assertIn("/design/render", routes.ROUTES)
        status, err_body = routes.design_render({"html": "", "width": 800, "height": 480})
        self.assertEqual(status, 400)
        self.assertFalse(err_body["success"])

        rgb_png = _make_rgb_png(320, 240, (255, 0, 0))
        fake_stdout = json.dumps({
            "success": True,
            "width": 320,
            "height": 240,
            "grayscale": True,
            "png_b64": base64.b64encode(rgb_png).decode("ascii"),
        })

        class FakeProc:
            returncode = 0
            stdout = fake_stdout
            stderr = ""

        with (
            patch.object(routes, "_design_render_cmd", return_value=["/home/runner/bin/tw-design-render"]),
            patch.object(routes.subprocess, "run", return_value=FakeProc()),
        ):
            code, out = routes.design_render({
                "html": "<html><body>Hi</body></html>",
                "width": 320,
                "height": 240,
                "grayscale": True,
            })
        self.assertEqual(code, 200)
        self.assertTrue(out["success"])
        self.assertTrue(out["grayscale"])
        rendered = base64.b64decode(out["png_b64"])
        # IHDR byte 25 (index 9 in IHDR payload: 8 sig + 4 len + 4 'IHDR' + 8 dims + 1 depth = 25) is color_type 0
        self.assertEqual(rendered[25], 0)
