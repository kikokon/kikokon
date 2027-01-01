"""TW-327: tatsächliches Anwendungs-Repo als Quelle des Prüfkontexts im KI-Lauf."""
from unittest.mock import patch

from django.test import TestCase

from apps.ai_assistant import automation, router, verify_runs
from apps.ai_assistant.models import AutomationRun, VerifyRun
from apps.ai_assistant.run_outcome import extract_test_evidence
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease, ProjectStage
from apps.projects.models_applications import Application, ProjectApplication
from apps.tasks.models import Task


HEAD = "a" * 40
JAKARTA = "/home/runner/bin/tw-verify-jakarta-angular"
PROJECT_COMMANDS = ["cd backend && python manage.py test", "cd frontend && npm run verify"]


class ApplicationVerificationTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Threadweaver", repo_path="/repos/threadweaver",
                                              verify_commands="\n".join(PROJECT_COMMANDS))
        primary = Application.objects.create(name="Threadweaver", repo_path=self.project.repo_path)
        ProjectApplication.objects.create(project=self.project, application=primary, is_primary=True)
        self.release = ProjectRelease.objects.create(project=self.project, title="DRAFT-22", version="22")
        self.jakarta = Application.objects.create(name="Verzeichnis Jakarta", repo_path="/repos/demo-verzeichnis-jakarta")
        self.apex = Application.objects.create(name="Verzeichnis APEX", repo_path="/repos/demo-verzeichnis-apex")
        ProjectStage.objects.create(project=self.project, application=self.apex, name="APEX Test",
                                    deploy_kind="apex", apex_source_dir="src/apex")
        ProjectStage.objects.create(project=self.project, application=self.apex, name="APEX Prod",
                                    deploy_kind="apex", apex_source_dir="src/apex")
        self.task = Task.objects.create(project=self.project, title="Pilot", release=self.release, status="IN_PROGRESS")

    def _target(self, app, profile=""):
        self.task.application = app
        self.task.save(update_fields=["application"])
        repo = app.repo_path if app else self.project.repo_path
        return {"supported": True, "exists": True, "has_changes": True, "build_profile": profile, "head_sha": HEAD,
                "worktree_path": f"/repos/.threadweaver-worktrees/{repo.rsplit('/', 1)[-1]}-tw-327"}

    def _automation_prompt(self, worktree, output="Tests 12 passed"):
        run = AutomationRun.objects.create(task=self.task, profile_id="claude", state="ACTIVE")
        with patch.object(router, "run_in_background") as bg:
            execution = automation._start_implementation(run, self.task, "")
        with patch.object(router.TaskWorktreeService, "prepare_worktree", return_value=worktree) as prepare, \
             patch.object(router.TaskWorktreeService, "get_worktree_status", return_value=worktree), \
             patch.object(router.WorkerService, "execute_cli", return_value={"success": True, "output": output}) as cli:
            router._run_worker_async(*bg.call_args.args[1:], **bg.call_args.kwargs)
        execution.refresh_from_db()
        prepare.assert_called_once_with(self.task, repo_path_override=automation._repo(self.task))
        self.assertEqual(cli.call_args.kwargs["cwd"], worktree["worktree_path"])
        self.assertIn(worktree["worktree_path"], cli.call_args.kwargs["prompt"])
        return cli.call_args.kwargs["prompt"], execution

    def test_eap_profile_uses_application_config_and_rejects_mismatches(self):
        self.jakarta.eap_build = {"java": 17, "tool": "gradle", "server": "eap", "version": "8.1"}
        worktree = self._target(self.jakarta, "bestand-eap")
        context = verify_runs.verification_context(self.task, worktree)
        self.assertEqual(context["commands"], ["/home/runner/bin/tw-verify-bestand-eap gradle 17 eap 8.1"])
        self.assertIn("TW_EAP_VERIFIED", verify_runs.add_verification_context("", context))
        worktree["build_profile"] = "jakarta-angular"
        self.assertTrue(verify_runs.verification_context(self.task, worktree)["warning"])

    def test_jakarta_automation_prompt_and_verify_share_worker_profile(self):
        worktree = self._target(self.jakarta, "jakarta-angular")
        marker = f"TW_JAKARTA_VERIFIED={HEAD}"
        prompt, execution = self._automation_prompt(worktree, marker)
        self.assertIn(self.jakarta.name, prompt)
        self.assertIn(self.jakarta.repo_path, prompt)
        self.assertIn("Build-Profil: jakarta-angular", prompt)
        self.assertIn(f"`{JAKARTA}`", prompt)
        self.assertNotIn("manage.py test", prompt)
        self.assertNotIn("npm run verify", prompt)
        self.assertNotIn("tw-apex-validate", prompt)
        self.assertEqual(execution.test_evidence, marker)
        with patch.object(router.TaskWorktreeService, "get_worktree_status", return_value=worktree), \
             patch.object(verify_runs, "run_in_background"):
            auto_run = AutomationRun.objects.get(task=self.task)
            self.assertEqual(automation._verify_without_ci(auto_run, self.task, 12, HEAD), automation.WAIT)
            run = VerifyRun.objects.get(task=self.task, head_sha=HEAD)
            self.assertEqual(run.triggered_by, "Automatiklauf")
            self.assertEqual(run.commands, JAKARTA)
            self.assertEqual(run.verification_context, execution.resume_context["verification_context"])
            verify_runs.conclude(run, {"success": True, "output": f"TW_VERIFY_HEAD={HEAD}\nTW_VERIFY_DIRTY=0\n{marker}\nTW_VERIFY_OK"})
            self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "passed")
        self.assertTrue(Comment.objects.filter(task=self.task, content__contains="Build-Profil: jakarta-angular").exists())

    def test_apex_uses_only_target_stage_paths_and_accepts_validation_evidence(self):
        worktree = self._target(self.apex)
        marker = "TW_APEX_VALIDATED=src/apex"
        prompt, execution = self._automation_prompt(worktree, marker)
        command = f"{verify_runs.APEX_VALIDATE_BIN} src/apex"
        self.assertIn("Build-Profil: apexlang", prompt)
        self.assertIn(f"`{command}`", prompt)
        self.assertIn("tw-apexlang-meta", prompt)
        self.assertNotIn("manage.py test", prompt)
        self.assertNotIn("npm run verify", prompt)
        self.assertEqual(execution.test_evidence, marker)
        with patch.object(router.TaskWorktreeService, "get_worktree_status", return_value=worktree), \
             patch.object(verify_runs, "run_in_background"):
            run = verify_runs.start(self.task, HEAD)
            self.assertEqual(run.commands, command)
            self.assertEqual(run.verification_context, execution.resume_context["verification_context"])
            # Ein übersprungener Validator ist kein Nachweis für eine APEX-Anwendung.
            result = verify_runs.conclude(run, {"success": True, "output": f"TW_VERIFY_HEAD={HEAD}\nTW_VERIFY_DIRTY=0\nTW_VERIFY_OK"})
            self.assertEqual(result.state, "FAILED")
            self.assertIn("APEXlang-Prüfnachweis", result.error)

    def test_project_task_keeps_project_commands_and_ignores_other_app_stages(self):
        worktree = self._target(None)
        prompt, execution = self._automation_prompt(worktree)
        self.assertEqual(verify_runs.commands_for(self.task, worktree), PROJECT_COMMANDS)
        for command in PROJECT_COMMANDS:
            self.assertIn(f"`{command}`", prompt)
        self.assertNotIn("tw-apex-validate", prompt)
        self.assertEqual(execution.resume_context["verification_context"]["profile"], "Projektkonfiguration")

    def test_missing_profile_warns_and_old_project_evidence_is_not_reused(self):
        worktree = self._target(self.jakarta)
        prompt, execution = self._automation_prompt(worktree)
        self.assertIn("Kein unterstütztes Build-Profil", prompt)
        self.assertNotIn("manage.py test", prompt)
        self.assertNotIn("npm run verify", prompt)
        run = AutomationRun.objects.get(task=self.task)
        run.execution_run = execution
        run.step = "EVALUATE"
        run.save()
        self.assertEqual(automation._step_evaluate(run, self.task), automation.STOP)
        self.assertEqual(run.halt_code, "VERIFY_PROFILE")
        VerifyRun.objects.create(task=self.task, head_sha=HEAD, state="PASSED", commands="\n".join(PROJECT_COMMANDS))
        with patch.object(router.TaskWorktreeService, "get_worktree_status", return_value=worktree), \
             patch.object(verify_runs, "run_in_background") as bg:
            self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "no_commands")
            with self.assertRaisesRegex(verify_runs.VerifyError, "Kein unterstütztes Build-Profil"):
                verify_runs.start(self.task, HEAD)
            bg.assert_not_called()

    def test_manual_run_ignores_parent_repo_override_and_checks_actual_worktree(self):
        worktree = self._target(self.jakarta, "jakarta-angular")
        with patch.object(router.TaskWorktreeService, "prepare_worktree", return_value=worktree) as prepare, \
             patch.object(router.TaskWorktreeService, "get_worktree_status", return_value=worktree), \
             patch.object(router.WorkerService, "execute_cli", return_value={
                 "success": True, "output": "Tests 12 passed", "cli": "claude", "model": "claude", "duration_ms": 1,
             }) as cli:
            response = self.client.post("/api/v1/ai/worker/execute", data={
                "cli": "claude", "prompt": "Implementiere", "task_id": str(self.task.pk),
                "cwd": self.project.repo_path, "use_repo_context": True, "use_isolated_worktree": True,
                "async_mode": False,
            }, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        prepare.assert_called_once_with(self.task, repo_path_override=self.jakarta.repo_path)
        self.assertEqual(cli.call_args.kwargs["cwd"], worktree["worktree_path"])
        self.assertIn(f"`{JAKARTA}`", cli.call_args.kwargs["prompt"])
        self.assertNotIn("manage.py test", cli.call_args.kwargs["prompt"])

    def test_verification_rejects_profile_from_a_different_commit(self):
        worktree = self._target(self.jakarta, "jakarta-angular")
        worktree["head_sha"] = "b" * 40
        with patch.object(router.TaskWorktreeService, "get_worktree_status", return_value=worktree):
            with self.assertRaisesRegex(verify_runs.VerifyError, "anderen Commit"):
                verify_runs.start(self.task, HEAD)
        self.assertFalse(VerifyRun.objects.exists())

    def test_profile_evidence_extraction_requires_actual_marker(self):
        self.assertEqual(extract_test_evidence("TW_APEX_VALIDATED=src/apex"), "TW_APEX_VALIDATED=src/apex")
        self.assertEqual(extract_test_evidence("TW_JAKARTA_VERIFIED=<commit>"), "")
