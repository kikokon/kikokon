"""Freigabe per Pull-Request: Freigeben = Zweig pushen + PR, Mergen = Knopf, Task danach in REVIEW."""
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

FORGEJO = "http://forgejo.test"
HEAD_SHA = "a" * 40


def _resp(status=200, data=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = data if data is not None else {}
    r.text = json.dumps(data or {})
    return r


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
class PrFlowTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(
            name="TW", repo_path="/home/runner/repos/ai-taskmanager", git_url=f"{FORGEJO}/team/ai-taskmanager.git"
        )
        self.task = Task.objects.create(title="Rollenprofile", project=self.project, status="REVIEW")

    def _approve(self, **payload):
        return self.client.post(
            f"/api/v1/ai/worker/worktree/{self.task.id}/approve",
            data=json.dumps(payload), content_type="application/json",
        ).json()

    @patch("apps.tasks.services_forgejo.create_or_update_pr")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService._call_remote_worktree")
    def test_build_running_then_failed_never_calls_forgejo(self, worker, create_pr):
        token = f"{HEAD_SHA}:{'b' * 32}"
        worker.side_effect = [
            {"success": False, "pushed": False, "build_check": token, "message": "Build läuft"},
            {"success": False, "pushed": False, "message": "Build fehlgeschlagen\n:compileJava FAILED"},
        ]
        pending = self._approve()
        self.assertEqual(pending["build_check"], token)
        rejected = self._approve(build_check=token)
        self.assertFalse(rejected["success"])
        self.assertFalse(rejected["pushed"])
        self.assertIn(":compileJava FAILED", rejected["message"])
        self.assertEqual(worker.call_args.args[0], "publish-checked")
        self.assertEqual(worker.call_args.args[1]["build_check"], token)
        create_pr.assert_not_called()
        self.task.refresh_from_db()
        self.assertIsNone(self.task.forgejo_pr_number)
        self.assertEqual(self.task.status, "REVIEW")

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch")
    def test_failed_push_is_reported_and_status_unchanged(self, publish):
        publish.return_value = {"success": False, "pushed": False, "message": "Push abgelehnt"}
        res = self._approve()
        self.assertFalse(res["success"])
        self.assertIn("Push abgelehnt", res["message"])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "REVIEW")

    @patch("apps.tasks.services_forgejo.requests")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch")
    def test_approve_creates_pr_and_sets_approved(self, publish, req):
        branch = f"ai/tw-{self.task.task_number}"
        publish.return_value = {"success": True, "pushed": True, "branch": branch, "base_branch": "main", "head_sha": HEAD_SHA, "behind": 0}
        req.get.return_value = _resp(200, [])
        req.post.return_value = _resp(201, {"number": 12, "html_url": f"{FORGEJO}/pulls/12", "state": "open", "base": {"ref": "main"}, "head": {"ref": branch, "sha": HEAD_SHA}})
        res = self._approve()
        self.assertTrue(res["success"], res)
        self.assertEqual(res["pr_number"], 12)
        self.assertIn("Noch nicht in main", res["message"])
        body = req.post.call_args.kwargs["json"]
        self.assertEqual((body["head"], body["base"]), (branch, "main"))
        self.assertIn(str(self.task.id), body["body"])  # Webhook findet den Task über die UUID
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "APPROVED")
        self.assertEqual(self.task.forgejo_pr_number, 12)

    @patch("apps.tasks.services_forgejo.requests")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch")
    def test_existing_pr_is_reused(self, publish, req):
        branch = f"ai/tw-{self.task.task_number}"
        publish.return_value = {"success": True, "pushed": True, "branch": branch, "base_branch": "main", "head_sha": HEAD_SHA}
        req.get.return_value = _resp(200, [{"number": 7, "html_url": "u7", "state": "open", "base": {"ref": "main"}, "head": {"ref": branch, "sha": HEAD_SHA}}])
        res = self._approve()
        self.assertTrue(res["success"])
        self.assertEqual(res["pr_number"], 7)
        req.post.assert_not_called()

    def _with_pr(self):
        self.task.forgejo_pr_number = 12
        self.task.forgejo_pr_url = "u12"
        self.task.forgejo_pr_approval = {
            "repo": f"{FORGEJO}/api/v1/repos/team/ai-taskmanager", "number": 12, "head_sha": HEAD_SHA, "base": "main",
        }
        self.task.status = "APPROVED"
        self.task.save()

    def _merge(self, **params):
        q = "?allow_pending_ci=true" if params.get("allow_pending") else ""
        return self.client.post(f"/api/v1/ai/worker/worktree/{self.task.id}/pr/merge{q}", content_type="application/json")

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree")
    @patch("apps.tasks.services_forgejo.requests")
    def test_merge_keeps_task_in_review(self, req, discard):
        self._with_pr()
        pr = {"number": 12, "html_url": "u12", "state": "open", "merged": False, "mergeable": True, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}}
        req.get.side_effect = [_resp(200, pr), _resp(200, {"state": "success", "statuses": [{"context": "ci", "status": "success"}]})]
        req.post.return_value = _resp(200, {})
        res = self._merge()
        self.assertEqual(res.status_code, 200, res.content)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "REVIEW")
        self.assertTrue(self.task.forgejo_pr_merged)
        self.assertIsNone(self.task.completed_at)
        discard.assert_called_once()
        self.assertTrue(req.post.call_args.kwargs["json"]["delete_branch_after_merge"])

    @patch("apps.tasks.services_forgejo.time.sleep")
    @patch("apps.tasks.services_forgejo.requests")
    def test_merge_waits_until_forgejo_has_recomputed_mergeability(self, req, sleep):
        """Direkt nach einem Push meldet Forgejo kurz `mergeable = false` – das ist kein Konflikt."""
        self._with_pr()
        pr = {"number": 12, "html_url": "u12", "state": "open", "merged": False, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}}
        req.get.side_effect = [
            _resp(200, {**pr, "mergeable": False}),
            _resp(200, {**pr, "mergeable": None}),
            _resp(200, {**pr, "mergeable": True}),
            _resp(200, {"state": "success", "statuses": [{"context": "ci", "status": "success"}]}),
        ]
        req.post.return_value = _resp(200, {})
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree"):
            res = self._merge()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(sleep.call_count, 2)
        self.task.refresh_from_db()
        self.assertTrue(self.task.forgejo_pr_merged)

    @patch("apps.tasks.services_forgejo.time.sleep")
    @patch("apps.tasks.services_forgejo.requests")
    def test_merge_does_not_wait_when_wait_is_switched_off(self, req, sleep):
        from apps.system_settings.models import SystemSettings

        settings = SystemSettings.get_solo()
        settings.forgejo_mergeable_wait_seconds = 0
        settings.save()
        self._with_pr()
        req.get.return_value = _resp(200, {"number": 12, "html_url": "u12", "state": "open", "mergeable": False, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}})
        self.assertEqual(self._merge().status_code, 409)
        sleep.assert_not_called()
        self.assertEqual(req.get.call_count, 1)

    @patch("apps.tasks.services_forgejo.time.sleep")
    @patch("apps.tasks.services_forgejo.requests")
    def test_merge_refuses_conflict(self, req, sleep):
        # Simulierte Uhr: Jeder ersetzte sleep stellt time.monotonic vor. Sonst läuft die Warteschleife
        # in get_pr_settled die volle Wartezeit (20 s) in Echtzeit, weil nur sleep ersetzt ist.
        clock = [0.0]
        sleep.side_effect = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        self._with_pr()
        req.get.return_value = _resp(200, {"number": 12, "html_url": "u12", "state": "open", "mergeable": False, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}})
        with patch("apps.tasks.services_forgejo.time.monotonic", side_effect=lambda: clock[0]):
            res = self._merge()
        self.assertEqual(sleep.call_count, 10)  # volle (simulierte) Wartezeit von 20 s in 2-s-Schritten
        self.assertEqual(res.status_code, 409)
        self.assertIn("Mit main abgleichen", res.json()["detail"])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "APPROVED")

    @patch("apps.tasks.services_forgejo.requests")
    def test_merge_refuses_failed_ci_and_waits_for_pending(self, req):
        self._with_pr()
        pr = _resp(200, {"number": 12, "html_url": "u12", "state": "open", "mergeable": True, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}})
        req.get.side_effect = [pr, _resp(200, {"state": "failure", "statuses": [{"context": "backend-tests", "status": "failure"}]})]
        res = self._merge()
        self.assertEqual(res.status_code, 409)
        self.assertIn("backend-tests", res.json()["detail"])
        req.get.side_effect = [pr, _resp(200, {"state": "pending", "statuses": [{"context": "ci", "status": "pending"}]})]
        self.assertEqual(self._merge().status_code, 409)
        req.post.assert_not_called()

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree")
    @patch("apps.tasks.services_forgejo.requests")
    def test_release_task_merge_requires_ci_for_current_head(self, req, discard):
        self.task.release = ProjectRelease.objects.create(project=self.project, version="v1", title="Release")
        self._with_pr()
        pr = {"number": 12, "html_url": "u12", "state": "open", "mergeable": True, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}}
        req.get.side_effect = [_resp(200, pr), _resp(200, {"statuses": []})]
        req.post.return_value = _resp(204)

        res = self._merge(allow_pending=True)

        self.assertEqual(res.status_code, 409, res.content)
        self.assertIn("erfolgreiche CI-Prüfung", res.json()["detail"])
        self.assertTrue(req.get.call_args.args[0].endswith(f"/commits/{HEAD_SHA}/status"))
        req.post.assert_not_called()
        discard.assert_not_called()
        self.task.refresh_from_db()
        self.assertFalse(self.task.forgejo_pr_merged)

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree")
    @patch("apps.tasks.services_forgejo.requests")
    def test_pr_status_marks_task_merged_elsewhere(self, req, discard):
        self._with_pr()
        req.get.return_value = _resp(200, {"number": 12, "html_url": "u12", "state": "closed", "merged": True, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}})
        res = self.client.get(f"/api/v1/ai/worker/worktree/{self.task.id}/pr").json()
        self.assertTrue(res["merged"])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "REVIEW")
