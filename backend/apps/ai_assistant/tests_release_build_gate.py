"""TW-344: Release-Automatiklauf wartet nach dem Merge auf einen grünen Build des Zielbranches."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation, release_automation
from apps.ai_assistant.models import AutomationRun, ReleaseAutomationRun
from apps.cicd.models import BuildRun
from apps.cicd.services import process_build_event
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease
from apps.tasks.models import Task
from apps.tasks.services_forgejo import ForgejoSyncError

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}
FORGEJO = "http://forgejo.local"
MERGE = "a" * 40
LATER = "b" * 40
OLD = "c" * 40
PR_URL = f"{FORGEJO}/team/ai-taskmanager/pulls/12"


def merged_pr(**extra):
    return {
        "number": 12, "url": PR_URL, "state": "closed", "merged": True, "merge_commit_sha": MERGE,
        "merged_at": timezone.now().isoformat(), "base_ref": "main", "head_ref": "ai/tw-1", "head_sha": "d" * 40,
        **extra,
    }


def includes(_task, build_commit, merge_commit):
    return build_commit in (merge_commit, LATER)


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="t")
@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
@patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": "pending", "description": "1 Prüfung(en)"})
@patch("apps.tasks.services_forgejo.commit_includes", side_effect=includes)
@patch("apps.tasks.services_forgejo.get_pr", return_value=merged_pr())
class ReleaseBuildGateTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.app = Application.objects.create(name="Threadweaver", git_url=f"{FORGEJO}/team/ai-taskmanager.git")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        self.other_app = Application.objects.create(name="Fremd", git_url=f"{FORGEJO}/team/fremd.git")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="3.1")
        self.first = self._task("Erster", 1)
        self.second = self._task("Zweiter", 2)

    def _task(self, title, position):
        return Task.objects.create(
            title=title, project=self.project, status="TODO", release=self.release, release_position=position,
        )

    def _advance(self, run):
        outcome = release_automation.advance(run.id)
        run.refresh_from_db()
        return outcome, run

    def _merged_first(self):
        """Lauf gestartet, erster Task per PR #12 gemergt, Task-Lauf fertig."""
        run = release_automation.start_run(self.release, actor="morgan")
        self._advance(run)
        Task.objects.filter(id=self.first.id).update(status="REVIEW", forgejo_pr_number=12, forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=self.first).update(state="DONE")
        return run

    def _build(self, commit=MERGE, branch="main", status="SUCCESS", application=None, **extra):
        return BuildRun.objects.create(
            application=application or self.app, commit_sha=commit, branch=branch, status=status, **extra,
        )

    def _second_started(self):
        return AutomationRun.objects.filter(task=self.second).exists()

    # -- Merge-Commit und Zielbranch -------------------------------------------------------

    def test_after_the_merge_the_run_stores_the_merge_commit_and_waits_for_the_build(self, *_):
        run = self._merged_first()
        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.state), (automation.WAIT, "ACTIVE"))
        self.assertEqual(run.current_task_id, self.first.id)
        gate = run.context["build_gate"]
        self.assertEqual(gate["task_id"], str(self.first.id))
        self.assertEqual(gate["merge_commit"], MERGE)
        self.assertEqual(gate["target_branch"], "main")
        self.assertEqual(gate["repo"], "team/ai-taskmanager")
        self.assertEqual(gate["pr_number"], 12)
        self.assertIn("aaaaaaaaaaaa", gate["reason"])
        self.assertFalse(self._second_started())
        data = release_automation.serialize(run)
        self.assertEqual(data["build_gate"]["merge_commit"], MERGE)
        rows = {r["task_id"]: r["state"] for r in release_automation.status(self.release)["tasks"]}
        self.assertEqual(rows[str(self.first.id)], "build")

    def test_green_build_of_the_target_branch_containing_the_merge_starts_the_next_task(self, *_):
        run = self._merged_first()
        self._advance(run)
        build = self._build(commit=LATER)
        outcome, run = self._advance(run)
        self.assertEqual(outcome, automation.WAIT)
        self.assertEqual(run.current_task_id, self.second.id)
        self.assertTrue(self._second_started())
        self.assertNotIn("build_gate", run.context)
        proof = run.context["merges"][str(self.first.id)]
        self.assertEqual((proof["merge_commit"], proof["target_branch"]), (MERGE, "main"))
        self.assertEqual((proof["build_id"], proof["build_commit"]), (str(build.id), LATER))

    # -- Falsche Nachweise -----------------------------------------------------------------

    def test_pr_build_old_build_and_foreign_build_do_not_satisfy_the_gate(self, *_):
        run = self._merged_first()
        self._advance(run)
        self._build(commit=MERGE, branch="ai/tw-1")  # grüner PR-/Branch-Build
        self._build(commit=OLD)  # alter Build ohne den Merge-Commit
        self._build(commit=MERGE, application=self.other_app)  # fremdes Repository
        BuildRun.objects.create(project=self.project, commit_sha=MERGE, branch="main", status="SUCCESS")
        self._build(commit=LATER, status="PENDING")  # ausstehend
        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.state, run.current_task_id), (automation.WAIT, "ACTIVE", self.first.id))
        self.assertFalse(self._second_started())

    def test_merge_into_another_branch_halts_with_reason(self, get_pr, *_):
        get_pr.return_value = merged_pr(base_ref="develop")
        run = self._merged_first()
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_BRANCH"))
        self.assertIn("develop", run.halt_reason)
        self.assertIn("main", run.halt_reason)
        self.assertNotIn("skip_task", run.halt_actions)

    def test_pr_of_a_foreign_repository_halts(self, get_pr, *_):
        get_pr.return_value = merged_pr(url=f"{FORGEJO}/team/fremd/pulls/12")
        run = self._merged_first()
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_REPO"))
        self.assertIn("team/ai-taskmanager", run.halt_reason)

    # -- Rote CI, fehlende und nicht prüfbare Nachweise ------------------------------------

    def test_red_ci_halts_and_a_later_green_build_webhook_continues(self, _pr, _inc, ci_state, *_):
        ci_state.return_value = {"state": "failure", "description": "Fehlgeschlagen: build (push)"}
        run = self._merged_first()
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_FAILED"))
        self.assertIn("Fehlgeschlagen: build (push)", run.halt_reason)
        self.assertEqual(run.halt_actions, ["resume", "cancel"])
        sha_arg = ci_state.call_args.args[1]
        self.assertEqual(sha_arg, MERGE)
        self.assertTrue(ci_state.call_args.kwargs.get("exclude_pull_request"))

        # Ein Build eines anderen Zweigs weckt nicht
        process_build_event({"commit_sha": LATER, "branch": "ai/tw-1", "application_id": str(self.app.id)})
        run.refresh_from_db()
        self.assertEqual(run.state, "HALTED")
        # Der grüne Zielbranch-Build weckt den Lauf genau einmal, auch bei doppeltem Webhook
        payload = {"commit_sha": LATER, "branch": "main", "application_id": str(self.app.id)}
        process_build_event(payload)
        process_build_event(payload)
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")
        _, run = self._advance(run)
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)
        self.assertEqual(AutomationRun.objects.filter(task=self.second).count(), 1)

    def test_failed_build_report_containing_the_merge_halts(self, *_):
        run = self._merged_first()
        self._advance(run)
        self._build(commit=MERGE, status="FAILURE")
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_FAILED"))
        self.assertIn("aaaaaaa", run.halt_reason)

    def test_unreachable_forgejo_halts_as_not_verifiable(self, get_pr, *_):
        get_pr.side_effect = ForgejoSyncError("Forgejo ist nicht erreichbar.")
        run = self._merged_first()
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_UNVERIFIABLE"))
        self.assertIn("Forgejo ist nicht erreichbar.", run.halt_reason)
        self.assertFalse(self._second_started())

    def test_missing_merge_commit_halts_as_not_verifiable(self, get_pr, *_):
        get_pr.return_value = merged_pr(merge_commit_sha="")
        run = self._merged_first()
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_UNVERIFIABLE"))
        self.assertIn("Merge-Commit", run.halt_reason)

    def test_comparison_error_halts_as_not_verifiable(self, _pr, inc, *_):
        inc.side_effect = ForgejoSyncError("Forgejo konnte die Commits nicht vergleichen (HTTP 500).")
        run = self._merged_first()
        self._advance(run)
        self._build(commit=LATER)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_UNVERIFIABLE"))
        self.assertIn("HTTP 500", run.halt_reason)

    def test_missing_build_evidence_halts_after_the_wait_limit_and_resume_waits_again(self, *_):
        run = self._merged_first()
        _, run = self._advance(run)
        ctx = dict(run.context)
        ctx["build_gate"] = {**ctx["build_gate"], "waiting_since": (timezone.now() - timedelta(hours=3)).isoformat()}
        ReleaseAutomationRun.objects.filter(id=run.id).update(context=ctx)
        _, run = self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_MISSING"))
        self.assertIn("Kein grüner Build", run.halt_reason)
        release_automation.apply_action(run, "resume", actor="morgan")
        outcome, run = self._advance(run)
        self.assertEqual((outcome, run.state), (automation.WAIT, "ACTIVE"))

    # -- Wiederaufnahme und Doppelungen ----------------------------------------------------

    def test_restart_keeps_the_gate_and_starts_the_next_task_only_once(self, get_pr, *_):
        run = self._merged_first()
        self._advance(run)
        calls = get_pr.call_count
        ReleaseAutomationRun.objects.filter(id=run.id).update(heartbeat_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(release_automation.resume_orphaned_runs(), 1)
        _, run = self._advance(run)
        self.assertEqual(run.context["build_gate"]["merge_commit"], MERGE)
        self.assertEqual(get_pr.call_count, calls)  # gespeicherter Merge-Commit, kein erneutes Ermitteln
        self._build(commit=MERGE)
        process_build_event({"commit_sha": MERGE, "branch": "main", "application_id": str(self.app.id)})
        self._advance(run)
        self._advance(run)
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)
        self.assertEqual(AutomationRun.objects.filter(task=self.second).count(), 1)

    def test_comparison_results_are_cached(self, _pr, inc, *_):
        run = self._merged_first()
        self._advance(run)
        self._build(commit=OLD)
        self._advance(run)
        self._advance(run)
        self.assertEqual(inc.call_count, 1)

    def test_task_without_merge_needs_no_build(self, get_pr, *_):
        run = release_automation.start_run(self.release, actor="morgan")
        self._advance(run)
        Task.objects.filter(id=self.first.id).update(status="DONE")
        AutomationRun.objects.filter(task=self.first).update(state="DONE")
        _, run = self._advance(run)
        self.assertEqual(run.current_task_id, self.second.id)
        get_pr.assert_not_called()


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="t")
class BranchCiStateTests(TestCase):
    """Ein Fast-Forward-Merge trägt die PR-Prüfungen am selben Commit: Sie zählen für den Zielbranch nicht."""

    def setUp(self):
        project = Project.objects.create(name="TW", git_url=f"{FORGEJO}/team/ai-taskmanager.git")
        self.task = Task.objects.create(title="T", project=project)

    def _state(self, statuses, **kwargs):
        from apps.tasks import services_forgejo

        class Resp:
            status_code = 200

            def json(self):
                return {"state": "success", "statuses": statuses}

        with patch("apps.tasks.services_forgejo.requests.get", return_value=Resp()):
            return services_forgejo.get_ci_state(self.task, MERGE, **kwargs)["state"]

    def test_pull_request_statuses_are_ignored_for_the_target_branch(self):
        pr_only = [{"context": "CI / tests (pull_request)", "status": "success"}]
        self.assertEqual(self._state(pr_only), "success")
        self.assertEqual(self._state(pr_only, exclude_pull_request=True), "none")
        mixed = [
            {"context": "CI / tests (pull_request)", "status": "failure"},
            {"context": "CI / build (push)", "status": "pending"},
        ]
        self.assertEqual(self._state(mixed, exclude_pull_request=True), "pending")
        red = [{"context": "CI / build (push)", "status": "failure"}]
        self.assertEqual(self._state(red, exclude_pull_request=True), "failure")
