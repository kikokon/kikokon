"""TW-230: Build-Profil des Worker-Repos mit den Prüfbefehlen des Projekts abgleichen."""
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant.verify_runs import project_build_profile_check
from apps.projects.models import Project

JAKARTA = "/home/runner/bin/tw-verify-jakarta-angular"
HEALTH = {"supported": True, "warnings": [], "ok": True}


class ProjectBuildProfileCheckTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Demo", repo_path="/repos/demo", verify_commands="npm test")

    def _check(self, **health):
        return project_build_profile_check(self.project, {**HEALTH, **health})

    def test_matching_profiles_stay_ok(self):
        result = self._check(build_profile="")
        self.assertTrue(result["ok"])
        self.assertEqual(result["build_profile_warning"], "")
        self.assertEqual(result["project_build_profile"], "")
        self.project.verify_commands = f"{JAKARTA}\n"
        result = self._check(build_profile="jakarta-angular")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["project_build_profile"], "jakarta-angular")

    def test_repo_profile_without_project_command_warns(self):
        result = self._check(build_profile="jakarta-angular")
        self.assertFalse(result["ok"])
        self.assertEqual(result["build_profile"], "jakarta-angular")
        self.assertTrue(any("fehlt" in w and "tw-verify-jakarta-angular" in w for w in result["warnings"]))
        self.assertIn(result["build_profile_warning"], result["warnings"])

    def test_project_command_without_repo_profile_warns(self):
        self.project.verify_commands = "tw-verify-jakarta-angular"
        result = self._check(build_profile="")
        self.assertFalse(result["ok"])
        self.assertTrue(any("kein Build-Profil" in w for w in result["warnings"]))

    def test_unreadable_profile_warns(self):
        result = self._check(build_profile_error="Ungültiges Build-Profil in origin/main:.kikokon/build-profile.")
        self.assertFalse(result["ok"])
        self.assertTrue(any("nicht auswertbar" in w for w in result["warnings"]))

    def test_old_worker_without_profile_field_and_unsupported_health_unchanged(self):
        self.project.verify_commands = JAKARTA
        self.assertTrue(self._check()["ok"])
        unsupported = {"supported": False, "message": "Worker schläft"}
        self.assertEqual(project_build_profile_check(self.project, unsupported), unsupported)

    def test_repo_health_endpoint_returns_profile_and_warning(self):
        with patch("apps.ai_assistant.router.TaskWorktreeService.repo_health",
                   return_value={**HEALTH, "build_profile": "jakarta-angular"}) as health:
            data = self.client.get(f"/api/v1/ai/worker/repo-health?project_id={self.project.id}").json()
        health.assert_called_once_with("/repos/demo")
        self.assertEqual(data["build_profile"], "jakarta-angular")
        self.assertEqual(data["project_build_profile"], "")
        self.assertFalse(data["ok"])
        self.assertEqual(len(data["warnings"]), 1)
