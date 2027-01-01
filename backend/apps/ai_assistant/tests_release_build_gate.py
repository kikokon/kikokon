"""TW-344: Release-Automatiklauf wartet nach dem Merge auf einen grünen Build des Zielbranches."""
from datetime import timedelta
from unittest.mock import Mock, patch

from django.db import transaction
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
GREEN_CI = {"state": "success", "description": "1 Prüfung(en)", "pending_jobs": []}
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

    def test_green_build_of_the_target_branch_containing_the_merge_starts_the_next_task(self, _pr, _inc, ci_state, *_):
        ci_state.return_value = GREEN_CI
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
        red = {"state": "failure", "description": "Fehlgeschlagen: build (push)"}
        ci_state.side_effect = lambda _task, sha, **_kw: red if sha == MERGE else GREEN_CI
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

    def test_restart_keeps_the_gate_and_starts_the_next_task_only_once(self, get_pr, _inc, ci_state, *_):
        run = self._merged_first()
        self._advance(run)
        calls = get_pr.call_count
        ReleaseAutomationRun.objects.filter(id=run.id).update(heartbeat_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(release_automation.resume_orphaned_runs(), 1)
        _, run = self._advance(run)
        self.assertEqual(run.context["build_gate"]["merge_commit"], MERGE)
        self.assertEqual(get_pr.call_count, calls)  # gespeicherter Merge-Commit, kein erneutes Ermitteln
        self._build(commit=MERGE)
        ci_state.return_value = GREEN_CI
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


RUST = "Kern-Worker / Rust-Prüfungen (push)"
IMAGE = "CI / Build Multi-Arch Images & Push to Forgejo (push)"
REPORT = "CI / Build-Meldung an KIKokon (push)"
STAGE = "CI / Test-Stage auf dem Worker-Host aktualisieren (push)"


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="t")
@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
@patch("apps.tasks.services_forgejo.commit_includes", side_effect=includes)
@patch("apps.tasks.services_forgejo.get_pr", side_effect=lambda _task, **_kw: merged_pr())
class OtherWorkflowGateTests(TestCase):
    """TW-780: Ein grüner Image-Bau überstimmt keine rote oder laufende Prüfung desselben Commits."""

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.app = Application.objects.create(name="Threadweaver", git_url=f"{FORGEJO}/team/ai-taskmanager.git")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="3.1")
        self.first, self.second = (
            Task.objects.create(title=title, project=self.project, status="TODO", release=self.release, release_position=i)
            for i, title in enumerate(("Erster", "Zweiter"), 1)
        )
        # Antwort von Forgejo je Commit: {Prüfung: Status}, None = nicht erreichbar, Zahl = HTTP-Status
        self.checks = {}
        self.has_actions = True
        get = patch("apps.tasks.services_forgejo.requests.get", side_effect=self._forgejo)
        get.start()
        self.addCleanup(get.stop)

    def _forgejo(self, url, **_kwargs):
        if url.endswith("/actions/tasks"):
            return Mock(status_code=200, json=Mock(return_value={"total_count": 0, "workflow_runs": []}))
        if url.endswith("/repos/team/ai-taskmanager"):
            return Mock(status_code=200, json=Mock(return_value={"has_actions": self.has_actions}))
        checks = self.checks.get(url.split("/commits/")[1].split("/")[0], {})
        if checks is None:
            return Mock(status_code=503)
        if isinstance(checks, int):
            return Mock(status_code=checks)
        statuses = [
            {"context": name, "status": status, "description": "", "created_at": "2026-12-30T10:00:00Z"}
            for name, status in checks.items()
        ]
        return Mock(status_code=200, json=Mock(return_value={"state": "pending", "statuses": statuses}))

    def _merged(self):
        run = release_automation.start_run(self.release, actor="po-test")
        release_automation.advance(run.id)
        Task.objects.filter(id=self.first.id).update(status="REVIEW", forgejo_pr_number=12, forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=self.first).update(state="DONE")
        return self._advance(run)

    def _advance(self, run):
        release_automation.advance(run.id)
        run.refresh_from_db()
        return run

    def _report(self, commit=MERGE, **extra):
        process_build_event({"commit_sha": commit, "branch": "main", "application_id": str(self.app.id), **extra})

    def _started(self):
        return AutomationRun.objects.filter(task=self.second).count()

    def test_red_check_of_another_workflow_keeps_the_halt(self, *_):
        self.checks[MERGE] = {RUST: "failure", IMAGE: "pending"}
        run = self._merged()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_FAILED"))
        self.checks[MERGE] = {RUST: "failure", IMAGE: "success", REPORT: "pending"}
        self._report()
        run = self._advance(run)
        self.assertEqual((run.state, run.halt_code, self._started()), ("HALTED", "BUILD_FAILED", 0))
        self.assertIn("Rust-Prüfungen", run.halt_reason)

        # Neu gestartet und grün: „Erneut prüfen und fortsetzen“ geht weiter
        self.checks[MERGE][RUST] = "success"
        release_automation.apply_action(run, "resume", actor="po-test")
        run = self._advance(run)
        self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.second.id, 1))

    def test_running_check_waits_and_continues_without_a_new_report(self, *_):
        self.checks[MERGE] = {RUST: "pending", IMAGE: "success", REPORT: "pending", STAGE: "pending"}
        run = self._merged()
        self._report()
        run = self._advance(run)
        self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
        self.assertIn("Rust-Prüfungen", run.context["build_gate"]["reason"])
        self.assertNotIn("Build-Meldung", run.context["build_gate"]["reason"])
        self.checks[MERGE][RUST] = "success"  # Meldung und Teststage laufen noch, sie prüfen nichts
        run = self._advance(run)
        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1))

    def test_wait_limit_starts_again_with_the_green_report(self, *_):
        self.checks[MERGE] = {RUST: "pending", IMAGE: "pending"}
        run = self._merged()
        self._wait_expired(run)
        self._build_row()
        self.checks[MERGE][IMAGE] = "success"
        run = self._advance(run)
        self.assertEqual((run.state, self._started()), ("ACTIVE", 0), run.halt_reason)
        self._wait_expired(run)
        run = self._advance(run)
        self.assertEqual((run.state, run.halt_code, self._started()), ("HALTED", "BUILD_MISSING", 0))
        self.assertIn("Rust-Prüfungen", run.halt_reason)
        self.assertNotIn("Kein grüner Build", run.halt_reason)

    def _build_row(self):
        BuildRun.objects.create(application=self.app, commit_sha=MERGE, branch="main", status="SUCCESS")

    def _wait_expired(self, run):
        run.refresh_from_db()
        gate = {**run.context["build_gate"], "waiting_since": (timezone.now() - timedelta(hours=3)).isoformat()}
        ReleaseAutomationRun.objects.filter(id=run.id).update(context={**run.context, "build_gate": gate})

    def test_unavailable_ci_state_waits_and_then_halts_with_reason(self, *_):
        self.checks[MERGE] = None
        run = self._merged()
        self._report()
        run = self._advance(run)
        self.assertEqual((run.state, self._started()), ("ACTIVE", 0))
        self._wait_expired(run)
        run = self._advance(run)
        self.assertEqual((run.state, run.halt_code, self._started()), ("HALTED", "BUILD_MISSING", 0))
        self.assertIn("HTTP 503", run.halt_reason)

    def test_vanished_status_list_does_not_overrule_a_known_red_check(self, *_):
        self.checks[MERGE] = {RUST: "failure", IMAGE: "success"}
        run = self._merged()
        self.assertEqual(run.halt_code, "BUILD_FAILED")
        self.checks[MERGE] = {}
        self._report()
        run = self._advance(run)
        self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
        self._wait_expired(run)
        run = self._advance(run)
        self.assertEqual((run.state, run.halt_code, self._started()), ("HALTED", "BUILD_MISSING", 0))
        self.assertIn("keine Prüfungen mehr", run.halt_reason)

    def test_later_image_builds_do_not_restart_the_wait_limit(self, *_):
        self.checks = {MERGE: {RUST: "pending", IMAGE: "success"}, LATER: {RUST: "pending", IMAGE: "success"}}
        run = self._merged()
        self._report()
        run = self._advance(run)
        self.assertEqual(run.state, "ACTIVE")
        self._wait_expired(run)
        self._report(LATER)
        run = self._advance(run)
        self.assertEqual((run.state, run.halt_code, self._started()), ("HALTED", "BUILD_MISSING", 0))
        self.assertIn(LATER[:12], run.halt_reason)

    def test_app_with_reports_only_continues_when_actions_are_switched_off(self, *_):
        """Auch nach einem Wechsel des Build-Systems: Frühere Läufe in Forgejo Actions belegen keine heutige CI."""
        for status in (403, 404):
            for former_ci in (False, True):
                with self.subTest(status=status, former_ci=former_ci), transaction.atomic():
                    if former_ci:
                        self._report(LATER, run_url=f"{FORGEJO}/team/ai-taskmanager/actions/runs/7")
                    self.checks[MERGE] = status
                    self.has_actions = False
                    run = self._merged_with_reports(MERGE, run_url="https://ci.example.org/job/7")
                    self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                    transaction.set_rollback(True)

    def test_build_in_another_system_does_not_prove_that_there_is_no_ci(self, *_):
        """Mischbetrieb: Images baut ein anderes System, die Rust-Prüfungen laufen in Forgejo, der Token darf sie nicht lesen."""
        self.checks[MERGE] = 403
        run = self._merged_with_reports(MERGE, run_url="https://ci.example.org/job/7")
        self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
        self._wait_expired(run)
        run = self._advance(run)
        self.assertEqual((run.state, run.halt_code, self._started()), ("HALTED", "BUILD_MISSING", 0))
        self.assertIn("accept_no_ci", run.halt_actions)

    def test_refused_ci_state_without_proof_halts_until_the_user_confirms_once(self, *_):
        self.checks[MERGE] = 403
        run = self._merged_with_reports(MERGE)
        self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
        self._wait_expired(run)
        run = self._advance(run)
        self.assertEqual((run.state, run.halt_code, self._started()), ("HALTED", "BUILD_MISSING", 0))
        self.assertIn("HTTP 403", run.halt_reason)
        self.assertIn("Leserecht", run.halt_reason)
        self.assertEqual(run.halt_actions, ["resume", "accept_no_ci", "cancel"])

        # „Erneut prüfen“ ist keine Bestätigung
        release_automation.apply_action(run, "resume", actor="po-test")
        run = self._advance(run)
        self.assertEqual((run.state, self._started()), ("ACTIVE", 0))
        self._wait_expired(run)
        run = self._advance(run)
        release_automation.apply_action(run, "accept_no_ci", actor="po-test")
        run = self._advance(run)
        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
        self.assertTrue(any("po-test" in h["note"] and "ohne Forgejo-CI" in h["note"] for h in run.history))

        # Der nächste Task derselben Anwendung hält nicht erneut an
        Task.objects.filter(id=self.second.id).update(status="REVIEW", forgejo_pr_number=12, forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=self.second).update(state="DONE")
        run = self._advance(self._advance(run))
        self.assertIn(str(self.second.id), run.context["merges"], run.halt_reason)

    def test_confirmation_ends_as_soon_as_a_ci_is_seen(self, *_):
        self.checks[MERGE] = 403
        run = self._merged_with_reports(MERGE)
        self._wait_expired(run)
        run = self._advance(run)
        release_automation.apply_action(run, "accept_no_ci", actor="po-test")
        self.checks[MERGE] = {RUST: "pending", IMAGE: "success"}
        run = self._advance(run)
        self.checks[MERGE] = 403
        run = self._advance(run)
        self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
        self.checks[MERGE] = {RUST: "success", IMAGE: "success"}
        run = self._advance(run)
        self.assertEqual(self._started(), 1)
        self.assertEqual(run.context.get("no_ci_repos"), [])

    def test_single_vanished_check_is_awaited_until_it_is_green(self, *_):
        for before in ("failure", "pending"):
            with self.subTest(before=before), transaction.atomic():
                self.checks[MERGE] = {RUST: before, IMAGE: "success"}
                run = self._merged()
                self._report()
                run = self._advance(run)
                self.checks[MERGE] = {IMAGE: "success"}  # nur der Rust-Status fehlt
                if run.state == "HALTED":
                    release_automation.apply_action(run, "resume", actor="po-test")
                run = self._advance(run)
                self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
                self.assertIn("nicht mehr: Rust-Prüfungen", run.context["build_gate"]["reason"])
                self._wait_expired(run)
                run = self._advance(run)
                self.assertEqual((run.state, run.halt_code), ("HALTED", "BUILD_MISSING"))
                self.checks[MERGE] = {RUST: "success", IMAGE: "success"}
                release_automation.apply_action(run, "resume", actor="po-test")
                run = self._advance(run)
                self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                transaction.set_rollback(True)

    def test_complete_merge_commit_does_not_wait_for_a_later_commit(self, *_):
        self.checks = {MERGE: {RUST: "success", IMAGE: "success"}, LATER: {RUST: "pending", IMAGE: "success"}}
        self._build_row()
        run = self._merged_with_reports(LATER)
        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
        self.assertEqual(run.context["merges"][str(self.first.id)]["build_commit"], MERGE)

    def test_running_later_commit_is_awaited_when_the_merge_commit_is_red(self, *_):
        self.checks = {MERGE: {RUST: "failure", IMAGE: "success"}, LATER: {RUST: "pending", IMAGE: "success"}}
        self._build_row()
        run = self._merged_with_reports(LATER)
        self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
        self.assertIn(LATER[:12], run.context["build_gate"]["reason"])

    def test_order_of_the_reports_does_not_matter(self, *_):
        """Der spätere Commit enthält den Merge-Commit. Beide Meldereihenfolgen ergeben dasselbe."""
        cases = (  # Rust am Merge-Commit, Rust am späteren Commit, Ergebnis, maßgeblicher Commit
            ("failure", "success", "next", LATER), ("failure", "pending", "wait", LATER),
            ("failure", "failure", "halt", LATER), ("pending", "success", "next", LATER),
            ("pending", "failure", "halt", LATER), ("success", "failure", "halt", LATER),
            ("success", "pending", "next", MERGE), (None, "success", "next", LATER),
        )
        for merge, later, expected, decisive in cases:
            for last in (MERGE, LATER):
                with self.subTest(merge=merge, later=later, last=last[:1]), transaction.atomic():
                    self.checks = {
                        MERGE: {RUST: merge, IMAGE: "success"} if merge else None, LATER: {RUST: later, IMAGE: "success"},
                    }
                    BuildRun.objects.create(
                        application=self.app, commit_sha=LATER if last == MERGE else MERGE, branch="main", status="SUCCESS",
                    )
                    run = self._merged_with_reports(last)
                    self.assertEqual(BuildRun.objects.order_by("-created_at").first().commit_sha, last)
                    if expected == "next":
                        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                        self.assertEqual(run.context["merges"][str(self.first.id)]["build_commit"], decisive)
                    elif expected == "wait":
                        self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
                        self.assertIn(decisive[:12], run.context["build_gate"]["reason"])
                    else:
                        self.assertEqual((run.halt_code, self._started()), ("BUILD_FAILED", 0))
                        self.assertIn(decisive[:12], run.halt_reason)
                    transaction.set_rollback(True)

    def test_red_later_commit_stays_open_while_its_successor_is_running(self, *_):
        """Merge-Commit grün, danach ein roter und ein laufender Commit: Der alte grüne Stand genügt nicht."""
        newest, order = "e" * 40, {MERGE: 0, LATER: 1, "e" * 40: 2}
        self.checks = {
            MERGE: {RUST: "success", IMAGE: "success"}, LATER: {RUST: "failure", IMAGE: "success"},
            newest: {RUST: "pending", IMAGE: "success"},
        }
        with patch("apps.tasks.services_forgejo.commit_includes", side_effect=lambda _t, a, b: order[a] >= order[b]):
            for commit in (newest, LATER):
                BuildRun.objects.create(application=self.app, commit_sha=commit, branch="main", status="SUCCESS")
            run = self._merged_with_reports(MERGE)
            self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
            self.checks[newest] = {RUST: "success", IMAGE: "success"}
            run = self._advance(run)
        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
        self.assertEqual(run.context["merges"][str(self.first.id)]["build_commit"], newest)

    def test_failed_comparison_of_two_commits_never_lets_the_next_task_start(self, *_):
        """Merge-Commit grün, Nachfolger rot, dessen Nachfolger läuft oder ist grün: Ohne Vergleich wartet der Lauf."""
        newest, order = "e" * 40, {MERGE: 0, LATER: 1, "e" * 40: 2}
        for last, broken in (("pending", (LATER, MERGE)), ("success", (newest, LATER)), ("pending", (newest, LATER))):
            asked = []

            def compare(_task, sha, other, broken=broken, asked=asked):
                asked.append((sha, other))
                # Dass alle den Merge-Commit enthalten, ist einmal belegt. Erst eine weitere Anfrage scheitert.
                if self.offline and (sha, other) == broken and asked.count(broken) > int(other == MERGE):
                    raise ForgejoSyncError("HTTP 502")
                return order[sha] >= order[other]

            with self.subTest(last=last, broken=[c[:1] for c in broken]), transaction.atomic():
                self.offline = True
                self.checks = {
                    MERGE: {RUST: "success", IMAGE: "success"}, LATER: {RUST: "failure", IMAGE: "success"},
                    newest: {RUST: last, IMAGE: "success"},
                }
                with patch("apps.tasks.services_forgejo.commit_includes", side_effect=compare):
                    for commit in (newest, LATER):
                        BuildRun.objects.create(application=self.app, commit_sha=commit, branch="main", status="SUCCESS")
                    run = self._merged_with_reports(MERGE)
                    self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
                    self.offline = False
                    self.checks[newest] = {RUST: "success", IMAGE: "success"}
                    run = self._advance(run)
                self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                transaction.set_rollback(True)

    def test_earlier_confirmation_does_not_cover_a_repository_with_a_visible_ci(self, *_):
        """Bestätigung aus einem früheren Task, jetzt zeigt der Merge-Commit eine rote Prüfung, der spätere HTTP 403."""
        for last, other in ((MERGE, "SUCCESS"), (LATER, "SUCCESS"), (LATER, "FAILURE"), (LATER, "")):
            with self.subTest(last=last[:1], other=other), transaction.atomic():
                self.checks = {MERGE: {RUST: "failure", IMAGE: "success"}, LATER: 403}
                if other:  # leer: Die Meldung zum Merge-Commit fehlt
                    BuildRun.objects.create(
                        application=self.app, commit_sha=LATER if last == MERGE else MERGE, branch="main", status=other,
                    )
                run = release_automation.start_run(self.release, actor="po-test")
                ReleaseAutomationRun.objects.filter(id=run.id).update(
                    context={**(run.context or {}), "no_ci_repos": ["team/ai-taskmanager"]},
                )
                run = self._merged_with_reports(last, started=run)
                self.assertEqual((run.current_task_id, self._started()), (self.first.id, 0))
                transaction.set_rollback(True)

    def test_known_red_later_commit_stays_open_until_a_green_proof(self, *_):
        """Merge-Commit grün, Nachfolger war rot: Ausfall, fehlender Status, Neustart oder neuer Bau sind kein Grün."""
        without_rust = {IMAGE: "success"}
        for then in (None, 403, {}, without_rust, {RUST: "pending", **without_rust}, "rebuild"):
            with self.subTest(then=then), transaction.atomic():
                self.checks = {
                    MERGE: {RUST: "success", IMAGE: "success"}, LATER: {RUST: "failure", IMAGE: "success"},
                }
                self._build_row()
                run = self._merged_with_reports(LATER)
                self.assertEqual((run.halt_code, self._started()), ("BUILD_FAILED", 0))
                if then == "rebuild":
                    BuildRun.objects.filter(commit_sha=LATER).update(status="RUNNING")
                    self.checks[LATER] = {RUST: "pending", IMAGE: "pending"}
                else:
                    self.checks[LATER] = then
                release_automation.apply_action(run, "resume", actor="po-test")
                run = self._advance(run)
                self.assertEqual((run.current_task_id, self._started()), (self.first.id, 0))
                self.assertIn(LATER[:12], run.context["build_gate"]["reason"])
                BuildRun.objects.filter(commit_sha=LATER).update(status="SUCCESS")
                self.checks[LATER] = {RUST: "success", IMAGE: "success"}
                run = self._advance(run)
                self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                transaction.set_rollback(True)

    def test_red_later_commit_counts_while_its_image_is_still_building(self, *_):
        for rust, expected in (("failure", "halt"), ("pending", "next"), ("success", "next")):
            with self.subTest(rust=rust), transaction.atomic():
                self.checks = {
                    MERGE: {RUST: "success", IMAGE: "success"}, LATER: {RUST: rust, IMAGE: "pending"},
                }
                BuildRun.objects.create(application=self.app, commit_sha=LATER, branch="main", status="RUNNING")
                run = self._merged_with_reports(MERGE)
                if expected == "halt":
                    self.assertEqual((run.halt_code, self._started()), ("BUILD_FAILED", 0))
                    self.assertIn(LATER[:12], run.halt_reason)
                else:
                    self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                transaction.set_rollback(True)

    def test_every_report_since_the_merge_counts(self, *_):
        """Viele neuere Bauten verdecken weder einen roten Nachfolger noch dessen späteren grünen Neustart."""
        between = "f" * 40  # grüner Commit zwischen Merge-Commit und rotem Nachfolger
        newer = [f"{i:040x}" for i in range(1, 31)]
        order = {sha: i for i, sha in enumerate((MERGE, between, LATER, *newer))}
        for last in (MERGE, between):
            with (
                self.subTest(last=last[:1]), transaction.atomic(),
                patch("apps.tasks.services_forgejo.commit_includes", side_effect=lambda _t, a, b: order[a] >= order[b]),
            ):
                self.checks = {sha: {RUST: "success", IMAGE: "success"} for sha in (MERGE, between)}
                self.checks |= {sha: {RUST: "pending", IMAGE: "pending"} for sha in newer}
                self.checks[LATER] = {RUST: "failure", IMAGE: "success"}
                for sha in (LATER, *newer):
                    BuildRun.objects.create(
                        application=self.app, commit_sha=sha, branch="main",
                        status="SUCCESS" if sha == LATER else "RUNNING",
                    )
                run = self._merged_with_reports(last)
                self.assertEqual((run.halt_code, self._started()), ("BUILD_FAILED", 0))
                self.assertIn(LATER[:12], run.halt_reason)
                self.checks[LATER] = {RUST: "success", IMAGE: "success"}
                release_automation.apply_action(run, "resume", actor="po-test")
                run = self._advance(run)
                self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                transaction.set_rollback(True)

    def test_red_report_during_the_evaluation_is_not_missed(self, *_):
        """Der rote Nachfolger wird gemeldet, während der Lauf noch die CI des Merge-Commits abfragt."""
        self.checks = {MERGE: {RUST: "success", IMAGE: "success"}, LATER: {RUST: "failure", IMAGE: "failure"}}
        from apps.tasks import services_forgejo
        read = services_forgejo.get_ci_state

        def read_and_report(task, sha, **kwargs):
            BuildRun.objects.get_or_create(
                application=self.app, commit_sha=LATER, branch="main", defaults={"status": "FAILURE"},
            )
            return read(task, sha, **kwargs)

        with patch("apps.tasks.services_forgejo.get_ci_state", side_effect=read_and_report):
            run = self._merged_with_reports(MERGE)
            self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
            run = self._advance(run)
        self.assertEqual((run.halt_code, self._started()), ("BUILD_FAILED", 0))

    def test_green_report_during_the_evaluation_prevents_the_halt(self, *_):
        """Der grüne Nachfolger wird gemeldet, während der Lauf noch die CI des Merge-Commits abfragt."""
        from apps.tasks import services_forgejo
        read, order = services_forgejo.get_ci_state, patch(
            "apps.tasks.services_forgejo.commit_includes", side_effect=lambda _t, a, b: a == b or a == LATER,
        )

        def read_and_report(task, sha, **kwargs):
            BuildRun.objects.get_or_create(
                application=self.app, commit_sha=LATER, branch="main", defaults={"status": "SUCCESS"},
            )
            return read(task, sha, **kwargs)

        # Rote Prüfung oder abgelaufene Wartezeit: Beides hielte den Lauf sonst an.
        for rust in ("failure", "pending"):
            with self.subTest(rust=rust), transaction.atomic(), order:
                self.checks = {MERGE: {RUST: "pending", IMAGE: "success"}, LATER: {RUST: "success", IMAGE: "success"}}
                run = self._merged_with_reports(MERGE)
                self.assertEqual((run.state, self._started()), ("ACTIVE", 0))
                gate = {**run.context["build_gate"], "waiting_since": (timezone.now() - timedelta(days=1)).isoformat()}
                ReleaseAutomationRun.objects.filter(id=run.id).update(context={**run.context, "build_gate": gate})
                self.checks[MERGE][RUST] = rust
                with patch("apps.tasks.services_forgejo.get_ci_state", side_effect=read_and_report):
                    run = self._advance(run)
                    self.assertEqual((run.state, run.halt_code, self._started()), ("ACTIVE", "", 0))
                    run = self._advance(run)
                self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                transaction.set_rollback(True)

    def test_outage_while_a_later_build_is_running_only_waits(self, *_):
        self.checks = {MERGE: {RUST: "success", IMAGE: "success"}, LATER: {RUST: "pending", IMAGE: "pending"}}
        BuildRun.objects.create(application=self.app, commit_sha=LATER, branch="main", status="RUNNING")

        def compare(_task, sha, _merge):
            if sha == LATER and self.offline:
                raise ForgejoSyncError("HTTP 502")
            return True

        self.offline = True
        with patch("apps.tasks.services_forgejo.commit_includes", side_effect=compare):
            run = self._merged_with_reports(MERGE)
            self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
            self.assertIn("HTTP 502", run.context["build_gate"]["reason"])
            self.offline = False
            run = self._advance(run)
        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)

    def test_merge_commit_without_a_build_report_follows_the_same_rules(self, *_):
        """Die Meldung zum Merge-Commit fehlt, Forgejo belegt seinen Image-Bau. Nur der Nachfolger hat eine Meldung."""
        push = (7, [{"id": 1, "name": release_automation.IMAGE_JOB, "status": "success"}])
        cases = (  # Rust am Merge-Commit, Rust am Nachfolger, Ergebnis
            ("success", "pending", "next"), ("success", "failure", "halt"), ("failure", "pending", "wait"),
            ("pending", "pending", "wait"), ("failure", "success", "next"), ("success", "rebuild", "wait"),
        )
        for merge, later, expected in cases:
            with (
                self.subTest(merge=merge, later=later), transaction.atomic(),
                patch("apps.tasks.services_forgejo.get_push_jobs", return_value=push),
            ):
                self.checks = {
                    MERGE: {RUST: merge, IMAGE: "success"},
                    LATER: {RUST: "failure" if later == "rebuild" else later, IMAGE: "success"},
                }
                run = self._merged_with_reports(LATER)
                if later == "rebuild":
                    self.assertEqual(run.halt_code, "BUILD_FAILED")
                    BuildRun.objects.filter(commit_sha=LATER).update(status="RUNNING")
                    self.checks[LATER] = {RUST: "pending", IMAGE: "pending"}
                    release_automation.apply_action(run, "resume", actor="po-test")
                    run = self._advance(run)
                if expected == "next":
                    self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                elif expected == "halt":
                    self.assertEqual((run.halt_code, self._started()), ("BUILD_FAILED", 0))
                else:
                    self.assertEqual((run.state, run.current_task_id, self._started()), ("ACTIVE", self.first.id, 0))
                transaction.set_rollback(True)

    def test_app_with_forgejo_ci_waits_when_the_ci_state_is_refused(self, *_):
        """Frühere Meldungen aus Forgejo Actions oder ein gesehener Stand: Ohne Bestätigung geht es nicht weiter."""
        for proof in ("run_url", "seen"):
            with self.subTest(proof=proof), transaction.atomic():
                if proof == "run_url":
                    BuildRun.objects.create(
                        application=self.app, commit_sha=OLD, branch="main", status="SUCCESS",
                        run_url=f"{FORGEJO}/team/ai-taskmanager/actions/runs/7",
                    )
                    self.checks[MERGE] = 404
                    run = self._merged_with_reports(MERGE)
                else:
                    self.checks[MERGE] = {RUST: "pending", IMAGE: "pending"}
                    run = self._merged()
                    self.checks[MERGE] = 404
                    self._report()
                    run = self._advance(run)
                self.assertEqual((run.current_task_id, self._started()), (self.first.id, 0))
                self.assertIn("HTTP 404", run.context["build_gate"]["reason"])
                transaction.set_rollback(True)

    def test_former_forgejo_builds_do_not_block_the_confirmation(self, *_):
        """Actions ist noch eingeschaltet, die App baut aber inzwischen woanders: Die Bestätigung muss möglich sein."""
        BuildRun.objects.create(
            application=self.app, commit_sha=OLD, branch="main", status="SUCCESS",
            run_url=f"{FORGEJO}/team/ai-taskmanager/actions/runs/7",
        )
        self.checks[MERGE] = 403
        run = self._merged_with_reports(MERGE)
        self._wait_expired(run)
        run = self._advance(run)
        self.assertEqual((run.state, run.halt_code, self._started()), ("HALTED", "BUILD_MISSING", 0))
        self.assertIn("accept_no_ci", run.halt_actions)
        release_automation.apply_action(run, "accept_no_ci", actor="po-test")
        run = self._advance(run)
        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)

    def test_green_restart_with_another_trigger_replaces_the_red_check(self, *_):
        """Ein Neustart von Hand meldet denselben Job mit „(workflow_dispatch)“ statt „(push)“."""
        for before in ("failure", "pending"):
            with self.subTest(before=before), transaction.atomic():
                self.checks[MERGE] = {RUST: before, IMAGE: "success"}
                run = self._merged()
                self._report()
                run = self._advance(run)
                self.checks[MERGE] = {RUST.replace("(push)", "(workflow_dispatch)"): "success", IMAGE: "success"}
                if run.state == "HALTED":
                    release_automation.apply_action(run, "resume", actor="po-test")
                run = self._advance(run)
                self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)
                transaction.set_rollback(True)

    def test_later_green_commit_with_the_merge_ends_the_halt(self, *_):
        self.checks[MERGE] = {RUST: "failure", IMAGE: "success"}
        run = self._merged()
        self._report()
        run = self._advance(run)
        self.assertEqual(run.halt_code, "BUILD_FAILED")
        self.checks[LATER] = {RUST: "success", IMAGE: "success"}
        self._report(LATER)
        run = self._advance(run)
        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1))
        self.assertEqual(run.context["merges"][str(self.first.id)]["build_commit"], LATER)

    def test_later_commit_with_a_red_check_keeps_the_halt(self, *_):
        self.checks = {MERGE: {IMAGE: "success"}, LATER: {RUST: "failure", IMAGE: "success"}}
        self._build_row()
        run = self._merged_with_reports(LATER)
        self.assertEqual((run.halt_code, self._started()), ("BUILD_FAILED", 0))
        self.assertIn(LATER[:12], run.halt_reason)

    def _merged_with_reports(self, commit, started=None, **extra):
        run = started or release_automation.start_run(self.release, actor="po-test")
        release_automation.advance(run.id)
        Task.objects.filter(id=self.first.id).update(status="REVIEW", forgejo_pr_number=12, forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=self.first).update(state="DONE")
        self._report(commit, **extra)
        return self._advance(run)

    def test_without_the_other_workflow_the_report_is_enough(self, *_):
        self.checks[MERGE] = {
            IMAGE: "success", REPORT: "failure", STAGE: "pending", "Kern-Worker / Rust-Prüfungen (pull_request)": "failure",
        }
        run = self._merged_with_reports(MERGE)
        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)

    def test_app_without_forgejo_ci_continues_with_the_report(self, *_):
        run = self._merged_with_reports(MERGE)
        self.assertEqual((run.current_task_id, self._started()), (self.second.id, 1), run.halt_reason)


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
