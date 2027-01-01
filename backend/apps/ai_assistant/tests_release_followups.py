"""TW-348: Während eines Release-Automatiklaufs entstehende Folgetasks werden in den Lauf aufgenommen."""
from unittest.mock import patch

from django.test import TestCase

from apps.ai_assistant import automation, release_automation
from apps.ai_assistant.followups import FOLLOWUP_TAG, create_followups
from apps.ai_assistant.models import AutomationRun, ReleaseAutomationRun
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import Application
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}
SPECIFIED = {
    "title": "Löschpfad absichern",
    "description": "Beim Löschen eines Releases gehen Zuordnungen verloren (services_release.py).",
    "priority": "HIGH",
}


@patch("apps.tasks.overlap.resolve_current_main_commit", return_value="a" * 40)
@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class ReleaseFollowupTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="3.0")
        self.first = self._task("Erster", 1)
        self.second = self._task("Zweiter", 2)
        self.gate = patch.object(release_automation, "_gate_step", return_value=None)
        self.gate.start()
        self.addCleanup(self.gate.stop)

    def _task(self, title, position, **extra):
        values = {"status": "TODO", "release": self.release, "release_position": position, **extra}
        return Task.objects.create(title=title, project=self.project, **values)

    def _start(self, **kwargs):
        return release_automation.start_run(self.release, actor="morgan", **kwargs)

    def _advance(self, run):
        outcome = release_automation.advance(run.id)
        run.refresh_from_db()
        return outcome, run

    def _finish_task(self, task):
        Task.objects.filter(id=task.id).update(status="REVIEW", forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=task).update(state="DONE")

    def _followup(self, item=None, source=None):
        with self.captureOnCommitCallbacks(execute=True):
            created = create_followups(source or self.first, [item or SPECIFIED])
        self.assertEqual(len(created), 1)
        return Task.objects.get(id=created[0].id)

    def test_specified_followup_joins_the_run_at_the_end_and_is_processed(self, _wt, _cli, _bg, _sha):
        run = self._start()
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.first.id)
        fu = self._followup()
        # Aktuelles Release, am Ende der gespeicherten Reihenfolge, vorbereitet für die reguläre Umsetzung
        self.assertEqual(fu.release_id, self.release.id)
        self.assertEqual(fu.release_position, 3)
        self.assertEqual(fu.status, "TODO")
        self.assertEqual(fu.refined_at_commit, "a" * 40)
        self.assertIn(FOLLOWUP_TAG, fu.tags)
        self.assertTrue(TaskLink.objects.filter(source_task=self.first, target_task=fu, link_type="RELATES_TO").exists())
        comment = Comment.objects.get(task=self.first, is_ai_agent=True)
        self.assertIn("Release-Automatiklauf", comment.content)

        self._finish_task(self.first)
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)
        self.assertTrue(any(h["kind"] == "FOLLOWUP" and fu.task_key in h["note"] for h in run.history))
        self.assertEqual(run.progress["total"], 3)
        self._finish_task(self.second)
        _, run = self._advance(run)
        # Vor dem Abschluss des Laufs ist der Folgetask dran und wird mit abgearbeitet
        self.assertEqual((run.state, run.current_task_id), ("ACTIVE", fu.id))
        self.assertTrue(AutomationRun.objects.filter(task=fu).exists())
        self._finish_task(fu)
        _, run = self._advance(run)
        self.assertEqual(run.state, "DONE")

    def test_followup_needing_refinement_halts_for_the_po_when_reached(self, _wt, _cli, _bg, _sha):
        run = self._start()
        self._advance(run)
        fu = self._followup({"title": "Unklarer Randfall", "description": "", "priority": "MEDIUM"})
        self.assertEqual((fu.status, fu.release_id), ("REFINEMENT", self.release.id))
        self._finish_task(self.first)
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)
        self._finish_task(self.second)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "REFINEMENT"))
        self.assertIn(fu.task_key, run.halt_reason)
        self.assertIn("Schärfung", run.halt_reason)
        self.assertIn("skip_task", run.halt_actions)
        self.assertFalse(AutomationRun.objects.filter(task=fu).exists())
        # PO schärft den Task: „Fortsetzen“ setzt die reguläre Umsetzung fort
        Task.objects.filter(id=fu.id).update(status="TODO", description="Jetzt geschärft.")
        release_automation.apply_action(run, "resume", actor="morgan")
        _, run = self._advance(run)
        self.assertEqual((run.state, run.current_task_id), ("ACTIVE", fu.id))
        self.assertTrue(AutomationRun.objects.filter(task=fu).exists())

    def test_followup_for_a_foreign_application_halts_for_a_po_decision(self, _wt, _cli, _bg, _sha):
        inventory = Application.objects.create(name="infra-inventar", repo_path="/home/runner/repos/infra-inventar")
        run = self._start()
        self._advance(run)
        fu = self._followup({**SPECIFIED, "application": "infra-inventar"})
        self.assertEqual(fu.application_id, inventory.id)
        self.assertIsNone(fu.release_id)
        self._finish_task(self.first)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "FOLLOWUP_DECISION"))
        self.assertIn(fu.task_key, run.halt_reason)
        self.assertIn("infra-inventar", run.halt_reason)
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())
        release_automation.apply_action(run, "resume", actor="morgan")
        _, run = self._advance(run)
        # Entscheidung getroffen: kein zweiter Halt für denselben Folgetask
        self.assertEqual((run.state, run.current_task_id), ("ACTIVE", self.second.id))
        self._finish_task(self.second)
        _, run = self._advance(run)
        self.assertEqual(run.state, "DONE")
        self.assertFalse(AutomationRun.objects.filter(task=fu).exists())

    def test_run_limit_is_kept_for_new_followups(self, _wt, _cli, _bg, _sha):
        run = self._start(target_task=self.first)
        self._advance(run)
        fu = self._followup()
        self._finish_task(self.first)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TARGET_REACHED"))
        self.assertFalse(AutomationRun.objects.filter(task=fu).exists())

    def test_pause_is_kept_for_new_followups(self, _wt, _cli, _bg, _sha):
        Task.objects.filter(id=self.second.id).update(status="DONE")
        run = self._start()
        self._advance(run)
        release_automation.request_pause(run, actor="morgan")
        fu = self._followup()
        self._finish_task(self.first)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "PAUSE_REQUESTED"))
        self.assertFalse(AutomationRun.objects.filter(task=fu).exists())

    def test_duplicate_and_quantity_limits_stay_in_place(self, _wt, _cli, _bg, _sha):
        cfg = SystemSettings.get_solo()
        cfg.followup_tasks_max_per_run = 1
        cfg.save(update_fields=["followup_tasks_max_per_run"])
        run = self._start()
        self._advance(run)
        created = create_followups(self.first, [
            {**SPECIFIED, "title": "Zweiter"},  # Titel gibt es im Projekt schon
            SPECIFIED,
        ])
        self.assertEqual(created, [])
        created = create_followups(self.first, [SPECIFIED, {**SPECIFIED, "title": "Noch einer"}])
        self.assertEqual([t.title for t in created], [SPECIFIED["title"]])
        self.assertEqual(ReleaseAutomationRun.objects.get(id=run.id).state, "ACTIVE")

    def test_followups_outside_a_run_stay_unstarted_todos(self, _wt, _cli, _bg, _sha):
        fu = self._followup({"title": "Ohne Lauf", "description": "", "priority": "MEDIUM"})
        self.assertEqual((fu.status, fu.release_id, fu.refined_at_commit), ("TODO", self.release.id, ""))
        self.assertIn("nicht gestartet", Comment.objects.get(task=self.first, is_ai_agent=True).content)

    def test_status_marks_followups_of_the_run_in_the_order(self, _wt, _cli, _bg, _sha):
        """TW-349: Die Reihenfolge im Releaseplan kennzeichnet neu entstandene Folgetasks."""
        run = self._start()
        self._advance(run)
        fu = self._followup()
        self._finish_task(self.first)
        self._advance(run)
        rows = {row["task_id"]: row for row in release_automation.status(self.release)["tasks"]}
        self.assertTrue(rows[str(fu.id)]["followup"])
        self.assertFalse(rows[str(self.first.id)]["followup"])
        self.assertFalse(rows[str(self.second.id)]["followup"])
