"""TW-172: Absicherungen aus dem ersten Hotfix-Probelauf (1.0.1).

- Der vermerkte Prod-Stand wird mit dem laufenden Build verglichen (Übergangsweg pflegt ihn nicht).
- main darf nicht auf Prod, solange ein Hotfix angelegt, aber nicht ausgerollt ist.
- Ein Hotfix-Rollout überschreibt keinen Prod-Stand, der sich seit dem Abzweigen geändert hat.
- Die Nachschritte des Prod-Rollouts überleben einen Neustart mittendrin.
"""
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.cicd.models import BuildRun
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.services_backmerge import project_block_message
from apps.projects.services_release_deploy import AFTERCARE_KEY, resume_hotfix_aftercare, transitional_hotfix_prod_block_reason
from apps.projects.tests_hotfix_release import FORGEJO, FakeForgejo
from apps.tasks.models import Task

RECORDED = "a" * 40
RUNNING = "c" * 40
HOTFIX_SHA = "d" * 40
TAG = "hotfix-1.4.1-dddddddddddd"


def _ok(body):
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = body
    return resp


class HotfixDeletionHintTests(TestCase):
    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="TW")
        self.hotfix = ProjectRelease.objects.create(
            project=self.project, version="1.4.1", title="Hotfix", release_kind="HOTFIX",
            target_branch="hotfix/1.4.1",
        )
        self.url = f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}"

    def _assert_deletion_blocked(self, reason):
        message = project_block_message(self.project.id)
        self.assertIn("Bitte zuerst den Hotfix ausrollen.", message)
        self.assertNotIn("oder das Hotfix-Release löschen", message)
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertIn(reason, response.json()["detail"])
        self.assertIn(response.json()["detail"], message)

    def test_unused_hotfix_can_be_deleted_to_unlock_main(self):
        Task.objects.create(project=self.project, release=self.hotfix, title="Fix", status="REVIEW")
        self.assertIn("oder das Hotfix-Release löschen", project_block_message(self.project.id))
        self.assertEqual(self.client.delete(self.url).status_code, 200)
        self.assertIsNone(project_block_message(self.project.id))

    def test_deployment_attempts_prevent_deletion_hint_even_with_planned_status(self):
        stage = ProjectStage.objects.create(project=self.project, name="Test")
        for status in ReleaseStageDeployment.Status.values:
            with self.subTest(status=status):
                deployment = ReleaseStageDeployment.objects.create(release=self.hotfix, stage=stage, status=status)
                self._assert_deletion_blocked("Deployment-Nachweise")
                deployment.delete()

    def test_legacy_test_deployment_prevents_deletion_hint(self):
        self.hotfix.deployed_test_at = timezone.now()
        self.hotfix.save(update_fields=["deployed_test_at"])
        self._assert_deletion_blocked("Deployment-Nachweise")

    def test_derived_release_prevents_deletion_hint(self):
        ProjectRelease.objects.create(project=self.project, version="1.5.0", title="Folgerelease", base_release=self.hotfix)
        self._assert_deletion_blocked("Basis eines anderen Releases")

    def test_done_task_prevents_deletion_hint(self):
        Task.objects.create(project=self.project, release=self.hotfix, title="Fix", status="DONE")
        self._assert_deletion_blocked("Erledigte Tasks (DONE)")


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok", INSTANCE_MODE="raspberry-pi")
class StaleProdStateTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="TW", is_self=True, git_url=f"{FORGEJO}/team/tw.git", repo_path="/home/runner/tw")
        self.base = ProjectRelease.objects.create(
            project=self.project, version="1.4.0", title="Herbst", status="DEPLOYED_PROD",
            deployed_prod_at=timezone.now(), prod_commit_sha=RECORDED,
        )
        self.url = f"/api/v1/projects/{self.project.id}/hotfix-release"

    def _create(self, **body):
        forgejo = FakeForgejo()
        with patch("apps.projects.services_hotfix.requests") as req:
            req.RequestException = Exception
            req.get.side_effect = forgejo.get
            req.post.side_effect = forgejo.post
            res = self.client.post(self.url, data=json.dumps({"version": "1.4.1", **body}), content_type="application/json")
        return res, forgejo

    def test_preview_and_create_refuse_a_stale_recorded_prod_state(self):
        with patch.dict("os.environ", {"CI_COMMIT_SHA": RUNNING}):
            preview = self.client.get(self.url).json()
            self.assertTrue(preview["stale"])
            self.assertEqual(preview["running_commit"], RUNNING)
            self.assertIn("Auf Prod läuft ccccccc, vermerkt ist aaaaaaa", preview["stale_message"])
            res, forgejo = self._create()
        self.assertEqual(res.status_code, 409)
        self.assertIn("älteren Stand zurücksetzen", res.json()["detail"])
        self.assertEqual(forgejo.created, [])
        self.assertFalse(ProjectRelease.objects.filter(version="1.4.1").exists())

    def test_on_request_the_hotfix_branches_from_the_running_build(self):
        with patch.dict("os.environ", {"CI_COMMIT_SHA": RUNNING}):
            res, forgejo = self._create(use_running_commit=True)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(forgejo.created, [{"new_branch_name": "hotfix/1.4.1", "old_ref_name": RUNNING}])

    def test_matching_or_unknown_running_state_changes_nothing(self):
        for env, mode in (({"CI_COMMIT_SHA": RECORDED}, "raspberry-pi"), ({"CI_COMMIT_SHA": RUNNING}, "staging"), ({"CI_COMMIT_SHA": ""}, "raspberry-pi")):
            with self.subTest(env=env, mode=mode), patch.dict("os.environ", env), self.settings(INSTANCE_MODE=mode):
                self.assertFalse(self.client.get(self.url).json()["stale"])
        for profile, stage in (("heimserver", "staging"), ("heimserver", "test"), ("entwicklung", "produktion"), ("organisation", "produktion")):
            with self.subTest(profile=profile, stage=stage), \
                 patch.dict("os.environ", {"CI_COMMIT_SHA": RUNNING}), \
                 self.settings(KIKOKON_PROFILE=profile, KIKOKON_STAGE=stage, KIKOKON_API_TOKEN="tok"):
                res = self.client.get(self.url, headers={"Authorization": "Bearer tok"})
                self.assertEqual(res.status_code, 200)
                self.assertFalse(res.json()["stale"])
        with patch.dict("os.environ", {"CI_COMMIT_SHA": RECORDED}):
            res, forgejo = self._create()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(forgejo.created[0]["old_ref_name"], RECORDED)

    def test_foreign_application_uses_its_recorded_commit_even_on_prod(self):
        self.project.is_self = False
        self.project.save(update_fields=["is_self"])
        app = Application.objects.create(name="Fremdanwendung")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        self.base.application = app
        self.base.save(update_fields=["application"])
        owner = Project.objects.create(name="ThreadWeaver", is_self=True)
        own_app = Application.objects.create(name="ThreadWeaver")
        ProjectApplication.objects.create(project=owner, application=own_app, is_primary=True)
        ProjectApplication.objects.create(project=owner, application=app)

        with patch.dict("os.environ", {"CI_COMMIT_SHA": RUNNING}):
            preview = self.client.get(self.url).json()
            self.assertFalse(preview["stale"])
            self.assertEqual(preview["running_commit"], "")
            self.assertEqual(preview["prod_commit_sha"], RECORDED)
            res, forgejo = self._create(use_running_commit=True)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(forgejo.created[0]["old_ref_name"], RECORDED)

    def test_foreign_legacy_project_requires_its_own_commit_if_missing(self):
        self.project.is_self = False
        self.project.save(update_fields=["is_self"])
        self.base.prod_commit_sha = ""
        self.base.save(update_fields=["prod_commit_sha"])

        with patch.dict("os.environ", {"CI_COMMIT_SHA": RUNNING}):
            preview = self.client.get(self.url).json()
            self.assertEqual(preview["running_commit"], "")
            self.assertTrue(preview["needs_commit"])
            res, forgejo = self._create(use_running_commit=True)
            self.assertEqual(res.status_code, 409)
            self.assertEqual(forgejo.created, [])
            res, forgejo = self._create(prod_commit_sha=RECORDED)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(forgejo.created[0]["old_ref_name"], RECORDED)

    def test_related_project_for_threadweaver_application_still_uses_running_commit(self):
        app = Application.objects.create(name="ThreadWeaver")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        related = Project.objects.create(name="Weiterentwicklung", git_url=self.project.git_url)
        ProjectApplication.objects.create(project=related, application=app, is_primary=True)
        self.base.application = app
        self.base.save(update_fields=["application"])
        self.project = related
        self.url = f"/api/v1/projects/{related.id}/hotfix-release"

        with patch.dict("os.environ", {"CI_COMMIT_SHA": RUNNING}):
            preview = self.client.get(self.url).json()
            self.assertTrue(preview["stale"])
            self.assertEqual(preview["running_commit"], RUNNING)
            res, forgejo = self._create(use_running_commit=True)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(forgejo.created[0]["old_ref_name"], RUNNING)


@override_settings(
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183"], RELEASE_DEPLOY_TARGETS="{}", RELEASE_DEPLOY_TOKEN="",
    REGISTRY_BASE_URL="http://192.0.2.221:3030", REGISTRY_NAMESPACE="team",
    WORKER_HOST="192.0.2.183", INSTANCE_MODE="raspberry-pi",
)
@patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True})
@patch("apps.cicd.services.requests.post")
class HotfixRolloutSafeguardTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="ThreadWeaver", is_self=True)
        self.test = ProjectStage.objects.create(project=self.project, name="worker-teststage", stage_type="staging")
        self.prod = ProjectStage.objects.create(project=self.project, name="raspberry-pi", stage_type="production")
        self.base = ProjectRelease.objects.create(
            project=self.project, version="1.4.0", title="Herbst", status="DEPLOYED_PROD", prod_commit_sha=RECORDED,
        )
        self.hotfix = ProjectRelease.objects.create(
            project=self.project, version="1.4.1", title="Hotfix", release_kind="HOTFIX",
            target_branch="hotfix/1.4.1", order=1, base_release=self.base,
        )
        Task.objects.create(project=self.project, release=self.hotfix, title="Fix", status="CLOSED")
        BuildRun.objects.create(project=self.project, commit_sha=HOTFIX_SHA, branch="hotfix/1.4.1", status="SUCCESS", image_tag=f"r/ai-taskmanager-backend:{TAG}")
        BuildRun.objects.create(project=self.project, commit_sha=RECORDED, branch="main", status="SUCCESS", image_tag="r/ai-taskmanager-backend:staging")
        ReleaseStageDeployment.objects.create(
            release=self.hotfix, stage=self.test, stage_role="TEST",
            status=ReleaseStageDeployment.Status.UNVERIFIED, deployed_image=TAG,
        )

    def _deploy(self, stage):
        res = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}/deploy",
            data=json.dumps({"stage_id": str(stage.id)}), content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def _gate(self):
        return self.client.get(f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}/gate").json()

    def test_main_promote_is_blocked_while_a_hotfix_is_open(self, post, _status):
        message = project_block_message(self.project.id)
        self.assertIn("Hotfix 1.4.1 ist angelegt, aber noch nicht auf Prod", message)
        self.hotfix.status = "DEPLOYED_PROD"
        self.hotfix.backmerge = {"state": "MERGED"}
        self.hotfix.save(update_fields=["status", "backmerge"])
        self.assertIsNone(project_block_message(self.project.id))

    def test_hotfix_does_not_overwrite_a_prod_state_that_moved_on(self, post, _status):
        with patch.dict("os.environ", {"CI_COMMIT_SHA": RUNNING}):
            data = self._deploy(self.prod)
            prod = next(s for s in self._gate()["stages"] if s["name"] == "raspberry-pi")
        self.assertFalse(data["success"])
        self.assertIn("Auf Prod läuft inzwischen ccccccc", data["message"])
        self.assertFalse(prod["allowed"])
        post.assert_not_called()
        # Läuft auf Prod der Ausgangsstand (oder schon der Hotfix selbst), ist der Weg frei
        for running in (RECORDED, HOTFIX_SHA):
            with self.subTest(running=running), patch.dict("os.environ", {"CI_COMMIT_SHA": running}):
                prod = next(s for s in self._gate()["stages"] if s["name"] == "raspberry-pi")
                self.assertTrue(prod["allowed"], prod)

    def test_foreign_secondary_stage_cannot_use_threadweaver_hotfix_promotion(self, post, _status):
        own_app = Application.objects.create(name="ThreadWeaver")
        other_app = Application.objects.create(name="Fremdanwendung")
        ProjectApplication.objects.create(project=self.project, application=own_app, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=other_app)
        self.prod.application = other_app
        self.hotfix.application = own_app
        with patch.dict("os.environ", {"CI_COMMIT_SHA": ""}):
            reason = transitional_hotfix_prod_block_reason(self.hotfix, self.prod)
        self.assertIn("Produktivdeployments sind nur über ein Release möglich", reason or "")

        self.prod.application = own_app
        self.hotfix.application = other_app
        with patch.dict("os.environ", {"CI_COMMIT_SHA": RUNNING}):
            reason = transitional_hotfix_prod_block_reason(self.hotfix, self.prod)
        self.assertIn("Produktivdeployments sind nur über ein Release möglich", reason or "")

    def test_aftercare_is_marked_done_after_a_complete_rollout(self, post, _status):
        post.return_value = _ok({"success": True, "message": "ok"})
        with patch.dict("os.environ", {"CI_COMMIT_SHA": RECORDED}), \
             patch("apps.projects.services_backmerge.ensure_backmerge", return_value={"state": "OPEN", "message": "PR #9 offen."}):
            data = self._deploy(self.prod)
        self.assertTrue(data["success"], data)
        self.hotfix.refresh_from_db()
        self.assertEqual(self.hotfix.backmerge[AFTERCARE_KEY]["state"], "DONE")
        self.assertIn("PR #9 offen.", self.hotfix.backmerge[AFTERCARE_KEY]["message"])

    def test_aftercare_interrupted_by_a_restart_is_resumed_from_the_gate(self, post, _status):
        """Watchtower startet das Backend mitten im Promote neu: Vermerk steht, Nachschritte fehlen."""
        self.hotfix.status = "DEPLOYED_PROD"
        self.hotfix.backmerge = {AFTERCARE_KEY: {"state": "RUNNING", "at": (timezone.now() - timedelta(minutes=20)).isoformat()}}
        self.hotfix.save()
        started = []
        with patch("apps.projects.services_release_gate._run_in_background", side_effect=lambda fn, *a: started.append((fn, a))):
            self._gate()
            self._gate()
        self.assertEqual(len(started), 1, "nur einmal anstoßen, solange der Nachlauf frisch ist")
        fn, args = started[0]
        post.return_value = _ok({"success": True, "message": "ok"})
        with patch("apps.projects.services_backmerge.ensure_backmerge", return_value={"state": "OPEN", "message": "PR #9 offen."}):
            fn(*args)
        self.hotfix.refresh_from_db()
        self.assertEqual(self.hotfix.backmerge[AFTERCARE_KEY]["state"], "DONE")
        self.assertTrue(post.call_args.args[0].endswith("/staging/deploy"))

    def test_finished_or_old_rollouts_are_left_alone(self, post, _status):
        for backmerge in ({}, {"state": "OPEN"}, {AFTERCARE_KEY: {"state": "DONE", "at": timezone.now().isoformat()}},
                          {AFTERCARE_KEY: {"state": "RUNNING", "at": timezone.now().isoformat()}}):
            with self.subTest(backmerge=backmerge):
                self.hotfix.status, self.hotfix.backmerge = "DEPLOYED_PROD", backmerge
                self.hotfix.save()
                self.assertFalse(resume_hotfix_aftercare(self.hotfix, lambda *a: self.fail("darf nichts starten")))
