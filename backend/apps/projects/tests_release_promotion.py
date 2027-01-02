import hashlib
import json
from contextlib import contextmanager
from io import StringIO
from unittest.mock import patch

import requests

from django.core.management import CommandError, call_command
from config.test_client import ApiReader
from django.test import TestCase, override_settings

from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.services_release_deploy import deploy_release, reconcile_release_deployment
from apps.tasks.models import Task


@contextmanager
def mock_verified_release_targets(*stages):
    """Test setup for release behavior downstream of registry and deploy I/O."""
    targets = {
        str(stage.pk): {"role": stage.role, "url": f"https://deployer.test/{stage.pk}", "images": {"web": "team/web:staging"}}
        for stage in stages
    }
    image_refs = {"web": "registry.test/team/web@sha256:" + "a" * 64}
    with (
        override_settings(
            DEPLOY_ALLOWED_HOSTS=["deployer.test"],
            RELEASE_DEPLOY_TARGETS=json.dumps(targets),
            RELEASE_DEPLOY_TOKEN="test-token",
        ),
        patch("apps.projects.services_release_deploy.resolve_release_images", return_value=(image_refs, image_refs)) as resolve,
        patch("apps.projects.services_release_deploy._trigger_and_confirm", return_value=True),
    ):
        yield resolve


@override_settings(
    WATCHTOWER_API_URL="http://watchtower:8085",
    WATCHTOWER_API_TOKEN="test-token",
    REGISTRY_BASE_URL="http://registry.test",
    REGISTRY_TOKEN="",
    FORGEJO_API_TOKEN="",
    RELEASE_DEPLOY_TOKEN="controller-token",
    DEPLOY_ALLOWED_HOSTS=["watchtower", "deployer.test", "registry.test"],
)
class ReleasePromotionTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        wake = patch("apps.ai_assistant.worker_service.WorkerService.wake")
        wake.start()
        self.addCleanup(wake.stop)
        self.project = Project.objects.create(name="Project", is_self=True)
        self.application = Application.objects.create(name="Application")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.2.3", title="Release")
        self.test_stage = ProjectStage.objects.create(project=self.project, name="Test", stage_type="staging")
        self.prod_stage = ProjectStage.objects.create(project=self.project, name="Prod", stage_type="production")
        self.project_url = f"/api/v1/projects/{self.project.pk}"
        self.app_url = f"/api/v1/projects/applications/{self.application.pk}"

    def deploy(self, stage, *, release=None, owner_url=None, **payload):
        release = release or self.release
        response = self.client.post(
            f"{owner_url or self.project_url}/releases/{release.pk}/deploy",
            {"stage_id": str(stage.pk), **payload},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    @patch("requests.sessions.Session.request")
    def test_project_deploy_rejects_mismatched_target_applications(self, request):
        ProjectApplication.objects.create(project=self.project, application=self.application, is_primary=True)
        other_app = Application.objects.create(name="Other application")
        other_release = ProjectRelease.objects.create(
            project=self.project, application=other_app, version="2.0", title="Other release",
        )
        task = Task.objects.create(release=other_release, title="Approved", status="APPROVED")
        for kind in ("docker", "container", "apex"):
            for role in ("TEST", "PROD"):
                with self.subTest(kind=kind, role=role):
                    stage = ProjectStage.objects.create(
                        project=self.project, application=other_app, name=f"{kind}-{role}", role=role, deploy_kind=kind,
                    )
                    for release, target in ((self.release, stage), (other_release, self.test_stage)):
                        with self.configure(target):
                            response = self.client.post(
                                f"{self.project_url}/releases/{release.pk}/deploy",
                                {"stage_id": str(target.pk), "mark_tasks_done": True}, content_type="application/json",
                            )
                            self.assertEqual(response.status_code, 400, response.content)
                            self.assertIn("Ziel-Anwendung", response.json()["detail"])
                            result = deploy_release(release, target, mark_tasks_done=True)
                            self.assertFalse(result.success)
                            self.assertIn("Ziel-Anwendung", result.message)
                        target.refresh_from_db()
                        self.assertEqual(target.current_release_version, "")
                        self.assertEqual(target.deployed_image, "")
        request.assert_not_called()
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        task.refresh_from_db()
        other_release.refresh_from_db()
        self.assertEqual(task.status, "APPROVED")
        self.assertEqual(other_release.status, "PLANNED")

    def test_matching_effective_application_allows_legacy_and_app_owned_targets(self):
        ProjectApplication.objects.create(project=self.project, application=self.application, is_primary=True)
        app_release = ProjectRelease.objects.create(application=self.application, version="2.0", title="App release")
        app_stage = ProjectStage.objects.create(application=self.application, name="App test", role="TEST")
        with mock_verified_release_targets(self.test_stage, app_stage):
            self.assertTrue(self.deploy(app_stage)["success"])
            self.assertTrue(self.deploy(self.test_stage, release=app_release, owner_url=self.app_url)["success"])
        self.assertEqual(self.release.stage_deployments.get().stage, app_stage)
        self.assertEqual(app_release.stage_deployments.get().stage, self.test_stage)

    @patch("requests.sessions.Session.request")
    def test_direct_service_rejects_targets_without_a_common_owner(self, request):
        other_project = Project.objects.create(name="Other project")
        for owner in ({"project": other_project}, {"application": self.application}, {}):
            with self.subTest(owner=owner):
                stage = ProjectStage.objects.create(name="External test", **owner)
                with self.configure(stage):
                    result = deploy_release(self.release, stage)
                self.assertFalse(result.success)
                self.assertIn("Ziel-Anwendung", result.message)
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        request.assert_not_called()

    @patch("requests.sessions.Session.request")
    def test_reconciliation_rejects_pending_deploy_to_foreign_application(self, request):
        stage = ProjectStage.objects.create(project=self.project, application=self.application, name="Foreign test")
        attempt = ReleaseStageDeployment.objects.create(
            release=self.release, stage=stage, stage_role="TEST", status="PENDING",
            deploy_url=f"https://deployer.test/{stage.pk}",
        )
        from apps.cicd.services import DeployConfigurationError

        with self.configure(stage), self.assertRaisesRegex(DeployConfigurationError, "Ziel-Anwendung"):
            reconcile_release_deployment(attempt)
        request.assert_not_called()
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "PENDING")

    @patch("requests.sessions.Session.request")
    def test_inactive_stages_block_direct_and_release_deploys(self, request):
        app_release = ProjectRelease.objects.create(application=self.application, version="1.0.0", title="Release")
        task = Task.objects.create(release=self.release, title="Approved", status="APPROVED")
        for owner, release, url in (
            ({"project": self.project}, self.release, self.project_url),
            ({"application": self.application}, app_release, self.app_url),
        ):
            for kind in ("docker", "container", "apex"):
                for role in ("TEST", "PROD"):
                    with self.subTest(owner=url, kind=kind, role=role):
                        stage = ProjectStage.objects.create(
                            **owner, name=f"{kind}-{role}", role=role, deploy_kind=kind, is_active=False,
                            portainer_webhook_url="https://deployer.test/test",
                        )
                        with self.configure(stage):
                            direct = self.client.post(f"{url}/stages/{stage.pk}/deploy", content_type="application/json").json()
                            result = self.deploy(stage, release=release, owner_url=url, mark_tasks_done=True)
                        for response in (direct, result):
                            self.assertFalse(response["success"])
                            self.assertIn("inaktiv", response["message"])
                        stage.refresh_from_db()
                        self.assertEqual(stage.current_release_version, "")
                        self.assertEqual(stage.deployed_image, "")
        request.assert_not_called()
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        task.refresh_from_db()
        self.assertEqual(task.status, "APPROVED")

    def test_prod_completes_only_implementation_and_phase_less_tasks(self):
        tasks = [Task.objects.create(
            release=self.release, title=f"Task {phase}", ui_phase=phase,
            status="APPROVED", forgejo_pr_merged=True,
        ) for phase in ("DUMMY", "UMSETZUNG", "")]

        with mock_verified_release_targets(self.test_stage, self.prod_stage):
            self.assertTrue(self.deploy(self.test_stage)["success"])
            self.assertTrue(self.deploy(self.prod_stage)["success"])

        for task in tasks:
            task.refresh_from_db()
        self.assertEqual([task.status for task in tasks], ["APPROVED", "DONE", "DONE"])
        self.assertIsNone(tasks[0].completed_at)

    @patch("requests.sessions.Session.request")
    def test_prod_without_confirmed_test_does_not_promote_or_trigger(self, request):
        result = self.deploy(self.prod_stage, deployed_image="registry.test/team/web:staging")
        self.assertFalse(result["success"])
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        request.assert_not_called()

    @patch("requests.sessions.Session.request")
    def test_unconfigured_release_test_is_not_a_success(self, request):
        stage = ProjectStage.objects.create(project=self.project, name="Hotfix-Test", stage_type="custom")
        result = self.deploy(stage, deployed_image="registry.test/team/web@sha256:" + "a" * 64)
        self.assertFalse(result["success"])
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        request.assert_not_called()

    @patch("requests.sessions.Session.request")
    def test_direct_prod_paths_cannot_trigger(self, request):
        stage = ProjectStage.objects.create(
            application=self.application, name="Prod", role="PROD",
            portainer_webhook_url="http://watchtower:8085/v1/update",
        )
        for path in (
            f"{self.project_url}/stages/{self.prod_stage.pk}/deploy",
            f"{self.app_url}/stages/{stage.pk}/deploy",
            "/api/v1/cicd/deploy",
        ):
            with self.subTest(path=path):
                self.assertFalse(self.client.post(path, content_type="application/json").json()["success"])
        request.assert_not_called()

    def configure(self, *stages, url="https://deployer.test", prod_images=None):
        return override_settings(RELEASE_DEPLOY_TARGETS=json.dumps({
            str(stage.pk): {
                "role": stage.role,
                "url": f"{url}/{stage.pk}",
                "images": prod_images if stage.role == "PROD" and prod_images is not None else {
                    "web": "team/web:staging", "api": "team/api:staging",
                },
            }
            for stage in stages
        }))

    @staticmethod
    def manifest(revision, component):
        return json.dumps({"schemaVersion": 2, "revision": revision, "component": component}).encode()

    def refs(self, revision):
        return {
            component: f"registry.test/team/{component}@sha256:"
            + hashlib.sha256(self.manifest(revision, component)).hexdigest()
            for component in ("web", "api")
        }

    def mock_network(self, revision="old", deploy_status="SUCCEEDED", deploy_code=200):
        def request(*, method, url, **kwargs):
            result = requests.Response()
            result.status_code = 200
            self.assertFalse(kwargs["allow_redirects"])
            if method == "get":
                component = url.split("/")[-3]
                self.assertEqual(url, f"http://registry.test/v2/team/{component}/manifests/staging")
                result.headers["Content-Type"] = "application/vnd.oci.image.manifest.v1+json"
                result._content = self.manifest(revision, component)
            else:
                self.assertEqual(method, "post")
                self.assertEqual(kwargs["headers"], {"Authorization": "Bearer controller-token"})
                self.assertEqual(kwargs["json"]["images"], self.refs(revision))
                self.assertEqual(url, f"https://deployer.test/{kwargs['json']['stage_id']}")
                result.status_code = deploy_code
                payload = kwargs["json"].copy()
                deployed_images = payload.pop("images")
                result._content = json.dumps({
                    **payload, "status": deploy_status, "deployed_images": deployed_images,
                }).encode()
            return result
        return request

    @patch("requests.sessions.Session.request")
    def test_exact_digests_soak_on_normal_or_hotfix_stage_then_prod(self, request):
        hotfix = ProjectStage.objects.create(project=self.project, name="Hotfix-Test", stage_type="custom")
        for stage in (self.test_stage, hotfix):
            with self.subTest(stage=stage.name), self.configure(stage, self.prod_stage):
                release = ProjectRelease.objects.create(project=self.project, version=f"1.{stage.order}.{len(stage.name)}", title="Release")
                request.side_effect = self.mock_network()
                self.assertTrue(self.deploy(stage, release=release, deployed_image="caller-override")["success"])
                self.assertTrue(self.deploy(self.prod_stage, release=release)["success"])
                history = list(release.stage_deployments.order_by("deployed_at"))
                self.assertEqual([row.stage_id for row in history], [stage.pk, self.prod_stage.pk])
                self.assertEqual([row.stage_role for row in history], ["TEST", "PROD"])
                self.assertTrue(all(row.status == "CONFIRMED" for row in history))
                self.assertTrue(all(row.source_image_refs == self.refs("old") for row in history))
                self.assertTrue(all(row.image_refs == self.refs("old") for row in history))

    @patch("requests.sessions.Session.request")
    def test_unavailable_prod_digest_deployer_does_not_fall_back_to_worker(self, request):
        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = self.mock_network()
            self.assertTrue(self.deploy(self.test_stage)["success"])
            request.reset_mock()
            request.side_effect = self.mock_network(deploy_code=503)

            self.assertFalse(self.deploy(self.prod_stage)["success"])
            self.assertEqual(self.release.stage_deployments.get(stage=self.prod_stage).status, "PENDING")
            self.assertEqual([call.kwargs["method"] for call in request.call_args_list], ["get", "get", "post"])
            self.prod_stage.refresh_from_db()
            self.assertEqual(self.prod_stage.current_release_version, "")

    @patch("requests.sessions.Session.request")
    def test_tag_drift_blocks_prod_even_if_caller_submits_the_original_digests(self, request):
        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = self.mock_network()
            self.assertTrue(self.deploy(self.test_stage)["success"])
            request.reset_mock()
            request.side_effect = self.mock_network(revision="new")
            self.assertFalse(self.deploy(self.prod_stage, deployed_image=str(self.refs("old")))["success"])
            self.assertEqual([call.kwargs["method"] for call in request.call_args_list], ["get", "get"])

    @patch("requests.sessions.Session.request")
    def test_component_order_does_not_change_single_arch_identity(self, request):
        prod_images = {"api": "team/api:staging", "web": "team/web:staging"}
        with self.configure(self.test_stage, self.prod_stage, prod_images=prod_images):
            request.side_effect = self.mock_network()
            self.assertTrue(self.deploy(self.test_stage)["success"])
            result = self.deploy(self.prod_stage)
            self.assertTrue(result["success"], result["message"])

    @patch("requests.sessions.Session.request")
    def test_running_deploy_does_not_authorize_app_release(self, request):
        release = ProjectRelease.objects.create(application=self.application, version="1.0.0", title="App patch")
        test = ProjectStage.objects.create(application=self.application, name="Hotfix-Test")
        prod = ProjectStage.objects.create(application=self.application, name="Prod", role="PROD")
        with self.configure(test, prod):
            request.side_effect = self.mock_network(deploy_status="RUNNING", deploy_code=202)
            self.assertFalse(self.deploy(test, release=release, owner_url=self.app_url)["success"])
            self.assertEqual(release.stage_deployments.get().status, "UNVERIFIED")
            request.reset_mock()
            request.side_effect = self.mock_network()
            self.assertFalse(self.deploy(prod, release=release, owner_url=self.app_url)["success"])
            self.assertFalse(any(call.kwargs["method"] == "post" for call in request.call_args_list))
            self.assertTrue(self.deploy(test, release=release, owner_url=self.app_url)["success"])
            self.assertTrue(self.deploy(prod, release=release, owner_url=self.app_url)["success"])

    @patch("requests.sessions.Session.request")
    def test_prod_rejects_unapproved_status_and_approved_unmerged_pr_after_verified_test(self, request):
        task = Task.objects.create(
            project=self.project, release=self.release, title="Pending PR", status="REVIEW", forgejo_pr_number=12,
        )
        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = self.mock_network()
            self.assertTrue(self.deploy(self.test_stage, mark_tasks_done=True)["success"])
            task.refresh_from_db()
            self.assertEqual(task.status, "REVIEW")
            request.reset_mock()
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            task.status = "APPROVED"
            task.save(update_fields=["status"])
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            request.assert_not_called()
            task.forgejo_pr_merged = True
            task.save(update_fields=["forgejo_pr_merged"])
            self.assertTrue(self.deploy(self.prod_stage)["success"])

    @patch("requests.sessions.Session.request")
    def test_denied_effective_deploy_host_is_rejected_before_network(self, request):
        with self.configure(self.test_stage, self.prod_stage, url="https://not-allowed.test"):
            result = self.deploy(self.test_stage)
            self.assertFalse(result["success"])
            self.assertIn("nicht als Deploy-Ziel freigegeben", result["message"])
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            request.assert_not_called()
            self.assertFalse(ReleaseStageDeployment.objects.exists())

    @patch("requests.sessions.Session.request")
    def test_only_confirmed_test_history_of_this_release_counts(self, request):
        other_release = ProjectRelease.objects.create(project=self.project, version="1.2.2", title="Other")
        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = self.mock_network()
            self.assertTrue(self.deploy(self.test_stage, release=other_release)["success"])
            ReleaseStageDeployment.objects.create(
                release=self.release, stage=self.test_stage, deployed_image=self.refs("old")["web"],
            )
            for stage, status in (
                (self.test_stage, "PENDING"), (self.test_stage, "UNVERIFIED"), (self.prod_stage, "CONFIRMED"),
            ):
                ReleaseStageDeployment.objects.create(
                    release=self.release, stage=stage, stage_role=stage.role, status=status,
                    source_image_refs=self.refs("old"), image_refs=self.refs("old"),
                )
            former_prod = ProjectStage.objects.create(project=self.project, name="Former prod", role="PROD")
            ReleaseStageDeployment.objects.create(
                release=self.release, stage=former_prod, stage_role="PROD", status="CONFIRMED",
                source_image_refs=self.refs("old"), image_refs=self.refs("old"),
            )
            ProjectStage.objects.filter(pk=former_prod.pk).update(role="TEST")
            request.reset_mock()
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            self.assertEqual([call.kwargs["method"] for call in request.call_args_list], ["get", "get"])

    @patch("requests.sessions.Session.request")
    def test_confirmed_test_requires_both_immutable_refs_for_every_component(self, request):
        refs = self.refs("old")
        for source_refs, image_refs in (
            ({}, refs),
            (refs, {"web": refs["web"]}),
            (refs, {**refs, "api": "registry.test/team/api:staging"}),
        ):
            ReleaseStageDeployment.objects.create(
                release=self.release, stage=self.test_stage, stage_role="TEST", status="CONFIRMED",
                source_image_refs=source_refs, image_refs=image_refs,
            )
        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = self.mock_network()
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            self.assertEqual([call.kwargs["method"] for call in request.call_args_list], ["get", "get"])

    @patch("requests.sessions.Session.request")
    def test_success_response_without_matching_observed_images_is_not_evidence(self, request):
        def with_wrong_digest(**kwargs):
            result = self.mock_network()(**kwargs)
            if kwargs["method"] == "post":
                payload = result.json()
                payload["deployed_images"]["api"] = self.refs("different")["api"]
                result._content = json.dumps(payload).encode()
            return result

        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = with_wrong_digest
            self.assertFalse(self.deploy(self.test_stage)["success"])
            self.assertEqual(self.release.stage_deployments.get().status, "UNVERIFIED")
            self.test_stage.refresh_from_db()
            self.assertEqual(self.test_stage.current_release_version, "")
            request.reset_mock()
            request.side_effect = self.mock_network()
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            self.assertEqual([call.kwargs["method"] for call in request.call_args_list], ["get", "get"])

    @patch("requests.sessions.Session.request")
    def test_post_pending_requires_exact_assignment_and_images(self, request):
        mismatches = {
            "deployment_id": "999",
            "release_id": str(self.test_stage.pk),
            "stage_id": str(self.test_stage.pk),
            "role": "TEST",
            "images": self.refs("different"),
        }
        network = self.mock_network()
        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = network
            self.assertTrue(self.deploy(self.test_stage)["success"])
            for field, value in [*mismatches.items(), (None, None)]:
                with self.subTest(field=field):
                    def pending(**kwargs):
                        response = network(**kwargs)
                        if kwargs["method"] == "post":
                            payload = {**kwargs["json"], "status": "PENDING"}
                            if field is not None:
                                payload[field] = value
                            response._content = json.dumps(payload).encode()
                        return response

                    request.side_effect = pending
                    self.assertFalse(self.deploy(self.prod_stage)["success"])
                    attempt = self.release.stage_deployments.filter(stage=self.prod_stage).latest("pk")
                    self.assertEqual(attempt.status, "PENDING" if field is None else "UNVERIFIED")
                    self.prod_stage.refresh_from_db()
                    self.assertEqual(self.prod_stage.current_release_version, "")

    @patch("requests.sessions.Session.request")
    def test_prod_repeat_click_reconciles_original_attempt_with_get(self, request):
        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = self.mock_network()
            self.assertTrue(self.deploy(self.test_stage)["success"])
            request.side_effect = self.mock_network(deploy_code=503)
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            attempt = self.release.stage_deployments.get(stage=self.prod_stage, status="PENDING")
            body = request.call_args.kwargs["json"]
            self.assertEqual(body["deployment_id"], str(attempt.pk))
            status_url = f"https://deployer.test/{self.prod_stage.pk}/{attempt.pk}"

            def read_status(*, method, url, **kwargs):
                if url != status_url:
                    return self.mock_network(deploy_code=503)(method=method, url=url, **kwargs)
                self.assertEqual(method, "get")
                self.assertEqual(kwargs["headers"], {"Authorization": "Bearer controller-token"})
                self.assertFalse(kwargs["allow_redirects"])
                response = requests.Response()
                response.status_code = 200
                response._content = json.dumps(evidence).encode()
                return response

            request.side_effect = read_status
            for evidence, success in (
                ({**body, "status": "PENDING"}, False),
                ({**body, "status": "SUCCEEDED", "deployed_images": body["images"]}, True),
            ):
                request.reset_mock()
                result = self.deploy(self.prod_stage)
                self.assertEqual(result["success"], success)
                if success:
                    self.assertEqual(result["release_status"], "DEPLOYED_PROD")
                self.assertEqual(
                    [call.kwargs["method"] for call in request.call_args_list], ["get", "get", "get"],
                )
                self.assertEqual(self.release.stage_deployments.get(stage=self.prod_stage).pk, attempt.pk)

            attempt.refresh_from_db()
            self.assertEqual(attempt.status, "CONFIRMED")
            self.prod_stage.refresh_from_db()
            self.assertEqual(self.prod_stage.current_release_version, self.release.version)
            self.release.refresh_from_db()
            self.assertEqual(self.release.status, "DEPLOYED_PROD")

    @patch("requests.sessions.Session.request")
    def test_pending_prod_attempt_blocks_different_request(self, request):
        other = ProjectRelease.objects.create(project=self.project, version="2.0.0", title="Other")
        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = self.mock_network()
            self.assertTrue(self.deploy(self.test_stage)["success"])
            self.assertTrue(self.deploy(self.test_stage, release=other)["success"])
            request.side_effect = self.mock_network(deploy_code=503)
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            attempt = self.release.stage_deployments.get(stage=self.prod_stage, status="PENDING")

            for field, value in {
                "release_id": other.pk,
                "deploy_url": "https://deployer.test/previous",
                "source_image_refs": self.refs("different"),
                "image_refs": self.refs("different"),
                "mark_tasks_done": True,
            }.items():
                with self.subTest(field=field):
                    pending = ReleaseStageDeployment.objects.filter(pk=attempt.pk)
                    pending.update(**{field: value})
                    request.reset_mock()
                    result = self.deploy(self.prod_stage)
                    self.assertFalse(result["success"])
                    self.assertIn(str(attempt.pk), result["message"])
                    self.assertEqual([call.kwargs["method"] for call in request.call_args_list], ["get", "get"])
                    self.assertEqual(ReleaseStageDeployment.objects.get(stage=self.prod_stage).pk, attempt.pk)
                    pending.update(**{field: getattr(attempt, field)})

    @patch("requests.sessions.Session.request")
    def test_lost_post_response_can_be_reconciled_once_with_get(self, request):
        task = Task.objects.create(project=self.project, release=self.release, title="Task", status="APPROVED")
        network = self.mock_network()
        stored = {}

        def lose_response(**kwargs):
            response = network(**kwargs)
            if kwargs["method"] == "post":
                stored.update(response.json())
                raise requests.ReadTimeout
            return response

        with self.configure(self.test_stage):
            request.side_effect = lose_response
            self.assertFalse(self.deploy(self.test_stage, mark_tasks_done=True)["success"])
            attempt = self.release.stage_deployments.get()
            self.assertEqual(attempt.status, "PENDING")
            task.refresh_from_db()
            self.assertEqual(task.status, "APPROVED")
            request.reset_mock()

            def read_status(*, method, url, **kwargs):
                self.assertEqual(method, "get")
                self.assertEqual(url, f"https://deployer.test/{self.test_stage.pk}/{attempt.pk}")
                self.assertEqual(kwargs["headers"], {"Authorization": "Bearer controller-token"})
                self.assertFalse(kwargs["allow_redirects"])
                response = requests.Response()
                response.status_code = 200
                response._content = json.dumps(stored).encode()
                return response

            request.side_effect = read_status
            for field, value in {
                "deployment_id": "999",
                "release_id": str(self.test_stage.pk),
                "stage_id": str(self.prod_stage.pk),
                "role": "PROD",
                "deployed_images": self.refs("different"),
            }.items():
                with self.subTest(field=field), patch.dict(stored, {field: value}):
                    with self.assertRaises(CommandError):
                        call_command("reconcile_release_deployment", attempt.pk, stdout=StringIO())
                attempt.refresh_from_db()
                self.assertEqual(attempt.status, "PENDING")
            with patch.dict(stored, {"status": "PENDING", "images": stored["deployed_images"]}):
                call_command("reconcile_release_deployment", attempt.pk, stdout=StringIO())
            attempt.refresh_from_db()
            self.assertEqual(attempt.status, "PENDING")

            for settings in ({"DEPLOY_ALLOWED_HOSTS": []}, {"RELEASE_DEPLOY_TOKEN": ""}):
                request.reset_mock()
                with override_settings(**settings), self.assertRaises(CommandError):
                    call_command("reconcile_release_deployment", attempt.pk, stdout=StringIO())
                request.assert_not_called()
            confirmed_at = None

            def overlapping_confirmation(**kwargs):
                nonlocal confirmed_at
                request.side_effect = read_status
                call_command("reconcile_release_deployment", attempt.pk, stdout=StringIO())
                attempt.refresh_from_db()
                confirmed_at = attempt.deployed_at
                return read_status(**kwargs)

            request.side_effect = overlapping_confirmation
            call_command("reconcile_release_deployment", attempt.pk, stdout=StringIO())
            attempt.refresh_from_db()
            self.assertEqual(attempt.status, "CONFIRMED")
            self.assertEqual(attempt.deployed_at, confirmed_at)
            call_command("reconcile_release_deployment", attempt.pk, stdout=StringIO())
            attempt.refresh_from_db()
            self.assertEqual(attempt.deployed_at, confirmed_at)
            self.assertEqual(request.call_count, 2)

        self.assertEqual(self.release.stage_deployments.get().pk, attempt.pk)
        self.test_stage.refresh_from_db()
        self.assertEqual(self.test_stage.current_release_version, self.release.version)
        task.refresh_from_db()
        self.assertEqual(task.status, "DONE")

    @patch("requests.sessions.Session.request")
    def test_confirmation_cannot_overwrite_stage_when_newer_attempt_wins(self, request):
        network = self.mock_network()
        stored = {}
        newer = ProjectRelease.objects.create(project=self.project, version="2.0.0", title="Newer")

        def lose_response(**kwargs):
            response = network(**kwargs)
            if kwargs["method"] == "post":
                stored.update(response.json())
                raise requests.ConnectionError
            return response

        with self.configure(self.test_stage):
            request.side_effect = lose_response
            self.assertFalse(self.deploy(self.test_stage)["success"])
            attempt = self.release.stage_deployments.get()

            def confirm_newer_during_status_read(**kwargs):
                self.assertEqual(kwargs["method"], "get")
                request.side_effect = network
                self.assertTrue(self.deploy(self.test_stage, release=newer)["success"])
                response = requests.Response()
                response.status_code = 200
                response._content = json.dumps(stored).encode()
                return response

            request.side_effect = confirm_newer_during_status_read
            with self.assertRaises(CommandError):
                call_command("reconcile_release_deployment", attempt.pk, stdout=StringIO())
        self.test_stage.refresh_from_db()
        self.assertEqual(self.test_stage.current_release_version, newer.version)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "PENDING")

    @override_settings(
        DEPLOY_ALLOWED_HOSTS=["watchtower", "worker.test"],
        TEST_DEPLOY_TRIGGER_URLS=["http://watchtower:8085/v1/update"],
        REGISTRY_BASE_URL="http://registry.test:3030",
        REGISTRY_NAMESPACE="team",
    )
    @patch.dict("os.environ", {"WORKER_HOST": "worker.test"})
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True})
    @patch("apps.cicd.services.requests.post")
    def test_staging_worker_runs_test_without_evidence_and_central_url_stays_blocked(self, post, worker_status):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"success": True, "message": "Staging aktualisiert."}
        response = self.client.post(f"{self.project_url}/stages/{self.test_stage.pk}/deploy", content_type="application/json")
        self.assertTrue(response.json()["success"])
        self.assertFalse(self.deploy(self.test_stage, deployed_image="caller-ref")["success"])
        attempt = self.release.stage_deployments.get()
        self.assertEqual(attempt.status, "UNVERIFIED")
        self.assertEqual(attempt.image_refs, {})
        self.assertEqual(attempt.deployed_image, "")
        self.assertEqual(post.call_count, 2)
        self.assertTrue(all(call.args[0].endswith("/staging/deploy") for call in post.call_args_list))

        self.test_stage.portainer_webhook_url = "http://watchtower:8085/v1/update"
        self.test_stage.save(update_fields=["portainer_webhook_url"])
        post.reset_mock()
        self.assertFalse(self.client.post(f"{self.project_url}/stages/{self.test_stage.pk}/deploy", content_type="application/json").json()["success"])
        self.assertFalse(self.deploy(self.test_stage)["success"])
        post.assert_not_called()

    def multiarch_registry(self, *, index_changed=False, wrong_child=False):
        index_type = "application/vnd.oci.image.index.v1+json"
        image_type = "application/vnd.oci.image.manifest.v1+json"
        images = {
            arch: self.manifest(arch, "web") for arch in ("amd64", "arm64")
        }
        digests = {arch: f"sha256:{hashlib.sha256(body).hexdigest()}" for arch, body in images.items()}
        index = {
            "schemaVersion": 2,
            "manifests": [
                {"mediaType": image_type, "digest": digest, "platform": {"os": "linux", "architecture": arch}}
                for arch, digest in digests.items()
            ],
        }
        targets = {
            str(stage.pk): {
                "role": stage.role, "url": f"https://deployer.test/{stage.pk}",
                "images": {"web": "team/web:staging"}, "platform": f"linux/{arch}",
            }
            for stage, arch in ((self.test_stage, "amd64"), (self.prod_stage, "arm64"))
        }

        def request_manifest_or_deploy(*, method, url, **kwargs):
            response = requests.Response()
            response.status_code = 200
            if method == "post":
                payload = kwargs["json"].copy()
                refs = payload.pop("images")
                platform = targets[payload["stage_id"]]["platform"]
                self.assertEqual(refs, {"web": f"registry.test/team/web@{digests[platform.split('/')[1]]}"})
                response._content = json.dumps({**payload, "deployed_images": refs, "status": "SUCCEEDED"}).encode()
            elif url.endswith("/staging"):
                response.headers["Content-Type"] = index_type
                served_index = {**index, "annotations": {"org.opencontainers.image.revision": "new"}} if index_changed else index
                response._content = json.dumps(served_index).encode()
            else:
                digest = url.rsplit("/", 1)[1]
                response.headers["Content-Type"] = image_type
                response._content = next(images[arch] for arch, value in digests.items() if value == digest)
                if wrong_child:
                    response._content = images["amd64"]
            return response

        index_ref = "registry.test/team/web@sha256:" + hashlib.sha256(json.dumps(index).encode()).hexdigest()
        return targets, request_manifest_or_deploy, index_ref, digests

    @patch("requests.sessions.Session.request")
    def test_same_multiarch_index_allows_amd64_test_then_arm64_prod(self, request):
        targets, request.side_effect, index_ref, digests = self.multiarch_registry()
        with override_settings(RELEASE_DEPLOY_TARGETS=json.dumps(targets)):
            self.assertTrue(self.deploy(self.test_stage)["success"])
            result = self.deploy(self.prod_stage)
            self.assertTrue(result["success"], result["message"])
        listed = self.client.get(f"{self.project_url}/releases/").json()
        history = listed[0]["stage_deployments"]
        self.assertEqual([row["stage_role"] for row in history], ["PROD", "TEST"])
        self.assertEqual([row["status"] for row in history], ["CONFIRMED", "CONFIRMED"])
        self.assertEqual([row["source_image_refs"] for row in history], [{"web": index_ref}] * 2)
        self.assertEqual(
            [row["image_refs"] for row in history],
            [{"web": f"registry.test/team/web@{digests[arch]}"} for arch in ("arm64", "amd64")],
        )

    @patch("requests.sessions.Session.request")
    def test_changed_multiarch_index_blocks_prod_with_unchanged_variants(self, request):
        targets, request.side_effect, _, _ = self.multiarch_registry()
        with override_settings(RELEASE_DEPLOY_TARGETS=json.dumps(targets)):
            self.assertTrue(self.deploy(self.test_stage)["success"])
            request.reset_mock()
            _, request.side_effect, _, _ = self.multiarch_registry(index_changed=True)
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            self.assertEqual([call.kwargs["method"] for call in request.call_args_list], ["get", "get"])
        self.assertEqual(self.release.stage_deployments.count(), 1)

    @patch("requests.sessions.Session.request")
    def test_child_manifest_must_match_digest_from_index(self, request):
        targets, request.side_effect, _, _ = self.multiarch_registry(wrong_child=True)
        targets[str(self.test_stage.pk)]["platform"] = "linux/arm64"
        with override_settings(RELEASE_DEPLOY_TARGETS=json.dumps(targets)):
            result = self.deploy(self.test_stage)
        self.assertFalse(result["success"])
        self.assertIn("abweichenden Digest", result["message"])
        self.assertEqual([call.kwargs["method"] for call in request.call_args_list], ["get", "get"])
        self.assertFalse(self.release.stage_deployments.exists())

    @patch("requests.sessions.Session.request")
    def test_rechecks_task_status_after_registry_resolution(self, request):
        task = Task.objects.create(project=self.project, release=self.release, title="Task", status="APPROVED")

        def task_changed(**kwargs):
            if kwargs["method"] == "get":
                Task.objects.filter(pk=task.pk).update(status="REVIEW")
            return self.mock_network()(**kwargs)

        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = self.mock_network()
            self.assertTrue(self.deploy(self.test_stage)["success"])
            request.reset_mock()
            request.side_effect = task_changed
            self.assertFalse(self.deploy(self.prod_stage)["success"])
            self.assertEqual([call.kwargs["method"] for call in request.call_args_list], ["get", "get"])

    @override_settings(DEPLOY_ALLOWED_HOSTS=["deployer.test"])
    @patch.dict("os.environ", {"WORKER_HOST": "worker.test"})
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    def test_disallowed_worker_host_cannot_deploy_or_initialize_settings(self, worker_status):
        from apps.system_settings.models import SystemSettings

        SystemSettings.objects.all().delete()
        self.assertFalse(self.deploy(self.test_stage)["success"])
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        self.assertFalse(SystemSettings.objects.exists())
        worker_status.assert_not_called()

    @patch("requests.sessions.Session.request")
    def test_digest_deploy_records_only_merged_tasks_in_covered_task_ids(self, request):
        from apps.tasks.delivery import delivery_state

        merged = Task.objects.create(
            project=self.project, release=self.release, title="Gemergt", status="APPROVED", forgejo_pr_merged=True,
        )
        unmerged = Task.objects.create(
            project=self.project, release=self.release, title="Offen", status="IN_PROGRESS", forgejo_pr_merged=False,
        )
        with self.configure(self.test_stage, self.prod_stage):
            request.side_effect = self.mock_network()
            self.assertTrue(self.deploy(self.test_stage)["success"])
            test_dep = ReleaseStageDeployment.objects.get(release=self.release, stage=self.test_stage)
            self.assertEqual(test_dep.covered_task_ids, [str(merged.pk)])
            self.assertEqual(delivery_state(Task.objects.select_related("release").get(pk=merged.pk))["test"]["state"], "CONFIRMED")
            self.assertEqual(delivery_state(Task.objects.select_related("release").get(pk=unmerged.pk))["test"]["state"], "NONE")

            # Nach dem Test-Deploy gemergt -> STALE auf Test, nach erneutem Test- + Prod-Deploy enthalten
            Task.objects.filter(pk=unmerged.pk).update(forgejo_pr_merged=True, status="APPROVED")
            self.assertEqual(delivery_state(Task.objects.select_related("release").get(pk=unmerged.pk))["test"]["state"], "STALE")
            self.assertTrue(self.deploy(self.prod_stage)["success"])
            prod_dep = ReleaseStageDeployment.objects.get(release=self.release, stage=self.prod_stage)
            self.assertEqual(prod_dep.covered_task_ids, sorted([str(merged.pk), str(unmerged.pk)]))
