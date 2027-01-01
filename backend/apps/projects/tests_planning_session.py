"""TW-121: Planungssitzung – Auswahl über Status oder TQL, Kontext für die KI, Anlegen/Laden/Abbrechen."""
import datetime
import json

from django.test import TestCase
from config.test_client import ApiReader

from apps.projects.models import Application, Project, ProjectRelease, ProjectStage, ProjectThread
from apps.projects.models_planning import ReleasePlanningSession
from apps.projects.services_planning import build_context, context_text
from apps.tasks.models import Task, TaskLink


class PlanningSessionTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="ThreadWeaver")
        self.url = f"/api/v1/projects/{self.project.id}/planning-sessions"
        self.thread = ProjectThread.objects.create(project=self.project, title="Releaseplanung")
        self.app = Application.objects.create(name="Backend")
        self.todo = Task.objects.create(
            project=self.project, title="Export bauen", status="TODO", thread=self.thread, application=self.app,
            description="CSV-Export für die Aufgabenliste.\nZweite Zeile.",
        )
        self.refine = Task.objects.create(project=self.project, title="Filter schärfen", status="REFINEMENT")
        self.running = Task.objects.create(project=self.project, title="Läuft schon", status="IN_PROGRESS")
        self.release = ProjectRelease.objects.create(
            project=self.project, version="1.4.0", title="Herbst", order=1, goal="Export für den Jahresabschluss",
            target_date=datetime.date(2026, 12, 20), target_date_kind="FIXED", constraints="Kein Schemawechsel",
        )
        self.done = Task.objects.create(project=self.project, title="Vorarbeit", status="CLOSED", release=self.release)
        self.headers = {"X-KIKokon-User": "morgan"}

    def _create(self, **body):
        return self.client.post(self.url, data=json.dumps(body), content_type="application/json", headers=self.headers)

    # -- Anlegen -----------------------------------------------------------------------------

    def test_session_by_status_selects_todo_and_refinement(self):
        res = self._create()
        self.assertEqual(res.status_code, 201, res.content)
        data = res.json()
        self.assertEqual((data["status"], data["selection_mode"], data["created_by"]), ("OPEN", "STATUS", "morgan"))
        self.assertEqual(data["selection_statuses"], ["TODO", "REFINEMENT"])
        self.assertCountEqual(data["task_ids"], [str(self.todo.id), str(self.refine.id)])
        self.assertEqual(data["messages"][0]["role"], "SYSTEM")
        only_todo = self._create(statuses=["TODO"]).json()
        self.assertEqual(only_todo["task_ids"], [str(self.todo.id)])

    def test_session_by_tql_keeps_query_and_hits(self):
        res = self._create(tql_query='status = IN_PROGRESS OR title ~ "Export"', task_ids=[str(self.running.id), str(self.todo.id)])
        self.assertEqual(res.status_code, 201, res.content)
        data = res.json()
        self.assertEqual(data["selection_mode"], "TQL")
        self.assertEqual(data["tql_query"], 'status = IN_PROGRESS OR title ~ "Export"')
        self.assertEqual(data["task_ids"], [str(self.running.id), str(self.todo.id)])
        self.assertEqual(data["selection_statuses"], [])

    def test_invalid_selections_are_rejected_and_nothing_is_stored(self):
        other = Task.objects.create(project=Project.objects.create(name="Fremd"), title="Fremder Task")
        cases = [
            {"statuses": ["IN_PROGRESS"]},
            {"statuses": []},
            {"tql_query": "status = DONE", "task_ids": []},
            {"tql_query": "x", "task_ids": [str(other.id)]},
        ]
        for body in cases:
            with self.subTest(body=body):
                self.assertEqual(self._create(**body).status_code, 400)
        Task.objects.filter(id__in=[self.todo.id, self.refine.id]).update(status="DONE")
        self.assertEqual(self._create().status_code, 400)  # nichts auszuwählen
        self.assertFalse(ReleasePlanningSession.objects.exists())

    def test_creating_a_session_creates_no_release_and_assigns_nothing(self):
        self._create()
        self.assertEqual(ProjectRelease.objects.count(), 1)
        self.assertIsNone(Task.objects.get(id=self.todo.id).release_id)

    # -- Kontext -----------------------------------------------------------------------------

    def test_context_has_connected_tasks_releases_with_core_fields_and_stages(self):
        TaskLink.objects.create(source_task=self.done, target_task=self.todo, link_type="BLOCKS")
        TaskLink.objects.create(source_task=self.todo, target_task=self.refine, link_type="RELATES_TO")
        ProjectStage.objects.create(project=self.project, name="lab-teststage", stage_type="staging")
        ProjectStage.objects.create(
            project=self.project, name="raspberry-pi", stage_type="production", current_release_version="1.3.0"
        )
        ctx = self._create().json()["context"]

        export = next(t for t in ctx["tasks"] if t["title"] == "Export bauen")
        self.assertEqual((export["application"], export["thread_key"]), ("Backend", self.thread.thread_key))
        labels = {(link["label"], link["title"], link["in_selection"]) for link in export["links"]}
        self.assertEqual(labels, {("wartet auf", "Vorarbeit", False), ("hängt zusammen mit", "Filter schärfen", True)})
        self.assertEqual([t["title"] for t in ctx["connected_tasks"]], ["Vorarbeit"])
        self.assertEqual(ctx["connected_tasks"][0]["release_version"], "1.4.0")

        release = ctx["releases"][0]
        self.assertEqual(
            (release["version"], release["goal"], release["target_date"], release["target_date_kind"],
             release["constraints"], release["order"], release["task_count"]),
            ("1.4.0", "Export für den Jahresabschluss", "2026-12-20", "FIXED", "Kein Schemawechsel", 1, 1),
        )
        self.assertEqual([(s["name"], s["role"]) for s in ctx["stages"]], [("lab-teststage", "TEST"), ("raspberry-pi", "PROD")])

        text = context_text(ctx)
        for expected in ("Export bauen", "wartet auf", "Vorarbeit", "Zieltermin 2026-12-20 (fix)",
                         "Ziel: Export für den Jahresabschluss", "raspberry-pi (Prod, aktuell 1.3.0)"):
            self.assertIn(expected, text)

    def test_context_survives_a_deleted_task(self):
        session_id = self._create().json()["id"]
        self.refine.delete()
        ctx = build_context(ReleasePlanningSession.objects.get(id=session_id))
        self.assertEqual([t["title"] for t in ctx["tasks"]], ["Export bauen"])
        self.assertEqual(ctx["missing_task_count"], 1)

    # -- Laden und Abbrechen -----------------------------------------------------------------

    def test_load_list_and_cancel(self):
        session_id = self._create().json()["id"]
        loaded = self.client.get(f"{self.url}/{session_id}")
        self.assertEqual(loaded.status_code, 200)
        self.assertEqual(len(loaded.json()["context"]["tasks"]), 2)
        listed = self.client.get(self.url).json()
        self.assertEqual([s["id"] for s in listed], [session_id])
        self.assertIsNone(listed[0]["context"])

        cancelled = self.client.post(f"{self.url}/{session_id}/cancel", content_type="application/json", headers=self.headers)
        self.assertEqual(cancelled.status_code, 200, cancelled.content)
        data = cancelled.json()
        self.assertEqual(data["status"], "CANCELLED")
        self.assertIsNotNone(data["closed_at"])
        self.assertIn("abgebrochen", data["messages"][-1]["content"])
        self.assertEqual(self.client.post(f"{self.url}/{session_id}/cancel", content_type="application/json").status_code, 409)
        self.assertEqual(self.client.get(f"{self.url}?status=open").json(), [])
        self.assertEqual(ProjectRelease.objects.count(), 1)

    def test_session_is_bound_to_its_project(self):
        session_id = self._create().json()["id"]
        other = Project.objects.create(name="Anderes")
        self.assertEqual(self.client.get(f"/api/v1/projects/{other.id}/planning-sessions/{session_id}").status_code, 404)
        self.assertEqual(self.client.post(f"/api/v1/projects/{other.id}/planning-sessions/{session_id}/cancel", content_type="application/json").status_code, 404)
