"""TW-378: Automatische Vorschau-Stage-Auswahl nach grünem main-Build hält sich an das Build-Ziel (TW-373)."""
from django.test import TestCase

from apps.cicd.models import BuildRun
from apps.projects.dummy_stage import _stages_for_build
from apps.projects.models import Application, Project, ProjectApplication, ProjectStage
from apps.projects.models_container import ContainerStageConfig
from apps.tasks.models import Task

SHA = "0123456789abcdef0123456789abcdef01234567"
SHARED_REPO = "team/shared-image"


class PreviewStageBuildTargetTests(TestCase):
    def setUp(self):
        self.app_a = Application.objects.create(name="App A")
        self.app_b = Application.objects.create(name="App B")
        self.project_a = Project.objects.create(name="Projekt A")
        self.project_b = Project.objects.create(name="Projekt B")
        ProjectApplication.objects.create(project=self.project_a, application=self.app_a, is_primary=True)
        ProjectApplication.objects.create(project=self.project_b, application=self.app_b, is_primary=True)
        self.stage_a = self._preview(self.project_a, self.app_a, "vorschau-a")
        self.stage_b = self._preview(self.project_b, self.app_b, "vorschau-b")

    def _preview(self, project, application, name):
        stage = ProjectStage.objects.create(
            project=project, application=application, name=name,
            stage_type="dev", role="TEST", dummy_mode="all", deploy_kind="container",
        )
        ContainerStageConfig.objects.create(stage=stage, image_repository=SHARED_REPO)
        return stage

    def _dummy_task(self, project, application):
        return Task.objects.create(
            project=project, application=application, title="Dummy",
            ui_phase="DUMMY", status="REVIEW", forgejo_pr_merged=True,
        )

    def _build(self, **target):
        return BuildRun.objects.create(
            commit_sha=SHA, branch="main", status="SUCCESS",
            image_tag=f"192.0.2.221:3030/{SHARED_REPO}:{SHA}", **target,
        )

    def test_image_match_is_limited_to_build_application(self):
        self._dummy_task(self.project_a, self.app_a)
        self._dummy_task(self.project_b, self.app_b)
        stages = _stages_for_build(self._build(application=self.app_a))
        self.assertEqual([s.pk for s in stages], [self.stage_a.pk])

    def test_linked_task_of_other_application_does_not_select_foreign_stage(self):
        build = self._build(application=self.app_a)
        build.tasks.add(self._dummy_task(self.project_b, self.app_b))
        self.assertEqual(_stages_for_build(build), [])

    def test_application_build_includes_primary_project_stage_without_application(self):
        legacy = ProjectStage.objects.create(
            project=self.project_a, name="vorschau-alt", stage_type="dev", role="TEST", dummy_mode="all",
        )
        build = self._build(application=self.app_a)
        build.tasks.add(self._dummy_task(self.project_a, None))
        stages = _stages_for_build(build)
        self.assertIn(legacy.pk, [s.pk for s in stages])
        self.assertNotIn(self.stage_b.pk, [s.pk for s in stages])

    def test_project_build_only_selects_stages_of_that_project(self):
        solo = Project.objects.create(name="Solo")
        solo_stage = self._preview(solo, None, "vorschau-solo")
        self._dummy_task(solo, None)
        self._dummy_task(self.project_a, self.app_a)
        stages = _stages_for_build(self._build(project=solo))
        self.assertEqual([s.pk for s in stages], [solo_stage.pk])

    def test_legacy_build_without_target_keeps_image_matching(self):
        self._dummy_task(self.project_a, self.app_a)
        self._dummy_task(self.project_b, self.app_b)
        stages = _stages_for_build(self._build())
        self.assertEqual({s.pk for s in stages}, {self.stage_a.pk, self.stage_b.pk})

    def test_image_match_counts_merged_dummy_of_primary_project_without_application(self):
        """TW-385: Ältere gemergte Dummy-Tasks des Hauptprojekts (application=NULL) zählen für die App-Stage."""
        self._dummy_task(self.project_a, None)
        stages = _stages_for_build(self._build(application=self.app_a))
        self.assertEqual([s.pk for s in stages], [self.stage_a.pk])

    def test_image_match_ignores_unassigned_dummy_of_non_primary_project(self):
        other = Project.objects.create(name="Nebenprojekt")
        ProjectApplication.objects.create(project=other, application=self.app_a, is_primary=False)
        self._dummy_task(other, None)
        self.assertEqual(_stages_for_build(self._build(application=self.app_a)), [])
