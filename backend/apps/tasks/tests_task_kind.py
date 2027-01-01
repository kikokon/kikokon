from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from apps.ai_assistant.freshness import apply_redesign
from apps.ai_assistant.models import AgentExecutionRun
from apps.projects.models import Project
from apps.tasks.models import Task


class TaskKindTests(TestCase):
    def test_create_check(self):
        response = self.client.post(
            "/api/v1/tasks", {"title": "Bestandsaufnahme", "task_kind": "PRUEFUNG"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["task_kind"], "PRUEFUNG")
        self.assertEqual(Task.objects.get(pk=response.json()["id"]).task_kind, "PRUEFUNG")

    def test_invalid_kind_is_rejected(self):
        response = self.client.post(
            "/api/v1/tasks", {"title": "Bestandsaufnahme", "task_kind": "UNBEKANNT"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertFalse(Task.objects.exists())

    def test_duplicate_check_after_redesign(self):
        source = Task.objects.create(title="Analyse", task_kind="PRUEFUNG", status="IN_PROGRESS")
        run = AgentExecutionRun.objects.create(task=source)
        apply_redesign(source, run, "Zwei getrennte Bereiche", "NEEDS_REDESIGN: Zwei getrennte Bereiche")
        self.assertEqual(source.status, "REFINEMENT")
        response = self.client.post(f"/api/v1/tasks/{source.id}/duplicate", {}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Task.objects.get(pk=response.json()["id"]).task_kind, "PRUEFUNG")

    def test_specification_creates_tasks_with_requested_kind(self):
        project = Project.objects.create(name="Analyse")
        response = self.client.post(
            f"/api/v1/projects/{project.id}/specification/analyze",
            {"document_title": "Bestand", "document_text": "Antrag", "task_kind": "PRUEFUNG"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(set(project.tasks.values_list("task_kind", flat=True)), {"PRUEFUNG"})

    def test_report_only_lists_suspected_open_checks_without_changing_tasks(self):
        suspect = Task.objects.create(title="Prüfung: API", status="REVIEW")
        Task.objects.create(title="Prüfung: erledigt", status="DONE")
        Task.objects.create(title="Prüfung: korrekt", task_kind="PRUEFUNG")
        Task.objects.create(title="Neue Funktion")
        output = StringIO()
        call_command("list_suspected_checks", recipient="Produktverantwortung", stdout=output)
        self.assertIn("Produktverantwortung", output.getvalue())
        self.assertIn(suspect.task_key, output.getvalue())
        self.assertIn(suspect.title, output.getvalue())
        self.assertNotIn("erledigt", output.getvalue())
        self.assertNotIn("korrekt", output.getvalue())
        self.assertNotIn("Neue Funktion", output.getvalue())
        suspect.refresh_from_db()
        self.assertEqual(suspect.task_kind, "UMSETZUNG")
