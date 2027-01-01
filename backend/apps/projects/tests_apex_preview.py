"""PR-Vorschauen verwenden den Forgejo-Head und einen eigenen APEX-Platz."""
import os
from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.cicd.services_forgejo import mark_pr_merged
from apps.projects import apex, secret_box, services_apex
from apps.projects.models import Project, ProjectStage
from apps.projects.tests_apex_stage import KEY, make_wallet
from apps.tasks.models import Task


SHA = "a" * 40


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="",
    FORGEJO_BASE_URL="http://192.0.2.221:3030",
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183", "watchtower"],
    WORKER_HOST="192.0.2.183",
)
class ApexPreviewTests(TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {secret_box.KEY_ENV: KEY, "APEX_PREVIEW_APP_ID_BASE": "9100"})
        env.start()
        self.addCleanup(env.stop)
        self.project = Project.objects.create(
            name="APEX", git_url="http://192.0.2.221:3030/team/apex.git", repo_path="/home/runner/repos/apex",
        )
        self.stage = ProjectStage.objects.create(
            project=self.project, name="apextest", deploy_kind="apex", role="TEST", stage_type="staging",
            apex_app_id=100, apex_db_user="ADMIN", apex_workspace="TW_TEST", apex_parsing_schema="TW_TEST",
            target_url="https://apex.example.test/ords/r/tw_test/app/home",
        )
        apex.store_credentials(self.stage, db_password="Test-Passwort", wallet_bytes=make_wallet(), wallet_filename="w.zip")
        self.started = []
        background = patch.object(services_apex, "run_in_background", lambda fn, *args: self.started.append((fn, args)))
        background.start()
        self.addCleanup(background.stop)
        self.pr = patch("apps.tasks.services_forgejo.get_pr")
        self.get_pr = self.pr.start()
        self.addCleanup(self.pr.stop)
        self.get_pr.side_effect = lambda task, **_: {
            "number": task.forgejo_pr_number, "state": "open", "merged": False, "head_sha": SHA,
        }

    def task(self, pr_number):
        return Task.objects.create(project=self.project, title="APEX-Änderung", status="REVIEW", forgejo_pr_number=pr_number)

    def start(self, task):
        return self.client.post(f"/api/v1/ai/worker/worktree/{task.pk}/pr/apex-preview", content_type="application/json")

    def run_pending(self):
        fn, args = self.started.pop(0)
        fn(*args)

    def test_imports_exact_pr_head_into_separate_app_and_removes_it_after_merge(self):
        task = self.task(12)
        response = self.start(task)
        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(response.json()["app_id"], 9100)
        self.assertEqual(self.start(task).json()["app_id"], 9100)
        self.assertEqual(len(self.started), 1)
        with patch.object(services_apex, "_worker_post", return_value={"success": True}) as worker:
            self.run_pending()
            route, payload, _ = worker.call_args.args
            self.assertEqual(route, "/apex/preview/import")
            self.assertEqual((payload["app_id"], payload["commit"]), (9100, SHA))
            self.assertEqual(payload["workspace"], "TW_TEST")
            self.assertEqual(payload["dummy_mode"], "off")
            self.assertTrue(mark_pr_merged(task))
            self.run_pending()
            route, cleanup, _ = worker.call_args.args
            self.assertEqual(route, "/apex/preview/delete")
            self.assertEqual((cleanup["app_id"], cleanup["preview_key"]), (9100, payload["preview_key"]))
        task.refresh_from_db()
        self.stage.refresh_from_db()
        self.assertTrue(task.forgejo_pr_merged)
        self.assertEqual(task.status, "REVIEW")
        self.assertEqual(self.stage.apex_app_id, 100)

    def test_rejects_fifth_reservation_and_never_uses_production(self):
        tasks = [self.task(number) for number in range(1, 6)]
        self.stage.role = "PROD"
        self.stage.save(update_fields=["role"])
        self.assertEqual(self.start(tasks[0]).status_code, 404)
        self.stage.role = "TEST"
        self.stage.save(update_fields=["role"])
        self.assertEqual([self.start(task).json()["app_id"] for task in tasks[:4]], [9100, 9101, 9102, 9103])
        self.assertEqual(self.start(tasks[4]).status_code, 409)

    def test_refresh_reuses_app_and_sets_stage_options(self):
        task = self.task(12)
        self.assertEqual(self.start(task).status_code, 202)
        with patch.object(services_apex, "_worker_post", return_value={"success": True}) as worker:
            self.run_pending()
            self.get_pr.side_effect = None
            self.get_pr.return_value = {"number": 12, "state": "open", "merged": False, "head_sha": "b" * 40}
            self.stage.dummy_mode = "list"
            self.stage.dummy_task_numbers = [task.task_number]
            self.stage.save(update_fields=["dummy_mode", "dummy_task_numbers"])
            self.assertEqual(self.start(task).json()["app_id"], 9100)
            self.run_pending()
            _, payload, _ = worker.call_args.args
        self.assertEqual((payload["app_id"], payload["commit"]), (9100, "b" * 40))
        self.assertEqual((payload["dummy_mode"], payload["dummy_task_numbers"]), ("list", [task.task_number]))

    def test_merge_during_import_keeps_slot_until_cleanup_succeeds(self):
        from apps.projects import services_apex_preview
        from apps.projects.models_apex import ApexPreview

        task = self.task(12)
        self.assertEqual(self.start(task).status_code, 202)

        def finish_import(route, *_, **kwargs):
            self.assertEqual(route, "/apex/preview/import")
            mark_pr_merged(task)
            self.run_pending()
            self.assertTrue(ApexPreview.objects.filter(task=task, cleanup_requested=True).exists())
            return {"success": True}

        with patch.object(services_apex, "_worker_post", side_effect=finish_import):
            self.run_pending()
        services_apex_preview.tick()
        with patch.object(services_apex, "_worker_post", return_value={"success": False, "message": "offline"}):
            self.run_pending()
        self.assertEqual(ApexPreview.objects.get(task=task).status, "failed")
