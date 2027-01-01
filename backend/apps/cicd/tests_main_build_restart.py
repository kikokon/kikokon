"""TW-402 Erweiterung main-Lauf: Failure-Webhook, Stand-Abweichung (:staging vs. main) & main-Build-Neustart."""
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.cicd.models import BuildRun
from apps.projects.models import Application, Project, ProjectApplication

FORGEJO = "http://forgejo.test"
SHA_STAGING = "1111111a" + "1" * 32
SHA_MAIN_NEW = "2222222b" + "2" * 32
WEBHOOK_SECRET = "test-webhook-secret"


def _resp(status_code: int, payload=None):
    r = MagicMock()
    r.status_code = status_code
    if payload is None:
        r.json.side_effect = ValueError("No JSON")
        r.text = ""
    else:
        r.json.return_value = payload
        r.text = str(payload)
    return r


@override_settings(
    FORGEJO_BASE_URL=FORGEJO,
    FORGEJO_API_TOKEN="forgejo-secret-token",
    WEBHOOK_SECRET=WEBHOOK_SECRET,
)
class MainBuildStatusAndRestartTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.app = Application.objects.create(
            name="ThreadWeaver",
            git_url=f"{FORGEJO}/team/ai-taskmanager.git",
            repo_path="/home/runner/repos/ai-taskmanager",
        )
        self.project = Project.objects.create(
            name="ThreadWeaver",
            is_self=True,
            git_url=f"{FORGEJO}/team/ai-taskmanager.git",
            repo_path="/home/runner/repos/ai-taskmanager",
        )
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)

    def _webhook(self, payload: dict):
        return self.client.post(
            "/api/v1/cicd/webhook",
            data=json.dumps(payload),
            content_type="application/json",
            headers={"X-Webhook-Secret": WEBHOOK_SECRET},
        )

    def test_failure_webhook_stores_status_failed_job_and_run_url(self):
        run_url = f"{FORGEJO}/team/ai-taskmanager/actions/runs/545"
        res = self._webhook({
            "commit_sha": SHA_MAIN_NEW,
            "commit_message": "Forgejo Worker-Build fehlgeschlagen (frontend-tests)",
            "self_build": True,
            "branch": "main",
            "workflow_name": "Forgejo Actions (Staging)",
            "status": "FAILURE",
            "failed_job": "frontend-tests",
            "run_url": run_url,
        })
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual(data["status"], "FAILURE")
        self.assertEqual(data["failed_job"], "frontend-tests")
        self.assertEqual(data["run_url"], run_url)

        run = BuildRun.objects.get(commit_sha=SHA_MAIN_NEW, branch="main")
        self.assertEqual(run.status, "FAILURE")
        self.assertEqual(run.failed_job, "frontend-tests")
        self.assertEqual(run.run_url, run_url)

        # Unsichere URL wird verworfen
        res_unsafe = self._webhook({
            "commit_sha": SHA_STAGING,
            "self_build": True,
            "branch": "main",
            "status": "FAILURE",
            "failed_job": "backend-tests",
            "run_url": "javascript:alert(1)",
        })
        self.assertEqual(res_unsafe.status_code, 200)
        self.assertEqual(res_unsafe.json()["run_url"], "")

        # Nachfolgender SUCCESS auf demselben Commit räumt failed_job wieder auf
        res_ok = self._webhook({
            "commit_sha": SHA_MAIN_NEW,
            "self_build": True,
            "branch": "main",
            "status": "SUCCESS",
            "image_tag": "192.0.2.221:3030/team/ai-taskmanager-backend:staging",
            "run_url": f"{FORGEJO}/team/ai-taskmanager/actions/runs/546",
        })
        self.assertEqual(res_ok.status_code, 200)
        self.assertEqual(res_ok.json()["status"], "SUCCESS")
        self.assertEqual(res_ok.json()["failed_job"], "")
        self.assertEqual(res_ok.json()["run_url"], f"{FORGEJO}/team/ai-taskmanager/actions/runs/546")

    @patch("apps.git_server.forgejo.pulls.requests")
    def test_main_status_reports_divergence_and_failure_state(self, req):
        # :staging stammt von SHA_STAGING (grün), neuerer main-Lauf auf SHA_MAIN_NEW ist rot
        BuildRun.objects.create(
            application=self.app,
            commit_sha=SHA_STAGING,
            branch="main",
            status="SUCCESS",
            image_tag="192.0.2.221:3030/team/ai-taskmanager-backend:staging",
        )
        BuildRun.objects.create(
            application=self.app,
            commit_sha=SHA_MAIN_NEW,
            branch="main",
            status="FAILURE",
            failed_job="frontend-tests",
            run_url=f"{FORGEJO}/team/ai-taskmanager/actions/runs/545",
        )
        req.get.return_value = _resp(200, {"commit": {"id": SHA_MAIN_NEW}})

        res = self.client.get(
            f"/api/v1/cicd/main-status?project_id={self.project.id}",
            role="PRODUCT_OWNER",
        )
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertTrue(data["latest_main_failed"])
        self.assertEqual(data["staging_commit_sha"], SHA_STAGING)
        self.assertEqual(data["staging_commit_sha7"], SHA_STAGING[:7])
        self.assertEqual(data["main_head_sha"], SHA_MAIN_NEW)
        self.assertEqual(data["main_head_sha7"], SHA_MAIN_NEW[:7])
        self.assertTrue(data["staging_diverges"])
        self.assertTrue(data["can_restart_main_build"])
        self.assertEqual(data["latest_main_build"]["failed_job"], "frontend-tests")
        self.assertEqual(
            data["latest_main_build"]["run_url"],
            f"{FORGEJO}/team/ai-taskmanager/actions/runs/545",
        )

        # DEVELOPER darf nicht neu starten
        res_dev = self.client.get(
            f"/api/v1/cicd/main-status?project_id={self.project.id}",
            role="DEVELOPER",
        )
        self.assertEqual(res_dev.status_code, 200)
        self.assertFalse(res_dev.json()["can_restart_main_build"])

        # Wenn :staging und main-Head übereinstimmen und letzter Lauf grün ist -> keine Abweichung, kein Neustart
        BuildRun.objects.filter(commit_sha=SHA_MAIN_NEW, branch="main").update(status="SUCCESS", failed_job="")
        res_green = self.client.get(
            f"/api/v1/cicd/main-status?project_id={self.project.id}",
            role="ADMIN",
        )
        self.assertEqual(res_green.status_code, 200)
        green = res_green.json()
        self.assertFalse(green["latest_main_failed"])
        self.assertFalse(green["staging_diverges"])
        self.assertFalse(green["can_restart_main_build"])

    @patch("apps.tasks.services_forgejo.requests")
    def test_restart_main_build_dispatches_ref_main_enforces_roles_and_blocks_double_click(self, req):
        from apps.cicd import services as cicd_services

        cicd_services.clear_main_restart_state()
        BuildRun.objects.create(
            application=self.app,
            commit_sha=SHA_MAIN_NEW,
            branch="main",
            status="FAILURE",
            failed_job="frontend-tests",
            run_url=f"{FORGEJO}/team/ai-taskmanager/actions/runs/545",
        )

        # 1. DEVELOPER und OPERATOR bekommen 403
        for forbidden_role in ("DEVELOPER", "OPERATOR", "SECURITY"):
            r = self.client.post(
                "/api/v1/cicd/main-build/restart",
                data=json.dumps({"project_id": str(self.project.id)}),
                content_type="application/json",
                headers={"X-KIKokon-Role": forbidden_role},
            )
            self.assertEqual(r.status_code, 403, forbidden_role)
        req.post.assert_not_called()

        # 2. PRODUCT_OWNER startet main-Build neu -> POST .../ci-cd.yml/dispatches mit ref=main
        req.post.return_value = _resp(204)
        res = self.client.post(
            "/api/v1/cicd/main-build/restart",
            data=json.dumps({"project_id": str(self.project.id)}),
            content_type="application/json",
            headers={"X-KIKokon-Role": "PRODUCT_OWNER"},
        )
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["run_url"], f"{FORGEJO}/team/ai-taskmanager/actions")

        req.post.assert_called_once()
        self.assertTrue(req.post.call_args.args[0].endswith("/actions/workflows/ci-cd.yml/dispatches"))
        self.assertEqual(req.post.call_args.kwargs.get("json"), {"ref": "main", "return_run_info": True})
        self.assertEqual(req.post.call_args.kwargs.get("headers", {}).get("Authorization"), "token forgejo-secret-token")

        # 3. Doppelklick-Sperre: sofortiger zweiter Aufruf wird mit 409 geblockt
        res2 = self.client.post(
            "/api/v1/cicd/main-build/restart",
            data=json.dumps({"project_id": str(self.project.id)}),
            content_type="application/json",
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(res2.status_code, 409, res2.content)
        self.assertEqual(req.post.call_count, 1)

        # 4. Bei grünem main-Lauf ist Neustart gesperrt (409)
        cicd_services.clear_main_restart_state()
        BuildRun.objects.filter(commit_sha=SHA_MAIN_NEW, branch="main").update(status="SUCCESS")
        res_green = self.client.post(
            "/api/v1/cicd/main-build/restart",
            data=json.dumps({"project_id": str(self.project.id)}),
            content_type="application/json",
            headers={"X-KIKokon-Role": "ARCHITECT"},
        )
        self.assertEqual(res_green.status_code, 409, res_green.content)
        self.assertEqual(req.post.call_count, 1)
