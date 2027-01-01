"""TW-123 (Backend): Vorschlag ändern und bestätigen – vorher entsteht nichts, die Bestätigung ist atomar."""
import json
from unittest.mock import patch

from django.test import TestCase

from apps.projects import services_planning_ai as ai
from apps.projects.models import Project, ProjectRelease
from apps.projects.models_planning import ReleasePlanningSession
from apps.projects.services_planning import create_session
from apps.tasks.models import Task, TaskLink


class PlanningConfirmTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="ThreadWeaver")
        self.api = Task.objects.create(project=self.project, title="Endpunkt", status="TODO")
        self.ui = Task.objects.create(project=self.project, title="Maske", status="TODO")
        self.docs = Task.objects.create(project=self.project, title="Doku", status="REFINEMENT")
        TaskLink.objects.create(source_task=self.api, target_task=self.ui, link_type="BLOCKS")
        self.session = create_session(self.project, actor="morgan")
        self.url = f"/api/v1/projects/{self.project.id}/planning-sessions/{self.session.id}"
        self.headers = {"X-KIKokon-User": "morgan"}

    def _release(self, order, keys, **extra):
        return {
            "version": f"2.{order}.0", "title": f"Release {order}", "order": order, "goal": f"Ziel {order}",
            "target_date": "2027-02-01", "target_date_kind": "FIXED", "constraints": "Kein Schemawechsel",
            "task_keys": keys, "rationale": "Begründung", **extra,
        }

    def _put(self, *releases):
        return self.client.put(
            f"{self.url}/proposal", data=json.dumps({"proposal": {"releases": list(releases)}}),
            content_type="application/json", headers=self.headers,
        )

    def _confirm(self):
        return self.client.post(f"{self.url}/confirm", content_type="application/json", headers=self.headers)

    def test_po_can_change_the_proposal_and_nothing_is_created_before_confirmation(self):
        res = self._put(self._release(1, [self.api.task_key, self.ui.task_key]))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()["proposal"]["source"], res.json()["proposal"]["edited_by"]), ("PO", "morgan"))
        # Task verschieben und Feld ändern
        res = self._put(self._release(1, [self.api.task_key], goal="Erst die API"), self._release(2, [self.ui.task_key, self.docs.task_key]))
        self.assertEqual(res.status_code, 200, res.content)
        proposal = res.json()["proposal"]
        self.assertEqual(proposal["releases"][0]["goal"], "Erst die API")
        self.assertEqual(proposal["releases"][1]["task_keys"], [self.ui.task_key, self.docs.task_key])
        self.assertFalse(ProjectRelease.objects.exists())
        self.assertFalse(Task.objects.filter(release__isnull=False).exists())

    def test_invalid_change_is_rejected_and_the_stored_proposal_stays(self):
        self._put(self._release(1, [self.api.task_key, self.ui.task_key]))
        res = self._put(self._release(1, [self.ui.task_key]), self._release(2, [self.api.task_key]))
        self.assertEqual(res.status_code, 422)
        self.assertIn("wartet auf", res.json()["detail"])
        stored = ReleasePlanningSession.objects.get(pk=self.session.pk).proposal
        self.assertEqual(len(stored["releases"]), 1)

    def test_confirmation_creates_releases_and_assignments(self):
        existing = ProjectRelease.objects.create(project=self.project, version="2.2.0", title="Schon geplant", goal="alt")
        self._put(self._release(1, [self.api.task_key]), self._release(2, [self.ui.task_key]))
        res = self._confirm()
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual(data["status"], "CONFIRMED")
        self.assertIsNotNone(data["closed_at"])
        self.assertIn("1 Release(s) angelegt, 2 Task(s) zugeordnet", data["messages"][-1]["content"])
        self.assertEqual([(r["version"], r["created"]) for r in data["proposal"]["result"]], [("2.1.0", True), ("2.2.0", False)])

        new = ProjectRelease.objects.get(version="2.1.0")
        self.assertEqual(
            (new.title, new.order, new.goal, str(new.target_date), new.target_date_kind, new.constraints, new.status, new.target_branch),
            ("Release 1", 1, "Ziel 1", "2027-02-01", "FIXED", "Kein Schemawechsel", "PLANNED", "main"),
        )
        self.assertEqual(Task.objects.get(pk=self.api.pk).release_id, new.id)
        self.assertEqual(Task.objects.get(pk=self.ui.pk).release_id, existing.id)
        existing.refresh_from_db()
        self.assertEqual(existing.goal, "alt")  # ein bestehendes Release bekommt nur die Tasks
        self.assertIsNone(Task.objects.get(pk=self.docs.pk).release_id)
        self.assertEqual(ProjectRelease.objects.count(), 2)
        # zweite Bestätigung und spätere Änderungen sind zu
        self.assertEqual(self._confirm().status_code, 409)
        self.assertEqual(self._put(self._release(1, [self.api.task_key])).status_code, 409)
        self.assertEqual(ProjectRelease.objects.count(), 2)

    def test_release_without_version_gets_a_draft_version(self):
        self._put(self._release(1, [self.api.task_key], version=""))
        self.assertEqual(self._confirm().status_code, 200)
        self.assertEqual(ProjectRelease.objects.get().version, "DRAFT-1")

    def test_confirmation_is_atomic_when_a_later_step_fails(self):
        self._put(self._release(1, [self.api.task_key]), self._release(2, [self.ui.task_key]))
        Task.objects.filter(pk=self.ui.pk).update(status="CLOSED")  # zwischenzeitlich abgeschlossen
        res = self._confirm()
        self.assertEqual(res.status_code, 409)
        self.assertIn(self.ui.task_key, res.json()["detail"])
        self.assertFalse(ProjectRelease.objects.exists())  # auch das erste Release wurde zurückgerollt
        self.assertIsNone(Task.objects.get(pk=self.api.pk).release_id)
        self.assertEqual(ReleasePlanningSession.objects.get(pk=self.session.pk).status, "OPEN")

    def test_confirmation_checks_against_the_current_state(self):
        self._put(self._release(1, [self.api.task_key]))
        ProjectRelease.objects.create(project=self.project, version="2.1.0", title="Inzwischen ausgerollt", status="DEPLOYED_PROD")
        res = self._confirm()
        self.assertEqual(res.status_code, 422)
        self.assertIn("bereits ausgerollt", res.json()["detail"])
        self.assertEqual(ProjectRelease.objects.count(), 1)

    def test_confirmation_needs_a_proposal_and_no_running_round(self):
        self.assertEqual(self._confirm().status_code, 409)
        self._put(self._release(1, [self.api.task_key]))
        with patch("apps.projects.planning_router.run_in_background"):
            self.client.post(f"{self.url}/messages", data=json.dumps({"content": "Noch eine Frage"}), content_type="application/json")
        res = self._confirm()
        self.assertEqual(res.status_code, 409)
        self.assertIn("KI-Runde", res.json()["detail"])
        self.assertFalse(ProjectRelease.objects.exists())

    def test_cancelled_session_cannot_be_confirmed(self):
        self._put(self._release(1, [self.api.task_key]))
        self.client.post(f"{self.url}/cancel", content_type="application/json")
        self.assertEqual(self._confirm().status_code, 409)
        self.assertFalse(ProjectRelease.objects.exists())

    def test_ai_proposal_can_be_confirmed_unchanged(self):
        ReleasePlanningSession.objects.filter(pk=self.session.pk).update(
            proposal={**ai.validate_proposal(self.session, {"releases": [self._release(1, [self.api.task_key])]}), "source": "KI"}
        )
        self.assertEqual(self._confirm().status_code, 200)
        self.assertEqual(Task.objects.get(pk=self.api.pk).release.version, "2.1.0")
