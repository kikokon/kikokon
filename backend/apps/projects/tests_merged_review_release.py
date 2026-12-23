"""TW-498: Im Status REVIEW gemergte Tasks gelten für Testdeploy-DONE, Prod-Gate und Close als freigegeben."""
from django.test import TestCase
from django.utils import timezone

from apps.projects.models import Project, ProjectRelease
from apps.projects.services_release_deploy import (
    _prod_block_message,
    close_release_tasks,
    mark_release_tasks_done,
)
from apps.tasks.models import Task


class MergedReviewReleaseTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="KIKokon", git_url="http://forgejo.test/team/kk.git")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="R", status="READY")

    def _task(self, title, **kwargs):
        defaults = {"status": "REVIEW", "forgejo_pr_number": 1, "forgejo_pr_merged": True}
        defaults.update(kwargs)
        return Task.objects.create(project=self.project, release=self.release, title=title, **defaults)

    def test_test_deploy_marks_auto_merged_review_task_done(self):
        merged = self._task("Auto gemergt")
        open_pr = self._task("Offener PR", forgejo_pr_merged=False)
        dummy = self._task("Dummy", ui_phase=Task.UiPhase.DUMMY)

        count = mark_release_tasks_done(self.release, timezone.now(), is_prod=False)

        self.assertEqual(count, 1)
        merged.refresh_from_db()
        open_pr.refresh_from_db()
        dummy.refresh_from_db()
        self.assertEqual(merged.status, "DONE")
        self.assertIsNotNone(merged.completed_at)
        self.assertEqual(open_pr.status, "REVIEW")
        self.assertEqual(dummy.status, "REVIEW")

    def test_prod_gate_passes_merged_review_but_blocks_open_pr(self):
        self._task("Auto gemergt")
        self.assertIsNone(_prod_block_message(self.release))

        open_pr = self._task("Offener PR", forgejo_pr_merged=False)
        message = _prod_block_message(self.release) or ""
        self.assertIn("Prod-Release-Gate blockiert", message)
        self.assertIn(f"TW-{open_pr.task_number} [REVIEW]", message)

    def test_prod_gate_blocks_review_without_pr(self):
        self._task("Ohne PR", forgejo_pr_number=None, forgejo_pr_merged=False)
        self.assertIn("Prod-Release-Gate blockiert", _prod_block_message(self.release) or "")

    def test_prod_gate_blocks_merged_review_in_dummy_phase(self):
        self._task("Dummy", ui_phase=Task.UiPhase.DUMMY)
        self.assertIn("Prod-Release-Gate blockiert", _prod_block_message(self.release) or "")

    def test_close_after_prod_closes_merged_review_and_skips_dummy(self):
        merged = self._task("Auto gemergt")
        dummy = self._task("Dummy", ui_phase=Task.UiPhase.DUMMY)
        unmerged = self._task("Kein Merge", forgejo_pr_number=None, forgejo_pr_merged=False)

        closed_count, skipped = close_release_tasks(self.release, timezone.now())

        self.assertEqual(closed_count, 1)
        merged.refresh_from_db()
        dummy.refresh_from_db()
        unmerged.refresh_from_db()
        self.assertEqual(merged.status, "CLOSED")
        self.assertIsNotNone(merged.completed_at)
        self.assertEqual(dummy.status, "REVIEW")
        self.assertEqual(unmerged.status, "REVIEW")
        reasons = dict(skipped)
        self.assertEqual(reasons[dummy.task_key], "Dummy-Phase")
        self.assertEqual(reasons[unmerged.task_key], "Status REVIEW")
