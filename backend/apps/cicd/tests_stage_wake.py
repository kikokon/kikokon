import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
import yaml

from apps.ai_assistant.worker_service import WorkerService
from apps.cicd.models import BuildRun
from config.private_markers import private_only


@private_only(".forgejo/workflows/ci-cd.yml")
class StageRunnerTests(SimpleTestCase):
    def test_pull_request_finishes_with_only_the_ci_runner(self):
        path = Path(__file__).resolve().parents[3] / ".forgejo/workflows/ci-cd.yml"
        jobs = yaml.safe_load(path.read_text())["jobs"]
        rollout = jobs["rollout-staging"]
        # Forgejo weist den Runner vor der Auswertung von if zu.
        label = rollout["runs-on"]
        expression = label[3:-2] if label.startswith("${{") else json.dumps(label)
        for event, ref, expected in (
            ("pull_request", "refs/pull/1/head", "ubuntu-latest"),
            ("push", "refs/heads/main", "imac-images"),
            ("workflow_dispatch", "refs/heads/main", "imac-images"),
        ):
            with self.subTest(event=event):
                github = json.dumps({"event_name": event, "ref": ref})
                result = subprocess.run(
                    ["node", "-e", f"const github = {github}; console.log({expression}, {rollout['if']})"],
                    capture_output=True, text=True, check=True, timeout=5,
                )
                self.assertEqual(result.stdout.strip(), f"{expected} {str(event != 'pull_request').lower()}")


SECRET = os.urandom(16).hex()


@override_settings(WEBHOOK_SECRET=SECRET)
class StageWakeTests(TestCase):
    def setUp(self):
        self.worker = self.enterContext(patch("apps.ai_assistant.worker_service.WorkerService")).return_value
        self.worker.can_wake.return_value = True
        self.worker.wake.return_value = {"success": True}
        self.thread = self.enterContext(patch("apps.cicd.services.threading")).Thread
        self.thread.return_value.start.side_effect = lambda: self.thread.call_args.kwargs["target"]()

    def report(self, **changes):
        payload = {
            "self_build": True, "branch": "main", "status": "SUCCESS", "commit_sha": "a" * 40,
            "run_url": "https://example.org/team/project/actions/runs/1",
        } | changes
        self.worker.wake.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post("/api/v1/cicd/webhook", payload, content_type="application/json",
                                        headers={"X-Webhook-Secret": SECRET})
            self.assertEqual(response.status_code, 200)
            self.worker.wake.assert_not_called()
        self.assertEqual(BuildRun.objects.get(commit_sha=payload["commit_sha"]).status, payload["status"])

    def test_success_wakes_once_even_on_retry(self):
        self.report()
        self.worker.wake.assert_called_once()
        self.assertTrue(self.thread.call_args.kwargs["daemon"])
        self.report()
        self.worker.wake.assert_not_called()

    def test_wake_error_keeps_success(self):
        self.worker.wake.side_effect = OSError("offline")
        self.report()
        self.worker.wake.assert_called_once()

    def test_missing_route_keeps_success(self):
        self.worker.can_wake.return_value = False
        self.report()
        self.worker.can_wake.assert_called_once()
        self.worker.wake.assert_not_called()

    def test_other_reports_do_not_wake(self):
        for index, changes in enumerate(({"branch": "hotfix/test"}, {"status": "FAILURE"}, {"self_build": False})):
            with self.subTest(changes=changes):
                self.report(commit_sha=str(index) * 40, **changes)
                self.worker.wake.assert_not_called()


class WakeIdleTests(TestCase):
    def test_wake_resets_idle_once_when_agent_is_reachable(self):
        worker = WorkerService()
        awake = {"is_awake": True, "agent_reachable": True}
        for statuses in ([awake], [{"is_awake": False}, awake]):
            with self.subTest(statuses=statuses), patch.object(worker, "get_status", side_effect=statuses), \
                    patch.object(worker, "send_magic_packet"), patch("apps.ai_assistant.worker_service.time.sleep"), \
                    patch.object(worker, "_request", return_value=(200, {"success": True})) as request:
                self.assertTrue(worker.wake()["success"])
                request.assert_called_once()
                self.assertEqual(request.call_args.args[1], "/wake")
