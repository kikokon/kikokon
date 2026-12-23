"""Ziel-Struktur am Release: für Tasks, die aus keinem Konzept stammen."""
import json

from django.test import TestCase

from apps.ai_assistant.target_structure import (
    RELEASE_SECTION_MARKER,
    SECTION_MARKER,
    add_target_structure,
    build_target_structure_section,
)
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task

STRUCTURE = "- Backend: `backend/apps/roles/`\n- Katalog wiederverwenden, nichts kopieren"


class ReleaseTargetStructureTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="ThreadWeaver", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(
            project=self.project, title="Rollen", version="v1.5.0", target_structure=STRUCTURE
        )

    def _send(self, method, url, body):
        return getattr(self.client, method)(url, data=json.dumps(body), content_type="application/json")

    # --- Prompt -------------------------------------------------------------------

    def test_task_without_concept_gets_the_structure_of_its_release(self):
        task = Task.objects.create(title="Rolle anlegen", project=self.project, release=self.release)
        section = build_target_structure_section(task)
        self.assertIn(RELEASE_SECTION_MARKER, section)
        self.assertIn("v1.5.0", section)
        self.assertIn("backend/apps/roles/", section)
        prompt = add_target_structure("Setze den Task um.", task)
        self.assertTrue(prompt.startswith("Setze den Task um."))
        self.assertEqual(add_target_structure(prompt, task), prompt)  # nicht doppelt

    def test_task_without_release_or_with_empty_field_gets_nothing(self):
        self.assertEqual(build_target_structure_section(Task.objects.create(title="Lose", project=self.project)), "")
        ProjectRelease.objects.filter(id=self.release.id).update(target_structure="   ")
        self.release.refresh_from_db()
        task = Task.objects.create(title="Rolle anlegen", project=self.project, release=self.release)
        self.assertEqual(add_target_structure("Prompt", task), "Prompt")

    def test_structure_of_the_concept_wins_over_the_release(self):
        concept = ProjectThread.objects.create(
            project=self.project, title="Rollen & Katalog", thread_kind="CONCEPT", target_structure="- Konzept sagt: `apps/katalog/`"
        )
        task = Task.objects.create(title="Katalog", project=self.project, release=self.release, thread=concept)
        section = build_target_structure_section(task)
        self.assertIn(SECTION_MARKER, section)
        self.assertIn("apps/katalog/", section)
        self.assertNotIn("backend/apps/roles/", section)

    def test_concept_without_structure_falls_back_to_the_release(self):
        concept = ProjectThread.objects.create(project=self.project, title="Ohne Vorgabe", thread_kind="CONCEPT")
        task = Task.objects.create(title="Katalog", project=self.project, release=self.release, thread=concept)
        self.assertIn(RELEASE_SECTION_MARKER, build_target_structure_section(task))

    # --- API ----------------------------------------------------------------------

    def test_release_api_stores_trims_and_returns_the_field(self):
        base = f"/api/v1/projects/{self.project.id}/releases"
        r = self._send("post", f"{base}/", {"title": "Neu", "version": "v2.0.0", "target_structure": "  - `frontend/src/roles/`  "})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["target_structure"], "- `frontend/src/roles/`")
        rid = r.json()["id"]
        r = self._send("put", f"{base}/{rid}", {"target_structure": " geändert "})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["target_structure"], "geändert")
        r = self._send("put", f"{base}/{rid}", {"title": "Nur Titel"})  # andere Änderung lässt das Feld stehen
        self.assertEqual(r.json()["target_structure"], "geändert")
        r = self._send("put", f"{base}/{rid}", {"target_structure": ""})  # leeren geht
        self.assertEqual(r.json()["target_structure"], "")

    def test_too_long_structure_is_rejected(self):
        r = self._send("put", f"/api/v1/projects/{self.project.id}/releases/{self.release.id}", {"target_structure": "x" * 6001})
        self.assertEqual(r.status_code, 422, r.content)

    def test_old_release_payload_without_the_field_still_works(self):
        r = self._send("post", f"/api/v1/projects/{self.project.id}/releases/", {"title": "Alt", "version": "v3.0.0"})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["target_structure"], "")
