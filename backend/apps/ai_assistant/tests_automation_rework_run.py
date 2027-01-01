"""TW-772: Nach einer Nachbesserung von Hand wertet der Automatiklauf den neuen Lauf aus."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation, release_automation, router
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun, ReleaseAutomationRun, WorkerQueueEntry
from apps.ai_assistant.router import start_background_cli_run, start_sync_run
from apps.ai_assistant.tests_worker_queue_sqlite import SQLiteFileSetup
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink
from apps.tasks.plan_order import dependency_block_reason
from config.test_client import ApiReader

GREEN = "Ran 12 tests in 3.4s OK"
RED = "Ran 12 tests in 3.4s FAILED (failures=2)"
INCIDENT = [{"kind": "REPORTED", "what": "Daten gelöscht", "outcome": "offen"}]


# Alle Halte je Schritt. „r“: bietet „Fortsetzen“, „n“: bietet „Umsetzung erneut starten“, „-“: keines von beiden.
# PAUSED und ERROR kommen in jedem Schritt vor. MERGE_BLOCKED behält die Aktionen des Halts davor.
HALTS = {
    "RELEASE_CHECK": {"RESERVED": "r", "STATUS": "r", "RELEASE_REQUIRED": "r", "NO_REPO": "r", "PROFILE": "r"},
    "OVERLAP": {
        "BLOCKED": "r", "RUN_CANCELLED": "r", "QUOTA": "r", "ANALYSIS_FAILED": "r", "RUN_ACTIVE": "r", "PROFILE": "r",
        "OVERLAP_DECISION": "r",
    },
    "START": {"START_BLOCKED": "r"},
    "IMPLEMENT": {"RUN_ACTIVE": "r", "PROFILE": "r", "REWORK_UNCLEAR": "rn"},
    "EVALUATE": {
        "RUN_MISSING": "n", "INCIDENT": "-", "QUOTA": "n", "RUN_CANCELLED": "n", "RUN_FAILED": "n", "QUESTION": "-",
        "CHECK_BLOCKED": "n", "RUN_WARNING": "n", "STATUS_CHANGED": "r", "VERIFY_PROFILE": "n", "TESTS_FAILED": "n",
        "NO_TEST_EVIDENCE": "n", "PROFILE": "r", "RUN_ACTIVE": "r", "REWORK_UNCLEAR": "rn",
    },
    "SYNC": {
        "RUN_CANCELLED": "r", "QUOTA": "-", "CONFLICT": "r", "WORKER": "r", "BRANCH_DIVERGED": "r", "NO_CHANGES": "n",
        "RUN_ACTIVE": "r", "PROFILE": "r", "REWORK_UNCLEAR": "rn",
    },
    "PUBLISH": {
        "BRANCH_DIVERGED": "r", "SQUASH_FAILED": "rn", "SECRET_HISTORY": "n", "SECRET_FOUND": "rn",
        "PRIVATE_REF_FOUND": "rn", "PUBLISH_FAILED": "r", "WORKTREE_CHANGED": "r", "WORKTREE_UNAVAILABLE": "r",
        "STATUS_CHANGED": "r", "REWORK_UNCLEAR": "rn",
    },
    "CI_WAIT": {
        "FORGEJO": "r", "PR_CLOSED": "r", "WORKER": "r", "BRANCH_DIVERGED": "r", "CONFLICT": "r", "CI_FAILED": "rn",
        "CI_TIMEOUT": "r", "VERIFY_FAILED": "rn", "WORKTREE_CHANGED": "r", "REWORK_UNCLEAR": "rn",
    },
    "MERGE": {
        "FORGEJO": "r", "PR_CLOSED": "r", "MERGE_READY": "r", "MERGE_BLOCKED": "r", "APPROVAL_STALE": "r",
        "PUBLISH_FAILED": "r", "WORKTREE_CHANGED": "r", "WORKTREE_UNAVAILABLE": "r", "REWORK_UNCLEAR": "rn",
    },
}


def halts(offer):
    for step, codes in HALTS.items():
        for code, offers in {**codes, "PAUSED": "r", "ERROR": "r"}.items():
            if offer in offers:
                yield step, code


@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
class ReworkRunTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"automation_halt_all_incidents": True})
        self.project = Project.objects.create(name="Beispiel", repo_path="/srv/beispiel")
        self.release = ProjectRelease.objects.create(project=self.project, title="Offen", version="0.1")
        self.task = Task.objects.create(
            title="Filter", project=self.project, status="IN_PROGRESS", release=self.release,
        )
        self.first = self._start()
        self._finish(self.first, test_evidence=RED)
        self.auto = AutomationRun.objects.create(
            task=self.task, state="ACTIVE", step="EVALUATE", execution_run=self.first, triggered_by="po-test",
        )
        # Eine grobe Uhr gäbe dem nächsten Lauf sonst denselben Zeitpunkt. Er gälte dann nicht als neuer.
        for item, seconds in ((self.first, 2), (self.auto, 1)):
            type(item).objects.filter(pk=item.pk).update(created_at=item.created_at - timedelta(seconds=seconds))

    def _start(self, task=None, **fields):
        values = {
            "task": task or self.task, "cli": "claude", "prompt": "Bitte umsetzen", "timeout_sec": 600,
            "auto_wake": False, "use_repo_context": True, "use_isolated_worktree": True, "cwd": "/srv/beispiel",
            "repo_override": "/srv/beispiel", "actor": "po-test", **fields,
        }
        with patch("apps.ai_assistant.router.run_in_background"):
            return start_background_cli_run(**values)

    def _finish(self, run, **fields):
        AgentExecutionRun.objects.filter(pk=run.pk).update(**{
            "status": "SUCCESS", "phase": "", "test_evidence": GREEN, "worktree_has_changes": True, **fields,
        })

    def _halt(self, code):
        self._advance()
        self.assertEqual((self.auto.state, self.auto.halt_code), ("HALTED", code), self.auto.halt_reason)

    def _advance(self):
        # Hinter der Auswertung liegt der Abgleich. Er ist hier nicht Thema.
        with patch.dict(automation.STEP_FUNCTIONS, {"SYNC": lambda *_: automation.WAIT}):
            outcome = automation.advance(self.auto.pk)
        self.auto.refresh_from_db()
        return outcome

    def _act(self, action):
        """Klick auf den aktuellen Halt."""
        automation.apply_action(self.auto, action, actor="po-test", halt_ref=automation.halt_ref(self.auto))
        self.auto.refresh_from_db()

    def test_green_rework_is_evaluated_instead_of_the_first_run(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        rework = self._start()
        self._finish(rework)
        self._act("continue_without_tests")
        self._advance()
        self.assertEqual(self.auto.execution_run_id, rework.pk)
        self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "SYNC"), self.auto.halt_reason)
        self.assertNotIn("accept_no_tests", self.auto.context)

    def test_consent_for_the_first_report_does_not_cover_a_red_rework(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        self._finish(self._start(), test_evidence="Ran 5 tests in 1.0s FAILED (failures=1)")
        self._act("continue_without_tests")
        self._halt("TESTS_FAILED")
        self.assertIn("Ran 5 tests", self.auto.halt_reason)
        self._act("continue_without_tests")  # jetzt gilt die Zustimmung diesem Bericht
        self._advance()
        self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "SYNC"))

    def test_failed_or_cancelled_rework_halts_with_its_reason(self, _cli, _bg):
        cases = (
            ({"status": "FAILED", "summary": "Kein Zugriff auf das Modell"}, "RUN_FAILED", "Kein Zugriff auf das Modell"),
            ({"status": "CANCELLED", "cli_outcome": "ABGEBROCHEN", "cancelled_by": "po-test"}, "RUN_CANCELLED", "abgebrochen"),
        )
        for fields, code, text in cases:
            with self.subTest(code=code):
                AutomationRun.objects.filter(pk=self.auto.pk).update(
                    state="ACTIVE", step="EVALUATE", execution_run=self.first, context={},
                )
                AgentExecutionRun.objects.filter(task=self.task).exclude(pk=self.first.pk).delete()
                self._halt("TESTS_FAILED")
                self._finish(self._start(), **fields)
                self._act("continue_without_tests")
                self._halt(code)
                self.assertIn(text, self.auto.halt_reason)

    def test_new_incident_in_the_rework_halts_again(self, _cli, _bg):
        self._finish(self.first, incidents=INCIDENT)
        self._halt("INCIDENT")
        rework = self._start()
        self._finish(rework, incidents=[{**INCIDENT[0], "what": "Zweig überschrieben"}])
        self._act("acknowledge_incident")
        self._halt("INCIDENT")
        self.assertIn("Zweig überschrieben", self.auto.halt_reason)
        self.first.refresh_from_db()
        rework.refresh_from_db()
        self.assertIsNotNone(self.first.incidents_acknowledged_at)
        self.assertIsNone(rework.incidents_acknowledged_at)
        self._act("acknowledge_incident")
        self._advance()
        self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "SYNC"))

    def test_running_rework_is_awaited(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        rework = self._start()
        self._act("continue_without_tests")
        self.assertEqual(self._advance(), automation.WAIT)
        self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "EVALUATE"))
        self._finish(rework)
        self._advance()
        self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "SYNC"))

    def test_resume_after_a_halt_in_the_sync_step_awaits_the_running_rework(self, _cli, _bg):
        self._halt_at("SYNC", "WORKER")
        rework = self._start()
        self._act("resume")
        self.assertEqual(self._advance(), automation.WAIT)
        self.assertEqual((self.auto.step, self.auto.execution_run_id), ("EVALUATE", rework.pk))

    def test_without_rework_nothing_changes(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        self._act("continue_without_tests")
        self.assertEqual(self.auto.execution_run_id, self.first.pk)
        self.assertTrue(self.auto.context["accept_no_tests"])
        self._advance()
        self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "SYNC"))

    def test_only_newer_implementation_runs_of_the_same_task_count(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        other = Task.objects.create(title="Anderer", project=self.project, status="IN_PROGRESS")
        with patch("apps.ai_assistant.router.run_in_background"):
            sync, _ = start_sync_run(self.task, "/srv/beispiel", "main", cli="claude")
        runs = [
            sync,
            self._start(other),
            self._start(post_process="touch_surface"),
            self._start(read_only_refinement=True, use_isolated_worktree=False),
            self._start(use_isolated_worktree=False),
            AgentExecutionRun.objects.create(task=self.task, title="Prüflauf im Worktree", model_name="Verify"),
            AgentExecutionRun.objects.create(task=self.task, title="Kommentar-Dialog", model_name="claude"),
        ]
        older = self._start()
        AgentExecutionRun.objects.filter(pk=older.pk).update(created_at=self.first.created_at - timedelta(hours=1))
        for run in (*runs, older):
            self._finish(run, status="FAILED")
        self._act("continue_without_tests")
        self._advance()
        self.assertEqual((self.auto.execution_run_id, self.auto.step), (self.first.pk, "SYNC"))

    # -- Zuordnung zum Automatiklauf und zum Halt ------------------------------------------

    def _halt_at(self, step, code, **context):
        AutomationRun.objects.filter(pk=self.auto.pk).update(
            state="HALTED", step=step, halt_code=code, halt_actions=["retry_run", "resume", "cancel"], context=context,
        )
        self.auto.refresh_from_db()

    def _unclear(self, *texts):
        self._halt("REWORK_UNCLEAR")
        for text in texts:
            self.assertIn(text, self.auto.halt_reason)

    def test_a_later_run_never_hides_a_red_rework(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        self._finish(self._start(title="Nachbesserung"), test_evidence=RED, incidents=INCIDENT)
        other = self._start(title="Anderer Lauf")
        self._finish(other)
        self._act("continue_without_tests")
        self._unclear("Nachbesserung", RED, "Daten gelöscht", "Anderer Lauf")
        self.assertEqual(self.auto.execution_run_id, self.first.pk)
        # Die ausdrückliche Bestätigung gilt dem genannten neuesten Lauf, nicht einem noch späteren.
        self._act("resume")
        third = self._start(title="Dritter Lauf")
        self._unclear("Dritter Lauf")
        self._finish(third)
        self._act("resume")
        self._advance()
        self.assertEqual((self.auto.execution_run_id, self.auto.step), (third.pk, "SYNC"))

    def test_a_long_listing_names_every_incident(self, _cli, _bg):
        """Was die Liste nennt, gilt danach als gesehen. Deshalb darf sie nicht gekürzt werden."""
        self._halt("TESTS_FAILED")
        for number in range(1, 9):
            self._finish(self._start(title=f"Versuch {number}"), incidents=[
                {"kind": "REPORTED", "what": f"Vorfall {number}", "assessment": "Einschätzung " * 30, "outcome": "offen"},
            ])
        self._act("continue_without_tests")
        self._unclear(*(f"Vorfall {number}" for number in range(1, 9)))
        self.assertEqual(len(self.auto.context["unclear_seen"]), 8)
        release = ReleaseAutomationRun.objects.create(
            release=self.release, current_task=self.task, current_run=self.auto, triggered_by="po-test",
        )
        release_automation.step(release)
        release.refresh_from_db()
        self.assertEqual(release.state, "HALTED")
        for number in range(1, 9):  # „Fortsetzen“ am Release-Lauf bestätigt dieselbe Liste.
            self.assertIn(f"Vorfall {number}", release.halt_reason)

    def test_a_run_started_outside_a_halt_needs_a_decision(self, _cli, _bg):
        run = self._start(title="Ohne Halt")
        self._finish(run)
        self._unclear("Ohne Halt")
        self._act("retry_run")
        with patch.object(automation, "_implementation_profile", return_value=("claude", None)):
            self.assertEqual(self._advance(), automation.WAIT)
        self.assertNotIn(self.auto.execution_run_id, (self.first.pk, run.pk))
        self.assertEqual(self.auto.step, "EVALUATE")

    def test_a_pause_in_between_keeps_the_assignment(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        rework = self._start()
        self._finish(rework)
        Task.objects.filter(pk=self.task.pk).update(is_paused=True)
        self._act("continue_without_tests")
        self._halt("PAUSED")
        Task.objects.filter(pk=self.task.pk).update(is_paused=False)
        self._act("resume")
        self._advance()
        self.assertEqual((self.auto.execution_run_id, self.auto.step), (rework.pk, "SYNC"))

    def test_new_attempt_does_not_hide_an_incident_of_the_rework(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        self._finish(self._start(), incidents=INCIDENT)
        self._act("retry_run")
        self._halt("INCIDENT")

    def test_resume_evaluates_an_unclear_rework_and_only_retry_starts_a_new_attempt(self, _cli, _bg):
        for action in ("resume", "retry_run"):
            with self.subTest(action=action):
                AutomationRun.objects.filter(pk=self.auto.pk).update(
                    state="ACTIVE", step="EVALUATE", execution_run=self.first, context={},
                )
                AgentExecutionRun.objects.filter(task=self.task).exclude(pk=self.first.pk).delete()
                self._halt("TESTS_FAILED")
                self._finish(self._start(title="Erste"))
                newest = self._start(title="Zweite")
                self._finish(newest, incidents=INCIDENT)
                self._act("retry_run")
                self._unclear("Zweite", "Daten gelöscht")
                self._act(action)
                if action == "resume":
                    self._halt("INCIDENT")
                    self.assertEqual(self.auto.execution_run_id, newest.pk)
                    continue
                with patch.object(automation, "_implementation_profile", return_value=("claude", None)):
                    self.assertEqual(self._advance(), automation.WAIT)
                self.assertEqual(self.auto.step, "EVALUATE")
                self.assertNotIn(self.auto.execution_run_id, (self.first.pk, newest.pk))

    def test_quota_reset_evaluates_a_rework_instead_of_starting_a_new_attempt(self, _cli, _bg):
        reset = (timezone.now() - timedelta(minutes=1)).isoformat()
        self._halt_at("EVALUATE", "QUOTA", quota_reset_at=reset)
        rework = self._start()
        self._finish(rework)
        self.assertEqual(automation._resume_quota_pauses(timezone.now()), 1)
        self.auto.refresh_from_db()
        self._advance()
        self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "SYNC"), self.auto.halt_reason)
        self.assertEqual(self.auto.execution_run_id, rework.pk)

    def test_the_unclear_halt_names_reworks_with_incidents_always_and_first(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        self._finish(self._start(title="Mit Zwischenfall"), incidents=INCIDENT)
        for number in range(6):
            self._finish(self._start(title=f"Lauf {number}"))
        self._act("continue_without_tests")
        self._unclear("Daten gelöscht")
        listed = [line for line in self.auto.halt_reason.splitlines() if line.startswith("- ")]
        self.assertIn("Mit Zwischenfall", listed[0])
        self.assertNotIn("Lauf 0", self.auto.halt_reason)
        newest = [line for line in listed if "neuester Lauf" in line]
        self.assertEqual(len(newest), 1)
        self.assertIn("Lauf 5", newest[0])

    # -- Jeder Halt in jedem Schritt --------------------------------------------------------

    def _reset(self, step, code, **context):
        AgentExecutionRun.objects.filter(task=self.task).exclude(pk=self.first.pk).delete()
        early = step in ("RELEASE_CHECK", "OVERLAP", "START") or code == "RUN_MISSING"
        AutomationRun.objects.filter(pk=self.auto.pk).update(execution_run=None if early else self.first)
        Task.objects.filter(pk=self.task.pk).update(
            status="IN_PROGRESS" if automation.STEP_ORDER.index(step) < automation.STEP_ORDER.index("CI_WAIT") else "APPROVED",
        )
        self._halt_at(step, code, **context)

    def _list(self, code, rework):
        """Der Halt REWORK_UNCLEAR merkt sich, welche Läufe er genannt hat."""
        if code == "REWORK_UNCLEAR":
            rework.refresh_from_db()
            AutomationRun.objects.filter(pk=self.auto.pk).update(context={
                "unclear_rework": str(rework.pk), "unclear_seen": automation._finished([rework]),
            })
            self.auto.refresh_from_db()

    def _runs(self):
        return AgentExecutionRun.objects.filter(task=self.task).count()

    def _only_evaluated(self):
        """Außer Auswertung und dem Schritt danach darf nichts laufen."""
        return patch.dict(automation.STEP_FUNCTIONS, {
            step: lambda run, _task: self.fail(f"Ohne Auswertung weiter mit {run.step}")
            for step in automation.STEP_FUNCTIONS if step not in ("EVALUATE", "SYNC")
        })

    def test_the_table_knows_every_halt(self, _cli, _bg):
        source = Path(automation.__file__).read_text(encoding="utf-8")
        codes = set(re.findall(r'_halt\(\s*\w+,\s*"([A-Z_]+)"', source))
        self.assertGreater(len(codes), 30)
        self.assertEqual(codes - {code for table in HALTS.values() for code in table} - {"PAUSED", "ERROR"}, set())

    def test_resume_at_any_halt_evaluates_a_newer_run_or_waits_for_it(self, _cli, _bg):
        results = (
            ("läuft", None, "ACTIVE", "", "EVALUATE"),
            ("grün", {}, "ACTIVE", "", "SYNC"),
            ("gescheitert", {"status": "FAILED", "summary": "Kaputt"}, "HALTED", "RUN_FAILED", "EVALUATE"),
            ("Zwischenfall", {"incidents": INCIDENT}, "HALTED", "INCIDENT", "EVALUATE"),
        )
        for step, code in halts("r"):
            for name, fields, state, halt, target in results:
                with self.subTest(step=step, code=code, rework=name):
                    self._reset(step, code)
                    rework = self._start()
                    if fields is not None:
                        self._finish(rework, **fields)
                    self._list(code, rework)
                    self._act("resume")
                    with self._only_evaluated():
                        self._advance()
                    self.assertEqual((self.auto.state, self.auto.halt_code), (state, halt), self.auto.halt_reason)
                    self.assertEqual((self.auto.step, self.auto.execution_run_id), (target, rework.pk))
                    self.assertEqual(self._runs(), 2)

    def test_resume_without_a_newer_run_continues_with_the_same_step(self, _cli, _bg):
        for step, code in halts("r"):
            with self.subTest(step=step, code=code):
                self._reset(step, code)
                self._act("resume")
                seen = []
                with patch.dict(automation.STEP_FUNCTIONS, dict.fromkeys(
                    automation.STEP_FUNCTIONS, lambda run, _task: seen.append(run.step) or automation.WAIT,
                )):
                    automation.advance(self.auto.pk)
                self.assertEqual(seen, ["CI_WAIT" if step == "MERGE" else step])

    def test_only_an_explicit_retry_replaces_a_finished_rework(self, _cli, _bg):
        for step, code in halts("n"):
            for name, fields in (("grün", {}), ("gescheitert", {"status": "FAILED"})):
                with self.subTest(step=step, code=code, rework=name):
                    self._reset(step, code)
                    rework = self._start()
                    self._finish(rework, **fields)
                    self._list(code, rework)
                    self._act("retry_run")
                    with patch.object(automation, "_implementation_profile", return_value=("claude", None)):
                        self.assertEqual(self._advance(), automation.WAIT)
                    self.assertEqual((self.auto.step, self._runs()), ("EVALUATE", 3), self.auto.halt_reason)
                    self.assertNotIn(self.auto.execution_run_id, (self.first.pk, rework.pk))

    def test_a_retry_never_replaces_a_result_nobody_has_seen(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        rework = self._start()
        self._act("retry_run")
        self.assertEqual(self._advance(), automation.WAIT)
        self.assertEqual((self.auto.step, self.auto.execution_run_id), ("EVALUATE", rework.pk))

    def test_a_replaced_rework_stays_replaced_but_a_later_one_counts(self, _cli, _bg):
        for later in (False, True):
            with self.subTest(later=later):
                self._reset("EVALUATE", "TESTS_FAILED")
                self._finish(self._start(title="Verworfen"))
                self._act("retry_run")
                with patch.object(automation, "_implementation_profile", return_value=("", "Profil fehlt")):
                    self._halt("PROFILE")
                rework = self._start(title="Danach") if later else None
                if later:
                    self._finish(rework, status="FAILED", summary="Kaputt")
                self._act("resume")
                with patch.object(automation, "_implementation_profile", return_value=("claude", None)):
                    self._advance()
                if later:
                    self.assertEqual((self.auto.halt_code, self.auto.execution_run_id), ("RUN_FAILED", rework.pk))
                    continue
                self.assertEqual((self.auto.state, self.auto.step, self._runs()), ("ACTIVE", "EVALUATE", 3))

    def test_a_task_reserved_for_developers_stays_halted(self, _cli, _bg):
        self._reset("RELEASE_CHECK", "RESERVED")
        Task.objects.filter(pk=self.task.pk).update(is_for_developer=True)
        self._finish(self._start())
        self._act("resume")
        self._halt("RESERVED")

    # -- Sperren vor der Umsetzung, mit den echten Schrittprüfungen --------------------------

    def _locks(self):
        """Name: (Sperre setzen, Sperre lösen, Haltegrund auf dem normalen Weg bis zur Umsetzung)."""
        task, project = Task.objects.filter(pk=self.task.pk), Project.objects.filter(pk=self.project.pk)
        release = ProjectRelease.objects.filter(pk=self.release.pk)
        return {
            "Release geschlossen": (
                lambda: release.update(status="DEPLOYED_PROD"), lambda: release.update(status="PLANNED"), "RELEASE_REQUIRED",
            ),
            "Release entfernt": (
                lambda: task.update(release=None), lambda: task.update(release=self.release), "RELEASE_REQUIRED",
            ),
            "Reserviert": (
                lambda: task.update(is_for_developer=True), lambda: task.update(is_for_developer=False), "RESERVED",
            ),
            "Ohne Repo": (
                lambda: project.update(repo_path=""), lambda: project.update(repo_path="/srv/beispiel"), "NO_REPO",
            ),
        }

    def test_every_lock_of_the_normal_way_also_stops_the_adoption(self, _cli, _bg):
        for name, (lock, unlock, code) in self._locks().items():
            with self.subTest(lock=name, rework=False):
                self._reset("RELEASE_CHECK", "PROFILE")
                lock()
                self._act("resume")
                self._halt(code)
                unlock()
            for step, halt in (
                ("RELEASE_CHECK", "PROFILE"), ("OVERLAP", "OVERLAP_DECISION"), ("START", "START_BLOCKED"),
                ("IMPLEMENT", "RUN_ACTIVE"), ("EVALUATE", "STATUS_CHANGED"), ("SYNC", "CONFLICT"),
                ("PUBLISH", "PUBLISH_FAILED"), ("CI_WAIT", "CI_FAILED"), ("MERGE", "MERGE_READY"),
            ):
                with self.subTest(lock=name, step=step):
                    self._reset(step, halt)
                    before = self.auto.execution_run_id
                    rework = self._start()
                    self._finish(rework)
                    lock()
                    self._act("resume")
                    self._halt(code)
                    self.assertEqual((self.auto.execution_run_id, self._runs()), (before, 2))
                    unlock()
                    self._act("resume")
                    self._advance()
                    self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "SYNC"), self.auto.halt_reason)
                    self.assertEqual((self.auto.execution_run_id, self._runs()), (rework.pk, 2))
                unlock()

    def test_a_task_sent_back_to_refinement_is_not_adopted(self, _cli, _bg):
        for step, halt, code in (
            ("RELEASE_CHECK", "PROFILE", "STATUS"), ("IMPLEMENT", "RUN_ACTIVE", "STATUS_CHANGED"),
            ("EVALUATE", "STATUS_CHANGED", "STATUS_CHANGED"), ("PUBLISH", "PUBLISH_FAILED", "STATUS_CHANGED"),
            ("MERGE", "MERGE_READY", "STATUS_CHANGED"),
        ):
            with self.subTest(step=step):
                self._reset(step, halt)
                self._finish(self._start())
                Task.objects.filter(pk=self.task.pk).update(status="REFINEMENT")
                self._act("resume")
                self._halt(code)
                self.assertEqual(self._runs(), 2)

    def test_a_confirmed_rework_still_counts_after_the_lock_is_gone(self, _cli, _bg):
        self._reset("EVALUATE", "TESTS_FAILED")
        for title in ("Erste", "Zweite"):
            self._finish(self._start(title=title))
        self._act("resume")
        self._unclear("Zweite")
        lock, unlock, code = self._locks()["Release geschlossen"]
        lock()
        self._act("resume")
        self._halt(code)
        unlock()
        self._act("resume")
        self._advance()
        self.assertEqual((self.auto.step, self.auto.execution_run.title), ("SYNC", "Zweite"), self.auto.halt_reason)

    def test_checks_that_only_concern_a_new_run_do_not_stop_the_adoption(self, _cli, _bg):
        """Profil: Es startet kein KI-Lauf. Abhängigkeiten: „In Bearbeitung“ hat sie schon hinter sich, wie sonst auch."""
        TaskLink.objects.create(
            source_task=Task.objects.create(title="Vorher", project=self.project, status="TODO"),
            target_task=self.task, link_type="BLOCKS",
        )
        self.assertTrue(dependency_block_reason(self.task))
        for step, halt in (("RELEASE_CHECK", "PROFILE"), ("OVERLAP", "BLOCKED"), ("START", "START_BLOCKED")):
            with self.subTest(step=step):
                self._reset(step, halt)
                AutomationRun.objects.filter(pk=self.auto.pk).update(profile_id="gibt-es-nicht", only_profile=True)
                self.auto.refresh_from_db()
                rework = self._start()
                self._finish(rework)
                self._act("resume")
                self._advance()
                self.assertEqual((self.auto.step, self.auto.execution_run_id), ("SYNC", rework.pk), self.auto.halt_reason)

    # -- Fortsetzen über den Release-Lauf ---------------------------------------------------

    def _resume_release(self, **fields):
        """„Fortsetzen“ am Release-Lauf, der wegen dieses Task-Laufs hält."""
        ReleaseAutomationRun.objects.all().delete()
        release = ProjectRelease.objects.create(project=self.project, title="R", version=f"1.{ProjectRelease.objects.count()}")
        run = ReleaseAutomationRun.objects.create(
            release=release, state="HALTED", halt_code="TASK", halt_actions=["resume", "cancel"],
            current_task=self.task, current_run=self.auto, triggered_by="po-test",
        )
        with patch.object(release_automation, "_spawn"):
            release_automation.apply_action(run, "resume", actor="po-test", halt_ref=automation.halt_ref(run), **fields)
        self.auto.refresh_from_db()

    def test_release_resume_evaluates_an_unclear_rework_with_an_incident(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        self._finish(self._start(title="Erste"))
        newest = self._start(title="Zweite")
        self._finish(newest, incidents=INCIDENT)
        self._act("continue_without_tests")
        self._unclear("Zweite")
        runs = AgentExecutionRun.objects.count()
        release = self._release(state="ACTIVE")
        self._show(release, "Zweite")
        self._continue(release)
        self._halt("INCIDENT")
        self.assertEqual((self.auto.execution_run_id, AgentExecutionRun.objects.count()), (newest.pk, runs))

    def _release(self, **fields):
        return ReleaseAutomationRun.objects.create(
            release=self.release, current_task=self.task, current_run=self.auto, triggered_by="po-test", **fields,
        )

    def _show(self, release, *texts):
        """Der Release-Lauf geht einen Schritt und zeigt den Halt des Task-Laufs."""
        release_automation.step(release)
        release.refresh_from_db()
        self.assertEqual((release.state, release.halt_code), ("HALTED", "TASK"), release.halt_reason)
        for text in texts:
            self.assertIn(text, release.halt_reason)

    def _continue(self, release, **fields):
        with patch.object(release_automation, "_spawn"):
            release_automation.apply_action(
                release, "resume", actor="po-test", **{"halt_ref": automation.halt_ref(release), **fields},
            )
        release.refresh_from_db()
        self.auto.refresh_from_db()

    def _unclear_with_old_incident(self):
        self._act("continue_without_tests")
        self._finish(self._start(title="Ältere"), incidents=INCIDENT)
        newest = self._start(title="Neueste")
        self._finish(newest)
        self._unclear("Ältere", "Daten gelöscht", "Neueste")
        return newest

    def test_release_resume_confirms_only_a_list_it_has_shown(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        # Der Release-Lauf hält aus eigenem Grund, der Task-Lauf erreicht die Liste danach separat.
        release = self._release(state="HALTED", halt_code="PAUSED", halt_reason="Not-Aus", halt_actions=["resume", "cancel"])
        newest = self._unclear_with_old_incident()
        self._continue(release, profile_id="", only_profile=False)
        self.assertEqual((self.auto.state, self.auto.halt_code), ("HALTED", "REWORK_UNCLEAR"))
        self._show(release, "Ältere", "Daten gelöscht", "Neueste")
        self._continue(release)
        self._advance()
        self.assertEqual((self.auto.state, self.auto.execution_run_id), ("ACTIVE", newest.pk), self.auto.halt_reason)

    ADMIN = {"X-KIKokon-User": "po-test", "X-KIKokon-Role": "ADMIN"}

    def _post(self, url, **payload):
        return self.client.post(
            f"/api/v1/automation/{url}/action", data=payload, content_type="application/json", headers=self.ADMIN,
        )

    def _get(self, url):
        return self.client.get(f"/api/v1/automation/{url}", headers=self.ADMIN).json()

    def test_a_stale_view_of_a_release_halt_is_rejected(self, _cli, _bg):
        """Zwei Personen sehen denselben Halt. Die erste setzt fort, der Lauf hält neu mit der Liste."""
        self._halt("TESTS_FAILED")
        release = self._release(state="ACTIVE")
        self._show(release, "Ran 12 tests")
        url = f"release-runs/{release.pk}"
        seen = self._get(f"releases/{self.release.pk}")["run"]["halt_ref"]
        newest = self._unclear_with_old_incident()
        release.refresh_from_db()
        self._show(release, "Daten gelöscht")
        for action in ("resume", "skip_task", "cancel"):
            response = self._post(url, action=action, halt_ref=seen)
            self.assertEqual(response.status_code, 409, action)
            self.assertIn("Halt hat sich inzwischen geändert", response.json()["detail"])
        release.refresh_from_db()
        self.auto.refresh_from_db()
        self.assertEqual((release.state, self.auto.halt_code), ("HALTED", "REWORK_UNCLEAR"))
        # Ein Aufrufer ohne das Feld kommt weiter, bestätigt die Liste aber nicht.
        with patch.object(release_automation, "_spawn"):
            self.assertEqual(self._post(url, action="resume").status_code, 200)
        self.auto.refresh_from_db()
        self.assertEqual(self.auto.halt_code, "REWORK_UNCLEAR")
        release.refresh_from_db()
        self._show(release, "Daten gelöscht")
        current = self._get(f"releases/{self.release.pk}")["run"]["halt_ref"]
        with patch.object(release_automation, "_spawn"):
            self.assertEqual(self._post(url, action="resume", halt_ref=current).status_code, 200)
        self.auto.refresh_from_db()
        self._advance()
        self.assertEqual((self.auto.state, self.auto.execution_run_id), ("ACTIVE", newest.pk), self.auto.halt_reason)

    def test_a_stale_view_of_a_task_halt_is_rejected(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        for url in (f"runs/{self.auto.pk}", f"overview/TASK/{self.auto.pk}"):
            with self.subTest(url=url):
                seen = self._get(f"runs/{self.auto.pk}")["halt_ref"]
                AutomationRun.objects.filter(pk=self.auto.pk).update(halt_reason="Neu", updated_at=timezone.now() + timedelta(seconds=1))
                for action in ("resume", "cancel"):
                    AutomationRun.objects.filter(pk=self.auto.pk).update(halt_actions=["resume", "cancel"])
                    response = self._post(url, action=action, halt_ref=seen)
                    self.assertEqual(response.status_code, 409)
                    self.assertIn("Halt hat sich inzwischen geändert", response.json()["detail"])
                self.auto.refresh_from_db()
                self.assertEqual(self.auto.state, "HALTED")
        items = self._get("overview")["items"]
        self.assertEqual([item["halt_ref"] for item in items], [automation.halt_ref(self.auto)])
        self.assertEqual(self._post(f"runs/{self.auto.pk}", action="cancel", halt_ref=automation.halt_ref(self.auto)).status_code, 200)

    def test_the_halt_is_checked_again_when_the_state_changes(self, _cli, _bg):
        """Der Halt ändert sich zwischen dem Laden und dem Schreiben."""
        self._halt("TESTS_FAILED")
        release = self._release(state="ACTIVE")
        self._show(release)
        for run, service in ((self.auto, automation), (release, release_automation)):
            for action in ("resume", "cancel"):
                with self.subTest(run=type(run).__name__, action=action):
                    type(run).objects.filter(pk=run.pk).update(halt_actions=["resume", "cancel"])
                    stale = type(run).objects.get(pk=run.pk)
                    type(run).objects.filter(pk=run.pk).update(updated_at=stale.updated_at + timedelta(seconds=1))
                    with self.assertRaises(automation.AutomationError):
                        service.apply_action(stale, action, actor="po-test", halt_ref=automation.halt_ref(stale))
                    self.assertEqual(type(run).objects.get(pk=run.pk).state, "HALTED")

    def test_halt_actions_table(self, _cli, _bg):
        release = self._release(state="ACTIVE")
        for action in ("resume", "retry_run", "skip_task", "cancel", "merge", "merge_profile", "resume_profile"):
            for with_ref in (False, True):
                for changed in (False, True):
                    with self.subTest(action=action, with_ref=with_ref, changed=changed), \
                            patch.object(router, "merge_approved_pull_request") as merge, \
                            patch.object(automation, "validate_profile", return_value=("po-test", "po-test", None)), \
                            patch.object(release_automation, "_spawn"):
                        skip = action == "skip_task"
                        service = release_automation if skip else automation
                        source = release if skip else self.auto
                        rows = type(source).objects.filter(pk=source.pk)
                        merging = action.startswith("merge")
                        command = action.removesuffix("_profile")
                        rows.update(
                            state="HALTED", halt_code="MERGE_READY" if merging else "TASK" if skip else "TESTS_FAILED",
                            halt_actions=[command], profile_id="", context={}, history=[],
                            **({"current_task": self.task} if skip else {"step": "MERGE" if merging else "EVALUATE"}),
                        )
                        run = rows.get()
                        ref = automation.halt_ref(run) if with_ref else ""
                        if changed:
                            rows.update(updated_at=run.updated_at + timedelta(seconds=1), context={"changed": True})
                        before = rows.values().get()

                        def act():
                            return service.apply_action(
                                run, command, actor="po-test", halt_ref=ref,
                                profile_id="po-test" if action.endswith("_profile") else None,
                            )

                        if changed:
                            with self.assertRaises(automation.AutomationError):
                                act()
                            self.assertEqual(rows.values().get(), before)
                        else:
                            act()
                            current = rows.get()
                            if action.endswith("_profile"):
                                self.assertEqual(current.profile_id, "po-test")
                            if skip:
                                self.assertIn(str(self.task.pk), current.context["skipped"])
                            if not merging:
                                self.assertEqual(current.state, "CANCELLED" if action == "cancel" else "ACTIVE")
                        self.assertEqual(merge.called, merging and not changed)

    def test_tied_reworks(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        green, failed = sorted((self._start(), self._start()), key=lambda item: item.pk, reverse=True)
        self._finish(green, title="Grün")
        self._finish(failed, title="Fehler", status="FAILED")
        AgentExecutionRun.objects.filter(pk=failed.pk).update(created_at=green.created_at)
        self._act("continue_without_tests")
        self._unclear("Grün", "Fehler")
        self.assertNotIn("neuester Lauf", self.auto.halt_reason)
        self._act("resume")
        self._halt("RUN_FAILED")
        self.assertEqual(self.auto.execution_run_id, failed.pk)

    def test_retry_without_reference(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        for title in ("Eins", "Zwei"):
            self._finish(self._start(title=title))
        self._act("continue_without_tests")
        self._unclear("Eins", "Zwei")
        self.assertEqual(self._post(f"runs/{self.auto.pk}", action="retry_run").status_code, 200)
        self.auto.refresh_from_db()
        self.assertFalse(self.auto.context.get("replaced_reworks"))
        self._unclear("Eins", "Zwei")

    def test_without_the_reference_no_action_settles_the_list(self, _cli, _bg):
        for action in ("resume", "retry_run"):
            with self.subTest(action=action):
                AgentExecutionRun.objects.filter(task=self.task).exclude(pk=self.first.pk).delete()
                AutomationRun.objects.filter(pk=self.auto.pk).update(
                    state="ACTIVE", step="EVALUATE", execution_run=self.first, context={},
                )
                self._halt("TESTS_FAILED")
                self._unclear_with_old_incident()
                runs = AgentExecutionRun.objects.count()
                self.assertEqual(self._post(f"runs/{self.auto.pk}", action=action).status_code, 200)
                self.auto.refresh_from_db()
                self._unclear("Daten gelöscht")
                self.assertEqual(AgentExecutionRun.objects.count(), runs)

    def test_a_rework_created_at_the_same_instant_counts_by_its_assignment(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        self.first.refresh_from_db()
        unassigned = self._start(title="Ohne Zuordnung")
        rework = self._start(title="Nachbesserung")
        AgentExecutionRun.objects.filter(pk=unassigned.pk).update(resume_context={"timeout_sec": 600, "implementation_run": True})
        AgentExecutionRun.objects.filter(pk__in=(unassigned.pk, rework.pk)).update(created_at=self.first.created_at)
        for run in (unassigned, rework):
            self._finish(run)
        self._act("continue_without_tests")
        self._advance()
        self.assertEqual((self.auto.state, self.auto.execution_run_id), ("ACTIVE", rework.pk), self.auto.halt_reason)

    @patch.object(automation, "_wake_concept_runs")  # Der Klick kommt, bevor der Release-Lauf aufgewacht ist.
    def test_release_resume_shows_a_list_that_changed_since(self, _wake, _cli, _bg):
        self._halt("TESTS_FAILED")
        release = self._release(state="ACTIVE")
        self._show(release, "Ran 12 tests")  # zeigt den ersten Halt, nicht die Liste
        self._unclear_with_old_incident()
        self._continue(release)
        self.assertEqual(self.auto.halt_code, "REWORK_UNCLEAR")
        self._show(release, "Daten gelöscht")
        # Am Task-Lauf bestätigt, dann kommt ein weiterer Lauf dazu: Das ist eine neue Liste.
        self._act("resume")
        self._finish(self._start(title="Noch neuer"), incidents=INCIDENT)
        self._unclear("Noch neuer")
        self._continue(release)
        self.assertEqual(self.auto.halt_code, "REWORK_UNCLEAR")
        self._show(release, "Noch neuer")

    def test_release_resume_evaluates_a_rework_instead_of_replacing_it(self, _cli, _bg):
        for step, code in halts("n"):
            if code == "REWORK_UNCLEAR":
                continue  # eigener Test
            actions = ["retry_run", *(["resume"] if (step, code) in set(halts("r")) else [])]
            for fields, outcome in (({}, ("ACTIVE", "")), ({"incidents": INCIDENT}, ("HALTED", "INCIDENT"))):
                with self.subTest(code=code, outcome=outcome):
                    self._reset(step, code)
                    AutomationRun.objects.filter(pk=self.auto.pk).update(halt_actions=[*actions, "cancel"])
                    self.auto.refresh_from_db()
                    rework = self._start()
                    self._finish(rework, **fields)
                    self._resume_release()
                    self._advance()
                    self.assertEqual((self.auto.state, self.auto.halt_code), outcome, self.auto.halt_reason)
                    self.assertEqual(self.auto.execution_run_id, rework.pk)
                    self.assertEqual(AgentExecutionRun.objects.filter(task=self.task).count(), 2)

    def test_release_resume_waits_for_a_running_rework(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        rework = self._start()
        self._resume_release()
        self.assertEqual(self._advance(), automation.WAIT)
        self.assertEqual((self.auto.step, self.auto.execution_run_id), ("EVALUATE", rework.pk))

    def test_release_resume_without_a_rework_still_starts_a_new_attempt(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        self._resume_release()
        self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "IMPLEMENT"))
        self.assertIn("extra_instruction", self.auto.context)

    # -- Halte nach der Auswertung ----------------------------------------------------------

    def test_rework_is_evaluated_after_a_halt_in_any_later_step(self, _cli, _bg):
        stale = {
            "synced": True, "build_check": "x", "ci_failure": {"sha": "a"}, "secret_scan": {"state": "current"},
            "pending_reapprove": {"expected_sha": "a"}, "published_head": "a", "sync_published_head": "a",
            "accept_no_tests": True, "check_worktree_before_ci": "CI_FAILED",
        }
        cases = (
            ("PUBLISH", "SECRET_FOUND"), ("PUBLISH", "PUBLISH_FAILED"), ("CI_WAIT", "VERIFY_FAILED"),
            ("CI_WAIT", "CI_FAILED"), ("MERGE", "MERGE_READY"),
        )
        for step, code in cases:
            for fields, expected in (({"test_evidence": RED}, "TESTS_FAILED"), ({"incidents": INCIDENT}, "INCIDENT")):
                with self.subTest(step=step, code=code, expected=expected):
                    AutomationRun.objects.filter(pk=self.auto.pk).update(execution_run=self.first)
                    AgentExecutionRun.objects.filter(task=self.task).exclude(pk=self.first.pk).delete()
                    self._halt_at(step, code, **stale)
                    self._finish(self._start(), **fields)
                    Task.objects.filter(pk=self.task.pk).update(
                        status="IN_PROGRESS" if step == "PUBLISH" else "APPROVED",
                    )
                    with patch.dict(automation.STEP_FUNCTIONS, dict.fromkeys(
                        ("PUBLISH", "CI_WAIT", "MERGE"), lambda *_: self.fail("Ohne Auswertung weitergemacht"),
                    )):
                        self._act("resume")
                        self._halt(expected)
                    left = set(self.auto.context) & {*stale, "restart_verify", "recheck_merge_worktree"}
                    self.assertEqual(left, set())
                    self.task.refresh_from_db()
                    self.assertEqual(self.task.status, "IN_PROGRESS")

    def test_merge_waits_for_the_evaluation_of_a_rework(self, _cli, _bg):
        AutomationRun.objects.filter(pk=self.auto.pk).update(
            state="HALTED", step="MERGE", halt_code="MERGE_READY", halt_actions=["merge", "resume", "cancel"],
        )
        self.auto.refresh_from_db()
        self._finish(self._start(), test_evidence=RED)
        with patch("apps.ai_assistant.router.merge_approved_pull_request") as merge:
            self._act("merge")
        merge.assert_not_called()
        self.assertEqual((self.auto.state, self.auto.halt_code), ("HALTED", "MERGE_BLOCKED"))
        self.assertIn("Nachbesserung", self.auto.halt_reason)
        self._act("resume")
        self._halt("TESTS_FAILED")

    # -- Was als Nachbesserung zählt --------------------------------------------------------

    NO_REPO_CONTEXT = {"use_repo_context": False, "cwd": None, "repo_override": None}

    def _work(self, run):
        """Lässt den Worker-Thread mit echter Startlogik laufen, nur Netz und Freigabeprüfung sind ersetzt."""
        args, kwargs = router.worker_queue.start_parameters(run.queue_entry)
        worktree = {"supported": True, "worktree_path": "/srv/beispiel/work"}

        def execute(*_args, on_job_started, **_kwargs):
            on_job_started(run.pk.hex, None)
            return {"success": True, "output": "OK"}

        with patch.object(router.TaskWorktreeService, "prepare_worktree", return_value=worktree), \
                patch.object(router.TaskWorktreeService, "sync_branch", return_value={"success": True, "conflict": True}), \
                patch.object(router, "close_old_connections"), \
                patch.object(router, "_ensure_task_ready_for_ai_implementation"), \
                patch.object(router.WorkerService, "execute_cli", side_effect=execute) as cli:
            router._run_worker_async(run.pk, *args, **kwargs)
        cli.assert_called_once()
        run.refresh_from_db()
        self.assertIn("write_run", run.resume_context, run.summary)
        return run

    def _stages(self, make):
        """Derselbe Lauf wartend und gestartet, jeweils mit heutigem Kontext und mit dem von vor TW-772."""
        for stage in ("wartet", "gestartet", "wartet, alt", "gestartet, alt"):
            run = make()
            if stage.startswith("gestartet"):
                self._work(run)
                WorkerQueueEntry.objects.filter(run=run).delete()
            if stage.endswith("alt"):
                run.resume_context = {
                    key: value for key, value in run.resume_context.items()
                    if key not in ("implementation_run", "rework_of")
                }
                run.save(update_fields=["resume_context"])
            yield stage, AgentExecutionRun.objects.get(pk=run.pk)
            run.delete()

    def test_only_runs_that_implement_the_task_in_its_repository_count(self, _cli, _bg):
        def sync():
            with patch("apps.ai_assistant.router.run_in_background"):
                return start_sync_run(self.task, "/srv/beispiel", "main", cli="claude")[0]

        implementation = {
            "Umsetzung": (lambda: self._start(), True),
            "Ohne Repo-Kontext": (lambda: self._start(**self.NO_REPO_CONTEXT), False),
            "Ohne Repo-Pfad": (lambda: self._start(cwd=None, repo_override=None), False),
            "Ohne Worktree": (lambda: self._start(use_isolated_worktree=False), False),
            "Nur lesend": (lambda: self._start(use_isolated_worktree=False, read_only_refinement=True), False),
            "Überschneidungsanalyse": (lambda: self._start(post_process="touch_surface"), False),
            "Ticket-Analyse": (lambda: self._start(
                use_isolated_worktree=False, post_process="servicedesk_ticket", read_only_refinement=True), False),
            "Abgleich": (sync, False),
        }
        check = {
            "Prüfaufgabe": (lambda: self._start(use_isolated_worktree=False), True),
            "Prüfaufgabe ohne Repo-Kontext": (
                lambda: self._start(use_isolated_worktree=False, **self.NO_REPO_CONTEXT), False),
            "Prüfaufgabe, Überschneidungsanalyse": (
                lambda: self._start(use_isolated_worktree=False, post_process="touch_surface"), False),
        }
        for kind, table in (("UMSETZUNG", implementation), ("PRUEFUNG", check)):
            Task.objects.filter(pk=self.task.pk).update(task_kind=kind)
            self.task.refresh_from_db()
            for name, (make, expected) in table.items():
                for stage, run in self._stages(make):
                    with self.subTest(run=name, stage=stage):
                        self.assertEqual(automation._is_implementation(run), expected, run.resume_context)

    def test_side_runs_logged_at_the_task_never_count(self, _cli, _bg):
        """Audit, YAML-Generierung und Kommentar-Dialog stehen nur im Protokoll. Ein Prüflauf nennt sich selbst."""
        for name, fields in (
            ("Audit", {"skill_used": "verification-audit", "steps": [{"step_type": "AUDIT", "detail": "Urteil: APPROVED"}]}),
            ("YAML", {"steps": [{"step_type": "VALIDATION", "detail": "ok"}]}),
            ("Kommentar", {"steps": [{"step_type": "CONTEXT_LOAD", "detail": "Anfrage"}]}),
            ("Prüflauf", {"resume_context": {"timeout_sec": 600, "implementation_run": False}}),
        ):
            with self.subTest(name=name):
                run = AgentExecutionRun.objects.create(task=self.task, title=name, status="FAILED", **fields)
                self.assertFalse(automation._is_implementation(run))

    def test_a_run_with_the_default_options_of_the_api_is_no_rework(self, _cli, _bg):
        """„use_repo_context“ ist dort aus, „use_isolated_worktree“ an. Der Worker öffnet dann kein Repository."""
        self._halt("TESTS_FAILED")
        response = self.client.post("/api/v1/ai/worker/execute", data={
            "cli": "claude", "prompt": "Erkläre die Aufgabe", "task_id": str(self.task.pk), "async_mode": True,
        }, content_type="application/json")
        self.assertTrue(response.json()["success"], response.content)
        side = AgentExecutionRun.objects.get(pk=response.json()["run_id"])
        self.assertNotIn("rework_of", side.resume_context)
        self._finish(side, status="FAILED", summary="Kaputt")
        self._act("continue_without_tests")
        self._advance()
        self.assertEqual((self.auto.state, self.auto.step), ("ACTIVE", "SYNC"), self.auto.halt_reason)
        self.assertEqual(self.auto.execution_run_id, self.first.pk)

    # -- Läufe aus der Zeit vor dem Update --------------------------------------------------

    def _legacy(self, run, **context):
        """Vor TW-772 stand bis zum Start durch den Worker nur das Zeitlimit im Kontext."""
        AgentExecutionRun.objects.filter(pk=run.pk).update(resume_context={"timeout_sec": 600, **context})
        return run

    def test_runs_from_before_the_update_need_a_decision(self, _cli, _bg):
        for name, fields in (("wartend", None), ("gescheitert", {"status": "FAILED"}), ("fertig", {})):
            with self.subTest(name=name):
                AutomationRun.objects.filter(pk=self.auto.pk).update(
                    state="ACTIVE", step="EVALUATE", execution_run=self.first, context={},
                )
                AgentExecutionRun.objects.filter(task=self.task).exclude(pk=self.first.pk).delete()
                self._halt("TESTS_FAILED")
                run = self._legacy(self._start(title="Altbestand"), **({"write_run": True} if fields == {} else {}))
                if fields is not None:
                    self._finish(run, **fields)
                self._act("continue_without_tests")
                self._unclear("Altbestand")
                self._act("resume")
                self._advance()
                self.assertEqual(self.auto.execution_run_id, run.pk)

    def test_other_runs_from_before_the_update_are_ignored(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        with patch("apps.ai_assistant.router.run_in_background"):
            sync, _ = start_sync_run(self.task, "/srv/beispiel", "main", cli="claude")
        self._legacy(sync)
        waiting = self._legacy(self._start(post_process="touch_surface"))
        finished = self._legacy(self._start(use_isolated_worktree=False))
        for run in (sync, finished):
            self._finish(run)
        self._act("continue_without_tests")
        self._advance()
        self.assertEqual((self.auto.execution_run_id, self.auto.step), (self.first.pk, "SYNC"))
        self.assertEqual(AgentExecutionRun.objects.get(pk=waiting.pk).status, "PENDING")

    def test_started_check_task_rework_from_before_the_update_needs_a_decision(self, _cli, _bg):
        # Eine Prüfaufgabe läuft ohne Worktree. Ihr alter Kontext sah deshalb nie nach einer Umsetzung aus.
        Task.objects.filter(pk=self.task.pk).update(task_kind="PRUEFUNG")
        self.task.refresh_from_db()
        cases = (
            ("läuft", None), ("gescheitert", {"status": "FAILED"}), ("Zwischenfall", {"incidents": INCIDENT}),
        )
        for name, fields in cases:
            with self.subTest(name=name):
                AgentExecutionRun.objects.filter(task=self.task).exclude(pk=self.first.pk).delete()
                AgentExecutionRun.objects.filter(pk=self.first.pk).update(incidents_acknowledged_at=None)
                AutomationRun.objects.filter(pk=self.auto.pk).update(
                    state="ACTIVE", step="EVALUATE", execution_run=self.first, context={},
                )
                self._finish(self.first, incidents=INCIDENT)
                self._halt("INCIDENT")
                run = self._legacy(
                    self._start(title="Altbestand", use_isolated_worktree=False), write_run=False, post_process=None,
                )
                if fields is not None:
                    self._finish(run, **fields)
                    run.queue_entry.delete()  # Mit dem Ende des Laufs verschwinden auch die Startparameter.
                self._act("acknowledge_incident")
                self._unclear("Altbestand")

    def test_started_side_runs_of_a_check_task_from_before_the_update_are_ignored(self, _cli, _bg):
        Task.objects.filter(pk=self.task.pk).update(task_kind="PRUEFUNG")
        self.task.refresh_from_db()
        self._halt_at("SYNC", "WORKER")
        side = self._legacy(
            self._start(use_isolated_worktree=False, post_process="touch_surface"),
            write_run=False, post_process="touch_surface",
        )
        self._finish(side)
        side.queue_entry.delete()
        reading = self._legacy(
            self._start(use_isolated_worktree=False, read_only_refinement=True), write_run=False, post_process=None,
        )
        self.assertFalse(automation._is_implementation(reading))
        reading.delete()
        self._act("resume")
        self._advance()
        self.assertEqual((self.auto.state, self.auto.execution_run_id), ("ACTIVE", self.first.pk))

    def test_unconfirmed_start_from_before_the_update_needs_a_decision(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        run = self._legacy(self._start(title="Nie bestätigt"), write_run=False, post_process=None)
        self._finish(run, status="FAILED")
        run.queue_entry.delete()
        self._act("continue_without_tests")
        self._unclear("Nie bestätigt")

    def _first_report_red(self):
        AgentExecutionRun.objects.filter(task=self.task).exclude(pk=self.first.pk).delete()
        AutomationRun.objects.filter(pk=self.auto.pk).update(
            state="ACTIVE", step="EVALUATE", execution_run=self.first, context={},
        )
        self._halt("TESTS_FAILED")

    def test_runs_from_before_the_update_that_never_reached_a_worker_are_ignored(self, _cli, _bg):
        """Ohne Worktree, Worker-Job und Startkontext kann der Lauf nichts geändert haben, auch nicht „Worktree: ja“."""
        for status in ("FAILED", "CANCELLED"):
            for name, options in (("API-Standard", self.NO_REPO_CONTEXT), ("Umsetzung", {})):
                with self.subTest(status=status, name=name):
                    self._first_report_red()
                    run = self._legacy(self._start(**options))
                    self.assertIn("Worktree: ja", run.steps[0]["detail"])
                    self._finish(run, status=status, test_evidence="", worktree_has_changes=None)
                    run.queue_entry.delete()
                    self._act("continue_without_tests")
                    self._advance()
                    self.assertEqual(
                        (self.auto.state, self.auto.step, self.auto.execution_run_id), ("ACTIVE", "SYNC", self.first.pk),
                        self.auto.halt_reason,
                    )

    def test_runs_from_before_the_update_with_a_trace_on_the_worker_need_a_decision(self, _cli, _bg):
        for name, trace in (
            ("Worker-Job", {"worker_job_id": "job-test"}), ("Worktree", {"worktree_path": "/srv/beispiel/work"}),
            ("Zwischenfall", {"incidents": INCIDENT}), ("Erfolg", {"status": "SUCCESS"}),
        ):
            with self.subTest(name=name):
                self._first_report_red()
                run = self._legacy(self._start(title="Altbestand"))
                self._finish(run, **{"status": "FAILED", **trace})
                run.queue_entry.delete()
                self._act("continue_without_tests")
                self._unclear("Altbestand")

    def test_assignment_survives_the_start_on_the_worker(self, _cli, _bg):
        self._halt("TESTS_FAILED")
        with patch("apps.ai_assistant.router.run_in_background") as background:
            run = start_background_cli_run(
                task=self.task, cli="claude", prompt="Bitte umsetzen", timeout_sec=600, auto_wake=False,
                use_repo_context=True, use_isolated_worktree=True, cwd="/srv/beispiel",
                repo_override="/srv/beispiel", actor="po-test",
            )
        expected = run.resume_context["rework_of"]
        self.assertEqual(expected["automation"], str(self.auto.pk))
        self.assertEqual((expected["execution_run"], expected["halt"]), (str(self.first.pk), "TESTS_FAILED"))
        fn, *args = background.call_args.args
        worktree = {"supported": True, "worktree_path": "/srv/beispiel/work"}
        with patch.object(router.TaskWorktreeService, "prepare_worktree", return_value=worktree), \
                patch.object(router, "close_old_connections"), \
                patch.object(router, "_ensure_task_ready_for_ai_implementation"), \
                patch.object(router.WorkerService, "execute_cli", return_value={"success": True, "output": "OK"}):
            fn(*args, **background.call_args.kwargs)
        run.refresh_from_db()
        self.assertIn("write_run", run.resume_context, run.summary)
        self.assertEqual(run.resume_context["rework_of"], expected)


@skipUnless(connection.vendor == "sqlite", "eigene Datenbankdatei")
@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class ConcurrentReworkTests(SQLiteFileSetup, TransactionTestCase):
    """Nachbesserung und Zustimmung kommen gleichzeitig, jeweils über eine eigene Datenbankverbindung."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(automation, "run_in_background"))
        SystemSettings.get_solo()
        project = Project.objects.create(name="Beispiel", repo_path="/srv/beispiel")
        self.task = Task.objects.create(
            title="Filter", project=project, status="IN_PROGRESS",
            release=ProjectRelease.objects.create(project=project, title="Offen", version="0.1"),
        )
        self.first = self.rework()
        AgentExecutionRun.objects.filter(pk=self.first.pk).update(status="SUCCESS", test_evidence=RED)
        self.auto = AutomationRun.objects.create(
            task=self.task, state="ACTIVE", step="EVALUATE", execution_run=self.first, triggered_by="po-test",
        )
        automation.advance(self.auto.pk)
        self.auto.refresh_from_db()
        self.assertEqual(self.auto.halt_code, "TESTS_FAILED")

    def rework(self):
        return self.enqueue("Umsetzen", task=self.task, use_repo_context=True, use_isolated_worktree=True,
                            repo_override="/srv/beispiel")

    def elsewhere(self, operation):
        """Führt operation in einem eigenen Thread mit eigener Verbindung zur selben Datei aus."""
        db = connections["default"]

        def execute():
            connections["default"] = db.copy()
            try:
                return operation()
            finally:
                connections["default"].close()

        with ThreadPoolExecutor(1) as pool:
            return pool.submit(execute).result(timeout=20)

    def during(self, matches, operation):
        """Lässt operation genau vor dem ersten passenden Schreibbefehl der eigenen Verbindung laufen."""
        done = []

        def interrupt(execute, sql, params, many, context):
            if not done and matches(sql):
                done.append(None)
                done[0] = self.elsewhere(operation)
            return execute(sql, params, many, context)

        return done, connection.execute_wrapper(interrupt)

    @staticmethod
    def saves_automation(sql):
        return sql.startswith("UPDATE") and "ai_assistant_automationrun" in sql

    def advance(self):
        published = []
        with patch.dict(automation.STEP_FUNCTIONS, {
            "SYNC": lambda run, _task: automation._goto(run, "PUBLISH"),
            "PUBLISH": lambda run, _task: published.append(run.execution_run_id) or automation.WAIT,
        }):
            outcome = automation.advance(self.auto.pk)
        self.auto.refresh_from_db()
        return outcome, published

    def test_consent_does_not_cover_a_run_started_during_the_click(self):
        done, competing = self.during(self.saves_automation, self.rework)
        with competing:
            automation.apply_action(self.auto, "continue_without_tests", actor="po-test")
        outcome, published = self.advance()
        self.assertEqual((outcome, published), (automation.WAIT, []))
        self.assertEqual((self.auto.step, self.auto.execution_run_id), ("EVALUATE", done[0].pk))
        AgentExecutionRun.objects.filter(pk=done[0].pk).update(status="SUCCESS", test_evidence=RED)
        self.assertEqual(self.advance(), (automation.STOP, []))
        self.assertEqual(self.auto.halt_code, "TESTS_FAILED")

    def test_run_started_during_the_evaluation_stops_the_publication(self):
        automation.apply_action(self.auto, "continue_without_tests", actor="po-test")
        done, competing = self.during(self.saves_automation, self.rework)
        with competing:
            outcome, published = self.advance()
        self.assertTrue(done)
        self.assertEqual((outcome, published), (automation.STOP, []))
        self.assertEqual(self.auto.halt_code, "REWORK_UNCLEAR")
