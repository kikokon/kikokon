"""TW-347: CLI-Profil beim Fortsetzen wechseln – Profilvalidierung, Fortsetzungspfade, Release-Lauf & Protokoll."""
import json
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from config.test_client import ApiReader
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation, questions, release_automation
from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.models import (
    AgentExecutionRun,
    AgentQuestion,
    AutomationRun,
    ReleaseAutomationRun,
)
from apps.ai_assistant.router import _finish_worker_run
from apps.cicd.models import BuildRun
from apps.collaboration.models import UserProfile
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings, default_ai_worker_profiles
from apps.tasks.models import Task
from apps.tasks.overlap import store_analysis_result

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}
WORKTREE_WITH_CHANGES = {
    "supported": True,
    "exists": True,
    "has_changes": True,
    "changed_files": ["backend/app.py"],
    "worktree_path": "/tmp/wt-tw-1",
    "branch": "ai/tw-1",
    "base_branch": "main",
    "behind": 0,
}
PO = {"HTTP_X_KIKOKON_ROLE": "PRODUCT_OWNER", "HTTP_X_KIKOKON_USER": "morgan"}


def _profiles_with(**overrides):
    profiles = [dict(p) for p in default_ai_worker_profiles()]
    for profile in profiles:
        if profile["id"] in overrides:
            profile.update(overrides[profile["id"]])
    return profiles


@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class ProfileSwitchTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="3.0")
        self.first = Task.objects.create(
            title="Erster Task", project=self.project, status="TODO", release=self.release, release_position=1,
        )
        self.second = Task.objects.create(
            title="Zweiter Task", project=self.project, status="TODO", release=self.release, release_position=2,
        )
        self.gate = patch.object(release_automation, "_gate_step", return_value=None)
        self.gate_mock = self.gate.start()
        self.addCleanup(self.gate.stop)

    def _advance_release(self, run):
        outcome = release_automation.advance(run.id)
        run.refresh_from_db()
        return outcome, run

    def _advance_task(self, child):
        outcome = automation.advance(child.id)
        child.refresh_from_db()
        return outcome, child

    # -- 1. Startvalidierung eines geeigneten und verfügbaren CLI-Workerprofils ---------------

    def test_resolve_cli_profile_rejects_unsuitable_purpose(self, _wt, _cli, _bg):
        cfg = SystemSettings.get_solo()
        cfg.ai_worker_profiles = _profiles_with(**{"worker-codex": {"purposes": ["CODE_REVIEW"]}})
        cfg.save(update_fields=["ai_worker_profiles"])

        _profile, _adapter, error = WorkerService().resolve_cli_profile("worker-codex", "IMPLEMENTATION")
        self.assertIsNotNone(error)
        self.assertIn("geeignet", error.lower())

        # Für den erlaubten Zweck CODE_REVIEW bleibt es gültig
        _profile, adapter, error = WorkerService().resolve_cli_profile("worker-codex", "CODE_REVIEW")
        self.assertIsNone(error)
        self.assertEqual(adapter, "codex")

    def test_release_start_validates_default_and_explicit_profile_suitability_and_availability(self, _wt, _cli, _bg):
        cfg = SystemSettings.get_solo()
        # Standard-Route auf deaktiviertes Profil → Start ohne explizites Profil muss scheitern
        cfg.ai_worker_profiles = _profiles_with(**{
            "worker-agy": {"enabled": False},
            "worker-codex": {"purposes": ["CODE_REVIEW"]},
            "worker-gemini": {"kind": "LITELLM", "adapter": "litellm"},
        })
        cfg.save(update_fields=["ai_worker_profiles"])

        for bad_profile in ("", "worker-agy", "worker-codex", "worker-gemini", "unbekannt"):
            with self.subTest(profile=bad_profile):
                with self.assertRaises(automation.AutomationError):
                    release_automation.start_run(self.release, actor="morgan", profile_id=bad_profile)
                self.assertFalse(ReleaseAutomationRun.objects.exists())

        # Ein geeignetes, aktiviertes CLI-Profil startet sauber und normalisiert Adapter-Alias auf Profil-ID
        run = release_automation.start_run(self.release, actor="morgan", profile_id="claude", only_profile=True)
        self.assertEqual((run.profile_id, run.only_profile), ("worker-claude", True))

    def test_task_start_validates_default_route_profile(self, _wt, _cli, _bg):
        cfg = SystemSettings.get_solo()
        cfg.ai_worker_profiles = _profiles_with(**{"worker-agy": {"enabled": False}})
        cfg.save(update_fields=["ai_worker_profiles"])

        with self.assertRaises(automation.AutomationError):
            automation.start_run(self.first, actor="morgan")
        self.assertFalse(AutomationRun.objects.exists())

    # -- 2 & 8. Gespeichertes Profil am Release-Lauf & Protokollierung ------------------------

    def test_switched_profile_persists_on_release_run_and_is_logged_with_details(self, _wt, _cli, _bg):
        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex", only_profile=True)
        self._advance_release(run)
        release_automation.request_pause(run, actor="morgan")
        Task.objects.filter(id=self.first.id).update(status="REVIEW", forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=self.first).update(state="DONE")
        _, run = self._advance_release(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "PAUSE_REQUESTED"))

        res = self.client.post(
            f"/api/v1/automation/release-runs/{run.id}/action",
            {"action": "resume", "profile_id": "worker-claude", "only_profile": False},
            content_type="application/json",
            **PO,
        )
        self.assertEqual(res.status_code, 200, res.content)
        run.refresh_from_db()
        self.assertEqual((run.profile_id, run.only_profile), ("worker-claude", False))

        # Protokolleintrag mit Zeitpunkt, bisherigem Profil, neuem Profil und Akteur
        entries = [h for h in run.history if h.get("kind") == "PROFILE"]
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertTrue(entry.get("at"))
        self.assertEqual(entry.get("actor"), "morgan")
        self.assertEqual(entry.get("previous_profile_id"), "worker-codex")
        self.assertEqual(entry.get("new_profile_id"), "worker-claude")
        self.assertIn("Codex", entry.get("note", ""))
        self.assertIn("Claude", entry.get("note", ""))
        self.assertIn("morgan", entry.get("note", ""))

        # Nächster Task übernimmt das zuletzt gewählte Profil
        _, run = self._advance_release(run)
        second_child = AutomationRun.objects.get(task=self.second)
        self.assertEqual((second_child.profile_id, second_child.only_profile), ("worker-claude", False))

    # -- 3 & 4. Profilwechsel für Analyse, Umsetzung/Nachbesserung, Abgleich & Rückfragen -----

    def test_release_resume_switch_applies_to_overlap_analysis(self, _wt, cli_bg, _bg):
        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex", only_profile=True)
        self._advance_release(run)
        child = AutomationRun.objects.get(task=self.first)
        self._advance_task(child)
        self.first.refresh_from_db()
        self.assertEqual(self.first.touch_surface["profile_id"], "worker-codex")
        self.assertTrue(self.first.touch_surface["fixed_profile"])

        # Kontingentpause bei der Analyse (explizit gewähltes Profil weicht nicht heimlich aus)
        AgentExecutionRun.objects.filter(task=self.first, status="PENDING").update(status="FAILED", phase="")
        store_analysis_result(self.first, {"success": False, "error": "429 RESOURCE_EXHAUSTED quota limit"})
        self._advance_task(child)
        self.assertEqual((child.state, child.step, child.halt_code), ("HALTED", "OVERLAP", "QUOTA"))
        _, run = self._advance_release(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "QUOTA"))

        # PO wechselt beim Fortsetzen des Release-Laufs auf worker-claude
        release_automation.apply_action(run, "resume", actor="morgan", profile_id="worker-claude", only_profile=True)
        child.refresh_from_db()
        self.assertEqual((child.state, child.profile_id, child.only_profile), ("ACTIVE", "worker-claude", True))
        self._advance_task(child)
        self.first.refresh_from_db()
        self.assertEqual(self.first.touch_surface["profile_id"], "worker-claude")
        self.assertTrue(self.first.touch_surface["fixed_profile"])
        self.assertEqual(cli_bg.call_args.args[3], "worker-claude")

    def test_release_resume_switch_applies_to_interrupted_implementation_on_existing_worktree(self, wt, cli_bg, _bg):
        cfg = SystemSettings.get_solo()
        cfg.overlap_check_enabled = False
        cfg.save(update_fields=["overlap_check_enabled"])

        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex", only_profile=True)
        self._advance_release(run)
        child = AutomationRun.objects.get(task=self.first)
        self._advance_task(child)
        self.assertEqual(cli_bg.call_args.args[3], "worker-codex")
        first_exec_id = child.execution_run_id

        # Unterbrechung durch Kontingentpause mit bereits vorhandenen Änderungen im Worktree
        wt.return_value = WORKTREE_WITH_CHANGES
        AgentExecutionRun.objects.filter(id=first_exec_id).update(
            status="WARNING", phase="", cli_outcome="KONTINGENT", worktree_has_changes=True,
            summary="Kontingent erschöpft.",
        )
        self._advance_task(child)
        self.assertEqual((child.state, child.halt_code), ("HALTED", "QUOTA"))
        _, run = self._advance_release(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "QUOTA"))

        # PO setzt mit anderem Profil fort: vorhandener Task-Worktree und dessen Änderungen werden fortgesetzt
        release_automation.apply_action(run, "resume", actor="morgan", profile_id="worker-claude", only_profile=True)
        child.refresh_from_db()
        self.assertEqual((child.state, child.step, child.profile_id), ("ACTIVE", "IMPLEMENT", "worker-claude"))
        self._advance_task(child)
        self.assertEqual((child.state, child.step), ("ACTIVE", "EVALUATE"))
        self.assertNotEqual(child.execution_run_id, first_exec_id)
        self.assertEqual(cli_bg.call_args.args[3], "worker-claude")
        self.assertTrue(cli_bg.call_args.args[8])  # isolierter Task-Worktree beibehalten
        self.assertIn("Worktree", cli_bg.call_args.args[4])

    def test_release_resume_switch_applies_to_rework_after_failed_tests_or_ci(self, wt, cli_bg, _bg):
        cfg = SystemSettings.get_solo()
        cfg.overlap_check_enabled = False
        cfg.save(update_fields=["overlap_check_enabled"])

        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex")
        self._advance_release(run)
        child = AutomationRun.objects.get(task=self.first)
        self._advance_task(child)
        AgentExecutionRun.objects.filter(id=child.execution_run_id).update(
            status="SUCCESS", phase="", worktree_has_changes=True, test_evidence="Ran 5 tests FAILED (failures=1)",
        )
        self._advance_task(child)
        self.assertEqual((child.state, child.halt_code), ("HALTED", "TESTS_FAILED"))
        _, run = self._advance_release(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TASK"))

        release_automation.apply_action(run, "resume", actor="morgan", profile_id="worker-gemini")
        child.refresh_from_db()
        self.assertEqual((child.state, child.step, child.profile_id), ("ACTIVE", "IMPLEMENT", "worker-gemini"))
        self._advance_task(child)
        self.assertEqual(cli_bg.call_args.args[3], "worker-gemini")
        self.assertIn("Nachbesserung", cli_bg.call_args.args[4])
        self.assertTrue(cli_bg.call_args.args[8])  # bestehender Task-Worktree

    def test_release_resume_switch_applies_to_sync_step(self, wt, cli_bg, _bg):
        cfg = SystemSettings.get_solo()
        cfg.overlap_check_enabled = False
        cfg.save(update_fields=["overlap_check_enabled"])

        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex")
        self._advance_release(run)
        child = AutomationRun.objects.get(task=self.first)
        self._advance_task(child)
        AgentExecutionRun.objects.filter(id=child.execution_run_id).update(
            status="SUCCESS", phase="", worktree_has_changes=True, test_evidence="Ran 3 tests in 0.2s OK",
        )
        wt.return_value = {**WORKTREE_WITH_CHANGES, "behind": 2}
        self._advance_task(child)
        self.assertEqual(child.step, "SYNC")
        self.assertEqual(cli_bg.call_args.args[3], "worker-codex")

        # Kontingentpause beim Abgleich
        sync_id = child.context["sync_run_id"]
        AgentExecutionRun.objects.filter(id=sync_id).update(
            status="WARNING", phase="", cli_outcome="KONTINGENT", summary="Kontingent erschöpft.",
        )
        self._advance_task(child)
        self.assertEqual((child.state, child.step, child.halt_code), ("HALTED", "SYNC", "QUOTA"))
        _, run = self._advance_release(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "QUOTA"))

        # Wechsel auf worker-claude beim Fortsetzen gilt sofort für den Abgleich
        release_automation.apply_action(run, "resume", actor="morgan", profile_id="worker-claude")
        child.refresh_from_db()
        self.assertEqual((child.state, child.step, child.profile_id), ("ACTIVE", "SYNC", "worker-claude"))
        self._advance_task(child)
        self.assertEqual(cli_bg.call_args.args[3], "worker-claude")
        self.assertNotEqual(child.context["sync_run_id"], sync_id)

    def test_profile_switch_applies_to_question_followup_in_existing_worktree(self, wt, cli_bg, _bg):
        cfg = SystemSettings.get_solo()
        cfg.overlap_check_enabled = False
        cfg.save(update_fields=["overlap_check_enabled"])
        wt.return_value = WORKTREE_WITH_CHANGES

        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex")
        self._advance_release(run)
        child = AutomationRun.objects.get(task=self.first)
        self._advance_task(child)
        asking = child.execution_run
        AgentExecutionRun.objects.filter(id=asking.id).update(status="WARNING", phase="WARTET_AUF_ANTWORT")
        question = AgentQuestion.objects.create(
            task=self.first, execution_run=asking, cli="worker-codex", question="Soll Feld A bleiben?",
        )
        self._advance_task(child)
        self.assertEqual((child.state, child.halt_code), ("HALTED", "QUESTION"))
        _, run = self._advance_release(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "QUESTION"))

        # PO wechselt das Profil am Release-Lauf, während die Rückfrage noch offen ist
        release_automation.apply_action(run, "resume", actor="morgan", profile_id="worker-claude")
        run.refresh_from_db()
        child.refresh_from_db()
        self.assertEqual((run.profile_id, child.profile_id), ("worker-claude", "worker-claude"))
        # Offene Rückfrage bleibt offen, bis der Mensch antwortet
        self.assertEqual((child.state, child.halt_code), ("HALTED", "QUESTION"))

        # Antwort startet den Folgelauf mit dem neuen Profil im bestehenden Worktree
        result = questions.answer_question(question, "Ja, behalten.", actor="morgan")
        self.assertIsNotNone(result["followup_run"])
        self.assertEqual(cli_bg.call_args.args[3], "worker-claude")
        self.assertTrue(cli_bg.call_args.args[8])  # bestehender Task-Worktree

    def test_answering_question_with_explicit_profile_updates_pipeline_and_release_run(self, wt, cli_bg, _bg):
        cfg = SystemSettings.get_solo()
        cfg.overlap_check_enabled = False
        cfg.save(update_fields=["overlap_check_enabled"])
        wt.return_value = WORKTREE_WITH_CHANGES

        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex")
        self._advance_release(run)
        child = AutomationRun.objects.get(task=self.first)
        self._advance_task(child)
        asking = child.execution_run
        AgentExecutionRun.objects.filter(id=asking.id).update(status="WARNING", phase="WARTET_AUF_ANTWORT")
        question = AgentQuestion.objects.create(
            task=self.first, execution_run=asking, cli="worker-codex", question="Variante wählen?",
        )
        self._advance_task(child)
        self._advance_release(run)

        # Eine verbindliche Antwort setzt eine persönliche PO-Anmeldung voraus.
        po = User.objects.create_user(username="morgan")
        UserProfile.objects.create(user=po, role="PRODUCT_OWNER")
        self.client.defaults["HTTP_ORIGIN"] = "http://testserver"
        self.client.force_login(po)

        # Ungültiges Profil beim Beantworten lässt die Frage offen
        bad = self.client.post(
            f"/api/v1/automation/questions/{question.id}/answer",
            data=json.dumps({"answer": "A", "profile_id": "nicht-vorhanden"}),
            content_type="application/json",
            headers={"X-KIKokon-User": "morgan", "X-KIKokon-Role": "PRODUCT_OWNER"},
        )
        self.assertEqual(bad.status_code, 409)
        self.assertEqual(AgentQuestion.objects.get(id=question.id).status, "OPEN")

        # Gültiges Profil beim Beantworten wird am Task- und Release-Lauf gespeichert und genutzt
        ok = self.client.post(
            f"/api/v1/automation/questions/{question.id}/answer",
            data=json.dumps({"answer": "Variante A", "profile_id": "worker-claude", "only_profile": True}),
            content_type="application/json",
            headers={"X-KIKokon-User": "morgan", "X-KIKokon-Role": "PRODUCT_OWNER"},
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(cli_bg.call_args.args[3], "worker-claude")
        run.refresh_from_db()
        child.refresh_from_db()
        self.assertEqual((run.profile_id, run.only_profile), ("worker-claude", True))
        self.assertEqual((child.profile_id, child.only_profile), ("worker-claude", True))
        self.assertTrue(any(h.get("kind") == "PROFILE" for h in run.history))

    # -- 6. Laufende Builds, bestehende PRs und aktive CLI-Ausführungen bleiben unberührt -----

    def test_profile_switch_preserves_existing_pr_running_build_and_active_cli(self, wt, cli_bg, _bg):
        # a) Bestehender PR am MERGE-Halt bleibt unverändert, kein automatischer Merge
        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex")
        self._advance_release(run)
        child = AutomationRun.objects.get(task=self.first)
        Task.objects.filter(id=self.first.id).update(
            status="APPROVED", forgejo_pr_number=42, forgejo_pr_url="http://forgejo/pr/42",
        )
        AutomationRun.objects.filter(id=child.id).update(
            state="HALTED", step="MERGE", halt_code="MERGE_READY", halt_reason="PR #42 frei.",
            halt_actions=["merge", "resume", "cancel"],
        )
        _, run = self._advance_release(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "MERGE"))

        cli_calls_before = cli_bg.call_count
        release_automation.apply_action(run, "resume", actor="morgan", profile_id="worker-claude")
        run.refresh_from_db()
        self.first.refresh_from_db()
        self.assertEqual(run.profile_id, "worker-claude")
        self.assertEqual(self.first.forgejo_pr_number, 42)
        self.assertFalse(self.first.forgejo_pr_merged)
        self.assertEqual(cli_bg.call_count, cli_calls_before)  # kein neuer CLI-Lauf

        # b) Laufender Build am Build-Gate behält seinen Stand
        build = BuildRun.objects.create(
            project=self.project, branch="main", commit_sha="a" * 40, status="RUNNING",
        )
        ReleaseAutomationRun.objects.filter(id=run.id).update(
            state="HALTED", halt_code="BUILD_MISSING", halt_reason="Warte", halt_actions=["resume", "cancel"],
            current_run=None,
            context={
                "build_gate": {
                    "task_id": str(self.first.id), "task_key": self.first.task_key, "pr_number": 42,
                    "merge_commit": "a" * 40, "target_branch": "main", "repo": "o/r",
                    "application_id": "", "project_id": str(self.project.id),
                    "opened_at": timezone.now().isoformat(), "waiting_since": timezone.now().isoformat(),
                    "checked": {"prev": False}, "reason": "wartet",
                },
            },
        )
        run.refresh_from_db()
        release_automation.apply_action(run, "resume", actor="morgan", profile_id="worker-gemini")
        run.refresh_from_db()
        build.refresh_from_db()
        self.assertEqual(run.profile_id, "worker-gemini")
        self.assertEqual(build.status, "RUNNING")
        self.assertEqual(run.context["build_gate"]["merge_commit"], "a" * 40)
        self.assertEqual(run.context["build_gate"]["checked"], {"prev": False})

        # c) Aktive CLI-Ausführung (PENDING) bleibt unberührt und kein zweiter Lauf startet
        active_exec = AgentExecutionRun.objects.create(
            task=self.second, status="PENDING", phase="LAEUFT", title="läuft",
        )
        Task.objects.filter(id=self.second.id).update(status="IN_PROGRESS")
        second_child = automation.start_run(self.second, actor="morgan", profile_id="worker-codex")
        AutomationRun.objects.filter(id=second_child.id).update(
            state="HALTED", step="IMPLEMENT", halt_code="RUN_ACTIVE", halt_reason="Läuft bereits.",
            halt_actions=["resume", "cancel"],
        )
        second_child.refresh_from_db()
        automation.apply_action(second_child, "resume", actor="morgan", profile_id="worker-claude")
        self._advance_task(second_child)
        active_exec.refresh_from_db()
        self.assertEqual(active_exec.status, "PENDING")
        self.assertEqual(AgentExecutionRun.objects.filter(task=self.second, status="PENDING").count(), 1)
        self.assertEqual((second_child.state, second_child.halt_code, second_child.profile_id), ("HALTED", "RUN_ACTIVE", "worker-claude"))

    # -- 7. Kontingentpausen bleiben kontrollierbar & explizit gewähltes Profil wird respektiert

    @override_settings(TIME_ZONE="Europe/Vienna")
    def test_quota_pause_respects_explicit_profile_on_auto_resume_and_allows_manual_switch(self, wt, cli_bg, _bg):
        cfg = SystemSettings.get_solo()
        cfg.overlap_check_enabled = False
        cfg.save(update_fields=["overlap_check_enabled"])
        wt.return_value = WORKTREE_WITH_CHANGES

        child = automation.start_run(self.first, actor="morgan", profile_id="worker-codex", only_profile=True)
        self._advance_task(child)
        exhausted_at = datetime(2026, 12, 12, 10, 7, tzinfo=dt_timezone.utc)
        reset_at = datetime(2026, 12, 12, 13, tzinfo=dt_timezone.utc)
        with patch("apps.ai_assistant.router.timezone.now", return_value=exhausted_at):
            _finish_worker_run(child.execution_run_id, {
                "success": False, "cli_outcome": "FEHLER", "exit_code": 1,
                "output": "You've hit your 5-hour limit · resets 2pm",
            }, {"task_id": self.first.id, "cli": "worker-codex", "write_run": True})
            self._advance_task(child)
        self.assertEqual((child.state, child.halt_code), ("HALTED", "QUOTA"))

        # Globale Standardroute ändert sich während der Pause – explizit gewähltes Profil bleibt verbindlich
        cfg.ai_worker_routes = {**(cfg.ai_worker_routes or {}), "IMPLEMENTATION": "worker-gemini"}
        cfg.save(update_fields=["ai_worker_routes"])
        with patch("apps.ai_assistant.automation.timezone.now", return_value=reset_at):
            self.assertEqual(automation.resume_orphaned_automation_runs(), 1)
        self._advance_task(child)
        self.assertEqual(cli_bg.call_args.args[3], "worker-codex")

        # Bei erneuter Kontingentpause kann der PO sofort manuell auf ein anderes Profil wechseln
        with patch("apps.ai_assistant.router.timezone.now", return_value=exhausted_at):
            _finish_worker_run(child.execution_run_id, {
                "success": False, "cli_outcome": "FEHLER", "exit_code": 1,
                "output": "You've hit your 5-hour limit · resets 2pm",
            }, {"task_id": self.first.id, "cli": "worker-codex", "write_run": True})
            self._advance_task(child)
        self.assertEqual((child.state, child.halt_code), ("HALTED", "QUOTA"))

        res = self.client.post(
            f"/api/v1/automation/runs/{child.id}/action",
            {"action": "retry_run", "profile_id": "worker-claude", "only_profile": True},
            content_type="application/json",
            **PO,
        )
        self.assertEqual(res.status_code, 200, res.content)
        child.refresh_from_db()
        self.assertNotIn("quota_reset_at", child.context)
        self.assertEqual((child.profile_id, child.only_profile), ("worker-claude", True))
        self._advance_task(child)
        self.assertEqual(cli_bg.call_args.args[3], "worker-claude")
        entries = [h for h in child.history if h.get("kind") == "PROFILE"]
        self.assertEqual(len(entries), 1)
        self.assertEqual((entries[0]["actor"], entries[0]["previous_profile_id"], entries[0]["new_profile_id"]),
                         ("morgan", "worker-codex", "worker-claude"))

    def test_switch_back_to_route_applies_to_question_followup_and_invalid_resume_profile_is_rejected(
        self, wt, cli_bg, _bg
    ):
        cfg = SystemSettings.get_solo()
        cfg.overlap_check_enabled = False
        cfg.ai_worker_profiles = _profiles_with(**{"worker-gemini": {"enabled": False}})
        cfg.save(update_fields=["overlap_check_enabled", "ai_worker_profiles"])
        wt.return_value = WORKTREE_WITH_CHANGES

        status_data = self.client.get(f"/api/v1/automation/releases/{self.release.id}").json()
        available_ids = [p["id"] for p in status_data["available_profiles"]]
        self.assertIn("worker-claude", available_ids)
        self.assertNotIn("worker-gemini", available_ids)

        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex", only_profile=True)
        self._advance_release(run)
        child = AutomationRun.objects.get(task=self.first)
        self._advance_task(child)
        asking = child.execution_run
        AgentExecutionRun.objects.filter(id=asking.id).update(status="WARNING", phase="WARTET_AUF_ANTWORT")
        question = AgentQuestion.objects.create(
            task=self.first, execution_run=asking, cli="worker-codex", question="Standardroute nutzen?",
        )
        self._advance_task(child)
        _, run = self._advance_release(run)

        # Deaktiviertes Profil beim Fortsetzen wird abgelehnt; Lauf und Profil bleiben unverändert
        bad = self.client.post(
            f"/api/v1/automation/release-runs/{run.id}/action",
            {"action": "resume", "profile_id": "worker-gemini"},
            content_type="application/json",
            **PO,
        )
        self.assertEqual(bad.status_code, 409)
        run.refresh_from_db()
        self.assertEqual((run.state, run.profile_id, run.only_profile), ("HALTED", "worker-codex", True))
        self.assertFalse(any(h.get("kind") == "PROFILE" for h in run.history))

        # Wechsel zurück auf Route „Umsetzung“ ("") gilt auch für die Fortsetzung nach Rückfrage
        ok = self.client.post(
            f"/api/v1/automation/release-runs/{run.id}/action",
            {"action": "resume", "profile_id": "", "only_profile": True},
            content_type="application/json",
            **PO,
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        run.refresh_from_db()
        child.refresh_from_db()
        self.assertEqual((run.profile_id, run.only_profile), ("", False))
        self.assertEqual((child.profile_id, child.only_profile), ("", False))

        questions.answer_question(question, "Ja, Route verwenden.", actor="morgan")
        self.assertEqual(cli_bg.call_args.args[3], "worker-agy")
        self.assertTrue(cli_bg.call_args.args[8])

    def test_release_resume_with_profile_switch_triggers_rework_on_ci_failed_while_keeping_pr(
        self, wt, cli_bg, _bg
    ):
        cfg = SystemSettings.get_solo()
        cfg.overlap_check_enabled = False
        cfg.save(update_fields=["overlap_check_enabled"])
        wt.return_value = WORKTREE_WITH_CHANGES

        run = release_automation.start_run(self.release, actor="morgan", profile_id="worker-codex")
        self._advance_release(run)
        child = AutomationRun.objects.get(task=self.first)
        Task.objects.filter(id=self.first.id).update(
            status="REVIEW", forgejo_pr_number=77, forgejo_pr_url="http://forgejo/pr/77",
        )
        AutomationRun.objects.filter(id=child.id).update(
            state="HALTED", step="CI_WAIT", halt_code="CI_FAILED",
            halt_reason="Die CI-Prüfung von PR #77 ist fehlgeschlagen (backend-tests).",
            halt_actions=["retry_run", "resume", "cancel"],
        )
        _, run = self._advance_release(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TASK"))

        release_automation.apply_action(run, "resume", actor="morgan", profile_id="worker-claude")
        child.refresh_from_db()
        self.first.refresh_from_db()
        self.assertEqual((child.state, child.step, child.profile_id), ("ACTIVE", "IMPLEMENT", "worker-claude"))
        self.assertEqual(self.first.forgejo_pr_number, 77)  # bestehender PR bleibt erhalten
        self._advance_task(child)
        self.assertEqual(cli_bg.call_args.args[3], "worker-claude")
        self.assertIn("Nachbesserung", cli_bg.call_args.args[4])
        self.assertIn("backend-tests", cli_bg.call_args.args[4])
        self.assertTrue(cli_bg.call_args.args[8])
