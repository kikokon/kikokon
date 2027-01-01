from django.test import TestCase
from config.test_client import ApiReader
from apps.tasks.models import Task, CodeSnippet
from apps.tasks.services import validate_yaml_content


class YamlValidationServiceTest(TestCase):
    def test_valid_ha_automation(self):
        yaml_content = """
alias: "Test Automation"
trigger:
  - platform: state
    entity_id: binary_sensor.door
    to: "on"
action:
  - service: light.turn_on
    target:
      entity_id: light.hallway
"""
        result = validate_yaml_content(yaml_content, snippet_type="HA_AUTOMATION")
        self.assertTrue(result["is_valid"])
        self.assertEqual(len(result["errors"]), 0)

    def test_invalid_syntax_yaml(self):
        broken_yaml = "alias: [broken: unclosed"
        result = validate_yaml_content(broken_yaml, snippet_type="HA_AUTOMATION")
        self.assertFalse(result["is_valid"])
        self.assertIn("YAML-Syntaxfehler", result["errors"][0])

    def test_missing_action_in_ha_automation(self):
        yaml_content = """
alias: "Incomplete Automation"
trigger:
  - platform: state
    entity_id: binary_sensor.door
"""
        result = validate_yaml_content(yaml_content, snippet_type="HA_AUTOMATION")
        self.assertFalse(result["is_valid"])
        self.assertTrue(any("action" in err for err in result["errors"]))


class TaskModelTest(TestCase):
    def test_create_task_with_snippet(self):
        task = Task.objects.create(
            title="Lüftungssteuerung Bad",
            category="HOME_ASSISTANT",
            priority="HIGH",
            device_target="esp32-sensor-bad"
        )
        snippet = CodeSnippet.objects.create(
            task=task,
            snippet_type="HA_AUTOMATION",
            title="Abluftautomatik",
            code_content="alias: Test\ntrigger:\n  - platform: numeric_state\naction:\n  - service: fan.turn_on"
        )
        self.assertEqual(task.snippets.count(), 1)
        self.assertEqual(snippet.task, task)


class TaskPaginationApiTests(TestCase):
    client_class = ApiReader

    def test_tasks_paged_and_limit_offset(self):
        for idx in range(5):
            Task.objects.create(title=f"Paged Task {idx}", category="GENERAL")

        resp = self.client.get("/api/v1/tasks/paged?limit=2&offset=1&search=Paged")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["total"], 5)
        self.assertEqual(data["limit"], 2)
        self.assertEqual(data["offset"], 1)
        self.assertEqual(len(data["items"]), 2)

        resp_list = self.client.get("/api/v1/tasks?limit=3&offset=0")
        self.assertEqual(resp_list.status_code, 200)
        self.assertEqual(len(resp_list.json()), 3)


class TaskProjectLockAndDuplicateTests(TestCase):
    def test_cross_project_move_blocked_and_duplicate_supported(self):
        import json
        from apps.projects.models import Project, ProjectThread

        p1 = Project.objects.create(name="Projekt A")
        p2 = Project.objects.create(name="Projekt B")
        th1 = ProjectThread.objects.create(project=p1, title="Thread A")
        task = Task.objects.create(
            title="Shared Auth Feature",
            description="Details",
            status="IN_PROGRESS",
            priority="HIGH",
            category="SECURITY_COMPLIANCE",
            project=p1,
            thread=th1,
        )
        CodeSnippet.objects.create(
            task=task,
            snippet_type="BACKEND_CODE",
            title="Guard",
            code_content="print('ok')",
        )

        # 1. Moving existing task to p2 is blocked
        resp_move = self.client.put(
            f"/api/v1/tasks/{task.id}",
            data=json.dumps({"project_id": str(p2.id)}),
            content_type="application/json",
        )
        self.assertEqual(resp_move.status_code, 400)

        # 2. Duplicating task to p2 succeeds with TODO status, snippets, and cleared thread
        resp_dup = self.client.post(
            f"/api/v1/tasks/{task.id}/duplicate",
            data=json.dumps({"target_project_id": str(p2.id), "include_snippets": True}),
            content_type="application/json",
        )
        self.assertEqual(resp_dup.status_code, 200)
        cloned = resp_dup.json()
        self.assertEqual(cloned["project_id"], str(p2.id))
        self.assertEqual(cloned["status"], "TODO")
        self.assertIsNone(cloned["thread_id"])
        self.assertEqual(cloned["snippet_count"], 1)
        self.assertEqual(cloned["title"], "Shared Auth Feature")


class TaskEndpointsExtendedTests(TestCase):
    client_class = ApiReader

    def test_task_crud_snippets_links_burndown_and_pause(self):
        import json
        from apps.projects.models import Project, ProjectRelease

        proj = Project.objects.create(name="Tasks Full")
        release = ProjectRelease.objects.create(project=proj, title="Release", version="1")
        create_res = self.client.post(
            "/api/v1/tasks",
            data=json.dumps({
                "title": "API Test Task",
                "description": "Beschreibung",
                "status": "TODO",
                "priority": "HIGH",
                "category": "BACKEND_SERVICE",
                "story_points": 3,
                "project_id": str(proj.id),
            }),
            content_type="application/json",
        )
        self.assertEqual(create_res.status_code, 201)
        task_id = create_res.json()["id"]

        # Detail & Update
        detail = self.client.get(f"/api/v1/tasks/{task_id}")
        self.assertEqual(detail.status_code, 200)
        upd = self.client.put(
            f"/api/v1/tasks/{task_id}",
            data=json.dumps({"status": "IN_PROGRESS", "story_points": 5, "release_id": str(release.id)}),
            content_type="application/json",
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["status"], "IN_PROGRESS")

        # Toggle pause
        pause = self.client.post(f"/api/v1/tasks/{task_id}/toggle-pause", content_type="application/json")
        self.assertEqual(pause.status_code, 200)
        self.assertTrue(pause.json()["is_paused"])

        # Snippets CRUD
        snip = self.client.post(
            f"/api/v1/tasks/{task_id}/snippets",
            data=json.dumps({
                "snippet_type": "BACKEND_CODE",
                "title": "Helper",
                "code_content": "def ok(): return True",
            }),
            content_type="application/json",
        )
        self.assertEqual(snip.status_code, 201)
        sid = snip.json()["id"]

        snip_upd = self.client.put(
            f"/api/v1/tasks/{task_id}/snippets/{sid}",
            data=json.dumps({"title": "Helper v2", "code_content": "def ok(): return 1"}),
            content_type="application/json",
        )
        self.assertEqual(snip_upd.status_code, 200)
        self.assertEqual(self.client.delete(f"/api/v1/tasks/{task_id}/snippets/{sid}").status_code, 200)

        # Links CRUD
        other = Task.objects.create(title="Blocker Task", project=proj)
        lnk = self.client.post(
            f"/api/v1/tasks/{task_id}/links",
            data=json.dumps({"target_task_id": str(other.id), "link_type": "BLOCKS"}),
            content_type="application/json",
        )
        self.assertEqual(lnk.status_code, 200)
        lid = lnk.json()["id"]
        self.assertEqual(self.client.get(f"/api/v1/tasks/{task_id}/links").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/v1/tasks/{task_id}/links/{lid}").status_code, 200)

        # Burndown & filtered list
        bd = self.client.get(f"/api/v1/tasks/burndown/stats?project_id={proj.id}")
        self.assertEqual(bd.status_code, 200)
        flt = self.client.get(f"/api/v1/tasks?project_id={proj.id}&status=IN_PROGRESS&search=API")
        self.assertEqual(flt.status_code, 200)
        self.assertEqual(len(flt.json()), 1)

        self.assertEqual(self.client.delete(f"/api/v1/tasks/{task_id}").status_code, 200)


class TaskCategorySchemaTests(TestCase):
    def test_schema_accepts_every_model_category(self):
        from typing import get_args

        from apps.tasks.models import Task
        from apps.tasks.schemas import TaskCategoryType

        missing = {value for value, _ in Task.CATEGORY_CHOICES} - set(get_args(TaskCategoryType))
        self.assertEqual(missing, set())

    def test_create_task_with_feature_and_bugfix_category(self):
        import json

        from django.test import Client

        for category in ("FEATURE_FULLSTACK", "BUGFIX"):
            r = Client().post(
                "/api/v1/tasks",
                data=json.dumps({"title": f"Test {category}", "category": category}),
                content_type="application/json",
            )
            self.assertIn(r.status_code, (200, 201), r.content)
            self.assertEqual(r.json()["category"], category)


class MergedTaskStatusGuardTests(TestCase):
    """Nach „PR mergen“ darf ein veralteter Dialog den Task nicht wieder öffnen (TW-114)."""

    def setUp(self):
        self.task = Task.objects.create(
            title="Gemergt", status="CLOSED", forgejo_pr_number=146, forgejo_pr_merged=True
        )

    def _put(self, data):
        return self.client.put(f"/api/v1/tasks/{self.task.id}", data=data, content_type="application/json")

    def test_reopening_merged_task_is_rejected(self):
        for status in ("APPROVED", "IN_PROGRESS"):
            with self.subTest(status=status):
                res = self._put({"status": status})
                self.assertEqual(res.status_code, 409, res.content)
                self.assertIn("PR #146", res.json()["detail"])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "CLOSED")

    def test_other_fields_and_done_closed_stay_editable(self):
        self.assertEqual(self._put({"title": "Neu", "tags": ["x"]}).status_code, 200)
        self.assertEqual(self._put({"status": "DONE"}).status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual((self.task.title, self.task.status), ("Neu", "DONE"))


class TaskStatusLabelTests(TestCase):
    """Status DONE heißt für Logs, Meldungen und Choice-Displays einheitlich „Erledigt“ (TW-324)."""

    def test_done_status_display_is_erledigt(self):
        self.assertEqual(dict(Task.STATUS_CHOICES)["DONE"], "Erledigt")
        task = Task.objects.create(title="Fertiger Task", status="DONE")
        self.assertEqual(task.get_status_display(), "Erledigt")
        self.assertIn("(Erledigt)", str(task))


class ValidateYamlEndpointRoutingTests(TestCase):
    """TW-400: POST /api/v1/tasks/validate-yaml darf nicht von /{task_id} verschattet werden."""

    def test_validate_yaml_endpoint_is_reachable_via_http_post(self):
        import json

        valid_res = self.client.post(
            "/api/v1/tasks/validate-yaml",
            data=json.dumps({
                "code_content": "alias: Test\ntrigger:\n  - platform: state\naction:\n  - service: light.turn_on\n",
                "snippet_type": "HA_AUTOMATION",
            }),
            content_type="application/json",
        )
        self.assertEqual(valid_res.status_code, 200, valid_res.content)
        self.assertTrue(valid_res.json()["is_valid"])

        invalid_res = self.client.post(
            "/api/v1/tasks/validate-yaml",
            data=json.dumps({
                "code_content": "alias: [broken: unclosed",
                "snippet_type": "HA_AUTOMATION",
            }),
            content_type="application/json",
        )
        self.assertEqual(invalid_res.status_code, 200, invalid_res.content)
        self.assertFalse(invalid_res.json()["is_valid"])
        self.assertTrue(invalid_res.json()["errors"])
