"""Ergebnisse erledigter Vorgänger-Tasks im Prompt der KI-Umsetzung."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.ai_assistant.blocker_context import SECTION_MARKER, add_blocker_results, build_blocker_section
from apps.ai_assistant.models import AgentExecutionRun
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink


class BlockerContextTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.task = Task.objects.create(title="Auswertung bauen", project=self.project, status="IN_PROGRESS")

    def _blocker(self, title, status="CLOSED", summary="", comment="", link_type="BLOCKS", age_minutes=0):
        blocker = Task.objects.create(title=title, project=self.project, status=status)
        TaskLink.objects.create(source_task=blocker, target_task=self.task, link_type=link_type)
        if summary:
            AgentExecutionRun.objects.create(task=blocker, title="Worker-CLI", status="SUCCESS", summary=summary)
        if comment:
            Comment.objects.create(task=blocker, author_name="Morgan", content=comment)
        if age_minutes:
            Task.objects.filter(id=blocker.id).update(updated_at=timezone.now() - timedelta(minutes=age_minutes))
        return blocker

    def test_done_blocker_contributes_comments_and_last_run(self):
        blocker = self._blocker(
            "Datenmodell anlegen", summary="Tabelle report_row mit Feld stage_role angelegt.",
            comment="Bitte stage_role als Pflichtfeld.",
        )
        section = build_blocker_section(self.task)
        self.assertIn(SECTION_MARKER, section)
        self.assertIn("kein Auftrag", section)
        self.assertIn(blocker.task_key, section)
        self.assertIn("Datenmodell anlegen", section)
        self.assertIn("Kommentar von Morgan: Bitte stage_role als Pflichtfeld.", section)
        self.assertIn("Ergebnis des letzten KI-Laufs: Tabelle report_row", section)

    def test_foreign_project_blocker_does_not_contribute_results(self):
        blocker = self._blocker("Fremd", summary="Geheimes Ergebnis", comment="Geheimer Kommentar")
        blocker.project = Project.objects.create(name="Fremdprojekt")
        blocker.save(update_fields=["project"])
        self.assertEqual(add_blocker_results("Prompt", self.task), "Prompt")

    def test_projectless_tasks_do_not_share_blocker_results(self):
        blocker = self._blocker("Ohne Projekt", summary="Ergebnis")
        Task.objects.filter(pk__in=[blocker.pk, self.task.pk]).update(project=None)
        self.task.refresh_from_db()
        self.assertEqual(add_blocker_results("Prompt", self.task), "Prompt")

    def test_open_blockers_and_other_links_are_left_out(self):
        self._blocker("Noch offen", status="IN_PROGRESS", summary="halb fertig")
        self._blocker("Nur verwandt", summary="anderes Thema", link_type="RELATES_TO")
        self._blocker("Verworfen", status="WONT_DO", summary="nicht gebaut")
        self.assertEqual(build_blocker_section(self.task), "")

    def test_task_that_blocks_others_gets_nothing_from_them(self):
        later = Task.objects.create(title="Nachfolger", project=self.project, status="CLOSED")
        TaskLink.objects.create(source_task=self.task, target_task=later, link_type="BLOCKS")
        AgentExecutionRun.objects.create(task=later, title="x", status="SUCCESS", summary="Ergebnis des Nachfolgers")
        self.assertEqual(build_blocker_section(self.task), "")

    def test_blocker_without_comments_or_run_is_skipped(self):
        self._blocker("Von Hand erledigt")
        self.assertEqual(build_blocker_section(self.task), "")

    def test_system_and_ai_comments_and_failed_runs_do_not_count(self):
        blocker = self._blocker("Datenmodell")
        Comment.objects.create(task=blocker, author_name="ThreadWeaver Guard", content="Skill umgestellt")
        Comment.objects.create(task=blocker, author_name="Claude", content="KI-Antwort", is_ai_agent=True)
        AgentExecutionRun.objects.create(task=blocker, title="x", status="FAILED", summary="Zeitlimit")
        AgentExecutionRun.objects.create(
            task=blocker, title="Berührungsfläche ermitteln (Claude): Datenmodell", status="SUCCESS", summary='{"files": []}'
        )
        self.assertEqual(build_blocker_section(self.task), "")

    def test_newest_successful_run_wins(self):
        blocker = self._blocker("Datenmodell", summary="Erster Stand")
        newer = AgentExecutionRun.objects.create(task=blocker, title="x", status="WARNING", summary="Zweiter Stand")
        AgentExecutionRun.objects.filter(id=newer.id).update(created_at=timezone.now() + timedelta(minutes=1))
        section = build_blocker_section(self.task)
        self.assertIn("Zweiter Stand", section)
        self.assertNotIn("Erster Stand", section)

    def test_limits_come_from_settings(self):
        for index in range(4):
            self._blocker(f"Vorgänger {index}", summary="Ergebnis " + "x" * 3000, age_minutes=10 * (4 - index))
        settings = SystemSettings.get_solo()
        settings.ai_prompt_blocker_results_max = 2
        settings.ai_prompt_blocker_result_chars = 400
        settings.save()
        section = build_blocker_section(self.task)
        # Die zwei zuletzt erledigten, der neueste zuletzt
        self.assertNotIn("Vorgänger 0", section)
        self.assertNotIn("Vorgänger 1", section)
        self.assertLess(section.index("Vorgänger 2"), section.index("Vorgänger 3"))
        self.assertLess(len(section), 1400)
        self.assertIn("…", section)

    def test_zero_switches_it_off(self):
        self._blocker("Datenmodell", summary="Ergebnis")
        settings = SystemSettings.get_solo()
        settings.ai_prompt_blocker_results_max = 0
        settings.save()
        self.assertEqual(build_blocker_section(self.task), "")
        self.assertEqual(add_blocker_results("Prompt", self.task), "Prompt")

    def test_section_is_added_once(self):
        self._blocker("Datenmodell", summary="Ergebnis")
        once = add_blocker_results("Prompt", self.task)
        self.assertEqual(add_blocker_results(once, self.task), once)
        self.assertEqual(once.count(SECTION_MARKER), 1)

    def test_run_prompt_contains_the_blocker_results(self):
        release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        Task.objects.filter(id=self.task.id).update(release=release)
        self._blocker("Datenmodell anlegen", summary="Tabelle report_row angelegt.")
        body = {
            "cli": "claude", "prompt": "Bitte umsetzen", "async_mode": True, "task_id": str(self.task.id),
            "use_repo_context": True, "use_isolated_worktree": True, "agent_skill": "test-driven-development",
        }
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            resp = self.client.post("/api/v1/ai/worker/execute", data=body, content_type="application/json")
        self.assertEqual(resp.status_code, 200, resp.content)
        prompt = bg.call_args.args[4]
        self.assertIn(SECTION_MARKER, prompt)
        self.assertIn("Tabelle report_row angelegt.", prompt)
