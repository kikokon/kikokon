from django.test import TestCase

from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task


class PlanningSkillSwitchTests(TestCase):
    """Ein Planungs-Skill wird beim Wechsel nach „In Bearbeitung“ auf den Umsetzungs-Skill umgestellt."""

    def setUp(self):
        self.project = Project.objects.create(name="Skill-Wechsel")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1", status="PLANNED")

    def _task(self, skill, status="REFINEMENT"):
        return Task.objects.create(
            title=f"Task {skill}", project=self.project, release=self.release, required_skill=skill, status=status
        )

    def _update(self, task, **data):
        return self.client.put(f"/api/v1/tasks/{task.id}", data, content_type="application/json")

    def test_planning_skill_is_replaced_and_announced(self):
        for skill in ("brainstorming-design", "grill-me"):
            with self.subTest(skill=skill):
                task = self._task(skill)
                response = self._update(task, status="IN_PROGRESS")
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["required_skill"], "test-driven-development")
                task.refresh_from_db()
                self.assertEqual(task.required_skill, "test-driven-development")
                comment = Comment.objects.get(task=task)
                self.assertEqual(comment.author_name, "KIKokon Guard")
                self.assertIn("Skill umgestellt", comment.content)
                self.assertIn("Test-Driven Development", comment.content)

    def test_implementation_skill_and_no_skill_stay(self):
        for skill in ("systematic-debugging", "none"):
            with self.subTest(skill=skill):
                task = self._task(skill)
                self.assertEqual(self._update(task, status="IN_PROGRESS").status_code, 200)
                task.refresh_from_db()
                self.assertEqual(task.required_skill, skill)
                self.assertFalse(Comment.objects.filter(task=task).exists())

    def test_planning_skill_stays_outside_the_start_transition(self):
        refinement = self._task("brainstorming-design")
        self.assertEqual(self._update(refinement, title="Neu").status_code, 200)
        running = self._task("grill-me", status="IN_PROGRESS")
        self.assertEqual(self._update(running, title="Läuft schon").status_code, 200)
        for task, skill in ((refinement, "brainstorming-design"), (running, "grill-me")):
            task.refresh_from_db()
            self.assertEqual(task.required_skill, skill)
        self.assertFalse(Comment.objects.exists())
