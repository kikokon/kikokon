"""TW-173: Derselbe Commit kann auf main und als Hotfix-Image gebaut werden – beide Builds bleiben getrennt."""
from django.apps import apps
from django.db import connection
from django.test import TestCase, override_settings
from importlib import import_module
from types import SimpleNamespace

from apps.cicd.models import BuildRun
from apps.cicd.services import process_build_event
from apps.projects.models import Application, Project, ProjectApplication
from apps.tasks.models import Task

SHA = "2c8c3914648eea5785faa477fe28a11f4d82df4f"


class BuildBranchTests(TestCase):
    def test_hotfix_build_of_the_main_commit_does_not_overwrite_the_main_build(self):
        process_build_event({"commit_sha": SHA, "branch": "main", "status": "SUCCESS", "image_tag": "r/backend:staging"})
        process_build_event({"commit_sha": SHA, "branch": "hotfix/1.0.1", "status": "SUCCESS", "image_tag": "r/backend:hotfix-1.0.1-2c8c3914648e"})
        main = BuildRun.objects.get(commit_sha=SHA, branch="main")
        hotfix = BuildRun.objects.get(commit_sha=SHA, branch="hotfix/1.0.1")
        self.assertEqual(main.image_tag, "r/backend:staging")
        self.assertEqual(hotfix.image_tag, "r/backend:hotfix-1.0.1-2c8c3914648e")

    def test_repeated_reports_for_the_same_branch_update_one_record(self):
        process_build_event({"commit_sha": SHA, "branch": "main", "status": "RUNNING"})
        process_build_event({"commit_sha": SHA, "branch": "main", "status": "SUCCESS", "image_tag": "r/backend:staging"})
        self.assertEqual(BuildRun.objects.filter(commit_sha=SHA).count(), 1)
        self.assertEqual(BuildRun.objects.get(commit_sha=SHA).status, "SUCCESS")

    @override_settings(WEBHOOK_SECRET="branch-webhook-secret")
    def test_webhook_keeps_same_commit_and_branch_separate_by_application(self):
        first = Application.objects.create(name="Anwendung A")
        second = Application.objects.create(name="Anwendung B")
        url = "/api/v1/cicd/webhook"
        headers = {"X-Webhook-Secret": "branch-webhook-secret"}
        for app, status, tag in ((first, "SUCCESS", "r/a:staging"), (second, "PENDING", "r/b:staging")):
            response = self.client.post(url, {
                "application_id": str(app.pk), "commit_sha": SHA, "branch": "main", "status": status, "image_tag": tag,
            }, content_type="application/json", headers=headers)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()["application_id"], str(app.pk))
        response = self.client.post(url, {
            "application_id": str(second.pk), "commit_sha": SHA, "branch": "main", "status": "FAILURE",
        }, content_type="application/json", headers=headers)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(BuildRun.objects.count(), 2)
        self.assertEqual((BuildRun.objects.get(application=first).status, BuildRun.objects.get(application=first).image_tag),
                         ("SUCCESS", "r/a:staging"))
        self.assertEqual(BuildRun.objects.get(application=second).status, "FAILURE")

    @override_settings(REGISTRY_BASE_URL="http://192.0.2.221:3030", REGISTRY_NAMESPACE="team")
    def test_self_workflow_and_project_webhook_resolve_primary_application(self):
        Project.objects.filter(is_self=True).update(is_self=False)
        project = Project.objects.create(name="ThreadWeaver", is_self=True)
        app = Application.objects.create(name="ThreadWeaver")
        ProjectApplication.objects.create(project=project, application=app, is_primary=True)
        build = process_build_event({"commit_sha": SHA, "self_build": True})
        self.assertEqual(build.application, app)
        self.assertIsNone(build.project_id)
        repeated = process_build_event({"commit_sha": SHA, "project_id": project.pk})
        self.assertEqual(repeated.pk, build.pk)
        legacy = process_build_event({
            "commit_sha": SHA, "branch": "hotfix/1.0.1", "workflow_name": "Forgejo Actions (Hotfix)",
            "image_tag": "192.0.2.221:3030/team/ai-taskmanager-backend:hotfix-1.0.1",
        })
        self.assertEqual(legacy.application, app)

    def test_scoped_build_only_links_tasks_of_its_target(self):
        app = Application.objects.create(name="Anwendung A")
        other = Application.objects.create(name="Anwendung B")
        own_task = Task.objects.create(application=app, title="A", status="IN_PROGRESS")
        other_task = Task.objects.create(application=other, title="B", status="IN_PROGRESS")
        build = process_build_event({
            "application_id": app.pk, "commit_sha": SHA,
            "task_ids": [other_task.pk], "commit_message": f"#{own_task.pk} #{other_task.pk}",
        })
        self.assertEqual(list(build.tasks.all()), [own_task])
        other_task.refresh_from_db()
        self.assertEqual(other_task.status, "IN_PROGRESS")

    def test_existing_builds_are_adopted_only_with_known_self_workflow(self):
        Project.objects.filter(is_self=True).update(is_self=False)
        project = Project.objects.create(name="ThreadWeaver", is_self=True)
        app = Application.objects.create(name="ThreadWeaver")
        ProjectApplication.objects.create(project=project, application=app, is_primary=True)
        fields = {
            "commit_sha": SHA, "workflow_name": "Forgejo Actions (Staging)", "status": "SUCCESS",
            "image_tag": "192.0.2.221:3030/team/ai-taskmanager-backend:staging",
        }
        duplicate = BuildRun.objects.create(**fields)
        own = BuildRun.objects.create(**fields)
        unknown = BuildRun.objects.create(commit_sha=SHA, image_tag="r/other:staging")
        migration = import_module("apps.cicd.migrations.0002_buildrun_target")
        migration.adopt_threadweaver_builds(apps, SimpleNamespace(connection=connection))
        own.refresh_from_db()
        duplicate.refresh_from_db()
        unknown.refresh_from_db()
        self.assertEqual(own.application, app)
        self.assertIsNone(duplicate.application_id)
        self.assertIsNone(unknown.application_id)
        self.assertEqual(BuildRun.objects.count(), 3)
        repeated = process_build_event({"commit_sha": SHA, "status": "PENDING"})
        self.assertEqual(repeated.pk, unknown.pk)
        own.refresh_from_db()
        self.assertEqual(own.status, "SUCCESS")
