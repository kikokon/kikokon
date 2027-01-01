"""Tests für Teil C: Anwendungs-Ownership (Stages, Releases, Patch-Releases ohne Projekt & Lifecycle-Usage)."""
from datetime import date
import json

from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant.models import AgentExecutionRun, PromptLog
from apps.projects.models import Project, ProjectRelease, ProjectStage, ProjectThread
from apps.projects.models_applications import (
    Application,
    ProjectApplication,
    adopt_existing_projects,
    resolve_repo,
)
from apps.tasks.models import Task

from .tests_release_promotion import mock_verified_release_targets


class ApplicationOwnershipAndPatchReleaseTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"

    def test_adopt_existing_projects_is_idempotent_and_skips_empty_projects(self):
        # Projekt ohne Repo/Stages/Releases -> bekommt KEINE automatische Anwendung
        empty_proj = Project.objects.create(name="Reines Konzeptprojekt")

        # Projekt mit Repo, 2 Stages und 1 Release -> bekommt genau 1 Hauptanwendung
        active_proj = Project.objects.create(
            name="Bürgerportal",
            status="OPERATION",
            git_url="http://forgejo.test/land/buergerportal.git",
            repo_path="/home/runner/repos/buergerportal",
            sbom_components_total=142,
            sbom_vuln_high=1,
            sbom_scanner="cyclonedx",
        )
        st_test = ProjectStage.objects.create(project=active_proj, name="test", stage_type="staging", order=0)
        st_prod = ProjectStage.objects.create(project=active_proj, name="prod", stage_type="production", order=1)
        rel_1 = ProjectRelease.objects.create(project=active_proj, version="v1.0.0", title="Erstgang")

        # Namenskollision testen: Anwendung mit gleichem Namen existiert schon für etwas anderes
        Application.objects.create(name="Kollisionsdienst", origin="IMPORT")
        coll_proj = Project.objects.create(
            name="Kollisionsdienst",
            git_url="http://forgejo.test/land/kollision.git",
        )

        first_counts = adopt_existing_projects()
        self.assertEqual(first_counts["created_applications"], 2)
        self.assertEqual(first_counts["stages_adopted"], 2)
        self.assertEqual(first_counts["releases_adopted"], 1)

        self.assertIsNone(empty_proj.primary_application)
        primary = active_proj.primary_application
        self.assertIsNotNone(primary)
        self.assertEqual(primary.name, "Bürgerportal")
        self.assertEqual(primary.lifecycle_status, "IN_OPERATION")
        self.assertEqual(primary.sbom_components_total, 142)

        coll_primary = coll_proj.primary_application
        self.assertIsNotNone(coll_primary)
        self.assertEqual(coll_primary.name, "Kollisionsdienst (Projekt)")

        st_test.refresh_from_db()
        st_prod.refresh_from_db()
        rel_1.refresh_from_db()
        self.assertEqual(st_test.application_id, primary.id)
        self.assertEqual(st_prod.application_id, primary.id)
        self.assertEqual(rel_1.application_id, primary.id)

        # Zweiter Lauf ist ein reiner No-Op
        second_counts = adopt_existing_projects()
        self.assertEqual(second_counts["created_applications"], 0)
        self.assertEqual(second_counts["stages_adopted"], 0)
        self.assertEqual(second_counts["releases_adopted"], 0)

        # Projekt-Detail liefert weiterhin exakt beide Stages und das Release
        proj_json = self.client.get(f"/api/v1/projects/{active_proj.id}").json()
        self.assertEqual(len(proj_json["stages"]), 2)
        rels_json = self.client.get(f"/api/v1/projects/{active_proj.id}/releases/").json()
        self.assertEqual([r["version"] for r in rels_json], ["v1.0.0"])

    def test_resolve_repo_prefers_application_and_falls_back_to_project(self):
        proj = Project.objects.create(
            name="Fachdienst",
            git_url="http://forgejo.test/old/repo.git",
            repo_path="/home/runner/repos/old-path",
        )
        self.assertEqual(
            resolve_repo(project=proj),
            ("http://forgejo.test/old/repo.git", "/home/runner/repos/old-path"),
        )

        app = Application.objects.create(
            name="Fachdienst-App",
            git_url="http://forgejo.test/new/app-repo.git",
            repo_path="",
        )
        ProjectApplication.objects.create(project=proj, application=app, is_primary=True)
        # git_url kommt von der Hauptanwendung, leerer repo_path fällt auf Projekt zurück
        self.assertEqual(
            resolve_repo(project=proj),
            ("http://forgejo.test/new/app-repo.git", "/home/runner/repos/old-path"),
        )

    def test_patch_release_without_project_notes_deploy_and_project_visibility(self):
        app = Application.objects.create(
            name="Zahlungsdienst",
            lifecycle_status="IN_OPERATION",
            git_url="http://forgejo.test/land/zahlung.git",
        )
        proj = Project.objects.create(name="Zahlung 2026", status="ACTIVE")
        ProjectApplication.objects.create(project=proj, application=app, is_primary=True)

        # Stage direkt an der Anwendung anlegen
        st_res = self.client.post(
            f"/api/v1/projects/applications/{app.id}/stages",
            data=json.dumps(
                {
                    "name": "prod-cluster",
                    "stage_type": "production",
                    "target_url": "https://zahlung.example",
                    "portainer_webhook_url": "http://192.0.2.221:8085/v1/update",
                    "order": 1,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(st_res.status_code, 200)
        stage_id = st_res.json()["id"]

        fix_task = Task.objects.create(
            project=proj,
            title="TLS-Zertifikatsprüfung korrigieren",
            category="SECURITY_COMPLIANCE",
            status="APPROVED",
            story_points=2,
        )

        # Patch-Release OHNE Projekt direkt an der Anwendung anlegen
        rel_res = self.client.post(
            f"/api/v1/projects/applications/{app.id}/releases",
            data=json.dumps(
                {
                    "version": "v1.4.1",
                    "title": "Sicherheits-Patch TLS",
                    "release_kind": "PATCH",
                    "project_id": None,
                    "task_ids": [str(fix_task.id)],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(rel_res.status_code, 201, rel_res.content)
        rel_data = rel_res.json()
        self.assertIsNone(rel_data["project_id"])
        self.assertEqual(rel_data["application_id"], str(app.id))
        self.assertEqual(rel_data["release_kind"], "PATCH")
        self.assertEqual(rel_data["tasks_total"], 1)
        rel_id = rel_data["id"]

        # Release-Notes-Entwurf stürzt bei project=None NICHT ab und nennt die Anwendung
        notes_res = self.client.post(
            f"/api/v1/projects/applications/{app.id}/releases/{rel_id}/release-notes-draft", content_type="application/json"
        )
        self.assertEqual(notes_res.status_code, 200)
        self.assertIn("Zahlungsdienst", notes_res.json()["release_notes_user"])
        self.assertIn("TLS-Zertifikatsprüfung korrigieren", notes_res.json()["release_notes_user"])

        # Projekt-Endpunkt zeigt das Patch-Release der Hauptanwendung ebenfalls mit an
        proj_rels = self.client.get(f"/api/v1/projects/{proj.id}/releases/").json()
        self.assertIn("v1.4.1", [r["version"] for r in proj_rels])

        # Das Anwendungs-Release erhält vor Prod einen bestätigten Testdeploy.
        from apps.projects.models import ProjectStage

        prod = ProjectStage.objects.get(pk=stage_id)
        test = ProjectStage.objects.create(application=app, name="Hotfix-Test")
        deploy_url = f"/api/v1/projects/applications/{app.id}/releases/{rel_id}/deploy"
        with mock_verified_release_targets(test, prod):
            test_res = self.client.post(deploy_url, {"stage_id": str(test.pk)}, content_type="application/json")
            self.assertTrue(test_res.json()["success"])
            dep_res = self.client.post(
                deploy_url, {"stage_id": stage_id, "mark_tasks_done": True}, content_type="application/json",
            )
        self.assertEqual(dep_res.status_code, 200)
        self.assertTrue(dep_res.json()["success"])
        self.assertEqual(dep_res.json()["release_status"], "DEPLOYED_PROD")
        fix_task.refresh_from_db()
        self.assertEqual(fix_task.status, "DONE")

    def test_application_lifecycle_usage_aggregates_primary_and_separates_involved_without_double_counting(self):
        app_main = Application.objects.create(name="Kernanwendung", sbom_components_total=88, sbom_scanner="trivy")
        app_other = Application.objects.create(name="Nachbarsystem")

        proj_1 = Project.objects.create(
            name="Ausbau 1",
            backend_tests_total=50,
            backend_tests_passed=50,
            backend_coverage_percent=86.5,
        )
        proj_2 = Project.objects.create(name="Fremdprojekt mit Beteiligung")

        # app_main ist Hauptanwendung in proj_1, aber nur beteiligt (is_primary=False) in proj_2
        ProjectApplication.objects.create(project=proj_1, application=app_main, is_primary=True)
        ProjectApplication.objects.create(project=proj_2, application=app_other, is_primary=True)
        ProjectApplication.objects.create(project=proj_2, application=app_main, is_primary=False)

        t1 = Task.objects.create(project=proj_1, title="Feature A", story_points=5, status="DONE")
        concept_thread = ProjectThread.objects.create(project=proj_1, title="Konzept", thread_kind="CONCEPT")
        PromptLog.objects.create(
            task=t1,
            model_name="claude-3-5-sonnet",
            prompt_purpose="CODE_REVIEW",
            user_prompt="u",
            response_text="r",
            tokens_used=1000,
            duration_ms=1500,
            triggered_by="morgan",
        )
        # Konzept-Prompt ohne Task über thread_id
        PromptLog.objects.create(
            task=None,
            thread=concept_thread,
            model_name="claude-3-5-sonnet",
            prompt_purpose="CONCEPT",
            user_prompt="c",
            response_text="r",
            tokens_used=2000,
            duration_ms=2500,
            triggered_by="morgan",
        )
        AgentExecutionRun.objects.create(
            task=t1,
            title="Lauf 1",
            model_name="worker-agy-cli",
            skill_used="tdd",
            status="SUCCESS",
            total_tokens=3000,
            total_duration_ms=4000,
            triggered_by="morgan",
        )

        # KI-Aufruf in proj_2 darf NICHT bei app_main gezählt werden (keine Doppelzählung!)
        t_other = Task.objects.create(project=proj_2, title="Fremd-Task", story_points=8, status="DONE")
        PromptLog.objects.create(
            task=t_other,
            model_name="claude-3-5-sonnet",
            prompt_purpose="CUSTOM",
            user_prompt="x",
            response_text="y",
            tokens_used=9000,
            duration_ms=1000,
            triggered_by="alex",
        )

        # Patch-Release ohne Projekt direkt an app_main
        ProjectRelease.objects.create(
            application=app_main,
            project=None,
            version="v1.0.1",
            title="Hotfix",
            release_kind="PATCH",
        )

        usage = self.client.get(
            f"/api/v1/projects/applications/{app_main.id}/usage?from={date.today().isoformat()}"
        ).json()
        self.assertEqual(usage["total_prompts"], 2)
        self.assertEqual(usage["total_runs"], 1)
        self.assertEqual(usage["total_tokens"], 6000)
        run = AgentExecutionRun.objects.get(total_tokens=3000)
        run.total_tokens = None
        run.save()
        unknown = self.client.get(f"/api/v1/projects/applications/{app_main.id}/usage").json()
        self.assertIsNone(unknown["total_tokens"])
        self.assertIsNone(unknown["estimated_cost_eur"])
        self.assertIsNone(unknown["by_person"][0]["tokens"])
        self.assertEqual({row["tokens"] for row in unknown["by_model"]}, {None, 3000})
        self.assertEqual({row["tokens"] for row in unknown["by_purpose"]}, {None, 1000, 2000})
        self.assertIsNone(unknown["by_project"][0]["tokens"])
        self.assertEqual(usage["total_story_points"], 5)
        self.assertEqual(usage["completed_story_points"], 5)
        self.assertEqual(usage["releases_count"], 1)
        self.assertEqual(usage["patch_releases_count"], 1)
        self.assertEqual(usage["backend_coverage_percent"], 86.5)
        self.assertEqual(usage["sbom_components_total"], 88)
        self.assertEqual(len(usage["involved_projects"]), 1)
        self.assertEqual(usage["involved_projects"][0]["project_name"], "Fremdprojekt mit Beteiligung")
