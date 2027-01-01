from datetime import timedelta
from secrets import token_hex
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.projects.models import Application, Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task
from config.test_client import ApiReader

from . import worker_repair, worker_selection
from .models import (
    AgentExecutionRun, AutomationRun, ConceptAutomationRun, ReleaseAutomationRun, TaskWorkerBinding,
    Worker, WorkerQueueEntry,
)

URL = "/api/v1/automation/overview"


@override_settings(WORKER_ALLOWED_URLS=["https://example.org", "https://other.example.org"])
class WorkerOverviewTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.enterContext(patch("apps.ai_assistant.automation.resume_orphaned_automation_runs"))
        self.now = timezone.now()
        self.a = Worker.objects.create(
            name="A", position=2, address="https://example.org", reachable=True,
            status_checked_at=self.now, max_parallel=2,
        )
        self.b = Worker.objects.create(
            name="B", position=1, address="https://other.example.org", reachable=True,
            status_checked_at=self.now,
        )
        self.project = Project.objects.create(name="Projekt")
        self.app = Application.objects.create(name="Anwendung")
        self.release = ProjectRelease.objects.create(application=self.app, version="1")
        self.task = Task.objects.create(
            title="Mit Zuordnung", project=self.project, application=self.app, release=self.release,
        )
        self.other = Task.objects.create(title="Ohne Zuordnung")

    def get(self, **filters):
        response = self.client.get(URL, filters, role="DEVELOPER")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def run_job(self, task, worker=None, *, waiting=False, capability=""):
        run = AgentExecutionRun.objects.create(
            task=task, status="PENDING", phase="WARTET" if waiting else "LAEUFT",
            started_at=None if waiting else self.now, worker=None if waiting else worker,
        )
        entry = WorkerQueueEntry.objects.create(
            run=run, project=task.project if task else None, worker=worker,
            worker_bound=waiting and bool(worker), required_capability=capability,
            state="WAITING" if waiting else "ASSIGNED",
        )
        return entry

    def test_workers_and_queue_for_developer(self):
        first = self.run_job(self.task, self.a)
        second = self.run_job(self.other, self.b)
        auto = AutomationRun.objects.create(task=self.task, execution_run=first.run)
        bound = self.run_job(self.other, self.b, waiting=True)
        shared = self.run_job(self.task, waiting=True)
        WorkerQueueEntry.objects.filter(pk=shared.pk).update(arrived_at=self.now - timedelta(minutes=9))
        data = self.get()
        self.assertFalse(data["can_act"])
        self.assertEqual(self.client.post(
            f"{URL}/queue/{bound.run_id}/cancel", content_type="application/json", HTTP_X_KIKOKON_ROLE="DEVELOPER",
        ).status_code, 403)
        b, a = data["workers"]
        self.assertEqual([b["name"], a["name"]], ["B", "A"])
        self.assertEqual((a["occupied"], a["max_parallel"], a["reachable"]), (1, 2, True))
        self.assertTrue(a["status_checked_at"])
        self.assertEqual(a["running"][0]["id"], str(first.run_id))
        self.assertEqual(b["running"][0]["id"], str(second.run_id))
        self.assertEqual(b["waiting"][0]["id"], str(bound.run_id))
        self.assertEqual(a["waiting"], [])
        self.assertEqual(data["items"][0]["id"], str(auto.pk))
        self.assertEqual(data["items"][0]["worker_name"], "A")
        waiting = data["queue"]["waiting"]
        self.assertEqual([row["id"] for row in waiting], [str(shared.run_id), str(bound.run_id)])
        self.assertEqual(waiting[0]["wait_minutes"], 9)
        self.assertEqual(waiting[1]["worker_name"], "B")

    def test_reasons_follow_selection(self):
        self.a.projects.add(self.project)
        for worker in (self.a, self.a, self.b):
            self.run_job(Task.objects.create(title="Laufender Task"), worker)
        for task, worker, capability, reason in [
            (self.task, None, "", "Alle passenden Worker sind belegt."),
            (self.task, self.a, "", "Der gebundene Worker ist belegt."),
            (self.other, None, "verify", "Kein Worker hat die nötige Fähigkeit."),
            (self.other, self.b, "", "Der gebundene Worker ist nicht erreichbar."),
            (self.task, None, "", "Kein zugeordneter Worker ist erreichbar."),
        ]:
            with self.subTest(reason=reason):
                if "nicht erreichbar" in reason or "ist erreichbar" in reason:
                    Worker.objects.filter(pk=(worker or self.a).pk).update(reachable=False)
                entry = self.run_job(task, worker, waiting=True, capability=capability)
                workers = list(Worker.objects.prefetch_related("projects"))
                self.assertIsNone(worker_selection.select_worker(entry, workers, worker_selection.free_slots(workers)))
                self.assertEqual(self.get()["queue"]["waiting"][-1]["wait_reason"], reason)

    def test_halt_reason_in_overview_and_dashboard(self):
        from .dashboard_overview import automation_card

        reason = "Die CI-Prüfung von PR #7 ist rot."
        AutomationRun.objects.create(task=self.task, state="HALTED", halt_reason=reason)
        self.assertEqual(self.get()["items"][0]["halt_reason"], reason)
        self.assertEqual(automation_card()["items"][0]["halt_reason"], reason)

    def test_waiting_summary_is_visible_only_on_the_run(self):
        entry = self.run_job(self.task, self.a, waiting=True)
        summary = "Kontingent erschöpft, geht um 20:17 weiter."
        AgentExecutionRun.objects.filter(pk=entry.run_id).update(summary=summary)
        data = self.get()
        self.assertEqual(data["queue"]["waiting"][0]["summary"], summary)
        self.assertEqual(data["workers"][1]["messages"], [])

    def test_halt_reason_masks_private_values_and_keeps_context(self):
        token = token_hex(16)
        reason = f"Prüfung in /projekt/bericht, Aufruf von {self.a.address}/ci mit Token {token} fehlgeschlagen."
        AutomationRun.objects.create(task=self.task, state="HALTED", halt_reason=reason)
        self.assertEqual(
            self.get()["items"][0]["halt_reason"],
            "Prüfung in ***, Aufruf von *** mit Token *** fehlgeschlagen.",
        )

    def test_safe_messages_and_repair_events(self):
        private = token_hex(16)
        self.a.repo_root = "/" + private
        self.a.wol_mac = "02:00:00:00:00:01"
        self.a.token_enc = token_hex(24)
        self.a.save(update_fields=["repo_root", "wol_mac", "token_enc"])
        entry = self.run_job(self.task, self.a, waiting=True)
        message = "Repo Beispiel fehlt auf Worker A"
        AgentExecutionRun.objects.filter(pk=entry.run_id).update(
            worker=self.a, summary=f"{message}. {self.a.repo_root}", worktree_path=self.a.repo_root,
            resume_context={"prompt": private},
        )
        AutomationRun.objects.create(
            task=self.task, execution_run=entry.run, instruction=private, halt_reason=f"Token {private}",
        )
        worker_repair.record(entry.run_id, "Wieder eingereiht", private)
        data = self.get()
        self.assertIn(message, data["workers"][1]["messages"])
        self.assertEqual(data["workers"][1]["events"][0]["title"], "Wieder eingereiht")
        for value in (private, self.a.token_enc, self.a.address, self.a.wol_mac, "prompt", "worktree_path"):
            self.assertNotIn(value, str(data))

    def test_failed_repo_and_repair_are_visible_after_leaving_queue(self):
        run = AgentExecutionRun.objects.create(
            worker=self.a, status="FAILED", summary="Repo Beispiel fehlt auf Worker A",
        )
        worker_repair.record(run.pk, "Worker-Job geprüft", token_hex(16))
        card = self.get()["workers"][1]
        self.assertEqual(card["messages"], [run.summary])
        self.assertEqual(card["events"][0]["title"], "Worker-Job geprüft")

    def test_release_and_concept_use_their_own_scope(self):
        release = ReleaseAutomationRun.objects.create(release=self.release)
        thread = ProjectThread.objects.create(project=self.project, title="Konzept", thread_kind="CONCEPT")
        concept = ConceptAutomationRun.objects.create(thread=thread)
        data = self.get(project_id="__NONE__", application_id=self.app.pk, release_id=self.release.pk)
        self.assertEqual([item["id"] for item in data["items"]], [str(release.id)])
        data = self.get(project_id=self.project.pk, application_id="__NONE__", release_id="__NONE__")
        self.assertEqual([item["id"] for item in data["items"]], [str(concept.id)])
        self.assertEqual(data["hidden"], 1)

    def test_project_filter_does_not_change_dashboard_position(self):
        from .dashboard_overview import queue_card

        self.run_job(self.other, self.b, waiting=True)
        self.run_job(self.task, self.a, waiting=True)
        item = queue_card(self.project.pk)["items"][0]
        self.assertEqual((item["position"], item["worker_name"]), (2, "A"))
        self.assertEqual(item["wait_reason"], self.get()["queue"]["waiting"][1]["wait_reason"])

    def test_worker_status_and_busy_flag(self):
        Worker.objects.filter(pk=self.a.pk).update(reachable=None, status_checked_at=None)
        Worker.objects.filter(pk=self.b.pk).update(busy_until_next_status=True)
        self.run_job(self.other, self.b, waiting=True)
        data = self.get()
        b, a = data["workers"]
        self.assertIsNone(a["reachable"])
        self.assertEqual(b["occupied"], 1)
        self.assertEqual(b["waiting"][0]["wait_reason"], "Der gebundene Worker ist belegt.")

    def test_assigned_job_and_waiting_task_use_the_same_capacity(self):
        active = self.run_job(self.task, self.b)
        AgentExecutionRun.objects.filter(pk=active.run_id).update(started_at=None, phase="WARTET")
        self.run_job(self.other, self.b, waiting=True)
        data = self.get()
        b = data["workers"][0]
        self.assertEqual(b["occupied"], 1)
        self.assertEqual(b["running"][0]["id"], str(active.run_id))
        self.assertEqual(len(data["queue"]["waiting"]), 1)
        self.assertEqual(b["waiting"][0]["wait_reason"], "Der gebundene Worker ist belegt.")
        response = self.client.post(
            f"{URL}/queue/{active.run_id}/cancel", content_type="application/json", HTTP_X_KIKOKON_ROLE="ADMIN",
        )
        self.assertEqual(response.status_code, 409)

    def test_new_binding_is_visible_before_next_dispatch(self):
        queued = self.run_job(self.task, waiting=True)
        TaskWorkerBinding.objects.create(task=self.task, worker=self.b)
        self.run_job(self.other, self.b)
        data = self.get()
        self.assertEqual(data["workers"][0]["waiting"][0]["worker_name"], "B")
        self.assertEqual(data["queue"]["waiting"][0]["wait_reason"], "Der gebundene Worker ist belegt.")
        queued.refresh_from_db()
        self.assertFalse(queued.worker_bound)

    def test_waits_for_predecessor_before_binding(self):
        self.run_job(self.task, self.a)
        self.run_job(self.task, waiting=True)
        self.assertEqual(self.get()["queue"]["waiting"][0]["wait_reason"], "Ein anderer Lauf für diesen Task läuft bereits.")

    def test_filters_preserve_global_positions_and_capacity(self):
        for task, worker in [(self.other, self.b), (self.task, self.a)]:
            active = self.run_job(task, worker)
            auto = AutomationRun.objects.create(task=task, execution_run=active.run)
            if task == self.task:
                target_id = str(auto.pk)
            self.run_job(task, worker, waiting=True)
        self.run_job(None, waiting=True)
        thread = ProjectThread.objects.create(project=self.project, title="Konzept", thread_kind="CONCEPT")
        ConceptAutomationRun.objects.create(thread=thread)
        # Feste Uhr: Sonst unterscheidet sich die Laufzeit, wenn zwischen zwei Abfragen eine Sekunde umspringt.
        self.enterContext(patch("django.utils.timezone.now", return_value=timezone.now()))
        full = self.get()
        for filters in [
            {"project_id": self.project.pk}, {"application_id": self.app.pk}, {"release_id": self.release.pk},
            {"project_id": self.project.pk, "application_id": self.app.pk, "release_id": self.release.pk},
        ]:
            with self.subTest(filters=filters):
                data = self.get(**filters)
                b, a = data["workers"]
                self.assertEqual(b["running"], [])
                self.assertEqual(b["hidden"], 2)
                self.assertEqual(a["running"], full["workers"][1]["running"])
                self.assertEqual(b["occupied"], full["workers"][0]["occupied"])
                self.assertEqual(data["queue"]["waiting"], [full["queue"]["waiting"][1]])
                self.assertEqual(data["queue"]["hidden"], 2)
                self.assertIn(target_id, [item["id"] for item in data["items"]])
        for key in ("application_id", "release_id"):
            data = self.get(**{key: "__NONE__"})
            self.assertEqual(len(data["queue"]["waiting"]), 2)
            self.assertEqual(len(data["workers"][0]["running"]), 1)
            self.assertEqual({row["kind"] for row in data["items"]}, {"CONCEPT", "TASK"})
