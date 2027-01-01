"""TW-208: Skill für Jakarta EE 11, WildFly 42, Gradle und Angular."""
from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant.skills_registry import BUILTIN_SKILLS, build_augmented_system_prompt
from apps.projects.models import Project

VERIFY = "/home/runner/bin/tw-verify-jakarta-angular"


class JakartaAngularSkillTests(TestCase):
    client_class = ApiReader

    def test_skill_is_listed_in_ai_studio(self):
        skills = {s["id"]: s for s in self.client.get("/api/v1/ai/skills").json()}
        skill = skills["jakarta-angular"]
        self.assertEqual(skill["phase"], "IMPLEMENTATION")
        self.assertTrue(skill["builtin"])
        self.assertFalse(skill["is_implementation_default"])
        for needle in ("Jakarta REST unter /api", "JNDI-Datasource", "Oracle JDBC Thin", "javax.sql", "./gradlew",
                       "package-lock.json", "V<Nummer>__", "JUnit", "data-testid", "tw-verify-jakarta-angular"):
            self.assertIn(needle, skill["instruction"])
        self.assertIn("Kein JSF", skill["instruction"])
        self.assertIn("x86-64-v3", skill["instruction"])
        self.assertIn("UBI 10", skill["instruction"])

    def test_configured_profile_gets_the_skill_in_every_prompt(self):
        project = Project.objects.create(name="Jakarta-Pilot", verify_commands=f"{VERIFY}\n")
        prompt = build_augmented_system_prompt("Basis", project=project, skill_id="test-driven-development")
        self.assertIn("JAKARTA-/ANGULAR-PROJEKT", prompt)
        self.assertIn("SKILL: JAKARTA EE 11", prompt)
        self.assertIn(BUILTIN_SKILLS["test-driven-development"]["instruction"], prompt)
        # gewählter Skill erscheint nur einmal
        once = build_augmented_system_prompt("Basis", project=project, skill_id="jakarta-angular")
        self.assertEqual(once.count("SKILL: JAKARTA EE 11"), 1)
        # Aufruf ohne Pfad, mit Commit-Argument
        project.verify_commands = "tw-verify-jakarta-angular HEAD"
        self.assertIn("SKILL: JAKARTA EE 11", build_augmented_system_prompt("B", project=project))

    def test_other_projects_stay_unchanged(self):
        for commands in ("", "cd backend && python manage.py test", "echo tw-verify-jakarta-angular"):
            project = Project.objects.create(name=f"P{len(commands)}", verify_commands=commands)
            self.assertNotIn("SKILL: JAKARTA EE 11", build_augmented_system_prompt("Basis", project=project, skill_id="none"))
        self.assertNotIn("SKILL: JAKARTA EE 11", build_augmented_system_prompt("Basis", project=None))
