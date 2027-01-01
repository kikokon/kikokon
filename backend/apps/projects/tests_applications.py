"""Tests für den Anwendungskatalog, Abhängigkeiten und Projekt-Verknüpfungen (TH-12 / TW-37, TW-38)."""
import json
from django.test import TestCase
from config.test_client import ApiReader

from apps.projects.models import Project
from apps.projects.models_applications import Application, ApplicationDependency


class ApplicationsCatalogTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Infrastruktur-Rollout")

    def test_applications_route_does_not_collide_with_project_detail(self):
        res = self.client.get("/api/v1/projects/applications/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()), Application.objects.count())

    def test_lifecycle_values_match_th12(self):
        self.assertEqual(
            [c[0] for c in Application.LIFECYCLE_CHOICES],
            ["IN_DEVELOPMENT", "ON_TEST", "IN_OPERATION", "PHASE_OUT", "RETIRED"],
        )

    def test_create_list_filter_and_update_application(self):
        create_res = self.client.post(
            "/api/v1/projects/applications/",
            data=json.dumps(
                {
                    "name": "Keycloak IdP",
                    "description": "Zentraler Identity Provider",
                    "service_type": "IDP",
                    "lifecycle_status": "IN_OPERATION",
                    "criticality": "CRITICAL",
                    "technical_owner": "morgan",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(create_res.status_code, 201)
        app_id = create_res.json()["id"]

        # Doppelter Name -> 409
        dup_res = self.client.post(
            "/api/v1/projects/applications/",
            data=json.dumps({"name": "keycloak idp"}),
            content_type="application/json",
        )
        self.assertEqual(dup_res.status_code, 409)

        # Filter nach Typ und Suche
        self.assertEqual(
            len(self.client.get("/api/v1/projects/applications/?service_type=IDP").json()),
            1,
        )
        self.assertEqual(
            len(self.client.get("/api/v1/projects/applications/?service_type=FIREWALL").json()),
            0,
        )
        self.assertEqual(
            len(self.client.get("/api/v1/projects/applications/?q=Keycloak").json()),
            1,
        )

        # Update auf PHASE_OUT
        upd_res = self.client.put(
            f"/api/v1/projects/applications/{app_id}",
            data=json.dumps({"lifecycle_status": "PHASE_OUT", "business_owner": "Security-Team"}),
            content_type="application/json",
        )
        self.assertEqual(upd_res.status_code, 200)
        self.assertEqual(upd_res.json()["lifecycle_status"], "PHASE_OUT")
        self.assertEqual(upd_res.json()["business_owner"], "Security-Team")

    def test_self_dependency_rejected_and_mutual_dependencies_allowed(self):
        a = Application.objects.create(name="App A")
        b = Application.objects.create(name="App B")

        self_res = self.client.post(
            "/api/v1/projects/applications/dependencies",
            data=json.dumps({"source_id": str(a.id), "target_id": str(a.id), "kind": "USES"}),
            content_type="application/json",
        )
        self.assertEqual(self_res.status_code, 400)

        ab_res = self.client.post(
            "/api/v1/projects/applications/dependencies",
            data=json.dumps(
                {
                    "source_id": str(a.id),
                    "target_id": str(b.id),
                    "kind": "USES",
                    "status": "PROPOSED",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(ab_res.status_code, 201)
        dep_id = ab_res.json()["id"]

        ba_res = self.client.post(
            "/api/v1/projects/applications/dependencies",
            data=json.dumps({"source_id": str(b.id), "target_id": str(a.id), "kind": "USES"}),
            content_type="application/json",
        )
        self.assertEqual(ba_res.status_code, 201)

        # Duplikat derselben Richtung + Art -> 409
        dup_dep = self.client.post(
            "/api/v1/projects/applications/dependencies",
            data=json.dumps({"source_id": str(b.id), "target_id": str(a.id), "kind": "USES"}),
            content_type="application/json",
        )
        self.assertEqual(dup_dep.status_code, 409)

        # Vorgeschlagene Abhängigkeit bestätigen
        patch_res = self.client.patch(
            f"/api/v1/projects/applications/dependencies/{dep_id}",
            data=json.dumps({"status": "CONFIRMED"}),
            content_type="application/json",
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(patch_res.json()["status"], "CONFIRMED")
        self.assertEqual(ApplicationDependency.objects.get(id=dep_id).status, "CONFIRMED")

    def test_module_embedded_with_version(self):
        login_mod = Application.objects.create(name="Login-Modul", service_type="MODULE")
        app1 = Application.objects.create(name="App 1", service_type="APPLICATION")
        app2 = Application.objects.create(name="App 2", service_type="APPLICATION")

        for app, ver in ((app1, "2.3.1"), (app2, "2.4.0")):
            res = self.client.post(
                "/api/v1/projects/applications/dependencies",
                data=json.dumps(
                    {
                        "source_id": str(app.id),
                        "target_id": str(login_mod.id),
                        "kind": "EMBEDS",
                        "embedded_version": ver,
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(res.status_code, 201)

        deps = self.client.get(f"/api/v1/projects/applications/{login_mod.id}/dependencies").json()["incoming"]
        self.assertEqual(
            sorted((d["source_name"], d["embedded_version"]) for d in deps if d["kind"] == "EMBEDS"),
            [("App 1", "2.3.1"), ("App 2", "2.4.0")],
        )

    def test_project_links_replace_and_primary_rules(self):
        a = Application.objects.create(name="Z-Portal", lifecycle_status="IN_OPERATION")
        b = Application.objects.create(name="A-Gateway", lifecycle_status="IN_DEVELOPMENT")

        r = self.client.put(
            f"/api/v1/projects/applications/project-links/{self.project.id}",
            data=json.dumps({"application_ids": [str(a.id), str(b.id)], "primary_id": str(a.id)}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)

        proj_json = self.client.get(f"/api/v1/projects/{self.project.id}").json()
        self.assertEqual(proj_json["applications"][0]["id"], str(a.id))
        self.assertTrue(proj_json["applications"][0]["is_primary"])
        self.assertEqual(len(proj_json["applications"]), 2)

        # Hauptanwendung nicht in application_ids -> 400
        bad = self.client.put(
            f"/api/v1/projects/applications/project-links/{self.project.id}",
            data=json.dumps({"application_ids": [str(b.id)], "primary_id": str(a.id)}),
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)

        # Leeren aller Verknüpfungen -> 200
        clear = self.client.put(
            f"/api/v1/projects/applications/project-links/{self.project.id}",
            data=json.dumps({"application_ids": [], "primary_id": None}),
            content_type="application/json",
        )
        self.assertEqual(clear.status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/projects/{self.project.id}").json()["applications"], [])

    def test_project_without_applications_unchanged(self):
        self.assertEqual(self.client.get(f"/api/v1/projects/{self.project.id}").json()["applications"], [])

    def test_application_auto_derives_repo_path_and_task_override_isolates_repo(self):
        from unittest.mock import patch
        from apps.projects.models_applications import task_repo
        from apps.tasks.models import Task

        self.project.git_url = "http://192.0.2.221:3030/team/geraetesteuerung-ordner.git"
        self.project.repo_path = "/home/runner/repos/geraetesteuerung-ordner"
        self.project.save()

        with patch("apps.ai_assistant.worker_service.WorkerService.ensure_repo", return_value={"success": True}) as ensure_mock:
            res = self.client.post(
                "/api/v1/projects/applications/",
                data=json.dumps({
                    "name": "infra-inventar",
                    "service_type": "APPLICATION",
                    "lifecycle_status": "IN_OPERATION",
                    "git_url": "http://192.0.2.221:3030/team/infra-inventar.git",
                }),
                content_type="application/json",
            )
        self.assertEqual(res.status_code, 201)
        data = res.json()
        self.assertEqual(data["repo_path"], "/home/runner/repos/infra-inventar")
        ensure_mock.assert_not_called()

        hof_app = Application.objects.get(id=data["id"])
        task = Task.objects.create(
            title="INVENTAR.md pflegen",
            project=self.project,
            application=hof_app,
        )
        self.assertEqual(
            task_repo(task),
            ("http://192.0.2.221:3030/team/infra-inventar.git", "/home/runner/repos/infra-inventar"),
        )

        # Hat eine abweichende Ziel-Anwendung noch keinen repo_path, darf NICHT das Projekt-Repo geleakt werden
        no_repo_app = Application.objects.create(
            name="Nur-Doku-App",
            git_url="http://192.0.2.221:3030/team/other.git",
            repo_path="",
        )
        task.application = no_repo_app
        self.assertEqual(task_repo(task), ("http://192.0.2.221:3030/team/other.git", ""))

    def test_sync_forgejo_inventory_needs_configured_repo(self):
        from unittest.mock import patch
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        cfg.concept_inventory_git_url = ""
        cfg.save(update_fields=["concept_inventory_git_url"])
        with patch("apps.ai_assistant.inventory_context.fetch_raw") as fetch:
            res = self.client.post(
                "/api/v1/projects/applications/sync-forgejo-inventory",
                data=json.dumps({"dry_run": True}),
                content_type="application/json",
            )
        self.assertEqual(res.status_code, 400)
        self.assertIn("Inventar-Repo (Git-URL auf Forgejo)", res.json()["detail"])
        fetch.assert_not_called()

    def test_sync_forgejo_inventory_endpoint_dry_run_and_apply(self):
        from unittest.mock import patch
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        cfg.concept_inventory_git_url = "http://192.0.2.221:3030/team/infra-inventar.git"
        cfg.save(update_fields=["concept_inventory_git_url"])

        sample_md = "## 1. Geräte\n\n| Gerät | IP | Beschreibung |\n|---|---|---|\n| Fronius GEN24 | 192.0.2.123 | Wechselrichter |\n"
        with patch("apps.ai_assistant.inventory_context.fetch_raw", return_value=sample_md):
            dry = self.client.post(
                "/api/v1/projects/applications/sync-forgejo-inventory",
                data=json.dumps({"dry_run": True}),
                content_type="application/json",
            )
            self.assertEqual(dry.status_code, 200)
            self.assertTrue(dry.json()["dry_run"])
            self.assertEqual(dry.json()["applications_found"], 1)
            self.assertFalse(Application.objects.filter(name="Fronius GEN24").exists())

            real = self.client.post(
                "/api/v1/projects/applications/sync-forgejo-inventory",
                data=json.dumps({"dry_run": False}),
                content_type="application/json",
            )
            self.assertEqual(real.status_code, 200)
            self.assertEqual(real.json()["created"], 1)
            self.assertTrue(Application.objects.filter(name="Fronius GEN24").exists())
