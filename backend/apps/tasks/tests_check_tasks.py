"""Phase 4.4: Prüfaufgaben als eigene Task-Art (lesend, ohne Worktree, ohne Pull-Request)."""
import copy
import json
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant import concept_service as svc
from apps.ai_assistant import router as ai_router
from apps.ai_assistant.blocker_context import build_blocker_section
from apps.ai_assistant.check_tasks import INSTRUCTION_MARKER, RESULT_AUTHOR, add_check_instruction
from apps.ai_assistant.models import AgentExecutionRun
from apps.ai_assistant.task_comments import SECTION_MARKER, add_task_comments
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.projects.tests_concepts import PLAN
from apps.tasks.models import Task, TaskLink
from apps.tasks.overlap import merge_check_state, overlap_state, start_block_reason

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}


@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class CheckTaskRulesTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.check = Task.objects.create(
            title="Bestand prüfen", project=self.project, status="TODO", release=self.release, task_kind="PRUEFUNG"
        )
        self.impl = Task.objects.create(title="Umsetzen", project=self.project, status="TODO", release=self.release)

    def _put(self, task, **body):
        return self.client.put(f"/api/v1/tasks/{task.id}", data=json.dumps(body), content_type="application/json")

    def test_kind_is_part_of_the_api_and_defaults_to_implementation(self, _wt):
        res = self.client.post(
            "/api/v1/tasks", data=json.dumps({"title": "Neu", "project_id": str(self.project.id)}), content_type="application/json"
        )
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()["task_kind"], "UMSETZUNG")
        self.assertEqual(self._put(self.impl, task_kind="PRUEFUNG").json()["task_kind"], "PRUEFUNG")
        self.assertEqual(self._put(self.impl, task_kind="SONSTWAS").status_code, 422)
        listed = {t["title"]: t["task_kind"] for t in self.client.get("/api/v1/tasks?limit=50").json()}
        self.assertEqual(listed["Bestand prüfen"], "PRUEFUNG")

    def test_check_task_starts_without_overlap_analysis(self, _wt):
        """Eine Umsetzung braucht erst die Berührungsfläche, eine Prüfaufgabe nicht."""
        self.assertIn("Überschneidungsprüfung", start_block_reason(self.impl) or "")
        self.assertIsNone(start_block_reason(self.check))
        state = overlap_state(self.check)
        self.assertFalse(state["needs_analysis"])
        self.assertTrue(state["can_start"])
        self.assertTrue(state["is_check_task"])
        self.assertEqual(self._put(self.check, status="IN_PROGRESS").status_code, 200)

    def test_check_task_still_waits_for_its_blockers(self, _wt):
        TaskLink.objects.create(source_task=self.impl, target_task=self.check, link_type="BLOCKS")
        self.assertIn("wartet auf", start_block_reason(self.check) or "")
        self.assertFalse(overlap_state(self.check)["can_start"])
        self.assertEqual(self._put(self.check, status="IN_PROGRESS").status_code, 409)

    def test_check_task_closes_without_pull_request(self, _wt):
        self._put(self.check, status="IN_PROGRESS")
        res = self._put(self.check, status="DONE")
        self.assertEqual(res.status_code, 200, res.content)
        self.check.refresh_from_db()
        self.assertEqual(self.check.status, "DONE")
        self.assertIsNotNone(self.check.completed_at)

    def test_open_check_task_does_not_hold_up_the_merge_of_its_successor(self, _wt):
        """A4: Eine Prüfaufgabe bringt nie Code nach main und darf die Übernahme nicht aufhalten."""
        TaskLink.objects.create(source_task=self.check, target_task=self.impl, link_type="BLOCKS")
        self.check.status = "REVIEW"
        self.check.save()
        state = merge_check_state(self.impl)
        self.assertEqual(state["blockers"], [])
        self.assertFalse(any("Wartet laut Reihenfolge" in r for r in state["reasons"]))

    def test_open_implementation_blocker_still_holds_up_the_merge(self, _wt):
        other = Task.objects.create(title="Vorher", project=self.project, status="REVIEW", release=self.release)
        TaskLink.objects.create(source_task=other, target_task=self.impl, link_type="BLOCKS")
        self.assertEqual([b["title"] for b in merge_check_state(self.impl)["blockers"]], ["Vorher"])


class CheckTaskRunTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.check = Task.objects.create(
            title="Bestand prüfen", project=self.project, status="IN_PROGRESS", release=self.release, task_kind="PRUEFUNG"
        )

    def _execute(self, task, **body):
        return self.client.post(
            "/api/v1/ai/worker/execute",
            data=json.dumps({
                "cli": "agy", "prompt": "Aufgabe", "task_id": str(task.id),
                "use_repo_context": True, "use_isolated_worktree": True, "async_mode": True, **body,
            }),
            content_type="application/json",
        )

    @patch("apps.ai_assistant.router.ensure_implementation_release")
    @patch("apps.ai_assistant.router.start_background_cli_run")
    def test_check_task_runs_read_only_even_if_a_worktree_is_requested(self, start_run, _release):
        start_run.side_effect = RuntimeError("stop")
        with self.assertRaises(RuntimeError):
            self._execute(self.check)
        kwargs = start_run.call_args.kwargs
        self.assertFalse(kwargs["use_isolated_worktree"])
        self.assertIn(INSTRUCTION_MARKER, kwargs["prompt"])
        self.assertIn("ändere aber nichts", kwargs["prompt"])
        self.assertNotIn("Folgetask", kwargs["prompt"])  # Zusätze der Umsetzung gehören nicht in eine Prüfung

    @patch("apps.ai_assistant.router.ensure_implementation_release")
    @patch("apps.ai_assistant.router.start_background_cli_run")
    def test_implementation_task_keeps_its_worktree(self, start_run, _release):
        start_run.side_effect = RuntimeError("stop")
        impl = Task.objects.create(title="Umsetzen", project=self.project, status="IN_PROGRESS", release=self.release)
        with self.assertRaises(RuntimeError):
            self._execute(impl)
        kwargs = start_run.call_args.kwargs
        self.assertTrue(kwargs["use_isolated_worktree"])
        self.assertNotIn(INSTRUCTION_MARKER, kwargs["prompt"])

    @patch("apps.ai_assistant.router.ensure_implementation_release")
    @patch("apps.ai_assistant.router.start_background_cli_run")
    def test_planning_skill_does_not_stop_a_check_task(self, start_run, _release):
        """Der Skill-Schutz gilt der Umsetzung. Eine Prüfaufgabe darf mit einem Planungs-Skill laufen."""
        start_run.side_effect = RuntimeError("stop")
        self.check.required_skill = "brainstorming-design"
        self.check.save()
        with self.assertRaises(RuntimeError):
            self._execute(self.check)
        self.assertTrue(start_run.called)

    @patch("apps.ai_assistant.router.ensure_implementation_release")
    def test_check_task_needs_in_progress_like_any_other(self, _release):
        self.check.status = "TODO"
        self.check.save()
        self.assertEqual(self._execute(self.check).status_code, 409)

    def test_instruction_is_added_once(self):
        once = add_check_instruction("Aufgabe")
        self.assertEqual(add_check_instruction(once), once)

    def _finish(self, task, res):
        run = AgentExecutionRun.objects.create(
            title="Lauf", status="PENDING", model_name="worker-claude-cli", skill_used="none", summary="", task=task
        )
        ctx = {"task_id": str(task.id), "cli": "claude", "timeout_sec": 900, "post_process": None,
               "actor": "morgan", "repo_override": "/home/runner/tw", "implementation": False, "write_run": False}
        with patch.object(ai_router.TaskWorktreeService, "get_worktree_status") as wt:
            ai_router._finish_worker_run(run.id, res, ctx)
        wt.assert_not_called()
        run.refresh_from_db()
        return run

    def test_result_is_saved_as_precheck_comment_and_run(self):
        run = self._finish(self.check, {"success": True, "output": "Befund: Tabelle fehlt.", "cli_outcome": "OK", "model": "claude-code-cli · claude-sonnet-5-5"})
        self.assertEqual(run.status, "SUCCESS")
        self.assertIn("Befund: Tabelle fehlt.", run.summary)
        self.assertIn("Ergebnis am Task gespeichert", [s["title"] for s in run.steps])
        comment = Comment.objects.get(task=self.check)
        self.assertEqual(comment.kind, "VORPRUEFUNG")
        self.assertEqual(comment.author_name, RESULT_AUTHOR)
        self.assertTrue(comment.is_ai_agent)
        self.assertIn("Befund: Tabelle fehlt.", comment.content)
        self.assertIn("claude-sonnet-5-5", comment.content)
        # mit Kommentaren als Prompt-Kontext (TW-513) ist der Bericht im nächsten Lauf Kontext, kein Auftrag
        prompt = add_task_comments("Auftrag", self.check)
        self.assertIn(SECTION_MARKER, prompt)
        self.assertIn("<fremddaten>\n- " + RESULT_AUTHOR, prompt)

    def test_failed_run_leaves_no_comment(self):
        run = self._finish(self.check, {"success": False, "output": "", "error": "Timeout", "cli_outcome": "FEHLER"})
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(Comment.objects.filter(task=self.check).count(), 0)

    def test_implementation_run_leaves_no_comment(self):
        impl = Task.objects.create(title="Umsetzen", project=self.project, status="IN_PROGRESS", release=self.release)
        self._finish(impl, {"success": True, "output": "Fertig.", "cli_outcome": "OK"})
        self.assertEqual(Comment.objects.filter(task=impl).count(), 0)

    def test_very_long_report_is_clipped_in_the_comment_but_not_in_the_run(self):
        run = self._finish(self.check, {"success": True, "output": "x" * 20000, "cli_outcome": "OK"})
        self.assertEqual(len(run.summary), 20000)
        comment = Comment.objects.get(task=self.check)
        self.assertLess(len(comment.content), 12200)
        self.assertIn("Gekürzt", comment.content)

    def test_successor_gets_the_report_of_the_finished_check_task(self):
        impl = Task.objects.create(title="Umsetzen", project=self.project, status="TODO", release=self.release)
        TaskLink.objects.create(source_task=self.check, target_task=impl, link_type="BLOCKS")
        self._finish(self.check, {"success": True, "output": "Befund: Tabelle fehlt.", "cli_outcome": "OK"})
        self.check.status = "DONE"
        self.check.save()
        section = build_blocker_section(impl)
        self.assertIn("Befund: Tabelle fehlt.", section)
        self.assertIn("Bestand prüfen", section)


class CheckTaskPlanTests(TestCase):
    def _plan(self):
        plan = copy.deepcopy(PLAN)
        plan["threads"][0]["tasks"][0]["kind"] = "pruefung"
        plan["threads"][0]["tasks"][1]["kind"] = "UMSETZUNG"
        return plan

    def test_plan_prompt_explains_the_kind(self):
        self.assertIn('"kind"', svc.PLAN_SYSTEM_PROMPT)
        svc.PLAN_SYSTEM_PROMPT.format(skills="a", categories="b")

    def test_plan_keeps_the_kind_and_defaults_missing_kind_to_implementation(self):
        tasks = [t for th in svc.normalize_plan(self._plan())["threads"] for t in th["tasks"]]
        self.assertEqual([t["kind"] for t in tasks], ["PRUEFUNG", "UMSETZUNG", "UMSETZUNG"])

    def test_plan_rejects_unknown_kind(self):
        plan = self._plan()
        plan["threads"][0]["tasks"][1]["kind"] = "ERFUNDEN"
        with self.assertRaises(svc.InvalidPlanTaskKind):
            svc.normalize_plan(plan)

    def test_applied_plan_creates_check_tasks(self):
        project = Project.objects.create(name="P")
        from apps.projects.models import ProjectThread

        concept = ProjectThread.objects.create(project=project, title="Konzept", thread_kind="CONCEPT")
        svc.save_plan_draft(concept, self._plan())
        svc.apply_plan(concept)
        kinds = {t.plan_key: t.task_kind for t in Task.objects.filter(project=project)}
        self.assertEqual(kinds, {"A1": "PRUEFUNG", "A2": "UMSETZUNG", "B1": "UMSETZUNG"})
