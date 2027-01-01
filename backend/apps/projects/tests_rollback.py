"""TW-176: Zurück auf ein früheres Release – Vorprüfung, Rücksprung, Hinweis beim nächsten Promote."""
import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.cicd.models import BuildRun
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.services_rollback import classify_migration
from apps.tasks.models import Task

OLD = "1" * 40
NEW = "2" * 40
MAIN = "3" * 40

ADDITIVE = """
from django.db import migrations, models
class Migration(migrations.Migration):
    operations = [
        migrations.CreateModel(name="Whiteboard", fields=[("id", models.UUIDField(primary_key=True))]),
        migrations.AddField(model_name="projectrelease", name="rollback", field=models.JSONField(null=True, blank=True)),
        migrations.AddIndex(model_name="task", index=models.Index(fields=["status"], name="x")),
    ]
"""
NOT_NULL = """
operations = [
    migrations.AddField(
        model_name="systemsettings",
        name="whiteboard_max_mb",
        field=models.PositiveIntegerField(default=8),
    ),
]
"""
DESTRUCTIVE = """
operations = [
    migrations.RemoveField(model_name="task", name="old"),
    migrations.RunPython(forwards, backwards),
]
"""


class ClassifyMigrationTests(SimpleTestCase):
    def test_purely_additive_migrations_are_fine(self):
        result = classify_migration("a/0001.py", ADDITIVE)
        self.assertEqual(result["level"], "ADDITIVE")
        self.assertEqual(result["ops"], ["AddField", "AddIndex", "CreateModel"])
        self.assertEqual(result["notes"], [])

    def test_new_task_and_project_fields_keep_the_previous_version_usable(self):
        for path in ("tasks/migrations/0030_task_sync_ci_required.py", "projects/migrations/0073_project_test_scopes.py"):
            source = (Path(__file__).resolve().parents[1] / path).read_text(encoding="utf-8")
            self.assertNotIn("ohne Datenbank-Default", " ".join(classify_migration(path, source)["notes"]), path)

    def test_required_field_without_db_default_is_a_warning(self):
        result = classify_migration("a/0002.py", NOT_NULL)
        self.assertEqual(result["level"], "WARN")
        self.assertIn("systemsettings.whiteboard_max_mb", result["notes"][0])
        self.assertIn("keine neuen Zeilen", result["notes"][0])
        self.assertEqual(classify_migration("a", NOT_NULL.replace("default=8", "default=8, db_default=8"))["level"], "ADDITIVE")

    def test_changing_or_removing_and_unknown_files_are_warnings(self):
        result = classify_migration("a/0003.py", DESTRUCTIVE)
        self.assertEqual((result["level"], result["ops"]), ("WARN", ["RemoveField", "RunPython"]))
        self.assertEqual(len(result["notes"]), 2)
        self.assertEqual(classify_migration("a/0004.py", "# leer")["level"], "WARN")


def _worker_ok():
    return MagicMock(status_code=200, json=MagicMock(return_value={"success": True, "message": "Images von :x auf :latest, :prod promotet (Worker)."}))


@override_settings(
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183"], RELEASE_DEPLOY_TARGETS="{}", RELEASE_DEPLOY_TOKEN="",
    REGISTRY_BASE_URL="http://192.0.2.221:3030", REGISTRY_NAMESPACE="team", WORKER_HOST="192.0.2.183",
)
@patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True})
@patch("apps.cicd.services.requests.post")
@patch("apps.projects.services_rollback.image_exists", return_value=True)
@patch("apps.projects.services_rollback._migrations_between", return_value=[])
class RollbackTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="ThreadWeaver", is_self=True)
        self.prod = ProjectStage.objects.create(project=self.project, name="raspberry-pi", stage_type="production")
        now = timezone.now()
        self.old = ProjectRelease.objects.create(
            project=self.project, version="DRAFT-3", title="Alt", status="DEPLOYED_PROD", prod_commit_sha=OLD,
            deployed_prod_at=now - timedelta(days=1),
        )
        self.new = ProjectRelease.objects.create(
            project=self.project, version="DRAFT-4", title="Neu", status="DEPLOYED_PROD", prod_commit_sha=NEW, deployed_prod_at=now,
        )
        self.url = lambda rel: f"/api/v1/projects/{self.project.id}/releases/{rel.id}/rollback"

    def _post(self, rel, **body):
        return self.client.post(self.url(rel), data=json.dumps(body), content_type="application/json")

    def test_preview_names_target_running_tag_and_migrations(self, migrations, exists, post, _status):
        migrations.return_value = [{"path": "backend/apps/x/migrations/0002.py", "ops": ["AddField"], "level": "ADDITIVE", "notes": []}]
        data = self.client.get(self.url(self.old)).json()
        self.assertTrue(data["possible"], data)
        self.assertEqual((data["target_commit"], data["running_commit"], data["tag"]), (OLD, NEW, OLD))
        self.assertEqual((data["level"], data["needs_ack"]), ("ADDITIVE", False))
        migrations.assert_called_once()
        self.assertEqual(migrations.call_args.args[1:], (OLD, NEW))
        post.assert_not_called()

    def test_inactive_prod_stage_blocks_rollback_preview_and_execution(self, migrations, exists, post, _status):
        ProjectStage.objects.filter(pk=self.prod.pk).update(is_active=False)
        data = self.client.get(self.url(self.old)).json()
        self.assertFalse(data["possible"])
        self.assertIn("inaktiv", data["reason"])
        response = self._post(self.old)
        self.assertEqual(response.status_code, 409)
        self.assertIn("inaktiv", response.json()["detail"])
        post.assert_not_called()
        exists.assert_not_called()
        migrations.assert_not_called()
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        self.old.refresh_from_db()
        self.assertFalse(self.old.rollback)

    def test_deactivation_during_rollback_preview_blocks_promotion(self, migrations, exists, post, _status):
        def deactivate(*args):
            ProjectStage.objects.filter(pk=self.prod.pk).update(is_active=False)
            return []

        migrations.side_effect = deactivate
        response = self._post(self.old)
        self.assertEqual(response.status_code, 409)
        self.assertIn("inaktiv", response.json()["detail"])
        post.assert_not_called()
        self.assertFalse(ReleaseStageDeployment.objects.exists())

    def test_rollback_lifts_the_old_image_and_records_it_without_touching_the_database(self, migrations, exists, post, _status):
        _status.return_value = {"is_awake": True, "agent_commit": NEW}
        post.return_value = _worker_ok()
        res = self._post(self.old)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn("zurück auf Release DRAFT-3 (Commit 1111111)", res.json()["message"])
        self.assertIn("Datenbank bleibt unverändert", res.json()["message"])
        self.assertIn("Worker bleibt auf " + NEW, res.json()["message"])
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs["json"]["source_tag"], OLD)
        self.assertEqual(post.call_args.kwargs["json"]["target_tags"], ["latest", "prod"])
        self.old.refresh_from_db()
        self.prod.refresh_from_db()
        self.assertEqual((self.old.rollback["from_commit"], self.old.rollback["tag"]), (NEW, OLD))
        self.assertEqual(self.prod.current_release_version, "DRAFT-3")
        self.assertTrue(ReleaseStageDeployment.objects.filter(release=self.old, stage=self.prod, deployed_image=OLD).exists())
        dep = ReleaseStageDeployment.objects.get(release=self.old, stage=self.prod, deployed_image=OLD)
        self.assertEqual(dep.covered_task_ids, [])
        self.assertIn("Worker bleibt auf " + NEW, dep.worker_update["message"])
        # Das zurückgeholte Release ist wieder die Basis für Hotfixes
        preview = self.client.get(f"/api/v1/projects/{self.project.id}/hotfix-release").json()
        self.assertEqual((preview["base_version"], preview["prod_commit_sha"]), ("DRAFT-3", OLD))
        self.assertEqual(self.client.get(f"/api/v1/projects/{self.project.id}/releases/").json()[0]["rollback"].get("tag", OLD), OLD)

    def test_warnings_must_be_acknowledged(self, migrations, exists, post, _status):
        migrations.return_value = [{"path": "m.py", "ops": ["RemoveField"], "level": "WARN", "notes": ["RemoveField: ..."]}]
        self.assertTrue(self.client.get(self.url(self.old)).json()["needs_ack"])
        res = self._post(self.old)
        self.assertEqual(res.status_code, 400)
        self.assertIn("ausdrücklich bestätigen", res.json()["detail"])
        post.assert_not_called()
        post.return_value = _worker_ok()
        self.assertEqual(self._post(self.old, acknowledge=True).status_code, 200)

    def test_refuses_what_cannot_or_need_not_be_done(self, migrations, exists, post, _status):
        self.assertIn("läuft bereits auf Prod", self.client.get(self.url(self.new)).json()["reason"])
        planned = ProjectRelease.objects.create(project=self.project, version="DRAFT-5", title="Geplant")
        self.assertIn("schon auf Prod war", self.client.get(self.url(planned)).json()["reason"])
        exists.return_value = False
        self.assertIn("liegt nicht mehr in der Registry", self.client.get(self.url(self.old)).json()["reason"])
        exists.return_value = None
        self.assertIn("Registry ist nicht erreichbar", self.client.get(self.url(self.old)).json()["reason"])
        self.assertEqual(self._post(self.old).status_code, 409)
        post.assert_not_called()

    def test_running_build_on_the_pi_decides_what_is_running(self, migrations, exists, post, _status):
        with self.settings(INSTANCE_MODE="raspberry-pi"), patch.dict("os.environ", {"CI_COMMIT_SHA": OLD}):
            self.assertIn("läuft bereits auf Prod", self.client.get(self.url(self.old)).json()["reason"])

    def test_foreign_release_cannot_use_threadweaver_prod_rollback(self, migrations, exists, post, _status):
        own_app = Application.objects.create(name="ThreadWeaver")
        other_app = Application.objects.create(name="Fremdanwendung")
        ProjectApplication.objects.create(project=self.project, application=own_app, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=other_app)
        self.old.application = other_app
        self.old.save(update_fields=["application"])

        with self.settings(INSTANCE_MODE="raspberry-pi"), patch.dict("os.environ", {"CI_COMMIT_SHA": MAIN}):
            data = self.client.get(self.url(self.old)).json()
        self.assertFalse(data["possible"], data)
        self.assertEqual(data["running_commit"], "")
        exists.assert_not_called()
        migrations.assert_not_called()

    def test_rollback_uses_prod_stage_of_release_target_application(self, migrations, exists, post, _status):
        """TW-381: Eine Prod-Stage einer anderen Anwendung desselben Projekts wird weder gewählt noch blockiert."""
        own_app = Application.objects.create(name="ThreadWeaver")
        other_app = Application.objects.create(name="Fremdanwendung")
        ProjectApplication.objects.create(project=self.project, application=own_app, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=other_app)
        self.prod.delete()
        foreign = ProjectStage.objects.create(
            project=self.project, application=other_app, name="fremd-prod", stage_type="production", is_active=False,
        )
        own = ProjectStage.objects.create(project=self.project, application=own_app, name="raspberry-pi", stage_type="production")
        self.old.application = own_app
        self.old.save(update_fields=["application"])

        data = self.client.get(self.url(self.old)).json()
        self.assertTrue(data["possible"], data)
        post.return_value = _worker_ok()
        self.assertEqual(self._post(self.old).status_code, 200)
        self.assertTrue(ReleaseStageDeployment.objects.filter(release=self.old, stage=own, stage_role="PROD").exists())
        self.assertFalse(ReleaseStageDeployment.objects.filter(stage=foreign).exists())
        own.refresh_from_db()
        foreign.refresh_from_db()
        self.assertEqual((own.current_release_version, foreign.current_release_version), ("DRAFT-3", ""))

    def test_hotfix_release_uses_its_own_image_tag(self, migrations, exists, post, _status):
        hotfix = ProjectRelease.objects.create(
            project=self.project, version="1.0.1", title="Hotfix", release_kind="HOTFIX", target_branch="hotfix/1.0.1",
            status="DEPLOYED_PROD", prod_commit_sha=OLD, deployed_prod_at=timezone.now() - timedelta(days=2),
        )
        BuildRun.objects.create(project=self.project, commit_sha=OLD, branch="hotfix/1.0.1", status="SUCCESS", image_tag="r/ai-taskmanager-backend:hotfix-1.0.1-111111111111")
        self.assertEqual(self.client.get(self.url(hotfix)).json()["tag"], "hotfix-1.0.1-111111111111")

    def test_next_promote_says_that_main_is_ahead_again(self, migrations, exists, post, _status):
        post.return_value = _worker_ok()
        self._post(self.old)
        BuildRun.objects.create(project=self.project, commit_sha=MAIN, branch="main", status="SUCCESS", image_tag="r/ai-taskmanager-backend:staging")
        nxt = ProjectRelease.objects.create(project=self.project, version="DRAFT-5", title="Weiter", order=1)
        Task.objects.create(project=self.project, release=nxt, title="Fix", status="DONE")
        gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{nxt.id}/gate").json()
        prod = next(s for s in gate["stages"] if s["name"] == "raspberry-pi")
        self.assertIn("Prod wurde auf Release DRAFT-3 zurückgesetzt", prod["note"])
        self.assertIn("3333333", prod["note"])
