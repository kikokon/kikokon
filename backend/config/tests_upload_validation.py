"""TW-462: Upload-Inhalte und Entpackgrenzen an den API-Endpunkten."""
import base64
import io
import struct
import zipfile
import zlib
from unittest.mock import Mock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings

from apps.ai_assistant.models_mockup import DesignMockup
from apps.tasks.models import Task, TaskAttachment


def make_png(width=2, height=2, rows=b"\0" * 14):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def make_docx(extra=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hallo Welt</w:t></w:r></w:p></w:body></w:document>')
        if extra is not None:
            archive.writestr("word/media/bomb.bin", extra)
    return buffer.getvalue()


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
class UploadValidationTests(TestCase):
    def setUp(self):
        self.task = Task.objects.create(title="Upload-Test")
        self.mockup = DesignMockup.objects.create(task=self.task, title="Entwurf", grayscale=True)

    def attachment(self, data, name="image.png", mime="image/png"):
        return self.client.post("/api/v1/tasks/attachments", {
            "file": SimpleUploadedFile(name, data, content_type=mime),
            "task_id": str(self.task.pk),
        })

    def document(self, data, name):
        return self.client.post("/api/v1/ai/extract-document", {
            "file": SimpleUploadedFile(name, data),
        })

    def test_html_or_script_disguised_as_png_is_rejected(self):
        for data in (b"<html><script>alert(1)</script></html>", b"alert(1)"):
            with self.subTest(data=data):
                response = self.attachment(data)
                self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(TaskAttachment.objects.exists())

    def test_real_png_with_generic_mime_works(self):
        response = self.attachment(make_png(), mime="application/octet-stream")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["content_type"], "image/png")

    def test_huge_attachment_rejected_from_png_header(self):
        # Only the header advertises a huge image. No large allocation is needed.
        png = make_png(100_000, 100_000)
        response = self.attachment(png)
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("Pixel", response.json()["detail"])

    def test_huge_mockup_rejected_before_grayscale_decompression(self):
        png = make_png(100_000, 100_000)
        with patch("apps.ai_assistant.mockup_router.png_to_grayscale", return_value=png) as grayscale:
            response = self.client.post(f"/api/v1/design-mockups/{self.mockup.pk}/upload-image", {
                "file": SimpleUploadedFile("huge.png", png, content_type="image/png"),
            })
        self.assertIn(response.status_code, (400, 413, 422), response.content)
        self.assertIn("Pixel", response.json()["detail"])
        grayscale.assert_not_called()
        self.mockup.refresh_from_db()
        self.assertFalse(self.mockup.png_bytes)

    def test_docx_bomb_is_rejected_before_reading_any_archive_entry(self):
        bomb = make_docx(b"x" * (1024 * 1024))
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("ZIP entry opened")) as opened:
            response = self.document(bomb, "bomb.docx")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("Kompressionsverhältnis", response.json()["detail"])
        opened.assert_not_called()

    @patch("config.upload_validation.MAX_DOCX_UNCOMPRESSED_BYTES", 200)
    def test_docx_total_unpacked_size_is_checked_before_reading(self):
        docx = make_docx()
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("ZIP entry opened")) as opened:
            response = self.document(docx, "large.docx")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("entpackt", response.json()["detail"])
        opened.assert_not_called()

    def test_document_types_require_their_signatures(self):
        for name in ("fake.pdf", "fake.docx"):
            with self.subTest(name=name):
                response = self.document(b"<html>not a document</html>", name)
                self.assertEqual(response.status_code, 400, response.content)

    def test_normal_docx_works(self):
        response = self.document(make_docx(), "normal.docx")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["content"], "Hallo Welt")
        self.assertFalse(response.json()["truncated"])

    @patch("pypdf.PdfReader")
    def test_pdf_stops_extracting_at_character_budget(self, reader):
        pages = [Mock(), Mock(), Mock()]
        pages[0].extract_text.return_value = "a" * 40_000
        pages[1].extract_text.return_value = "b" * 40_000
        pages[2].extract_text.return_value = "Must not be extracted"
        reader.return_value.pages = pages
        response = self.document(b"%PDF-1.7\n", "document.pdf")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["truncated"])
        self.assertEqual(response.json()["content"][:60_000], "a" * 40_000 + "\n\n" + "b" * 19_998)
        pages[2].extract_text.assert_not_called()

    @patch("pypdf.PdfReader")
    def test_pdf_stops_when_page_exactly_fills_budget(self, reader):
        pages = [Mock(), Mock()]
        pages[0].extract_text.return_value = "a" * 60_000
        reader.return_value.pages = pages
        response = self.document(b"%PDF-1.7\n", "document.pdf")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["truncated"])
        pages[1].extract_text.assert_not_called()

    def test_real_pdf_import(self):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        page = writer.add_blank_page(width=200, height=200)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 10 100 Td (Hallo Welt) Tj ET")
        page[NameObject("/Contents")] = stream
        buffer = io.BytesIO()
        writer.write(buffer)
        response = self.document(buffer.getvalue(), "normal.pdf")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["content"], "Hallo Welt")
        self.assertFalse(response.json()["truncated"])

    @patch("pypdf.PdfReader")
    def test_normal_pdf_keeps_page_separators(self, reader):
        pages = [Mock(), Mock(), Mock()]
        for page, value in zip(pages, (" Hallo ", "", "Welt")):
            page.extract_text.return_value = value
        reader.return_value.pages = pages
        response = self.document(b"%PDF-1.7\n", "normal.pdf")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["content"], "Hallo\n\nWelt")
        self.assertFalse(response.json()["truncated"])

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_help_chat_does_not_send_disguised_png_to_litellm(self, completion):
        completion.return_value = {"text": "Antwort", "model": "test-model"}
        encoded = base64.b64encode(b"<script>alert(1)</script>").decode()
        response = self.client.post("/api/v1/ai/help-chat", {
            "message": "Hilfe", "model_target": "litellm",
            "images": [{"data_url": f"data:image/png;base64,{encoded}"}],
        }, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["reply"], "Antwort")
        content = completion.call_args.kwargs["messages"][1]["content"]
        self.assertNotIn(encoded, str(content))


class EncodedImageUploadTests(SimpleTestCase):
    def test_chat_rejects_html_in_a_png_data_url(self):
        from apps.ai_assistant.attachments import data_url_attachment

        encoded = base64.b64encode(b"<html>invalid</html>").decode()
        self.assertIsNone(data_url_attachment(f"data:image/png;base64,{encoded}", "bild"))

    def test_preview_rejects_huge_png_before_storing_screenshot(self):
        from apps.ai_assistant.preview_feedback import _decode_screenshot
        from ninja.errors import HttpError

        encoded = base64.b64encode(make_png(100_000, 100_000)).decode()
        with self.assertRaisesRegex(HttpError, "Pixel"):
            _decode_screenshot(encoded)

    def test_png_grayscale_decompression_is_bounded_by_dimensions(self):
        from apps.ai_assistant.design_mockups import DesignMockupError, png_to_grayscale

        png = make_png(rows=b"\0" * (1024 * 1024))
        # Isolate the grayscale decompressor from the preceding format check.
        with patch("apps.ai_assistant.design_mockups.validate_upload"):
            with self.assertRaisesRegex(DesignMockupError, "erwartete Größe"):
                png_to_grayscale(png)
