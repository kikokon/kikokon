import json
from datetime import timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4
from django.db import connection
from config.test_client import ApiReader
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.client import Client
from django.utils import timezone

from apps.projects.models import Application, Project, ProjectRelease, ProjectStage, ProjectThread, ReleaseStageDeployment
from apps.projects.services_forgejo import sync_project_with_forgejo, sync_release_milestone_to_forgejo
from apps.tasks.models import Task
from apps.tasks.services_forgejo import ForgejoSyncError, sync_task_to_forgejo
from apps.cicd.services_forgejo import process_forgejo_webhook


from .tests_release_promotion import mock_verified_release_targets


class ForgejoSyncAndReleaseTests(TestCase):
    def setUp(self):
        self.client = ApiReader(HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER")
        self.project = Project.objects.create(
            name="Förderportal Solardach",
            git_url="http://192.0.2.221:3030/morgan/foerderportal-solardach.git",
        )
        self.stage_test = ProjectStage.objects.create(
            project=self.project,
            name="test",
            stage_type="staging",
            order=0,
        )
        self.stage_prod = ProjectStage.objects.create(
            project=self.project,
            name="prod",
            stage_type="production",
            order=1,
        )
        self.task = Task.objects.create(
            project=self.project,
            title="Upload-Button für PDF-Rechnung hinzufügen",
            description="Anwender können Rechnungen direkt im Portal hochladen.",
            category="FRONTEND_UI",
            status="TODO",
        )

    def test_release_core_fields_and_stage_deployment_are_exposed_by_api(self):
        response = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/",
            data=json.dumps({
                "version": "v2.0.0",
                "title": "Major",
                "goal": "Ein Satz als Release-Ziel.",
                "target_date": "2027-01-15",
                "target_date_kind": "SOFT",
                "constraints": "Keine Downtime",
                "release_kind": "HOTFIX",
                "target_branch": "hotfix/2.0.0",
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload["goal"], "Ein Satz als Release-Ziel.")
        self.assertEqual(payload["target_date_kind"], "SOFT")
        self.assertEqual(payload["constraints"], "Keine Downtime")
        self.assertEqual(payload["target_branch"], "hotfix/2.0.0")
        self.assertEqual(payload["release_kind"], "HOTFIX")

        self.assertEqual(self.stage_test.role, "TEST")
        self.assertEqual(self.stage_prod.role, "PROD")
        stage = ProjectStage.objects.create(project=self.project, name="prod-live", stage_type="production")
        self.assertEqual(stage.role, "PROD")
        stage.deployed_image = "sha256:abc123"
        stage.save()
        self.assertEqual(stage.deployed_image, "sha256:abc123")

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030", FORGEJO_API_TOKEN="secret-tok")
    @patch("apps.tasks.services_forgejo.requests.post")
    def test_sync_task_to_forgejo_is_idempotent(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 201
        mock_resp.json.return_value = {
            "number": 12,
            "html_url": "http://192.0.2.221:3030/morgan/foerderportal-solardach/issues/12",
        }
        mock_post.return_value = mock_resp

        synced = sync_task_to_forgejo(self.task)
        self.assertEqual(synced.forgejo_issue_number, 12)
        self.assertIn("/issues/12", synced.forgejo_issue_url)
        self.assertEqual(mock_post.call_count, 1)

        # Zweiter Aufruf darf kein zweites Issue anlegen
        synced_again = sync_task_to_forgejo(synced)
        self.assertEqual(synced_again.forgejo_issue_number, 12)
        self.assertEqual(mock_post.call_count, 1)

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030", FORGEJO_API_TOKEN="secret-tok")
    def test_sync_rejects_non_forgejo_host(self):
        self.project.git_url = "https://evil.example.com/owner/repo.git"
        self.project.save()
        with self.assertRaises(ForgejoSyncError):
            sync_task_to_forgejo(self.task)

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030")
    def test_forgejo_pr_merge_keeps_review_and_marks_release_ready(self):
        self.task.forgejo_issue_number = 7
        self.task.save()
        release = ProjectRelease.objects.create(
            project=self.project,
            version="v1.4.0",
            title="November-Update",
        )
        self.task.release = release
        self.task.save()

        # PR opened -> REVIEW
        res_open = process_forgejo_webhook(
            "pull_request",
            {
                "action": "opened",
                "pull_request": {
                    "number": 21,
                    "title": "Fix #7 Upload-Button",
                    "body": "",
                    "html_url": "http://192.0.2.221:3030/morgan/foerderportal-solardach/pulls/21",
                    "merged": False,
                },
                "repository": {"html_url": "http://192.0.2.221:3030/morgan/foerderportal-solardach"},
            },
        )
        self.assertTrue(res_open["handled"])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "REVIEW")
        self.assertFalse(self.task.forgejo_pr_merged)

        # PR merged -> Code ist in main: forgejo_pr_merged=True, Task bleibt in REVIEW, Release wird READY
        res_merge = process_forgejo_webhook(
            "pull_request",
            {
                "action": "closed",
                "pull_request": {
                    "number": 21,
                    "title": "Fix #7 Upload-Button",
                    "body": "",
                    "html_url": "http://192.0.2.221:3030/morgan/foerderportal-solardach/pulls/21",
                    "merged": True,
                },
                "repository": {"html_url": "http://192.0.2.221:3030/morgan/foerderportal-solardach"},
            },
        )
        self.assertTrue(res_merge["merged"])
        self.task.refresh_from_db()
        release.refresh_from_db()
        self.assertEqual(self.task.status, "REVIEW")
        self.assertTrue(self.task.forgejo_pr_merged)
        self.assertEqual(release.status, "READY")

    def test_release_notes_draft_and_po_stage_deploy_flow(self):
        self.task.forgejo_pr_merged = True
        self.task.status = "REVIEW"
        self.task.save()

        # 1. Release anlegen
        resp_create = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/",
            data=json.dumps({"version": "v1.4.0", "title": "Herbst-Update"}),
            content_type="application/json",
        )
        self.assertEqual(resp_create.status_code, 200)
        rel_id = resp_create.json()["id"]

        # 2. Task zuordnen
        resp_assign = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{rel_id}/tasks",
            data=json.dumps({"task_ids": [str(self.task.id)]}),
            content_type="application/json",
        )
        self.assertEqual(resp_assign.status_code, 200)
        self.assertEqual(resp_assign.json()["tasks_total"], 1)
        self.assertEqual(resp_assign.json()["tasks_merged"], 1)

        # 3. Leicht lesbarer Enduser-Bericht generieren
        resp_notes = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{rel_id}/release-notes-draft", content_type="application/json"
        )
        self.assertEqual(resp_notes.status_code, 200)
        notes = resp_notes.json()["release_notes_user"]
        self.assertIn("Update v1.4.0: Herbst-Update", notes)
        self.assertIn("Upload-Button für PDF-Rechnung hinzufügen", notes)

        with mock_verified_release_targets(self.stage_test, self.stage_prod):
            # 4. PO deployt auf Test (Tasks bleiben noch REVIEW)
            resp_test = self.client.post(
                f"/api/v1/projects/{self.project.id}/releases/{rel_id}/deploy",
                data=json.dumps({"stage_id": str(self.stage_test.id), "mark_tasks_done": False}),
                content_type="application/json",
            )
            self.assertEqual(resp_test.status_code, 200)
            self.assertEqual(resp_test.json()["release_status"], "DEPLOYED_TEST")
            self.stage_test.refresh_from_db()
            self.assertEqual(self.stage_test.current_release_version, "v1.4.0")
            self.task.refresh_from_db()
            self.assertEqual(self.task.status, "REVIEW")

            # 5. PO deployt auf Prod: REVIEW mit gemergtem PR gilt als freigegeben (TW-498), Task -> DONE
            resp_prod = self.client.post(
                f"/api/v1/projects/{self.project.id}/releases/{rel_id}/deploy",
                data=json.dumps({"stage_id": str(self.stage_prod.id), "mark_tasks_done": True}),
                content_type="application/json",
            )
            self.assertEqual(resp_prod.status_code, 200)
            self.assertTrue(resp_prod.json()["success"])
            self.assertEqual(resp_prod.json()["release_status"], "DEPLOYED_PROD")
            self.stage_prod.refresh_from_db()
            self.assertEqual(self.stage_prod.current_release_version, "v1.4.0")
            self.task.refresh_from_db()
            self.assertEqual(self.task.status, "DONE")

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030", FORGEJO_API_TOKEN="secret-tok")
    @patch("requests.patch")
    @patch("requests.post")
    @patch("requests.get")
    def test_sync_project_with_forgejo_issues_and_wiki(
        self, mock_get, mock_post, mock_patch
    ):
        ProjectThread.objects.create(
            project=self.project,
            title="Förderantrag PDF",
            objective="PDF-Export für Anträge",
            documentation_markdown="## ADR\nWeasyPrint wird genutzt.",
        )

        # Outbound task -> issue #12 UND Wiki POST /wiki/new
        post_resp = MagicMock()
        post_resp.status_code = 201
        post_resp.json.return_value = {
            "number": 12,
            "html_url": "http://192.0.2.221:3030/morgan/foerderportal-solardach/issues/12",
        }
        mock_post.return_value = post_resp

        # GET issues + GET wiki/pages
        def fake_get(url, **kwargs):
            r = MagicMock()
            r.status_code = 200
            if "/issues" in url:
                r.json.return_value = [
                    {"number": 12, "title": "[TW] Upload-Button", "body": "", "state": "open", "html_url": "..."},
                    {"number": 15, "title": "Neues Entwickler-Issue", "body": "Details", "state": "open", "html_url": "http://192.0.2.221:3030/morgan/foerderportal-solardach/issues/15"},
                    {"number": 16, "title": "PR als Issue-Objekt", "body": "", "state": "open", "pull_request": {"merged": False}},
                ]
            else:
                r.json.return_value = [{"title": "Home", "sub_url": "Home"}]
            return r

        mock_get.side_effect = fake_get

        ok_resp = MagicMock()
        ok_resp.status_code = 201
        mock_patch.return_value = ok_resp

        res = sync_project_with_forgejo(self.project)
        self.assertEqual(res["issues_created"], 1)
        self.assertEqual(res["issues_imported"], 1)  # #15 importiert, #12 dedupliziert, #16 (PR) ignoriert
        self.assertEqual(res["wiki_pages_synced"], 2)  # Home (PATCH) + Thread-Förderantrag-PDF (POST)
        self.assertEqual(mock_patch.call_count, 1)
        self.assertEqual(mock_post.call_count, 2)  # 1x Issue + 1x Wiki-Seite
        self.assertTrue(Task.objects.filter(project=self.project, forgejo_issue_number=15).exists())

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030", FORGEJO_API_TOKEN="secret-tok")
    @patch("requests.patch")
    @patch("requests.post")
    @patch("requests.get")
    def test_sync_release_milestone_creates_assigns_and_closes_on_prod(
        self, mock_get, mock_post, mock_patch
    ):
        self.task.forgejo_issue_number = 12
        self.task.save()
        release = ProjectRelease.objects.create(
            project=self.project,
            version="v2.0.0",
            title="Prod-Release",
            status="DEPLOYED_PROD",
        )
        self.task.release = release
        self.task.save()

        get_resp = MagicMock()
        get_resp.status_code = 200
        get_resp.json.return_value = []
        mock_get.return_value = get_resp

        post_resp = MagicMock()
        post_resp.status_code = 201
        post_resp.json.return_value = {"id": 42}
        mock_post.return_value = post_resp

        patch_resp = MagicMock()
        patch_resp.status_code = 200
        mock_patch.return_value = patch_resp

        ms_id = sync_release_milestone_to_forgejo(release, close_if_prod=True)
        self.assertEqual(ms_id, 42)
        release.refresh_from_db()
        self.assertEqual(release.forgejo_milestone_id, 42)
        # 1x Issue-Milestone zuweisen + 1x Milestone auf closed setzen
        self.assertEqual(mock_patch.call_count, 2)

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030", FORGEJO_API_TOKEN="secret-tok")
    @patch("requests.patch")
    @patch("requests.post")
    @patch("requests.get")
    def test_sync_release_to_forgejo_releases_creates_and_updates(
        self, mock_get, mock_post, mock_patch
    ):
        from .services_forgejo import sync_release_to_forgejo_releases

        release = ProjectRelease.objects.create(
            project=self.project,
            version="2.1.0",
            git_tag="v2.1.0",
            title="Herbst-Release",
            status="DEPLOYED_PROD",
            release_notes_user="Neue Doku-Funktionen für Endanwender.",
        )

        # 1. Noch nicht vorhanden -> POST /releases
        get_404 = MagicMock()
        get_404.status_code = 404
        mock_get.return_value = get_404

        post_201 = MagicMock()
        post_201.status_code = 201
        post_201.json.return_value = {"id": 99}
        mock_post.return_value = post_201

        rel_id = sync_release_to_forgejo_releases(release)
        self.assertEqual(rel_id, 99)
        self.assertEqual(mock_post.call_count, 1)
        self.assertTrue(mock_get.call_args.args[0].endswith("/releases/tags/v2.1.0"))

        # 2. Bereits vorhanden -> PATCH /releases/99
        get_200 = MagicMock()
        get_200.status_code = 200
        get_200.json.return_value = {"id": 99}
        mock_get.return_value = get_200

        patch_200 = MagicMock()
        patch_200.status_code = 200
        mock_patch.return_value = patch_200

        rel_id_updated = sync_release_to_forgejo_releases(release)
        self.assertEqual(rel_id_updated, 99)
        self.assertEqual(mock_patch.call_count, 1)


    def test_deploy_prod_resolves_linked_servicedesk_tickets(self):
        from apps.servicedesk.models import ServiceDeskTicket
        from apps.projects.models import ProjectRelease, ProjectStage
        from apps.tasks.models import Task

        prod_stage = ProjectStage.objects.create(
            project=self.project,
            name="Prod",
            stage_type="production",
        )
        task = Task.objects.create(title="Fix Login Bug", project=self.project, status="APPROVED")
        ticket = ServiceDeskTicket.objects.create(
            helix_ticket_id="INC999001",
            title="Login kaputt",
            description="500 Error beim Login",
            project=self.project,
            created_task=task,
            status="TASK_CREATED",
        )
        rel = ProjectRelease.objects.create(
            project=self.project,
            version="v3.0.0",
            title="Stabilitäts-Release",
            release_notes_user="Login-Fehler behoben.",
        )
        rel.tasks.add(task)

        with mock_verified_release_targets(self.stage_test, prod_stage):
            tested = self.client.post(
                f"/api/v1/projects/{self.project.id}/releases/{rel.id}/deploy",
                {"stage_id": str(self.stage_test.id)},
                content_type="application/json",
            )
            self.assertTrue(tested.json()["success"])
            resp = self.client.post(
                f"/api/v1/projects/{self.project.id}/releases/{rel.id}/deploy",
                data=json.dumps({"stage_id": str(prod_stage.id), "mark_tasks_done": True}),
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "RESOLVED")
        self.assertIn("v3.0.0", ticket.faq_solution_proposal)
        self.assertIn("Login-Fehler behoben.", ticket.faq_solution_proposal)


    def test_draft_release_semver_assignment_and_chronological_order(self):
        from apps.projects.models import ProjectRelease

        ProjectRelease.objects.create(project=self.project, version="v1.2.3", title="Basis", target_date="2026-12-10")

        # 1. Create release without version -> DRAFT-1
        resp_create = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/",
            data=json.dumps({"title": "Dezember-Patch", "target_date": "2026-12-05"}),
            content_type="application/json",
        )
        self.assertEqual(resp_create.status_code, 200)
        draft = resp_create.json()
        self.assertEqual(draft["version"], "DRAFT-1")

        # 2. Check SemVer preview
        preview = self.client.get(f"/api/v1/projects/{self.project.id}/releases/semver-preview").json()
        self.assertEqual(preview["current_highest"], "v1.2.3")
        self.assertEqual(preview["next_patch"], "v1.2.4")
        self.assertEqual(preview["next_minor"], "v1.3.0")
        self.assertEqual(preview["next_major"], "v2.0.0")

        # 3. Assign MINOR version afterward
        resp_assign = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{draft['id']}/assign-version",
            data=json.dumps({"bump_type": "MINOR"}),
            content_type="application/json",
        )
        self.assertEqual(resp_assign.status_code, 200)
        self.assertEqual(resp_assign.json()["version"], "v1.3.0")
        self.assertEqual(resp_assign.json()["git_tag"], "v1.3.0")

        # 4. Chronological order by target_date (2026-12-05 before 2026-12-10)
        listed = self.client.get(f"/api/v1/projects/{self.project.id}/releases/").json()
        self.assertEqual([r["version"] for r in listed], ["v1.3.0", "v1.2.3"])

    def test_stage_role_and_deployed_image_api_preserves_explicit_role(self):
        # 1. Production stage without explicit role defaults to PROD
        resp_auto = self.client.post(
            f"/api/v1/projects/{self.project.id}/stages/",
            data=json.dumps({"name": "prod-auto", "stage_type": "production"}),
            content_type="application/json",
        )
        self.assertEqual(resp_auto.status_code, 200, resp_auto.content)
        self.assertEqual(resp_auto.json()["role"], "PROD")
        self.assertEqual(resp_auto.json()["deployed_image"], "")

        # 2. Production-typed stage with explicit role=TEST must keep role=TEST
        resp_explicit = self.client.post(
            f"/api/v1/projects/{self.project.id}/stages/",
            data=json.dumps({
                "name": "prod-mirror",
                "stage_type": "production",
                "role": "TEST",
                "deployed_image": "registry.local/app:rc-1",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_explicit.status_code, 200, resp_explicit.content)
        explicit_data = resp_explicit.json()
        self.assertEqual(explicit_data["role"], "TEST")
        self.assertEqual(explicit_data["deployed_image"], "registry.local/app:rc-1")

        # 3. Updating role and deployed_image via PUT
        resp_upd = self.client.put(
            f"/api/v1/projects/{self.project.id}/stages/{explicit_data['id']}",
            data=json.dumps({
                "name": "prod-mirror",
                "stage_type": "production",
                "role": "PROD",
                "deployed_image": "sha256:deadbeef",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_upd.status_code, 200, resp_upd.content)
        self.assertEqual(resp_upd.json()["role"], "PROD")
        self.assertEqual(resp_upd.json()["deployed_image"], "sha256:deadbeef")

        # 4. Application stage endpoints expose and accept role + deployed_image
        app = Application.objects.create(name="Solardach Web")
        resp_app_stage = self.client.post(
            f"/api/v1/projects/applications/{app.id}/stages",
            data=json.dumps({
                "name": "app-prod-sim",
                "stage_type": "production",
                "role": "TEST",
                "deployed_image": "registry.local/solardach:1.0.0",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_app_stage.status_code, 200, resp_app_stage.content)
        self.assertEqual(resp_app_stage.json()["role"], "TEST")
        self.assertEqual(resp_app_stage.json()["deployed_image"], "registry.local/solardach:1.0.0")

    def test_release_core_fields_create_update_base_release_and_validation(self):
        base = ProjectRelease.objects.create(
            project=self.project,
            version="v1.0.0",
            title="Initiales Release",
        )

        # Create hotfix linked to base_release
        resp_create = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/",
            data=json.dumps({
                "version": "v1.0.1",
                "title": "Hotfix Login",
                "goal": "Login-Crash bei Sonderzeichen sofort beheben.",
                "target_date": "2026-12-20",
                "target_date_kind": "FIXED",
                "constraints": "Keine Schema-Migration",
                "release_kind": "HOTFIX",
                "target_branch": "hotfix/1.0.1",
                "base_release_id": str(base.id),
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_create.status_code, 200, resp_create.content)
        created = resp_create.json()
        self.assertEqual(created["base_release_id"], str(base.id))
        self.assertEqual(created["target_branch"], "hotfix/1.0.1")

        # Update fields and guard null on non-nullable fields while allowing nullable base_release_id=None
        resp_upd = self.client.put(
            f"/api/v1/projects/{self.project.id}/releases/{created['id']}",
            data=json.dumps({
                "goal": "Aktualisiertes Release-Ziel.",
                "target_date_kind": "SOFT",
                "constraints": None,
                "target_branch": "main",
                "base_release_id": None,
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_upd.status_code, 200, resp_upd.content)
        updated = resp_upd.json()
        self.assertEqual(updated["goal"], "Aktualisiertes Release-Ziel.")
        self.assertEqual(updated["target_date_kind"], "SOFT")
        self.assertEqual(updated["constraints"], "Keine Schema-Migration")
        self.assertEqual(updated["target_branch"], "main")
        self.assertIsNone(updated["base_release_id"])

        # Self-referencing base_release_id -> HTTP 400
        resp_self = self.client.put(
            f"/api/v1/projects/{self.project.id}/releases/{created['id']}",
            data=json.dumps({"base_release_id": created["id"]}),
            content_type="application/json",
        )
        self.assertEqual(resp_self.status_code, 400, resp_self.content)

        # Unknown base_release_id -> HTTP 400 (not 500 IntegrityError)
        resp_unknown = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/",
            data=json.dumps({
                "version": "v1.0.2",
                "title": "Ungültige Basis",
                "base_release_id": str(uuid4()),
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_unknown.status_code, 400, resp_unknown.content)

        # Application release endpoint accepts and returns all new core fields
        app = Application.objects.create(name="Solardach API")
        resp_app_rel = self.client.post(
            f"/api/v1/projects/applications/{app.id}/releases",
            data=json.dumps({
                "version": "v1.0.3",
                "title": "App Hotfix",
                "goal": "Schneller Fix für API-Timeout.",
                "target_date": "2026-12-22",
                "target_date_kind": "SOFT",
                "constraints": "Nur Backend",
                "release_kind": "HOTFIX",
                "target_branch": "hotfix/1.0.3",
                "base_release_id": str(base.id),
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_app_rel.status_code, 201, resp_app_rel.content)
        app_rel = resp_app_rel.json()
        self.assertEqual(app_rel["goal"], "Schneller Fix für API-Timeout.")
        self.assertEqual(app_rel["target_date_kind"], "SOFT")
        self.assertEqual(app_rel["constraints"], "Nur Backend")
        self.assertEqual(app_rel["target_branch"], "hotfix/1.0.3")
        self.assertEqual(app_rel["base_release_id"], str(base.id))

    def test_release_stage_deployment_records_image_and_exposes_typed_deployments(self):
        rel = ProjectRelease.objects.create(project=self.project, version="v2.5.0", title="Image-Tracking-Release")
        url = f"/api/v1/projects/{self.project.id}/releases/{rel.id}/deploy"
        custom_prod = ProjectStage.objects.create(
            project=self.project, name="kunden-live", stage_type="custom", role="PROD",
        )
        self.task.release = rel
        self.task.status = "REVIEW"
        self.task.save()
        refs = [{"web": "registry.test/team/web@sha256:" + digest * 64} for digest in ("a", "b")]

        with mock_verified_release_targets(self.stage_test, custom_prod) as resolve:
            for index, image_refs in enumerate(refs):
                resolve.return_value = (image_refs, image_refs)
                response = self.client.post(
                    url,
                    {"stage_id": str(self.stage_test.id), "deployed_image": f"caller-text-{index}"},
                    content_type="application/json",
                )
                self.assertTrue(response.json()["success"])
                deployment = ReleaseStageDeployment.objects.filter(release=rel, stage=self.stage_test).first()
                self.assertEqual(deployment.deployed_image, image_refs["web"])
                if index == 0:
                    ReleaseStageDeployment.objects.filter(pk=deployment.pk).update(
                        deployed_at=timezone.now() - timedelta(hours=2),
                    )

            self.stage_test.refresh_from_db()
            self.assertEqual(self.stage_test.deployed_image, refs[1]["web"])
            listed = self.client.get(f"/api/v1/projects/{self.project.id}/releases/").json()
            deployments = next(item for item in listed if item["id"] == str(rel.id))["stage_deployments"]
            self.assertEqual([item["image_refs"] for item in deployments], refs[::-1])
            self.assertEqual([item["source_image_refs"] for item in deployments], refs[::-1])
            self.assertEqual(deployments[0]["stage_id"], str(self.stage_test.id))
            self.assertEqual(deployments[0]["stage_name"], "test")
            self.assertEqual(deployments[0]["stage_role"], "TEST")
            self.assertEqual(deployments[0]["status"], "CONFIRMED")
            self.assertTrue(deployments[0]["deployed_at"])

            payload = {"stage_id": str(custom_prod.id)}
            blocked = self.client.post(url, payload, content_type="application/json")
            self.assertFalse(blocked.json()["success"])
            self.assertIn("Prod-Release-Gate blockiert", blocked.json()["message"])

            self.task.status = "APPROVED"
            self.task.save(update_fields=["status"])
            with (
                patch("apps.projects.services_forgejo.sync_release_milestone_to_forgejo") as mock_ms,
                patch("apps.projects.services_forgejo.sync_release_to_forgejo_releases") as mock_rel,
            ):
                ok = self.client.post(url, payload, content_type="application/json")
                self.assertTrue(ok.json()["success"])
                self.assertEqual(ok.json()["release_status"], "DEPLOYED_PROD")
                mock_ms.assert_called_once()
                mock_rel.assert_called_once()


class ReleaseStageMigration0026Tests(TransactionTestCase):
    """Prüft Migration 0026 vorwärts und rückwärts inkl. Bestandsdaten (SQLite/PostgreSQL-kompatibel)."""

    def test_migration_0026_forward_and_backward_preserves_existing_data(self):
        migrate_from = [("projects", "0025_concept_related_applications")]
        migrate_to = [("projects", "0026_release_core_fields_and_stage_deployments")]

        executor = MigrationExecutor(connection)
        executor.migrate(migrate_from)
        old_apps = executor.loader.project_state(migrate_from).apps

        OldProject = old_apps.get_model("projects", "Project")
        OldStage = old_apps.get_model("projects", "ProjectStage")
        OldRelease = old_apps.get_model("projects", "ProjectRelease")

        proj = OldProject.objects.create(name="Bestandsprojekt")
        prod_stage = OldStage.objects.create(project=proj, name="prod", stage_type="production", order=1)
        test_stage = OldStage.objects.create(project=proj, name="staging", stage_type="staging", order=0)
        rel = OldRelease.objects.create(project=proj, version="v1.0.0", title="Bestandsrelease")

        try:
            # Forward: 0025 -> 0026
            executor = MigrationExecutor(connection)
            executor.migrate(migrate_to)
            new_apps = executor.loader.project_state(migrate_to).apps

            NewStage = new_apps.get_model("projects", "ProjectStage")
            NewRelease = new_apps.get_model("projects", "ProjectRelease")
            NewDeployment = new_apps.get_model("projects", "ReleaseStageDeployment")

            migrated_prod = NewStage.objects.get(pk=prod_stage.pk)
            migrated_test = NewStage.objects.get(pk=test_stage.pk)
            migrated_rel = NewRelease.objects.get(pk=rel.pk)

            self.assertEqual(migrated_prod.role, "PROD")
            self.assertEqual(migrated_prod.deployed_image, "")
            self.assertEqual(migrated_test.role, "TEST")
            self.assertEqual(migrated_test.deployed_image, "")

            self.assertEqual(migrated_rel.goal, "")
            self.assertEqual(migrated_rel.target_date_kind, "FIXED")
            self.assertEqual(migrated_rel.constraints, "")
            self.assertEqual(migrated_rel.target_branch, "main")
            self.assertIsNone(migrated_rel.base_release_id)
            self.assertEqual(migrated_rel.release_kind, "FEATURE")

            NewDeployment.objects.create(
                release=migrated_rel,
                stage=migrated_prod,
                deployed_image="registry.local/app:v1.0.0",
            )

            # Backward: 0026 -> 0025
            executor = MigrationExecutor(connection)
            executor.migrate(migrate_from)
            reverted_apps = executor.loader.project_state(migrate_from).apps
            RevertedStage = reverted_apps.get_model("projects", "ProjectStage")
            RevertedRelease = reverted_apps.get_model("projects", "ProjectRelease")
            self.assertTrue(RevertedStage.objects.filter(pk=prod_stage.pk).exists())
            self.assertTrue(RevertedRelease.objects.filter(pk=rel.pk).exists())
        finally:
            # Restore the latest schema for subsequent tests.
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())


class ReleaseDeploymentEvidenceMigrationTests(TransactionTestCase):
    def test_existing_digest_text_is_preserved_without_becoming_evidence(self):
        migrate_from = [("projects", "0027_allow_repeated_release_stage_deployments")]
        migrate_to = [("projects", "0028_release_deployment_evidence")]
        executor = MigrationExecutor(connection)
        try:
            executor.migrate(migrate_from)
            old_apps = executor.loader.project_state(migrate_from).apps
            project = old_apps.get_model("projects", "Project").objects.create(name="Bestand")
            stage = old_apps.get_model("projects", "ProjectStage").objects.create(project=project, name="Test")
            release = old_apps.get_model("projects", "ProjectRelease").objects.create(
                project=project, version="1", title="Bestand",
            )
            previous_text = "registry.test/team/web@sha256:" + "a" * 64
            deployed = old_apps.get_model("projects", "ReleaseStageDeployment").objects.create(
                release=release, stage=stage, deployed_image=previous_text,
            )
            executor = MigrationExecutor(connection)
            executor.migrate(migrate_to)
            new_apps = executor.loader.project_state(migrate_to).apps
            row = new_apps.get_model("projects", "ReleaseStageDeployment").objects.get(pk=deployed.pk)
            self.assertEqual(row.status, "UNVERIFIED")
            self.assertEqual(row.stage_role, "")
            self.assertEqual(row.deployed_image, previous_text)
            self.assertEqual(row.image_refs, {})
            self.assertEqual(row.source_image_refs, {})
            self.assertEqual(row.deploy_url, "")
            self.assertFalse(row.mark_tasks_done)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
