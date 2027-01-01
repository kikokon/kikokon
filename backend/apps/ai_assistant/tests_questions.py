"""Phase 6.3: Rückfragen der KI – „Wartet auf Antwort“, Karte im Posteingang, genau eine Antwort."""
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from config.test_client import ApiReader
from django.test import Client, TestCase

from apps.ai_assistant import automation, questions
from apps.ai_assistant.models import AgentExecutionRun, AgentQuestion, AutomationRun
from apps.ai_assistant.router import _finish_worker_run, enrich_task_prompt
from apps.collaboration.models import Comment, UserProfile
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

WORKTREE = {"supported": True, "exists": True, "has_changes": True, "changed_files": ["a.py"]}
BLOCK = (
    "Ich habe zwei Stellen gefunden.\n\n```rueckfrage\n"
    + json.dumps({
        "finding": "Die Spalte alt_status wird noch gelesen.",
        "question": "Soll alt_status bleiben?",
        "options": ["Behalten", "Später entfernen", "Behalten"],
    })
    + "\n```"
)


class ParseQuestionTests(TestCase):
    def test_reads_the_last_valid_block(self):
        data = questions.parse_question(BLOCK)
        self.assertEqual(data["question"], "Soll alt_status bleiben?")
        self.assertEqual(data["options"], ["Behalten", "Später entfernen"])  # ohne Doppelte
        self.assertIn("alt_status", data["finding"])

    def test_invalid_or_empty_blocks_are_no_question(self):
        self.assertIsNone(questions.parse_question("Alles erledigt. Ran 3 tests OK"))
        self.assertIsNone(questions.parse_question("```rueckfrage\n{kaputt}\n```"))
        self.assertIsNone(questions.parse_question('```rueckfrage\n{"question": " "}\n```'))
        self.assertIsNone(questions.parse_question('```rueckfrage\n{"question": ["a"]}\n```'))

    def test_instruction_is_added_once_for_worktree_runs_only(self):
        task = Task.objects.create(title="T")
        prompt = enrich_task_prompt(task, "Auftrag", "none", in_worktree=True)
        self.assertEqual(prompt.count(questions.QUESTION_HEADER), 1)
        self.assertEqual(questions.add_question_instruction(prompt), prompt)
        self.assertNotIn(questions.QUESTION_HEADER, enrich_task_prompt(task, "Auftrag", "none", in_worktree=False))


@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=WORKTREE)
class AgentQuestionTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(
            title="Status aufräumen", project=self.project, status="IN_PROGRESS", release=self.release
        )
        self.headers = {"X-KIKokon-User": "morgan", "X-KIKokon-Role": "PRODUCT_OWNER", "Origin": "http://testserver"}

    def _asking_run(self, output=BLOCK):
        run = AgentExecutionRun.objects.create(task=self.task, status="PENDING", phase="LAEUFT", skill_used="none")
        _finish_worker_run(
            run.id,
            {"success": True, "output": output, "cli_outcome": "OK"},
            {"task_id": str(self.task.id), "cli": "worker-claude", "implementation": True, "write_run": True},
        )
        run.refresh_from_db()
        return run

    def _answer(self, question, answer="Behalten"):
        user, _ = User.objects.get_or_create(username="morgan")
        UserProfile.objects.get_or_create(user=user, defaults={"role": "PRODUCT_OWNER"})
        self.client.force_login(user)
        response = self.client.post(
            f"/api/v1/automation/questions/{question.id}/answer",
            data=json.dumps({"answer": answer}), content_type="application/json", headers=self.headers,
        )
        self.client.logout()
        return response

    def _inbox(self, **params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        data = self.client.get(f"/api/v1/collaboration/inbox?{query}").json()
        return [i for i in data["items"] if i.get("question_id")]

    def test_question_puts_the_run_on_waiting_for_answer(self, _wt, _cli, _bg):
        run = self._asking_run()
        self.assertEqual((run.status, run.phase, run.cli_outcome), ("WARNING", "WARTET_AUF_ANTWORT", "RUECKFRAGE"))
        self.assertTrue(run.summary.startswith("RÜCKFRAGE: Soll alt_status bleiben?"))
        self.assertEqual(run.steps[-1]["type"], "QUESTION")
        question = AgentQuestion.objects.get(task=self.task)
        self.assertEqual((question.status, question.cli, question.execution_run_id), ("OPEN", "worker-claude", run.id))
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "IN_PROGRESS")

    def test_run_without_question_is_unchanged(self, _wt, _cli, _bg):
        run = self._asking_run("Fertig. Ran 4 tests in 0.2s\n\nOK")
        self.assertEqual((run.status, run.phase), ("SUCCESS", ""))
        self.assertFalse(AgentQuestion.objects.exists())

    def test_inbox_shows_a_card_with_finding_and_options(self, _wt, _cli, _bg):
        self._asking_run()
        question = AgentQuestion.objects.get()
        self.assertEqual(Client().get("/api/v1/collaboration/inbox", headers=self.headers).status_code, 401)
        cards = self._inbox()
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual((card["kind"], card["triage_status"], card["source_status"]), ("AI_QUESTION", "NEW", "WAITING_FOR_ANSWER"))
        self.assertEqual(card["question_id"], str(question.id))
        self.assertEqual(card["answer_options"], ["Behalten", "Später entfernen"])
        self.assertIn("alt_status", card["detail"])
        self.assertFalse(card["can_answer"])
        user = User.objects.create_user(username="morgan")
        UserProfile.objects.create(user=user, role="PRODUCT_OWNER")
        browser = Client()
        browser.force_login(user)
        items = browser.get("/api/v1/collaboration/inbox").json()["items"]
        self.assertTrue(next(i for i in items if i.get("question_id"))["can_answer"])
        self.assertEqual(card["allowed_target_statuses"], [])  # erledigt erst mit der Antwort
        viewer = self.client.get(
            "/api/v1/collaboration/inbox", role="SECURITY"
        ).json()
        self.assertFalse(next(i for i in viewer["items"] if i.get("question_id"))["can_answer"])

    def test_answer_starts_one_followup_run_with_question_and_answer(self, _wt, cli_bg, _bg):
        asking = self._asking_run()
        question = AgentQuestion.objects.get()
        res = self._answer(question)
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual((data["question"]["status"], data["question"]["answered_by"]), ("ANSWERED", "morgan"))
        followup = AgentExecutionRun.objects.get(id=data["followup_run_id"])
        self.assertEqual((followup.status, followup.task_id), ("PENDING", self.task.id))
        args = cli_bg.call_args[0]
        self.assertEqual(args[3], "worker-claude")  # dasselbe Profil
        self.assertTrue(args[8])  # derselbe Worktree des Tasks
        for expected in ("Soll alt_status bleiben?", "Antwort von morgan: Behalten", "alt_status wird noch gelesen"):
            self.assertIn(expected, args[4])
        # TW-513: Die Antwort steht im Anweisungsteil; die als Kommentar gespeicherte Antwort geht nicht mit
        from apps.ai_assistant.task_comments import SECTION_MARKER

        self.assertTrue(Comment.objects.filter(task=self.task, content__contains="Behalten").exists())
        self.assertNotIn(SECTION_MARKER, args[4])
        self.assertEqual(args[4].count("Antwort von morgan: Behalten"), 1)
        self.assertFalse(followup.include_comments)
        asking.refresh_from_db()
        self.assertEqual(asking.phase, "")
        self.assertTrue(Comment.objects.filter(task=self.task, kind="ANWEISUNG", content__contains="Behalten").exists())
        # Doppelte Antwort: abgelehnt, kein zweiter Lauf
        self.assertEqual(self._answer(question, "Später entfernen").status_code, 409)
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task, status="PENDING").count(), 1)
        self.assertEqual(AgentQuestion.objects.get().answer, "Behalten")
        self.assertEqual(self._inbox(), [])
        done = self._inbox(include_completed="true")
        self.assertEqual((done[0]["triage_status"], done[0]["can_answer"]), ("DONE", False))
        self.assertIn("Antwort von morgan: Behalten", done[0]["detail"])

    def test_anonymous_role_header_cannot_answer_question(self, _wt, _cli, _bg):
        self._asking_run()
        question = AgentQuestion.objects.get()
        response = self.client.post(
            f"/api/v1/automation/questions/{question.id}/answer",
            data=json.dumps({"answer": "Behalten"}), content_type="application/json", headers=self.headers,
        )
        self.assertEqual(response.status_code, 403)
        question.refresh_from_db()
        self.assertEqual(question.status, "OPEN")
        self.assertFalse(Comment.objects.filter(task=self.task, kind="ANWEISUNG").exists())

    def test_empty_answer_is_rejected_and_the_question_stays_open(self, _wt, _cli, _bg):
        self._asking_run()
        question = AgentQuestion.objects.get()
        self.assertEqual(self._answer(question, "").status_code, 422)
        self.assertEqual(self._answer(question, "   ").status_code, 409)
        self.assertEqual(AgentQuestion.objects.get().status, "OPEN")

    def test_answer_is_stored_but_no_run_starts_when_the_task_moved_on(self, _wt, _cli, _bg):
        self._asking_run()
        Task.objects.filter(id=self.task.id).update(status="REFINEMENT")
        res = self._answer(AgentQuestion.objects.get())
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.json()["followup_run_id"])
        self.assertIn("kein neuer Lauf", res.json()["note"])
        self.assertEqual(AgentQuestion.objects.get().status, "ANSWERED")
        self.assertFalse(AgentExecutionRun.objects.filter(status="PENDING").exists())

    def test_a_new_question_replaces_an_older_open_one(self, _wt, _cli, _bg):
        self._asking_run()
        self._asking_run(BLOCK.replace("Soll alt_status bleiben?", "Und die Migration?"))
        self.assertEqual(
            sorted(AgentQuestion.objects.values_list("status", flat=True)), ["OPEN", "WITHDRAWN"]
        )
        self.assertEqual(len(self._inbox()), 1)
        listed = self.client.get(f"/api/v1/automation/questions?task_id={self.task.id}").json()
        self.assertEqual([q["question"] for q in listed], ["Und die Migration?"])

    def test_automation_run_halts_on_the_question_and_continues_with_the_followup(self, _wt, _cli, bg):
        pipeline = automation.start_run(self.task, actor="morgan")
        asking = self._asking_run()
        AutomationRun.objects.filter(id=pipeline.id).update(step="EVALUATE", execution_run=asking)
        self.assertEqual(automation.advance(pipeline.id), automation.STOP)
        pipeline.refresh_from_db()
        self.assertEqual((pipeline.state, pipeline.halt_code, pipeline.halt_actions), ("HALTED", "QUESTION", ["cancel"]))
        self.assertIn("Soll alt_status bleiben?", pipeline.halt_reason)
        shown = self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()["run"]
        self.assertEqual(shown["question"]["options"], ["Behalten", "Später entfernen"])

        bg.reset_mock()
        res = self._answer(AgentQuestion.objects.get())
        pipeline.refresh_from_db()
        self.assertEqual((pipeline.state, pipeline.step), ("ACTIVE", "EVALUATE"))
        self.assertEqual(str(pipeline.execution_run_id), res.json()["followup_run_id"])
        self.assertEqual(bg.call_count, 1)  # ein Treiber, kein zweiter Lauf
        self.assertEqual(automation.advance(pipeline.id), automation.WAIT)
        self.assertIsNone(self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()["run"]["question"])
