"""TW-345: Merge-Regel des Release-Automatiklaufs – manuell (PO entscheidet) oder automatisch nach grüner CI.

Der automatische Merge nutzt die vorhandene Task-Merge-Funktion (`automation.apply_action(…, "merge")` →
`merge_approved_pull_request`) mit gemeinsamer PR-Sperre sowie Freigabe-, Release-, Konflikt- und CI-Prüfung.
"""
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant import automation, release_automation
from apps.ai_assistant.models import AutomationRun
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}
FORGEJO = "http://forgejo.local"
API = f"{FORGEJO}/api/v1/repos/team/ai-taskmanager"
HEAD = "a" * 40
PR_URL = f"{FORGEJO}/team/ai-taskmanager/pulls/12"
GREEN = {"state": "success", "description": "1 Prüfung(en) erfolgreich"}


def open_pr(**extra):
    return {
        "number": 12, "url": PR_URL, "state": "open", "merged": False, "mergeable": True,
        "head_sha": HEAD, "head_ref": "ai/tw-1", "base_ref": "main", **extra,
    }


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="t")
@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree")
@patch("apps.tasks.services_forgejo.merge_pr")
@patch("apps.tasks.services_forgejo.get_ci_state", return_value=GREEN)
@patch("apps.tasks.services_forgejo.get_pr_settled", return_value=open_pr())
@patch("apps.tasks.services_forgejo.get_pr", return_value=open_pr())
class ReleaseMergeRuleTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        app = Application.objects.create(name="KIKokon", git_url=f"{FORGEJO}/team/ai-taskmanager.git")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="3.2")
        self.first = self._task("Erster", 1)
        self.second = self._task("Zweiter", 2)
        # Zielbranch-Gate (TW-344) prüft tests_release_build_gate; hier steuerbar
        gate = patch.object(release_automation, "_gate_step", return_value=None)
        self.gate = gate.start()
        self.addCleanup(gate.stop)

    def _task(self, title, position):
        return Task.objects.create(
            title=title, project=self.project, status="TODO", release=self.release, release_position=position,
        )

    def _advance(self, run):
        outcome = release_automation.advance(run.id)
        run.refresh_from_db()
        return outcome, run

    def _at_merge_halt(self, merge_rule, actions=("merge", "resume"), head=HEAD):
        """Release-Lauf bis zum Halt des Task-Laufs vor „PR mergen“; der PO hat `head` freigegeben."""
        run = release_automation.start_run(self.release, actor="morgan", merge_rule=merge_rule)
        self._advance(run)
        approval = {"repo": API, "number": 12, "head_sha": head, "base": "main"}
        Task.objects.filter(id=self.first.id).update(
            status="APPROVED", forgejo_pr_number=12, forgejo_pr_url=PR_URL, forgejo_pr_approval=approval,
        )
        AutomationRun.objects.filter(task=self.first).update(
            state="HALTED", step="MERGE", halt_code="MERGE_READY", halt_reason="PR #12 ist freigegeben.",
            halt_actions=[*actions, "cancel"],
        )
        return run

    # -- Manuell ------------------------------------------------------------------------------

    def test_manual_rule_waits_for_the_po_merge_decision(self, _get, _settled, _ci, merge, *_):
        run = self._at_merge_halt("MANUAL")
        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "MERGE"))
        self.assertIn("PR mergen", run.halt_reason)
        merge.assert_not_called()
        self.assertFalse(Task.objects.get(id=self.first.id).forgejo_pr_merged)
        self.assertEqual(release_automation.resume_orphaned_runs(), 0)
        merge.assert_not_called()
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())

    # -- Automatisch --------------------------------------------------------------------------

    def test_auto_rule_merges_the_current_approved_pr_and_waits_for_the_build(self, _get, _settled, _ci, merge, *_):
        run = self._at_merge_halt("AUTO_AFTER_CI")
        self.gate.return_value = automation.WAIT  # Zielbranch-Build noch nicht grün
        outcome, run = self._advance(run)

        merge.assert_called_once()
        self.assertEqual(merge.call_args.args[1], HEAD)  # genau der freigegebene Stand
        task = Task.objects.get(id=self.first.id)
        self.assertTrue(task.forgejo_pr_merged)
        self.assertEqual(task.status, "REVIEW")  # Governance: bleibt bis zum PO-Stage-Deploy auf REVIEW
        self.assertEqual(AutomationRun.objects.get(task=self.first).state, "DONE")
        self.assertEqual((outcome, run.state, run.current_task_id), (automation.WAIT, "ACTIVE", self.first.id))
        self.assertTrue(any("automatisch gemergt" in h["note"] for h in run.history))
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())

        self.gate.return_value = None  # grüner Zielbranch-Build
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)
        merge.assert_called_once()
        release = ProjectRelease.objects.get(pk=self.release.pk)
        self.assertEqual(release.status, self.release.status)  # kein Stage-Deployment

    def test_changed_pr_head_prevents_the_auto_merge(self, _get, settled, _ci, merge, *_):
        run = self._at_merge_halt("AUTO_AFTER_CI")
        settled.return_value = open_pr(head_sha="b" * 40)
        _, run = self._advance(run)
        merge.assert_not_called()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "MERGE"))
        self.assertIn("aktuellen Pull-Request-Stand", run.halt_reason)
        self.assertEqual(AutomationRun.objects.get(task=self.first).halt_code, "MERGE_BLOCKED")
        # „Fortsetzen“ des Release-Laufs versucht den gesperrten Merge nicht von selbst erneut
        release_automation.apply_action(run, "resume", actor="morgan")
        _, run = self._advance(run)
        merge.assert_not_called()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "MERGE"))

    def test_blocked_merges_are_never_executed_automatically(self, _get, settled, ci, merge, *_):
        cases = {
            "approval": lambda: Task.objects.filter(id=self.first.id).update(forgejo_pr_approval={}),
            "conflict": lambda: setattr(settled, "return_value", open_pr(mergeable=False)),
            "ci_failure": lambda: setattr(ci, "return_value", {"state": "failure", "description": "rot"}),
            "ci_pending": lambda: setattr(ci, "return_value", {"state": "pending", "description": "läuft"}),
            "release_lock": lambda: ProjectRelease.objects.filter(pk=self.release.pk).update(status="DEPLOYED_TEST"),
        }
        for name, block in cases.items():
            with self.subTest(name):
                AutomationRun.objects.all().delete()
                release_automation.ReleaseAutomationRun.objects.all().delete()
                ProjectRelease.objects.filter(pk=self.release.pk).update(status="PLANNED")
                Task.objects.filter(id=self.first.id).update(
                    status="TODO", forgejo_pr_number=None, forgejo_pr_approval={},
                )
                settled.return_value, ci.return_value = open_pr(), GREEN
                run = self._at_merge_halt("AUTO_AFTER_CI")
                block()
                _, run = self._advance(run)
                merge.assert_not_called()
                self.assertEqual((run.state, run.halt_code), ("HALTED", "MERGE"), name)
                self.assertFalse(Task.objects.get(id=self.first.id).forgejo_pr_merged)

    def test_merge_halt_without_merge_action_is_not_merged(self, _get, _settled, _ci, merge, *_):
        run = self._at_merge_halt("AUTO_AFTER_CI", actions=("resume",))  # Release-Sperre am Halt
        _, run = self._advance(run)
        merge.assert_not_called()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "MERGE"))

    def test_pause_request_prevents_the_auto_merge(self, _get, _settled, _ci, merge, *_):
        run = self._at_merge_halt("AUTO_AFTER_CI")
        release_automation.request_pause(run, actor="morgan")
        _, run = self._advance(run)
        merge.assert_not_called()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "MERGE"))
        self.assertIn("Anhalten", run.halt_reason)

    # -- Externer Merge in Forgejo ------------------------------------------------------------

    def test_external_merge_in_forgejo_is_detected_while_halted(self, get, _settled, _ci, merge, bg, *_):
        run = self._at_merge_halt("MANUAL")
        _, run = self._advance(run)
        self.assertEqual(run.state, "HALTED")

        get.return_value = open_pr(state="closed", merged=True)
        release_automation.resume_orphaned_runs()  # Watchdog
        run.refresh_from_db()
        task = Task.objects.get(id=self.first.id)
        self.assertTrue(task.forgejo_pr_merged)
        self.assertEqual(task.status, "REVIEW")
        self.assertEqual(run.state, "ACTIVE")
        merge.assert_not_called()
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)

    def test_external_merge_is_taken_over_instead_of_merging_again(self, get, _settled, _ci, merge, *_):
        run = self._at_merge_halt("AUTO_AFTER_CI")
        get.return_value = open_pr(state="closed", merged=True)
        _, run = self._advance(run)
        merge.assert_not_called()
        self.assertTrue(Task.objects.get(id=self.first.id).forgejo_pr_merged)
        self.assertEqual(run.current_task_id, self.second.id)
        self.assertTrue(any("in Forgejo gemergt" in h["note"] for h in run.history))

    # -- Abschaltbarkeit über SystemSettings (TW-396) -----------------------------------------

    def _set_auto_merge_enabled(self, enabled: bool):
        cfg = SystemSettings.get_solo()
        cfg.release_auto_merge_enabled = enabled
        cfg.save(update_fields=["release_auto_merge_enabled"])

    def test_disabled_setting_treats_running_auto_merge_run_as_manual(self, get, _settled, _ci, merge, *_):
        run = self._at_merge_halt("AUTO_AFTER_CI")
        self._set_auto_merge_enabled(False)

        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "MERGE"))
        self.assertIn("Systemeinstellungen deaktiviert", run.halt_reason)
        merge.assert_not_called()
        self.assertFalse(Task.objects.get(id=self.first.id).forgejo_pr_merged)
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())

        # Watchdog und Fortsetzen mergen ebenfalls nie selbst
        self.assertEqual(release_automation.resume_orphaned_runs(), 0)
        release_automation.apply_action(run, "resume", actor="morgan")
        _, run = self._advance(run)
        merge.assert_not_called()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "MERGE"))

        # Externer/manueller Merge wird wie bei MANUAL erkannt und setzt den Lauf fort
        get.return_value = open_pr(state="closed", merged=True)
        release_automation.resume_orphaned_runs()
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)
        merge.assert_not_called()

    def test_disabled_setting_hides_and_rejects_auto_after_ci(self, _get, _settled, _ci, merge, *_):
        self._set_auto_merge_enabled(False)
        url = f"/api/v1/automation/releases/{self.release.id}"

        status_data = self.client.get(url).json()
        self.assertFalse(status_data["auto_merge_enabled"])
        self.assertEqual(status_data["available_merge_rules"], ["MANUAL"])

        with self.assertRaises(automation.AutomationError):
            release_automation.start_run(self.release, actor="morgan", merge_rule="AUTO_AFTER_CI")

        resp = self.client.post(
            f"{url}/start",
            {"merge_rule": "AUTO_AFTER_CI"},
            content_type="application/json",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
            HTTP_X_KIKOKON_USER="morgan",
        )
        self.assertEqual(resp.status_code, 409)
        self.assertFalse(release_automation.ReleaseAutomationRun.objects.exists())

        # Manuelle Regel lässt sich weiter starten
        ok = self.client.post(
            f"{url}/start",
            {"merge_rule": "MANUAL"},
            content_type="application/json",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
            HTTP_X_KIKOKON_USER="morgan",
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(ok.json()["run"]["merge_rule"], "MANUAL")
        merge.assert_not_called()

    def test_enabled_setting_offers_auto_after_ci_and_merges_as_before(self, _get, _settled, _ci, merge, *_):
        self._set_auto_merge_enabled(True)
        status_data = self.client.get(f"/api/v1/automation/releases/{self.release.id}").json()
        self.assertTrue(status_data["auto_merge_enabled"])
        self.assertEqual(status_data["available_merge_rules"], ["MANUAL", "AUTO_AFTER_CI"])

        run = self._at_merge_halt("AUTO_AFTER_CI")
        _, run = self._advance(run)
        merge.assert_called_once()
        self.assertTrue(Task.objects.get(id=self.first.id).forgejo_pr_merged)
        self.assertEqual(run.current_task_id, self.second.id)
