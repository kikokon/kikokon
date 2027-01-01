import requests
from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.cicd import services_forgejo
from apps.projects import services_apex, services_container, services_worker_release
from apps.projects.models import ApexJob, Project, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.tasks.models import Task

from .models_preview import PreviewWorker
from .models_workers import TaskWorkerBinding, Worker
from .sandbox_service import TaskWorktreeService
from .worker_selection import MissingSpecialCapability, SpecialWorkerError, special_worker
from .worker_service import CLI_WORKER_DISABLED_MESSAGE, WOL_DISABLED_MESSAGE, WorkerService

FIRST = "https://example.org"
SECOND = "https://other.example.org"


@override_settings(
    WORKER_ALLOWED_URLS=[FIRST, SECOND], DEPLOY_ALLOWED_HOSTS=["example.org", "other.example.org"],
    FORGEJO_BASE_URL=FIRST,
)
class SpecialWorkerTests(TestCase):
    def setUp(self):
        self.first = Worker.objects.create(
            name="A", address=FIRST, capabilities=["jobs"], status_checked_at=timezone.now(), reachable=True,
        )
        self.second = Worker.objects.create(
            name="B", address=SECOND, position=1, capabilities=["apex", "preview", "self_update"],
            status_checked_at=timezone.now(), reachable=True, repo_root="/data",
        )
        self.project = Project.objects.create(
            name="P", is_self=True, git_url=f"{FIRST}/team/repo.git", repo_path="/work/repo",
        )
        self.task = Task.objects.create(title="T", project=self.project)
        self.get = self.enterContext(patch("requests.get", side_effect=self.status))
        self.post = self.enterContext(patch("requests.post", return_value=Mock(
            status_code=200, json=Mock(return_value={"success": True, "running": True}),
        )))

    def status(self, url, **kwargs):
        worker = Worker.objects.get(address=url.removesuffix("/status"))
        return Mock(status_code=200, json=Mock(return_value={"capabilities": worker.capabilities}))

    def test_apex_skips_first_worker(self):
        result = services_apex._worker_post("/apex/ping", {}, 5)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.post.call_args.args[0], SECOND + "/apex/ping")
        self.assertEqual([call.args[0] for call in self.get.call_args_list], [SECOND + "/status"])

    def test_legacy_agent_uses_reported_capabilities_without_extending_cache(self):
        self.first.capabilities = ["cli_versions"]
        self.first.save(update_fields=["capabilities"])
        for route in ("/container/smoke", "/container/e2e"):
            self.assertTrue(services_container._worker_post(route, {}, 5)["success"])
            self.assertEqual(self.post.call_args.args[0], FIRST + route)
        self.assertTrue(WorkerService().sleep()["success"])
        self.assertEqual(self.post.call_args.args[0], FIRST + "/sleep")
        self.first.refresh_from_db()
        self.assertEqual(self.first.capabilities, ["cli_versions"])
        services_apex._worker_post("/apex/ping", {}, 5)
        self.assertEqual(self.post.call_args.args[0], SECOND + "/apex/ping")

    def test_no_capable_worker(self):
        self.second.delete()
        result = services_apex._worker_post("/apex/ping", {}, 5)
        self.assertFalse(result["success"])
        self.assertIn("apex", result["message"])
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_explicit_worker_cannot_bypass_capability_check(self):
        worker = WorkerService(self.first)
        self.assertFalse(services_apex._worker_post("/apex/ping", {}, 5, worker)["success"])
        self.assertFalse(services_container._worker_post("/container/e2e", {}, 5, worker)["success"])
        self.assertFalse(worker.sleep()["success"])
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_status_change_before_call_prevents_post(self):
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=200, json=Mock(return_value={"capabilities": []}))
        result = services_apex._worker_post("/apex/ping", {}, 5)
        self.assertIn("apex", result["message"])
        self.post.assert_not_called()

    def test_unreachable_unknown_worker_retries_when_awake(self):
        self.second.delete()
        Worker.objects.filter(pk=self.first.pk).update(status_checked_at=None, capabilities=[])
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=503)
        deployment = self.deployment()
        with patch.object(WorkerService, "wake", return_value={"is_awake": False}):
            services_worker_release.request_worker_update(deployment)
        deployment.refresh_from_db()
        self.assertEqual(deployment.worker_update["state"], "PENDING")
        self.post.assert_not_called()

        # Innerhalb des bestehenden Abstands kein sofortiger zweiter Versuch.
        calls_before = self.get.call_count
        services_worker_release.request_worker_update(deployment)
        self.assertEqual(self.get.call_count, calls_before)

        deployment.worker_update["attempted_at"] = (
            timezone.now() - services_worker_release.RETRY_INTERVAL - timedelta(seconds=10)
        ).isoformat()
        deployment.save(update_fields=["worker_update"])
        self.get.return_value = Mock(status_code=200, json=Mock(return_value={"capabilities": ["self_update"]}))
        self.post.return_value = Mock(status_code=202, json=Mock(return_value={"success": True}))

        services_worker_release.request_worker_update(deployment)
        deployment.refresh_from_db()
        self.assertEqual(deployment.worker_update["state"], "PENDING")
        self.assertIn("angestoßen", deployment.worker_update["message"])
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worker/self-update")

    def test_unreachable_legacy_worker_host_retries_when_awake(self):
        Worker.objects.all().delete()
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=503)
        deployment = self.deployment()
        with (
            self.settings(WORKER_HOST="example.org", WORKER_ALLOWED_URLS=["http://example.org:8099"]),
            patch.object(WorkerService, "_probe_host_reachable", return_value=False),
            patch.object(WorkerService, "wake", return_value={"is_awake": False}),
        ):
            services_worker_release.request_worker_update(deployment)
        deployment.refresh_from_db()
        self.assertEqual(deployment.worker_update["state"], "PENDING")
        self.post.assert_not_called()

        deployment.worker_update["attempted_at"] = (
            timezone.now() - services_worker_release.RETRY_INTERVAL - timedelta(seconds=10)
        ).isoformat()
        deployment.save(update_fields=["worker_update"])
        self.get.return_value = Mock(status_code=200, json=Mock(return_value={"capabilities": ["cli_versions"]}))
        self.post.return_value = Mock(status_code=202, json=Mock(return_value={"success": True}))
        with self.settings(WORKER_HOST="example.org", WORKER_ALLOWED_URLS=["http://example.org:8099"]):
            services_worker_release.request_worker_update(deployment)
        deployment.refresh_from_db()
        self.assertEqual(deployment.worker_update["state"], "PENDING")
        self.assertIn("angestoßen", deployment.worker_update["message"])
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.args[0], "http://example.org:8099/worker/self-update")

    def test_special_worker_unconfirmed_is_retryable_and_only_confirmed_missing_skips(self):
        Worker.objects.filter(pk=self.second.pk).update(status_checked_at=None, capabilities=[])
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=503)
        with patch.object(WorkerService, "wake", return_value={"is_awake": False}):
            with self.assertRaises(SpecialWorkerError) as ctx:
                special_worker("self_update")
            self.assertNotIsInstance(ctx.exception, MissingSpecialCapability)

        # Erst wenn alle Worker geantwortet haben oder bekannt sind und keiner die Fähigkeit meldet -> SKIPPED.
        self.get.return_value = Mock(status_code=200, json=Mock(return_value={"capabilities": ["jobs"]}))
        deployment = self.deployment()
        with self.assertRaises(MissingSpecialCapability):
            special_worker("self_update")
        services_worker_release.request_worker_update(deployment)
        deployment.refresh_from_db()
        self.assertEqual(deployment.worker_update["state"], "SKIPPED")
        self.post.assert_not_called()

    def test_first_status_before_selection(self):
        Worker.objects.filter(pk=self.first.pk).update(status_checked_at=None, capabilities=[])
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=200, json=Mock(return_value={"capabilities": ["apex"]}))
        services_apex._worker_post("/apex/ping", {}, 5)
        self.assertEqual(self.get.call_args.args[0], FIRST + "/status")
        self.assertEqual(self.post.call_args.args[0], FIRST + "/apex/ping")

    def test_sleeping_worker_is_woken(self):
        Worker.objects.filter(pk=self.second.pk).update(reachable=False)
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=503)
        with patch.object(WorkerService, "wake", autospec=True, return_value={
            "is_awake": True, "status": {"is_awake": True, "capabilities": ["apex"]},
        }) as wake:
            services_apex._worker_post("/apex/ping", {}, 5)
        self.assertEqual(wake.call_args.args[0].worker_id, self.second.pk)
        self.assertEqual(self.post.call_args.args[0], SECOND + "/apex/ping")

    def test_bound_worktree_without_preview(self):
        TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        result = TaskWorktreeService().start_preview(self.task)
        self.assertFalse(result["success"])
        self.assertIn("preview", result["message"])
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_bound_preview_checks_capability_before_repo_path(self):
        Worker.objects.filter(pk=self.second.pk).update(capabilities=[], repo_root="")
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        TaskWorkerBinding.objects.create(task=self.task, worker=self.second)
        service = TaskWorktreeService()
        for action in (service.start_preview, service.get_preview_status, service.stop_preview):
            result = action(self.task)
            self.assertFalse(result["success"])
            self.assertIn("preview", result["message"])
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_legacy_preview_on_single_worker(self):
        self.second.delete()
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["cli_versions"])
        result = TaskWorktreeService().start_preview(self.task)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/start")

    def test_preview_stays_on_start_worker_after_reordering(self):
        result = TaskWorktreeService().start_preview(self.task)
        self.assertTrue(result["success"], result)
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        TaskWorktreeService().get_preview_status(self.task)
        TaskWorktreeService().stop_preview(self.task)
        self.assertEqual([call.args[0] for call in self.post.call_args_list], [
            SECOND + "/worktree/preview/" + action for action in ("start", "status", "stop")
        ])
        self.assertEqual(self.post.call_args_list[0].kwargs["json"]["repo_path"], "/data/repo")

    def test_pr_preview_keeps_worker_for_status_and_cleanup(self):
        from .pr_previews import _worker

        payload = {"slug": "pr-test", "repo_path": "/data/repo"}
        self.assertTrue(_worker("preview/pr-start", payload, wake=True)["success"])
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        self.assertTrue(_worker("preview/status", {"slug": "pr-test"})["success"])
        self.assertTrue(_worker("preview/pr-stop", payload)["success"])
        self.assertEqual([call.args[0] for call in self.post.call_args_list], [
            SECOND + "/worktree/preview/" + action for action in ("pr-start", "status", "pr-stop")
        ])

    def test_pr_preview_uses_bound_worker_and_its_repo(self):
        from .pr_previews import _worker

        TaskWorkerBinding.objects.create(task=self.task, worker=self.second)
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        payload = {"slug": "pr-test", "repo_path": self.project.repo_path}
        result = _worker("preview/pr-start", payload, wake=True, task=self.task)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.post.call_args.args[0], SECOND + "/worktree/preview/pr-start")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "/data/repo")

    def test_apex_import_stays_on_selected_worker(self):
        stage = ProjectStage.objects.create(project=self.project, name="Test", deploy_kind="apex")
        job = ApexJob.objects.create(stage=stage, kind="IMPORT", commit_sha="a" * 40)

        def reply(*args, **kwargs):
            Worker.objects.filter(pk=self.first.pk).update(capabilities=["apex"])
            return Mock(status_code=200, json=Mock(return_value={"success": True}))

        self.post.side_effect = reply
        with patch.object(services_apex.apex, "connection_payload", return_value={}), \
                patch.object(services_apex, "on_success"):
            result = services_apex.run_job(job.pk)
        self.assertEqual(result.status, "DONE", result.message)
        self.assertEqual([call.args[0] for call in self.post.call_args_list], [
            SECOND + "/apex/validate", SECOND + "/apex/import",
        ])
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "/data/repo")

    def test_sleep_selects_first_worker_with_sleep(self):
        Worker.objects.filter(pk=self.second.pk).update(capabilities=["sleep"])
        result = WorkerService().sleep()
        self.assertTrue(result["success"], result)
        self.assertEqual(self.post.call_args.args[0], SECOND + "/sleep")

    def test_no_capability_in_status_without_registered_workers(self):
        Worker.objects.all().delete()
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=200, json=Mock(return_value={}))
        with self.settings(WORKER_HOST="example.org", WORKER_ALLOWED_URLS=["http://example.org:8099"]):
            result = services_apex._worker_post("/apex/ping", {}, 5)
        self.assertFalse(result["success"])
        self.assertIn("apex", result["message"])
        self.post.assert_not_called()

    def deployment(self):
        release = ProjectRelease.objects.create(project=self.project, version="1", title="R", order=1)
        stage = ProjectStage.objects.create(project=self.project, name="Prod", stage_type="production")
        update = services_worker_release.initial_worker_update(release, "a" * 40)
        return ReleaseStageDeployment.objects.create(release=release, stage=stage, stage_role="PROD", worker_update=update)

    def test_prod_update_only_on_capable_worker(self):
        services_worker_release.request_worker_update(self.deployment())
        self.assertEqual(self.post.call_args.args[0], SECOND + "/worker/self-update")
        self.assertEqual(self.get.call_args.args[0], SECOND + "/status")

    def test_prod_without_self_update_is_terminal(self):
        self.second.delete()
        deployment = self.deployment()
        message = services_worker_release.request_worker_update(deployment)
        self.assertIn("self_update", message)
        deployment.refresh_from_db()
        self.assertNotEqual(deployment.worker_update["state"], "PENDING")
        services_worker_release.request_worker_update(deployment)
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_preview_status_and_stop_do_not_wake_worker(self):
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=503)
        self.post.return_value = Mock(status_code=503)
        wake_reply = {"is_awake": True, "status": {"is_awake": True, "capabilities": ["preview"]}}
        with patch.object(WorkerService, "wake", autospec=True, return_value=wake_reply) as wake:
            status_res = TaskWorktreeService().get_preview_status(self.task)
            stop_res = TaskWorktreeService().stop_preview(self.task)
            self.assertFalse(status_res["success"])
            self.assertFalse(stop_res["success"])
            wake.assert_not_called()

            self.post.return_value = Mock(status_code=200, json=Mock(return_value={"success": True, "running": True}))
            start_res = TaskWorktreeService().start_preview(self.task)
            self.assertTrue(start_res["success"], start_res)
            wake.assert_called_once()
            self.assertEqual(self.post.call_args.args[0], SECOND + "/worktree/preview/start")

            wake.reset_mock()
            self.post.reset_mock()
            self.post.return_value = Mock(status_code=503)
            self.assertFalse(TaskWorktreeService().get_preview_status(self.task)["success"])
            self.assertFalse(TaskWorktreeService().stop_preview(self.task)["success"])
            wake.assert_not_called()

    def test_preview_move_keeps_status_on_last_start_and_updates_on_new_start(self):
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        self.assertTrue(TaskWorktreeService().start_preview(self.task)["success"])
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/start")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "/work/repo")

        TaskWorkerBinding.objects.filter(task=self.task).update(worker=self.second)
        self.assertTrue(TaskWorktreeService().get_preview_status(self.task)["success"])
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/status")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "/work/repo")

        self.post.reset_mock()
        restarted = TaskWorktreeService().start_preview(self.task)
        self.assertTrue(restarted["success"], restarted)
        self.assertEqual(
            [call.args[0] for call in self.post.call_args_list],
            [SECOND + "/worktree/preview/start", FIRST + "/worktree/preview/stop"],
        )
        self.assertEqual(self.post.call_args_list[0].kwargs["json"]["repo_path"], "/data/repo")
        self.assertEqual(self.post.call_args_list[1].kwargs["json"]["repo_path"], "/work/repo")

        self.assertTrue(TaskWorktreeService().get_preview_status(self.task)["success"])
        self.assertEqual(self.post.call_args.args[0], SECOND + "/worktree/preview/status")
        self.assertTrue(TaskWorktreeService().stop_preview(self.task)["success"])
        self.assertEqual(self.post.call_args.args[0], SECOND + "/worktree/preview/stop")

    def test_preview_stop_after_task_move_targets_last_start_worker(self):
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        self.assertTrue(TaskWorktreeService().start_preview(self.task)["success"])
        TaskWorkerBinding.objects.filter(task=self.task).update(worker=self.second)

        stopped = TaskWorktreeService().stop_preview(self.task)
        self.assertTrue(stopped["success"], stopped)
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/stop")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "/work/repo")

    def test_stale_preview_worker_does_not_block_worker_deletion(self):
        self.assertTrue(TaskWorktreeService().start_preview(self.task)["success"])
        self.second.delete()
        self.assertFalse(Worker.objects.filter(pk=self.second.pk).exists())

    def test_sleep_reports_already_sleeping_with_full_status(self):
        Worker.objects.filter(pk=self.second.pk).update(capabilities=["sleep"], wol_mac="00:11:22:33:44:55")
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=503)

        result = WorkerService().sleep()
        self.assertTrue(result["success"], result)
        self.assertFalse(result["is_awake"])
        self.assertEqual(result["message"], "Worker befindet sich bereits im S3 Deep Sleep.")
        self.assertEqual(result["status"]["host"], "other.example.org")
        self.assertEqual(result["status"]["mac"], "00:11:22:33:44:55")
        self.assertFalse(result["status"]["is_awake"])
        self.assertIn("status_detail", result["status"])
        self.assertEqual([call.args[0] for call in self.get.call_args_list], [SECOND + "/status"])
        self.post.assert_not_called()

    def test_sleep_legacy_worker_already_sleeping_returns_full_status(self):
        Worker.objects.all().delete()
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=503)
        with (
            self.settings(WORKER_HOST="example.org", WORKER_ALLOWED_URLS=["http://example.org:8099"]),
            patch.object(WorkerService, "_probe_host_reachable", return_value=False),
        ):
            result = WorkerService().sleep()
        self.assertTrue(result["success"], result)
        self.assertFalse(result["is_awake"])
        self.assertEqual(result["message"], "Worker befindet sich bereits im S3 Deep Sleep.")
        self.assertEqual(result["status"]["host"], "example.org")
        self.assertFalse(result["status"]["is_awake"])
        self.assertIn("status_detail", result["status"])
        self.post.assert_not_called()

    def test_sleep_single_unqueried_unreachable_worker_returns_full_status(self):
        self.second.delete()
        Worker.objects.filter(pk=self.first.pk).update(
            status_checked_at=None, capabilities=[], wol_mac="00:11:22:33:44:55",
        )
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=503)

        result = WorkerService().sleep()
        self.assertTrue(result["success"], result)
        self.assertFalse(result["is_awake"])
        self.assertEqual(result["message"], "Worker befindet sich bereits im S3 Deep Sleep.")
        self.assertEqual(result["status"]["host"], "example.org")
        self.assertEqual(result["status"]["mac"], "00:11:22:33:44:55")
        self.assertFalse(result["status"]["is_awake"])
        self.assertIn("status_detail", result["status"])
        self.post.assert_not_called()

    def test_preview_empty_repo_path_works_on_worker_without_repo_root(self):
        self.second.delete()
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["cli_versions"], repo_root="")
        task = Task.objects.create(title="Ohne Projekt", project=None)
        service = TaskWorktreeService()

        status_before = service.get_preview_status(task)
        self.assertTrue(status_before["success"], status_before)
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/status")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "")

        started = service.start_preview(task)
        self.assertTrue(started["success"], started)
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/start")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "")

        status_after = service.get_preview_status(task)
        self.assertTrue(status_after["success"], status_after)
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/status")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "")

        stopped = service.stop_preview(task)
        self.assertTrue(stopped["success"], stopped)
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/stop")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "")

    def test_failed_preview_start_after_move_keeps_stop_on_previous_worker(self):
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        slug = TaskWorktreeService()._task_slug(self.task)

        self.assertTrue(TaskWorktreeService().start_preview(self.task)["success"])
        self.assertEqual(PreviewWorker.objects.get(pk=slug).worker_id, self.first.pk)

        TaskWorkerBinding.objects.filter(task=self.task).update(worker=self.second)
        self.post.return_value = Mock(
            status_code=200, json=Mock(return_value={"success": False, "message": "Build fehlgeschlagen"}),
        )
        failed = TaskWorktreeService().start_preview(self.task)
        self.assertFalse(failed["success"])
        self.assertEqual(PreviewWorker.objects.get(pk=slug).worker_id, self.first.pk)

        self.post.side_effect = requests.ConnectionError("Worker B ausgefallen")
        failed_http = TaskWorktreeService().start_preview(self.task)
        self.assertFalse(failed_http["success"])
        self.assertEqual(PreviewWorker.objects.get(pk=slug).worker_id, self.first.pk)

        self.post.side_effect = None
        self.post.return_value = Mock(status_code=200, json=Mock(return_value={"success": True}))
        stopped = TaskWorktreeService().stop_preview(self.task)
        self.assertTrue(stopped["success"], stopped)
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/stop")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "/work/repo")
        self.assertFalse(PreviewWorker.objects.filter(pk=slug).exists())

    def test_successful_preview_start_after_move_stops_previous_worker_without_waking(self):
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        slug = TaskWorktreeService()._task_slug(self.task)

        self.assertTrue(TaskWorktreeService().start_preview(self.task)["success"])
        TaskWorkerBinding.objects.filter(task=self.task).update(worker=self.second)
        self.post.reset_mock()

        def status_a_sleeping(url, **kwargs):
            if url.startswith(FIRST):
                return Mock(status_code=503)
            return self.status(url, **kwargs)

        self.get.side_effect = status_a_sleeping
        with patch.object(WorkerService, "wake", autospec=True) as wake:
            restarted = TaskWorktreeService().start_preview(self.task)

        self.assertTrue(restarted["success"], restarted)
        wake.assert_not_called()
        self.assertEqual(
            [call.args[0] for call in self.post.call_args_list],
            [SECOND + "/worktree/preview/start", FIRST + "/worktree/preview/stop"],
        )
        self.assertEqual(self.post.call_args_list[0].kwargs["json"]["repo_path"], "/data/repo")
        self.assertEqual(self.post.call_args_list[1].kwargs["json"]["repo_path"], "/work/repo")
        entry = PreviewWorker.objects.get(pk=slug)
        self.assertEqual(entry.worker_id, self.second.pk)
        self.assertEqual(entry.repo_path, "/data/repo")

        # Auch wenn der frühere Worker beim Stoppen nicht erreichbar ist, bleibt der neue Start erfolgreich.
        TaskWorkerBinding.objects.filter(task=self.task).update(worker=self.first)
        self.get.side_effect = self.status

        def stop_b_offline(url, **kwargs):
            if url == SECOND + "/worktree/preview/stop":
                raise requests.ConnectionError("Worker B schläft")
            return Mock(status_code=200, json=Mock(return_value={"success": True, "running": True}))

        self.post.side_effect = stop_b_offline
        with patch.object(WorkerService, "wake", autospec=True) as wake:
            moved_back = TaskWorktreeService().start_preview(self.task)
        self.assertTrue(moved_back["success"], moved_back)
        wake.assert_not_called()
        self.assertEqual(PreviewWorker.objects.get(pk=slug).worker_id, self.first.pk)

    def test_preview_status_and_stop_reach_worker_when_status_is_slow_without_waking(self):
        slug = TaskWorktreeService()._task_slug(self.task)
        self.get.side_effect = requests.Timeout("status timeout > 1s")

        with patch.object(WorkerService, "wake", autospec=True) as wake:
            status_before = TaskWorktreeService().get_preview_status(self.task)
            stop_before = TaskWorktreeService().stop_preview(self.task)
            self.assertTrue(status_before["success"], status_before)
            self.assertTrue(stop_before["success"], stop_before)
            wake.assert_not_called()
            self.get.assert_not_called()
            self.assertEqual(
                [call.args[0] for call in self.post.call_args_list],
                [SECOND + "/worktree/preview/status", SECOND + "/worktree/preview/stop"],
            )

        PreviewWorker.objects.create(slug=slug, worker=self.second, repo_path="/data/repo")
        self.post.reset_mock()
        with patch.object(WorkerService, "wake", autospec=True) as wake:
            status_after = TaskWorktreeService().get_preview_status(self.task)
            stop_after = TaskWorktreeService().stop_preview(self.task)
            self.assertTrue(status_after["success"], status_after)
            self.assertTrue(stop_after["success"], stop_after)
            wake.assert_not_called()
            self.get.assert_not_called()
            self.assertEqual(
                [call.args[0] for call in self.post.call_args_list],
                [SECOND + "/worktree/preview/status", SECOND + "/worktree/preview/stop"],
            )
        self.assertFalse(PreviewWorker.objects.filter(pk=slug).exists())

        Worker.objects.all().delete()
        self.post.reset_mock()
        with (
            self.settings(WORKER_HOST="example.org", WORKER_ALLOWED_URLS=["http://example.org:8099"]),
            patch.object(WorkerService, "wake", autospec=True) as wake,
        ):
            self.assertTrue(TaskWorktreeService().get_preview_status(self.task)["success"])
            self.assertTrue(TaskWorktreeService().stop_preview(self.task)["success"])
            wake.assert_not_called()
            self.get.assert_not_called()
            self.assertEqual(
                [call.args[0] for call in self.post.call_args_list],
                ["http://example.org:8099/worktree/preview/status", "http://example.org:8099/worktree/preview/stop"],
            )

    def test_preview_start_wake_failure_includes_reason_and_keeps_supported_true(self):
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=503)

        with self.settings(WOL_ENABLED=False):
            result = TaskWorktreeService().start_preview(self.task)
        self.assertFalse(result["success"])
        self.assertTrue(result["supported"], result)
        self.assertIn(WOL_DISABLED_MESSAGE, result["message"])
        self.post.assert_not_called()

        Worker.objects.all().delete()
        with (
            self.settings(
                WOL_ENABLED=False,
                WORKER_HOST="example.org",
                WORKER_ALLOWED_URLS=["http://example.org:8099"],
            ),
            patch.object(WorkerService, "_probe_host_reachable", return_value=False),
        ):
            legacy_result = TaskWorktreeService().start_preview(self.task)
        self.assertFalse(legacy_result["success"])
        self.assertTrue(legacy_result["supported"], legacy_result)
        self.assertIn(WOL_DISABLED_MESSAGE, legacy_result["message"])

    def test_merge_stop_targets_last_start_worker_and_deletes_preview_worker(self):
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        slug = TaskWorktreeService()._task_slug(self.task)

        self.assertTrue(TaskWorktreeService().start_preview(self.task)["success"])
        self.assertTrue(PreviewWorker.objects.filter(pk=slug, worker=self.first).exists())

        TaskWorkerBinding.objects.filter(task=self.task).update(worker=self.second)
        self.post.reset_mock()

        class ImmediateThread:
            def __init__(self, target, args=(), kwargs=None, daemon=None):
                self._target = target
                self._args = args
                self._kwargs = kwargs or {}

            def start(self):
                self._target(*self._args, **self._kwargs)

        with (
            patch.object(services_forgejo.threading, "Thread", ImmediateThread),
            patch.object(WorkerService, "wake", autospec=True) as wake,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertTrue(services_forgejo.mark_pr_merged(self.task))

        wake.assert_not_called()
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/stop")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "/work/repo")
        self.assertFalse(PreviewWorker.objects.filter(pk=slug).exists())

    def test_single_worker_preview_lifecycle_unchanged(self):
        self.second.delete()
        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        slug = TaskWorktreeService()._task_slug(self.task)
        service = TaskWorktreeService()

        self.assertTrue(service.start_preview(self.task)["success"])
        self.assertTrue(PreviewWorker.objects.filter(pk=slug, worker=self.first).exists())
        self.post.reset_mock()

        # Erneuter Start auf demselben Worker löst keinen Stopp auf sich selbst aus.
        self.assertTrue(service.start_preview(self.task)["success"])
        self.assertEqual([call.args[0] for call in self.post.call_args_list], [FIRST + "/worktree/preview/start"])

        self.assertTrue(service.get_preview_status(self.task)["success"])
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/status")

        self.assertTrue(service.stop_preview(self.task)["success"])
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/stop")
        self.assertFalse(PreviewWorker.objects.filter(pk=slug).exists())

    def test_pr_preview_timeout_on_first_start_records_worker_for_stop_without_task(self):
        from .pr_previews import _worker

        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        TaskWorkerBinding.objects.create(task=self.task, worker=self.second)
        self.post.side_effect = requests.Timeout("preview start timeout")

        started = _worker(
            "preview/pr-start",
            {"slug": "pr-timeout", "repo_path": self.project.repo_path},
            wake=True,
            task=self.task,
        )
        self.assertFalse(started["success"])
        entry = PreviewWorker.objects.get(pk="pr-timeout")
        self.assertEqual(entry.worker_id, self.second.pk)
        self.assertEqual(entry.repo_path, "/data/repo")

        self.post.reset_mock()
        self.post.side_effect = None
        self.post.return_value = Mock(status_code=200, json=Mock(return_value={"success": True}))
        stopped = _worker("preview/pr-stop", {"slug": "pr-timeout", "repo_path": self.project.repo_path})
        self.assertTrue(stopped["success"], stopped)
        self.assertEqual(self.post.call_args.args[0], SECOND + "/worktree/preview/pr-stop")
        self.assertEqual(self.post.call_args.kwargs["json"]["repo_path"], "/data/repo")
        self.assertFalse(PreviewWorker.objects.filter(pk="pr-timeout").exists())

    def test_preview_status_stop_and_previous_cleanup_block_when_cli_worker_disabled(self):
        slug = TaskWorktreeService()._task_slug(self.task)
        service = TaskWorktreeService()

        with patch("apps.ai_assistant.worker_service.is_cli_worker_enabled", return_value=False):
            # Ohne Task-Bindung, mit eingetragenem Worker
            status_unbound = service.get_preview_status(self.task)
            stop_unbound = service.stop_preview(self.task)
            self.assertFalse(status_unbound["success"])
            self.assertEqual(status_unbound["message"], CLI_WORKER_DISABLED_MESSAGE)
            self.assertFalse(stop_unbound["success"])
            self.assertEqual(stop_unbound["message"], CLI_WORKER_DISABLED_MESSAGE)

            # Mit Task-Bindung, ohne PreviewWorker-Eintrag
            TaskWorkerBinding.objects.create(task=self.task, worker=self.second)
            status_bound = service.get_preview_status(self.task)
            stop_bound = service.stop_preview(self.task)
            self.assertFalse(status_bound["success"])
            self.assertEqual(status_bound["message"], CLI_WORKER_DISABLED_MESSAGE)
            self.assertFalse(stop_bound["success"])
            self.assertEqual(stop_bound["message"], CLI_WORKER_DISABLED_MESSAGE)

            # Mit vorhandenem PreviewWorker-Eintrag und _stop_previous_preview
            previous = PreviewWorker.objects.create(slug=slug, worker=self.second, repo_path="/data/repo")
            status_target = service.get_preview_status(self.task)
            stop_target = service.stop_preview(self.task)
            self.assertFalse(status_target["success"])
            self.assertEqual(status_target["message"], CLI_WORKER_DISABLED_MESSAGE)
            self.assertFalse(stop_target["success"])
            self.assertEqual(stop_target["message"], CLI_WORKER_DISABLED_MESSAGE)
            service._stop_previous_preview("preview/start", slug, previous)

        self.get.assert_not_called()
        self.post.assert_not_called()
        self.assertTrue(PreviewWorker.objects.filter(pk=slug).exists())

    def test_pr_preview_move_stops_previous_worker_with_pr_stop(self):
        from .pr_previews import _worker

        Worker.objects.filter(pk=self.first.pk).update(capabilities=["preview"])
        TaskWorkerBinding.objects.create(task=self.task, worker=self.first)
        payload = {"slug": "pr-move", "repo_path": self.project.repo_path}

        first_start = _worker("preview/pr-start", dict(payload), wake=True, task=self.task)
        self.assertTrue(first_start["success"], first_start)
        self.assertEqual(self.post.call_args.args[0], FIRST + "/worktree/preview/pr-start")
        self.assertEqual(PreviewWorker.objects.get(pk="pr-move").worker_id, self.first.pk)

        TaskWorkerBinding.objects.filter(task=self.task).update(worker=self.second)
        self.post.reset_mock()
        moved_start = _worker("preview/pr-start", dict(payload), wake=True, task=self.task)
        self.assertTrue(moved_start["success"], moved_start)
        self.assertEqual(
            [call.args[0] for call in self.post.call_args_list],
            [SECOND + "/worktree/preview/pr-start", FIRST + "/worktree/preview/pr-stop"],
        )
        self.assertEqual(self.post.call_args_list[0].kwargs["json"]["repo_path"], "/data/repo")
        self.assertEqual(self.post.call_args_list[1].kwargs["json"]["repo_path"], "/work/repo")
        self.assertEqual(self.post.call_args_list[1].kwargs["json"]["slug"], "pr-move")
        entry = PreviewWorker.objects.get(pk="pr-move")
        self.assertEqual(entry.worker_id, self.second.pk)
        self.assertEqual(entry.repo_path, "/data/repo")
