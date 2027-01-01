from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.cicd.services_forgejo import mark_pr_merged, process_forgejo_webhook
from apps.projects.models import Application
from apps.tasks.models import Task

from . import pr_previews
from .models_preview import PreviewSlot

BASE = "http://forgejo.test"
SHA = "a" * 40


@override_settings(FORGEJO_BASE_URL=BASE, DEPLOY_ALLOWED_HOSTS=["worker.test"])
class PrPreviewTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        app = Application.objects.create(
            name="Web", dummy_profile="WEB_MOCK", git_url=f"{BASE}/team/web.git",
            repo_path="/home/runner/repos/web",
        )
        self.task = Task.objects.create(
            title="Web-Vorschau", application=app, ui_phase=Task.UiPhase.DUMMY, status="REVIEW",
            forgejo_pr_number=12,
        )
        self.pr = {
            "number": 12, "state": "open", "merged": False, "head_sha": SHA,
            "base_ref": "dummy", "url": f"{BASE}/team/web/pulls/12",
        }
        get_pr = patch("apps.git_server.forgejo.pulls.get_pr", return_value=self.pr)
        get_pr.start()
        self.addCleanup(get_pr.stop)
        scheduler = patch.object(pr_previews, "run_in_background", side_effect=lambda fn, pk: fn(pk))
        scheduler.start()
        self.addCleanup(scheduler.stop)

    def test_autostart_reuses_slot_for_a_new_head_and_leaves_other_phases_alone(self):
        Task.objects.create(
            title="Umsetzung", application=self.task.application, status="REVIEW",
            ui_phase=Task.UiPhase.UMSETZUNG, forgejo_pr_number=13,
        )
        with patch.object(pr_previews, "_worker", side_effect=self.worker_started) as worker:
            pr_previews.tick()
            slot = PreviewSlot.objects.get()
            self.assertEqual((slot.task, slot.commit_sha, slot.status), (self.task, SHA, "ready"))
            pr_previews.tick()
            worker.assert_called_once()
            self.pr["head_sha"] = "b" * 40
            self.assertEqual(pr_previews.status(self.task, self.pr)["status"], "queued")
            self.tick_due()
            slot.refresh_from_db()
            self.assertEqual((slot.commit_sha, slot.status), ("b" * 40, "ready"))
            self.assertEqual(worker.call_args.args[1]["slug"], slot.slug)

    def test_close_then_reopen_stops_and_restarts_the_same_pr_slot(self):
        with patch.object(pr_previews, "_worker", side_effect=self.worker_started) as worker:
            pr_previews.tick()
            slot = PreviewSlot.objects.get()
            self.pr["state"] = "closed"
            process_forgejo_webhook("pull_request", {
                "action": "closed", "repository": {"html_url": f"{BASE}/team/web"},
                "pull_request": {"number": 12, "body": str(self.task.pk)},
            })
            slot.refresh_from_db()
            self.assertTrue(slot.cleanup_requested)
            pr_previews.tick()
            worker.assert_called_with(
                "preview/pr-stop", {"slug": slot.slug, "repo_path": slot.repo_path}, timeout=90,
            )
            self.pr["state"] = "open"
            self.tick_due()
            self.assertEqual(PreviewSlot.objects.get().status, "ready")

    def test_merge_during_build_retries_failed_cleanup_and_preserves_review(self):
        def worker(action, payload, **kwargs):
            if action == "preview/pr-start":
                mark_pr_merged(self.task)
                return self.worker_started(action, payload)
            return {"success": False}

        with patch.object(pr_previews, "_worker", side_effect=worker):
            pr_previews.tick()
            self.assertTrue(PreviewSlot.objects.get().cleanup_requested)
            self.tick_due()
            self.assertTrue(PreviewSlot.objects.get().cleanup_requested)
        with patch.object(pr_previews, "_worker", return_value={"success": True}) as stop:
            self.tick_due()
        self.assertEqual(stop.call_args.args[0], "preview/pr-stop")
        self.assertFalse(PreviewSlot.objects.exists())
        self.task.refresh_from_db()
        self.assertTrue(self.task.forgejo_pr_merged)
        self.assertEqual(self.task.status, "REVIEW")

    def test_open_link_revalidates_current_worker_slot_before_redirecting(self):
        with patch.object(pr_previews, "_worker", side_effect=self.worker_started):
            pr_previews.tick()
        slot = PreviewSlot.objects.get()
        endpoint = f"/api/v1/ai/worker/worktree/{self.task.pk}/pr/preview"
        with (
            patch("apps.tasks.services_forgejo.get_pr", return_value=self.pr),
            patch.object(pr_previews, "_worker", return_value={
                "success": True, "running": True, "slug": slot.slug,
                "commit_sha": SHA, "preview_url": "http://worker.test:3101",
            }) as worker,
        ):
            response = self.client.get(endpoint)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response["Location"], "http://worker.test:3101")
            worker.return_value["slug"] = "other-slot"
            self.assertEqual(self.client.get(endpoint).status_code, 404)
            worker.return_value.update(slug=slot.slug, preview_url="http://other.test:3101")
            self.assertEqual(self.client.get(endpoint).status_code, 404)

    def tick_due(self):
        PreviewSlot.objects.update(next_check_at=timezone.now())
        pr_previews.tick()

    def worker_started(self, action, payload, **kwargs):
        if action == "preview/pr-start":
            self.assertEqual(payload["pr_number"], 12)
            self.assertEqual(payload["repo_path"], "/home/runner/repos/web")
            self.assertEqual(payload["commit_sha"], self.pr["head_sha"])
            return {"success": True, "running": True, "slug": payload["slug"], "commit_sha": payload["commit_sha"]}
        return {"success": True}
