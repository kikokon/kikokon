"""TW-342: Persistentes Modell für den Release-Automatiklauf und zentrale Startvalidierung."""
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.ai_assistant import concept_automation
from apps.ai_assistant.automation import STOP
from apps.ai_assistant.models import (
    AutomationRun,
    ConceptAutomationRun,
    ReleaseAutomationRun,
    task_control_conflict,
)
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task


class ReleaseAutomationRunModelTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P")
        self.release = ProjectRelease.objects.create(project=self.project, version="v1", title="R1")
        self.task = Task.objects.create(title="A", project=self.project, release=self.release)
        self.other = Task.objects.create(title="B", project=self.project, release=self.release)

    def test_stores_references_and_state(self):
        child = AutomationRun.objects.create(task=self.task)
        run = ReleaseAutomationRun.objects.create(
            release=self.release,
            current_task=self.task,
            current_run=child,
            target_task=self.other,
            profile_id="claude",
            only_profile=True,
            merge_rule="AUTO_AFTER_CI",
            pause_requested=True,
            halt_code="TASK",
            halt_reason="wartet",
            progress={"done": 1, "total": 2},
            history=[{"kind": "START"}],
        )
        run.refresh_from_db()
        self.assertEqual(run.release, self.release)
        self.assertEqual(run.current_task, self.task)
        self.assertEqual(run.current_run, child)
        self.assertEqual(run.target_task, self.other)
        self.assertEqual((run.profile_id, run.only_profile), ("claude", True))
        self.assertEqual(run.merge_rule, "AUTO_AFTER_CI")
        self.assertTrue(run.pause_requested)
        self.assertEqual((run.halt_code, run.halt_reason), ("TASK", "wartet"))
        self.assertEqual(run.progress, {"done": 1, "total": 2})
        self.assertEqual(run.history, [{"kind": "START"}])
        self.assertIn(run, self.release.automation_runs.all())

    def test_defaults_to_manual_merge_review(self):
        run = ReleaseAutomationRun.objects.create(release=self.release)
        self.assertEqual(run.merge_rule, "MANUAL")
        self.assertEqual(run.state, "ACTIVE")
        self.assertFalse(run.pause_requested)
        self.assertEqual((run.progress, run.history, run.context), ({}, [], {}))

    def test_only_one_open_run_per_release(self):
        ReleaseAutomationRun.objects.create(release=self.release)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReleaseAutomationRun.objects.create(release=self.release, state="HALTED")
        # Abgeschlossene Läufe zählen nicht
        ReleaseAutomationRun.objects.filter(release=self.release).update(state="DONE")
        ReleaseAutomationRun.objects.create(release=self.release)
        self.assertEqual(ReleaseAutomationRun.objects.filter(release=self.release).count(), 2)

    def test_start_block_reason(self):
        self.assertIsNone(ReleaseAutomationRun.start_block_reason(self.release))
        ReleaseAutomationRun.objects.create(release=self.release)
        self.assertIn("bereits", ReleaseAutomationRun.start_block_reason(self.release))

    def test_start_block_reason_checks_release_and_target(self):
        foreign = Task.objects.create(title="X", project=self.project)
        self.assertIn("Zieltask", ReleaseAutomationRun.start_block_reason(self.release, target_task=foreign))
        Task.objects.filter(release=self.release).update(status="DONE")
        self.assertIn("erledigt", ReleaseAutomationRun.start_block_reason(self.release))
        empty = ProjectRelease.objects.create(project=self.project, version="v2", title="R2")
        self.assertIn("keine Tasks", ReleaseAutomationRun.start_block_reason(empty))
        prod = ProjectRelease.objects.create(project=self.project, version="v3", title="R3", status="DEPLOYED_PROD")
        Task.objects.create(title="C", project=self.project, release=prod)
        self.assertIn("Prod", ReleaseAutomationRun.start_block_reason(prod))


class TaskControlConflictTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P")
        self.release = ProjectRelease.objects.create(project=self.project, version="v1", title="R1")
        self.concept = ProjectThread.objects.create(project=self.project, title="K", thread_kind="CONCEPT")
        self.task = Task.objects.create(title="A", project=self.project, release=self.release)

    def test_concept_run_blocks_release_run_on_same_task(self):
        concept_run = ConceptAutomationRun.objects.create(thread=self.concept, current_task=self.task)
        self.assertIn("Konzept", task_control_conflict(self.task))
        self.assertIsNone(task_control_conflict(self.task, exclude=concept_run))
        with self.assertRaises(ValidationError):
            ReleaseAutomationRun.objects.create(release=self.release, current_task=self.task)
        # Geschlossene Konzeptläufe steuern nichts mehr
        ConceptAutomationRun.objects.filter(pk=concept_run.pk).update(state="DONE")
        self.assertIsNone(task_control_conflict(self.task))
        ReleaseAutomationRun.objects.create(release=self.release, current_task=self.task)

    def test_release_run_blocks_second_release_run_on_same_task(self):
        ReleaseAutomationRun.objects.create(release=self.release, current_task=self.task)
        other = ProjectRelease.objects.create(project=self.project, version="v2", title="R2")
        self.assertIn("Release", task_control_conflict(self.task))
        with self.assertRaises(ValidationError):
            ReleaseAutomationRun.objects.create(release=other, current_task=self.task)

    def test_concept_run_halts_instead_of_taking_over_a_release_controlled_task(self):
        api = ProjectThread.objects.create(project=self.project, title="API", source_concept=self.concept)
        Task.objects.filter(pk=self.task.pk).update(thread=api, plan_step=1)
        ReleaseAutomationRun.objects.create(release=self.release, current_task=self.task)
        run = ConceptAutomationRun.objects.create(thread=self.concept)
        self.assertEqual(concept_automation._step(run, self.concept), STOP)
        run.refresh_from_db()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TASK_CONFLICT"))
        self.assertIsNone(run.current_task)
        self.assertFalse(AutomationRun.objects.filter(task=self.task).exists())
