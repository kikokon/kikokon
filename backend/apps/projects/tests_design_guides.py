import json
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from config.test_client import ApiReader
from django.test import TestCase, override_settings

from apps.ai_assistant.router import enrich_task_prompt
from apps.ai_assistant.skills_registry import BUILTIN_SKILLS
from apps.projects.models import Project
from apps.projects.models_applications import Application, DesignGuide, ImplementationTemplate, ProjectApplication
from apps.tasks.models import Task


class DesignGuideAndTemplateApiTests(TestCase):
    client_class = ApiReader

    def test_fresh_migration_does_not_seed_landesdesign_template(self):
        self.assertFalse(DesignGuide.objects.filter(name__icontains="Landesdesign").exists())
        self.assertFalse(ImplementationTemplate.objects.filter(name__icontains="Landesdesign").exists())

    def test_design_guide_crud_and_token_json_upload(self):
        create = self.client.post(
            "/api/v1/projects/design-guides/",
            {"name": "Behörden-Design", "penpot_ref": "http://192.0.2.183:9001/design"},
            content_type="application/json",
        )
        self.assertEqual(create.status_code, 201)
        guide_id = create.json()["id"]

        bad_upload = self.client.post(
            f"/api/v1/projects/design-guides/{guide_id}/tokens",
            {
                "version": "1.0.0",
                "file": SimpleUploadedFile("tokens.json", b"[1, 2, 3]", content_type="application/json"),
            },
        )
        self.assertEqual(bad_upload.status_code, 400)

        payload = {"color": {"primary": {"$value": "#1b6b3a"}}}
        upload = self.client.post(
            f"/api/v1/projects/design-guides/{guide_id}/tokens",
            {
                "version": "1.2.0",
                "file": SimpleUploadedFile(
                    "landesdesign-tokens.json",
                    json.dumps(payload).encode("utf-8"),
                    content_type="application/json",
                ),
            },
        )
        self.assertEqual(upload.status_code, 200)
        body = upload.json()
        self.assertEqual(body["tokens_version"], "1.2.0")
        self.assertEqual(body["tokens_filename"], "landesdesign-tokens.json")
        self.assertEqual(body["tokens_json"], payload)

    def test_template_status_commit_guard_suggestion_and_application_selection(self):
        guide = DesignGuide.objects.create(name="Portal-Guide", penpot_ref="penpot://portal")
        other_guide = DesignGuide.objects.create(name="Anderer-Guide")

        bad_commit = self.client.post(
            "/api/v1/projects/implementation-templates/",
            {
                "name": "Ungültig",
                "design_guide_id": str(guide.id),
                "dummy_profile": "WEB_MOCK",
                "pinned_commit": "main",
                "status": "DRAFT",
            },
            content_type="application/json",
        )
        self.assertEqual(bad_commit.status_code, 400)

        draft_res = self.client.post(
            "/api/v1/projects/implementation-templates/",
            {
                "name": "React-Entwurf",
                "design_guide_id": str(guide.id),
                "dummy_profile": "WEB_MOCK",
                "technology": "react-primereact",
                "git_url": "http://192.0.2.221:3030/team/portal-ui.git",
                "template_path": "docs/design",
                "skill_id": "test-driven-development",
                "component_library": "PrimeReact",
                "pinned_commit": "a" * 40,
                "status": "DRAFT",
            },
            content_type="application/json",
        )
        self.assertEqual(draft_res.status_code, 201)
        draft_id = draft_res.json()["id"]

        # Andere freigegebene Vorlage für anderen Guide / Profil
        ImplementationTemplate.objects.create(
            name="Anderer-Guide-Vorlage",
            design_guide=other_guide,
            dummy_profile="APEX",
            pinned_commit="b" * 40,
            status=ImplementationTemplate.Status.APPROVED,
        )

        from config import write_protection

        admin_token = write_protection.create_token("Guide-Admin", created_by="admin", role="ADMIN")["token"]
        app = self.client.post(
            "/api/v1/projects/applications/",
            {
                "name": "Fachportal",
                "dummy_profile": "WEB_MOCK",
                "design_guide_id": str(guide.id),
            },
            content_type="application/json",
            headers={"Authorization": f"Bearer {admin_token}"},
        ).json()
        app_id = app["id"]

        # Entwurf darf nicht an der Anwendung ausgewählt werden
        reject_draft = self.client.put(
            f"/api/v1/projects/applications/{app_id}",
            {"implementation_template_id": draft_id},
            content_type="application/json",
        )
        self.assertEqual(reject_draft.status_code, 400)

        # Entwurf erscheint nicht im Vorschlag
        sugg_before = self.client.get(f"/api/v1/projects/applications/{app_id}/template-suggestions").json()
        self.assertFalse(any(item["template"]["id"] == draft_id for item in sugg_before))

        # Freigeben -> erscheint im Vorschlag und kann ausgewählt werden
        approve = self.client.post(f"/api/v1/projects/implementation-templates/{draft_id}/approve", content_type="application/json")
        self.assertEqual(approve.status_code, 200)
        self.assertEqual(approve.json()["status"], "APPROVED")

        sugg_after = self.client.get(f"/api/v1/projects/applications/{app_id}/template-suggestions").json()
        self.assertTrue(sugg_after)
        self.assertEqual(sugg_after[0]["template"]["id"], draft_id)
        self.assertTrue(sugg_after[0]["is_recommended"])

        select = self.client.put(
            f"/api/v1/projects/applications/{app_id}",
            {"implementation_template_id": draft_id},
            content_type="application/json",
        )
        self.assertEqual(select.status_code, 200)
        self.assertEqual(select.json()["implementation_template_id"], draft_id)
        self.assertEqual(select.json()["design_guide_id"], str(guide.id))

        # Teil-Update ohne Template-Felder behält Auswahl bei
        partial = self.client.put(
            f"/api/v1/projects/applications/{app_id}",
            {"description": "Bleibt gesetzt"},
            content_type="application/json",
        )
        self.assertEqual(partial.status_code, 200)
        self.assertEqual(partial.json()["implementation_template_id"], draft_id)


class DesignTemplatePromptInjectionTests(TestCase):
    def _init_template_repo(self, root: Path) -> tuple[str, str]:
        def git(*args: str) -> str:
            res = subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)
            return res.stdout.strip()

        git("init", "-b", "main")
        git("config", "user.email", "test@example.local")
        git("config", "user.name", "Test")
        docs = root / "docs" / "landesdesign"
        docs.mkdir(parents=True)
        (docs / "README.md").write_text("VERBINDLICH V1: Angular Material + CDK", encoding="utf-8")
        (docs / "tokens.css").write_text(":root { --primary-enabled: #1b6b3a; }", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "v1")
        pinned = git("rev-parse", "HEAD")

        # Neuerer Commit auf main darf NICHT gelesen werden, wenn pinned_commit gesetzt ist
        (docs / "README.md").write_text("NEUER STAND V2: NICHT GEPINNT", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "v2")
        head = git("rev-parse", "HEAD")
        return pinned, head

    def test_prompt_reads_template_at_pinned_commit_only_when_approved(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "demo-verzeichnis-jakarta"
            repo_dir.mkdir()
            pinned_sha, _head_sha = self._init_template_repo(repo_dir)

            guide = DesignGuide.objects.create(
                name="Landesdesign Test",
                penpot_ref="http://192.0.2.183:9001",
                tokens_version="2.0",
                tokens_json={"primary": "#1b6b3a"},
            )
            tpl = ImplementationTemplate.objects.create(
                name="Landesdesign Vorlage",
                design_guide=guide,
                dummy_profile="WEB_MOCK",
                technology="jakarta-angular",
                repo_path=str(repo_dir),
                template_path="docs/landesdesign",
                skill_id="jakarta-angular",
                component_library="Angular Material / CDK",
                pinned_commit=pinned_sha,
                status=ImplementationTemplate.Status.DRAFT,
            )
            project = Project.objects.create(name="Pilot-Projekt")
            app = Application.objects.create(
                name="Pilot-App",
                dummy_profile="WEB_MOCK",
                design_guide=guide,
                implementation_template=tpl,
            )
            ProjectApplication.objects.create(project=project, application=app, is_primary=True)
            task = Task.objects.create(project=project, application=app, title="UI umsetzen", ui_phase="DUMMY")

            # Entwurf: Vorlage bleibt draußen
            draft_prompt = enrich_task_prompt(task, "Auftrag", "test-driven-development", in_worktree=True)
            self.assertNotIn("VERBINDLICH V1", draft_prompt)
            self.assertNotIn("SKILL: JAKARTA EE 11", draft_prompt)

            # Freigeben: gepinnter Commit V1 (nicht V2), Design Guide, Skill und Lesehinweis landen im Prompt
            tpl.status = ImplementationTemplate.Status.APPROVED
            tpl.save()
            approved_prompt = enrich_task_prompt(task, "Auftrag", "test-driven-development", in_worktree=True)
            self.assertIn("VERBINDLICH V1: Angular Material + CDK", approved_prompt)
            self.assertIn("--primary-enabled: #1b6b3a", approved_prompt)
            self.assertNotIn("NEUER STAND V2", approved_prompt)
            self.assertIn(pinned_sha, approved_prompt)
            self.assertIn("NUR LESEND", approved_prompt)
            self.assertIn("Angular Material / CDK", approved_prompt)
            self.assertIn("2.0", approved_prompt)
            self.assertIn(BUILTIN_SKILLS["jakarta-angular"]["instruction"], approved_prompt)

            # Idempotent
            again = enrich_task_prompt(task, approved_prompt, "test-driven-development", in_worktree=True)
            self.assertEqual(again.count("VERBINDLICH V1"), 1)

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030", FORGEJO_API_TOKEN="tok")
    @patch("requests.get")
    def test_prompt_falls_back_to_forgejo_at_pinned_commit(self, mock_get):
        pinned_sha = "c" * 40
        guide = DesignGuide.objects.create(name="Forgejo Guide", penpot_ref="penpot://fg")
        tpl = ImplementationTemplate.objects.create(
            name="Forgejo Vorlage",
            design_guide=guide,
            dummy_profile="WEB_MOCK",
            git_url="http://192.0.2.221:3030/team/demo-verzeichnis-jakarta.git",
            repo_path="/nonexistent/path/for/pi",
            template_path="docs/landesdesign",
            component_library="Angular Material / CDK",
            pinned_commit=pinned_sha,
            status=ImplementationTemplate.Status.APPROVED,
        )
        app = Application.objects.create(name="Pi-App", design_guide=guide, implementation_template=tpl)
        task = Task.objects.create(application=app, title="Maske bauen")

        class FakeResp:
            def __init__(self, status_code=200, json_data=None, text=""):
                self.status_code = status_code
                self._json = json_data
                self.text = text
                self.encoding = "utf-8"

            def json(self):
                return self._json

            def iter_content(self, chunk_size):
                yield self.text.encode(self.encoding)

            def close(self):
                pass

        def fake_get(url, headers=None, params=None, timeout=None, **kwargs):
            if "/git/trees/" in url:
                self.assertIn(pinned_sha, url)
                return FakeResp(200, {"tree": [{"type": "blob", "path": "docs/landesdesign/README.md"}]})
            if "/raw/" in url:
                self.assertEqual(params, {"ref": pinned_sha})
                return FakeResp(200, text="FORGEJO PINNED DOCS")
            return FakeResp(404)

        mock_get.side_effect = fake_get
        prompt = enrich_task_prompt(task, "Auftrag", "none", in_worktree=False)
        self.assertIn("FORGEJO PINNED DOCS", prompt)
        self.assertIn(pinned_sha, prompt)

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030", FORGEJO_API_TOKEN="tok")
    def test_ssrf_blocks_foreign_git_url_and_resolves_primary_application(self):
        from apps.ai_assistant.skills_registry import build_augmented_system_prompt

        tpl = ImplementationTemplate.objects.create(
            name="Fremde URL Vorlage",
            dummy_profile="WEB_MOCK",
            git_url="http://169.254.169.254/metadata.git",
            template_path="docs",
            skill_id="jakarta-angular",
            pinned_commit="d" * 40,
            status=ImplementationTemplate.Status.APPROVED,
        )
        project = Project.objects.create(name="Primary-App-Projekt")
        app = Application.objects.create(name="Primary-App", implementation_template=tpl)
        ProjectApplication.objects.create(project=project, application=app, is_primary=True)
        task = Task.objects.create(project=project, title="Ohne direkte App")

        prompt = enrich_task_prompt(task, "Auftrag", "none", in_worktree=False)
        self.assertIn("zeigt nicht auf die konfigurierte Forgejo-Instanz", prompt)
        self.assertIn("Primary-App", prompt)
        self.assertIn(BUILTIN_SKILLS["jakarta-angular"]["instruction"], prompt)

        sys_prompt = build_augmented_system_prompt("Basis", project=project, skill_id="none")
        self.assertIn(BUILTIN_SKILLS["jakarta-angular"]["instruction"], sys_prompt)

    def test_draft_transition_and_clearing_application_selection(self):
        guide = DesignGuide.objects.create(name="Clean-Guide")
        tpl = ImplementationTemplate.objects.create(
            name="Clean-Tpl",
            design_guide=guide,
            dummy_profile="WEB_MOCK",
            pinned_commit="e" * 40,
            status=ImplementationTemplate.Status.APPROVED,
        )
        app = Application.objects.create(
            name="Clean-App",
            design_guide=guide,
            implementation_template=tpl,
        )
        clear = self.client.put(
            f"/api/v1/projects/applications/{app.id}",
            {"design_guide_id": None, "implementation_template_id": None},
            content_type="application/json",
        )
        self.assertEqual(clear.status_code, 200)
        self.assertIsNone(clear.json()["design_guide_id"])
        self.assertIsNone(clear.json()["implementation_template_id"])

        draft = self.client.post(f"/api/v1/projects/implementation-templates/{tpl.id}/draft", content_type="application/json")
        self.assertEqual(draft.status_code, 200)
        self.assertEqual(draft.json()["status"], "DRAFT")

        del_tpl = self.client.delete(f"/api/v1/projects/implementation-templates/{tpl.id}")
        self.assertEqual(del_tpl.status_code, 200)
        del_guide = self.client.delete(f"/api/v1/projects/design-guides/{guide.id}")
        self.assertEqual(del_guide.status_code, 200)

