"""TW-711: KI-Lauf – nur Tests der betroffenen Teile + Ergänzung TW-709 (Zeitlimit & rote Tests)."""
from __future__ import annotations

import importlib
import json
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from apps.ai_assistant import automation, router as ai_router, verify_runs
from apps.ai_assistant.models import AgentExecutionRun, AutomationRun
from apps.projects.models import Project, ProjectRelease
from apps.projects.test_scopes import (
    DEFAULT_KIKOKON_TEST_SCOPES,
    build_test_scopes_prompt,
    evaluate_scope_evidence,
    resolve_affected_scopes,
)
from apps.system_settings.models import SystemSettings, WorkerCommandAuditLog
from apps.system_settings.tests_permissions_matrix import SPOOFED_ADMIN_HEADERS
from apps.tasks.models import Task
from config import write_protection
from config.test_client import ApiReader

ADMIN_PW = "-".join(("tw711", "admin", "2026!"))


class TestScopeResolutionTests(TestCase):
    """Zuordnung geänderter Pfade zu betroffenen Prüfbereichen."""

    def _affected(self, files):
        res = resolve_affected_scopes(DEFAULT_KIKOKON_TEST_SCOPES, files)
        return set(res["affected_ids"]), res

    def test_frontend_only(self):
        affected, res = self._affected(["frontend/src/App.tsx"])
        self.assertEqual(affected, {"frontend"})
        self.assertEqual(res["unaffected_ids"], ["backend"])

    def test_backend_only(self):
        affected, res = self._affected(["backend/apps/tasks/models.py"])
        self.assertEqual(affected, {"backend"})
        self.assertEqual(res["unaffected_ids"], ["frontend"])

    def test_both_parts(self):
        affected, _ = self._affected(["frontend/src/App.tsx", "backend/apps/tasks/models.py"])
        self.assertEqual(affected, {"backend", "frontend"})

    def test_single_part_plus_changelog_stays_single_part(self):
        self.assertEqual(self._affected(["frontend/src/App.tsx", "CHANGELOG.md"])[0], {"frontend"})
        self.assertEqual(self._affected(["backend/apps/tasks/models.py", "CHANGELOG.md"])[0], {"backend"})

    def test_only_changelog_runs_both(self):
        affected, res = self._affected(["CHANGELOG.md"])
        self.assertEqual(affected, {"backend", "frontend"})
        self.assertTrue(res["all_affected"])

    def test_non_scope_paths_run_both(self):
        cases = [
            ["contracts/worker/openapi.yaml"],
            ["scripts/ci_public_scan.py"],
            ["worker/src/worktree.rs"],
            [".forgejo/workflows/ci-cd.yml"],
            [".github/workflows/release-images.yml"],
            ["CLAUDE.md"],
            ["README.md"],
            [],
            ["frontend-alt/src/App.tsx"],
            ["backend_old/manage.py"],
        ]
        for paths in cases:
            with self.subTest(paths=paths):
                affected, res = self._affected(paths)
                self.assertEqual(affected, {"backend", "frontend"})
                self.assertTrue(res["all_affected"])

    def test_rename_across_parts_runs_both(self):
        affected, _ = self._affected(["frontend/src/old.ts", "backend/apps/new.py"])
        self.assertEqual(affected, {"backend", "frontend"})

    def test_cross_reference_files_always_run_both(self):
        cross_refs = [
            "backend/VERSION",
            "backend/apps/projects/short_links.py",
            "frontend/package.json",
            "frontend/package-lock.json",
            "frontend/vite.config.ts",
            "frontend/public/third-party-font-licenses.md",
            "frontend/scripts/ci-test-metrics.mjs",
            "frontend/src/utils/kikokonFlow.ts",
            "frontend/src/pages/SettingsPage.tsx",
            "frontend/src/components/settings/WorkerSettings.tsx",
        ]
        for path in cross_refs:
            with self.subTest(cross_ref=path):
                affected, res = self._affected([path])
                self.assertEqual(affected, {"backend", "frontend"})
                self.assertTrue(res["all_affected"])

    def test_missing_worker_paths_runs_both(self):
        affected, res = self._affected(None)
        self.assertEqual(affected, {"backend", "frontend"})
        self.assertFalse(res["paths_available"])
        self.assertTrue(res["all_affected"])


class TestScopePromptTests(TestCase):
    """Auftrag enthält Regel statt fester Vorgabe bei konfigurierten Projekten; ohne Konfig wie heute."""

    def setUp(self):
        self.project = Project.objects.create(
            name="KIKokon Test",
            repo_path="/home/runner/repos/kikokon",
            is_self=True,
            verify_commands=(
                "cd backend && python manage.py check && python manage.py test --parallel auto\n"
                "cd frontend && npm run verify"
            ),
            test_scopes=DEFAULT_KIKOKON_TEST_SCOPES,
        )
        self.task = Task.objects.create(title="Frontend-Anpassung", project=self.project, status="IN_PROGRESS")

    def test_configured_project_uses_scope_rule_in_automation_and_dialog(self):
        auto_prompt = automation.build_implementation_prompt(self.task)
        self.assertIn("TW_SCOPE[backend]", auto_prompt)
        self.assertIn("TW_SCOPE[frontend]", auto_prompt)
        self.assertIn("direkt vor", auto_prompt)
        self.assertIn("ganz am Ende", auto_prompt)
        self.assertIn("CHANGELOG.md", auto_prompt)
        self.assertIn("backend/VERSION", auto_prompt)
        self.assertIn("MaybeEncodingError", auto_prompt)
        self.assertNotIn("Führe die gesamte Backend-Suite im Verzeichnis backend", auto_prompt)

        dialog_prompt = ai_router.enrich_task_prompt(self.task, "Bitte umsetzen", "none", in_worktree=True)
        self.assertIn("TW_SCOPE[backend]", dialog_prompt)
        self.assertIn("TW_SCOPE[frontend]", dialog_prompt)
        self.assertNotIn("Führe die gesamte Backend-Suite im Verzeichnis backend", dialog_prompt)
        # Keine Verdopplung, wenn die Regel schon im Prompt steht
        combined = ai_router.enrich_task_prompt(self.task, auto_prompt, "none", in_worktree=True)
        self.assertEqual(combined.count("Prüfbereiche nach geänderten Pfaden"), 1)

    def test_unconfigured_project_keeps_existing_prompt(self):
        plain = Project.objects.create(
            name="Plain",
            repo_path="/home/runner/repos/plain",
            verify_commands="npm test\npython manage.py test",
        )
        task = Task.objects.create(title="Plain Task", project=plain, status="IN_PROGRESS")
        prompt = automation.build_implementation_prompt(task)
        self.assertIn("Prüfbefehle des Projekts:\n`npm test`\n`python manage.py test`", prompt)
        self.assertNotIn("TW_SCOPE[", prompt)
        dialog_prompt = ai_router.enrich_task_prompt(task, "Auftrag", "none", in_worktree=True)
        self.assertNotIn("TW_SCOPE[", dialog_prompt)

    def test_repo_without_ci_still_gets_all_verify_commands(self):
        commands = verify_runs.commands_for(self.task)
        self.assertEqual(
            commands,
            [
                "cd backend && python manage.py check && python manage.py test --parallel auto",
                "cd frontend && npm run verify",
            ],
        )


class TestScopeEvidenceAutomationTests(TestCase):
    """Nachweisprüfung im Automatiklauf anhand des tatsächlichen Worktree-Diffs."""

    def setUp(self):
        self.project = Project.objects.create(
            name="KIKokon",
            repo_path="/home/runner/repos/kikokon",
            is_self=True,
            verify_commands=(
                "cd backend && python manage.py check && python manage.py test --parallel auto\n"
                "cd frontend && npm run verify"
            ),
            test_scopes=DEFAULT_KIKOKON_TEST_SCOPES,
        )
        self.release = ProjectRelease.objects.create(project=self.project, title="R1", version="1.0")
        self.task = Task.objects.create(
            title="Frontend-Fix",
            project=self.project,
            release=self.release,
            status="IN_PROGRESS",
        )
        cfg = SystemSettings.get_solo()
        cfg.automation_require_test_evidence = True
        cfg.save(update_fields=["automation_require_test_evidence"])

    def _run_evaluate(self, summary: str, wt_status: dict, evidence: str = ""):
        execution = AgentExecutionRun.objects.create(
            task=self.task,
            title="Umsetzung",
            status="SUCCESS",
            phase="",
            cli_outcome="OK",
            worktree_has_changes=True,
            summary=summary,
            test_evidence=evidence,
        )
        auto = AutomationRun.objects.create(
            task=self.task, state="ACTIVE", step="EVALUATE", execution_run=execution, driver_token="tok",
        )
        with patch(
            "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
            return_value=wt_status,
        ):
            automation._step_evaluate(auto, self.task)
        auto.refresh_from_db()
        execution.refresh_from_db()
        return auto, execution

    def test_frontend_diff_without_backend_run_does_not_halt(self):
        summary = (
            "Änderung umgesetzt.\n"
            "TW_SCOPE[frontend]: Tests 42 passed (42)\n"
            "TW_SCOPE[backend]: nicht betroffen\n"
            "TW_TESTS: 42 passed"
        )
        auto, execution = self._run_evaluate(
            summary,
            {"supported": True, "exists": True, "has_changes": True, "changed_files": ["frontend/src/App.tsx", "CHANGELOG.md"]},
            evidence="TW_TESTS: 42 passed",
        )
        self.assertEqual(auto.state, "ACTIVE")
        self.assertEqual(auto.step, "SYNC")
        scopes = {s["id"]: s for s in (execution.resume_context or {}).get("test_scope_results", [])}
        self.assertEqual(scopes["frontend"]["status"], "passed")
        self.assertEqual(scopes["backend"]["status"], "not_affected")
        self.assertEqual(scopes["backend"]["evidence"], "nicht betroffen")

    def test_frontend_diff_but_ai_claims_backend_only_halts_with_file_list(self):
        summary = (
            "Nur Backend betroffen.\n"
            "TW_SCOPE[backend]: Ran 120 tests in 4.2s OK\n"
            "TW_SCOPE[frontend]: nicht betroffen\n"
            "TW_TESTS: Ran 120 tests in 4.2s OK"
        )
        auto, _ = self._run_evaluate(
            summary,
            {"supported": True, "exists": True, "has_changes": True, "changed_files": ["frontend/src/App.tsx"]},
            evidence="TW_TESTS: Ran 120 tests in 4.2s OK",
        )
        self.assertEqual(auto.state, "HALTED")
        self.assertEqual(auto.halt_code, "NO_TEST_EVIDENCE")
        self.assertIn("Frontend", auto.halt_reason)
        self.assertIn("frontend/src/App.tsx", auto.halt_reason)

    def test_missing_worker_paths_requires_both_scopes(self):
        summary = (
            "TW_SCOPE[frontend]: Tests 42 passed (42)\n"
            "TW_SCOPE[backend]: nicht betroffen\n"
            "TW_TESTS: 42 passed"
        )
        auto, _ = self._run_evaluate(
            summary,
            {"supported": False, "exists": False, "message": "Worker nicht erreichbar"},
            evidence="TW_TESTS: 42 passed",
        )
        self.assertEqual(auto.state, "HALTED")
        self.assertEqual(auto.halt_code, "NO_TEST_EVIDENCE")
        self.assertIn("Backend", auto.halt_reason)

    def test_unavailable_changed_files_flag_requires_both_scopes(self):
        summary = (
            "TW_SCOPE[frontend]: Tests 42 passed (42)\n"
            "TW_SCOPE[backend]: nicht betroffen\n"
            "TW_TESTS: 42 passed"
        )
        auto, _ = self._run_evaluate(
            summary,
            {
                "supported": True,
                "exists": True,
                "has_changes": True,
                "changed_files": [],
                "changed_files_available": False,
            },
            evidence="TW_TESTS: 42 passed",
        )
        self.assertEqual(auto.state, "HALTED")
        self.assertEqual(auto.halt_code, "NO_TEST_EVIDENCE")
        self.assertIn("Backend", auto.halt_reason)
        self.assertIn("nicht ermittelt werden", auto.halt_reason)

        # Auch _finish_worker_run darf eine unvollständige/nicht verfügbare Dateiliste nicht als gültig speichern
        run = AgentExecutionRun.objects.create(
            task=self.task,
            title="Umsetzung",
            status="PENDING",
            phase="LAEUFT",
            model_name="worker-claude-cli",
            skill_used="none",
            resume_context={"cli": "claude", "write_run": True},
        )
        ctx = {
            "task_id": str(self.task.id),
            "cli": "claude",
            "post_process": None,
            "actor": "po-test",
            "repo_override": self.project.repo_path,
            "implementation": False,
            "write_run": True,
        }
        res = {"success": True, "output": summary, "cli_outcome": "OK", "exit_code": 0, "duration_ms": 10}
        with patch.object(
            ai_router.TaskWorktreeService,
            "get_worktree_status",
            return_value={
                "supported": True,
                "exists": True,
                "has_changes": True,
                "changed_files": [],
                "changed_files_available": False,
            },
        ):
            ai_router._finish_worker_run(run.id, res, ctx)
        run.refresh_from_db()
        self.assertFalse(run.resume_context.get("changed_files_available"))
        self.assertNotIn("changed_files", run.resume_context)
        scopes = {s["id"]: s for s in run.resume_context.get("test_scope_results", [])}
        self.assertTrue(scopes["backend"]["affected"])
        self.assertEqual(scopes["backend"]["status"], "not_affected")

    def test_red_tests_in_unaffected_scope_still_halt(self):
        summary = (
            "TW_SCOPE[frontend]: Tests 42 passed (42)\n"
            "TW_SCOPE[backend]: Ran 10 tests FAILED (failures=1)\n"
            "TW_TESTS: 42 passed"
        )
        auto, _ = self._run_evaluate(
            summary,
            {"supported": True, "exists": True, "has_changes": True, "changed_files": ["frontend/src/App.tsx"]},
            evidence="TW_TESTS: 42 passed",
        )
        self.assertEqual(auto.state, "HALTED")
        self.assertEqual(auto.halt_code, "TESTS_FAILED")
        self.assertIn("Backend", auto.halt_reason)


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="",
    KIKOKON_TRUSTED_PROXIES=[],
    DEPLOY_ALLOWED_HOSTS=["ha-test.example.org"],
)
class TestScopeAdminPermissionTests(TestCase):
    """Nur ADMIN darf test_scopes ändern; Änderungen stehen im WorkerCommandAuditLog."""

    @classmethod
    def setUpTestData(cls):
        write_protection.complete_initial_setup("admin-tw711", ADMIN_PW)
        write_protection.set_enabled(True)
        cls.tokens = {
            role: write_protection.create_token(f"TW711-{role}", created_by=f"user-{role.lower()}", role=role)["token"]
            for role in ("ADMIN", "PRODUCT_OWNER", "ARCHITECT", "DEVELOPER")
        }

    def setUp(self):
        write_protection.set_enabled(True)

    def _req(self, method: str, url: str, body: dict, *, role: str | None = None, headers: dict | None = None):
        req_headers = headers if headers is not None else (
            {"Authorization": f"Bearer {self.tokens[role]}", **SPOOFED_ADMIN_HEADERS} if role else {}
        )
        return Client().generic(
            method, url, data=json.dumps(body), content_type="application/json", headers=req_headers,
        )

    def test_only_admin_can_change_test_scopes_and_audit_log_records_it(self):
        project = Project.objects.create(name="Scoped")
        url = f"/api/v1/projects/{project.id}"

        for role in ("PRODUCT_OWNER", "ARCHITECT", "DEVELOPER"):
            res = self._req("PUT", url, {"name": "Scoped", "test_scopes": DEFAULT_KIKOKON_TEST_SCOPES}, role=role)
            self.assertEqual(res.status_code, 403, f"Role {role}: {res.content}")

        write_protection.set_enabled(False)
        try:
            anon = self._req(
                "PUT", url, {"name": "Scoped", "test_scopes": DEFAULT_KIKOKON_TEST_SCOPES}, headers=SPOOFED_ADMIN_HEADERS,
            )
            self.assertEqual(anon.status_code, 401)
        finally:
            write_protection.set_enabled(True)

        ok = self._req("PUT", url, {"name": "Scoped", "test_scopes": DEFAULT_KIKOKON_TEST_SCOPES}, role="ADMIN")
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(len(ok.json()["test_scopes"]["scopes"]), 2)

        audit = WorkerCommandAuditLog.objects.filter(
            target_type="project", target_id=str(project.id), field_name="test_scopes",
        ).first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.actor_role, "ADMIN")

        # PO darf Beschreibung ändern, wenn test_scopes nicht mitgeschickt wird; bestehende bleiben erhalten
        po_ok = self._req("PUT", url, {"name": "Scoped", "description": "Neu"}, role="PRODUCT_OWNER")
        self.assertEqual(po_ok.status_code, 200, po_ok.content)
        project.refresh_from_db()
        self.assertEqual(len(project.test_scopes["scopes"]), 2)


class TestScopeMigrationTests(TestCase):
    def test_additive_migration_sets_default_scopes_only_for_self_project(self):
        migration = importlib.import_module("apps.projects.migrations.0073_project_test_scopes")
        own = Project.objects.create(name="Self", is_self=True, test_scopes={})
        other = Project.objects.create(name="Other", is_self=False, test_scopes={})
        from django.apps import apps as django_apps

        migration.set_kikokon_test_scopes(django_apps, None)
        own.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(len(own.test_scopes.get("scopes") or []), 2)
        self.assertEqual(other.test_scopes, {})


class TimeoutFailedTestsRestTests(TestCase):
    """Ergänzung TW-709: Zeitlimit + rote Tests / Paralleltest-Fehler vs. grüne Testzeile."""

    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="R1", version="1.0")
        self.task = Task.objects.create(
            title="Timeout-Tests",
            project=self.project,
            release=self.release,
            status="IN_PROGRESS",
        )
        cfg = SystemSettings.get_solo()
        cfg.automation_run_timeout_minutes = 45
        cfg.automation_timeout_completion_enabled = False
        cfg.save(update_fields=["automation_run_timeout_minutes", "automation_timeout_completion_enabled"])

    def _finish_timeout(self, *, output: str = "", parallel_test_failed: bool = False):
        run = AgentExecutionRun.objects.create(
            task=self.task,
            title="Umsetzung",
            status="PENDING",
            phase="LAEUFT",
            model_name="worker-claude-cli",
            skill_used="none",
            resume_context={"cli": "claude", "timeout_sec": 2700, "write_run": True},
        )
        ctx = {
            "task_id": str(self.task.id),
            "cli": "claude",
            "timeout_sec": 2700,
            "post_process": None,
            "actor": "po-test",
            "repo_override": self.project.repo_path,
            "implementation": False,
            "write_run": True,
        }
        res = {
            "success": False,
            "output": output,
            "error": "Zeitüberschreitung nach 2700s",
            "cli_outcome": "ZEITLIMIT",
            "exit_code": None,
            "changed_files_count": 2,
            "duration_ms": 2700000,
            "parallel_test_failed": parallel_test_failed,
        }
        with patch.object(
            ai_router.TaskWorktreeService,
            "get_worktree_status",
            return_value={"exists": True, "has_changes": True, "changed_files": ["a.py"]},
        ):
            ai_router._finish_worker_run(run.id, res, ctx)
        run.refresh_from_db()
        return run

    def test_timeout_with_failed_tests_halts_tests_failed_regardless_of_require_evidence_setting(self):
        for require_evidence in (True, False):
            with self.subTest(require_evidence=require_evidence):
                cfg = SystemSettings.get_solo()
                cfg.automation_require_test_evidence = require_evidence
                cfg.save(update_fields=["automation_require_test_evidence"])

                run = self._finish_timeout(output="Ergebnis:\nTW_TESTS: 10 passed, 3 failed\n")
                self.assertEqual(run.cli_outcome, "ZEITLIMIT")
                self.assertEqual(run.test_evidence, "TW_TESTS: 10 passed, 3 failed")

                auto = AutomationRun.objects.create(
                    task=self.task,
                    state="ACTIVE",
                    step="EVALUATE",
                    execution_run=run,
                    driver_token="tok",
                    context={"accept_result": True},
                )
                automation._step_evaluate(auto, self.task)
                auto.refresh_from_db()
                self.assertEqual(auto.state, "HALTED")
                self.assertEqual(auto.halt_code, "TESTS_FAILED")
                self.assertIn("10 passed, 3 failed", auto.halt_reason)
                auto.delete()

    def test_timeout_with_parallel_test_failed_halts_tests_failed_regardless_of_setting(self):
        for require_evidence in (True, False):
            with self.subTest(require_evidence=require_evidence):
                cfg = SystemSettings.get_solo()
                cfg.automation_require_test_evidence = require_evidence
                cfg.save(update_fields=["automation_require_test_evidence"])

                run = self._finish_timeout(output="TW_TESTS: 10 passed\n", parallel_test_failed=True)
                self.assertEqual(run.cli_outcome, "ZEITLIMIT")
                self.assertIn("Django-Paralleltest failed", run.test_evidence)

                auto = AutomationRun.objects.create(
                    task=self.task,
                    state="ACTIVE",
                    step="EVALUATE",
                    execution_run=run,
                    driver_token="tok",
                    context={"accept_result": True},
                )
                automation._step_evaluate(auto, self.task)
                auto.refresh_from_db()
                self.assertEqual(auto.state, "HALTED")
                self.assertEqual(auto.halt_code, "TESTS_FAILED")
                self.assertIn("Django-Paralleltest failed", auto.halt_reason)
                auto.delete()

    def test_timeout_with_green_test_line_is_never_test_evidence(self):
        cfg = SystemSettings.get_solo()
        cfg.automation_require_test_evidence = True
        cfg.save(update_fields=["automation_require_test_evidence"])

        run = self._finish_timeout(output="TW_TESTS: 10 passed\n")
        self.assertEqual(run.cli_outcome, "ZEITLIMIT")
        self.assertEqual(run.test_evidence, "")

        auto = AutomationRun.objects.create(
            task=self.task,
            state="ACTIVE",
            step="EVALUATE",
            execution_run=run,
            driver_token="tok",
            context={"accept_result": True},
        )
        automation._step_evaluate(auto, self.task)
        auto.refresh_from_db()
        self.assertEqual(auto.state, "HALTED")
        self.assertEqual(auto.halt_code, "NO_TEST_EVIDENCE")
