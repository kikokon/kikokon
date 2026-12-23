from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.ai_assistant.task_comments import SECTION_MARKER, add_task_comments, build_comment_section
from apps.collaboration.models import Comment
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task


def _comment(task, author, content, minutes, **kw):
    c = Comment.objects.create(task=task, author_name=author, content=content, **kw)
    Comment.objects.filter(id=c.id).update(created_at=timezone.now() - timedelta(minutes=100 - minutes))
    return c


class TaskCommentsInPromptTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.task = Task.objects.create(title="Releases", project=self.project, status="IN_PROGRESS")

    def test_human_comments_newest_last_system_comments_skipped(self):
        _comment(self.task, "Morgan", "Erste Vorgabe", 1)
        _comment(self.task, "KI-Umsetzung", "Folgetasks entstanden", 2, is_ai_agent=True)
        _comment(self.task, "ThreadWeaver Guard", "Guard-Hinweis", 3)
        _comment(self.task, "Morgan", "Eindeutigkeitsregel (release, stage) entfernen", 4)
        section = build_comment_section(self.task)
        self.assertIn(SECTION_MARKER, section)
        self.assertLess(section.index("Erste Vorgabe"), section.index("Eindeutigkeitsregel"))
        self.assertNotIn("Folgetasks", section)
        self.assertNotIn("Guard-Hinweis", section)

    def test_limit_from_settings_and_off_switch(self):
        for i in range(5):
            _comment(self.task, "Morgan", f"Vorgabe {i}", i)
        settings_obj = SystemSettings.get_solo()
        settings_obj.ai_prompt_task_comments_max = 2
        settings_obj.save()
        section = build_comment_section(self.task)
        self.assertIn("Vorgabe 4", section)
        self.assertIn("Vorgabe 3", section)
        self.assertNotIn("Vorgabe 2", section)
        settings_obj.ai_prompt_task_comments_max = 0
        settings_obj.save()
        self.assertEqual(add_task_comments("Auftrag", self.task), "Auftrag")

    def test_long_comments_are_clipped(self):
        Comment.objects.create(task=self.task, author_name="Morgan", content="x" * 5000)
        self.assertLess(len(build_comment_section(self.task)), 2000)

    def test_add_is_idempotent(self):
        Comment.objects.create(task=self.task, author_name="Morgan", content="Vorgabe")
        once = add_task_comments("Auftrag", self.task)
        self.assertEqual(add_task_comments(once, self.task), once)

    @patch("apps.ai_assistant.router._ensure_task_ready_for_ai_implementation")
    @patch("apps.ai_assistant.router.start_background_cli_run")
    def test_worker_execute_sends_comments_to_cli(self, start_run, _ready):
        start_run.side_effect = RuntimeError("stop")
        Comment.objects.create(task=self.task, author_name="Morgan", content="Historie der Deployments behalten")
        with self.assertRaises(RuntimeError):
            self.client.post(
                "/api/v1/ai/worker/execute",
                data={
                    "cli": "agy", "prompt": "Task umsetzen", "task_id": str(self.task.id),
                    "use_repo_context": True, "use_isolated_worktree": True, "async_mode": True,
                },
                content_type="application/json",
            )
        prompt = start_run.call_args.kwargs["prompt"]
        self.assertIn("Task umsetzen", prompt)
        self.assertIn("Historie der Deployments behalten", prompt)
