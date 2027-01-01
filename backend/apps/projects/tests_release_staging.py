import json
from unittest.mock import patch

from django.test import TestCase, override_settings
import requests

from apps.projects.models import Project, ProjectRelease, ProjectStage
from apps.tasks.models import Task


FORGEJO = "https://forgejo.test"
REPO_API = f"{FORGEJO}/api/v1/repos/team/threadweaver"
OLDER = "a" * 40
MERGE = "b" * 40
NEWER = "c" * 40


@override_settings(
    DEPLOY_ALLOWED_HOSTS=["worker.test"],
    FORGEJO_BASE_URL=FORGEJO,
    FORGEJO_API_TOKEN="test-token",
    REGISTRY_BASE_URL=FORGEJO,
    REGISTRY_NAMESPACE="team",
    RELEASE_DEPLOY_TARGETS="{}",
)
class StagingReleaseBuildTests(TestCase):
    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        project = Project.objects.create(name="ThreadWeaver", is_self=True, git_url=f"{FORGEJO}/team/threadweaver.git")
        self.release = ProjectRelease.objects.create(project=project, version="1.2.3", title="Release")
        self.stage = ProjectStage.objects.create(project=project, name="Test", stage_type="staging")
        self.task = Task.objects.create(
            project=project, release=self.release, title="Gemergt", status="REVIEW",
            forgejo_pr_merged=True, forgejo_pr_number=12,
        )
        self.prs = {12: self.pr(12, MERGE, "2026-12-12T16:09:49+01:00")}
        self.comparisons = {}
        self.compared = []
        request = patch("requests.sessions.Session.request", side_effect=self.request)
        worker_env = patch.dict("os.environ", {"WORKER_HOST": "worker.test"})
        worker_status = patch(
            "apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}
        )
        for mock in (request, worker_env, worker_status):
            mock.start()
            self.addCleanup(mock.stop)

    @staticmethod
    def pr(number, commit, merged_at):
        return {"number": number, "html_url": f"{FORGEJO}/team/threadweaver/pulls/{number}", "merged": True, "base": {"ref": "main"},
                "merge_commit_sha": commit, "merged_at": merged_at}

    def request(self, method, url, **kwargs):
        self.assertFalse(kwargs["allow_redirects"])
        if method == "post":
            self.assertEqual(url, "http://worker.test:8099/staging/deploy")
            body = {"success": True, "message": "Staging aktualisiert.", "deployed_revisions": self.revisions}
        elif url.startswith(f"{REPO_API}/pulls/"):
            body = self.prs[int(url.rsplit("/", 1)[1])]
        else:
            self.assertTrue(url.startswith(f"{REPO_API}/compare/"), url)
            self.assertEqual(kwargs["params"], {"verification": "false", "files": "false"})
            commits = url.rsplit("/", 1)[1]
            self.compared.append(commits)
            body = self.comparisons[commits]
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(body).encode()
        return response

    def deploy(self, revisions, *, mark_tasks_done=True):
        self.revisions = revisions
        response = self.client.post(
            f"/api/v1/projects/{self.release.project_id}/releases/{self.release.pk}/deploy",
            {"stage_id": str(self.stage.pk), "mark_tasks_done": mark_tasks_done},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_older_image_waits_for_build_and_retry_checks_new_running_images(self):
        self.comparisons[f"{OLDER}...{MERGE}"] = {"total_commits": 1}
        result = self.deploy({"backend": OLDER, "frontend": OLDER})
        self.assertEqual(result["outcome"], "WAITING_FOR_BUILD")
        self.assertIn(f"Build für Commit {MERGE[:12]} noch nicht fertig", result["message"])
        self.assertFalse(result["success"])
        self.assertFalse(self.release.stage_deployments.exists())
        self.task.refresh_from_db()
        self.release.refresh_from_db()
        self.stage.refresh_from_db()
        self.assertEqual(self.task.status, "REVIEW")
        self.assertIsNone(self.release.deployed_test_at)
        self.assertEqual(self.stage.current_release_version, "")
        self.assertEqual(self.compared, [f"{OLDER}...{MERGE}"])

        result = self.deploy({"backend": MERGE, "frontend": MERGE})
        self.assertEqual(result["outcome"], "UNVERIFIED")
        self.assertEqual(self.release.stage_deployments.get().status, "UNVERIFIED")

    def test_uses_latest_merge_even_if_its_webhook_has_yet_to_update_the_task(self):
        earlier = "d" * 40
        self.prs[11] = self.pr(11, earlier, "2026-12-12T14:00:00Z")
        Task.objects.create(
            project=self.release.project, release=self.release, title="Zweiter Task", status="REVIEW",
            forgejo_pr_merged=True, forgejo_pr_url=f"{FORGEJO}/team/threadweaver/pulls/11",
        )
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=False)
        self.comparisons[f"{NEWER}...{MERGE}"] = {"total_commits": 0}
        result = self.deploy({"backend": NEWER, "frontend": NEWER})
        self.assertEqual(result["outcome"], "UNVERIFIED")
        self.assertEqual(self.compared, [f"{NEWER}...{MERGE}"])

    def test_current_backend_with_old_frontend_still_waits(self):
        self.comparisons[f"{OLDER}...{MERGE}"] = {"total_commits": 1}
        result = self.deploy({"backend": MERGE, "frontend": OLDER})
        self.assertEqual(result["outcome"], "WAITING_FOR_BUILD")
        self.assertFalse(self.release.stage_deployments.exists())

    def test_old_backend_reports_wait_even_if_the_frontend_has_no_revision_label(self):
        self.comparisons[f"{OLDER}...{MERGE}"] = {"total_commits": 1}
        result = self.deploy({"backend": OLDER})
        self.assertEqual(result["outcome"], "WAITING_FOR_BUILD")
        self.assertIn(f"Build für Commit {MERGE[:12]} noch nicht fertig", result["message"])
        self.assertFalse(self.release.stage_deployments.exists())

    def test_merges_at_the_same_time_must_both_be_in_the_image(self):
        self.prs[13] = self.pr(13, NEWER, self.prs[12]["merged_at"])
        Task.objects.create(
            project=self.release.project, release=self.release, title="Zeitgleicher Merge", status="REVIEW",
            forgejo_pr_merged=True, forgejo_pr_number=13,
        )
        self.comparisons[f"{MERGE}...{NEWER}"] = {"total_commits": 1}
        result = self.deploy({"backend": MERGE, "frontend": MERGE})
        self.assertEqual(result["outcome"], "WAITING_FOR_BUILD")
        self.assertIn(f"Build für Commit {NEWER[:12]} noch nicht fertig", result["message"])
        self.assertFalse(self.release.stage_deployments.exists())

    def test_missing_revision_or_unreadable_comparison_does_not_report_rollout(self):
        self.comparisons[f"{NEWER}...{MERGE}"] = {}
        for revisions in ({"backend": MERGE}, {"backend": NEWER, "frontend": NEWER}):
            with self.subTest(revisions=revisions):
                result = self.deploy(revisions)
                self.assertEqual(result["outcome"], "FAILED")
                self.assertFalse(self.release.stage_deployments.exists())

    def test_passed_staging_check_with_mark_tasks_done_sets_approved_tasks_done_without_confirming_prod_gate(self):
        approved = Task.objects.create(
            project=self.release.project, release=self.release, title="Freigegeben", status="APPROVED",
            forgejo_pr_merged=True, forgejo_pr_number=12,
        )
        approved_two = Task.objects.create(
            project=self.release.project, release=self.release, title="Auch freigegeben", status="APPROVED",
            forgejo_pr_merged=True, forgejo_pr_number=12,
        )
        open_pr = Task.objects.create(
            project=self.release.project, release=self.release, title="Offener PR", status="APPROVED",
            forgejo_pr_merged=False, forgejo_pr_number=14,
        )
        self.prs[14] = {"number": 14, "merged": False, "base": {"ref": "main"}, "merge_commit_sha": "", "merged_at": None}

        result = self.deploy({"backend": MERGE, "frontend": MERGE}, mark_tasks_done=True)
        self.assertEqual(result["outcome"], "UNVERIFIED")
        self.assertFalse(result["success"])
        # TW-498: der gemergte REVIEW-Task (self.task) gilt als freigegeben und wird mit auf DONE gesetzt
        self.assertIn("3 Tasks auf DONE gesetzt", result["message"])
        approved.refresh_from_db()
        approved_two.refresh_from_db()
        open_pr.refresh_from_db()
        self.task.refresh_from_db()
        self.release.refresh_from_db()
        self.assertEqual(approved.status, "DONE")
        self.assertEqual(approved_two.status, "DONE")
        self.assertIsNotNone(approved.completed_at)
        self.assertEqual(open_pr.status, "APPROVED")
        self.assertEqual(self.task.status, "DONE")
        self.assertEqual(self.release.status, "PLANNED")
        self.assertIsNone(self.release.deployed_test_at)
        self.assertEqual(self.release.stage_deployments.get().status, "UNVERIFIED")

        # Prod-Gate bleibt unverändert: UNVERIFIED zählt nicht als bestätigter Test für Prod
        prod = ProjectStage.objects.create(project=self.release.project, name="Prod", stage_type="production")
        targets = {
            str(prod.pk): {"role": "PROD", "url": "https://deployer.test/prod", "images": {"web": "team/web:staging"}},
        }
        with override_settings(
            RELEASE_DEPLOY_TARGETS=json.dumps(targets), RELEASE_DEPLOY_TOKEN="tok",
            DEPLOY_ALLOWED_HOSTS=["worker.test", "deployer.test"],
        ):
            from apps.projects.services_release_gate import release_gate

            Task.objects.filter(pk__in=(self.task.pk, open_pr.pk)).update(status="DONE", forgejo_pr_merged=True)
            gate = release_gate(self.release, [self.stage, prod])
            prod_gate = next(s for s in gate["stages"] if s["stage_id"] == str(prod.pk))
            self.assertFalse(prod_gate["allowed"])
            self.assertIn("noch nicht bestätigt auf einer Test-Stage", prod_gate["reason"])

    def test_waiting_for_build_does_not_mark_approved_tasks_done(self):
        approved = Task.objects.create(
            project=self.release.project, release=self.release, title="Freigegeben", status="APPROVED",
            forgejo_pr_merged=True, forgejo_pr_number=12,
        )
        self.comparisons[f"{OLDER}...{MERGE}"] = {"total_commits": 1}

        result = self.deploy({"backend": OLDER, "frontend": OLDER}, mark_tasks_done=True)
        self.assertEqual(result["outcome"], "WAITING_FOR_BUILD")
        approved.refresh_from_db()
        self.assertEqual(approved.status, "APPROVED")
        self.assertIsNone(approved.completed_at)

    def test_passed_staging_check_without_mark_tasks_done_leaves_approved_tasks_unchanged(self):
        approved = Task.objects.create(
            project=self.release.project, release=self.release, title="Freigegeben", status="APPROVED",
            forgejo_pr_merged=True, forgejo_pr_number=12,
        )

        result = self.deploy({"backend": MERGE, "frontend": MERGE}, mark_tasks_done=False)
        self.assertEqual(result["outcome"], "UNVERIFIED")
        self.assertNotIn("auf DONE gesetzt", result["message"])
        approved.refresh_from_db()
        self.assertEqual(approved.status, "APPROVED")
        self.assertIsNone(approved.completed_at)

    def test_legacy_webhook_without_check_staging_does_not_mark_tasks_done(self):
        approved = Task.objects.create(
            project=self.release.project, release=self.release, title="Freigegeben", status="APPROVED",
            forgejo_pr_merged=True, forgejo_pr_number=12,
        )
        webhook_stage = ProjectStage.objects.create(
            project=self.release.project, name="Portainer-Test", stage_type="staging",
            portainer_webhook_url="https://portainer.test/webhook/1",
        )
        with override_settings(
            DEPLOY_ALLOWED_HOSTS=["worker.test", "portainer.test"],
            TEST_DEPLOY_TRIGGER_URLS=["https://portainer.test/webhook/1"],
            WATCHTOWER_API_TOKEN="tok",
        ), patch("apps.cicd.services.trigger_deploy", return_value={"success": True, "message": "Webhook ok."}):
            response = self.client.post(
                f"/api/v1/projects/{self.release.project_id}/releases/{self.release.pk}/deploy",
                {"stage_id": str(webhook_stage.pk), "mark_tasks_done": True},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["outcome"], "UNVERIFIED")
        self.assertNotIn("auf DONE gesetzt", data["message"])
        approved.refresh_from_db()
        self.assertEqual(approved.status, "APPROVED")

    def test_staging_deploy_records_only_merged_tasks_in_covered_task_ids(self):
        from apps.tasks.delivery import delivery_state

        earlier_sha = "d" * 40
        self.prs[11] = self.pr(11, earlier_sha, "2026-12-12T14:00:00Z")
        self.prs[14] = {"number": 14, "merged": False, "base": {"ref": "main"}, "merge_commit_sha": "", "merged_at": None}
        earlier = Task.objects.create(
            project=self.release.project, release=self.release, title="Früher gemergt", status="REVIEW",
            forgejo_pr_merged=True, forgejo_pr_number=11,
        )
        open_pr = Task.objects.create(
            project=self.release.project, release=self.release, title="Offener PR", status="REVIEW",
            forgejo_pr_merged=False, forgejo_pr_number=14,
        )
        no_pr = Task.objects.create(
            project=self.release.project, release=self.release, title="Ohne PR", status="IN_PROGRESS",
        )

        result = self.deploy({"backend": MERGE, "frontend": MERGE}, mark_tasks_done=False)
        self.assertEqual(result["outcome"], "UNVERIFIED")
        dep = self.release.stage_deployments.get()
        self.assertEqual(dep.covered_task_ids, sorted([str(self.task.pk), str(earlier.pk)]))

        # Enthaltene Tasks: UNVERIFIED; nicht gemergte Tasks: NONE
        self.assertEqual(delivery_state(Task.objects.select_related("release").get(pk=self.task.pk))["test"]["state"], "UNVERIFIED")
        self.assertEqual(delivery_state(Task.objects.select_related("release").get(pk=earlier.pk))["test"]["state"], "UNVERIFIED")
        self.assertEqual(delivery_state(Task.objects.select_related("release").get(pk=open_pr.pk))["test"]["state"], "NONE")
        self.assertEqual(delivery_state(Task.objects.select_related("release").get(pk=no_pr.pk))["test"]["state"], "NONE")

        # Wird open_pr nach dem Deploy gemergt, meldet er STALE
        Task.objects.filter(pk=open_pr.pk).update(forgejo_pr_merged=True)
        stale_data = delivery_state(Task.objects.select_related("release").get(pk=open_pr.pk))
        self.assertEqual(stale_data["test"]["state"], "STALE")
        self.assertIn("nach dem letzten Deploy gemergt", stale_data["test"]["label"])
