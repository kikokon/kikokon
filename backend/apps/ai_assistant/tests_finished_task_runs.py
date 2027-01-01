"""TW-596: Angehaltene Task-Automatikläufe erledigter Tasks beenden und nicht als parallele Läufe zählen."""
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from config.test_client import ApiReader
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.cicd.services_forgejo import mark_pr_merged
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease
from apps.projects.services_release_deploy import close_release_tasks, mark_release_tasks_done
from apps.tasks.models import Task

PO = {"HTTP_X_KIKOKON_ROLE": "PRODUCT_OWNER", "HTTP_X_KIKOKON_USER": "po-test"}


@patch("apps.ai_assistant.automation.resume_orphaned_automation_runs", return_value=0)
@patch("apps.ai_assistant.automation.run_in_background")
class FinishedTaskAutomationRunTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Testprojekt", repo_path="/repos/test-app")
        self.app = Application.objects.create(name="Test-App", repo_path="/repos/test-app")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        self.release = ProjectRelease.objects.create(
            project=self.project, application=self.app, version="v1.0", title="Release 1",
        )
        self.task = Task.objects.create(
            title="Erledigter Kandidat",
            project=self.project,
            application=self.app,
            release=self.release,
            status="IN_PROGRESS",
        )
        self.other_task = Task.objects.create(
            title="Neuer Task",
            project=self.project,
            application=self.app,
            release=self.release,
            status="TODO",
        )

    def _update_task(self, task, **payload):
        return self.client.put(
            f"/api/v1/tasks/{task.id}",
            payload,
            content_type="application/json",
            **PO,
        )

    def _overview(self):
        res = self.client.get("/api/v1/automation/overview", role="PRODUCT_OWNER")
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def _start_task_automation(self, task, **payload):
        return self.client.post(
            f"/api/v1/automation/tasks/{task.id}/start",
            payload,
            content_type="application/json",
            **PO,
        )

    def test_halted_run_finishes_when_task_status_changes_via_update_task(self, _bg, _resume):
        for target_status in ("DONE", "CLOSED", "WONT_DO"):
            with self.subTest(target_status=target_status):
                task = Task.objects.create(
                    title=f"Task -> {target_status}",
                    project=self.project,
                    application=self.app,
                    release=self.release,
                    status="REVIEW",
                )
                run = AutomationRun.objects.create(
                    task=task,
                    state="HALTED",
                    step="CI_WAIT",
                    halt_code="CI_FAILED",
                    halt_reason="CI fehlgeschlagen",
                    halt_actions=["resume", "cancel"],
                )
                before = self._overview()
                self.assertEqual(before["total"], 1)
                self.assertEqual(before["counts"]["HALTED"], 1)

                with patch("apps.notifications.service.halt_ended") as halt_ended:
                    res = self._update_task(task, status=target_status)
                self.assertEqual(res.status_code, 200, res.content)

                run.refresh_from_db()
                self.assertEqual(run.state, "DONE")
                self.assertEqual(run.halt_code, "")
                self.assertEqual(run.halt_reason, "")
                self.assertEqual(run.halt_actions, [])
                self.assertIsNotNone(run.finished_at)
                self.assertTrue(run.history)
                self.assertEqual(run.history[-1]["kind"], "DONE")
                self.assertIn("Task erledigt, Lauf beendet", run.history[-1]["note"])
                halt_ended.assert_called_once()

                after = self._overview()
                self.assertEqual(after["total"], 0)
                self.assertEqual(after["counts"]["HALTED"], 0)

    def test_halted_run_finishes_on_release_completion_and_pr_merge(self, _bg, _resume):
        # 1. mark_release_tasks_done (bulk update -> DONE)
        t_done = Task.objects.create(
            title="Release-Done",
            project=self.project,
            application=self.app,
            release=self.release,
            status="REVIEW",
            forgejo_pr_number=10,
            forgejo_pr_merged=True,
        )
        run_done = AutomationRun.objects.create(
            task=t_done, state="HALTED", step="PUBLISH", halt_code="ERROR", halt_reason="Alt", halt_actions=["resume"],
        )
        changed = mark_release_tasks_done(self.release, timezone.now(), is_prod=False)
        self.assertEqual(changed, 1)
        run_done.refresh_from_db()
        self.assertEqual(run_done.state, "DONE")
        self.assertIn("Task erledigt, Lauf beendet", run_done.history[-1]["note"])

        # 2. close_release_tasks (save -> CLOSED)
        t_close = Task.objects.create(
            title="Release-Close",
            project=self.project,
            application=self.app,
            release=self.release,
            status="APPROVED",
            forgejo_pr_number=11,
            forgejo_pr_merged=True,
        )
        run_close = AutomationRun.objects.create(
            task=t_close, state="HALTED", step="EVALUATE", halt_code="RUN_WARNING", halt_reason="Alt", halt_actions=["resume"],
        )
        closed_count, _skipped = close_release_tasks(self.release, timezone.now())
        self.assertGreaterEqual(closed_count, 1)
        run_close.refresh_from_db()
        self.assertEqual(run_close.state, "DONE")
        self.assertIn("Task erledigt, Lauf beendet", run_close.history[-1]["note"])

        # 3. mark_pr_merged beendet auch angehaltene Läufe vor CI_WAIT/MERGE
        t_merge = Task.objects.create(
            title="Merge-Task",
            project=self.project,
            application=self.app,
            release=self.release,
            status="REVIEW",
            forgejo_pr_number=12,
            forgejo_pr_merged=False,
        )
        run_merge = AutomationRun.objects.create(
            task=t_merge, state="HALTED", step="PUBLISH", halt_code="ERROR", halt_reason="Push hing", halt_actions=["resume"],
        )
        self.assertTrue(mark_pr_merged(t_merge))
        run_merge.refresh_from_db()
        self.assertEqual(run_merge.state, "DONE")

    def test_active_run_is_not_hard_aborted_but_finishes_after_current_step(self, _bg, _resume):
        run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="EVALUATE")

        # Statuswechsel auf DONE bricht den ACTIVE-Lauf nicht hart ab
        res = self._update_task(self.task, status="DONE")
        self.assertEqual(res.status_code, 200, res.content)
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")

        # Beim nächsten Schritt beendet sich der Lauf sauber selbst
        loaded = AutomationRun.objects.select_related("task__project").get(pk=run.pk)
        outcome = automation.step(loaded)
        self.assertEqual(outcome, automation.STOP)
        run.refresh_from_db()
        self.assertEqual(run.state, "DONE")
        self.assertIsNotNone(run.finished_at)
        self.assertIn("Task erledigt, Lauf beendet", run.history[-1]["note"])

    def test_active_run_finishes_cleanly_if_task_completes_during_running_step(self, _bg, _resume):
        run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="EVALUATE")

        def fake_step(current_run, current_task):
            # Während der Schritt läuft, wird der Task erledigt und der Schritt würde anhalten
            Task.objects.filter(pk=current_task.pk).update(status="CLOSED")
            return automation._halt(current_run, "RUN_WARNING", "Warnung", ["resume"])

        loaded = AutomationRun.objects.select_related("task__project").get(pk=run.pk)
        with patch.dict(automation.STEP_FUNCTIONS, {"EVALUATE": fake_step}):
            outcome = automation.step(loaded)
        self.assertEqual(outcome, automation.STOP)
        run.refresh_from_db()
        self.assertEqual(run.state, "DONE")
        self.assertIn("Task erledigt, Lauf beendet", run.history[-1]["note"])

    def test_parallel_run_check_ignores_legacy_halted_runs_of_finished_tasks_but_warns_for_real_open_runs(
        self, _bg, _resume
    ):
        # Altbestand simulieren: Task direkt in der DB auf DONE/CLOSED/WONT_DO, Lauf bleibt HALTED
        for finished_status in ("DONE", "CLOSED", "WONT_DO"):
            legacy_task = Task.objects.create(
                title=f"Altlast {finished_status}",
                project=self.project,
                application=self.app,
                release=self.release,
                status="IN_PROGRESS",
            )
            AutomationRun.objects.create(
                task=legacy_task,
                state="HALTED",
                step="CI_WAIT",
                halt_code="CI_FAILED",
                halt_reason="Altlast",
            )
            Task.objects.filter(pk=legacy_task.pk).update(status=finished_status)

        # Kein echter offener Lauf: keine Warnung, Start gelingt ohne confirm_parallel
        state_res = self.client.get(f"/api/v1/automation/tasks/{self.other_task.id}", role="PRODUCT_OWNER")
        self.assertEqual(state_res.status_code, 200)
        self.assertEqual(state_res.json()["parallel_runs"], [])

        start_res = self._start_task_automation(self.other_task)
        self.assertEqual(start_res.status_code, 200, start_res.content)
        AutomationRun.objects.filter(task=self.other_task).delete()

        # Ein echter angehaltener Lauf eines noch offenen Tasks löst weiterhin 409 aus
        real_open_run = AutomationRun.objects.create(
            task=self.task,
            state="HALTED",
            step="MERGE",
            halt_code="MERGE_READY",
            halt_reason="Wartet auf Merge",
        )
        warn_res = self._start_task_automation(self.other_task)
        self.assertEqual(warn_res.status_code, 409, warn_res.content)
        body = warn_res.json()
        self.assertEqual(body["code"], "PARALLEL_AUTOMATION_RUN")
        self.assertEqual([r["id"] for r in body["parallel_runs"]], [str(real_open_run.id)])


class FinishHaltedRunsMigrationTests(TestCase):
    def test_migration_finishes_only_halted_runs_of_finished_tasks_and_is_idempotent(self):
        project = Project.objects.create(name="Migrationsprojekt", repo_path="/repos/mig")

        def make_run(status, run_state, halt_code="CI_FAILED"):
            task = Task.objects.create(title=f"{status}/{run_state}", project=project, status="IN_PROGRESS")
            run = AutomationRun.objects.create(
                task=task,
                state=run_state,
                step="CI_WAIT",
                halt_code=halt_code if run_state == "HALTED" else "",
                halt_reason="Halt" if run_state == "HALTED" else "",
                halt_actions=["resume", "cancel"] if run_state == "HALTED" else [],
                history=[{"at": "2026-12-08T10:00:00+00:00", "step": "CI_WAIT", "kind": "HALT", "note": "Halt"}],
            )
            Task.objects.filter(pk=task.pk).update(status=status)
            return run

        done_halted = make_run("DONE", "HALTED")
        closed_halted = make_run("CLOSED", "HALTED")
        wont_do_halted = make_run("WONT_DO", "HALTED")
        open_in_progress = make_run("IN_PROGRESS", "HALTED")
        open_review = make_run("REVIEW", "HALTED")
        done_active = make_run("DONE", "ACTIVE")
        already_done = make_run("CLOSED", "DONE")

        migration = import_module("apps.ai_assistant.migrations.0029_finish_halted_runs_of_finished_tasks")
        editor = SimpleNamespace(connection=connection)
        migration.finish_halted_runs(apps, editor)
        migration.finish_halted_runs(apps, editor)  # idempotent

        for run in (done_halted, closed_halted, wont_do_halted):
            run.refresh_from_db()
            self.assertEqual(run.state, "DONE")
            self.assertEqual(run.halt_code, "")
            self.assertEqual(run.halt_reason, "")
            self.assertEqual(run.halt_actions, [])
            self.assertIsNotNone(run.finished_at)
            self.assertEqual(len(run.history), 2)
            self.assertEqual(run.history[-1]["kind"], "DONE")
            self.assertIn("Task erledigt, Lauf beendet", run.history[-1]["note"])

        for run in (open_in_progress, open_review):
            run.refresh_from_db()
            self.assertEqual(run.state, "HALTED")
            self.assertEqual(run.halt_code, "CI_FAILED")
            self.assertIsNone(run.finished_at)
            self.assertEqual(len(run.history), 1)

        done_active.refresh_from_db()
        self.assertEqual(done_active.state, "ACTIVE")
        self.assertIsNone(done_active.finished_at)

        already_done.refresh_from_db()
        self.assertEqual(already_done.state, "DONE")
        self.assertEqual(len(already_done.history), 1)
