"""TW-11: KI-Skills pflegen – eingebaute im Text anpassen, eigene anlegen, ändern, löschen, importieren."""
import json

from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant.models import AgentSkill
from apps.ai_assistant.skills_registry import (
    BUILTIN_SKILLS,
    SUPERPOWERS_SKILLS,
    build_augmented_system_prompt,
    get_default_implementation_skill_id,
    get_skill_instruction,
    is_refinement_skill,
    parse_skill_markdown,
)
from apps.projects.models import Project, ProjectStage
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

BASE = "/api/v1/skills"
TEXT = "SKILL: LANDESSTANDARD\n1. Halte die Vorgaben des Landes ein.\n2. Nenne jede Abweichung."


class SkillManagementTests(TestCase):
    client_class = ApiReader

    def _send(self, method, url, body=None):
        return getattr(self.client, method)(
            url, data=json.dumps(body or {}), content_type="application/json", headers={"X-KIKokon-User": "morgan"}
        )

    def _create(self, skill_id="land-standard", **over):
        return self._send("post", BASE, {"id": skill_id, "name": "Landesstandard", "phase": "REVIEW", "instruction": TEXT, **over})

    def test_registry_behaves_like_the_old_dictionary_without_any_stored_skill(self):
        self.assertEqual(set(SUPERPOWERS_SKILLS.keys()), set(BUILTIN_SKILLS))
        self.assertIn("grill-me", SUPERPOWERS_SKILLS)
        self.assertEqual(SUPERPOWERS_SKILLS["grill-me"]["phase"], "REFINEMENT")
        self.assertEqual(SUPERPOWERS_SKILLS.get("gibt-es-nicht", {}), {})
        self.assertEqual(len(SUPERPOWERS_SKILLS), len(BUILTIN_SKILLS))
        self.assertEqual(get_default_implementation_skill_id(), "test-driven-development")
        self.assertTrue(is_refinement_skill("grill-me"))

    def test_own_skill_is_created_listed_used_in_prompts_and_selectable_at_tasks(self):
        res = self._create()
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual((res.json()["builtin"], res.json()["updated_by"]), (False, "morgan"))
        self.assertIn("land-standard", SUPERPOWERS_SKILLS)
        self.assertEqual(get_skill_instruction("land-standard"), TEXT)
        self.assertFalse(is_refinement_skill("land-standard"))
        public = {s["id"]: s for s in self.client.get("/api/v1/ai/skills").json()}
        self.assertEqual((public["land-standard"]["phase"], public["land-standard"]["builtin"]), ("REVIEW", False))
        self.assertTrue(public["grill-me"]["builtin"])
        task = self.client.post("/api/v1/tasks", json.dumps({"title": "Prüfen", "required_skill": "land-standard"}), content_type="application/json")
        self.assertEqual(task.json()["required_skill"], "land-standard")

    def test_ids_are_validated_and_built_in_ids_are_protected(self):
        for bad in ("ab", "Mit Leerzeichen", "1zahl", "none", "x" * 41, "grill-me", "ümlaut"):
            self.assertIn(self._create(bad).status_code, (400, 409, 422), bad)
        self.assertEqual(self._create().status_code, 201)
        self.assertEqual(self._create().status_code, 409)
        self.assertEqual(self._create("anderer", phase="FREI").status_code, 400)
        self.assertEqual(AgentSkill.objects.count(), 1)

    def test_instruction_length_is_limited_by_the_setting(self):
        cfg = SystemSettings.get_solo()
        cfg.skill_instruction_max_chars = 300
        cfg.save()
        self.assertEqual(self._create(instruction="x" * 301).status_code, 400)
        self.assertEqual(self._create(instruction="zu kurz").status_code, 400)
        self.assertEqual(self._create(instruction="x" * 300).status_code, 201)
        self.assertEqual(self.client.get(f"{BASE}/limits").json()["max_instruction_chars"], 300)

    def test_built_in_skill_keeps_id_phase_and_role_only_the_text_changes(self):
        res = self._send("put", f"{BASE}/test-driven-development", {"name": "TDD (Haus-Fassung)", "instruction": "SKILL: TDD\nErst der fehlschlagende Test, dann der Code."})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()["customized"], res.json()["builtin"], res.json()["phase"]), (True, True, "IMPLEMENTATION"))
        self.assertIn("Erst der fehlschlagende Test", get_skill_instruction("test-driven-development"))
        self.assertEqual(get_default_implementation_skill_id(), "test-driven-development")  # Rolle bleibt
        self.assertEqual(self._send("put", f"{BASE}/grill-me", {"phase": "IMPLEMENTATION"}).status_code, 400)
        self.assertEqual(self._send("put", f"{BASE}/grill-me", {"is_enabled": False}).status_code, 400)
        self.assertEqual(self._send("delete", f"{BASE}/grill-me").status_code, 400)
        self.assertTrue(is_refinement_skill("grill-me"))

        reset = self._send("post", f"{BASE}/test-driven-development/reset")
        self.assertEqual(reset.json()["customized"], False)
        self.assertEqual(get_skill_instruction("test-driven-development"), BUILTIN_SKILLS["test-driven-development"]["instruction"])
        self.assertEqual(self._send("post", f"{BASE}/land-standard/reset").status_code, 400)

    def test_own_skill_can_be_changed_switched_off_and_deleted_and_tasks_fall_back(self):
        self._create()
        task = Task.objects.create(title="Prüfen", required_skill="land-standard")
        res = self._send("put", f"{BASE}/land-standard", {"phase": "REFINEMENT", "name": "Standard des Landes"})
        self.assertEqual((res.json()["phase"], res.json()["name"]), ("REFINEMENT", "Standard des Landes"))
        self.assertTrue(is_refinement_skill("land-standard"))

        self._send("put", f"{BASE}/land-standard", {"is_enabled": False})
        self.assertNotIn("land-standard", SUPERPOWERS_SKILLS)  # abgeschaltet: nicht mehr wählbar, kein Text im Prompt
        self.assertEqual(get_skill_instruction("land-standard"), "")
        listed = {s["id"]: s for s in self.client.get(BASE).json()}
        self.assertEqual(listed["land-standard"]["is_enabled"], False)  # in der Verwaltung weiter sichtbar

        res = self._send("delete", f"{BASE}/land-standard")
        self.assertEqual(res.json(), {"success": True, "tasks_reset": 1})
        task.refresh_from_db()
        self.assertEqual(task.required_skill, "none")
        self.assertEqual(self._send("delete", f"{BASE}/land-standard").status_code, 404)

    def test_skill_md_is_imported_with_or_without_front_matter(self):
        md = "---\nname: Code Review Standard\ndescription: Prüft Änderungen nach Hausregeln.\n---\n# Code Review\n\n1. Lies den Diff.\n2. Nenne Risiken.\n"
        res = self._send("post", f"{BASE}/import", {"markdown": md, "filename": "SKILL.md", "phase": "REVIEW"})
        self.assertEqual(res.status_code, 201, res.content)
        body = res.json()
        self.assertEqual((body["id"], body["name"], body["phase"], body["source"]), ("code-review-standard", "Code Review", "REVIEW", "Import: SKILL.md"))
        self.assertTrue(body["instruction"].startswith("SKILL: CODE REVIEW\n\nPrüft Änderungen nach Hausregeln."))
        self.assertIn("2. Nenne Risiken.", body["instruction"])
        self.assertEqual(self._send("post", f"{BASE}/import", {"markdown": md}).status_code, 409)
        again = self._send("post", f"{BASE}/import", {"markdown": md.replace("Risiken", "Risiken und Tests"), "overwrite": True})
        self.assertEqual(again.status_code, 201)
        self.assertIn("Risiken und Tests", get_skill_instruction("code-review-standard"))
        self.assertEqual(AgentSkill.objects.count(), 1)

        self.assertEqual(parse_skill_markdown("# Nur Überschrift\n\nText der Anweisung hier.")[0], "nur-berschrift")
        self.assertEqual(self._send("post", f"{BASE}/import", {"markdown": "ohne Namen und ohne Überschrift"}).status_code, 400)
        self.assertEqual(self._send("post", f"{BASE}/import", {"markdown": "---\nname: [kaputt\n---\ntext"}).status_code, 400)
        self.assertEqual(self._send("post", f"{BASE}/import", {"markdown": "# Grill Me\n\nEigene Fassung des eingebauten Skills."}).status_code, 409)

    def test_front_matter_is_read_safely_and_never_executed(self):
        evil = "---\nname: !!python/object/apply:os.system ['echo x']\n---\n# Harmlos\n\nText der Anweisung hier."
        res = self._send("post", f"{BASE}/import", {"markdown": evil})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(AgentSkill.objects.count(), 0)

    def test_threadweaver_help_describes_current_board_column_order(self):
        instruction = get_skill_instruction("kikokon-help")
        self.assertIn(
            "7 Spalten: BEREIT (TODO) -> SCHÄRFUNG (REFINEMENT) -> IN ARBEIT (IN_PROGRESS) -> "
            "FREIGEGEBEN (PR) (APPROVED) -> REVIEW / TEST (REVIEW) -> ERLEDIGT (DONE) -> GESCHLOSSEN (CLOSED).",
            instruction,
        )

    def test_apexlang_skill_requires_explicit_po_release_deployment(self):
        instruction = get_skill_instruction("apexlang")
        self.assertIn("forgejo_pr_merged=True", instruction)
        self.assertIn("der Task bleibt in REVIEW", instruction)
        self.assertIn("expliziten Stage-Deploy des PO über ProjectRelease", instruction)
        self.assertNotIn("Nach dem Merge spielt ThreadWeaver", instruction)
        self.assertIn("DB-Skripte, dann App", instruction)
        self.assertIn("Smoke-Test", instruction)

        project = Project.objects.create(name="APEX-Projekt")
        ProjectStage.objects.create(project=project, name="Test", deploy_kind="apex")
        self.assertIn(instruction, build_augmented_system_prompt("Basis", skill_id="apexlang"))
        self.assertIn(instruction, build_augmented_system_prompt("Basis", project=project))
