"""TW-380: Historische Testnachweise zählen für die Prod-Freigabe nur auf Stages derselben Zielanwendung."""
from django.test import TestCase
from django.utils import timezone

from apps.projects import services_apex, services_container
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.models_apex import ApexJob
from apps.projects.models_container import ContainerJob
from apps.projects.services_release_deploy import _has_confirmed_test, target_stage_ids

DIGEST = "sha256:" + "a" * 64
COMMIT = "c" * 40


class ReleaseTargetEvidenceTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Mehr-Anwendungs-Projekt")
        self.app_a = Application.objects.create(name="App A")
        self.app_b = Application.objects.create(name="App B")
        ProjectApplication.objects.create(project=self.project, application=self.app_a, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=self.app_b)
        self.rel = ProjectRelease.objects.create(project=self.project, application=self.app_a, version="1.0", title="A")

    def stage(self, name, application=None, **extra):
        return ProjectStage.objects.create(project=self.project, application=application, name=name, role="TEST", **extra)

    def test_target_stage_ids_exclude_other_application_of_same_project(self):
        own = self.stage("A-Test", self.app_a)
        legacy = self.stage("Alt-Test")  # ohne Anwendung → Hauptanwendung des Projekts (A)
        foreign = self.stage("B-Test", self.app_b)
        app_only = ProjectStage.objects.create(application=self.app_a, name="A-only", role="TEST")
        ids = set(target_stage_ids(self.rel))
        self.assertEqual(ids, {own.pk, legacy.pk, app_only.pk})
        self.assertNotIn(foreign.pk, ids)

    def test_confirmed_test_on_foreign_application_does_not_qualify_prod(self):
        source = {"app": f"registry/app@{DIGEST}"}
        foreign = self.stage("B-Test", self.app_b)
        ReleaseStageDeployment.objects.create(
            release=self.rel, stage=foreign, stage_role="TEST", status="CONFIRMED",
            source_image_refs=source, image_refs=dict(source),
        )
        self.assertFalse(_has_confirmed_test(self.rel, source))
        own = self.stage("A-Test", self.app_a)
        ReleaseStageDeployment.objects.create(
            release=self.rel, stage=own, stage_role="TEST", status="CONFIRMED",
            source_image_refs=source, image_refs=dict(source),
        )
        self.assertTrue(_has_confirmed_test(self.rel, source))

    def test_apex_test_commit_ignores_foreign_application_stage(self):
        foreign = self.stage("B-APEX", self.app_b, deploy_kind="apex")
        ApexJob.objects.create(stage=foreign, kind="IMPORT", status="DONE", commit_sha=COMMIT, release=self.rel,
                               finished_at=timezone.now())
        self.assertEqual(services_apex._release_test_commit(self.rel), "")
        own = self.stage("A-APEX", self.app_a, deploy_kind="apex")
        ApexJob.objects.create(stage=own, kind="IMPORT", status="DONE", commit_sha=COMMIT, release=self.rel,
                               finished_at=timezone.now())
        self.assertEqual(services_apex._release_test_commit(self.rel), COMMIT)

    def test_apex_smoke_on_foreign_application_does_not_count(self):
        smoke = {"deploy_kind": "apex", "apex_test_user": "tester", "apex_test_password_enc": "x"}
        foreign = self.stage("B-APEX", self.app_b, **smoke)
        self.stage("A-APEX", self.app_a, **smoke)
        ApexJob.objects.create(stage=foreign, kind="SMOKE", status="DONE", commit_sha=COMMIT)
        self.assertIn("noch kein Smoke-Test", services_apex.smoke_block_reason(self.rel, COMMIT))

    def test_container_tested_image_ignores_foreign_application_stage(self):
        foreign = self.stage("B-Container", self.app_b, deploy_kind="container")
        ContainerJob.objects.create(
            stage=foreign, kind="DEPLOY", status="DONE", smoke_status="PASSED", release=self.rel,
            image_ref=f"registry/app@{DIGEST}", running_digest=DIGEST, commit_sha=COMMIT,
        )
        self.assertIn("noch auf keiner Container-Teststage", services_container.tested_image(self.rel)["reason"])
