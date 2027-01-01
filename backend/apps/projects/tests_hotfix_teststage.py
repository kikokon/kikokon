"""TW-126: Ein Hotfix rollt sein eigenes Image auf die Test-Stage aus; danach geht sie zurück auf main."""
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.cicd.models import BuildRun
from apps.projects.models import Project, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.services_release_deploy import reset_test_stage_after_hotfix
from apps.projects.tests_release_promotion import mock_verified_release_targets
from apps.tasks.models import Task

WORKER_HOST = "192.0.2.183"
HOTFIX_TAG = "hotfix-1.4.1-0123456789ab"
IMAGE = f"192.0.2.221:3030/team/ai-taskmanager-backend:{HOTFIX_TAG}"


def _ok(deployed_images=None):
    resp = MagicMock()
    resp.status_code = 200
    body = {"success": True, "message": "Staging aktualisiert"}
    if deployed_images is not None:
        body["deployed_images"] = deployed_images
    resp.json.return_value = body
    return resp


def _running(tag):
    return {
        "backend": f"192.0.2.221:3030/team/ai-taskmanager-backend:{tag}",
        "frontend": f"192.0.2.221:3030/team/ai-taskmanager-frontend:{tag}",
    }


@override_settings(
    DEPLOY_ALLOWED_HOSTS=[WORKER_HOST, "deployer.test"], RELEASE_DEPLOY_TARGETS="{}", RELEASE_DEPLOY_TOKEN="",
    REGISTRY_BASE_URL="http://192.0.2.221:3030", REGISTRY_NAMESPACE="team", WORKER_HOST=WORKER_HOST,
)
@patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True})
@patch("apps.cicd.services.requests.post")
class HotfixTestStageTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="ThreadWeaver", is_self=True)
        self.stage = ProjectStage.objects.create(project=self.project, name="worker-teststage", stage_type="staging")
        self.prod = ProjectStage.objects.create(project=self.project, name="raspberry-pi", stage_type="production")
        self.hotfix = ProjectRelease.objects.create(
            project=self.project, version="1.4.1", title="Hotfix", release_kind="HOTFIX", target_branch="hotfix/1.4.1", order=1,
        )
        self.main = ProjectRelease.objects.create(project=self.project, version="1.5.0", title="Winter", order=2)
        Task.objects.create(project=self.project, release=self.hotfix, title="Fix", status="DONE")

    def _deploy(self, release, stage=None):
        res = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{release.id}/deploy",
            data=json.dumps({"stage_id": str((stage or self.stage).id)}), content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def test_hotfix_release_rolls_out_its_own_image_tag(self, post, _status):
        BuildRun.objects.create(project=self.project, commit_sha="a" * 40, branch="hotfix/1.4.1", status="SUCCESS", image_tag=IMAGE)
        post.return_value = _ok(_running(HOTFIX_TAG))
        self._deploy(self.hotfix)
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith("/staging/deploy"))
        self.assertEqual(post.call_args.kwargs["json"], {"registry_prefix": "192.0.2.221:3030/team", "image_tag": HOTFIX_TAG})
        attempt = ReleaseStageDeployment.objects.get(release=self.hotfix)
        self.assertEqual((attempt.status, attempt.deployed_image), (ReleaseStageDeployment.Status.UNVERIFIED, HOTFIX_TAG))

    def test_hotfix_test_is_not_booked_when_the_worker_does_not_prove_the_running_image(self, post, _status):
        """TW-172: Alte Worker-Routen zogen :staging und meldeten trotzdem Erfolg – das gab Prod frei."""
        BuildRun.objects.create(project=self.project, commit_sha="a" * 40, branch="hotfix/1.4.1", status="SUCCESS", image_tag=IMAGE)
        cases = {
            "ohne Angabe": (_ok(), "nicht gemeldet, welches Image"),
            "falsches Image": (_ok(_running("staging")), "läuft nicht das Hotfix-Image"),
            "ein Container fehlt": (_ok({**_running(HOTFIX_TAG), "frontend": ""}), "frontend: kein Container"),
        }
        for name, (response, reason) in cases.items():
            with self.subTest(name):
                post.return_value = response
                data = self._deploy(self.hotfix)
                self.assertFalse(data["success"])
                self.assertIn(reason, data["message"])
                self.assertIn("Prod bleibt gesperrt", data["message"])
                self.assertFalse(
                    ReleaseStageDeployment.objects.filter(release=self.hotfix, stage_role="TEST").exclude(deployed_image="").exists()
                )
        gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}/gate").json()
        prod = next(s for s in gate["stages"] if s["stage_id"] == str(self.prod.pk))
        self.assertFalse(prod["allowed"])
        self.assertIn("Test vor Prod", prod["reason"])

    def test_main_release_still_rolls_out_staging(self, post, _status):
        post.return_value = _ok()
        self._deploy(self.main)
        self.assertEqual(post.call_args.kwargs["json"], {"registry_prefix": "192.0.2.221:3030/team"})

    def test_hotfix_without_a_green_build_is_refused_with_the_reason(self, post, _status):
        BuildRun.objects.create(project=self.project, commit_sha="a" * 40, branch="hotfix/1.4.1", status="FAILED", image_tag=IMAGE)
        BuildRun.objects.create(project=self.project, commit_sha="b" * 40, branch="main", status="SUCCESS", image_tag="x/ai-taskmanager-backend:staging")
        data = self._deploy(self.hotfix)
        self.assertFalse(data["success"])
        self.assertIn("noch kein grün gebautes Image", data["message"])
        post.assert_not_called()
        gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}/gate").json()
        stage = next(s for s in gate["stages"] if s["stage_id"] == str(self.stage.pk))
        self.assertFalse(stage["allowed"])
        self.assertIn("noch kein grün gebautes Image", stage["reason"])

    def test_shared_test_stage_goes_back_to_main_after_the_hotfix_is_on_prod(self, post, _status):
        ReleaseStageDeployment.objects.create(
            release=self.hotfix, stage=self.stage, stage_role="TEST",
            status=ReleaseStageDeployment.Status.UNVERIFIED, deployed_image=HOTFIX_TAG,
        )
        ProjectStage.objects.filter(pk=self.stage.pk).update(current_release_version="1.4.1")
        post.return_value = _ok()
        note = reset_test_stage_after_hotfix(self.hotfix)
        self.assertIn("wieder auf dem Stand von main", note)
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs["json"], {"registry_prefix": "192.0.2.221:3030/team"})  # :staging
        self.stage.refresh_from_db()
        self.assertEqual(self.stage.current_release_version, "")

    def test_dedicated_hotfix_stage_and_main_releases_are_not_reset(self, post, _status):
        own = ProjectStage.objects.create(project=self.project, name="hotfix-stage", stage_type="custom")
        ReleaseStageDeployment.objects.create(
            release=self.hotfix, stage=own, stage_role="TEST",
            status=ReleaseStageDeployment.Status.CONFIRMED, deployed_image=HOTFIX_TAG,
        )
        self.assertEqual(reset_test_stage_after_hotfix(self.hotfix), "")
        ReleaseStageDeployment.objects.create(
            release=self.main, stage=self.stage, stage_role="TEST",
            status=ReleaseStageDeployment.Status.UNVERIFIED, deployed_image="staging",
        )
        self.assertEqual(reset_test_stage_after_hotfix(self.main), "")
        post.assert_not_called()

    def test_inactive_shared_test_stage_is_not_reset_after_hotfix(self, post, _status):
        deployment = ReleaseStageDeployment.objects.create(
            release=self.hotfix, stage=self.stage, stage_role="TEST",
            status=ReleaseStageDeployment.Status.UNVERIFIED, deployed_image=HOTFIX_TAG,
        )
        ProjectStage.objects.filter(pk=self.stage.pk).update(
            is_active=False, current_release_version=self.hotfix.version, deployed_image=HOTFIX_TAG,
        )
        self.assertEqual(reset_test_stage_after_hotfix(self.hotfix), "")
        post.assert_not_called()
        self.stage.refresh_from_db()
        self.assertEqual(self.stage.current_release_version, self.hotfix.version)
        self.assertEqual(self.stage.deployed_image, HOTFIX_TAG)
        self.assertTrue(ReleaseStageDeployment.objects.filter(pk=deployment.pk).exists())

    def test_failed_reset_is_reported_and_does_not_raise(self, post, _status):
        ReleaseStageDeployment.objects.create(
            release=self.hotfix, stage=self.stage, stage_role="TEST",
            status=ReleaseStageDeployment.Status.UNVERIFIED, deployed_image=HOTFIX_TAG,
        )
        post.side_effect = RuntimeError("Worker schläft")
        note = reset_test_stage_after_hotfix(self.hotfix)
        self.assertIn("ließ sich nicht auf main zurücksetzen", note)

    def test_prod_promote_of_a_hotfix_needs_a_prior_confirmed_test_and_then_resets_the_stage(self, post, _status):
        """C2 gilt auch für den Hotfix: ohne bestätigtes Testdeployment kein Prod."""
        allow_worker = override_settings(DEPLOY_ALLOWED_HOSTS=["deployer.test", WORKER_HOST])
        with mock_verified_release_targets(self.stage, self.prod), allow_worker:
            first = self._deploy(self.hotfix, self.prod)
            self.assertFalse(first["success"])
            self.assertIn("fehlt ein bestätigtes Test-Deployment", first["message"])
            self.assertTrue(self._deploy(self.hotfix, self.stage)["success"])
            ReleaseStageDeployment.objects.filter(release=self.hotfix, stage=self.stage).update(deployed_image=HOTFIX_TAG)
            post.return_value = _ok()
            done = self._deploy(self.hotfix, self.prod)
        self.assertTrue(done["success"], done)
        self.hotfix.refresh_from_db()
        self.assertEqual(self.hotfix.status, "DEPLOYED_PROD")
        # Die Stage hat hier ein eigenes Deploy-Ziel und zählt trotzdem als die normale Test-Stage
        self.assertIn("wieder auf dem Stand von main", done["message"])


    # -- Übergangsweg: Hotfix auf Prod ohne Deploy-Ziel (Variante A) ---------------------------

    def _tested_hotfix(self):
        BuildRun.objects.create(project=self.project, commit_sha="a" * 40, branch="hotfix/1.4.1", status="SUCCESS", image_tag=IMAGE)
        ReleaseStageDeployment.objects.create(
            release=self.hotfix, stage=self.stage, stage_role="TEST",
            status=ReleaseStageDeployment.Status.UNVERIFIED, deployed_image=HOTFIX_TAG,
        )

    def test_tested_hotfix_image_is_promoted_to_prod_and_the_test_stage_reset(self, post, _status):
        self._tested_hotfix()
        _status.return_value = {"is_awake": True, "agent_commit": "b" * 40}
        post.return_value = _ok()
        data = self._deploy(self.hotfix, self.prod)
        self.assertTrue(data["success"], data)
        self.assertIn("Übergangsweg ohne Digest-Nachweis", data["message"])
        self.assertIn("wieder auf dem Stand von main", data["message"])
        self.assertIn("Worker bleibt auf " + "b" * 40 + ", weil Hotfix", data["message"])
        promote, reset = post.call_args_list
        self.assertTrue(promote.args[0].endswith("/registry/promote"))
        self.assertEqual(
            (promote.kwargs["json"]["source_tag"], promote.kwargs["json"]["target_tags"]), (HOTFIX_TAG, ["latest", "prod"])
        )
        self.assertTrue(reset.args[0].endswith("/staging/deploy"))
        self.assertNotIn("image_tag", reset.kwargs["json"])
        self.hotfix.refresh_from_db()
        self.prod.refresh_from_db()
        self.assertEqual((self.hotfix.status, self.hotfix.prod_commit_sha), ("DEPLOYED_PROD", "a" * 40))
        self.assertEqual(self.prod.current_release_version, "1.4.1")
        attempt = ReleaseStageDeployment.objects.get(release=self.hotfix, stage=self.prod)
        self.assertEqual((attempt.status, attempt.deployed_image), (ReleaseStageDeployment.Status.UNVERIFIED, HOTFIX_TAG))
        self.assertIn("weil Hotfix", attempt.worker_update["message"])

    def test_hotfix_image_that_was_not_on_a_test_stage_does_not_reach_prod(self, post, _status):
        BuildRun.objects.create(project=self.project, commit_sha="a" * 40, branch="hotfix/1.4.1", status="SUCCESS", image_tag=IMAGE)
        ReleaseStageDeployment.objects.create(
            release=self.hotfix, stage=self.stage, stage_role="TEST",
            status=ReleaseStageDeployment.Status.UNVERIFIED, deployed_image="hotfix-1.4.1-aelteresimage",
        )
        data = self._deploy(self.hotfix, self.prod)
        self.assertFalse(data["success"])
        self.assertIn("noch nicht auf einer Test-Stage ausgerollt", data["message"])
        post.assert_not_called()
        gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}/gate").json()
        prod = next(s for s in gate["stages"] if s["stage_id"] == str(self.prod.pk))
        self.assertFalse(prod["allowed"])
        self.assertIn("Test vor Prod", prod["reason"])

    def test_gate_allows_the_tested_hotfix_and_names_the_transitional_way(self, post, _status):
        self._tested_hotfix()
        gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}/gate").json()
        prod = next(s for s in gate["stages"] if s["stage_id"] == str(self.prod.pk))
        self.assertTrue(prod["allowed"], prod)
        self.assertIn("Übergangsweg ohne Digest-Nachweis", prod["note"])
        post.assert_not_called()

    def test_main_release_still_cannot_use_the_release_deploy_for_prod_without_a_target(self, post, _status):
        self.hotfix.delete()  # ein offener Hotfix sperrt main ohnehin (TW-172); hier geht es um das Deploy-Ziel
        Task.objects.create(project=self.project, release=self.main, title="Fertig", status="DONE")
        data = self._deploy(self.main, self.prod)
        self.assertFalse(data["success"])
        # TW-175: Releases von main gehen über den Übergangsweg am Release – aber nur mit grünem main-Build
        self.assertIn("keinen grünen Build auf main", data["message"])
        post.assert_not_called()

    def test_open_tasks_and_failed_promotion_keep_the_hotfix_off_prod(self, post, _status):
        self._tested_hotfix()
        open_task = Task.objects.create(project=self.project, release=self.hotfix, title="Offen", status="IN_PROGRESS")
        self.assertIn("Prod-Release-Gate blockiert", self._deploy(self.hotfix, self.prod)["message"])
        open_task.delete()
        failed = MagicMock(status_code=200, json=MagicMock(return_value={"success": False, "message": "denied"}))
        post.return_value = failed
        data = self._deploy(self.hotfix, self.prod)
        self.assertFalse(data["success"])
        self.hotfix.refresh_from_db()
        self.assertEqual(self.hotfix.status, "PLANNED")
        self.assertEqual(post.call_count, 1)  # kein Zurücksetzen der Test-Stage ohne Prod-Deploy
