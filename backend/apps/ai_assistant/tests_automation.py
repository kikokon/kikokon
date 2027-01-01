"""Phase 6.1: Automatiklauf für einen Task – Pipeline bis zum Pull-Request, Halt vor „PR mergen“."""
import json
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant import automation
from apps.ai_assistant.router import _finish_worker_run
from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun
from apps.ai_assistant.run_outcome import extract_test_evidence
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink
from apps.tasks.overlap import overlap_state, store_analysis_result

FORGEJO = "http://forgejo.test"
HEAD_SHA = "a" * 40
NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}


def _worktree(behind=0, has_changes=True):
    return {
        "supported": True, "exists": True, "has_changes": has_changes, "branch": "ai/tw-1", "base_branch": "main",
        "worktree_path": "/home/runner/tw/.threadweaver-worktrees/tw-1", "changed_files": ["a.py"], "behind": behind,
    }


def _surface(*files):
    return {"success": True, "output": "```json\n" + json.dumps({"files": list(files), "symbols": []}) + "\n```"}


def _pr(**extra):
    return {
        "number": 12, "url": f"{FORGEJO}/pulls/12", "state": "open", "merged": False, "mergeable": True,
        "head_sha": HEAD_SHA, "head_ref": "ai/tw-1", "base_ref": "main", **extra,
    }


PUBLISHED = {
    "success": True, "pushed": True, "branch": "ai/tw-1", "base_branch": "main", "pr_number": 12,
    "pr_url": f"{FORGEJO}/pulls/12", "message": "Pull-Request #12 angelegt.",
}
PR_APPROVAL = {
    "repo": f"{FORGEJO}/api/v1/repos/team/tw", "number": 12, "head_sha": HEAD_SHA, "base": "main",
}


@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class AutomationRunTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(
            name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git",
            architectural_rules="Migrationen nur abwärtskompatibel.",
        )
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(
            title="Filter reparieren", description="Der Filter verliert den Status.", project=self.project,
            status="TODO", release=self.release,
        )
        self.headers = {"X-KIKokon-User": "morgan"}

    # -- Helfer ------------------------------------------------------------------------------

    def _start(self, task=None, **body):
        return self.client.post(
            f"/api/v1/automation/tasks/{(task or self.task).id}/start",
            data=json.dumps(body), content_type="application/json", headers=self.headers,
        )

    def _act(self, run_id, action, *, role=None):
        headers = {**self.headers, "X-KIKokon-Role": role} if role else self.headers
        return self.client.post(
            f"/api/v1/automation/runs/{run_id}/action",
            data=json.dumps({"action": action}), content_type="application/json", headers=headers,
        )

    def _run(self):
        return AutomationRun.objects.get(task=self.task)

    def _advance(self):
        run = self._run()
        outcome = automation.advance(run.id)
        run.refresh_from_db()
        return outcome, run

    def _to_implementation(self):
        """Start bis zum laufenden Umsetzungslauf (Analyse ohne Überschneidung)."""
        self.assertEqual(self._start().status_code, 200)
        outcome, run = self._advance()
        self.assertEqual((outcome, run.step), (automation.WAIT, "OVERLAP"))
        self._analysis_done(_surface("frontend/src/App.tsx"))
        outcome, run = self._advance()
        self.assertEqual((outcome, run.step), (automation.WAIT, "EVALUATE"), run.halt_reason)
        return run

    def _analysis_done(self, result):
        """Wie der Worker: erst den Analyse-Lauf abschließen, dann das Ergebnis am Task speichern."""
        AgentExecutionRun.objects.filter(task=self.task, status="PENDING").update(status="SUCCESS", phase="")
        store_analysis_result(self.task, result)

    def _finish_execution(self, run, status="SUCCESS", evidence="Ran 12 tests in 3.4s OK", **fields):
        values = {"status": status, "phase": "", "test_evidence": evidence, "worktree_has_changes": True, **fields}
        AgentExecutionRun.objects.filter(id=run.execution_run_id).update(**values)

    # -- Start und Voraussetzungen -----------------------------------------------------------

    def test_start_creates_one_open_run_and_a_second_start_is_refused(self, _wt, _cli, bg):
        res = self._start()
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual((data["state"], data["step"]), ("ACTIVE", "RELEASE_CHECK"))
        self.assertEqual(data["triggered_by"], "morgan")
        self.assertEqual(bg.call_count, 1)  # der Treiber läuft im Hintergrund, nicht im Request
        self.assertEqual(self._start().status_code, 409)
        self.assertEqual(AutomationRun.objects.count(), 1)

    def test_missing_release_halts_with_reason_and_resumes_after_assignment(self, _wt, _cli, _bg):
        Task.objects.filter(id=self.task.id).update(release=None)
        self._start()
        outcome, run = self._advance()
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "RELEASE_REQUIRED"))
        self.assertIn("Release", run.halt_reason)
        self.assertEqual(run.halt_actions, ["resume", "cancel"])
        self.assertFalse(AgentExecutionRun.objects.exists())
        Task.objects.filter(id=self.task.id).update(release=self.release)
        self.assertEqual(self._act(run.id, "resume").status_code, 200)
        outcome, run = self._advance()
        self.assertEqual((run.state, run.step), ("ACTIVE", "OVERLAP"))

    def test_start_is_refused_for_paused_reserved_and_finished_tasks(self, _wt, _cli, _bg):
        Task.objects.filter(id=self.task.id).update(is_paused=True)
        self.assertEqual(self._start().status_code, 409)
        Task.objects.filter(id=self.task.id).update(is_paused=False, is_for_developer=True)
        self.assertEqual(self._start().status_code, 409)
        Task.objects.filter(id=self.task.id).update(is_for_developer=False, status="REVIEW")
        res = self._start()
        self.assertEqual(res.status_code, 409)
        self.assertIn("To Do", res.json()["detail"])
        state = self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()
        self.assertFalse(state["can_start"])
        self.assertIsNone(state["run"])

    def test_pause_during_the_run_halts_it(self, _wt, _cli, _bg):
        self._start()
        Task.objects.filter(id=self.task.id).update(is_paused=True)
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "PAUSED"))

    def test_unknown_profile_is_refused_at_start(self, _wt, _cli, _bg):
        res = self._start(profile_id="worker-gibt-es-nicht")
        self.assertEqual(res.status_code, 409)
        self.assertFalse(AutomationRun.objects.exists())

    # -- Überschneidung ----------------------------------------------------------------------

    def test_open_blocker_halts_before_any_ai_run(self, _wt, _cli, _bg):
        blocker = Task.objects.create(title="Vorarbeit", project=self.project, status="IN_PROGRESS")
        TaskLink.objects.create(source_task=blocker, target_task=self.task, link_type="BLOCKS")
        self._start()
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "BLOCKED"))
        self.assertIn(blocker.task_key, run.halt_reason)
        self.assertFalse(AgentExecutionRun.objects.exists())

    def test_undecided_overlap_halts_and_the_task_stays(self, _wt, _cli, _bg):
        Task.objects.create(
            title="Anderer", project=self.project, status="IN_PROGRESS",
            touch_surface={"status": "DONE", "files": ["backend/apps/tasks/router.py"], "symbols": []},
        )
        self._start()
        self._advance()
        self._analysis_done(_surface("backend/apps/tasks/router.py"))
        _, run = self._advance()
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "OVERLAP", "OVERLAP_DECISION"))
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "TODO")

    def test_overlap_with_merged_review_task_does_not_halt(self, _wt, _cli, _bg):
        shared_file = "backend/apps/tasks/router.py"
        Task.objects.create(
            title="Bereits gemergt", project=self.project, status="REVIEW", forgejo_pr_merged=True,
            touch_surface={"status": "DONE", "files": [shared_file], "symbols": []},
        )
        self.assertEqual(self._start().status_code, 200)
        self._advance()
        self._analysis_done(_surface(shared_file))

        outcome, run = self._advance()

        self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "EVALUATE"), run.halt_reason)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "IN_PROGRESS")

    def test_failed_analysis_halts_instead_of_starting_it_again(self, _wt, _cli, _bg):
        self._start()
        self._advance()
        self._analysis_done({"success": False, "error": "Timeout"})
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "ANALYSIS_FAILED"))
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 1)

    def test_only_profile_also_binds_the_overlap_analysis(self, _wt, _cli, _bg):
        self._start(profile_id="worker-codex", only_profile=True)
        self._advance()
        self.task.refresh_from_db()
        self.assertEqual(self.task.touch_surface["profile_id"], "worker-codex")
        self.assertTrue(self.task.touch_surface["fixed_profile"])

    def test_selected_profile_without_only_profile_is_preferred_for_overlap_analysis(self, _wt, _cli, _bg):
        cfg = SystemSettings.get_solo()
        cfg.ai_worker_routes = {**(cfg.ai_worker_routes or {}), "ANALYSIS": "worker-codex"}
        cfg.save(update_fields=["ai_worker_routes"])
        self._start(profile_id="worker-agy", only_profile=False)
        self._advance()
        self.task.refresh_from_db()
        self.assertEqual(self.task.touch_surface["profile_id"], "worker-agy")
        self.assertFalse(self.task.touch_surface["fixed_profile"])

    def test_stale_quota_pause_does_not_trap_new_run_or_resume(self, _wt, _cli, _bg):
        # Ein früherer Lauf mit Codex hinterließ quota_pause=True in touch_surface (TW-382).
        self.task.touch_surface = {
            "status": "FAILED",
            "profile_id": "worker-codex",
            "fixed_profile": True,
            "quota_pause": True,
            "error": "Kontingent von Codex CLI erschöpft – Kontingentpause.",
            "files": [],
            "symbols": [],
        }
        self.task.save(update_fields=["touch_surface"])

        self.assertEqual(self._start(profile_id="worker-agy", only_profile=True).status_code, 200)
        outcome, run = self._advance()
        self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "OVERLAP"), run.halt_reason)
        self.task.refresh_from_db()
        self.assertEqual(self.task.touch_surface["status"], "RUNNING")
        self.assertEqual(self.task.touch_surface["profile_id"], "worker-agy")
        self.assertFalse(self.task.touch_surface.get("quota_pause"))

        # Trifft der aktuelle Lauf selbst ins Kontingentlimit, hält er mit QUOTA; „resume“ startet danach frisch.
        AgentExecutionRun.objects.filter(task=self.task, status="PENDING").update(status="FAILED", phase="")
        store_analysis_result(self.task, {"success": False, "error": "429 RESOURCE_EXHAUSTED quota limit"})
        outcome, run = self._advance()
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "QUOTA"))
        self.assertNotIn("analysis_run_id", run.context)

        self.assertEqual(self._act(run.id, "resume").status_code, 200)
        outcome, run = self._advance()
        self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "OVERLAP"), run.halt_reason)
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 2)

    def test_overlap_halt_names_both_unresolved_tasks_when_details_are_missing(self, _wt, _cli, _bg):
        first, second = [
            Task.objects.create(
                title=title, project=self.project, status="IN_PROGRESS",
                touch_surface={"status": "DONE", "files": ["backend/apps/tasks/router.py"]},
            )
            for title in ("Erste Überschneidung", "Zweite Überschneidung")
        ]
        self._start()
        self._advance()
        self._analysis_done(_surface("backend/apps/tasks/router.py"))
        state = overlap_state(Task.objects.get(pk=self.task.pk))
        self.assertCountEqual(state["unresolved_task_ids"], [str(first.id), str(second.id)])
        visible = next(overlap for overlap in state["overlaps"] if overlap["task_id"] == str(first.id))
        hidden = next(overlap for overlap in state["overlaps"] if overlap["task_id"] == str(second.id))
        for overlaps in ([visible], [visible, {**hidden, "task_key": ""}]):
            with self.subTest(overlaps=overlaps):
                with patch("apps.tasks.overlap.overlap_state", return_value={**state, "overlaps": overlaps}):
                    _, run = self._advance()
                self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "OVERLAP", "OVERLAP_DECISION"))
                for other in (first, second):
                    self.assertIn(other.task_key, run.halt_reason)
                self.assertEqual(self._act(run.id, "resume").status_code, 200)

    def test_combining_an_overlap_never_restarts_the_discarded_task(self, _wt, _cli, _bg):
        other = Task.objects.create(
            title="Ziel", project=self.project, status="IN_PROGRESS",
            touch_surface={"status": "DONE", "files": ["backend/apps/tasks/router.py"]},
        )
        self._start()
        self._advance()
        self._analysis_done(_surface("backend/apps/tasks/router.py"))
        _, run = self._advance()
        self.assertEqual(run.halt_code, "OVERLAP_DECISION")

        response = self.client.post(
            f"/api/v1/tasks/{self.task.id}/overlap/decision",
            data=json.dumps({"action": "COMBINE", "task_ids": [str(other.id)]}),
            content_type="application/json",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200, response.content)
        run.refresh_from_db()
        self.assertEqual(run.state, "DONE")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "WONT_DO")
        self.assertFalse(AgentExecutionRun.objects.filter(task=self.task, status="PENDING").exists())

    # -- Umsetzung und Bewertung -------------------------------------------------------------

    def test_implementation_runs_async_on_the_route_profile_with_the_full_prompt(self, _wt, cli_bg, _bg):
        Comment.objects.create(task=self.task, author_name="morgan", content="Bitte auch die Mobilansicht prüfen.")
        run = self._to_implementation()
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "IN_PROGRESS")
        execution = AgentExecutionRun.objects.get(id=run.execution_run_id)
        self.assertEqual((execution.status, execution.phase), ("PENDING", "WARTET"))
        args = cli_bg.call_args[0]
        self.assertEqual(args[3], SystemSettings.get_solo().ai_worker_routes["IMPLEMENTATION"])
        prompt = args[4]
        for expected in ("Filter reparieren", "Migrationen nur abwärtskompatibel", "Ran 12 tests"):
            self.assertIn(expected, prompt)
        # TW-513: Automatikläufe haben keinen Start-Dialog und laufen ohne Kommentare
        self.assertNotIn("Mobilansicht", prompt)
        self.assertFalse(execution.include_comments)
        self.assertEqual(args[5], 20 * 60)  # Zeitlimit aus den Einstellungen
        self.assertTrue(any("Automatiklauf" in c.content for c in Comment.objects.filter(task=self.task)))

    def test_failed_run_halts_and_retry_starts_a_new_one(self, _wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run, status="FAILED", summary="CLI nicht angemeldet")
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "RUN_FAILED"))
        self.assertIn("CLI nicht angemeldet", run.halt_reason)
        first = run.execution_run_id
        self.assertEqual(self._act(run.id, "retry_run").status_code, 200)
        _, run = self._advance()
        self.assertEqual((run.state, run.step), ("ACTIVE", "EVALUATE"))
        self.assertNotEqual(run.execution_run_id, first)

    def test_worker_outage_with_changes_halts_without_completion(self, wt, cli_bg, _bg):
        run = self._to_implementation()
        started = cli_bg.call_count
        wt.return_value = _worktree()
        with patch.object(WorkerService, "get_job", side_effect=ValueError), \
                patch.object(WorkerService, "send_magic_packet"), \
                patch("apps.ai_assistant.worker_service.time") as clock:
            clock.monotonic.side_effect = [1, 1, 301]
            data = WorkerService().wait_for_job("job-test", 3600)
        _finish_worker_run(run.execution_run_id, WorkerService.job_result(data, "claude"), {
            "task_id": str(self.task.pk), "cli": "claude", "write_run": True, "timeout_sec": 3600,
        })
        execution = AgentExecutionRun.objects.get(pk=run.execution_run_id)
        self.assertTrue(execution.worktree_has_changes)
        self.assertEqual(execution.cli_outcome, "UNTERBROCHEN")
        outcome, halted = self._advance()
        self.assertEqual((outcome, halted.state), (automation.STOP, "HALTED"))
        self.assertIn("nicht erreichbar", halted.halt_reason)
        self.assertIn("noch laufen", halted.halt_reason)
        self.assertNotIn("Zeitlimit", execution.summary)
        self.assertEqual(cli_bg.call_count, started)

    def test_timeout_starts_one_completion_and_second_timeout_halts(self, _wt, cli_bg, _bg):
        run = self._to_implementation()
        instruction = "Prüfe die fehlgeschlagenen Filtertests."
        run.context["extra_instruction"] = instruction
        run.save(update_fields=["context"])
        timeout = {"status": "WARNING", "cli_outcome": "ZEITLIMIT", "evidence": ""}
        self._finish_execution(run, **timeout)
        stale = automation._load(run.id)
        initial = cli_bg.call_args.args
        started = cli_bg.call_count
        with patch("apps.ai_assistant.router.publish_task_worktree") as publish:
            outcome, completion = self._advance()
            self.assertEqual((outcome, completion.state, completion.step), (automation.WAIT, "ACTIVE", "EVALUATE"))
            self.assertNotEqual(run.execution_run_id, completion.execution_run_id)
            self.assertEqual(cli_bg.call_count, started + 1)
            followup = cli_bg.call_args.args
            self.assertEqual(followup[2:4], initial[2:4])  # gleicher Task und gleiches CLI-Profil
            self.assertEqual(followup[8:11], initial[8:11])  # Worktree und Repo
            self.assertTrue(cli_bg.call_args.kwargs["require_existing_worktree"])
            self.assertIn("Abschlusslauf nach Zeitüberschreitung", followup[4])
            self.assertIn(instruction, followup[4])
            self.assertNotIn("extra_instruction", completion.context)
            self.assertTrue(completion.context["timeout_completion_started"])
            self.assertEqual(automation.step(stale), automation.STOP)
            self._advance()  # Polling während des laufenden Abschlusslaufs
            self._finish_execution(completion, **timeout)
            outcome, halted = self._advance()
            publish.assert_not_called()
        self.assertEqual((outcome, halted.state, halted.halt_code), (automation.STOP, "HALTED", "RUN_WARNING"))
        self.assertEqual(halted.halt_actions, ["retry_run", "accept_result", "cancel"])
        self.assertEqual(cli_bg.call_count, started + 1)

    def test_completion_without_test_evidence_halts_before_publishing(self, _wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run, status="WARNING", cli_outcome="ZEITLIMIT", evidence="Tests 12 passed")
        _, completion = self._advance()
        self.assertNotEqual(run.execution_run_id, completion.execution_run_id)
        self._finish_execution(completion, evidence="")
        with patch("apps.ai_assistant.router.publish_task_worktree") as publish:
            _, halted = self._advance()
            publish.assert_not_called()
        self.assertEqual((halted.state, halted.halt_code), ("HALTED", "NO_TEST_EVIDENCE"))

    @override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
    def test_successful_completion_follows_the_usual_ci_and_merge_gate(self, wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run, status="WARNING", cli_outcome="ZEITLIMIT")
        _, completion = self._advance()
        self.assertNotEqual(run.execution_run_id, completion.execution_run_id)
        self._finish_execution(completion)
        wt.return_value = _worktree()
        Task.objects.filter(id=self.task.id).update(forgejo_pr_number=12, forgejo_pr_approval=PR_APPROVAL)
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=PUBLISHED) as publish, patch(
            "apps.tasks.services_forgejo.get_pr", return_value=_pr()
        ), patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": "success"}), patch(
            "apps.tasks.services_forgejo.merge_pr"
        ) as merge:
            _, halted = self._advance()
            publish.assert_called_once()
            merge.assert_not_called()
        self.assertEqual((halted.state, halted.step, halted.halt_code), ("HALTED", "MERGE", "MERGE_READY"))

    def test_non_timeout_warning_and_timeout_without_changes_halt(self, _wt, cli_bg, _bg):
        run = self._to_implementation()
        for outcome, changes in (("UNTERBROCHEN", True), ("ZEITLIMIT", False), ("ZEITLIMIT", None)):
            with self.subTest(outcome=outcome, changes=changes):
                started = cli_bg.call_count
                self._finish_execution(run, status="WARNING", cli_outcome=outcome, worktree_has_changes=changes)
                _, run = self._advance()
                self.assertEqual((run.state, run.halt_code), ("HALTED", "RUN_WARNING"))
                self.assertEqual(cli_bg.call_count, started)
                self.assertEqual(self._act(run.id, "retry_run").status_code, 200)
                _, run = self._advance()

    def test_timeout_completion_can_be_disabled(self, _wt, cli_bg, _bg):
        cfg = SystemSettings.get_solo()
        cfg.automation_timeout_completion_enabled = False
        cfg.save(update_fields=["automation_timeout_completion_enabled"])
        run = self._to_implementation()
        self._finish_execution(run, status="WARNING", cli_outcome="ZEITLIMIT")
        started = cli_bg.call_count
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "RUN_WARNING"))
        self.assertEqual(cli_bg.call_count, started)

    def test_warning_without_changes_halts_before_publishing(self, _wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run, status="WARNING", worktree_has_changes=False, summary="Keine Änderung im Worktree.")
        with patch("apps.ai_assistant.router.publish_task_worktree") as publish:
            _, run = self._advance()
            publish.assert_not_called()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "RUN_WARNING"))
        self.assertEqual(run.halt_actions, ["retry_run", "cancel"])  # nichts zu übernehmen

    def test_quota_pause_without_reset_stays_halted_until_manual_retry(self, _wt, _cli, bg):
        run = self._to_implementation()
        self._finish_execution(run, status="WARNING", cli_outcome="KONTINGENT", summary="Kontingentpause.")
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "QUOTA"))
        self.assertNotIn("accept_result", run.halt_actions)
        bg.reset_mock()
        self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
        bg.assert_not_called()
        self.assertEqual(self._act(run.id, "retry_run").status_code, 200)

    @override_settings(TIME_ZONE="Europe/Vienna")
    def test_watchdog_retries_original_claude_limit_at_reset(self, wt, cli, bg):
        from apps.ai_assistant.router import _finish_worker_run

        run = self._to_implementation()
        execution_id = run.execution_run_id
        profile = run.context["implementation_profile"]
        exhausted_at = datetime(2026, 12, 12, 10, 7, tzinfo=dt_timezone.utc)
        reset_at = datetime(2026, 12, 12, 13, tzinfo=dt_timezone.utc)
        wt.return_value = _worktree()
        with patch("apps.ai_assistant.router.timezone.now", return_value=exhausted_at):
            _finish_worker_run(execution_id, {
                "success": False, "cli_outcome": "FEHLER", "exit_code": 1,
                "output": "You've hit your 5-hour limit · resets 2pm",
            }, {"task_id": self.task.id, "cli": profile, "write_run": True})
            _, run = self._advance()

        self.assertEqual((run.state, run.halt_code), ("HALTED", "QUOTA"))
        self.assertEqual(run.execution_run.cli_outcome, "KONTINGENT")
        self.assertEqual(run.halt_actions, ["retry_run", "cancel"])
        self.assertIn("2pm", run.halt_reason)
        bg.reset_mock()
        with patch("apps.ai_assistant.automation.timezone.now", return_value=reset_at - timedelta(seconds=1)):
            self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
        bg.assert_not_called()
        with patch("apps.ai_assistant.automation.timezone.now", return_value=reset_at):
            Project.objects.filter(pk=self.project.pk).update(is_paused=True)
            self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
            Project.objects.filter(pk=self.project.pk).update(is_paused=False)
            self.assertEqual(automation.resume_orphaned_automation_runs(), 1)
            self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
        bg.assert_called_once()
        with patch("apps.ai_assistant.router.publish_task_worktree") as publish:
            _, run = self._advance()
            publish.assert_not_called()
        self.assertEqual((run.state, run.step), ("ACTIVE", "EVALUATE"))
        self.assertNotEqual(run.execution_run_id, execution_id)
        self.assertEqual(cli.call_args.args[3], profile)
        self.assertTrue(cli.call_args.args[8])  # derselbe isolierte Task-Worktree
        self._finish_execution(run, evidence="")
        _, run = self._advance()
        self.assertEqual(run.halt_code, "NO_TEST_EVIDENCE")

    def test_missing_test_evidence_halts_and_can_be_accepted_once(self, wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run, evidence="")
        wt.return_value = _worktree()
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=PUBLISHED) as publish:
            _, run = self._advance()
            self.assertEqual((run.state, run.halt_code), ("HALTED", "NO_TEST_EVIDENCE"))
            publish.assert_not_called()
            self.assertEqual(self._act(run.id, "continue_without_tests").status_code, 200)
            self.assertEqual(self._act(run.id, "continue_without_tests").status_code, 409)  # nur eine Antwort zählt
            with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
                "apps.tasks.services_forgejo.get_ci_state", return_value={"state": "pending", "description": ""}
            ):
                outcome, run = self._advance()
            publish.assert_called_once()
        self.assertEqual((outcome, run.step), (automation.WAIT, "CI_WAIT"))

    def test_missing_test_evidence_is_no_halt_when_switched_off(self, wt, _cli, _bg):
        cfg = SystemSettings.get_solo()
        cfg.automation_require_test_evidence = False
        cfg.save()
        run = self._to_implementation()
        self._finish_execution(run, evidence="")
        wt.return_value = _worktree()
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=PUBLISHED), patch(
            "apps.tasks.services_forgejo.get_pr", return_value=_pr()
        ), patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": "pending", "description": ""}):
            _, run = self._advance()
        self.assertEqual(run.step, "CI_WAIT")

    def test_reported_failed_tests_halt(self, _wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run, evidence="Ran 12 tests in 3.4s FAILED (failures=2)")
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TESTS_FAILED"))

    def test_pytest_errors_halt_even_when_tests_passed(self, _wt, _cli, _bg):
        run = self._to_implementation()
        evidence = extract_test_evidence("- pytest: `14 passed, 1 error in 0.23s`")
        self._finish_execution(run, evidence=evidence)
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TESTS_FAILED"))

    def test_implementation_prompt_requests_tw_tests_marker(self, _wt, cli_bg, _bg):
        self._to_implementation()
        prompt = cli_bg.call_args[0][4]
        self.assertIn("TW_TESTS:", prompt)
        self.assertIn("requirements.txt-Diffs zur Task-Basis", prompt)
        self.assertIn("env-limited=12", prompt)
        self.assertIn("zählen nur zu skipped", prompt)
        self.assertIn("Bei gemischten Ergebnissen echte Fehler immer ausweisen", prompt)

    def test_implementation_prompt_names_the_test_tools_of_the_project(self, _wt, cli_bg, _bg):
        self.project.verify_commands = "manage.py test\nnpm run verify"
        self.project.save(update_fields=["verify_commands"])
        self._to_implementation()
        prompt = cli_bg.call_args[0][4]
        self.assertIn("Prüfbefehle des Projekts:\n`manage.py test`\n`npm run verify`", prompt)
        self.assertIn("Teste mit dem Werkzeug, das dieses Repository benutzt", prompt)
        self.assertIn("gehört nicht in TW_TESTS", prompt)

    def test_parallel_suite_instructions_only_for_kikokon(self, _wt, _cli, _bg):
        from apps.ai_assistant.router import enrich_task_prompt

        command = "python manage.py test --parallel auto"
        self.assertNotIn(command, automation.build_implementation_prompt(self.task))
        self.assertNotIn(command, enrich_task_prompt(self.task, "Auftrag", "none", in_worktree=True))
        self.project.is_self = True
        self.project.verify_commands = "python manage.py test"
        prompt = automation.build_implementation_prompt(self.task)
        self.assertIn(command, prompt)
        self.assertIn("MaybeEncodingError", prompt)
        self.assertIn("ohne --parallel", prompt)
        self.assertIn("Prüfbefehle des Projekts:\n`python manage.py test`", prompt)
        # Auch manuelle Worktree-Läufe über enrich_task_prompt erhalten die Vorgabe genau einmal.
        manual = enrich_task_prompt(self.task, "Auftrag", "none", in_worktree=True)
        self.assertIn(command, manual)
        self.assertEqual(enrich_task_prompt(self.task, prompt, "none", in_worktree=True).count(command), 1)
        self.assertNotIn(command, enrich_task_prompt(self.task, "Auftrag", "none", in_worktree=False))

    def test_reported_error_of_a_missing_tool_still_halts(self, _wt, _cli, _bg):
        run = self._to_implementation()
        evidence = extract_test_evidence(
            "TW_TESTS: 3582 passed, 29 skipped, 0 failed, 1 error (Pytest-Aufruf), env-limited=0")
        self._finish_execution(run, evidence=evidence)
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TESTS_FAILED"))

    def test_failed_tests_in_new_forms_halt_with_tests_failed(self, _wt, _cli, _bg):
        cases = (
            "alle Tests fehlgeschlagen (2)",
            "2 Tests fehlgeschlagen",
            "| Backend | 1240 passed, 3 failed | ❌ |",
            "Tests OK: 1241/1243",
            "TW_TESTS: 2 failed",
            "TW_TESTS: 1241/1243",
            "TW_TESTS: 120 passed, 9 skipped, 1 failed, 0 errors, env-limited=12 (neues-paket)",
            "TW_TESTS: 120 passed, 9 skipped, 0 failed, 1 error, env-limited=12 (neues-paket)",
        )
        for output in cases:
            with self.subTest(output=output):
                AutomationRun.objects.all().delete()
                AgentExecutionRun.objects.all().delete()
                Task.objects.filter(id=self.task.id).update(status="TODO", touch_surface={})
                run = self._to_implementation()
                evidence = extract_test_evidence(output)
                self.assertTrue(evidence)
                self._finish_execution(run, evidence=evidence)
                _, run = self._advance()
                self.assertEqual((run.state, run.halt_code), ("HALTED", "TESTS_FAILED"))

    def test_new_passing_evidence_forms_do_not_halt(self, wt, _cli, _bg):
        cases = (
            "alle Tests grün (1243)",
            "1243 Tests erfolgreich",
            "| Backend | 1243 passed | ✅ |",
            "Tests OK: 1243/1243",
            "TW_TESTS: 1243 passed",
            "TW_TESTS: 120 passed, 9 skipped, 0 failed, 0 errors, env-limited=12 (neues-paket)",
            "TW_TESTS: 0 passed, 0 failed, 0 errors, env-limited=unknown (Systemcheck: neues-paket)",
            "TW_TESTS: Ran 129 tests in 4.2s OK (skipped=9)",
        )
        wt.return_value = _worktree()
        for output in cases:
            with self.subTest(output=output):
                AutomationRun.objects.all().delete()
                AgentExecutionRun.objects.all().delete()
                Task.objects.filter(id=self.task.id).update(status="TODO", touch_surface={})
                run = self._to_implementation()
                evidence = extract_test_evidence(output)
                self.assertTrue(evidence)
                self._finish_execution(run, evidence=evidence)
                with patch("apps.ai_assistant.router.publish_task_worktree", return_value=PUBLISHED), patch(
                    "apps.tasks.services_forgejo.get_pr", return_value=_pr()
                ), patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": "pending", "description": ""}):
                    _, run = self._advance()
                self.assertEqual(run.step, "CI_WAIT")

    def test_stop_outcome_moves_the_task_and_halts(self, _wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run)
        Task.objects.filter(id=self.task.id).update(status="REFINEMENT")
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "STATUS_CHANGED"))

    def test_check_task_ends_without_worktree_and_pull_request(self, _wt, cli_bg, _bg):
        Task.objects.filter(id=self.task.id).update(task_kind="PRUEFUNG")
        self._start()
        _, run = self._advance()
        self.assertEqual(run.step, "EVALUATE", run.halt_reason)
        self.assertFalse(cli_bg.call_args[0][8])  # kein isolierter Worktree
        self._finish_execution(run, evidence="", worktree_has_changes=None)
        with patch("apps.ai_assistant.router.publish_task_worktree") as publish:
            _, run = self._advance()
            publish.assert_not_called()
        self.assertEqual(run.state, "DONE")

    # -- Abgleich, Freigeben, CI -------------------------------------------------------------

    def test_branch_behind_base_is_synced_locally_before_publishing(self, wt, cli_bg, _bg):
        run = self._to_implementation()
        self._finish_execution(run)
        wt.return_value = _worktree(behind=3)
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=PUBLISHED) as publish:
            outcome, run = self._advance()
            self.assertEqual((outcome, run.step), (automation.WAIT, "SYNC"))
            publish.assert_not_called()
            sync = AgentExecutionRun.objects.get(id=run.context["sync_run_id"])
            self.assertIn("abgleichen", sync.title)
            self.assertIn("Nicht pushen", cli_bg.call_args[0][4])
            AgentExecutionRun.objects.filter(id=sync.id).update(status="SUCCESS", phase="")
            with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
                "apps.tasks.services_forgejo.get_ci_state", return_value={"state": "pending", "description": ""}
            ):
                _, run = self._advance()
            publish.assert_called_once()  # ein Abgleich, dann Freigeben – auch wenn der Zweig weiter „hinten“ meldet
        self.assertEqual(run.step, "CI_WAIT")

    def test_failed_sync_halts_as_conflict_before_publishing(self, wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run)
        wt.return_value = _worktree(behind=1)
        with patch("apps.ai_assistant.router.publish_task_worktree") as publish:
            _, run = self._advance()
            AgentExecutionRun.objects.filter(id=run.context["sync_run_id"]).update(
                status="FAILED", phase="", summary="Konflikt in models.py nicht lösbar"
            )
            _, run = self._advance()
            publish.assert_not_called()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "CONFLICT"))
        self.assertIn("models.py", run.halt_reason)

    @override_settings(TIME_ZONE="Europe/Vienna")
    def test_sync_quota_pause_halts_with_quota_and_retry_sync_action(self, wt, cli_bg, _bg):
        from apps.ai_assistant.router import _finish_worker_run

        run = self._to_implementation()
        self._finish_execution(run)
        wt.return_value = _worktree(behind=2)
        exhausted_at = datetime(2026, 12, 12, 10, 7, tzinfo=dt_timezone.utc)
        with patch("apps.ai_assistant.router.publish_task_worktree") as publish:
            _, run = self._advance()
            sync_id = run.context["sync_run_id"]
            with patch("apps.ai_assistant.router.timezone.now", return_value=exhausted_at):
                _finish_worker_run(sync_id, {
                    "success": False, "cli_outcome": "FEHLER", "exit_code": 1,
                    "output": "You've hit your 5-hour limit · resets 2pm",
                }, {"task_id": self.task.id, "cli": run.context["implementation_profile"], "write_run": True})
            _, run = self._advance()
            publish.assert_not_called()

        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "SYNC", "QUOTA"))
        self.assertEqual(run.halt_actions, ["retry_sync", "cancel"])
        self.assertEqual(
            automation.serialize(run)["halt_actions"][0],
            {"id": "retry_sync", "label": "Abgleich erneut starten"},
        )
        self.assertIn("2pm", run.halt_reason)
        self.assertIn("automatisch fortgesetzt", run.halt_reason)
        self.assertNotIn("synced", run.context)
        calls_before_retry = cli_bg.call_count
        self.assertEqual(self._act(run.id, "retry_sync").status_code, 200)
        outcome, run = self._advance()
        self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "SYNC"))
        self.assertNotEqual(run.context["sync_run_id"], sync_id)
        self.assertEqual(cli_bg.call_count, calls_before_retry + 1)
        self.assertEqual(cli_bg.call_args.args[3], run.context["implementation_profile"])

    @override_settings(TIME_ZONE="Europe/Vienna")
    def test_watchdog_resumes_sync_quota_pause_at_reset(self, wt, _cli, bg):
        from apps.ai_assistant.router import _finish_worker_run

        run = self._to_implementation()
        self._finish_execution(run)
        wt.return_value = _worktree(behind=1)
        exhausted_at = datetime(2026, 12, 12, 10, 7, tzinfo=dt_timezone.utc)
        reset_at = datetime(2026, 12, 12, 13, tzinfo=dt_timezone.utc)
        _, run = self._advance()
        sync_id = run.context["sync_run_id"]
        with patch("apps.ai_assistant.router.timezone.now", return_value=exhausted_at):
            _finish_worker_run(sync_id, {
                "success": False, "cli_outcome": "FEHLER", "exit_code": 1,
                "output": "You've hit your 5-hour limit · resets 2pm",
            }, {"task_id": self.task.id, "cli": run.context["implementation_profile"], "write_run": True})
        _, run = self._advance()
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "SYNC", "QUOTA"))

        bg.reset_mock()
        with patch("apps.ai_assistant.automation.timezone.now", return_value=reset_at - timedelta(seconds=1)):
            self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
        bg.assert_not_called()
        with patch("apps.ai_assistant.automation.timezone.now", return_value=reset_at):
            self.assertEqual(automation.resume_orphaned_automation_runs(), 1)
            self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
        bg.assert_called_once()

        wt.return_value = _worktree(behind=0)
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=PUBLISHED) as publish:
            outcome, run = self._advance()
            publish.assert_not_called()
            self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "SYNC"))
            self.assertNotEqual(run.context["sync_run_id"], sync_id)
            AgentExecutionRun.objects.filter(id=run.context["sync_run_id"]).update(status="SUCCESS", phase="")
            with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
                "apps.tasks.services_forgejo.get_ci_state", return_value={"state": "pending", "description": ""}
            ):
                _, run = self._advance()
            publish.assert_called_once()
        self.assertEqual(run.step, "CI_WAIT")

    def test_no_changes_in_worktree_halts_before_publishing(self, wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run, worktree_has_changes=None)
        wt.return_value = _worktree(has_changes=False)
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "NO_CHANGES"))

    def test_failed_publish_halts_with_the_message(self, wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run)
        wt.return_value = _worktree()
        with patch(
            "apps.ai_assistant.router.publish_task_worktree",
            return_value={"success": False, "pushed": False, "message": "Push abgelehnt"},
        ):
            _, run = self._advance()
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "PUBLISH", "PUBLISH_FAILED"))
        self.assertIn("Push abgelehnt", run.halt_reason)

    def test_build_diagnostic_is_kept_in_the_publish_halt(self, wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run)
        wt.return_value = _worktree()
        token = f"{HEAD_SHA}:{'b' * 32}"
        with patch("apps.ai_assistant.router.publish_task_worktree", side_effect=[
            {"success": False, "build_check": token, "message": "Build läuft"},
            {"success": False, "message": "Build fehlgeschlagen\n:compileJava FAILED"},
        ]) as publish:
            outcome, run = self._advance()
            self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "PUBLISH"))
            self.assertEqual(run.context["build_check"], token)
            self.assertIn("Build läuft", run.history[-1]["note"])
            _, run = self._advance()
            self.assertEqual(publish.call_args.kwargs["build_check"], token)
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "PUBLISH", "PUBLISH_FAILED"))
        self.assertNotIn("build_check", run.context)
        self.assertIn(":compileJava FAILED", run.halt_reason)

    @override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
    @patch("apps.tasks.services_forgejo.requests")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree")
    def test_green_result_waits_for_explicit_merge_and_finishes(self, discard, publish, req, wt, _cli, _bg):
        run = self._to_implementation()
        self._finish_execution(run)
        branch = f"ai/tw-{self.task.task_number}"
        wt.return_value = {**_worktree(), "branch": branch}
        publish.return_value = {
            "success": True, "pushed": True, "branch": branch, "base_branch": "main", "head_sha": HEAD_SHA, "behind": 0,
        }
        pr_json = {
            "number": 12, "html_url": f"{FORGEJO}/pulls/12", "state": "open", "mergeable": True,
            "base": {"ref": "main"}, "head": {"ref": branch, "sha": HEAD_SHA},
        }

        def response(status, data):
            r = MagicMock()
            r.status_code, r.text = status, json.dumps(data)
            r.json.return_value = data
            return r

        ci = {"state": "pending", "statuses": [{"context": "ci", "status": "pending"}]}

        def get(url, **_kw):
            if url.endswith("/status"):
                return response(200, ci)
            return response(200, pr_json if url.endswith("/pulls/12") else [])

        req.get.side_effect = get
        req.post.return_value = response(201, pr_json)

        outcome, run = self._advance()
        self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "CI_WAIT"), run.halt_reason)
        self.task.refresh_from_db()
        self.assertEqual((self.task.status, self.task.forgejo_pr_number), ("APPROVED", 12))
        self.assertEqual((run.branch, run.base_branch), (branch, "main"))

        ci.update(state="success", statuses=[{"context": "ci", "status": "success"}])
        outcome, run = self._advance()
        self.assertEqual((outcome, run.state, run.step, run.halt_code), (automation.STOP, "HALTED", "MERGE", "MERGE_READY"))
        self.assertIn("PR #12", run.halt_reason)
        self.assertEqual(run.halt_actions, ["merge", "resume", "cancel"])
        self.assertEqual(req.post.call_count, 1)  # nur der Pull-Request, kein Merge-Aufruf

        data = self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()["run"]
        self.assertEqual(data["pr_number"], 12)
        self.assertEqual([s["status"] for s in data["steps"]][-2:], ["done", "halted"])

        pr_json["head"]["sha"] = "b" * 40
        res = self._act(run.id, "merge", role="PRODUCT_OWNER")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["halt_code"], "MERGE_BLOCKED")
        self.assertIn("aktuellen Pull-Request-Stand", res.json()["halt_reason"])
        self.assertEqual(req.post.call_count, 1)

        # Der PO hat den neuen Stand freigegeben.
        approval = {**self.task.forgejo_pr_approval, "head_sha": pr_json["head"]["sha"]}
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_approval=approval)
        req.post.return_value = response(204, {})
        res = self._act(run.id, "merge", role="PRODUCT_OWNER")
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual(req.post.call_count, 2)
        self.assertTrue(req.post.call_args.args[0].endswith("/pulls/12/merge"))
        self.assertEqual(req.post.call_args.kwargs["json"]["head_commit_id"], approval["head_sha"])
        self.assertEqual(data["state"], "DONE")
        self.assertEqual(data["halt_actions"], [])
        self.assertTrue(all(s["status"] == "done" for s in data["steps"]))
        self.task.refresh_from_db()
        self.assertTrue(self.task.forgejo_pr_merged)
        self.assertEqual(self.task.status, "REVIEW")
        discard.assert_called_once()
        self.assertEqual(self._act(run.id, "merge", role="PRODUCT_OWNER").status_code, 409)
        self.assertEqual(req.post.call_count, 2)

    @patch("apps.tasks.services_forgejo.get_pr_settled")
    @patch("apps.tasks.services_forgejo.merge_pr")
    def test_merge_action_reports_the_hard_release_block(self, merge, get_pr, _wt, _cli, _bg):
        ProjectRelease.objects.filter(pk=self.release.pk).update(status="DEPLOYED_TEST")
        Task.objects.filter(pk=self.task.pk).update(status="APPROVED", forgejo_pr_number=12)
        run = AutomationRun.objects.create(
            task=self.task, state="HALTED", step="MERGE", halt_code="MERGE_READY",
            halt_actions=["merge", "resume", "cancel"],
        )

        res = self._act(run.id, "merge", role="PRODUCT_OWNER")
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual((data["state"], data["step"], data["halt_code"]), ("HALTED", "MERGE", "MERGE_BLOCKED"))
        check = self.client.get(f"/api/v1/ai/worker/worktree/{self.task.id}/pr/merge-check").json()
        self.assertTrue(check["hard_block_reason"])
        self.assertIn(check["hard_block_reason"], data["halt_reason"])
        self.assertFalse(check["allow_override"])
        self.assertEqual([action["id"] for action in data["halt_actions"]], ["merge", "resume", "cancel"])
        run.refresh_from_db()
        self.assertEqual(run.halt_reason, data["halt_reason"])
        get_pr.assert_not_called()
        merge.assert_not_called()
        self.task.refresh_from_db()
        self.assertFalse(self.task.forgejo_pr_merged)

    def _to_ci_wait(self, wt):
        run = self._to_implementation()
        self._finish_execution(run)
        wt.return_value = _worktree()
        Task.objects.filter(id=self.task.id).update(forgejo_pr_number=12, forgejo_pr_approval=PR_APPROVAL)
        with patch("apps.ai_assistant.router.publish_task_worktree", return_value=PUBLISHED), patch(
            "apps.tasks.services_forgejo.get_pr", return_value=_pr()
        ), patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": "pending", "description": ""}):
            _, run = self._advance()
        self.assertEqual(run.step, "CI_WAIT")
        return run

    @override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
    def test_green_ci_reports_the_active_release_before_merge_and_rechecks_after_resume(self, wt, _cli, _bg):
        run = self._to_ci_wait(wt)
        ProjectRelease.objects.filter(pk=self.release.pk).update(order=2)
        active_release = ProjectRelease.objects.create(
            project=self.project, title="Pilot", version="0.9", order=1,
        )
        with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
            "apps.tasks.services_forgejo.get_ci_state", return_value={"state": "success", "description": ""}
        ), patch("apps.tasks.services_forgejo.merge_pr") as merge:
            outcome, run = self._advance()
            self.assertEqual((outcome, run.state, run.step, run.halt_code),
                             (automation.STOP, "HALTED", "MERGE", "MERGE_READY"))
            self.assertIn("CI-Prüfung ist grün", run.halt_reason)
            self.assertIn("Nur das aktive Release 0.9", run.halt_reason)
            self.assertIn("frühere Releases", run.halt_reason)
            self.assertIn("0.9 (Pilot)", run.halt_reason)
            self.assertIn("Reihenfolge", run.halt_reason)
            self.assertIn("Releaseplan", run.halt_reason)
            self.assertEqual(run.halt_actions, ["resume", "cancel"])

            check = self.client.get(f"/api/v1/ai/worker/worktree/{self.task.id}/pr/merge-check").json()
            self.assertIn(check["hard_block_reason"], run.halt_reason)
            data = self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()["run"]
            self.assertEqual(data["halt_reason"], run.halt_reason)
            self.assertEqual(self._act(run.id, "merge", role="PRODUCT_OWNER").status_code, 409)

            active_release.status = "DEPLOYED_PROD"
            active_release.save(update_fields=["status"])
            self.assertEqual(self._act(run.id, "resume").status_code, 200)
            _, run = self._advance()
            self.assertEqual(run.halt_actions, ["merge", "resume", "cancel"])
            self.assertIn("Jetzt entscheidet der PO", run.halt_reason)
            merge.assert_not_called()

    def test_failed_ci_halts_and_never_pushes_on_its_own(self, wt, cli_bg, _bg):
        self._to_ci_wait(wt)
        Task.objects.filter(id=self.task.id).update(status="APPROVED")
        started = cli_bg.call_count
        with patch("apps.ai_assistant.router.publish_task_worktree") as publish, patch(
            "apps.tasks.services_forgejo.get_pr", return_value=_pr()
        ), patch(
            "apps.tasks.services_forgejo.get_ci_state",
            return_value={"state": "failure", "description": "Fehlgeschlagen: backend-tests"},
        ):
            _, run = self._advance()
            publish.assert_not_called()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        self.assertIn("backend-tests", run.halt_reason)
        self.assertEqual(cli_bg.call_count, started)  # ein CI-Ergebnis startet keinen Lauf und keinen Push
        # Nachbesserung auf Wunsch: Task zurück nach „In Bearbeitung“, neuer Lauf mit dem Befund
        self.assertEqual(self._act(run.id, "retry_run").status_code, 200)
        _, run = self._advance()
        self.task.refresh_from_db()
        self.assertEqual((self.task.status, run.step), ("IN_PROGRESS", "EVALUATE"))
        self.assertIn("backend-tests", cli_bg.call_args[0][4])

    def test_conflict_in_the_pull_request_halts_with_sync_action(self, wt, _cli, _bg):
        self._to_ci_wait(wt)
        conflict = _pr(mergeable=False)
        with patch("apps.tasks.services_forgejo.get_pr", return_value=conflict), patch(
            "apps.tasks.services_forgejo.get_pr_settled", return_value=conflict
        ):
            _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "CONFLICT"))
        self.assertIn("sync", run.halt_actions)

    def test_ci_that_never_finishes_halts_after_the_configured_wait(self, wt, _cli, _bg):
        run = self._to_ci_wait(wt)
        ctx = {**run.context, "ci_wait_started_at": (timezone.now() - timedelta(minutes=31)).isoformat()}
        AutomationRun.objects.filter(id=run.id).update(context=ctx)
        with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
            "apps.tasks.services_forgejo.get_ci_state", return_value={"state": "pending", "description": ""}
        ):
            _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_TIMEOUT"))

    @override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
    def test_repo_without_ci_halts_before_merge_with_a_note(self, wt, _cli, _bg):
        run = self._to_ci_wait(wt)
        ctx = {**run.context, "ci_wait_started_at": (timezone.now() - timedelta(minutes=3)).isoformat()}
        AutomationRun.objects.filter(id=run.id).update(context=ctx)
        with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
            "apps.tasks.services_forgejo.get_ci_state", return_value={"state": "none", "description": ""}
        ):
            _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "MERGE_READY"))
        self.assertIn("keine CI-Prüfung", run.halt_reason)

    @override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
    def test_repo_without_ci_runs_the_project_checks_itself_and_halts_on_failure(self, wt, _cli, _bg):
        from apps.ai_assistant import verify_runs
        from apps.ai_assistant.models import VerifyRun

        Project.objects.filter(id=self.project.id).update(verify_commands="npm test")
        run = self._to_ci_wait(wt)
        ctx = {**run.context, "ci_wait_started_at": (timezone.now() - timedelta(minutes=3)).isoformat()}
        AutomationRun.objects.filter(id=run.id).update(context=ctx)
        ok = f"TW_VERIFY_HEAD={HEAD_SHA}\nTW_VERIFY_DIRTY=0\n+ npm test\nTW_VERIFY_OK"
        with patch("apps.tasks.services_forgejo.get_pr", return_value=_pr()), patch(
            "apps.tasks.services_forgejo.get_ci_state", return_value={"state": "none", "description": ""}
        ), patch("apps.ai_assistant.verify_runs.run_in_background") as verify_bg:
            outcome, run = self._advance()
            self.assertEqual((outcome, run.state, run.step), (automation.WAIT, "ACTIVE", "CI_WAIT"))
            verify_bg.assert_called_once()
            first = VerifyRun.objects.get(task=self.task)
            self.assertEqual((first.head_sha, first.triggered_by), (HEAD_SHA, "Automatiklauf"))
            outcome, run = self._advance()  # läuft noch: warten, kein zweiter Prüflauf
            self.assertEqual(outcome, automation.WAIT)
            self.assertEqual(VerifyRun.objects.count(), 1)

            verify_runs.conclude(first, {"success": False, "output": "+ npm test\nTW_VERIFY_FAILED=1"})
            _, run = self._advance()
            self.assertEqual((run.state, run.halt_code), ("HALTED", "VERIFY_FAILED"))
            self.assertEqual(run.halt_actions and sorted(a["id"] for a in automation.serialize(run)["halt_actions"] if a["id"] != "cancel"), ["resume", "retry_run"])

            second = VerifyRun.objects.create(task=self.task, head_sha=HEAD_SHA, commands="npm test", job_id="j" * 12)
            verify_runs.conclude(second, {"success": True, "output": ok})
            self.assertEqual(self._act(run.id, "resume").status_code, 200)
            ctx = {**self._run().context, "ci_wait_started_at": (timezone.now() - timedelta(minutes=3)).isoformat()}
            AutomationRun.objects.filter(id=run.id).update(context=ctx)
            _, run = self._advance()
        self.assertEqual((run.state, run.halt_code, run.step), ("HALTED", "MERGE_READY", "MERGE"))
        self.assertIn("Prüflauf im Worktree ist grün", run.halt_reason)

    # -- Abbruch, Neustart, Fehler -----------------------------------------------------------

    def test_cancel_ends_the_run_and_allows_a_new_one(self, _wt, _cli, _bg):
        self._start()
        run = self._run()
        res = self._act(run.id, "cancel")
        self.assertEqual(res.json()["state"], "CANCELLED")
        self.assertEqual(automation.advance(run.id), automation.STOP)
        self.assertEqual(self._act(run.id, "resume").status_code, 409)
        self.assertEqual(self._start().status_code, 200)

    def test_orphaned_active_run_is_resumed_once_after_a_restart(self, _wt, _cli, bg):
        self._start()
        run = self._run()
        bg.reset_mock()
        self.assertEqual(automation.resume_orphaned_automation_runs(), 0)  # frisches Lebenszeichen
        AutomationRun.objects.filter(id=run.id).update(heartbeat_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(automation.resume_orphaned_automation_runs(), 1)
        self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
        self.assertEqual(bg.call_count, 1)
        run.refresh_from_db()
        self.assertEqual(bg.call_args[0][2], run.driver_token)

    def test_watchdog_starts_once_per_process(self, _wt, _cli, _bg):
        with patch("apps.ai_assistant.automation.threading.Thread") as thread:
            first = automation.start_watchdog()
            self.assertFalse(automation.start_watchdog())
        self.assertLessEqual(thread.call_count, 1)
        self.assertEqual(thread.call_count, 1 if first else 0)

    def test_halted_runs_are_not_resumed(self, _wt, _cli, bg):
        Task.objects.filter(id=self.task.id).update(release=None)
        self._start()
        _, run = self._advance()
        AutomationRun.objects.filter(id=run.id).update(heartbeat_at=timezone.now() - timedelta(minutes=5))
        bg.reset_mock()
        self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
        bg.assert_not_called()

    def test_driver_stops_when_another_one_took_over(self, _wt, _cli, _bg):
        self._start()
        run = self._run()
        with patch("apps.ai_assistant.automation.advance") as advance, patch("apps.ai_assistant.automation.time.sleep"):
            automation._drive(run.id, "fremdes-token")
            advance.assert_not_called()

    def test_unexpected_error_in_a_step_halts_with_the_reason(self, _wt, _cli, _bg):
        self._start()
        with patch("apps.tasks.overlap.overlap_state", side_effect=RuntimeError("Worker nicht erreichbar")):
            _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "ERROR"))
        self.assertIn("Worker nicht erreichbar", run.halt_reason)

    def test_list_filters_open_runs(self, _wt, _cli, _bg):
        self._start()
        other = Task.objects.create(title="Zweiter", project=self.project, status="TODO", release=self.release)
        self._start(other, confirm_parallel=True)
        self._act(AutomationRun.objects.get(task=other).id, "cancel")
        runs = self.client.get(f"/api/v1/automation/runs?project_id={self.project.id}&open_only=true").json()
        self.assertEqual([r["task_id"] for r in runs], [str(self.task.id)])
        self.assertEqual(len(self.client.get("/api/v1/automation/runs").json()), 2)


class AutomationSettingsTests(TestCase):
    client_class = ApiReader

    def test_thresholds_are_settings_with_bounds(self):
        data = self.client.get("/api/v1/settings/", role="ADMIN").json()
        self.assertEqual(data["automation_ci_wait_minutes"], 30)
        self.assertEqual(data["automation_run_timeout_minutes"], 20)
        self.assertTrue(data["automation_timeout_completion_enabled"])
        self.assertTrue(data["automation_require_test_evidence"])
        self.assertTrue(data["automation_auto_sync_enabled"])
        res = self.client.put(
            "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"},
            data=json.dumps({
                "automation_ci_wait_minutes": 45,
                "automation_auto_sync_enabled": False,
                "automation_timeout_completion_enabled": False,
            }),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["automation_ci_wait_minutes"], 45)
        self.assertFalse(res.json()["automation_auto_sync_enabled"])
        self.assertFalse(self.client.get("/api/v1/settings/", role="ADMIN").json()["automation_timeout_completion_enabled"])
        self.assertTrue(self.client.post("/api/v1/settings/reset", content_type="application/json", headers={"X-KIKokon-Role": "ADMIN"}).json()["automation_timeout_completion_enabled"])
        bad = self.client.put(
            "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"}, data=json.dumps({"automation_run_timeout_minutes": 1}), content_type="application/json"
        )
        self.assertEqual(bad.status_code, 422)


@patch("apps.ai_assistant.router.enrich_task_prompt", side_effect=lambda task, prompt, skill, **kw: f"{skill}:{prompt}")
@patch("apps.ai_assistant.router.start_background_cli_run")
class AutomationDefaultSkillTests(TestCase):
    """TW-511: Ohne Skill am Task nutzt der Automatiklauf den eingestellten Standard-Skill."""

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git")
        self.task = Task.objects.create(title="Filter", project=self.project, status="IN_PROGRESS", required_skill="none")
        self.run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="IMPLEMENT", triggered_by="morgan")

    def _skill(self, cli, **kw):
        automation._start_implementation(self.run, self.task, profile_id="claude", **kw)
        return cli.call_args.kwargs["skill"]

    def test_task_without_skill_uses_default_and_notes_it(self, cli, _enrich):
        self.assertEqual(self._skill(cli), "test-driven-development")
        self.task.refresh_from_db()
        self.assertEqual(self.task.required_skill, "none")  # der Task bleibt unverändert
        notes = [h["note"] for h in self.run.history]
        self.assertTrue(any("Standard für Automatikläufe" in n and "kein Skill" in n for n in notes), notes)

    def test_empty_skill_also_uses_default(self, cli, _enrich):
        Task.objects.filter(pk=self.task.pk).update(required_skill="")
        self.task.refresh_from_db()
        self.assertEqual(self._skill(cli), "test-driven-development")

    def test_configured_default_skill_is_used(self, cli, _enrich):
        SystemSettings.objects.update_or_create(pk=1, defaults={"automation_default_skill": "systematic-debugging"})
        self.assertEqual(self._skill(cli), "systematic-debugging")

    def test_setting_none_keeps_none(self, cli, _enrich):
        SystemSettings.objects.update_or_create(pk=1, defaults={"automation_default_skill": "none"})
        self.assertEqual(self._skill(cli), "none")

    def test_check_task_stays_without_skill(self, cli, _enrich):
        Task.objects.filter(pk=self.task.pk).update(task_kind="PRUEFUNG")
        self.task.refresh_from_db()
        self.assertEqual(self._skill(cli), "none")

    def test_refinement_skill_is_replaced_by_implementation_default(self, cli, _enrich):
        Task.objects.filter(pk=self.task.pk).update(required_skill="grill-me")
        self.task.refresh_from_db()
        self.assertEqual(self._skill(cli), "test-driven-development")

    def test_explicit_task_skill_is_kept(self, cli, _enrich):
        Task.objects.filter(pk=self.task.pk).update(required_skill="systematic-debugging")
        self.task.refresh_from_db()
        self.assertEqual(self._skill(cli), "systematic-debugging")

    def test_timeout_completion_reuses_skill_of_previous_run(self, cli, _enrich):
        prev = AgentExecutionRun.objects.create(task=self.task, status="TIMEOUT", skill_used="systematic-debugging")
        self.run.execution_run = prev
        self.assertEqual(self._skill(cli, timeout_completion=True), "systematic-debugging")


class AutomationDefaultSkillSettingTests(TestCase):
    client_class = ApiReader

    def _put(self, value):
        return self.client.put(
            "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"},
            data=json.dumps({"automation_default_skill": value}), content_type="application/json",
        )

    def test_setting_defaults_to_tdd_and_saves_valid_values(self):
        self.assertEqual(self.client.get("/api/v1/settings/", role="ADMIN").json()["automation_default_skill"], "test-driven-development")
        self.assertEqual(self._put("none").json()["automation_default_skill"], "none")
        self.assertEqual(self._put("systematic-debugging").json()["automation_default_skill"], "systematic-debugging")
        self.assertEqual(
            self.client.post("/api/v1/settings/reset", content_type="application/json", headers={"X-KIKokon-Role": "ADMIN"}).json()["automation_default_skill"],
            "test-driven-development",
        )

    def test_planning_or_unknown_skill_is_rejected(self):
        self.assertEqual(self._put("grill-me").status_code, 400)
        self.assertEqual(self._put("gibt-es-nicht").status_code, 400)
