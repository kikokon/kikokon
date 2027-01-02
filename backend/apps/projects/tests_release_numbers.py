"""TW-895: Versionsnummer vorschlagen, prüfen und vor dem Promote auf Prod verlangen."""
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.git_server.errors import GitServerError
from apps.projects.models import Project, ProjectRelease, ProjectStage
from apps.projects.models_applications import Application, ProjectApplication
from apps.projects.schemas import ReleaseDeployOut

READ = "apps.projects.release_numbers.git_server"


@override_settings(KIKOKON_API_TOKEN="test-nur-lokal", KIKOKON_API_TOKEN_ROLE="ADMIN")
class ReleaseNumberTests(TestCase):
    def setUp(self):
        self.application = Application.objects.create(name="Kasse", git_url="https://git.example.org/team/kasse.git")
        self.project = Project.objects.create(name="Kasse neu")
        ProjectApplication.objects.create(project=self.project, application=self.application, is_primary=True)
        self.test, self.prod = (
            ProjectStage.objects.create(project=self.project, name=role.lower(), stage_type=kind, role=role)
            for role, kind in (("TEST", "staging"), ("PROD", "production"))
        )
        self.deployed = self.release("v1.1.0", status="DEPLOYED_PROD", deployed_prod_at=timezone.now())
        self.draft = self.release("DRAFT-44")
        server = patch(READ)
        self.read = server.start().return_value.read_file
        self.read.side_effect = GitServerError("fehlt")
        self.addCleanup(server.stop)

    def release(self, version, **values):
        return ProjectRelease.objects.create(
            project=self.project, application=self.application, version=version, title=version, **values)

    def request(self, method, path, body=None, base=None):
        base = base or f"/api/v1/projects/{self.project.id}"
        return getattr(self.client, method)(
            f"{base}/releases/{path}", body, content_type="application/json", HTTP_AUTHORIZATION="Bearer test-nur-lokal")

    def bases(self):
        return f"/api/v1/projects/{self.project.id}", f"/api/v1/projects/applications/{self.application.id}"

    def assign(self, release, base=None, **body):
        return self.request("post", f"{release.id}/assign-version", body, base)

    def preview(self, release, base=None, stage=None):
        response = self.client.get(
            f"{base or self.bases()[0]}/releases/semver-preview?release_id={release.id}" + (f"&stage_id={stage.id}" if stage else ""), HTTP_AUTHORIZATION="Bearer test-nur-lokal")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def deploy(self, release, stage, base=None, **body):
        """Antwort und ob tatsächlich ausgerollt wurde"""
        done = ReleaseDeployOut(
            success=True, message="ok", release_version=release.version, release_status="", stage_name=stage.name)
        with patch("apps.projects.router.deploy_release", return_value=done) as deploy, \
                patch("apps.projects.router.release_stage_target_block_reason", return_value=""), \
                patch("apps.projects.router.git_server"), patch("apps.projects.router.note_self_promote"):
            response = self.request("post", f"{release.id}/deploy", {"stage_id": str(stage.id), **body}, base)
        return response, deploy.called

    def test_suggestion_and_assigned_number_are_the_same(self):
        for base in self.bases():
            for version in ("DRAFT-44", "v1.2.0", "v3.0.0"):
                for kind in ("patch", "minor", "major"):
                    with self.subTest(base=base, version=version, kind=kind):
                        ProjectRelease.objects.filter(pk=self.draft.pk).update(version=version)
                        suggested = self.preview(self.draft, base)[f"next_{kind}"]
                        response = self.assign(self.draft, base, bump_type=kind.upper())
                        self.assertEqual(response.json()["version"], suggested)

    def test_own_number(self):
        self.release("v2.0.0")
        for number, status in (
            ("v1.2.0", 200), ("1.2.0", 200), (" V1.10.3 ", 200), ("v3.0.0", 200),
            ("1.2", 400), ("v01.2.0", 400), ("v1.2.0-rc1", 400), ("DRAFT-44", 400), ("vx", 400), ("v1.2.3\n4", 400),
            # vergeben, auch in anderer Schreibweise, oder kleiner als die höchste ausgerollte Nummer
            ("v2.0.0", 409), ("2.0.0", 409), ("v1.1.0", 409), ("v1.0.9", 400),
        ):
            with self.subTest(number):
                ProjectRelease.objects.filter(pk=self.draft.pk).update(version="DRAFT-44", draft_version="", git_tag="")
                response = self.assign(self.draft, custom_version=number)
                self.assertEqual(response.status_code, status, response.content)
                self.draft.refresh_from_db()
                expected = "v" + number.strip().lower().removeprefix("v") if status == 200 else "DRAFT-44"
                self.assertEqual(self.draft.version, expected)
                self.assertEqual(self.draft.git_tag, expected if status == 200 else "")

    def test_hotfix_may_stay_below_the_highest_number(self):
        hotfix = self.release("DRAFT-45", release_kind="HOTFIX")
        self.assertEqual(self.assign(hotfix, custom_version="v1.0.1").status_code, 200)
        self.assertEqual(self.assign(hotfix, custom_version="v1.1.0").status_code, 409)

    def test_promote_of_a_draft_needs_a_number(self):
        for base in self.bases():
            with self.subTest(base):
                response, deployed = self.deploy(self.draft, self.prod, base)
                self.assertEqual((response.status_code, deployed), (409, False), response.content)
                self.assertIn("Versionsnummer", response.json()["detail"])
        self.assertEqual(self.assign(self.draft, custom_version="v1.2.0").status_code, 200)
        response, deployed = self.deploy(self.draft, self.prod)
        self.assertEqual((response.status_code, deployed), (200, True))
        self.draft.refresh_from_db()
        self.assertEqual((self.draft.git_tag, self.draft.unnumbered_promote_by), ("v1.2.0", ""))

    def test_promote_without_a_number_is_noted_at_the_release(self):
        response, deployed = self.deploy(self.draft, self.prod, without_version=True)
        self.assertEqual((response.status_code, deployed), (200, True))
        self.draft.refresh_from_db()
        self.assertTrue(self.draft.unnumbered_promote_by)
        listed = {item["id"]: item for item in self.request("get", "").json()}
        self.assertEqual(listed[str(self.draft.id)]["unnumbered_promote_by"], self.draft.unnumbered_promote_by)
        # Mit Nummer stimmt der Vermerk nicht mehr.
        self.assign(self.draft, bump_type="PATCH")
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.unnumbered_promote_by, "")

    def test_any_draft_name_and_an_empty_version_need_a_number(self):
        for version in ("DRAFT-ABC", "draft 45", "Draft", "Herbst", "7", "1.0", "v01.0.0", "v1.0.0-rc1", ""):
            with self.subTest(version):
                ProjectRelease.objects.filter(pk=self.draft.pk).update(version=version)
                response, deployed = self.deploy(self.draft, self.prod)
                self.assertEqual((response.status_code, deployed), (409, False))

    def test_editing_a_release_follows_the_same_rules(self):
        for version, status in (("", 400), ("  ", 400), ("v1.0.9", 400), ("v1.1.0", 409), ("1.1.0", 409), ("DRAFT-45", 200), ("Herbst", 200), ("v1.4.0", 200)):
            with self.subTest(version):
                response = self.request("put", str(self.draft.id), {"version": version})
                self.assertEqual(response.status_code, status, response.content)
        # Von Hand als ausgerollt vermerken umgeht die Nummer nicht.
        for version, body, status in (
            ("Herbst", {"status": "DEPLOYED_PROD"}, 400), ("v1.5.0", {"version": "Winter", "status": "DEPLOYED_PROD"}, 400),
            ("Herbst", {"status": "DEPLOYED_TEST"}, 200), ("Herbst", {"version": "v1.5.0", "status": "DEPLOYED_PROD"}, 200),
        ):
            with self.subTest(version=version, body=body):
                release = self.release(version)
                self.assertEqual(self.request("put", str(release.id), body).status_code, status)
                release.refresh_from_db()
                self.assertEqual(release.deployed_prod_at is not None, body["status"] == "DEPLOYED_PROD" and status == 200)
                release.delete()
        # Ein ausgerolltes Release bleibt bearbeitbar, aber nicht seine Nummer und sein Tag.
        for body, status in (({"version": "v1.1.0", "title": "Neu"}, 200), ({"version": "v1.5.0"}, 400), ({"version": "Herbst"}, 400), ({"git_tag": "v9.9.9"}, 400), ({"git_tag": "v9.9.9", "title": "ohne Tag"}, 400)):
            with self.subTest(body):
                ProjectRelease.objects.filter(pk=self.deployed.pk).update(git_tag="" if body.get("title") == "ohne Tag" else "v1.1.0")
                self.assertEqual(self.request("put", str(self.deployed.id), body).status_code, status)

    def test_number_of_a_new_release_follows_the_same_rules(self):
        for base in self.bases():
            for version, status in (("v1.0.9", 400), ("1.1.0", 409), ("v1.9.0", 200), ("Herbst", 200), ("", 200)):
                with self.subTest(base=base, version=version):
                    ProjectRelease.objects.exclude(pk__in=(self.deployed.pk, self.draft.pk)).delete()
                    response = self.client.post(
                        f"{base}/releases" + ("" if "applications" in base else "/"), {"version": version, "title": "Neu"},
                        content_type="application/json", HTTP_AUTHORIZATION="Bearer test-nur-lokal")
                    self.assertEqual(response.status_code, 201 if status == 200 and "applications" in base else status, response.content)

    def test_kind_changed_in_the_same_edit_counts(self):
        hotfix = self.release("v1.0.5", release_kind="HOTFIX")
        for body, status in (({"version": "v1.0.6", "release_kind": "FEATURE"}, 400), ({"version": "v1.0.6"}, 200)):
            with self.subTest(body):
                self.assertEqual(self.request("put", str(hotfix.id), body).status_code, status)

    def test_deployed_release_keeps_its_number_after_a_status_change(self):
        ProjectRelease.objects.filter(pk=self.deployed.pk).update(status="READY")
        self.assertEqual(self.assign(self.deployed, bump_type="MINOR").status_code, 400)
        self.assertEqual(self.assign(self.draft, custom_version="v1.0.9").status_code, 400)
        self.deployed.refresh_from_db()
        self.assertEqual(self.deployed.version, "v1.1.0")

    def test_number_taken_at_the_same_moment(self):
        with patch("apps.projects.release_numbers._numbers", return_value=[]):
            response = self.assign(self.draft, custom_version="v1.1.0")
        self.assertEqual(response.status_code, 409, response.content)

    def test_other_deployments_do_not_ask(self):
        old = self.release("DRAFT-3", status="DEPLOYED_PROD", deployed_prod_at=timezone.now())
        legacy = self.release("Herbst", status="DEPLOYED_PROD")  # Ohne Zeitstempel, aus älteren Versionen
        for release, stage in (
            (legacy, self.prod), (self.draft, self.test), (self.release("2026-KW47"), self.test), (old, self.prod), (self.deployed, self.prod),
        ):
            with self.subTest(release.version):
                response, deployed = self.deploy(release, stage)
                self.assertEqual((response.status_code, deployed), (200, True))

    def test_preview_names_the_version_in_the_code(self):
        self.assertEqual(self.preview(self.draft)["code_version"], "")
        files = {"backend/VERSION": "1.2.0\n"}

        def read(url, path, ref="", **_kwargs):
            if path not in files:
                raise GitServerError("HTTP 404")
            return files[path]

        self.read.side_effect = read
        self.assertEqual(self.preview(self.draft)["code_version"], "1.2.0")
        self.assertEqual(self.read.call_args.args[2], "main")
        files.clear()
        files["VERSION"] = "v2.1.0"
        self.assertEqual(self.preview(self.draft)["code_version"], "2.1.0")
        files["VERSION"] = "<html>"
        self.assertEqual(self.preview(self.draft)["code_version"], "")

    def test_container_stage_names_the_version_of_the_tested_image(self):
        container = ProjectStage.objects.create(
            project=self.project, name="cluster", stage_type="production", role="PROD", deploy_kind="container")
        self.read.side_effect = None
        self.read.return_value = "1.2.0"
        for tested, ref in (({"image_ref": "x", "commit": "a" * 40}, "a" * 40), ({"reason": "lief noch nicht"}, None)):
            with self.subTest(ref=ref), patch("apps.projects.services_container.tested_image", return_value=tested):
                self.read.reset_mock()
                self.assertEqual(self.preview(self.draft, stage=container)["code_version"], "1.2.0" if ref else "")
                if ref:
                    self.assertEqual(self.read.call_args.args[2], ref)
        # Bei mehreren Produktionszielen zählt das gewählte.
        self.preview(self.draft, stage=self.prod)
        self.assertEqual(self.read.call_args.args[2], "main")

    def test_preview_changes_nothing(self):
        ProjectStage.objects.filter(pk=self.prod.pk).update(deploy_kind="container")
        with patch("apps.projects.services_container.expire_stale") as expire:
            self.preview(self.draft, stage=self.prod)
        expire.assert_not_called()

    def test_unreachable_git_server_does_not_block_the_preview(self):
        self.read.side_effect = OSError("keine Verbindung")
        self.assertEqual(self.preview(self.draft)["next_minor"], "v1.2.0")
