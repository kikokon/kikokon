"""Phase 4.2: Kommentare nach Zweck – Hinweis, Anweisung, Vorprüfung."""
import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from apps.ai_assistant.blocker_context import build_blocker_section
from apps.ai_assistant.task_comments import (
    PRECHECK_MARKER,
    SECTION_MARKER,
    add_task_comments,
    build_comment_section,
    build_precheck_section,
)
from apps.collaboration.models import Comment, UserProfile
from apps.collaboration.services import post_comment
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink


def _comment(task, author, content, minutes, **kw):
    c = Comment.objects.create(task=task, author_name=author, content=content, **kw)
    Comment.objects.filter(id=c.id).update(created_at=timezone.now() - timedelta(minutes=100 - minutes))
    return c


class CommentKindInPromptTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.task = Task.objects.create(title="Releases", project=self.project, status="IN_PROGRESS")

    def test_precheck_is_context_and_never_a_binding_hint(self):
        """C7: „nur lesen“ aus der Vorprüfung darf nicht als Vorgabe in der Umsetzung landen."""
        _comment(self.task, "Morgan", "@claude prüfe das bitte, nur lesen, nichts ändern", 1, kind="VORPRUEFUNG")
        _comment(self.task, "Claude Code CLI", "Befund: Feld fehlt im Schema.", 2, kind="VORPRUEFUNG", is_ai_agent=True)
        _comment(self.task, "Morgan", "Feld als Pflichtfeld anlegen", 3)
        hints = build_comment_section(self.task)
        self.assertIn("Feld als Pflichtfeld", hints)
        self.assertNotIn("nur lesen", hints)
        self.assertNotIn("Befund", hints)
        precheck = build_precheck_section(self.task)
        self.assertIn(PRECHECK_MARKER, precheck)
        self.assertIn("galten für die Prüfung", precheck)
        self.assertIn("nur lesen, nichts ändern", precheck)
        self.assertIn("Claude Code CLI (KI)", precheck)
        self.assertLess(precheck.index("prüfe das bitte"), precheck.index("Befund"))

    def test_prompt_gets_both_sections_once(self):
        _comment(self.task, "Morgan", "Vorgabe A", 1)
        _comment(self.task, "Claude Code CLI", "Befund B", 2, kind="VORPRUEFUNG", is_ai_agent=True)
        prompt = add_task_comments("Auftrag", self.task)
        self.assertLess(prompt.index(SECTION_MARKER), prompt.index(PRECHECK_MARKER))
        self.assertEqual(add_task_comments(prompt, self.task), prompt)
        self.assertEqual(prompt.count("Befund B"), 1)

    def test_only_precheck_comments_still_reach_the_prompt(self):
        _comment(self.task, "Claude Code CLI", "Befund B", 1, kind="VORPRUEFUNG", is_ai_agent=True)
        prompt = add_task_comments("Auftrag", self.task)
        self.assertNotIn(SECTION_MARKER, prompt)
        self.assertIn(PRECHECK_MARKER, prompt)

    def test_plain_ai_answers_and_system_comments_stay_out(self):
        """Alte KI-Antworten (Art Hinweis) und Systemkommentare gehen wie bisher nicht mit."""
        _comment(self.task, "Claude Code CLI", "Alte Antwort", 1, is_ai_agent=True)
        _comment(self.task, "ThreadWeaver Guard", "Guard", 2, kind="VORPRUEFUNG", is_ai_agent=True)
        self.assertEqual(add_task_comments("Auftrag", self.task), "Auftrag")

    def test_instruction_is_marked_and_survives_the_budget(self):
        _comment(self.task, "Morgan", "Zuerst die Migration schreiben", 1, kind="ANWEISUNG", author_authenticated=True)
        for i in range(8):
            _comment(self.task, "Morgan", f"Hinweis {i} " + "x" * 1400, 2 + i)
        section = build_comment_section(self.task)
        self.assertIn("ANWEISUNG · Morgan", section)
        self.assertIn("Zuerst die Migration schreiben", section)
        self.assertIn("gehen jedem Hinweis vor", section)
        self.assertNotIn("Hinweis 0 ", section)  # der älteste Hinweis fällt dem Platz zum Opfer
        self.assertIn("Hinweis 7 ", section)

    def test_no_instruction_keeps_the_known_header(self):
        _comment(self.task, "Morgan", "Vorgabe", 1)
        self.assertNotIn("ANWEISUNG", build_comment_section(self.task))

    def test_precheck_respects_the_off_switch_and_its_own_cap(self):
        for i in range(9):
            _comment(self.task, "Claude Code CLI", f"Befund {i}", i, kind="VORPRUEFUNG", is_ai_agent=True)
        section = build_precheck_section(self.task)
        self.assertIn("Befund 8", section)
        self.assertIn("Befund 3", section)
        self.assertNotIn("Befund 2", section)
        cfg = SystemSettings.get_solo()
        cfg.ai_prompt_task_comments_max = 0
        cfg.save()
        self.assertEqual(build_precheck_section(self.task), "")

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
