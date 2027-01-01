"""TW-346: Release-Lauf begrenzen, pausieren und fortsetzen – Service und API für Projekt- und Anwendungs-Releases."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant import automation, release_automation
from apps.ai_assistant.models import AutomationRun, ReleaseAutomationRun
from apps.cicd.services_forgejo import mark_pr_merged
from apps.projects.models import Application, Project, ProjectRelease
from apps.tasks.models import Task

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}
PO = {"HTTP_X_KIKOKON_ROLE": "PRODUCT_OWNER", "HTTP_X_KIKOKON_USER": "morgan"}


@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class ReleaseRunControlTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="3.0")
        self.first = self._task("Erster", 1)
        self.second = self._task("Zweiter", 2)
        self.third = self._task("Dritter", 3)
        self.gate = patch.object(release_automation, "_gate_step", return_value=None)
        self.gate_mock = self.gate.start()
        self.addCleanup(self.gate.stop)

    def _task(self, title, position, **extra):
        values = {"status": "TODO", "release": self.release, "release_position": position, **extra}
        return Task.objects.create(title=title, project=self.project, **values)

    def _start(self, **kwargs):
        return release_automation.start_run(self.release, actor="morgan", **kwargs)

    def _advance(self, run):
        outcome = release_automation.advance(run.id)
        run.refresh_from_db()
        return outcome, run

    def _finish_task(self, task):
        Task.objects.filter(id=task.id).update(status="REVIEW", forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=task).update(state="DONE")

    # -- Laufgrenze --------------------------------------------------------------------------

    def test_run_halts_after_the_target_task_and_can_resume_with_a_later_target(self, _wt, _cli, _bg):
        run = self._start(target_task=self.first)
        self._advance(run)
        self._finish_task(self.first)
        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "TARGET_REACHED"))
        self.assertIn(self.first.task_key, run.halt_reason)
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())
        ReleaseAutomationRun.objects.filter(id=run.id).update(pause_requested=True)
        run.refresh_from_db()
        # Ohne neue Grenze ergibt Fortsetzen keinen Sinn
        with self.assertRaises(automation.AutomationError):
            release_automation.apply_action(run, "resume", actor="morgan")
        release_automation.apply_action(run, "resume", actor="morgan", target_task_id=str(self.second.id))
        run.refresh_from_db()
        self.assertEqual((run.state, run.target_task_id, run.pause_requested), ("ACTIVE", self.second.id, False))
        self.assertTrue(any("Laufgrenze" in h["note"] for h in run.history))
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)
        self._finish_task(self.second)
        _, run = self._advance(run)
        self.assertEqual(run.halt_code, "TARGET_REACHED")
        # Grenze aufheben: den Rest des Releases abarbeiten
        release_automation.apply_action(run, "resume", actor="morgan", target_task_id="")
        run.refresh_from_db()
        self.assertIsNone(run.target_task_id)
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.third.id)

    def test_target_on_the_last_open_task_finishes_the_run(self, _wt, _cli, _bg):
        run = self._start(target_task=self.third)
        Task.objects.filter(id__in=[self.first.id, self.second.id]).update(status="DONE")
        self._advance(run)
        self._finish_task(self.third)
        _, run = self._advance(run)
        self.assertEqual(run.state, "DONE")

    def test_target_waits_for_the_required_checks_of_the_target_task(self, _wt, _cli, _bg):
        run = self._start(target_task=self.first)
        self._advance(run)
        self._finish_task(self.first)
        self.gate_mock.return_value = automation.WAIT  # Zielbranch-Build steht noch aus
        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.state), (automation.WAIT, "ACTIVE"))
        self.gate_mock.return_value = None
        _, run = self._advance(run)
        self.assertEqual(run.halt_code, "TARGET_REACHED")

    def test_invalid_new_target_is_rejected(self, _wt, _cli, _bg):
        run = self._start(target_task=self.first)
        self._advance(run)
        self._finish_task(self.first)
        _, run = self._advance(run)
        foreign = Task.objects.create(title="Fremd", project=self.project, status="TODO")
        for target in (str(foreign.id), str(self.first.id), "kein-uuid"):
            with self.assertRaises(automation.AutomationError):
                release_automation.apply_action(run, "resume", actor="morgan", target_task_id=target)
        run.refresh_from_db()
        self.assertEqual(run.state, "HALTED")

    # -- Veränderte Release-Zuordnung ---------------------------------------------------------

    def test_target_moved_out_of_the_release_halts_with_reason(self, _wt, _cli, _bg):
        other = ProjectRelease.objects.create(project=self.project, title="Später", version="4.0")
        run = self._start(target_task=self.second)
        self._advance(run)
        Task.objects.filter(id=self.second.id).update(release=other)
        self._finish_task(self.first)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TARGET_REMOVED"))
        self.assertIn(self.second.task_key, run.halt_reason)
        self.assertIn("4.0", run.halt_reason)
        self.assertFalse(AutomationRun.objects.filter(task=self.third).exists())
        self.assertEqual(release_automation.status(self.release)["run"]["target_problem"], run.halt_reason)
        release_automation.apply_action(run, "resume", actor="morgan", target_task_id=str(self.third.id))
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.third.id)

    def test_deleted_target_is_detected(self, _wt, _cli, _bg):
        run = self._start(target_task=self.second)
        key = self.second.task_key
        self.second.delete()
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TARGET_REMOVED"))
        self.assertIn(key, run.halt_reason)
        self.assertIn("gelöscht", run.halt_reason)
        self.assertFalse(AutomationRun.objects.exists())

    def test_current_task_moved_out_of_the_release_halts_and_resume_continues(self, _wt, _cli, _bg):
        other = ProjectRelease.objects.create(project=self.project, title="Später", version="4.0")
        run = self._start()
        self._advance(run)
        Task.objects.filter(id=self.first.id).update(release=other)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TASK_REMOVED"))
        self.assertIn(self.first.task_key, run.halt_reason)
        release_automation.apply_action(run, "resume", actor="morgan")
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)

    def test_added_and_removed_tasks_are_logged(self, _wt, _cli, _bg):
        run = self._start()
        self._advance(run)
        added = self._task("Neu", 4)
        Task.objects.filter(id=self.third.id).update(release=None)
        self._finish_task(self.first)
        _, run = self._advance(run)
        notes = [h["note"] for h in run.history if h["kind"] == "RELEASE_CHANGED"]
        self.assertEqual(len(notes), 1)
        self.assertIn(added.task_key, notes[0])
        self.assertIn(self.third.task_key, notes[0])
        self.assertEqual(run.progress["total"], 3)

    # -- Pause --------------------------------------------------------------------------------

    def test_pause_survives_webhooks_and_restarts(self, _wt, _cli, bg):
        run = self._start()
        self._advance(run)
        AutomationRun.objects.filter(task=self.first).update(
            state="HALTED", step="MERGE", halt_code="MERGE_READY", halt_reason="frei", halt_actions=["merge", "cancel"],
        )
        Task.objects.filter(id=self.first.id).update(status="APPROVED", forgejo_pr_number=12)
        _, run = self._advance(run)
        self.assertEqual(run.halt_code, "MERGE")
        release_automation.request_pause(run, actor="morgan")
        release_automation.request_pause(run, actor="morgan")  # idempotent
        run.refresh_from_db()
        self.assertTrue(run.pause_requested)
        self.assertEqual(sum(1 for h in run.history if "Anhalten" in h["note"]), 1)

        mark_pr_merged(Task.objects.get(id=self.first.id))  # Merge-Webhook weckt den Lauf für den laufenden Task
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "PAUSE_REQUESTED"))
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())

        # Weitere Webhooks und ein Neustart heben die Pause nicht auf
        ReleaseAutomationRun.objects.filter(id=run.id).update(heartbeat_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(release_automation.wake_waiting_runs(), 0)
        self.assertEqual(release_automation.resume_orphaned_runs(), 0)
        run.refresh_from_db()
        self.assertEqual((run.state, run.pause_requested), ("HALTED", True))

    def test_pause_request_on_finished_run_is_rejected(self, _wt, _cli, _bg):
        run = self._start()
        ReleaseAutomationRun.objects.filter(id=run.id).update(state="CANCELLED")
        run.refresh_from_db()
        with self.assertRaises(automation.AutomationError):
            release_automation.request_pause(run)

    # -- API ----------------------------------------------------------------------------------

    def test_api_for_project_release(self, _wt, _cli, bg):
        url = f"/api/v1/automation/releases/{self.release.id}"
        data = self.client.get(url).json()
        self.assertTrue(data["can_start"])
        self.assertIsNone(data["run"])
        self.assertEqual(bg.call_count, 0)

        denied = self.client.post(f"{url}/start", {}, content_type="application/json",
                                  HTTP_X_KIKOKON_ROLE="DEVELOPER")
        self.assertEqual(denied.status_code, 403)
        self.assertFalse(ReleaseAutomationRun.objects.exists())

        response = self.client.post(
            f"{url}/start", {"target_task_id": str(self.second.id), "merge_rule": "MANUAL"},
            content_type="application/json", **PO,
        )
        self.assertEqual(response.status_code, 200, response.content)
        run_data = response.json()["run"]
        self.assertEqual((run_data["target_task_id"], run_data["target_task_key"]), (str(self.second.id), self.second.task_key))
        self.assertEqual(run_data["triggered_by"], "morgan")
        again = self.client.post(f"{url}/start", {}, content_type="application/json", **PO)
        self.assertEqual(again.status_code, 409)

        run_id = run_data["id"]
        pause = self.client.post(f"/api/v1/automation/release-runs/{run_id}/pause", content_type="application/json", **PO)
        self.assertEqual(pause.status_code, 200, pause.content)
        self.assertTrue(pause.json()["run"]["pause_requested"])
        self.assertEqual(
            self.client.post(f"/api/v1/automation/release-runs/{run_id}/pause",
            content_type="application/json",
                             HTTP_X_KIKOKON_ROLE="DEVELOPER").status_code, 403,
        )
        ReleaseAutomationRun.objects.filter(id=run_id).update(
            state="HALTED", halt_code="PAUSE_REQUESTED", halt_reason="Pause", halt_actions=["resume", "cancel"],
        )
        bad = self.client.post(f"/api/v1/automation/release-runs/{run_id}/action",
                               {"action": "resume", "target_task_id": "kaputt"}, content_type="application/json", **PO)
        self.assertEqual(bad.status_code, 409)
        resumed = self.client.post(
            f"/api/v1/automation/release-runs/{run_id}/action",
            {"action": "resume", "target_task_id": str(self.third.id)}, content_type="application/json", **PO,
        )
        self.assertEqual(resumed.status_code, 200, resumed.content)
        self.assertEqual(resumed.json()["run"]["state"], "ACTIVE")
        self.assertEqual(resumed.json()["run"]["target_task_id"], str(self.third.id))
        self.assertFalse(resumed.json()["run"]["pause_requested"])

    def test_api_for_application_release(self, _wt, _cli, _bg):
        app = Application.objects.create(name="Shop", repo_path="/home/runner/shop")
        release = ProjectRelease.objects.create(application=app, title="App-Release", version="1.0")
        task = Task.objects.create(title="App-Task", application=app, release=release, release_position=1, status="TODO")
        url = f"/api/v1/automation/releases/{release.id}"
        response = self.client.post(f"{url}/start", {"target_task_id": str(task.id)}, content_type="application/json", **PO)
        self.assertEqual(response.status_code, 200, response.content)
        data = self.client.get(url).json()
        self.assertEqual(data["run"]["state"], "ACTIVE")
        self.assertEqual([t["task_id"] for t in data["tasks"]], [str(task.id)])
        foreign = self.client.post(
            f"/api/v1/automation/releases/{self.release.id}/start", {"target_task_id": str(task.id)},
            content_type="application/json", **PO,
        )
        self.assertEqual(foreign.status_code, 409)
        cancel = self.client.post(f"/api/v1/automation/release-runs/{data['run']['id']}/action",
                                  {"action": "cancel"}, content_type="application/json", **PO)
        self.assertEqual(cancel.json()["run"]["state"], "CANCELLED")
