"""TW-243: Schlafenden Worker vor jedem worker-abhängigen Automatikschritt wecken und auf agent_reachable warten."""
import json
from contextlib import nullcontext
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings

from apps.ai_assistant import automation, router as ai_router, verify_runs
from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, VerifyRun
from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.projects.models import Project, ProjectRelease
from apps.tasks import partner_sync
from apps.tasks.models import Task

HEAD_SHA = "a" * 40


def _json_response(payload, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


class WorkerWakeHelperTests(TestCase):
    def test_wake_waits_until_agent_reachable_even_when_host_is_already_up(self):
        worker = WorkerService()
        statuses = [
            {"is_awake": False, "host_reachable": False, "agent_reachable": False},
            {"is_awake": False, "host_reachable": True, "agent_reachable": False},
            {"is_awake": True, "host_reachable": True, "agent_reachable": True},
        ]
        with patch.object(worker, "get_status", side_effect=statuses) as get_status, patch.object(
            worker, "send_magic_packet"
        ) as magic, patch("apps.ai_assistant.worker_service.time.sleep"):
            res = worker.wake(wait_for_online=True, max_wait_sec=5)
        self.assertTrue(res["success"])
        self.assertTrue(res["is_awake"])
        self.assertTrue(res["agent_reachable"])
        self.assertEqual(get_status.call_count, 3)
        magic.assert_called_once()

    def test_ensure_awake_wakes_sleeping_worker_and_skips_awake_worker(self):
        worker = WorkerService()
        with patch.object(
            worker, "get_status", return_value={"is_awake": True, "agent_reachable": True}
        ), patch.object(worker, "wake") as wake:
            res = worker.ensure_awake()
        self.assertTrue(res["agent_reachable"])
        wake.assert_not_called()

        with patch.object(
            worker, "get_status", return_value={"is_awake": False, "agent_reachable": False}
        ), patch.object(
            worker,
            "wake",
            return_value={
                "success": True,
                "is_awake": True,
                "status": {"is_awake": True, "agent_reachable": True},
            },
        ) as wake:
            res = worker.ensure_awake()
        self.assertTrue(res["is_awake"])
        self.assertTrue(res["agent_reachable"])
        wake.assert_called_once()

    def test_ensure_awake_does_not_accept_unreachable_agent(self):
        worker = WorkerService()
        with patch.object(
            worker, "get_status", return_value={"is_awake": True, "agent_reachable": False}
        ), patch.object(
            worker,
            "wake",
            return_value={
                "success": False,
                "is_awake": False,
                "status": {"is_awake": False, "agent_reachable": False},
                "message": "Agent antwortet nicht.",
            },
        ) as wake:
            res = worker.ensure_awake()
        self.assertFalse(res["is_awake"])
        self.assertFalse(res["agent_reachable"])
        wake.assert_called_once()


class WorkerWakeBeforeAutomationStepsTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Jakarta-Pilot",
            repo_path="/home/runner/repos/jakarta-pilot",
            git_url="http://forgejo.test/team/jakarta-pilot.git",
            verify_commands="python manage.py check",
        )
        self.release = ProjectRelease.objects.create(
            project=self.project, title="R1", version="1.0", status="PLANNED"
        )
        self.task = Task.objects.create(
            title="Automatiklauf Task",
            project=self.project,
            release=self.release,
            status="IN_PROGRESS",
            task_number=243,
        )

    def _sleeping_then_waking_worker(self):
        """Mock-Kontext: Worker startet schlafend und liefert nach wake() agent_reachable=True."""
        return (
            patch.object(
                WorkerService,
                "get_status",
                return_value={"is_awake": False, "host_reachable": False, "agent_reachable": False},
            ),
            patch.object(
                WorkerService,
                "wake",
                return_value={
                    "success": True,
                    "is_awake": True,
                    "agent_reachable": True,
                    "status": {
                        "is_awake": True,
                        "host_reachable": True,
                        "agent_reachable": True,
                        "capabilities": ["jobs", "verify"],
                    },
                },
            ),
        )

    def test_passive_worktree_status_does_not_wake_sleeping_worker(self):
        get_status_p, wake_p = self._sleeping_then_waking_worker()
        with get_status_p, wake_p as wake, patch(
            "apps.ai_assistant.sandbox_service.requests.post", side_effect=OSError("schläft")
        ):
            status = TaskWorktreeService().get_worktree_status(self.task)
        self.assertFalse(status["supported"])
        wake.assert_not_called()

    def test_sync_step_wakes_sleeping_worker_before_checking_worktree(self):
        events = []
        run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="SYNC")
        wt_payload = {
            "supported": True,
            "exists": True,
            "has_changes": True,
            "worktree_path": "/home/runner/repos/.threadweaver-worktrees/jakarta-pilot-tw-243",
            "branch": "ai/tw-243",
            "base_branch": "main",
            "behind": 0,
        }

        def fake_wake(**_kwargs):
            events.append("wake")
            return {
                "success": True,
                "is_awake": True,
                "status": {"is_awake": True, "agent_reachable": True},
            }

        def fake_post(url, **_kwargs):
            events.append(url)
            return _json_response(wt_payload)

        with patch.object(
            WorkerService,
            "get_status",
            return_value={"is_awake": False, "agent_reachable": False},
        ), patch.object(WorkerService, "wake", side_effect=fake_wake), patch(
            "apps.ai_assistant.sandbox_service.requests.post", side_effect=fake_post
        ):
            outcome = automation._step_sync(run, self.task)

        self.assertEqual(outcome, automation.NEXT)
        self.assertEqual(run.step, "PUBLISH")
        self.assertEqual(events[0], "wake")
        self.assertTrue(events[1].endswith("/worktree/status"))

    def test_sync_endpoint_wakes_sleeping_worker_before_starting_sync(self):
        events = []
        wt_payload = {
            "supported": True,
            "exists": True,
            "has_changes": True,
            "branch": "ai/tw-243",
            "base_branch": "main",
        }

        def fake_wake(**_kwargs):
            events.append("wake")
            return {
                "success": True,
                "is_awake": True,
                "status": {"is_awake": True, "agent_reachable": True},
            }

        def fake_post(url, **_kwargs):
            events.append(url)
            return _json_response(wt_payload)

        with patch.object(
            WorkerService,
            "get_status",
            return_value={"is_awake": False, "agent_reachable": False},
        ), patch.object(WorkerService, "wake", side_effect=fake_wake), patch(
            "apps.ai_assistant.sandbox_service.requests.post", side_effect=fake_post
        ), patch("apps.ai_assistant.router.run_in_background") as bg:
            resp = self.client.post(f"/api/v1/ai/worker/worktree/{self.task.id}/sync", data="{}", content_type="application/json")

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(events[0], "wake")
        self.assertTrue(events[1].endswith("/worktree/status"))
        bg.assert_called_once()

    def test_timeout_completion_run_wakes_sleeping_worker_before_worktree_check(self):
        events = []
        wt_path = "/home/runner/repos/.threadweaver-worktrees/jakarta-pilot-tw-243"
        wt_payload = {
            "supported": True,
            "exists": True,
            "has_changes": True,
            "worktree_path": wt_path,
            "branch": "ai/tw-243",
            "base_branch": "main",
        }
        bg_run = AgentExecutionRun.objects.create(
            task=self.task,
            title="Abschlusslauf",
            model_name="worker-claude-cli",
            status="PENDING",
            phase="WARTET",
        )

        def fake_wake(**_kwargs):
            events.append("wake")
            return {
                "success": True,
                "is_awake": True,
                "status": {"is_awake": True, "agent_reachable": True},
            }

        def fake_post(url, **_kwargs):
            events.append(url)
            return _json_response(wt_payload)

        with patch("apps.ai_assistant.router.cli_queue_slot", side_effect=nullcontext), patch.object(
            WorkerService,
            "get_status",
            return_value={"is_awake": False, "agent_reachable": False},
        ), patch.object(WorkerService, "wake", side_effect=fake_wake), patch(
            "apps.ai_assistant.sandbox_service.requests.post", side_effect=fake_post
        ), patch.object(
            WorkerService,
            "execute_cli",
            return_value={"success": True, "output": "Ran 4 tests in 0.2s OK", "cli": "claude", "model": "claude"},
        ) as execute:
            ai_router._run_worker_async(
                bg_run.id,
                self.task.id,
                "claude",
                "Abschlusslauf",
                1200,
                True,
                True,
                True,
                self.project.repo_path,
                self.project.repo_path,
                "Automatiklauf",
                require_existing_worktree=True,
            )

        bg_run.refresh_from_db()
        self.assertEqual(bg_run.status, "SUCCESS")
        self.assertEqual(execute.call_args.kwargs["cwd"], wt_path)
        self.assertEqual(events[0], "wake")
        self.assertTrue(events[1].endswith("/worktree/status"))

    def test_verify_start_and_execute_wake_sleeping_worker(self):
        Task.objects.filter(pk=self.task.pk).update(status="APPROVED", forgejo_pr_number=12)
        self.task.refresh_from_db()
        events = []
        wt_payload = {
            "supported": True,
            "exists": True,
            "worktree_path": "/home/runner/repos/.threadweaver-worktrees/jakarta-pilot-tw-243",
        }

        def fake_wake(**_kwargs):
            events.append("wake")
            return {
                "success": True,
                "is_awake": True,
                "status": {
                    "is_awake": True,
                    "agent_reachable": True,
                    "capabilities": ["jobs", "verify"],
                },
            }

        def fake_post(url, **_kwargs):
            events.append(url)
            return _json_response(wt_payload)

        with patch("apps.ai_assistant.verify_runs.run_in_background"), patch.object(
            WorkerService,
            "get_status",
            return_value={"is_awake": False, "agent_reachable": False},
        ), patch.object(WorkerService, "wake", side_effect=fake_wake), patch(
            "apps.ai_assistant.sandbox_service.requests.post", side_effect=fake_post
        ):
            run = verify_runs.start(self.task, HEAD_SHA, actor="Automatiklauf")

        self.assertEqual(run.state, "RUNNING")
        self.assertEqual(events[0], "wake")
        self.assertTrue(events[1].endswith("/worktree/status"))

        # Falls der Worker bis zum Start von _execute wieder einschläft, weckt _execute ihn ebenfalls.
        verify_out = f"TW_VERIFY_HEAD={HEAD_SHA}\nTW_VERIFY_DIRTY=0\nTW_VERIFY_OK\n"
        with patch.object(
            WorkerService,
            "get_status",
            return_value={"is_awake": True, "agent_reachable": False},
        ), patch.object(
            WorkerService,
            "wake",
            return_value={
                "success": True,
                "is_awake": True,
                "status": {
                    "is_awake": True,
                    "agent_reachable": True,
                    "capabilities": ["jobs", "verify"],
                },
            },
        ) as wake_exec, patch.object(
            WorkerService, "start_job", return_value={"state": "RUNNING"}
        ) as start_job, patch.object(
            WorkerService,
            "wait_for_job",
            return_value={"state": "DONE", "success": True, "output": verify_out},
        ):
            verify_runs._execute(run.id)

        run.refresh_from_db()
        self.assertEqual(run.state, "PASSED")
        wake_exec.assert_called_once_with(wait_for_online=True)
        start_job.assert_called_once()

    @override_settings(FORGEJO_BASE_URL="http://forgejo.test", FORGEJO_API_TOKEN="tok")
    def test_merge_from_merge_ready_halt_wakes_sleeping_worker_for_partner_sync_and_cleanup(self):
        Task.objects.filter(pk=self.task.pk).update(
            status="APPROVED",
            forgejo_pr_number=12,
            forgejo_pr_url="http://forgejo.test/pulls/12",
            forgejo_pr_approval={
                "repo": "http://forgejo.test/api/v1/repos/team/jakarta-pilot",
                "number": 12,
                "head_sha": HEAD_SHA,
                "base": "main",
            },
            touch_surface={"status": "DONE", "files": ["b.py"]},
        )
        self.task.refresh_from_db()
        partner = Task.objects.create(
            title="Paralleler Task",
            project=self.project,
            release=self.release,
            status="IN_PROGRESS",
            task_number=244,
            overlap_decision={"history": [{"action": "PARALLEL", "task_ids": [str(self.task.id)]}]},
        )
        run = AutomationRun.objects.create(
            task=self.task,
            state="HALTED",
            step="MERGE",
            halt_code="MERGE_READY",
            halt_actions=["merge", "resume", "cancel"],
        )

        pr_json = {
            "number": 12,
            "html_url": "http://forgejo.test/pulls/12",
            "state": "open",
            "merged": False,
            "mergeable": True,
            "base": {"ref": "main"},
            "head": {"ref": "ai/tw-243", "sha": HEAD_SHA},
        }
        ci_json = {"state": "success", "statuses": [{"context": "ci", "status": "success"}]}

        def forgejo_get(url, **_kwargs):
            if url.endswith("/status"):
                return _json_response(ci_json)
            if url.endswith("/pulls/12"):
                return _json_response(pr_json)
            return _json_response([])

        worker_calls = []

        def fake_wake(**_kwargs):
            worker_calls.append("wake")
            return {
                "success": True,
                "is_awake": True,
                "status": {"is_awake": True, "agent_reachable": True},
            }

        def fake_post(url, **_kwargs):
            if url.startswith("http://forgejo.test"):
                return _json_response({}, status_code=204)
            worker_calls.append(url)
            if url.endswith("/worktree/discard"):
                return _json_response({"success": True, "message": "discarded"})
            return _json_response(
                {
                    "supported": True,
                    "exists": True,
                    "has_changes": True,
                    "changed_files": ["a.py"],
                    "base_branch": "main",
                }
            )

        spawned = []
        with patch("requests.get", side_effect=forgejo_get), patch(
            "requests.post", side_effect=fake_post
        ), patch(
            "apps.tasks.partner_sync._spawn", side_effect=lambda fn, *a: spawned.append((fn, a))
        ), patch("apps.ai_assistant.router.run_in_background") as bg_cli, patch.object(
            WorkerService,
            "get_status",
            return_value={"is_awake": False, "agent_reachable": False},
        ), patch.object(WorkerService, "wake", side_effect=fake_wake), patch(
            "apps.tasks.partner_sync.close_old_connections"
        ):
            updated = automation.apply_action(run, "merge", actor="morgan")
            self.assertEqual(updated.state, "DONE", updated.halt_reason)
            self.assertEqual(len(spawned), 1)
            fn, args = spawned[0]
            fn(*args)

        # Sowohl Worktree-Cleanup als auch Partner-Merge-Abgleich haben den schlafenden Worker geweckt.
        self.assertEqual(worker_calls[0], "wake")
        self.assertTrue(worker_calls[1].endswith("/worktree/discard"))
        self.assertEqual(worker_calls[2], "wake")
        self.assertTrue(worker_calls[3].endswith("/worktree/status"))
        sync_run = AgentExecutionRun.objects.get(task=partner)
        self.assertEqual(sync_run.status, "PENDING")
        self.assertIn("Mit main abgleichen", sync_run.title)
        bg_cli.assert_called_once()

    def test_publish_step_wakes_sleeping_worker_before_publishing(self):
        events = []
        run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="PUBLISH")

        def fake_wake(**_kwargs):
            events.append("wake")
            return {
                "success": True,
                "is_awake": True,
                "status": {"is_awake": True, "agent_reachable": True},
            }

        def fake_post(url, **_kwargs):
            events.append(url)
            return _json_response(
                {
                    "success": True,
                    "pushed": True,
                    "branch": "ai/tw-243",
                    "base_branch": "main",
                    "head_sha": HEAD_SHA,
                    "behind": 0,
                }
            )

        with patch.object(
            WorkerService,
            "get_status",
            return_value={"is_awake": False, "agent_reachable": False},
        ), patch.object(WorkerService, "wake", side_effect=fake_wake), patch(
            "apps.ai_assistant.sandbox_service.requests.post", side_effect=fake_post
        ), patch(
            "apps.tasks.services_forgejo.create_or_update_pr",
            return_value={"number": 12, "url": "http://forgejo.test/pulls/12", "created": True},
        ):
            outcome = automation._step_publish(run, self.task)

        self.assertEqual(outcome, automation.NEXT)
        self.assertEqual(run.step, "CI_WAIT")
        self.assertEqual(events[0], "wake")
        self.assertTrue(events[1].endswith("/worktree/publish"))
