import json
from secrets import token_bytes, token_urlsafe
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, override_settings

from apps.projects import secret_box
from apps.projects.models import Project
from apps.tasks.models import Task
from .models import AgentExecutionRun, RetiredWorktree, TaskWorkerBinding, Worker, WorkerQueueEntry

URL = "/api/v1/workers"
ADDRESS = "https://example.org"
NEW_ADDRESS = "https://other.example.org"


@override_settings(WORKER_ALLOWED_URLS=[ADDRESS, NEW_ADDRESS])
class WorkersApiTests(TestCase):
    def setUp(self):
        self.auth = token_urlsafe()
        self.enterContext(override_settings(
            KIKOKON_API_TOKEN=self.auth, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="role-test",
        ))
        self.enterContext(patch.object(secret_box, "_load_keys", return_value=[token_bytes(32)]))
        self.worker = Worker.objects.create(name="A", address=ADDRESS, position=5)
        self.path = f"/{self.worker.pk}"
        self.token = token_urlsafe()

    def request(self, method, path="", data=None, status=200):
        response = self.client.generic(
            method, URL + path, json.dumps(data) if data is not None else "", content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.auth}",
        )
        self.assertNotIn(self.token.encode(), response.content)
        self.assertEqual(response.status_code, status, response.content)
        return response.json() if response.content else None

    def test_only_admin_can_manage_workers(self):
        with override_settings(KIKOKON_API_TOKEN_ROLE="PRODUCT_OWNER"):
            self.request("GET", status=403)
            self.request("POST", data={"name": "B", "address": ADDRESS}, status=403)
            self.request("PATCH", self.path, {"name": "B"}, 403)
            self.request("DELETE", self.path, status=403)
            self.request("PUT", "/order", {"worker_ids": [self.worker.pk]}, 403)
            self.request("PUT", self.path + "/token", {"token": self.token}, 403)
        self.assertEqual(list(Worker.objects.values_list("name", "position")), [("A", 5)])

    def test_list_reports_cached_capabilities_and_models_read_only(self):
        self.worker.capabilities = ["jobs"]
        self.worker.cached_models = {"cli": [{"id": "test", "label": "Modell"}]}
        self.worker.save()
        result = self.request("GET")[0]
        self.assertEqual(result["capabilities"], self.worker.capabilities)
        self.assertEqual(result["cached_models"], self.worker.cached_models)
        for field in ("capabilities", "cached_models"):
            self.request("PATCH", self.path, {field: result[field]}, 422)

    def test_create_update_and_delete_with_projects_and_wake_settings(self):
        project = Project.objects.create(name="P")
        data = {
            "name": "B", "address": NEW_ADDRESS, "max_parallel": 3, "repo_root": "/repos",
            "wol_mac": token_bytes(6).hex(":"), "wol_broadcast": "192.0.2.255", "project_ids": [str(project.pk)],
        }
        created = self.request("POST", data={**data, "token": self.token}, status=201)
        self.assertEqual({key: created[key] for key in data}, data)
        self.assertEqual(created["position"], 6)
        self.assertTrue(created["token_set"])
        self.assertTrue(created["token_set_at"])
        worker = Worker.objects.get(pk=created["id"])
        self.assertEqual(worker.get_token(), self.token)
        self.assertNotIn(worker.token_enc, json.dumps(created))
        self.assertEqual(self.request("GET")[1], created)
        path = f"/{worker.pk}"
        changed = self.request("PATCH", path, {"project_ids": [], "wol_broadcast": "", "max_parallel": 2})
        self.assertEqual(changed["project_ids"], [])
        self.assertIsNone(changed["wol_broadcast"])
        self.assertEqual(changed["max_parallel"], 2)
        self.assertEqual(changed["token_set_at"], created["token_set_at"])
        self.request("DELETE", path, status=204)
        self.assertFalse(Worker.objects.filter(pk=worker.pk).exists())

    def test_order_is_complete_and_gapless(self):
        other = Worker.objects.create(name="B", address=NEW_ADDRESS, position=9)
        for ids in ([other.pk], [other.pk, other.pk], [other.pk, other.pk + 1]):
            self.request("PUT", "/order", {"worker_ids": ids}, 422)
            self.assertEqual(list(Worker.objects.values_list("position", flat=True)), [5, 9])
        self.request("PUT", "/order", {"worker_ids": [other.pk, self.worker.pk]})
        self.assertEqual(list(Worker.objects.values_list("pk", "position")), [(other.pk, 1), (self.worker.pk, 2)])

    def test_set_and_replace_token_without_echo(self):
        for token in (token_urlsafe(), self.token):
            result = self.request("PUT", self.path + "/token", {"token": token})
            self.worker.refresh_from_db()
            self.assertEqual(self.worker.get_token(), token)
            self.assertTrue(result["token_set"])
            self.assertTrue(result["token_set_at"])
            self.assertNotIn(token, json.dumps(result))
            self.assertNotIn(self.worker.token_enc, json.dumps(self.request("GET")))
        self.request("PATCH", self.path, {"token": self.token, "max_parallel": 0}, 422)
        self.request("PUT", self.path + "/token", {"token": [self.token]}, 422)

    def test_address_change_with_and_without_new_token(self):
        old = token_urlsafe()
        self.worker.set_token(old)
        self.worker.reachable = True
        self.worker.capabilities = ["jobs"]
        self.worker.cached_models = {"cli": ["model"]}
        self.worker.busy_until_next_status = True
        self.worker.save()
        result = self.request("PATCH", self.path, {"address": NEW_ADDRESS, "token": self.token})
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.address, NEW_ADDRESS)
        self.assertEqual(self.worker.get_token(), self.token)
        self.assertIsNone(self.worker.reachable)
        self.assertEqual(self.worker.capabilities, [])
        self.assertEqual(self.worker.cached_models, {})
        self.assertFalse(self.worker.busy_until_next_status)
        self.assertNotIn(old, json.dumps(result))
        self.assertTrue(result["token_set"])
        result = self.request("PATCH", self.path, {"address": ADDRESS})
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.address, ADDRESS)
        self.assertEqual(self.worker.get_token(), "")
        self.assertFalse(result["token_set"])
        self.assertIsNone(result["token_set_at"])

    def test_failed_encryption_rolls_back_address_and_old_token(self):
        self.worker.set_token(self.token)
        self.worker.save()
        with patch.object(secret_box, "encrypt_text", side_effect=secret_box.SecretsKeyMissing):
            self.request("PATCH", self.path, {"address": NEW_ADDRESS, "token": token_urlsafe()}, 503)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.address, ADDRESS)
        self.assertEqual(self.worker.get_token(), self.token)

    def test_invalid_changes_are_rejected(self):
        for data in ({"address": "https://invalid.example.org"}, {"project_ids": [str(uuid4())]},
                     {"wol_broadcast": "invalid"}, {"max_parallel": 0}, {"name": " "},
                     {"repo_root": "../repos"}, {"wol_mac": "invalid"}):
            self.request("PATCH", self.path, {"token": self.token, **data}, 422)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.address, ADDRESS)
        self.assertFalse(self.worker.token_enc)

    def test_bound_and_waiting_runs_block_delete_and_address_change_only(self):
        self.worker.set_token(self.token)
        self.worker.save()
        run = AgentExecutionRun.objects.create(status="PENDING", worker=self.worker)
        for state in ("bound", "waiting"):
            with self.subTest(state=state):
                if state == "waiting":
                    run.worker = None
                    run.save(update_fields=["worker"])
                    WorkerQueueEntry.objects.create(run=run, worker=self.worker, worker_bound=True)
                for method, data in (("DELETE", None), ("PATCH", {"address": NEW_ADDRESS, "token": token_urlsafe()})):
                    result = self.request(method, self.path, data, 409)
                    self.assertIn("Lauf", result["detail"])
                self.request("PATCH", self.path, {"name": state, "address": ADDRESS})
                self.worker.refresh_from_db()
                self.assertEqual(self.worker.name, state)
                self.assertEqual(self.worker.address, ADDRESS)
                self.assertEqual(self.worker.get_token(), self.token)

    def test_finished_runs_allow_address_change_and_delete_and_remain_in_history(self):
        bound = AgentExecutionRun.objects.create(status="SUCCESS", worker=self.worker)
        waiting = AgentExecutionRun.objects.create(status="FAILED")
        WorkerQueueEntry.objects.create(run=waiting, worker=self.worker, worker_bound=True)

        self.request("PATCH", self.path, {"address": NEW_ADDRESS})
        bound.refresh_from_db()
        self.assertEqual(bound.worker_id, self.worker.pk)
        self.request("DELETE", self.path, status=204)
        bound.refresh_from_db()
        waiting.refresh_from_db()
        self.assertIsNone(bound.worker_id)
        self.assertEqual(bound.status, "SUCCESS")
        self.assertEqual(waiting.status, "FAILED")

    def test_delete_removes_bindings_of_finished_tasks(self):
        project = Project.objects.create(name="P")
        for status in ("DONE", "CLOSED", "WONT_DO"):
            task = Task.objects.create(title=status, project=project, status=status)
            TaskWorkerBinding.objects.create(task=task, worker=self.worker)

        self.request("DELETE", self.path, status=204)
        self.assertFalse(TaskWorkerBinding.objects.filter(worker=self.worker).exists())
        self.assertEqual(Task.objects.filter(project=project).count(), 3)

    def test_open_task_blocks_delete_but_allows_address_change(self):
        task = Task.objects.create(title="T", project=Project.objects.create(name="P"), status="REVIEW")
        binding = TaskWorkerBinding.objects.create(task=task, worker=self.worker)

        result = self.request("DELETE", self.path, status=409)
        self.assertIn("offener Task", result["detail"])
        self.request("PATCH", self.path, {"address": NEW_ADDRESS})
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.address, NEW_ADDRESS)
        binding.refresh_from_db()
        self.assertEqual(binding.worker_id, self.worker.pk)

    def test_retired_worktree_blocks_delete_and_preserves_finished_task_binding(self):
        task = Task.objects.create(title="T", project=Project.objects.create(name="P"), status="DONE")
        binding = TaskWorkerBinding.objects.create(task=task, worker=self.worker)
        worktree = RetiredWorktree.objects.create(
            task=task, worker=self.worker, address=ADDRESS, repo_path="/repos/test", branch="test",
        )

        result = self.request("DELETE", self.path, status=409)
        self.assertIn("Arbeitsverzeichnis", result["detail"])
        self.worker.refresh_from_db()
        binding.refresh_from_db()
        worktree.refresh_from_db()
        self.assertEqual(binding.worker_id, self.worker.pk)
        self.assertEqual(worktree.worker_id, self.worker.pk)
