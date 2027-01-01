"""Phase 4.2: Kommentare nach Zweck – Hinweis, Anweisung, Vorprüfung.

Wie Kommentare in den Prompt der Umsetzung gehen, prüft seit TW-513 tests_include_comments.
"""
import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from apps.ai_assistant.blocker_context import build_blocker_section
from apps.collaboration.models import Comment, UserProfile
from apps.collaboration.services import post_comment
from apps.projects.models import Project
from apps.tasks.models import Task, TaskLink


def _comment(task, author, content, minutes, **kw):
    c = Comment.objects.create(task=task, author_name=author, content=content, **kw)
    Comment.objects.filter(id=c.id).update(created_at=timezone.now() - timedelta(minutes=100 - minutes))
    return c


class CommentKindInPromptTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.task = Task.objects.create(title="Releases", project=self.project, status="IN_PROGRESS")

    def test_precheck_of_a_blocker_is_not_its_result(self):
        blocker = Task.objects.create(title="Vorgänger", project=self.project, status="DONE")
        TaskLink.objects.create(source_task=blocker, target_task=self.task, link_type="BLOCKS")
        _comment(blocker, "Morgan", "@claude nur lesen bitte", 1, kind="VORPRUEFUNG")
        _comment(blocker, "Morgan", "Entschieden: Variante B", 2)
        section = build_blocker_section(self.task)
        self.assertIn("Variante B", section)
        self.assertNotIn("nur lesen", section)


class CommentKindApiTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P")
        self.task = Task.objects.create(title="T", project=self.project)
        self.author = User.objects.create_user(username="Morgan")
        UserProfile.objects.create(user=self.author, role="PRODUCT_OWNER")
        self.client.defaults["HTTP_ORIGIN"] = "http://testserver"
        self.client.force_login(self.author)

    def _post(self, **body):
        return self.client.post(
            "/api/v1/collaboration/comments",
            data=json.dumps({"task_id": str(self.task.id), "author_name": "Morgan", **body}),
            content_type="application/json",
        )

    def test_plain_comment_is_a_hint(self):
        res = self._post(content="Bitte das Feld umbenennen")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["kind"], "HINWEIS")

    def test_question_to_an_ai_agent_becomes_a_precheck(self):
        with patch("apps.collaboration.services._spawn_ai_response_async") as spawn:
            res = self._post(content="@claude prüfe das, nur lesen")
        self.assertEqual(res.json()["kind"], "VORPRUEFUNG")
        spawn.assert_called_once()

    def test_explicit_kind_wins_over_the_automatic_one(self):
        with patch("apps.collaboration.services._spawn_ai_response_async"):
            res = self._post(content="@claude das gilt auch für die Umsetzung", kind="anweisung")
        self.assertEqual(res.json()["kind"], "ANWEISUNG")

    def test_unknown_kind_is_rejected(self):
        res = self._post(content="x", kind="BEFEHL")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(Comment.objects.count(), 0)

    def test_kind_can_be_changed_and_is_kept_when_only_the_text_changes(self):
        comment = Comment.objects.create(task=self.task, author=self.author, author_name="Morgan",
                                         author_authenticated=True, content="alt", kind="VORPRUEFUNG")
        url = f"/api/v1/collaboration/comments/{comment.id}"
        res = self.client.patch(url, data=json.dumps({"content": "neu"}), content_type="application/json")
        self.assertEqual(res.json()["kind"], "VORPRUEFUNG")
        res = self.client.patch(url, data=json.dumps({"content": "neu", "kind": "ANWEISUNG"}), content_type="application/json")
        self.assertEqual(res.json()["kind"], "ANWEISUNG")
        bad = self.client.patch(url, data=json.dumps({"content": "neu", "kind": "BEFEHL"}), content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        comment.refresh_from_db()
        self.assertEqual(comment.kind, "ANWEISUNG")

    def test_ai_answer_is_stored_as_precheck_and_a_failure_as_hint(self):
        from apps.collaboration.services import trigger_ai_response

        question, _ = post_comment("Was fehlt hier?", task=self.task, author_name="Morgan")
        with patch.dict("os.environ", {"AI_PROVIDER": "ollama"}), patch(
            "apps.ai_assistant.services.OllamaService"
        ) as ollama:
            ollama.return_value.execute_prompt.return_value = {"response": "Befund: Feld fehlt.", "status_ok": True}
            trigger_ai_response(question, self.task, None, ["ollama"])
            ollama.return_value.execute_prompt.return_value = {"response": "kaputt", "status_ok": False}
            trigger_ai_response(question, self.task, None, ["ollama"])
        answers = list(Comment.objects.filter(task=self.task, is_ai_agent=True).order_by("created_at"))
        self.assertEqual([a.kind for a in answers], ["VORPRUEFUNG", "HINWEIS"])
