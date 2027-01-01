from django.test import TestCase, override_settings

from apps.cicd.models import BuildRun
from apps.cicd.services import DeployConfigurationError
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage
from apps.projects.services_release_deploy import (
    _latest_hotfix_build_commit,
    hotfix_image_tag,
    promoted_commit,
    transitional_main_prod_block_reason,
    transitional_prod_block_reason,
)
from apps.projects.services_rollback import image_tag


@override_settings(RELEASE_DEPLOY_TARGETS="{}", RELEASE_DEPLOY_TOKEN="")
class ReleaseBuildScopeTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="ThreadWeaver", is_self=True)
        self.primary = Application.objects.create(name="ThreadWeaver")
        self.secondary = Application.objects.create(name="Weitere Anwendung")
        ProjectApplication.objects.create(project=self.project, application=self.primary, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=self.secondary)
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0")
        self.stage = ProjectStage.objects.create(project=self.project, name="Prod", stage_type="production")

    def test_latest_green_main_build_uses_effective_application(self):
        BuildRun.objects.create(application=self.primary, commit_sha="a" * 40, status="SUCCESS")
        BuildRun.objects.create(application=self.secondary, commit_sha="b" * 40, status="SUCCESS")
        BuildRun.objects.create(commit_sha="c" * 40, status="SUCCESS")
        self.assertEqual(promoted_commit(self.release), "a" * 40)

        secondary_release = ProjectRelease.objects.create(project=self.project, application=self.secondary, version="2.0")
        app_release = ProjectRelease.objects.create(application=self.secondary, version="3.0")
        self.assertEqual(promoted_commit(secondary_release), "b" * 40)
        self.assertEqual(promoted_commit(app_release), "b" * 40)

    def test_foreign_latest_build_does_not_change_prod_gate(self):
        own = BuildRun.objects.create(application=self.primary, commit_sha="a" * 40, status="SUCCESS")
        foreign = BuildRun.objects.create(application=self.secondary, commit_sha="b" * 40, status="FAILURE")
        self.assertIsNone(transitional_prod_block_reason(self.stage))
        own.status = "PENDING"
        own.save(update_fields=["status"])
        foreign.status = "SUCCESS"
        foreign.save(update_fields=["status"])
        self.assertIn("aaaaaaa", transitional_prod_block_reason(self.stage))

    def test_foreign_release_cannot_promote_own_staging_images(self):
        foreign = ProjectRelease.objects.create(project=self.project, application=self.secondary, version="2.0")
        BuildRun.objects.create(application=self.secondary, commit_sha="b" * 40, status="SUCCESS")
        self.assertIn("fehlt ein konfigurierter Deploy", transitional_main_prod_block_reason(foreign, self.stage))

    def test_hotfix_tag_commit_and_rollback_are_scoped(self):
        self.release.target_branch = "hotfix/1.0.1"
        self.release.release_kind = "HOTFIX"
        self.release.prod_commit_sha = "a" * 40
        BuildRun.objects.create(application=self.primary, commit_sha="a" * 40, branch=self.release.target_branch,
                                status="SUCCESS", image_tag="r/a:own-hotfix")
        BuildRun.objects.create(application=self.secondary, commit_sha="a" * 40, branch=self.release.target_branch,
                                status="SUCCESS", image_tag="r/b:foreign-same-commit")
        BuildRun.objects.create(application=self.secondary, commit_sha="b" * 40, branch=self.release.target_branch,
                                status="SUCCESS", image_tag="r/b:foreign-latest")
        self.assertEqual(hotfix_image_tag(self.release), "own-hotfix")
        self.assertEqual(_latest_hotfix_build_commit(self.release), "a" * 40)
        self.assertEqual(image_tag(self.release), "own-hotfix")

        BuildRun.objects.filter(application=self.primary).delete()
        self.assertEqual(promoted_commit(self.release), "")
        self.assertEqual(_latest_hotfix_build_commit(self.release), "")
        self.assertEqual(image_tag(self.release), "")
        with self.assertRaises(DeployConfigurationError):
            hotfix_image_tag(self.release)

    def test_projects_without_primary_application_are_scoped_separately(self):
        project = Project.objects.create(name="Projekt ohne Hauptanwendung")
        other = Project.objects.create(name="Anderes Projekt")
        release = ProjectRelease.objects.create(project=project, version="1.0")
        BuildRun.objects.create(project=project, commit_sha="a" * 40, status="SUCCESS")
        BuildRun.objects.create(project=other, commit_sha="b" * 40, status="SUCCESS")
        self.assertEqual(promoted_commit(release), "a" * 40)
