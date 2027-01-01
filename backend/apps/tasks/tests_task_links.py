"""TW-154: Abhängigkeiten aus beiden Richtungen, mit Task-Nummer und schon beim Anlegen."""
import json

from django.test import TestCase
from config.test_client import ApiReader

from apps.projects.models import Project
from apps.tasks.models import Task, TaskLink


class TaskLinkTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW")
        self.a = Task.objects.create(title="A", project=self.project)
        self.b = Task.objects.create(title="B", project=self.project, status="IN_PROGRESS")

    def _post(self, url, body):
        return self.client.post(url, data=json.dumps(body), content_type="application/json")

    def _links(self, task):
        return self.client.get(f"/api/v1/tasks/{task.id}/links").json()

    def test_links_name_the_task_key_of_the_other_side_in_both_directions(self):
        res = self._post(f"/api/v1/tasks/{self.a.id}/links", {"target_task_id": str(self.b.id), "link_type": "BLOCKS"})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["related_task_key"], self.b.task_key)
        out = self._links(self.a)[0]
        self.assertEqual((out["direction"], out["related_task_key"], out["related_task_status"]), ("OUTGOING", self.b.task_key, "IN_PROGRESS"))
        incoming = self._links(self.b)[0]
        self.assertEqual((incoming["direction"], incoming["related_task_key"], incoming["relation_label"]), ("INCOMING", self.a.task_key, "wird blockiert von"))
        listed = {t["task_key"]: t for t in self.client.get("/api/v1/tasks").json()}
        self.assertEqual(listed[self.b.task_key]["links"][0]["related_task_key"], self.a.task_key)

    def test_depends_on_is_stored_as_the_reverse_block_and_can_be_removed_from_either_side(self):
        # „A hängt ab von B“ legt die Oberfläche als „B blockiert A“ an
        res = self._post(f"/api/v1/tasks/{self.b.id}/links", {"target_task_id": str(self.a.id), "link_type": "BLOCKS"})
        link_id = res.json()["id"]
        self.assertEqual(self._links(self.a)[0]["relation_label"], "wird blockiert von")
        self.assertEqual(self.client.delete(f"/api/v1/tasks/{self.a.id}/links/{link_id}").status_code, 200)
        self.assertEqual(TaskLink.objects.count(), 0)

    def test_two_tasks_cannot_block_each_other(self):
        self._post(f"/api/v1/tasks/{self.a.id}/links", {"target_task_id": str(self.b.id), "link_type": "BLOCKS"})
        res = self._post(f"/api/v1/tasks/{self.b.id}/links", {"target_task_id": str(self.a.id), "link_type": "BLOCKS"})
        self.assertEqual(res.status_code, 409, res.content)
        self.assertIn("gegenseitig", res.json()["detail"])
        # andere Arten bleiben in beide Richtungen möglich, dieselbe Beziehung entsteht nicht doppelt
        self.assertEqual(self._post(f"/api/v1/tasks/{self.b.id}/links", {"target_task_id": str(self.a.id), "link_type": "RELATES_TO"}).status_code, 200)
        self._post(f"/api/v1/tasks/{self.a.id}/links", {"target_task_id": str(self.b.id), "link_type": "BLOCKS"})
        self.assertEqual(TaskLink.objects.filter(link_type="BLOCKS").count(), 1)

    def test_new_task_is_created_together_with_its_dependencies(self):
        res = self._post("/api/v1/tasks", {
            "title": "Neu", "project_id": str(self.project.id),
            "pending_links": [
                {"other_task_id": str(self.a.id), "relation": "BLOCKED_BY"},
                {"other_task_id": str(self.b.id), "relation": "BLOCKS"},
                {"other_task_id": str(self.b.id), "relation": "RELATES_TO"},
                {"other_task_id": str(self.a.id), "relation": "BLOCKED_BY"},  # doppelt: entsteht nur einmal
            ],
        })
        self.assertEqual(res.status_code, 201, res.content)
        new = Task.objects.get(id=res.json()["id"])
        self.assertTrue(TaskLink.objects.filter(source_task=self.a, target_task=new, link_type="BLOCKS").exists())
        self.assertTrue(TaskLink.objects.filter(source_task=new, target_task=self.b, link_type="BLOCKS").exists())
        self.assertTrue(TaskLink.objects.filter(source_task=new, target_task=self.b, link_type="RELATES_TO").exists())
        self.assertEqual(TaskLink.objects.count(), 3)
        labels = sorted((l["relation_label"], l["related_task_key"]) for l in res.json()["links"])
        self.assertIn(("wird blockiert von", self.a.task_key), labels)

    def test_unknown_link_target_creates_neither_task_nor_links(self):
        before = Task.objects.count()
        res = self._post("/api/v1/tasks", {
            "title": "Neu", "pending_links": [
                {"other_task_id": str(self.a.id), "relation": "BLOCKS"},
                {"other_task_id": "00000000-0000-0000-0000-00000000dead", "relation": "BLOCKED_BY"},
            ],
        })
        self.assertEqual(res.status_code, 400, res.content)
        self.assertEqual((Task.objects.count(), TaskLink.objects.count()), (before, 0))
        self.assertEqual(self._post("/api/v1/tasks", {"title": "x", "pending_links": [{"other_task_id": str(self.a.id), "relation": "FREI"}]}).status_code, 422)
        self.assertEqual(self._post("/api/v1/tasks", {"title": "ohne Beziehungen"}).status_code, 201)
