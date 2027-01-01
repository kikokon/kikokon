"""TW-767: Bindungen an Worker freigeben und unveröffentlichte Änderungen kennen."""
import json
from datetime import timedelta
from unittest.mock import patch

import requests
from django.db import OperationalError, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from ninja.errors import HttpError

from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks import services_forgejo
from apps.tasks.models import Task
from config import write_protection

from . import router, worker_bindings, worker_queue, worker_repair
from .models import AgentExecutionRun, RetiredWorktree, TaskWorkerBinding, Worker, WorkerQueueEntry
from .models_preview import PreviewSlot, PreviewWorker
from .models_workers import WorkerDirectRun, WorkerRepoSetup
from .sandbox_service import TaskWorktreeService, worker_for_worktree
from .tests_worker_operating_state import (
    ACTIVE, ADDRESS_A, ADDRESS_B, ASSIGNED, DRAINING, OFF, WAITING, ConcurrentStateTests, StateTestCase,
    status_reply,
)
from .worker_service import WorkerService

HEAD = "a" * 40
UNKNOWN, YES, NO = TaskWorkerBinding.Unpublished.values


class FakeWorker:
    """Worktrees eines Workers, wie sie die vorhandenen Endpunkte melden."""

    def __init__(self):
        self.trees = {}
        self.calls = []
        self.error = None
        self.override = {}
        self.during = {}
        self.hook_error = None

    def add(self, slug, **state):
        self.trees[slug] = {"files": [], "changed": ["a.py"], "pushed": True, "head": HEAD, **state}

    def post(self, client, path, payload, timeout):
        action = path.removeprefix("/worktree/")
        self.calls.append((client.worker.name, action, payload["slug"]))
        if hook := self.during.pop(action, None):
            try:
                hook()
            except Exception as exc:  # Der Client fängt jede Ausnahme ab, der Test muss sie trotzdem sehen.
                self.hook_error = exc
                raise
        if self.error:
            Worker.objects.filter(pk=client.worker_id).update(reachable=False)
            raise self.error
        if action in self.override:
            return 200, self.override[action]
        tree = self.trees.get(payload["slug"])
        if action == "status":
            if tree is None:
                return 200, {"supported": True, "exists": False}
            if "merge_head" in payload:
                return 200, {
                    "supported": True, "exists": True, "head_sha": tree["head"], "remote_relation": "unpushed",
                    "uncommitted_files": tree["files"], "changed_files": tree["files"],
                }
            return 200, {
                "supported": True, "exists": True, "head_sha": tree["head"], "pushed": tree["pushed"],
                "uncommitted_files": tree["files"], "changed_files": tree["changed"], "changed_files_available": True,
            }
        if action == "cleanup-merged":
            if tree is None or tree["files"] or tree["head"] != payload["merge_head"]:
                return 200, {"success": False, "message": "Worktree enthält noch lokale Änderungen."}
            del self.trees[payload["slug"]]
            return 200, {"success": True}
        if action == "discard":
            self.trees.pop(payload["slug"], None)
            return 200, {"success": True, "message": "verworfen"}
        if action == "preview/status":
            return 200, {"success": True, "supported": True, "running": False, "active_for_task": False}
        return 200, {"success": True, "supported": True}

    def raise_hook_error(self):
        error, self.hook_error = self.hook_error, None
        if error:
            raise error

    def actions(self):
        return [action for _, action, _ in self.calls]


class BindingSetup:
    def setUp(self):
        super().setUp()
        self.fake = FakeWorker()
        self.addCleanup(self.fake.raise_hook_error)
        self.enterContext(patch.object(
            WorkerService, "post_json", autospec=True,
            side_effect=lambda client, path, payload, timeout: self.fake.post(client, path, payload, timeout),
        ))
        self.enterContext(patch.object(worker_bindings, "_active", set()))
        self.branch_head = self.enterContext(patch.object(
            services_forgejo, "get_branch_head", side_effect=services_forgejo.ForgejoSyncError("fehlt"),
        ))
        self.get_pr = self.enterContext(patch.object(
            services_forgejo, "get_pr", return_value={"merged": True, "head_sha": HEAD, "number": 7},
        ))
        self.project = Project.objects.create(
            name="P", repo_path="/repos/demo", git_url="https://example.org/team/demo.git",
        )
        self.number = 0

    def bound(self, status="IN_PROGRESS", *, worker=None, tree=True, **fields):
        self.number += 1
        task = Task.objects.create(title="T", project=self.project, status=status, **fields)
        slug = TaskWorktreeService()._task_slug(task)
        if tree:
            self.fake.add(slug)
        AgentExecutionRun.objects.create(
            task=task, status="SUCCESS", worker=worker or self.a,
            worktree_path=f"/repos/.kikokon-worktrees/demo-{slug}",
        )
        TaskWorkerBinding.objects.create(task=task, worker=worker or self.a)
        return task

    def merged(self, **options):
        return self.bound("REVIEW", forgejo_pr_merged=True, forgejo_pr_number=7, **options)

    def binding(self, task):
        return TaskWorkerBinding.objects.filter(task=task).first()

    def slug(self, task):
        return TaskWorktreeService()._task_slug(task)

    def check(self):
        """Ein Takt mit sofort ausgeführter Prüfung. Läufe starten weiter nur zum Schein."""
        def start(fn, *args, **kwargs):
            if fn is worker_bindings._check_worker:
                fn(*args, **kwargs)
            else:
                self.background(fn, *args, **kwargs)

        with patch.object(router, "run_in_background", side_effect=start):
            worker_bindings.tick()
        self.fake.raise_hook_error()

    def due(self):
        TaskWorkerBinding.objects.update(next_check_at=None)

    def codes(self, worker=None):
        return [reason.code for reason in worker_bindings.hold_reasons(worker or self.a)]


class BindingTestCase(BindingSetup, StateTestCase):
    pass


class ReleaseTests(BindingTestCase):
    def test_merge_releases_only_after_the_worker_confirms(self):
        task = self.merged()
        worker_bindings.clean_up(task, TaskWorktreeService())
        self.assertEqual(self.fake.actions(), ["discard", "status"])
        self.assertIsNone(self.binding(task))
        self.assertIsNone(worker_for_worktree(task))
        self.assertEqual(self.codes(), [])

    def test_failed_or_unclear_cleanup_keeps_the_binding(self):
        cases = {
            "abgelehnt": ("discard", {"success": False, "message": "Zweig nicht entfernt"}),
            "leer": ("discard", {}),
            "kein Wahrheitswert": ("discard", {"success": "ja"}),
            "Status unklar": ("status", {"supported": False, "exists": False, "message": "nicht geklont"}),
            "Status ohne Angabe": ("status", {"supported": True}),
            "Worktree noch da": ("status", {"supported": True, "exists": True, "uncommitted_files": []}),
        }
        for name, (action, reply) in cases.items():
            with self.subTest(name):
                self.fake.override = {action: reply}
                task = self.merged()
                worker_bindings.clean_up(task, TaskWorktreeService())
                self.assertEqual(worker_for_worktree(task), self.a)
                self.assertIn("CLEANUP", self.codes())
                self.assertIsNone(self.binding(task).cleanup_until)

    def test_unreachable_worker_keeps_the_binding(self):
        task = self.merged()
        TaskWorkerBinding.objects.update(unpublished=NO, checked_at=timezone.now())
        self.fake.error = requests.ConnectionError()
        worker_bindings.clean_up(task, TaskWorktreeService())
        self.assertEqual(worker_for_worktree(task), self.a)
        # Ob der Schreibversuch noch ankam, weiß niemand.
        self.assertEqual(self.codes(), ["UNKNOWN", "CLEANUP"])

    def test_merge_route_and_discard_endpoint_release(self):
        task = self.bound("REVIEW", forgejo_pr_number=7)
        router._record_pr_merge(task, "", keep_worktree=False)
        self.assertIsNone(self.binding(task))
        closed = self.bound("WONT_DO")
        response = self.client.post(f"/api/v1/ai/worker/worktree/{closed.pk}/discard", content_type="application/json",
                                    HTTP_X_KIKOKON_ROLE="ADMIN")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["success"])
        self.assertIsNone(self.binding(closed))

    def test_merge_with_kept_worktree_keeps_binding_and_reports_changes(self):
        task = self.bound("REVIEW", forgejo_pr_number=7)
        self.fake.trees[self.slug(task)]["files"] = ["neu.py"]
        router._record_pr_merge(task, "", keep_worktree=True)
        self.check()
        self.assertEqual(self.binding(task).unpublished, YES)
        self.assertIn(self.slug(task), self.fake.trees)
        self.assertEqual(self.codes(), ["UNPUBLISHED", "CLEANUP"])

    def test_external_merge_releases_after_safe_cleanup(self):
        from apps.cicd import services_forgejo as cicd

        task = self.merged()
        with patch("apps.ai_assistant.sandbox_service.check_merge_worktree", return_value=True), \
                patch.object(cicd.connections, "close_all"):
            cicd._cleanup_external_merge(Task.objects.filter(pk=task.pk), HEAD)
        self.assertEqual(self.fake.actions()[0], "cleanup-merged")
        self.assertIsNone(self.binding(task))

    def test_discarding_an_open_task_keeps_its_worker(self):
        task = self.bound()
        worker_bindings.clean_up(task, TaskWorktreeService())
        self.assertEqual(worker_for_worktree(task), self.a)
        self.assertEqual(self.binding(task).unpublished, NO)
        self.assertEqual(self.codes(), ["BINDING"])

    def test_tick_cleans_only_merged_tasks_and_only_when_published(self):
        merged = self.merged()
        done = self.bound("DONE", forgejo_pr_merged=True, forgejo_pr_number=7)
        closed = [self.bound(status) for status in ("DONE", "CLOSED", "WONT_DO")]
        lost = self.merged()
        self.fake.trees[self.slug(lost)]["head"] = "b" * 40
        self.branch_head.side_effect = lambda task, branch: HEAD
        self.check()
        self.assertIsNone(self.binding(merged))
        self.assertIsNone(self.binding(done))
        # Ohne Merge kann im Worktree noch etwas Ungesichertes liegen, das Git nicht meldet (.env, lokale Datenbank).
        for task in (*closed, lost):
            self.assertIsNotNone(self.binding(task))
        self.assertEqual(set(self.fake.trees), {self.slug(task) for task in (*closed, lost)})
        self.assertNotIn("discard", self.fake.actions())
        text = " ".join(reason.text for reason in worker_bindings.hold_reasons(self.a))
        self.assertIn("Task fertig, Arbeitskopie noch da", text)
        self.assertIn("Verwerfen", text)

    def test_unmerged_task_is_released_once_its_worktree_is_gone(self):
        task = self.bound("CLOSED")
        self.check()
        self.assertIsNotNone(self.binding(task))
        self.fake.trees.clear()
        self.due()
        self.check()
        self.assertIsNone(self.binding(task))

    def test_running_preview_postpones_the_cleanup(self):
        task = self.merged()
        PreviewWorker.objects.create(slug=self.slug(task), worker=self.a, repo_path="/repos/demo")
        for reply in (
            {"supported": True, "success": True, "running": True, "active_for_task": True},
            {"supported": False}, {},
        ):
            with self.subTest(reply=reply):
                self.fake.override = {"preview/status": reply}
                self.due()
                self.check()
                self.assertIn("preview/status", self.fake.actions())
                self.assertNotIn("cleanup-merged", self.fake.actions())
                self.assertIsNotNone(self.binding(task))
        self.fake.override = {}
        self.due()
        self.check()
        self.assertIsNone(self.binding(task))

    def test_tick_never_cleans_without_a_published_head(self):
        self.get_pr.side_effect = services_forgejo.ForgejoSyncError("fehlt")
        task = self.merged()
        self.check()
        self.assertNotIn("cleanup-merged", self.fake.actions())
        self.assertIn(self.slug(task), self.fake.trees)
        self.assertIsNotNone(self.binding(task))

    def test_open_and_reopened_tasks_are_checked_but_never_cleaned(self):
        tasks = [self.bound(), self.bound("REVIEW"), self.bound(
            "IN_PROGRESS", forgejo_pr_merged=True, forgejo_pr_number=7,
        )]
        self.check()
        self.assertEqual(set(self.fake.actions()), {"status"})
        for task in tasks:
            self.assertEqual(self.binding(task).unpublished, NO)
        self.assertEqual(self.codes(), ["BINDING"])

    def test_missing_worktree_after_a_refused_cleanup_is_no_confirmation(self):
        """Der Worktree ist weg, der lokale Zweig mit eigenen Commits nicht."""
        task = self.merged()
        self.fake.override = {"cleanup-merged": {
            "success": False, "message": "Lokaler Zweig konnte nicht sicher entfernt werden.",
        }}
        self.fake.during["cleanup-merged"] = lambda: self.fake.trees.clear()
        self.check()
        self.due()
        self.check()
        self.assertIsNotNone(self.binding(task))
        reasons = worker_bindings.hold_reasons(self.a)
        self.assertIn("Lokaler Zweig", " ".join(reason.text for reason in reasons))
        # Erst das ausdrückliche Verwerfen entfernt auch den Zweig.
        self.fake.override = {}
        worker_bindings.clean_up(task, TaskWorktreeService(), explicit=True)
        self.assertIsNone(self.binding(task))

    def test_every_recorded_worktree_must_be_gone(self):
        task = self.merged(tree=False)
        AgentExecutionRun.objects.create(
            task=task, status="SUCCESS", worker=self.a,
            worktree_path=f"/alt/.threadweaver-worktrees/frueher-{self.slug(task)}",
        )
        seen = []
        post = self.fake.post

        def by_repo(client, path, payload, timeout):
            seen.append(payload["repo_path"])
            if payload["repo_path"] == "/alt/frueher":
                return 200, {"supported": False, "exists": False, "message": "nicht geklont"}
            return post(client, path, payload, timeout)

        with patch.object(self.fake, "post", side_effect=by_repo):
            self.check()
        self.assertEqual(set(seen), {"/repos/demo", "/alt/frueher"})
        self.assertIsNotNone(self.binding(task))

    def test_one_removed_worktree_does_not_settle_a_note_about_another(self):
        task = self.merged()
        AgentExecutionRun.objects.create(
            task=task, status="SUCCESS", worker=self.a,
            worktree_path=f"/alt/.kikokon-worktrees/frueher-{self.slug(task)}",
        )
        TaskWorkerBinding.objects.update(hold_note="Lokaler Zweig nicht entfernt.")
        post = self.fake.post

        def only_demo(client, path, payload, timeout):
            if payload["repo_path"] == "/alt/frueher":
                return 200, {"supported": True, "exists": False}
            return post(client, path, payload, timeout)

        with patch.object(self.fake, "post", side_effect=only_demo):
            self.check()
        self.assertIn("cleanup-merged", self.fake.actions())
        self.assertEqual(self.fake.trees, {})
        self.assertIsNotNone(self.binding(task))

    def test_unknown_recorded_path_is_never_confirmed(self):
        task = self.merged(tree=False)
        AgentExecutionRun.objects.create(task=task, status="SUCCESS", worker=self.a, worktree_path="/anderswo/baum")
        self.check()
        self.assertIsNotNone(self.binding(task))
        self.assertIn("UNKNOWN", self.codes())

    def test_task_without_any_repository_needs_no_cleanup(self):
        task = Task.objects.create(title="T", project=Project.objects.create(name="Q"), status="DONE")
        TaskWorkerBinding.objects.create(task=task, worker=self.a)
        self.check()
        self.assertIsNone(self.binding(task))
        self.assertEqual(self.fake.calls, [])

    def test_changed_address_does_not_confirm_a_missing_worktree(self):
        task = self.merged(tree=False)
        admin = write_protection.create_token("t-admin", created_by="po-test", role="ADMIN")["token"]
        response = self.client.patch(
            f"/api/v1/workers/{self.a.pk}", json.dumps({"address": ADDRESS_B}), content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {admin}",
        )
        self.assertEqual(response.status_code, 200, response.content)
        Worker.objects.update(reachable=True)
        self.check()
        self.assertIsNotNone(self.binding(task))
        self.assertIn("Adresse", " ".join(reason.text for reason in worker_bindings.hold_reasons(self.a)))


class DeletedTaskTests(BindingTestCase):
    def test_deleted_task_leaves_an_open_cleanup_order(self):
        task = self.bound()
        slug = self.slug(task)
        self.client.delete(f"/api/v1/tasks/{task.pk}", HTTP_X_KIKOKON_ROLE="ADMIN")
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())
        old = RetiredWorktree.objects.get()
        self.assertEqual((old.task, old.worker, old.address, old.repo_path, old.branch), (
            None, self.a, ADDRESS_A, "/repos/demo", f"ai/{slug}",
        ))
        self.assertEqual(self.codes(), ["CLEANUP"])
        self.check()
        self.assertTrue(RetiredWorktree.objects.exists())
        self.assertIn(slug, self.fake.trees)
        # Der PO verwirft ihn wie einen alten Worktree nach einem Neubeginn.
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True}):
            asked = worker_repair.cleanup(old.pk, "po-test", "")
            self.assertIn(f"ai/{slug}", asked["question"])
            worker_repair.cleanup(old.pk, "po-test", asked["confirmation"])
        self.assertNotIn(slug, self.fake.trees)
        self.assertEqual(self.codes(), [])

    def test_order_ends_when_the_worktree_is_confirmed_missing(self):
        task = self.bound(tree=False)
        Task.objects.filter(pk=task.pk).delete()
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())
        self.fake.error = requests.ConnectionError()
        self.check()
        self.assertTrue(RetiredWorktree.objects.exists())
        self.fake.error = None
        Worker.objects.update(reachable=True)
        RetiredWorktree.objects.update(next_check_at=None)
        self.check()
        self.assertFalse(RetiredWorktree.objects.exists())

    def order(self, branch="ai/tw-1", **fields):
        return RetiredWorktree.objects.create(
            worker=self.a, address=ADDRESS_A, repo_path="/repos/demo", branch=branch, **fields,
        )

    def discard(self, old):
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True}):
            asked = worker_repair.cleanup(old.pk, "po-test", "")
            if not asked.get("confirmation"):
                return asked
            result = worker_repair.cleanup(old.pk, "po-test", asked["confirmation"])
        self.fake.raise_hook_error()
        return result

    def test_reused_number_is_never_discarded(self):
        """Der nächste Task bekommt die Nummer des gelöschten und damit denselben Ordner."""
        first = self.bound()
        self.client.delete(f"/api/v1/tasks/{first.pk}", HTTP_X_KIKOKON_ROLE="ADMIN")
        old = RetiredWorktree.objects.get()
        second = self.bound()
        self.assertEqual(old.branch, f"ai/{self.slug(second)}")
        result = self.discard(old)
        self.assertIn(second.task_key, result["message"])
        self.assertIn(self.slug(second), self.fake.trees)
        self.assertNotIn("discard", self.fake.actions())
        self.assertFalse(RetiredWorktree.objects.exists())

    def test_dummy_rounds_of_a_reused_number_are_recognised(self):
        task = self.bound()
        for branch in (f"ai/tw-{task.task_number}", f"ai/tw-{task.task_number}-dummy-2"):
            with self.subTest(branch=branch):
                self.discard(self.order(branch))
                self.assertNotIn("discard", self.fake.actions())
                self.assertFalse(RetiredWorktree.objects.exists())

    def test_tick_drops_orders_of_a_reused_number(self):
        task = self.bound()
        self.order(f"ai/tw-{task.task_number}")
        other = self.order("ai/tw-99")
        self.fake.add("tw-99")
        self.check()
        self.assertEqual(list(RetiredWorktree.objects.all()), [other])
        self.assertIn(self.slug(task), self.fake.trees)

    def test_number_reused_after_the_question_is_not_discarded(self):
        old = self.order()
        created = []

        def status(*args, **kwargs):
            if asked:  # Erst nach der Bestätigung, unmittelbar vor dem Verwerfen.
                created.append(self.bound())
            return {"is_awake": True}

        asked = {}
        with patch.object(WorkerService, "get_status", side_effect=status):
            asked = worker_repair.cleanup(old.pk, "po-test", "")
            result = worker_repair.cleanup(old.pk, "po-test", asked["confirmation"])
        [task] = created
        self.assertEqual(self.slug(task), "tw-1")
        self.assertIn(task.task_key, result["message"])
        self.assertNotIn("discard", self.fake.actions())
        self.assertIn("tw-1", self.fake.trees)

    def test_task_created_while_discarding_waits(self):
        old = self.order()
        runs = []
        depth = len(connection.savepoint_ids)

        def create():
            self.assertEqual(len(connection.savepoint_ids), depth, "Anfrage unter der Sperre")
            task = Task.objects.create(title="Neu", project=self.project, status="IN_PROGRESS")
            self.assertEqual(self.slug(task), "tw-1")
            runs.append(self.enqueue(task, read_only_refinement=True))
            self.assertEqual(self.entry(runs[0]).state, WAITING)
            self.assertFalse(TaskWorktreeService().prepare_worktree(task)["success"])
            with self.assertRaises(HttpError) as refused:
                worker_queue.claim_direct_run(WorkerService(self.a), timeout_sec=60, task=task)
            self.assertEqual(refused.exception.status_code, 409)

        self.fake.during["discard"] = create
        self.assertTrue(self.discard(old)["success"])
        self.assertNotIn("prepare", self.fake.actions())
        self.assertFalse(RetiredWorktree.objects.exists())
        self.assertEqual(self.entry(runs[0]).state, ASSIGNED)

    def test_unclear_answer_keeps_order_and_blocks_the_folder_for_a_while(self):
        old = self.order()
        self.fake.error = requests.Timeout()
        with self.assertRaises(HttpError):
            self.discard(old)
        old.refresh_from_db()
        self.assertGreater(old.cleanup_until, timezone.now())
        task = Task.objects.create(title="Neu", project=self.project, status="IN_PROGRESS")
        self.assertTrue(worker_bindings.is_cleaning(task.pk))
        self.fake.error = None
        RetiredWorktree.objects.update(cleanup_until=None)
        task.delete()
        self.fake.override = {"discard": {"success": False, "message": "Zweig nicht entfernt"}}
        with self.assertRaisesRegex(HttpError, "Zweig nicht entfernt"):
            self.discard(old)
        old.refresh_from_db()
        self.assertIsNone(old.cleanup_until)

    def test_order_with_a_changed_branch_or_binding_is_refused(self):
        task = self.bound(worker=self.worker("B", ADDRESS_B))
        with self.assertRaisesRegex(HttpError, "geändert"):
            self.discard(self.order("ai/tw-99", task=task))
        TaskWorkerBinding.objects.update(worker=self.a)
        with self.assertRaisesRegex(HttpError, "wieder an den Task gebunden"):
            self.discard(self.order(f"ai/{self.slug(task)}", task=task))
        self.assertNotIn("discard", self.fake.actions())

    def test_admin_can_drop_an_order_without_the_worker(self):
        old = self.order()
        Worker.objects.update(reachable=False)
        self.fake.error = requests.ConnectionError()
        path = f"/api/v1/ai/worker/worktree/cleanup/{old.pk}/forget"

        def send(role, confirmation=""):
            token = write_protection.create_token(f"t-{role}", created_by="po-test", role=role)["token"]
            return self.client.post(path, json.dumps({"confirmation": confirmation}),
                                    content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {token}")

        self.assertEqual(send("PRODUCT_OWNER").status_code, 403)
        asked = send("ADMIN").json()
        self.assertIn("bleibt auf dem Rechner", asked["question"])
        # Die Bestätigung zum Verwerfen gilt hier nicht und umgekehrt.
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True}):
            discard = worker_repair.cleanup(old.pk, "t-ADMIN", "")["confirmation"]
        self.assertEqual(send("ADMIN", discard).status_code, 409)
        self.assertTrue(RetiredWorktree.objects.exists())
        self.assertEqual(send("ADMIN", asked["confirmation"]).status_code, 200)
        self.assertFalse(RetiredWorktree.objects.exists())
        self.assertEqual(self.fake.calls, [])
        self.a.delete()

    def test_overview_lists_an_order_without_a_task(self):
        from . import automation_overview

        self.bound().delete()
        self.assertTrue(automation_overview.retired_worktrees()[0]["task_label"].startswith("ai/"))


class CheckTests(BindingTestCase):
    def test_states(self):
        cases = (
            ({}, NO), ({"files": ["a.py"]}, YES), ({"pushed": False}, YES), ({"pushed": False, "changed": []}, NO),
        )
        for state, expected in cases:
            with self.subTest(state=state):
                task = self.bound()
                self.fake.add(self.slug(task), **state)
                self.check()
                binding = self.binding(task)
                self.assertEqual(binding.unpublished, expected)
                self.assertIsNotNone(binding.checked_at)
                self.assertEqual(worker_bindings.unpublished_state(binding), expected)

    def test_incomplete_answers_stay_unknown(self):
        for change in ({"changed_files_available": False}, {"uncommitted_files": None}, {"supported": None}):
            with self.subTest(change=change):
                task = self.bound()
                self.fake.override = {"status": {
                    "supported": True, "exists": True, "pushed": True, "uncommitted_files": [], "changed_files": [],
                    "changed_files_available": True, **change,
                }}
                self.check()
                self.assertEqual(worker_bindings.unpublished_state(self.binding(task)), UNKNOWN)

    def test_expired_check_counts_as_unknown(self):
        task = self.bound()
        self.check()
        self.assertEqual(self.codes(), ["BINDING"])
        hours = SystemSettings.get_solo().worker_change_check_hours
        TaskWorkerBinding.objects.update(checked_at=timezone.now() - timedelta(hours=hours, minutes=1))
        self.assertEqual(worker_bindings.unpublished_state(self.binding(task)), UNKNOWN)
        self.assertEqual(self.codes(), ["BINDING", "UNKNOWN"])

    def test_validity_is_configurable(self):
        task = self.bound()
        self.check()
        SystemSettings.objects.update(worker_change_check_hours=2)
        TaskWorkerBinding.objects.update(checked_at=timezone.now() - timedelta(hours=3))
        self.assertEqual(worker_bindings.unpublished_state(self.binding(task)), UNKNOWN)

    def test_new_run_and_worktree_writes_invalidate_the_check(self):
        task = self.bound()

        def run():
            self.enqueue(task, read_only_refinement=True)
            self.execute()

        actions = {
            "Lauf": run,
            "Freigabe": lambda: TaskWorktreeService().publish_branch(task),
            "Direkter Aufruf": lambda: worker_queue.claim_direct_run(
                WorkerService(self.a), timeout_sec=60, task=task,
            ).release(),
        }
        for name, action in actions.items():
            with self.subTest(name):
                self.due()
                self.check()
                self.assertEqual(self.binding(task).unpublished, NO)
                action()
                self.assertEqual(self.binding(task).unpublished, UNKNOWN)
        reads = self.binding(task)
        TaskWorktreeService().get_worktree_status(task)
        self.assertEqual(self.binding(task).attempted_at, reads.attempted_at)

    def test_answer_from_before_a_run_is_discarded(self):
        task = self.bound()

        ran = []

        def start():
            run = self.enqueue(task, read_only_refinement=True)
            self.execute()
            run.refresh_from_db()
            self.assertEqual(run.status, "SUCCESS", run.summary)
            ran.append(run)

        self.fake.during["status"] = start
        self.check()
        self.assertEqual(len(ran), 1)
        self.assertEqual(worker_bindings.unpublished_state(self.binding(task)), UNKNOWN)

    def checked(self):
        TaskWorkerBinding.objects.update(unpublished=NO, checked_at=timezone.now(), attempted_at=timezone.now())

    def test_write_access_invalidates_before_and_after(self):
        task = self.bound()
        during = []

        def write():
            during.append(self.binding(task).unpublished)
            self.checked()  # Eine Prüfung während der Änderung liest nur einen Zwischenstand.

        self.checked()
        self.fake.during["prepare"] = write
        TaskWorktreeService().prepare_worktree(task)
        self.fake.raise_hook_error()
        self.assertEqual(during, [UNKNOWN])
        self.assertEqual((self.binding(task).unpublished, self.binding(task).attempted_at), (UNKNOWN, None))

    def test_write_access_takes_the_lock_before_looking(self):
        """SQLite wiederholt den Vorgang ohnehin, auf PostgreSQL zählt die Reihenfolge."""
        order = []
        with patch.object(worker_queue, "lock_queue", side_effect=lambda: order.append("Sperre")), \
                patch.object(worker_bindings, "is_cleaning", side_effect=lambda _: order.append("Blick")):
            worker_bindings.begin_write(self.bound().pk)
        self.assertEqual(order, ["Sperre", "Blick"])

    def test_starting_an_assigned_run_invalidates(self):
        task = self.bound()
        run = self.enqueue(task, read_only_refinement=True)
        self.checked()
        self.assertTrue(worker_queue.start_assigned(run))
        self.assertEqual((self.binding(task).unpublished, self.binding(task).attempted_at), (UNKNOWN, None))

    def test_failed_check_keeps_the_last_valid_state_and_is_repeated_soon(self):
        task = self.bound()
        self.check()
        before = self.binding(task).checked_at
        self.due()
        self.fake.error = requests.ConnectionError()
        self.check()
        binding = self.binding(task)
        self.assertEqual((binding.unpublished, binding.checked_at), (NO, before))
        self.assertLess(binding.next_check_at, timezone.now() + timedelta(minutes=10))


class TickTests(BindingTestCase):
    def test_never_contacts_or_wakes_a_worker_not_known_to_be_awake(self):
        self.merged()
        for fields in ({"reachable": False}, {"reachable": None}, {"operating_state": OFF}):
            with self.subTest(fields=fields):
                Worker.objects.update(**{"reachable": True, "operating_state": ACTIVE, **fields})
                self.check()
                self.assertEqual(self.fake.calls, [])
        self.get.assert_not_called()
        self.magic.assert_not_called()

    def test_failing_worker_is_left_alone_after_the_first_error(self):
        for _ in range(3):
            self.merged()
        self.fake.error = requests.ConnectionError()
        self.check()
        self.assertEqual(len(self.fake.calls), 1)
        self.magic.assert_not_called()

    def test_checked_binding_is_not_polled_every_minute(self):
        self.bound()
        self.check()
        count = len(self.fake.calls)
        self.check()
        self.assertEqual(len(self.fake.calls), count)

    def test_finishing_a_task_is_noticed_in_the_next_tick(self):
        task = self.bound()
        self.check()
        task.status, task.forgejo_pr_merged, task.forgejo_pr_number = "DONE", True, 7
        task.save()
        self.check()
        self.assertIsNone(self.binding(task))

    def test_batch_is_limited(self):
        with patch.object(worker_bindings, "CHECKS_PER_TICK", 2):
            for _ in range(3):
                self.bound(tree=False)
            self.check()
        self.assertEqual(TaskWorkerBinding.objects.filter(checked_at__isnull=True).count(), 1)

    def test_queue_tick_starts_the_check_in_the_background(self):
        self.bound()
        worker_queue.tick()
        self.background.assert_called_once()
        self.assertEqual(self.fake.calls, [])

    def test_old_worktrees_without_binding_are_adopted_and_count_until_then(self):
        task = self.merged()
        TaskWorkerBinding.objects.all().delete()
        self.assertEqual(worker_for_worktree(task), self.a)
        self.assertEqual(self.codes(), ["UNKNOWN", "CLEANUP"])
        self.assertFalse(TaskWorkerBinding.objects.exists())
        self.check()
        self.assertIsNone(self.binding(task))
        self.assertIsNone(worker_for_worktree(task))
        self.assertEqual(self.codes(), [])

    def test_running_calls_postpone_the_check(self):
        self.bound()
        WorkerDirectRun.objects.create(worker=self.a, expires_at=timezone.now() + timedelta(minutes=5))
        self.check()
        self.assertEqual(self.fake.calls, [])


class HoldingTests(BindingTestCase):
    def test_idle_worker_does_not_hold(self):
        self.assertEqual(worker_bindings.hold_reasons(self.a), [])

    def test_running_and_bound_waiting_runs(self):
        run = self.enqueue()
        self.assertEqual(self.codes(), ["RUNNING"])
        AgentExecutionRun.objects.filter(pk=run.pk).update(status="SUCCESS")
        task = self.bound()
        self.check()
        Worker.objects.update(busy_until_next_status=True)
        self.enqueue(task, read_only_refinement=True)
        self.assertEqual(self.codes(), ["WAITING", "BINDING"])

    def test_calls_without_queue_and_repo_setup(self):
        direct = WorkerDirectRun.objects.create(worker=self.a, expires_at=timezone.now() + timedelta(minutes=5))
        self.assertEqual(self.codes(), ["DIRECT_RUN"])
        WorkerDirectRun.objects.filter(pk=direct.pk).update(expires_at=timezone.now())
        self.assertEqual(self.codes(), [])
        WorkerRepoSetup.objects.create(
            worker=self.a, project=self.project, started_at=timezone.now(), status="RUNNING",
        )
        self.assertEqual(self.codes(), ["REPO_SETUP"])

    def test_open_binding(self):
        self.bound()
        self.check()
        self.assertEqual(self.codes(), ["BINDING"])

    def test_unpublished_changes(self):
        task = self.bound()
        self.fake.trees[self.slug(task)]["files"] = ["a.py"]
        self.check()
        self.assertEqual(self.codes(), ["BINDING", "UNPUBLISHED"])
        text = worker_bindings.hold_reasons(self.a)[1].text
        self.assertIn(task.task_key, text)

    def test_unknown_state(self):
        self.bound()
        self.assertEqual(self.codes(), ["BINDING", "UNKNOWN"])

    def test_open_cleanup_orders(self):
        retired = RetiredWorktree.objects.create(
            worker=self.a, address=ADDRESS_A, repo_path="/repos/demo", branch="ai/tw-9",
        )
        self.assertEqual(self.codes(), ["CLEANUP"])
        retired.delete()
        slot = PreviewSlot.objects.create(repo="team/demo", repo_path="/repos/demo", pr_number=1, cleanup_requested=True)
        self.assertEqual(self.codes(), [])
        PreviewWorker.objects.create(slug=slot.slug, worker=self.a, repo_path="/repos/demo")
        self.assertEqual(self.codes(), ["CLEANUP"])

    def test_other_workers_are_not_affected(self):
        other = self.worker("B", ADDRESS_B)
        self.bound()
        self.enqueue(self.bound(), read_only_refinement=True)
        self.assertEqual(self.codes(other), [])

    def test_switching_off_uses_the_same_reasons_but_only_active_work_prevents_it(self):
        task = self.bound()
        Worker.objects.update(busy_until_next_status=True)
        run = self.enqueue(task, read_only_refinement=True)
        reasons = worker_bindings.hold_reasons(self.a)
        blocking = [reason.text for reason in reasons if reason.blocks_off]
        with self.assertRaises(worker_queue.WorkerStillInUse) as refused:
            self.set_state(self.a, OFF)
        self.assertTrue(str(refused.exception).startswith(blocking[0]))
        AgentExecutionRun.objects.filter(pk=run.pk).update(status="FAILED")
        self.set_state(self.a, OFF)
        self.assertEqual(self.codes(), ["BINDING", "UNKNOWN"])
        self.assertFalse(any(reason.blocks_off for reason in worker_bindings.hold_reasons(self.a)))

    def test_worker_settings_show_the_reasons(self):
        self.bound()
        admin = write_protection.create_token("t-admin", created_by="po-test", role="ADMIN")["token"]
        shown = self.client.get("/api/v1/workers", HTTP_AUTHORIZATION=f"Bearer {admin}").json()[0]["hold_reasons"]
        self.assertEqual([reason["code"] for reason in shown], ["BINDING", "UNKNOWN"])
        self.assertTrue(all(reason["text"] and reason["blocks_off"] is False for reason in shown))


class FollowUpRunTests(BindingTestCase):
    def test_follow_up_stays_on_the_bound_worker_until_release(self):
        other = self.worker("B", ADDRESS_B)
        task = self.bound(worker=other)
        self.check()
        first = self.enqueue(task, read_only_refinement=True)
        self.assertEqual((self.entry(first).state, self.entry(first).worker_id), (ASSIGNED, other.pk))
        AgentExecutionRun.objects.filter(pk=first.pk).update(status="SUCCESS")
        # Nach dem Merge wieder geöffnet: Die Bindung besteht noch.
        Task.objects.filter(pk=task.pk).update(forgejo_pr_merged=True, forgejo_pr_number=7)
        self.due()
        self.check()
        second = self.enqueue(task, read_only_refinement=True)
        self.assertEqual(self.entry(second).worker_id, other.pk)

    def test_reopened_task_is_assigned_again_after_release(self):
        other = self.worker("B", ADDRESS_B, repo_root="/repos")
        self.get.side_effect = lambda *args, **kwargs: status_reply()
        task = self.merged(worker=other)
        with override_settings(FORGEJO_BASE_URL="https://example.org"):
            self.check()
        self.assertIsNone(self.binding(task))
        Task.objects.filter(pk=task.pk).update(status="IN_PROGRESS")
        task.refresh_from_db()
        run = self.enqueue(task, read_only_refinement=True)
        self.assertEqual(self.entry(run).worker_id, self.a.pk)
        self.assertFalse(AgentExecutionRun.objects.filter(task=task).exclude(worktree_path=None).exists())

    def test_run_waits_during_cleanup_and_then_keeps_the_worker(self):
        task = self.merged()
        runs = []

        def follow_up():
            runs.append(self.enqueue(task, read_only_refinement=True))
            self.assertEqual(self.entry(runs[0]).state, WAITING)
            with self.assertRaises(HttpError) as refused:
                worker_queue.claim_direct_run(WorkerService(self.a), timeout_sec=60, task=task)
            self.assertEqual(refused.exception.status_code, 409)
            blocked = TaskWorktreeService().prepare_worktree(task)
            self.assertFalse(blocked["success"])

        self.fake.during["cleanup-merged"] = follow_up
        self.check()
        self.assertEqual(len(runs), 1)
        self.assertNotIn("prepare", self.fake.actions())
        # Der Auftrag wartet schon auf diesen Worker, also bleibt die Bindung.
        self.assertEqual(worker_for_worktree(task), self.a)
        entry = self.entry(runs[0])
        self.assertEqual((entry.state, entry.worker_id), (ASSIGNED, self.a.pk))

    def test_merge_during_a_direct_call_does_not_release(self):
        task = self.merged()
        call = worker_queue.claim_direct_run(WorkerService(self.a), timeout_sec=60, task=task)
        worker_bindings.clean_up(task, TaskWorktreeService())
        self.assertEqual(worker_for_worktree(task), self.a)
        self.assertEqual(self.binding(task).unpublished, UNKNOWN)
        call.release()
        self.check()
        self.assertIsNone(self.binding(task))

    def test_waiting_or_running_run_prevents_cleanup(self):
        task = self.merged()
        self.enqueue(task, read_only_refinement=True)
        self.check()
        self.assertEqual(self.fake.calls, [])
        self.assertIn(self.slug(task), self.fake.trees)

    def test_reopening_during_cleanup_keeps_the_binding(self):
        task = self.merged()
        self.fake.during["cleanup-merged"] = lambda: Task.objects.filter(pk=task.pk).update(status="IN_PROGRESS")
        self.check()
        self.assertEqual(worker_for_worktree(task), self.a)

    def test_abandoned_cleanup_does_not_block_runs_forever(self):
        task = self.bound()
        TaskWorkerBinding.objects.update(cleanup_until=timezone.now() + timedelta(minutes=1))
        run = self.enqueue(task, read_only_refinement=True)
        self.assertEqual(self.entry(run).state, WAITING)
        TaskWorkerBinding.objects.update(cleanup_until=timezone.now() - timedelta(seconds=1))
        worker_queue.dispatch()
        self.assertEqual(self.entry(run).state, ASSIGNED)

    def test_no_network_while_the_lock_is_held(self):
        self.merged()
        inside = []
        lock = worker_queue.lock_queue
        depth = len(connection.savepoint_ids)

        def outside_transaction():
            inside.append(len(connection.savepoint_ids) > depth)

        self.fake.during = {"status": outside_transaction, "cleanup-merged": outside_transaction}
        with patch.object(worker_queue, "lock_queue", side_effect=lock) as locked:
            self.check()
        self.assertGreaterEqual(locked.call_count, 2)
        self.assertEqual(inside, [False, False])


class ConcurrentCleanupTests(BindingSetup, ConcurrentStateTests):
    """Aufräumen und neuer Lauf in zwei Threads mit eigenen Verbindungen."""

    # Die geerbten Fälle laufen schon in ihrem eigenen Modul.
    test_assignment_first_then_switching_off_sees_the_run = None
    test_switching_first_then_assignment_starts_nothing = None
    test_direct_call_and_switching_off = None

    def test_cleanup_first_then_run_waits(self):
        task = self.merged()

        def enqueue():
            while True:
                try:
                    return self.enqueue(task, read_only_refinement=True)
                except HttpError as exc:  # SQLite meldet die belegte Sperre hier sofort.
                    self.assertEqual(exc.status_code, 503)

        claim, run = self.race(
            worker_bindings, "_has_open_runs", lambda: worker_bindings._claim(self.binding(task).pk), enqueue,
        )
        self.assertIsNotNone(claim)
        self.assertIsInstance(run, AgentExecutionRun)
        self.assertEqual(WorkerQueueEntry.objects.get().state, WAITING)

    def test_cleanup_first_then_write_access_is_refused(self):
        task = self.merged()
        pk = self.binding(task).pk

        def write():
            while True:
                try:
                    return worker_bindings.begin_write(task.pk)
                except HttpError as exc:  # SQLite meldet die belegte Sperre hier sofort.
                    self.assertEqual(exc.status_code, 503)

        claim, allowed = self.race(
            worker_bindings, "_has_open_runs", lambda: worker_bindings._claim(pk), write,
        )
        self.assertIsNotNone(claim)
        self.assertIs(allowed, False)

    def test_discarding_an_old_order_first_then_new_task_waits(self):
        old = RetiredWorktree.objects.create(
            worker=self.a, address=ADDRESS_A, repo_path="/repos/demo", branch="ai/tw-1",
        )

        def create_and_prepare():
            while True:
                try:
                    task = Task.objects.create(title="Neu", project=self.project, status="IN_PROGRESS")
                    break
                except OperationalError:
                    continue
            return worker_bindings.begin_write(task.pk)

        claimed, allowed = self.race(
            # Nach der Prüfung auf eine wiederverwendete Nummer: Erst hier wäre der neue Task gefährdet.
            worker_bindings, "worker_for_worktree", lambda: worker_bindings.claim_order(old.pk), create_and_prepare,
        )
        self.assertEqual(claimed, "")
        self.assertIs(allowed, False)

    def test_run_first_then_cleanup_is_refused(self):
        from . import worker_selection

        task = self.merged()
        pk = self.binding(task).pk
        run, claim = self.race(
            worker_selection, "select_worker", lambda: self.enqueue(task, read_only_refinement=True),
            lambda: worker_bindings._claim(pk),
        )
        self.assertIsInstance(run, AgentExecutionRun)
        self.assertIsNone(claim)
        self.assertEqual(WorkerQueueEntry.objects.get().state, ASSIGNED)


class MigrationTests(TransactionTestCase):
    def test_existing_bindings_are_unknown_and_old_version_can_still_insert(self):
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(
            MigrationExecutor(connection).loader.graph.leaf_nodes(),
        ))
        project = Project.objects.create(name="P")
        tasks = [Task.objects.create(title="T", project=project) for _ in range(2)]

        def migrate(name):
            executor = MigrationExecutor(connection)
            executor.migrate([("ai_assistant", name)])
            return executor.loader.project_state([("ai_assistant", name)]).apps

        old = migrate("0041_worker_operating_state")
        worker = old.get_model("ai_assistant", "Worker").objects.create(name="A", address=ADDRESS_A)
        bindings = old.get_model("ai_assistant", "TaskWorkerBinding").objects
        bindings.create(task_id=tasks[0].pk, worker=worker)
        current = migrate("0042_worker_binding_state").get_model("ai_assistant", "TaskWorkerBinding")
        bindings.create(task_id=tasks[1].pk, worker=worker)
        self.assertEqual(
            list(current.objects.values_list("unpublished", "checked_at", "hold_note")), [(UNKNOWN, None, "")] * 2,
        )
