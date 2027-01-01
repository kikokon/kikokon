"""Übergangsweg für Prod, solange kein Release-Deploy-Ziel eingerichtet ist (TW-175).

Prod geht über ein Release: „Nach raspberry-pi promoten“ am Release hebt :staging (den letzten grünen
Build von main) nach :latest/:prod und vermerkt das Release mit Commit und Zeitpunkt als ausgerollt.
Der Stage-Knopf promotet nicht mehr selbst, er verweist aufs Release.
"""
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.cicd.models import BuildRun
from apps.projects.models import Application, Project, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.tasks.models import Task

WORKER_HOST = "192.0.2.183"
MAIN_SHA = "8" * 40


def _worker_ok():
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"success": True, "promoted": ["x"], "message": "Images von :staging auf :latest, :prod promotet (Worker)."}
    return resp


@override_settings(
    DEPLOY_ALLOWED_HOSTS=[WORKER_HOST, "deployer.test"],
    RELEASE_DEPLOY_TARGETS="{}",
    RELEASE_DEPLOY_TOKEN="",
    REGISTRY_BASE_URL="http://192.0.2.221:3030",
    REGISTRY_NAMESPACE="team",
    WORKER_HOST=WORKER_HOST,
)
@patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True, "capabilities": ["cli_versions"]})
@patch("apps.cicd.services.requests.post")
class TransitionalProdPromoteTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="ThreadWeaver", is_self=True)
        self.prod = ProjectStage.objects.create(project=self.project, name="raspberry-pi", stage_type="production")
        self.assertEqual(self.prod.role, "PROD")
        self.release = ProjectRelease.objects.create(project=self.project, version="DRAFT-4", title="Winter", order=1)
        self.task = Task.objects.create(project=self.project, release=self.release, title="Fertig", status="APPROVED")
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True)
        self.build = BuildRun.objects.create(project=self.project, commit_sha=MAIN_SHA, branch="main", status="SUCCESS", image_tag="r/backend:staging")

    def _release_deploy(self, release=None, stage=None):
        release, stage = release or self.release, stage or self.prod
        return self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{release.id}/deploy",
            data=json.dumps({"stage_id": str(stage.id)}), content_type="application/json",
        ).json()

    def _stage_button(self, project=None, stage=None):
        project, stage = project or self.project, stage or self.prod
        return self.client.post(f"/api/v1/projects/{project.id}/stages/{stage.id}/deploy", content_type="application/json").json()

    def test_release_promote_lifts_staging_and_records_release_commit_and_date(self, post, _status):
        post.side_effect = [_worker_ok(), MagicMock(status_code=202, json=MagicMock(return_value={"success": True}))]
        body = self._release_deploy()
        self.assertTrue(body["success"], body)
        self.assertEqual(body["outcome"], "UNVERIFIED")
        self.assertIn("Übergangsweg ohne Digest-Nachweis", body["message"])
        self.assertIn("Commit 8888888", body["message"])
        self.assertEqual(post.call_count, 2)
        promote, update = post.call_args_list
        self.assertTrue(update.args[0].endswith("/worker/self-update"))
        self.assertEqual(update.kwargs["json"], {"commit": MAIN_SHA})
        self.assertFalse(update.kwargs["allow_redirects"])
        url, kwargs = promote.args[0], promote.kwargs
        self.assertEqual(url, f"http://{WORKER_HOST}:8099/registry/promote")
        self.assertEqual(kwargs["json"], {
            "registry_prefix": "192.0.2.221:3030/team",
            "images": ["kikokon-backend", "kikokon-frontend"],
            "source_tag": MAIN_SHA,
            "target_tags": ["latest", "prod"],
        })
        self.assertFalse(kwargs["allow_redirects"])
        self.release.refresh_from_db()
        self.prod.refresh_from_db()
        self.assertEqual((self.release.status, self.release.prod_commit_sha), ("DEPLOYED_PROD", MAIN_SHA))
        self.assertIsNotNone(self.release.deployed_prod_at)
        self.assertEqual(self.prod.current_release_version, "DRAFT-4")
        attempt = ReleaseStageDeployment.objects.get(release=self.release, stage=self.prod)
        self.assertEqual((attempt.status, attempt.deployed_image), (ReleaseStageDeployment.Status.UNVERIFIED, "staging@888888888888"))
        self.assertEqual(attempt.covered_task_ids, [str(self.task.pk)])
        self.assertIn(MAIN_SHA, attempt.worker_update["message"])
        self.assertIn("Bestätigung ausstehend", attempt.worker_update["message"])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "DONE")
        # Die Hotfix-Vorschau baut jetzt auf genau diesem Stand auf
        preview = self.client.get(f"/api/v1/projects/{self.project.id}/hotfix-release").json()
        self.assertEqual((preview["base_version"], preview["prod_commit_sha"]), ("DRAFT-4", MAIN_SHA))

    def test_watchdog_retries_and_confirms_release_update_after_restart(self, post, status):
        from datetime import timedelta
        from django.utils import timezone
        from apps.projects.services_worker_release import tick

        post.return_value = _worker_ok()
        self.assertTrue(self._release_deploy()["success"])
        dep = self.release.stage_deployments.get()
        self.assertEqual(dep.worker_update["state"], "PENDING")
        dep.worker_update["attempted_at"] = (timezone.now() - timedelta(minutes=6)).isoformat()
        dep.save(update_fields=["worker_update"])
        post.reset_mock()
        post.return_value = MagicMock(status_code=202, json=MagicMock(return_value={"success": True}))
        with patch("apps.projects.services_worker_release.tracks_running_prod_commit", return_value=True), \
             patch("apps.projects.services_worker_release.running_prod_commit", return_value=MAIN_SHA):
            tick()
            self.assertEqual(post.call_args.kwargs["json"], {"commit": MAIN_SHA})
            dep.refresh_from_db()
            self.assertIn("Bestätigung ausstehend", dep.worker_update["message"])
            dep.worker_update["attempted_at"] = (timezone.now() - timedelta(minutes=6)).isoformat()
            dep.save(update_fields=["worker_update"])
            post.reset_mock()
            status.return_value = {"is_awake": True, "agent_commit": MAIN_SHA, "capabilities": ["cli_versions"]}
            tick()
        post.assert_not_called()
        dep.refresh_from_db()
        self.assertEqual(dep.worker_update["state"], "CONFIRMED")

    def test_watchdog_bootstraps_first_release_deployed_by_previous_backend(self, post, status):
        from apps.projects.services_worker_release import tick

        from django.utils import timezone

        self.release.prod_commit_sha = MAIN_SHA
        self.release.status = "DEPLOYED_PROD"
        self.release.deployed_prod_at = timezone.now()
        self.release.save()
        self.prod.current_release_version = self.release.version
        self.prod.save()
        dep = ReleaseStageDeployment.objects.create(
            release=self.release, stage=self.prod, stage_role="PROD", deployed_at=self.release.deployed_prod_at,
        )
        with patch("apps.projects.services_worker_release.tracks_running_prod_commit", return_value=True), \
             patch("apps.projects.services_worker_release.running_prod_commit", return_value=MAIN_SHA):
            tick()
        self.assertEqual(post.call_args.kwargs["json"], {"commit": MAIN_SHA})
        dep.refresh_from_db()
        self.assertEqual(dep.worker_update["commit"], MAIN_SHA)

    def test_verified_prod_deploy_updates_the_commit_selected_before_confirmation(self, post, status):
        from apps.projects.tests_release_promotion import mock_verified_release_targets

        test_stage = ProjectStage.objects.create(project=self.project, name="Test", stage_type="staging")
        with mock_verified_release_targets(test_stage, self.prod) as resolve, \
             override_settings(DEPLOY_ALLOWED_HOSTS=[WORKER_HOST, "deployer.test"]):
            self.assertTrue(self._release_deploy(stage=test_stage)["success"])
            self.assertEqual(resolve.call_args.args[0], {"web": f"team/web:{MAIN_SHA}"})

            def confirm(*args):
                BuildRun.objects.create(project=self.project, commit_sha="9" * 40, branch="main", status="SUCCESS")
                return True

            post.return_value = MagicMock(status_code=202, json=MagicMock(return_value={"success": True}))
            with patch("apps.projects.services_release_deploy._trigger_and_confirm", side_effect=confirm):
                self.assertTrue(self._release_deploy()["success"])
        self.release.refresh_from_db()
        self.assertEqual(self.release.prod_commit_sha, MAIN_SHA)
        self.assertEqual(post.call_args.kwargs["json"], {"commit": MAIN_SHA})

    def test_pending_prod_deploy_from_previous_backend_can_be_reconciled(self, post, status):
        from apps.projects.tests_release_promotion import mock_verified_release_targets

        test_stage = ProjectStage.objects.create(project=self.project, name="Test", stage_type="staging")
        with mock_verified_release_targets(test_stage, self.prod):
            self.assertTrue(self._release_deploy(stage=test_stage)["success"])
            with patch("apps.projects.services_release_deploy._trigger_and_confirm", return_value=None):
                self.assertFalse(self._release_deploy()["success"])
            attempt = self.release.stage_deployments.get(stage=self.prod)
            attempt.worker_update = {}
            attempt.save(update_fields=["worker_update"])
            with patch("apps.projects.services_release_deploy.reconcile_release_deployment", return_value="PENDING") as reconcile:
                self.assertFalse(self._release_deploy()["success"])
                reconcile.assert_called_once()
            attempt.refresh_from_db()
            self.assertEqual(attempt.worker_update["commit"], MAIN_SHA)
        post.assert_not_called()

    def test_gate_offers_the_release_promote_and_names_the_commit(self, post, _status):
        gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{self.release.id}/gate").json()
        prod = next(s for s in gate["stages"] if s["name"] == "raspberry-pi")
        self.assertTrue(prod["allowed"], prod)
        self.assertIn(":staging (Commit 8888888", prod["note"])
        self.assertIn("als ausgerollt vermerkt", prod["note"])
        post.assert_not_called()

    def test_stage_button_points_to_the_release_instead_of_promoting(self, post, _status):
        body = self._stage_button()
        self.assertFalse(body["success"])
        self.assertIn("Prod geht über ein Release", body["message"])
        self.assertIn("Nach raspberry-pi promoten", body["message"])
        post.assert_not_called()

    def test_red_running_or_missing_main_build_blocks_the_promotion(self, post, _status):
        BuildRun.objects.filter(pk=self.build.pk).update(status="FAILED")
        body = self._release_deploy()
        self.assertFalse(body["success"])
        self.assertIn("8888888", body["message"])
        BuildRun.objects.filter(pk=self.build.pk).update(status="PENDING")
        self.assertFalse(self._release_deploy()["success"])
        BuildRun.objects.all().delete()
        self.assertIn("keinen grünen Build auf main", self._release_deploy()["message"])
        post.assert_not_called()

    def test_open_tasks_keep_the_release_off_prod(self, post, _status):
        Task.objects.create(project=self.project, release=self.release, title="Offen", status="IN_PROGRESS")
        body = self._release_deploy()
        self.assertFalse(body["success"])
        self.assertIn("Prod-Release-Gate blockiert", body["message"])
        post.assert_not_called()

    def test_worker_failure_is_reported_and_nothing_is_recorded(self, post, _status):
        post.return_value = MagicMock(status_code=200, json=MagicMock(return_value={"success": False, "message": "Promotion fehlgeschlagen: denied"}))
        body = self._release_deploy()
        self.assertFalse(body["success"])
        self.assertIn("denied", body["message"])
        self.release.refresh_from_db()
        self.assertEqual(self.release.status, "PLANNED")
        self.assertFalse(ReleaseStageDeployment.objects.filter(release=self.release).exists())

    def test_worker_host_must_be_an_allowed_deploy_host(self, post, _status):
        with override_settings(DEPLOY_ALLOWED_HOSTS=["watchtower"]):
            body = self._release_deploy()
        self.assertFalse(body["success"])
        self.assertIn("nicht als Deploy-Ziel freigegeben", body["message"])
        post.assert_not_called()

    def test_configured_release_target_closes_the_transitional_path(self, post, _status):
        targets = {str(self.prod.pk): {"role": "PROD", "url": "https://deployer.test/prod", "images": {"web": "team/web:staging"}}}
        with override_settings(RELEASE_DEPLOY_TARGETS=json.dumps(targets), RELEASE_DEPLOY_TOKEN="tok"):
            self.assertIn("nur über ein Release", self._stage_button()["message"])
            body = self._release_deploy()
        self.assertFalse(body["success"])
        self.assertNotIn("Übergangsweg", body["message"])
        post.assert_not_called()

    def test_foreign_project_prod_stage_stays_closed(self, post, _status):
        other = Project.objects.create(name="Kundenprojekt")
        stage = ProjectStage.objects.create(project=other, name="prod", stage_type="production")
        body = self._stage_button(other, stage)
        self.assertFalse(body["success"])
        self.assertIn("nur über ein Release", body["message"])
        rel = ProjectRelease.objects.create(project=other, version="1.0", title="X", order=1)
        res = self.client.post(
            f"/api/v1/projects/{other.id}/releases/{rel.id}/deploy",
            data=json.dumps({"stage_id": str(stage.id)}), content_type="application/json",
        ).json()
        self.assertFalse(res["success"])
        self.assertIn("fehlt ein konfigurierter Deploy", res["message"])
        post.assert_not_called()

    def test_application_prod_stage_of_a_foreign_application_stays_closed(self, post, _status):
        app = Application.objects.create(name="Fremde Anwendung")
        stage = ProjectStage.objects.create(application=app, name="Prod", role="PROD", stage_type="production")
        body = self.client.post(f"/api/v1/projects/applications/{app.id}/stages/{stage.id}/deploy", content_type="application/json").json()
        self.assertFalse(body["success"])
        post.assert_not_called()

    def test_prod_role_on_a_non_production_stage_stays_closed(self, post, _status):
        stage = ProjectStage.objects.create(project=self.project, name="Sonderfall", stage_type="custom", role="PROD")
        self.assertFalse(self._stage_button(stage=stage)["success"])
        self.assertFalse(self._release_deploy(stage=stage)["success"])
        post.assert_not_called()

    def test_global_prod_trigger_stays_closed(self, post, _status):
        self.assertFalse(self.client.post("/api/v1/cicd/deploy", content_type="application/json").json()["success"])
        post.assert_not_called()
