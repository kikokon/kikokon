"""Tests: Bildanhänge werden für KI-Läufe gesammelt und an den Worker geschickt."""
import base64
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.ai_assistant.attachments import collect_ai_attachments, data_url_attachment
from apps.projects.models import Project, ProjectThread
from apps.servicedesk.models import ServiceDeskTicket
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskAttachment

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMQUDAAAACkAGE0Zn1yAAAAAElFTkSuQmCC")


class AiAttachmentsTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        (self.data_dir / "attachments").mkdir()
        self.override = override_settings(DATA_DIR=str(self.data_dir))
        self.override.enable()
        self.project = Project.objects.create(name="Anhang-Projekt", repo_path="/home/runner/repos/x")
        self.thread = ProjectThread.objects.create(project=self.project, title="Thread", phase="IN_DEVELOPMENT")
        self.task = Task.objects.create(project=self.project, thread=self.thread, title="Task", category="BACKEND_SERVICE")

    def tearDown(self):
        self.override.disable()
        self.tmp.cleanup()

    def _att(self, data=PNG, write=True, filename="bild.png", content_type="image/png", **fk):
        att = TaskAttachment.objects.create(
            filename=filename, content_type=content_type, stored_name=f"{filename}-{len(fk)}-{TaskAttachment.objects.count()}", size_bytes=len(data), **fk
        )
        if write:
            (self.data_dir / "attachments" / att.stored_name).write_bytes(data)
        return att

    def test_collects_task_thread_and_ticket_images(self):
        a_task = self._att(task=self.task)
        a_thread = self._att(thread=self.thread, filename="thread.png")
        ticket = ServiceDeskTicket.objects.create(helix_ticket_id="INC1", title="T", description="D", created_task=self.task)
        a_ticket = self._att(ticket=ticket, filename="ticket.jpg", content_type="image/jpeg")
        result = collect_ai_attachments("Bitte prüfen", task=self.task)
        self.assertEqual([r["id"] for r in result], [str(a_task.id), str(a_thread.id), str(a_ticket.id)])
        self.assertEqual(base64.b64decode(result[0]["data_b64"]), PNG)
        self.assertEqual(result[2]["content_type"], "image/jpeg")

    def test_prompt_linked_attachment_first_and_explicit_thread(self):
        other_thread = ProjectThread.objects.create(project=self.project, title="Konzept", phase="IN_DEVELOPMENT")
        a_thread = self._att(thread=other_thread, filename="konzept.png")
        foreign = self._att(task=Task.objects.create(project=self.project, title="Fremd", category="BACKEND_SERVICE"))
        prompt = f"Siehe ![x](/api/v1/tasks/attachments/{foreign.id}/file)"
        result = collect_ai_attachments(prompt, thread=other_thread)
        self.assertEqual([r["id"] for r in result], [str(foreign.id), str(a_thread.id)])

    def test_foreign_project_attachments_are_excluded(self):
        other = Project.objects.create(name="Fremdprojekt")
        foreign_thread = ProjectThread.objects.create(project=other, title="Fremd")
        foreign_task = Task.objects.create(project=other, title="Fremd")
        foreign_ticket = ServiceDeskTicket.objects.create(helix_ticket_id="INC2", title="Fremd", project=other, created_task=self.task)
        foreign = [
            self._att(task=foreign_task),
            self._att(thread=foreign_thread),
            self._att(ticket=foreign_ticket),
            self._att(task=self.task, thread=foreign_thread),
        ]
        own = self._att(task=self.task)
        prompt = " ".join(f"/api/v1/tasks/attachments/{att.id}/file" for att in foreign)
        self.assertEqual([a["id"] for a in collect_ai_attachments(prompt, task=self.task)], [str(own.id)])
        self.assertEqual(collect_ai_attachments(prompt), [])

    def test_project_only_context_resolves_only_linked_own_attachments(self):
        own = self._att(task=self.task)
        self._att(task=self.task)
        foreign = self._att(task=Task.objects.create(title="Ohne Projekt"))
        prompt = f"/api/v1/tasks/attachments/{own.id}/file /api/v1/tasks/attachments/{foreign.id}/file"
        self.assertEqual([a["id"] for a in collect_ai_attachments(prompt, project=self.project)], [str(own.id)])

    def test_missing_file_and_non_image_are_skipped(self):
        self._att(task=self.task, write=False)
        self._att(task=self.task, filename="notiz.txt", content_type="text/plain")
        ok = self._att(task=self.task, filename="ok.png")
        result = collect_ai_attachments("", task=self.task)
        self.assertEqual([r["id"] for r in result], [str(ok.id)])

    def test_limits_from_settings(self):
        cfg = SystemSettings.get_solo()
        cfg.ai_attachments_max_count = 2
        cfg.save()
        for i in range(4):
            self._att(task=self.task, filename=f"b{i}.png")
        self.assertEqual(len(collect_ai_attachments("", task=self.task)), 2)

        cfg.ai_attachments_max_count = 10
        cfg.ai_attachments_max_mb = 1
        cfg.save()
        TaskAttachment.objects.all().delete()
        self._att(task=self.task, data=b"x" * (700 * 1024), filename="gross1.png")
        self._att(task=self.task, data=b"x" * (700 * 1024), filename="gross2.png")
        small = self._att(task=self.task, filename="klein.png")
        ids = [r["id"] for r in collect_ai_attachments("", task=self.task)]
        self.assertEqual(len(ids), 2)
        self.assertIn(str(small.id), ids)

        cfg.ai_attachments_max_count = 0
        cfg.save()
        self.assertEqual(collect_ai_attachments("", task=self.task), [])

    def test_never_raises(self):
        with patch("apps.ai_assistant.attachments._candidates", side_effect=RuntimeError("kaputt")):
            self.assertEqual(collect_ai_attachments("", task=self.task), [])

    def test_data_url_attachment(self):
        payload = base64.b64encode(PNG).decode()
        att = data_url_attachment(f"data:image/png;base64,{payload}", "chat-bild-1")
        self.assertEqual(att["filename"], "chat-bild-1.png")
        self.assertEqual(att["data_b64"], payload)
        self.assertIsNone(data_url_attachment("data:text/html;base64,AAAA", "x"))
        self.assertIsNone(data_url_attachment("data:image/png;base64,***", "x"))

    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_execute_cli_sends_attachments_in_body(self, mock_post):
        from apps.ai_assistant.worker_service import WorkerService

        att = self._att(task=self.task)
        mock_post.return_value.json.return_value = {"success": True, "output": "OK", "duration_ms": 1}
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True}):
            res = WorkerService().execute_cli(cli="claude", prompt="Sag OK", task=self.task, cwd="/home/runner/repos/x")
        body = mock_post.call_args.kwargs["json"]
        self.assertEqual(body["cwd"], "/home/runner/repos/x")
        self.assertEqual(body["repo_path"], self.project.repo_path)
        self.assertEqual([a["id"] for a in body["attachments"]], [str(att.id)])
        self.assertEqual(res["attachments_sent"], 1)

    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_execute_cli_without_attachments_keeps_body(self, mock_post):
        from apps.ai_assistant.worker_service import WorkerService

        mock_post.return_value.json.return_value = {"success": True, "output": "OK", "duration_ms": 1}
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True}):
            WorkerService().execute_cli(cli="claude", prompt="Sag OK", task=self.task)
        self.assertNotIn("attachments", mock_post.call_args.kwargs["json"])
