"""Phase 5.5: Wird ein „bewusst parallel“-Partner gemergt, startet beim anderen „Mit main abgleichen“."""
from unittest.mock import patch

from django.test import TestCase

from apps.ai_assistant.models import AgentExecutionRun
from apps.cicd.services_forgejo import mark_pr_merged
from apps.collaboration.models import Comment
from apps.projects.models import Project
from apps.projects.models_applications import Application, ProjectApplication
from apps.system_settings.models import SystemSettings
from apps.tasks import partner_sync
from apps.tasks.models import Task

STATUS = "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status"
WORKTREE = {"supported": True, "exists": True, "has_changes": True, "changed_files": ["a.py"], "base_branch": "main"}
NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}


@patch("apps.ai_assistant.router.run_in_background")
class PartnerSyncTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.first = Task.objects.create(
            title="Zuerst fertig", project=self.project, status="APPROVED", forgejo_pr_number=7
        )
        # Die Entscheidung „bewusst parallel“ hängt am Partner – sie gilt in beide Richtungen
        self.partner = Task.objects.create(
            title="Arbeitet parallel",
            project=self.project,
            status="IN_PROGRESS",
            overlap_decision={"history": [{"action": "PARALLEL", "task_ids": [str(self.first.id)]}]},
        )
        self.unrelated = Task.objects.create(title="Unbeteiligt", project=self.project, status="IN_PROGRESS")

    def _comments(self, task=None):
        return list(Comment.objects.filter(task=task or self.partner).values_list("content", flat=True))

    def _runs(self, task=None):
        return AgentExecutionRun.objects.filter(task=task or self.partner)

    # --- Wer ist Partner ---------------------------------------------------------

    def test_partners_are_found_in_both_directions(self, _bg):
        self.assertEqual(partner_sync.partners_of(self.first), [self.partner])
        self.assertEqual(partner_sync.partners_of(self.partner), [self.first])
        self.assertEqual(partner_sync.partners_of(self.unrelated), [])

    def test_projectless_task_and_legacy_task_with_same_application_are_partners(self, _bg):
        application = Application.objects.create(name="Main")
        ProjectApplication.objects.create(project=self.project, application=application, is_primary=True)
        self.first.project = None
        self.first.application = application
        self.first.save()

        self.assertEqual(partner_sync.partners_of(self.first), [self.partner])
        self.assertEqual(partner_sync.partners_of(self.partner), [self.first])

    def test_parallel_decision_for_different_application_is_excluded(self, _bg):
        self.first.application = Application.objects.create(name="Main")
        self.first.save()
        self.partner.application = Application.objects.create(name="Other")
        self.partner.save()

        self.assertEqual(partner_sync.partners_of(self.first), [])
        self.assertEqual(partner_sync.partners_of(self.partner), [])

    def test_finished_or_merged_tasks_are_no_partners(self, _bg):
        Task.objects.filter(id=self.partner.id).update(status="CLOSED")
        self.assertEqual(partner_sync.partners_of(self.first), [])
        Task.objects.filter(id=self.partner.id).update(status="REVIEW", forgejo_pr_merged=True)
        self.assertEqual(partner_sync.partners_of(self.first), [])

    # --- Auslöser: Merge ---------------------------------------------------------

    def test_merge_triggers_the_sync_once(self, _bg):
        with patch.object(partner_sync, "_spawn") as spawn:
            self.assertTrue(mark_pr_merged(self.first, "http://forgejo/pr/7"))
            spawn.assert_called_once_with(partner_sync._sync_partners, self.first.id)
            self.assertFalse(mark_pr_merged(self.first, "http://forgejo/pr/7"))  # Webhook und Knopf melden denselben Merge
            self.assertEqual(spawn.call_count, 1)

    def test_merge_triggers_sync_across_projects_with_same_application(self, _bg):
        application = Application.objects.create(name="Main", repo_path="/home/runner/tw")
        other_project = Project.objects.create(name="Q")
        ProjectApplication.objects.create(project=other_project, application=application, is_primary=True)
        self.first.application = application
        self.first.save()
        self.partner.project = other_project
        self.partner.save()

        with patch.object(partner_sync, "_spawn") as spawn:
            self.assertTrue(mark_pr_merged(self.first))
            spawn.assert_called_once_with(partner_sync._sync_partners, self.first.id)
        with patch(STATUS, return_value=WORKTREE), patch.object(partner_sync, "close_old_connections"):
            partner_sync._sync_partners(self.first.id)
        self.assertTrue(self._runs().filter(status="PENDING").exists())
        self.assertFalse(self._runs(self.unrelated).exists())

    def test_merge_without_partner_or_with_setting_off_triggers_nothing(self, _bg):
        with patch.object(partner_sync, "_spawn") as spawn:
            Task.objects.filter(id=self.unrelated.id).update(forgejo_pr_number=8)
            self.unrelated.refresh_from_db()
            mark_pr_merged(self.unrelated, "")
            SystemSettings.objects.update_or_create(pk=1, defaults={"overlap_partner_sync_enabled": False})
            mark_pr_merged(self.first, "")
            spawn.assert_not_called()

    def test_failing_trigger_does_not_undo_the_merge(self, _bg):
        with patch.object(partner_sync, "_spawn", side_effect=RuntimeError("kaputt")):
            self.assertTrue(mark_pr_merged(self.first, ""))
        self.first.refresh_from_db()
        self.assertTrue(self.first.forgejo_pr_merged)

    # --- Abgleich beim Partner ---------------------------------------------------

    def test_sync_run_is_queued_for_the_partner(self, bg):
        with patch(STATUS, return_value=WORKTREE), patch.object(partner_sync, "close_old_connections"):
            partner_sync._sync_partners(self.first.id)
        run = self._runs().get()
        self.assertEqual(run.status, "PENDING")
        self.assertIn("Mit main abgleichen", run.title)
        self.assertIn("nach Merge von", run.title)
        self.assertEqual(run.triggered_by, "KIKokon Guard")
        self.assertTrue(bg.called)
        self.partner.refresh_from_db()
        self.assertEqual(self.partner.status, "IN_PROGRESS")  # der Status bleibt, gepusht wird nichts
        comment = self._comments()[0]
        self.assertIn("von selbst gestartet", comment)
        self.assertIn("Freigeben", comment)
        self.assertFalse(self._runs(self.unrelated).exists())

    def test_partner_without_worktree_needs_no_sync(self, _bg):
        with patch(STATUS, return_value=NO_WORKTREE):
            self.assertFalse(partner_sync.sync_partner(self.partner, self.first))
        self.assertFalse(self._runs().exists())
        self.assertEqual(self._comments(), [])

    def test_running_ai_run_blocks_the_sync_and_says_so(self, _bg):
        AgentExecutionRun.objects.create(
            title="Umsetzung", status="PENDING", model_name="worker-claude-cli", skill_used="none", summary="",
            task=self.partner,
        )
        with patch(STATUS, return_value=WORKTREE):
            self.assertFalse(partner_sync.sync_partner(self.partner, self.first))
        self.assertEqual(self._runs().count(), 1)
        self.assertIn("läuft gerade ein KI-Lauf", self._comments()[0])
        self.assertIn("von Hand", self._comments()[0])

    def test_unreachable_worker_is_reported(self, _bg):
        with patch(STATUS, side_effect=RuntimeError("Worker schläft")):
            self.assertFalse(partner_sync.sync_partner(self.partner, self.first))
        self.assertFalse(self._runs().exists())
        self.assertIn("nicht erreichbar", self._comments()[0])

    def test_paused_partner_is_not_synced(self, _bg):
        Task.objects.filter(id=self.partner.id).update(is_paused=True)
        self.partner.refresh_from_db()
        with patch(STATUS, return_value=WORKTREE):
            self.assertFalse(partner_sync.sync_partner(self.partner, self.first))
        self.assertFalse(self._runs().exists())
        self.assertIn("pausiert", self._comments()[0])

    def test_last_used_cli_is_kept(self, _bg):
        AgentExecutionRun.objects.create(
            title="Umsetzung", status="SUCCESS", model_name="worker-claude-cli", skill_used="none", summary="",
            task=self.partner,
        )
        with patch(STATUS, return_value=WORKTREE):
            self.assertTrue(partner_sync.sync_partner(self.partner, self.first))
        self.assertEqual(self._runs().filter(status="PENDING").get().model_name, "worker-claude-cli")
