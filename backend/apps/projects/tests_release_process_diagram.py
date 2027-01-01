"""TW-111: Prozessdiagramm am Release (Mermaid-Text). Leer heißt: automatisch aus Tasks und Abhängigkeiten."""
import json

from django.test import TestCase
from config.test_client import ApiReader

from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import Application

CODE = 'flowchart LR\n  TW1["Datenmodell"] --> TW2["Filter"]\n  TW2 --> ENDE{"Abnahme?"}'


class ReleaseProcessDiagramTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW")
        self.release = ProjectRelease.objects.create(project=self.project, title="Board", version="1.0.0")
        self.url = f"/api/v1/projects/{self.project.id}/releases/{self.release.id}"

    def _put(self, body):
        return self.client.put(self.url, json.dumps(body), content_type="application/json")

    def test_diagram_is_stored_trimmed_listed_and_can_be_cleared(self):
        res = self._put({"process_diagram": f"\n{CODE}\n  "})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["process_diagram"], CODE)
        listed = self.client.get(f"/api/v1/projects/{self.project.id}/releases/").json()
        self.assertEqual(listed[0]["process_diagram"], CODE)
        # andere Felder ändern lässt das Diagramm stehen
        self.assertEqual(self._put({"goal": "Schneller filtern"}).json()["process_diagram"], CODE)
        # leer = zurück zur automatischen Fassung
        self.assertEqual(self._put({"process_diagram": ""}).json()["process_diagram"], "")

    def test_new_release_starts_without_diagram_and_length_is_limited(self):
        res = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/", json.dumps({"title": "Suche"}), content_type="application/json"
        )
        self.assertEqual(res.json()["process_diagram"], "")
        self.assertEqual(self._put({"process_diagram": "x" * 20001}).status_code, 422)

    def test_application_release_stores_and_clears_diagram(self):
        app = Application.objects.create(name="Login")
        rel = ProjectRelease.objects.create(application=app, title="Patch", version="1.0.1", release_kind="PATCH")
        url = f"/api/v1/projects/applications/{app.id}/releases/{rel.id}"
        res = self.client.put(url, json.dumps({"process_diagram": f"  {CODE}\n"}), content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["process_diagram"], CODE)
        listed = self.client.get(f"/api/v1/projects/applications/{app.id}/releases").json()
        self.assertEqual(listed[0]["process_diagram"], CODE)
        cleared = self.client.put(url, json.dumps({"process_diagram": ""}), content_type="application/json")
        self.assertEqual(cleared.json()["process_diagram"], "")
