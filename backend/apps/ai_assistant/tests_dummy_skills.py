"""TW-305: Klick-Dummy A3 – KI-Skills, Prompts für Dummy und Umsetzung, CI-Prüfung tw-dummy-check."""
import subprocess
import tempfile
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant import verify_runs
from apps.ai_assistant.router import enrich_task_prompt
from apps.ai_assistant.skills_registry import BUILTIN_SKILLS
from apps.projects.models import Project, ProjectStage
from apps.projects.models_applications import Application, ProjectApplication
from apps.tasks.models import Task

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
DUMMY_CHECK = SCRIPTS / "tw-dummy-check"


class DummySkillsRegistryTests(TestCase):
    client_class = ApiReader

    def test_dummy_web_and_apex_skills_are_builtin_and_listed(self):
        skills = {s["id"]: s for s in self.client.get("/api/v1/ai/skills").json()}
        self.assertIn("dummy-web", skills)
        self.assertIn("dummy-apex", skills)

        web = skills["dummy-web"]
        self.assertEqual(web["phase"], "IMPLEMENTATION")
        self.assertTrue(web["builtin"])
        self.assertFalse(web["is_implementation_default"])
        for needle in (
            "Angular",
            "DI",
            "React",
            "MSW",
            "Schalter je Story",
            "gleicher Schnittstelle",
            "data-tw-story",
            "tw-dummy-check",
        ):
            self.assertIn(needle, web["instruction"])

        apex = skills["dummy-apex"]
        self.assertEqual(apex["phase"], "IMPLEMENTATION")
        self.assertTrue(apex["builtin"])
        self.assertFalse(apex["is_implementation_default"])
        for needle in (
            "Build Option",
            "Beispieltabellen",
            "Schalter je Story",
            "gleicher Schnittstelle",
            "statische ID",
            "staticId",
            "tw-dummy-check",
        ):
            self.assertIn(needle, apex["instruction"])


class DummyAndUmsetzungPromptTests(TestCase):
    def test_dummy_phase_injects_web_skill_and_story_rules_once(self):
        app = Application.objects.create(name="Web-App", dummy_profile="WEB_MOCK")
        project = Project.objects.create(name="Web-Projekt")
        ProjectApplication.objects.create(project=project, application=app, is_primary=True)
        task = Task.objects.create(
            project=project,
            application=app,
            task_number=305,
            title="Filtermaske",
            ui_phase=Task.UiPhase.DUMMY,
        )

        prompt = enrich_task_prompt(task, "Auftrag", "test-driven-development", in_worktree=True)
        self.assertIn(BUILTIN_SKILLS["dummy-web"]["instruction"], prompt)
        self.assertIn('data-tw-story="TW-305"', prompt)
        self.assertIn("Schalter je Story", prompt)
        self.assertIn("gleicher Schnittstelle", prompt)

        # Idempotent and no duplicate skill when dummy-web is explicitly selected
        explicit = enrich_task_prompt(task, "Auftrag", "dummy-web", in_worktree=True)
        self.assertEqual(explicit.count("SKILL: KLICK-DUMMY WEB"), 1)
        self.assertEqual(enrich_task_prompt(task, prompt, "test-driven-development", in_worktree=True).count("KLICK-DUMMY-PHASE"), 1)

    def test_dummy_phase_injects_apex_skill_from_profile_or_stage(self):
        app = Application.objects.create(name="APEX-App", dummy_profile="APEX")
        task = Task.objects.create(application=app, task_number=401, title="APEX Maske", ui_phase=Task.UiPhase.DUMMY)
        prompt = enrich_task_prompt(task, "Auftrag", "none", in_worktree=True)
        self.assertIn(BUILTIN_SKILLS["dummy-apex"]["instruction"], prompt)
        self.assertIn("TW-401", prompt)
        self.assertIn("Build Option", prompt)

        # Fallback via APEX stage when application profile is NONE
        app_none = Application.objects.create(name="APEX-Stage-App", dummy_profile="NONE")
        proj = Project.objects.create(name="APEX-Proj")
        ProjectApplication.objects.create(project=proj, application=app_none, is_primary=True)
        ProjectStage.objects.create(project=proj, application=app_none, name="apextest", deploy_kind="apex")
        stage_task = Task.objects.create(project=proj, application=app_none, task_number=402, title="Maske 2", ui_phase=Task.UiPhase.DUMMY)
        stage_prompt = enrich_task_prompt(stage_task, "Auftrag", "none", in_worktree=True)
        self.assertIn(BUILTIN_SKILLS["dummy-apex"]["instruction"], stage_prompt)

    @override_settings(FORGEJO_BASE_URL="http://192.0.2.221:3030", FORGEJO_API_TOKEN="tok")
    @patch("requests.get")
    def test_umsetzung_phase_includes_dummy_pr_acceptance_criteria_and_cleanup_rules(self, mock_get):
        class FakeResp:
            status_code = 200

            @staticmethod
            def json():
                return [
                    {"filename": "frontend/src/app/filter.component.html", "status": "added"},
                    {"filename": "frontend/src/app/filter.mock.service.ts", "status": "added"},
                ]

        mock_get.return_value = FakeResp()
        app = Application.objects.create(
            name="Portal",
            dummy_profile="WEB_MOCK",
            git_url="http://192.0.2.221:3030/team/portal.git",
        )
        task = Task.objects.create(
            application=app,
            task_number=310,
            title="Filter umsetzen",
            description="Akzeptanzkriterien:\n- Liste nach Status filtern\n- Export als CSV (nach Dummy ergänzt)",
            ui_phase=Task.UiPhase.UMSETZUNG,
            dummy_state={
                "archived_pr": {
                    "number": 77,
                    "url": "http://192.0.2.221:3030/team/portal/pulls/77",
                    "merged": True,
                    "approval": {"head_sha": "a" * 40, "base": "main"},
                },
                "approved_by": "po-admin",
                "approved_at": "2026-12-17T10:00:00Z",
                "acceptance_criteria": ["Fehlermeldung bei leerer Trefferliste anzeigen"],
            },
        )

        prompt = enrich_task_prompt(task, "Setze um.", "test-driven-development", in_worktree=True)
        self.assertIn("UMSETZUNGSPHASE NACH KLICK-DUMMY-ABNAHME", prompt)
        self.assertIn("#77", prompt)
        self.assertIn("http://192.0.2.221:3030/team/portal/pulls/77", prompt)
        self.assertIn("a" * 40, prompt)
        self.assertIn("po-admin", prompt)
        self.assertIn("frontend/src/app/filter.mock.service.ts", prompt)
        self.assertIn("Fehlermeldung bei leerer Trefferliste anzeigen", prompt)
        self.assertIn("Ergänzung der Akzeptanzkriterien", prompt)
        self.assertIn("Schalter und Testdaten entfernen", prompt)
        self.assertIn("tw-dummy-check", prompt)
        # Do not inject DUMMY creation instructions in UMSETZUNG phase
        self.assertNotIn("SKILL: KLICK-DUMMY WEB", prompt)

        # Even if task still had dummy-web selected from DUMMY phase, UMSETZUNG switches to TDD and avoids dummy creation skill
        switched = enrich_task_prompt(task, "Setze um.", "dummy-web", in_worktree=True)
        self.assertNotIn("SKILL: KLICK-DUMMY WEB", switched)
        self.assertIn(BUILTIN_SKILLS["test-driven-development"]["instruction"], switched)
        self.assertIn("UMSETZUNGSPHASE NACH KLICK-DUMMY-ABNAHME", switched)

    def test_check_task_and_regular_task_do_not_get_dummy_prompt(self):
        app = Application.objects.create(name="Regular-App", dummy_profile="WEB_MOCK")
        regular = Task.objects.create(application=app, task_number=500, title="Normal", ui_phase=Task.UiPhase.NONE)
        check = Task.objects.create(
            application=app, task_number=501, title="Check", ui_phase=Task.UiPhase.DUMMY, task_kind="PRUEFUNG"
        )
        self.assertNotIn("KLICK-DUMMY", enrich_task_prompt(regular, "Auftrag", "none", in_worktree=True))
        self.assertNotIn("KLICK-DUMMY", enrich_task_prompt(check, "Prüfe", "none", in_worktree=False))

    def test_verify_runs_adds_dummy_check_only_for_dummy_or_umsetzung_tasks(self):
        app_web = Application.objects.create(name="V-Web", dummy_profile="WEB_MOCK")
        app_none = Application.objects.create(name="V-None", dummy_profile="NONE")
        proj = Project.objects.create(name="V-Proj", verify_commands="npm test")
        ProjectApplication.objects.create(project=proj, application=app_web, is_primary=True)
        t_dummy = Task.objects.create(project=proj, application=app_web, task_number=12, title="D", ui_phase="DUMMY")
        t_impl = Task.objects.create(project=proj, application=app_web, task_number=14, title="U", ui_phase="UMSETZUNG")
        t_none = Task.objects.create(project=proj, application=app_none, task_number=13, title="N", ui_phase="")

        self.assertEqual(
            verify_runs.commands_for(t_dummy),
            ["npm test", f"{verify_runs.DUMMY_CHECK_BIN} --phase DUMMY --mode web --story TW-12"],
        )
        self.assertEqual(
            verify_runs.commands_for(t_impl),
            ["npm test", f"{verify_runs.DUMMY_CHECK_BIN} --phase UMSETZUNG --mode web --story TW-14"],
        )
        self.assertEqual(verify_runs.commands_for(t_none), [])


@skipUnless(DUMMY_CHECK.exists(), "scripts/tw-dummy-check fehlt noch")
class DummyCheckScriptTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, *args):
        return subprocess.run(
            [str(DUMMY_CHECK), "--root", str(self.root), *args],
            capture_output=True,
            text=True,
            timeout=15,
        )

    def _write(self, rel_path: str, content: str):
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def test_web_dummy_requires_story_marker_and_rejects_empty_or_unguarded_msw(self):
        self._write("frontend/package.json", '{"name": "web"}')
        self._write(
            "frontend/src/app/feature.component.html",
            '<section data-tw-story="TW-10">Vorschau</section>\n',
        )
        self._write(
            "frontend/src/app/dummy.config.ts",
            'export const dummyStories = { "TW-10": true };\n',
        )
        ok = self._run("--phase", "DUMMY", "--mode", "web", "--story", "TW-10")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("TW_DUMMY_CHECK_OK", ok.stdout)

        # Missing story marker fails
        missing = self._run("--phase", "DUMMY", "--mode", "web", "--story", "TW-99")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("TW-99", missing.stderr)

        # Empty data-tw-story fails
        self._write("frontend/src/app/broken.html", '<div data-tw-story=""></div>\n')
        empty = self._run("--mode", "web")
        self.assertNotEqual(empty.returncode, 0)
        self.assertIn("data-tw-story", empty.stderr)

    def test_web_umsetzung_fails_if_story_marker_or_switch_remains_and_passes_when_cleaned(self):
        self._write("frontend/package.json", '{"name": "web"}')
        self._write("frontend/src/Feature.tsx", '<div data-tw-story="TW-10">Alt</div>\n')
        self._write("frontend/src/mocks/tw-10.ts", "export const handlers = [];\n")

        dirty = self._run("--phase", "UMSETZUNG", "--mode", "web", "--story", "TW-10")
        self.assertNotEqual(dirty.returncode, 0)
        self.assertIn("TW-10", dirty.stderr)

        # Clean implementation
        self._write("frontend/src/Feature.tsx", '<div data-testid="feature-root">Echt</div>\n')
        (self.root / "frontend/src/mocks/tw-10.ts").unlink()
        clean = self._run("--phase", "UMSETZUNG", "--mode", "web", "--story", "TW-10")
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertIn("TW_DUMMY_CHECK_OK", clean.stdout)

    def test_web_unguarded_msw_start_and_prod_check_fail(self):
        self._write("frontend/package.json", '{"name": "web"}')
        self._write(
            "frontend/src/main.tsx",
            "import { setupWorker } from 'msw/browser';\nconst worker = setupWorker();\nworker.start();\n",
        )
        res = self._run("--mode", "web")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("MSW", res.stderr)

        # Guarded MSW passes normal check, fails --prod if data-tw-story is present
        self._write(
            "frontend/src/main.tsx",
            "import { setupWorker } from 'msw/browser';\nconst worker = setupWorker();\nif (isDummyEnabled('TW-10')) {\n  worker.start();\n}\n",
        )
        self._write("frontend/src/Feature.tsx", '<div data-tw-story="TW-10">Dummy</div>\n')
        guarded = self._run("--mode", "web")
        self.assertEqual(guarded.returncode, 0, guarded.stderr)
        prod = self._run("--mode", "web", "--prod")
        self.assertNotEqual(prod.returncode, 0)

    def test_apex_dummy_and_umsetzung_checks(self):
        self._write(
            "apex/shared-components/build-options.apx",
            "buildOption tw-story-20 (\n  name: Story TW-20\n  status: exclude\n  defaultOnExport: exclude\n  staticId: tw_story_20\n)\n",
        )
        self._write(
            "apex/pages/p00010-demo.apx",
            "page 10 (\n  region demo-liste (\n    staticId: tw_story_20_liste\n    config {\n      buildOption: @tw-story-20\n    }\n  )\n)\n",
        )
        ok = self._run("--phase", "DUMMY", "--mode", "apex", "--story", "TW-20")
        self.assertEqual(ok.returncode, 0, ok.stderr)

        # Status include on dummy build option must fail
        self._write(
            "apex/shared-components/build-options.apx",
            "buildOption tw-story-20 (\n  name: Story TW-20\n  status: include\n  staticId: tw_story_20\n)\n",
        )
        bad_status = self._run("--phase", "DUMMY", "--mode", "apex", "--story", "TW-20")
        self.assertNotEqual(bad_status.returncode, 0)
        self.assertIn("exclude", bad_status.stderr)

        # UMSETZUNG fails if build option / staticId remain, passes when cleaned
        self._write(
            "apex/shared-components/build-options.apx",
            "buildOption tw-story-20 (\n  name: Story TW-20\n  status: exclude\n  staticId: tw_story_20\n)\n",
        )
        dirty = self._run("--phase", "UMSETZUNG", "--mode", "apex", "--story", "TW-20")
        self.assertNotEqual(dirty.returncode, 0)

        self._write("apex/shared-components/build-options.apx", "buildOption commented-out (\n  name: Commented Out\n)\n")
        self._write("apex/pages/p00010-demo.apx", "page 10 (\n  region demo-liste (\n    staticId: demo_liste\n  )\n)\n")
        clean = self._run("--phase", "UMSETZUNG", "--mode", "apex", "--story", "TW-20")
        self.assertEqual(clean.returncode, 0, clean.stderr)
