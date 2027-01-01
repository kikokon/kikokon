"""TW-377: Pipeline-Status und deployed_to_pi werden pro Zielanwendung ermittelt, nicht global."""
import os
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.cicd.models import BuildRun
from apps.projects.models import Application, Project, ProjectApplication

OWN_SHA = "1111111" + "a" * 33
FOREIGN_SHA = "2222222" + "b" * 33


class PipelineStatusScopeTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        Project.objects.filter(is_self=True).update(is_self=False)
        self.self_project = Project.objects.create(name="ThreadWeaver", is_self=True)
        self.self_app = Application.objects.create(name="ThreadWeaver")
        ProjectApplication.objects.create(project=self.self_project, application=self.self_app, is_primary=True)
        self.foreign_app = Application.objects.create(name="Fremdanwendung")
        self.own = BuildRun.objects.create(application=self.self_app, commit_sha=OWN_SHA, status="SUCCESS")
        # Neuerer Build einer fremden Anwendung darf den Status der Instanz nicht überdecken.
        self.foreign = BuildRun.objects.create(application=self.foreign_app, commit_sha=FOREIGN_SHA, status="FAILURE")

    def _get(self, url):
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def test_default_status_uses_only_own_instance_builds(self):
        data = self._get("/api/v1/cicd/status")
        self.assertEqual(data["current_commit_sha"], OWN_SHA)
        self.assertEqual(data["total_builds"], 1)
        self.assertEqual(data["success_rate_percent"], 100)

    def test_default_scope_still_includes_untargeted_legacy_builds(self):
        legacy = BuildRun.objects.create(commit_sha="3333333" + "c" * 33, status="SUCCESS")
        data = self._get("/api/v1/cicd/status")
        self.assertEqual(data["total_builds"], 2)
        self.assertEqual(data["current_commit_sha"], legacy.commit_sha)
        ids = {b["id"] for b in self._get("/api/v1/cicd/builds")}
        self.assertEqual(ids, {str(self.own.pk), str(legacy.pk)})

    def test_status_and_builds_for_explicit_application(self):
        data = self._get(f"/api/v1/cicd/status?application_id={self.foreign_app.pk}")
        self.assertEqual(data["current_commit_sha"], FOREIGN_SHA)
        self.assertEqual(data["success_rate_percent"], 0)
        builds = self._get(f"/api/v1/cicd/builds?application_id={self.foreign_app.pk}")
        self.assertEqual([b["id"] for b in builds], [str(self.foreign.pk)])

    def test_project_scope_resolves_primary_application(self):
        builds = self._get(f"/api/v1/cicd/builds?project_id={self.self_project.pk}")
        self.assertEqual([b["id"] for b in builds], [str(self.own.pk)])

    def test_unknown_application_returns_404(self):
        res = self.client.get("/api/v1/cicd/status?application_id=00000000-0000-0000-0000-000000000000")
        self.assertEqual(res.status_code, 404)

    def test_pi_commit_marks_only_own_build_deployed(self):
        with self.settings(INSTANCE_MODE="raspberry-pi"), patch.dict(os.environ, {"CI_COMMIT_SHA": FOREIGN_SHA}):
            # Gleicher Commit-SHA wie der Fremd-Build: trotzdem kein deployed_to_pi für die Fremdanwendung.
            self.assertFalse(self._get(f"/api/v1/cicd/status?application_id={self.foreign_app.pk}")["is_deployed"])
            self.assertFalse(self._get("/api/v1/cicd/status")["is_deployed"])
        self.foreign.refresh_from_db()
        self.assertFalse(self.foreign.deployed_to_pi)

        with self.settings(INSTANCE_MODE="raspberry-pi"), patch.dict(os.environ, {"CI_COMMIT_SHA": OWN_SHA}):
            self.assertTrue(self._get("/api/v1/cicd/status")["is_deployed"])
        self.own.refresh_from_db()
        self.assertTrue(self.own.deployed_to_pi)
