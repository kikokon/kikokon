"""Threads bearbeiten: Nicht mitgeschickte Felder bleiben erhalten."""
import json

from django.test import TestCase

from apps.projects.models import Project, ProjectThread
from config.test_client import ApiReader


class ThreadUpdateTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        project = Project.objects.create(name="Beispiel")
        self.thread = ProjectThread.objects.create(
            project=project, title="Alt", description="Text", documentation_markdown="Doku", runbook_markdown="Runbook",
            training_markdown="Schulung", public_summary="Kurz", is_paused=True, public_handbook=True,
        )
        self.url = f"/api/v1/projects/{project.id}/threads/{self.thread.id}"

    def _put(self, **fields):
        response = self.client.put(
            self.url, data=json.dumps(fields), content_type="application/json", headers={"X-KIKokon-Role": "PRODUCT_OWNER"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.thread.refresh_from_db()
        return response.json()

    def test_edit_dialog_keeps_documents_pause_and_handbook(self):
        # Genau die Felder, die der Dialog „Feature-Thread bearbeiten“ schickt
        self._put(title="Neu", description="", objective="Ziel", status="ACTIVE", phase="SPECIFICATION", priority="HIGH",
                  tags=["a"], public_summary="Neu kurz")
        thread = self.thread
        self.assertEqual((thread.title, thread.description, thread.priority, thread.tags), ("Neu", "", "HIGH", ["a"]))
        self.assertEqual((thread.documentation_markdown, thread.runbook_markdown, thread.training_markdown),
                         ("Doku", "Runbook", "Schulung"))
        self.assertTrue(thread.is_paused)
        self.assertTrue(thread.public_handbook)
        self.assertEqual(thread.public_summary, "Neu kurz")

    def test_sent_values_are_saved_even_when_empty(self):
        data = self._put(title="Neu", documentation_markdown="", is_paused=False)
        self.assertEqual((data["documentation_markdown"], data["runbook_markdown"], data["is_paused"]), ("", "Runbook", False))
