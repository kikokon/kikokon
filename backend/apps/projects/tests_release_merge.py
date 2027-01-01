from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant.tests_pr_flow import FORGEJO, _resp
from apps.projects.models import Application, Project, ProjectRelease
from apps.tasks.models import Task, TaskLink

SUCCESSFUL_CI = {"state": "success", "statuses": [{"context": "ci", "status": "success"}]}


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="test-token")
class ReleaseMergeTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="TW", git_url=f"{FORGEJO}/owner/repo.git")
        self.release = ProjectRelease.objects.create(project=self.project, version="v1", title="Release")

    def merge(self, release=None):
        release = release or self.release
        return self.client.post(f"/api/v1/projects/{self.project.id}/releases/{release.id}/merge", content_type="application/json")

    @patch("apps.tasks.services_forgejo.requests")
    def test_approved_status_without_pr_approval_cannot_merge(self, requests):
        task = Task.objects.create(
            project=self.project, release=self.release, title="Task", status="APPROVED", forgejo_pr_number=12,
        )
        requests.get.return_value = _resp(200, {
            "number": 12, "state": "open", "mergeable": True, "head": {"sha": "a" * 40},
        })
        response = self.merge()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["skipped"][0]["task_id"], str(task.id))
        self.assertEqual(response.json()["skipped"][0]["reason"], "approval_required")
        requests.post.assert_not_called()

    def test_only_active_release_can_merge_even_if_earlier_release_is_on_test(self):
        later = ProjectRelease.objects.create(project=self.project, version="v2", title="Next", order=2)
        self.release.order = 1
        self.release.status = "DEPLOYED_TEST"
        self.release.save()
        with patch("apps.tasks.services_forgejo.requests") as requests:
            self.assertEqual(self.merge(later).status_code, 409)
            self.assertEqual(self.merge().status_code, 409)
            requests.get.assert_not_called()
            requests.post.assert_not_called()

    def approve(self, task, sha):
        branch = f"ai/{task.task_key.lower()}"
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch") as publish:
            publish.return_value = {"success": True, "branch": branch, "base_branch": "main", "head_sha": sha}
            result = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/approve", data={}, content_type="application/json").json()
        self.assertTrue(result["success"], result)

    @staticmethod
    def pr(number, sha, **fields):
        data = {
            "number": number,
            "state": "open",
            "mergeable": True,
            "base": {"ref": "main"},
            "head": {"sha": sha, "ref": f"ai/tw-{number}"},
        }
        return {**data, **fields}

    def approve_linked_pr(self, task, number, sha, role="PRODUCT_OWNER"):
        return self.client.post(
            f"/api/v1/tasks/{task.id}/pr/approve",
            data={"release_id": str(self.release.id), "pr_number": number, "head_sha": sha, "base": "main"},
            content_type="application/json",
            HTTP_X_KIKOKON_USER="po_musterland",
            HTTP_X_KIKOKON_ROLE=role,
        )

    @patch("apps.tasks.services_forgejo.requests")
    def test_dummy_pr_uses_active_application_release_and_leaves_future_release_open(self, requests):
        app = Application.objects.create(name="Vorschau", git_url=f"{FORGEJO}/owner/repo.git")
        active = ProjectRelease.objects.create(
            application=app, version="v1", title="Aktiv", order=1, target_branch="preview",
        )
        future = ProjectRelease.objects.create(
            application=app, version="v2", title="Umsetzung", order=2, target_branch="main",
        )
        task = Task.objects.create(
            application=app, release=future, title="Klick-Dummy", ui_phase="DUMMY", status="REVIEW", forgejo_pr_number=91,
        )
        sha = "a" * 40
        pr = self.pr(91, sha, base={"ref": "preview"})
        url = f"/api/v1/ai/worker/worktree/{task.pk}/pr"
        self.assertTrue(self.client.get(f"{url}/merge-check").json()["ok_to_merge"])
        requests.get.return_value = _resp(200, pr)
        response = self.client.post(
            f"/api/v1/tasks/{task.pk}/pr/approve",
            {"release_id": str(future.pk), "pr_number": 91, "head_sha": sha, "base": "preview"},
            content_type="application/json", HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(response.status_code, 200, response.content)
        requests.get.side_effect = [_resp(200, pr), _resp(200, SUCCESSFUL_CI)]
        requests.post.return_value = _resp(204)
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree"):
            result = self.client.post(f"{url}/merge", content_type="application/json")
        self.assertEqual(result.status_code, 200, result.content)
        task.refresh_from_db()
        future.refresh_from_db()
        self.assertTrue(task.forgejo_pr_merged)
        self.assertEqual((task.status, task.release_id), ("REVIEW", future.pk))
        self.assertEqual(future.status, "PLANNED")

        active.status = "DEPLOYED_TEST"
        active.save(update_fields=["status"])
        check = self.client.get(f"{url}/merge-check").json()
        self.assertFalse(check["ok_to_merge"])
        self.assertIn("geplante oder bereite Releases", check["hard_block_reason"])

    @patch("apps.tasks.services_forgejo.requests")
    def test_gate_links_manual_pr_and_po_can_approve_it_for_the_normal_merge(self, requests):
        task = Task.objects.create(project=self.project, release=self.release, title="Task", status="REVIEW")
        sha = "a" * 40
        pr = self.pr(91, sha, title=f"Manueller PR zu {task.task_key}")
        gate_url = f"/api/v1/projects/{self.project.id}/releases/{self.release.id}/gate"
        requests.get.side_effect = [_resp(200, [pr]), _resp(200, pr)]
        gate = self.client.get(gate_url).json()
        self.assertFalse(gate["merge_allowed"])
        self.assertEqual(gate["tasks"][0]["pr_number"], 91)
        self.assertEqual(gate["tasks"][0]["approval_head_sha"], sha)

        requests.get.side_effect = None
        requests.get.return_value = _resp(200, pr)
        self.assertEqual(self.approve_linked_pr(task, 91, sha, role="DEVELOPER").status_code, 403)
        for _ in range(2):
            approval = self.approve_linked_pr(task, 91, sha)
            self.assertEqual(approval.status_code, 200, approval.content)
        task.refresh_from_db()
        self.assertEqual(task.forgejo_pr_approval, {
            "repo": f"{FORGEJO}/api/v1/repos/owner/repo", "number": 91, "head_sha": sha, "base": "main",
        })
        audit = task.comments.get()
        self.assertEqual(audit.author_name, "po_musterland")
        self.assertIsNotNone(audit.created_at)
        self.assertIn(sha, audit.content)
        self.assertFalse(task.forgejo_pr_merged)
        gate = self.client.get(gate_url).json()
        self.assertTrue(gate["merge_allowed"])
        self.assertIsNone(gate["tasks"][0]["approval_head_sha"])
        requests.post.assert_not_called()

        requests.get.side_effect = [_resp(200, pr), _resp(200, SUCCESSFUL_CI)]
        requests.post.return_value = _resp(204)
        merged = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/pr/merge", content_type="application/json")
        self.assertEqual(merged.status_code, 200, merged.content)
        self.assertEqual(requests.post.call_args.kwargs["json"]["head_commit_id"], sha)
        task.refresh_from_db()
        self.assertTrue(task.forgejo_pr_merged)
        self.assertEqual(task.status, "REVIEW")
        self.assertIsNone(task.completed_at)

    @patch("apps.tasks.services_forgejo.requests")
    def test_manual_pr_approval_rejects_stale_display_and_merge_rejects_new_head_or_red_ci(self, requests):
        task = Task.objects.create(
            project=self.project, release=self.release, title="Task", status="REVIEW", forgejo_pr_number=91,
        )
        old_sha = "a" * 40
        current_sha = "b" * 40
        requests.get.return_value = _resp(200, self.pr(91, old_sha))
        self.assertEqual(self.approve_linked_pr(task, 91, old_sha).status_code, 200)

        current_pr = self.pr(91, current_sha)
        requests.get.return_value = _resp(200, current_pr)
        stale = self.approve_linked_pr(task, 91, old_sha)
        self.assertEqual(stale.status_code, 409)
        self.assertIn("Stand hat sich geändert", stale.json()["detail"])
        task.refresh_from_db()
        self.assertEqual(task.forgejo_pr_approval["head_sha"], old_sha)
        self.assertEqual(task.comments.count(), 1)

        merge_url = f"/api/v1/ai/worker/worktree/{task.id}/pr/merge"
        blocked = self.client.post(merge_url, content_type="application/json")
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("aktuellen Pull-Request-Stand", blocked.json()["detail"])
        self.assertEqual(self.merge().json()["skipped"][0]["reason"], "approval_required")
        self.assertEqual(self.approve_linked_pr(task, 91, current_sha).status_code, 200)

        red_ci = _resp(200, {"state": "failure", "statuses": [{"context": "ci", "status": "failure"}]})
        requests.get.side_effect = [_resp(200, current_pr), red_ci] * 2
        blocked = self.client.post(merge_url, content_type="application/json")
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("CI-Prüfung des PR ist fehlgeschlagen", blocked.json()["detail"])
        self.assertEqual(self.merge().json()["skipped"][0]["reason"], "ci_failure")
        requests.post.assert_not_called()

    @patch("apps.tasks.services_forgejo.requests")
    def test_merge_uses_approved_head_and_task_order_and_checks_each_pr_again(self, requests):
        second = Task.objects.create(project=self.project, release=self.release, title="Second", position=2)
        first = Task.objects.create(project=self.project, release=self.release, title="First", position=1)
        TaskLink.objects.create(source_task=first, target_task=second, link_type="BLOCKS")
        for task in (second, first):
            requests.get.return_value = _resp(200, [self.pr(task.task_number, "a" * 40)])
            self.approve(task, "a" * 40)

        green = _resp(200, SUCCESSFUL_CI)
        requests.get.side_effect = [
            _resp(200, self.pr(first.task_number, "a" * 40)), green,
            _resp(200, self.pr(second.task_number, "a" * 40, mergeable=False)),
        ]
        requests.post.return_value = _resp(204)
        result = self.merge()
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual([item["task_id"] for item in result.json()["merged"]], [str(first.id)])
        skip = result.json()["skipped"][0]
        self.assertEqual((skip["task_id"], skip["reason"]), (str(second.id), "conflict"))
        self.assertIn("Mit main abgleichen", skip["message"])
        requests.post.assert_called_once()
        self.assertEqual(requests.post.call_args.args[0], f"{FORGEJO}/api/v1/repos/owner/repo/pulls/{first.task_number}/merge")
        self.assertEqual(requests.post.call_args.kwargs["json"]["head_commit_id"], "a" * 40)
        self.assertEqual(requests.post.call_args.kwargs["headers"]["Authorization"], "token test-token")
        self.assertFalse(requests.post.call_args.kwargs["allow_redirects"])
        first.refresh_from_db()
        self.assertTrue(first.forgejo_pr_merged)
        self.assertEqual(first.status, "REVIEW")
        self.assertIsNone(first.completed_at)

        requests.get.side_effect = [_resp(200, self.pr(second.task_number, "a" * 40)), green]
        result = self.merge().json()
        self.assertEqual([item["task_id"] for item in result["merged"]], [str(second.id)])
        self.assertEqual(requests.post.call_count, 2)
        self.release.refresh_from_db()
        self.assertEqual(self.release.status, "READY")
        self.merge()
        self.assertEqual(requests.post.call_count, 2)

    @patch("apps.tasks.services_forgejo.requests")
    def test_changed_head_needs_fresh_approval_and_ci_must_pass(self, requests):
        task = Task.objects.create(project=self.project, release=self.release, title="Task")
        pr = self.pr(task.task_number, "a" * 40)
        requests.get.return_value = _resp(200, [pr])
        self.approve(task, "a" * 40)

        pr = self.pr(task.task_number, "b" * 40)
        requests.get.return_value = _resp(200, pr)
        self.assertEqual(self.merge().json()["skipped"][0]["reason"], "approval_required")
        single = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/pr/merge", content_type="application/json")
        self.assertEqual(single.status_code, 409)
        requests.post.assert_not_called()

        requests.get.return_value = _resp(200, [pr])
        self.approve(task, "b" * 40)
        for state in ("pending", "failure", "unknown"):
            with self.subTest(state=state):
                ci = _resp(502) if state == "unknown" else _resp(
                    200, {"state": state, "statuses": [{"context": "ci", "status": state}]},
                )
                requests.get.side_effect = [_resp(200, pr), ci]
                self.assertEqual(self.merge().json()["skipped"][0]["reason"], f"ci_{state}")
        requests.get.side_effect = [_resp(200, pr), _resp(200, {
            "state": "pending", "statuses": [{"context": "ci", "status": "pending"}],
        })]
        single = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/pr/merge?allow_pending_ci=true", content_type="application/json")
        self.assertEqual(single.status_code, 409)
        self.assertIn("CI-Prüfung läuft noch", single.json()["detail"])
        requests.post.assert_not_called()

    @patch("apps.tasks.services_forgejo.requests")
    def test_release_merge_requires_ci_for_current_head(self, requests):
        task = Task.objects.create(project=self.project, release=self.release, title="Task")
        head = "a" * 40
        pr = self.pr(task.task_number, head)
        requests.get.return_value = _resp(200, [pr])
        self.approve(task, head)
        requests.get.side_effect = [_resp(200, pr), _resp(200, {"statuses": []})]
        requests.post.return_value = _resp(204)

        response = self.merge()

        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result["merged"], [])
        self.assertEqual(result["skipped"][0]["reason"], "ci_none")
        self.assertTrue(requests.get.call_args.args[0].endswith(f"/commits/{head}/status"))
        requests.post.assert_not_called()
        task.refresh_from_db()
        self.assertFalse(task.forgejo_pr_merged)

    @patch("apps.tasks.services_forgejo.requests")
    def test_approval_is_bound_to_the_same_repository(self, requests):
        task = Task.objects.create(project=self.project, release=self.release, title="Task")
        pr = self.pr(task.task_number, "a" * 40)
        requests.get.return_value = _resp(200, [pr])
        self.approve(task, "a" * 40)

        self.project.git_url = f"{FORGEJO}/owner/other.git"
        self.project.save(update_fields=["git_url"])
        requests.get.return_value = _resp(200, pr)
        self.assertEqual(self.merge().json()["skipped"][0]["reason"], "approval_required")
        requests.post.assert_not_called()

        self.project.git_url = "https://off-instance.test/owner/repo.git"
        self.project.save(update_fields=["git_url"])
        requests.reset_mock()
        self.assertEqual(self.merge().json()["skipped"][0]["reason"], "forgejo_error")
        requests.get.assert_not_called()
        requests.post.assert_not_called()

    @patch("apps.tasks.services_forgejo.requests")
    def test_release_and_single_merge_cannot_run_concurrently(self, requests):
        task = Task.objects.create(project=self.project, release=self.release, title="Task")
        pr = self.pr(task.task_number, "a" * 40)
        requests.get.return_value = _resp(200, [pr])
        self.approve(task, "a" * 40)

        def merge_on_forgejo(*args, **kwargs):
            single = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/pr/merge", content_type="application/json")
            self.assertEqual(single.status_code, 409)
            return _resp(204)

        requests.get.side_effect = [_resp(200, pr), _resp(200, SUCCESSFUL_CI)]
        requests.post.side_effect = merge_on_forgejo
        self.assertEqual(self.merge().json()["merged"][0]["task_id"], str(task.id))
        requests.post.assert_called_once()

    @patch("apps.tasks.services_forgejo.requests")
    def test_pr_status_and_delayed_webhook_preserve_later_task_status(self, requests):
        from apps.cicd.services_forgejo import process_forgejo_webhook

        task = Task.objects.create(
            project=self.project, release=self.release, title="Task", status="DONE", forgejo_pr_number=12,
        )
        pr = self.pr(12, "a" * 40, state="closed", merged=True, body=str(task.id))
        requests.get.return_value = _resp(200, pr)
        self.client.get(f"/api/v1/ai/worker/worktree/{task.id}/pr")
        process_forgejo_webhook("pull_request", {"action": "closed", "pull_request": pr})
        process_forgejo_webhook("pull_request", {"action": "synchronize", "pull_request": pr})
        task.refresh_from_db()
        self.assertTrue(task.forgejo_pr_merged)
        self.assertEqual(task.status, "DONE")

    @patch("apps.tasks.services_forgejo.requests")
    def test_approval_rejects_a_head_other_than_the_published_commit(self, requests):
        task = Task.objects.create(project=self.project, release=self.release, title="Task", status="REVIEW")
        branch = f"ai/{task.task_key.lower()}"
        requests.get.return_value = _resp(200, [self.pr(task.task_number, "b" * 40)])
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch") as publish:
            publish.return_value = {"success": True, "branch": branch, "base_branch": "main", "head_sha": "a" * 40}
            result = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/approve", data={}, content_type="application/json").json()
        self.assertFalse(result["success"])
        task.refresh_from_db()
        self.assertEqual(task.status, "REVIEW")

    @patch("apps.tasks.services_forgejo.requests")
    def test_single_merge_cannot_override_the_active_release(self, requests):
        self.release.order = 1
        self.release.save()
        later = ProjectRelease.objects.create(project=self.project, version="v2", title="Next", order=2)
        task = Task.objects.create(project=self.project, release=later, title="Task")
        pr = self.pr(task.task_number, "a" * 40)
        requests.get.return_value = _resp(200, [pr])
        self.approve(task, "a" * 40)
        requests.get.return_value = _resp(200, pr)
        result = self.client.post(
            f"/api/v1/ai/worker/worktree/{task.id}/pr/merge",
            data={"override_stage3": True, "override_reason": "Ausnahme für späteres Release"},
            content_type="application/json",
        )
        self.assertEqual(result.status_code, 409)
        self.assertIn(self.release.version, result.json()["detail"])
        requests.post.assert_not_called()

    @patch("apps.tasks.services_forgejo.requests")
    def test_merge_conflict_reported_when_forgejo_rejects_after_preflight(self, requests):
        task = Task.objects.create(project=self.project, release=self.release, title="Task")
        pr = self.pr(task.task_number, "a" * 40)
        requests.get.return_value = _resp(200, [pr])
        self.approve(task, "a" * 40)
        requests.get.side_effect = [_resp(200, pr), _resp(200, SUCCESSFUL_CI)]
        requests.post.return_value = _resp(409)
        result = self.merge().json()
        self.assertEqual(result["merged"], [])
        self.assertEqual(result["skipped"][0]["reason"], "conflict")
        self.assertIn("Mit main abgleichen", result["skipped"][0]["message"])
        task.refresh_from_db()
        self.assertFalse(task.forgejo_pr_merged)

    @patch("apps.tasks.services_forgejo.requests")
    def test_application_merge_uses_same_release_order_as_project_route(self, requests):
        from apps.projects.models import Application, ProjectApplication

        app = Application.objects.create(name="TW application", git_url=self.project.git_url)
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        self.release.order = 1
        self.release.save()
        later = ProjectRelease.objects.create(application=app, version="v2", title="Next", order=2)
        task = Task.objects.create(application=app, release=later, title="Task")
        pr = self.pr(task.task_number, "a" * 40)
        requests.get.return_value = _resp(200, [pr])
        self.approve(task, "a" * 40)
        path = f"/api/v1/projects/applications/{app.id}/releases/{later.id}/merge"
        self.assertEqual(self.client.post(path, content_type="application/json").status_code, 409)
        requests.post.assert_not_called()

        self.release.status = "DEPLOYED_PROD"
        self.release.save()
        requests.get.side_effect = [_resp(200, pr), _resp(200, SUCCESSFUL_CI)]
        requests.post.return_value = _resp(204)
        result = self.client.post(path, content_type="application/json")
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["merged"][0]["task_id"], str(task.id))

    def test_webhook_cannot_mark_another_repositorys_pr_as_merged(self):
        from apps.cicd.services_forgejo import process_forgejo_webhook

        task = Task.objects.create(
            project=self.project, release=self.release, title="Task", status="APPROVED", forgejo_pr_number=12,
        )
        result = process_forgejo_webhook("pull_request", {
            "action": "closed",
            "pull_request": self.pr(12, "a" * 40, body=str(task.id), merged=True),
            "repository": {"html_url": f"{FORGEJO}/owner/other"},
        })
        self.assertFalse(result["handled"])
        task.refresh_from_db()
        self.assertFalse(task.forgejo_pr_merged)
        self.assertEqual(task.status, "APPROVED")

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService._call_remote_worktree")
    @patch("apps.tasks.services_forgejo.requests")
    def test_approval_publishes_for_the_release_target_branch(self, requests, worker):
        self.release.target_branch = "hotfix/v1"
        self.release.save()
        task = Task.objects.create(project=self.project, release=self.release, title="Task")
        self.project.repo_path = "/test/repo"
        self.project.save()
        branch = f"ai/{task.task_key.lower()}"
        worker.return_value = {
            "success": True, "pushed": True, "branch": branch, "base_branch": "hotfix/v1", "head_sha": "a" * 40,
        }
        requests.get.return_value = _resp(200, [self.pr(task.task_number, "a" * 40, base={"ref": "hotfix/v1"})])
        result = self.client.post(
            f"/api/v1/ai/worker/worktree/{task.id}/approve", data={}, content_type="application/json",
        )
        self.assertTrue(result.json()["success"])
        self.assertEqual(worker.call_args.args[1]["base_branch"], "hotfix/v1")

    @patch("apps.tasks.services_forgejo.requests")
    def test_release_order_is_checked_again_after_ci_preflight(self, requests):
        self.release.order = 2
        self.release.save()
        task = Task.objects.create(project=self.project, release=self.release, title="Task")
        pr = self.pr(task.task_number, "a" * 40)
        requests.get.return_value = _resp(200, [pr])
        self.approve(task, "a" * 40)

        def get_pr_or_ci(url, **kwargs):
            if "/commits/" not in url:
                return _resp(200, pr)
            ProjectRelease.objects.create(project=self.project, version="hotfix", title="Hotfix", order=1)
            return _resp(200, SUCCESSFUL_CI)

        requests.get.side_effect = get_pr_or_ci
        result = self.merge().json()
        self.assertEqual(result["merged"], [])
        self.assertEqual(result["skipped"][0]["reason"], "merge_scope_changed")
        requests.post.assert_not_called()

    @patch("apps.tasks.services_forgejo.requests")
    def test_releases_of_other_target_applications_in_same_project_do_not_block_merge(self, requests):
        from ninja.errors import HttpError

        from apps.projects.models import ProjectApplication
        from apps.projects.services_release_merge import ensure_active_release

        primary_app = Application.objects.create(name="Haupt-App", git_url=self.project.git_url)
        secondary_app = Application.objects.create(name="Neben-App", git_url=f"{FORGEJO}/owner/secondary.git")
        ProjectApplication.objects.create(project=self.project, application=primary_app, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=secondary_app, is_primary=False)

        # Älteres Legacy-Projekt-Release (gehört zur Hauptanwendung) und ein späteres Release der Neben-Anwendung
        # im selben Projekt dürfen sich gegenseitig nicht blockieren.
        self.release.order = 1
        self.release.save(update_fields=["order"])
        secondary_active = ProjectRelease.objects.create(
            project=self.project, application=secondary_app, version="sec-1", title="Neben 1", order=2,
        )
        secondary_later = ProjectRelease.objects.create(
            application=secondary_app, version="sec-2", title="Neben 2", order=3,
        )

        ensure_active_release(self.release)
        ensure_active_release(secondary_active)
        with self.assertRaises(HttpError) as ctx:
            ensure_active_release(secondary_later)
        self.assertIn("sec-1", ctx.exception.message)

        task = Task.objects.create(
            project=self.project, application=secondary_app, release=secondary_active, title="Neben-Task",
        )
        pr = self.pr(task.task_number, "a" * 40)
        requests.get.return_value = _resp(200, [pr])
        self.approve(task, "a" * 40)

        merge_check = self.client.get(f"/api/v1/ai/worker/worktree/{task.id}/pr/merge-check").json()
        self.assertTrue(merge_check["ok_to_merge"], merge_check)
        self.assertEqual(merge_check["earlier_open_releases"], [])
        self.assertIsNone(merge_check["hard_block_reason"])

        requests.get.return_value = _resp(200, pr)
        gate = self.client.get(f"/api/v1/projects/applications/{secondary_app.id}/releases/{secondary_active.id}/gate").json()
        self.assertTrue(gate["is_active"], gate)
        self.assertTrue(gate["merge_allowed"], gate)

        later_task = Task.objects.create(application=secondary_app, release=secondary_later, title="Später Neben-Task")
        later_check = self.client.get(f"/api/v1/ai/worker/worktree/{later_task.id}/pr/merge-check").json()
        self.assertFalse(later_check["ok_to_merge"])
        self.assertEqual([rel["version"] for rel in later_check["earlier_open_releases"]], ["sec-1"])
        self.assertIn("sec-1", later_check["hard_block_reason"])

        # Ein älteres Legacy-Projekt-Release, bei dem secondary_app Hauptanwendung ist, sperrt weiterhin.
        secondary_home = Project.objects.create(name="Neben-Hauptprojekt", git_url=secondary_app.git_url)
        ProjectApplication.objects.create(project=secondary_home, application=secondary_app, is_primary=True)
        secondary_legacy = ProjectRelease.objects.create(
            project=secondary_home, version="sec-0", title="Alt Neben", order=1,
        )
        with self.assertRaises(HttpError) as ctx:
            ensure_active_release(secondary_active)
        self.assertIn("sec-0", ctx.exception.message)
        secondary_legacy.status = "DEPLOYED_PROD"
        secondary_legacy.save(update_fields=["status"])

        requests.get.side_effect = [_resp(200, pr), _resp(200, SUCCESSFUL_CI)]
        requests.post.return_value = _resp(204)
        response = self.client.post(f"/api/v1/projects/applications/{secondary_app.id}/releases/{secondary_active.id}/merge", content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([item["task_id"] for item in response.json()["merged"]], [str(task.id)])

        # Umgekehrt darf ein früheres Release der Neben-Anwendung das aktive Release der Hauptanwendung nicht blockieren.
        primary_active = ProjectRelease.objects.create(
            project=self.project, application=primary_app, version="v2", title="Haupt 2", order=5,
        )
        self.release.status = "DEPLOYED_PROD"
        self.release.save(update_fields=["status"])
        ensure_active_release(primary_active)

    def test_project_release_without_primary_app_is_isolated_from_application_releases(self):
        from ninja.errors import HttpError

        from apps.projects.services_release_merge import ensure_active_release

        app = Application.objects.create(name="Separate-App", git_url=f"{FORGEJO}/owner/separate.git")
        self.release.order = 2
        self.release.save(update_fields=["order"])
        app_release = ProjectRelease.objects.create(
            project=self.project, application=app, version="app-1", title="App 1", order=1,
        )
        later_project_release = ProjectRelease.objects.create(
            project=self.project, version="v2", title="Projekt 2", order=3,
        )

        ensure_active_release(self.release)
        ensure_active_release(app_release)
        with self.assertRaises(HttpError) as ctx:
            ensure_active_release(later_project_release)
        self.assertIn(self.release.version, ctx.exception.message)

    def test_dummy_merge_check_for_secondary_app_is_not_blocked_by_primary_app_release(self):
        from apps.projects.models import ProjectApplication

        primary_app = Application.objects.create(name="Dummy-Haupt", git_url=self.project.git_url)
        secondary_app = Application.objects.create(name="Dummy-Neben", git_url=f"{FORGEJO}/owner/dummy-sec.git")
        ProjectApplication.objects.create(project=self.project, application=primary_app, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=secondary_app, is_primary=False)

        self.release.order = 1
        self.release.save(update_fields=["order"])
        secondary_active = ProjectRelease.objects.create(
            project=self.project, application=secondary_app, version="sec-1", title="Neben 1", order=2,
        )
        secondary_future = ProjectRelease.objects.create(
            application=secondary_app, version="sec-2", title="Neben 2", order=3,
        )
        task = Task.objects.create(
            project=self.project, application=secondary_app, release=secondary_future,
            title="Dummy Neben", ui_phase="DUMMY", status="REVIEW", forgejo_pr_number=77,
        )
        check = self.client.get(f"/api/v1/ai/worker/worktree/{task.pk}/pr/merge-check").json()
        self.assertTrue(check["ok_to_merge"], check)
        self.assertIsNone(check["hard_block_reason"])
        self.assertEqual(secondary_active.order, 2)
