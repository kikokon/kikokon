"""TW-813: Health nennt neben dem ersten Worker die Zahl aller eingerichteten, erreichbaren und schlafenden."""
from datetime import timedelta
from threading import Event, get_ident
from time import monotonic
from unittest.mock import patch

import requests
from django.db import OperationalError, connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import worker_queue
from apps.ai_assistant.models import AgentExecutionRun, TaskWorkerBinding, Worker, WorkerQueueEntry
from apps.ai_assistant.tests_worker_always_on import status_reply
from apps.doctor import health
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

UNKNOWN = dict.fromkeys(("workers_configured", "workers_reachable", "workers_sleeping", "workers_token_rejected"))


def counts(configured, reachable, sleeping):
    return {"workers_configured": configured, "workers_reachable": reachable, "workers_sleeping": sleeping,
            "workers_token_rejected": 0}


@override_settings(CLI_WORKER_ENABLED=True, WORKER_HOST="", WORKER_ALLOWED_URLS=["https://*.example.org"])
class WorkerCountTests(TransactionTestCase):
    """Unter PostgreSQL liest die Prüfung in eigenem Thread und sieht deshalb nur abgeschlossene Daten."""

    url = "/api/v1/health/operations"

    def setUp(self):
        self.enterContext(patch("apps.ai_assistant.models_workers.allowed_target", return_value=True))
        self.get = self.enterContext(patch("requests.get", side_effect=requests.ConnectionError()))

    def worker(self, name, **fields):
        fields = {"always_on": True, "reachable": True, **fields}
        return Worker.objects.create(
            name=name, address=f"https://{name}.example.org", position=Worker.objects.count(), **fields,
        )

    def values(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def assert_counts(self, *expected, online):
        values = self.values()
        self.assertEqual({key: values[key] for key in UNKNOWN}, counts(*expected))
        self.assertEqual(values["worker_online"], online)

    def test_second_worker_down_is_counted_without_any_details(self):
        self.worker("po-test-a")
        second = self.worker("po-test-b")
        self.assert_counts(2, 2, 0, online=True)
        Worker.objects.filter(pk=second.pk).update(reachable=False)
        self.assert_counts(2, 1, 0, online=True)
        response = self.client.get(self.url)
        for private in ("po-test", "example.org", "https"):
            self.assertNotContains(response, private)
        self.assertEqual(set(response.json()), {
            "worker_online", "oldest_run_age_seconds", "api_error_rate", *UNKNOWN,
        })
        self.get.assert_not_called()

    def test_sleeping_and_switched_off_workers_are_no_outage(self):
        self.worker("a")
        state = Worker.OperatingState
        for name, fields in (
            ("schlafend", {"always_on": False, "reachable": False}),
            ("nie-geprueft", {"always_on": False, "reachable": None}),
            ("von-hand-aus", {"operating_state": state.OFF, "reachable": False}),
            ("autoscaling-null", {"operating_state": state.OFF, "state_automatic": True, "reachable": False}),
            ("eben-eingeschaltet", {"reachable": None}),
        ):
            with self.subTest(name=name):
                worker = self.worker(name, **fields)
                self.assert_counts(2, 1, 1, online=True)
                worker.delete()

    def test_draining_and_sleeping_worker_with_open_work_are_outages(self):
        self.worker("a")
        draining = self.worker("b", operating_state=Worker.OperatingState.DRAINING, reachable=False)
        self.assert_counts(2, 1, 0, online=True)
        draining.delete()

        sleeper = self.worker("c", always_on=False, reachable=False)
        run = AgentExecutionRun.objects.create(status="PENDING")
        entry = WorkerQueueEntry.objects.create(run=run, worker=sleeper)
        self.assert_counts(2, 1, 0, online=True)
        entry.delete()
        self.assert_counts(2, 1, 1, online=True)
        AgentExecutionRun.objects.filter(pk=run.pk).update(worker=sleeper, started_at=timezone.now())
        self.assert_counts(2, 1, 0, online=True)
        AgentExecutionRun.objects.filter(pk=run.pk).update(status="SUCCESS")
        self.assert_counts(2, 1, 1, online=True)

    def sleepers(self, *names):
        return [self.worker(name, always_on=False, reachable=False) for name in names]

    def waiting(self, *, project=None, task=None, **fields):
        run = AgentExecutionRun.objects.create(status="PENDING", phase="WARTET", task=task)
        return WorkerQueueEntry.objects.create(run=run, project=project, **fields)

    def test_waiting_run_without_worker_counts_all_suitable_workers(self):
        self.sleepers("a", "b")
        self.assert_counts(2, 0, 2, online=False)
        entry = self.waiting()
        self.assert_counts(2, 0, 0, online=False)
        # Ein erreichbarer passender Worker übernimmt den Lauf, die anderen dürfen weiterschlafen.
        self.worker("c", always_on=False)
        self.assert_counts(3, 1, 2, online=False)
        entry.delete()
        self.assert_counts(3, 1, 2, online=False)

    def test_run_deferred_after_failed_wake_still_counts(self):
        first, _ = self.sleepers("a", "b")
        entry = self.waiting(worker=first, state=WorkerQueueEntry.State.ASSIGNED)
        AgentExecutionRun.objects.filter(pk=entry.run_id).update(worker=first)
        # Zugeteilt zählt schon als offene Arbeit dieses Workers, wie bei der Platzvergabe.
        self.assert_counts(2, 0, 1, online=False)
        self.assertTrue(worker_queue.defer_busy(
            entry.run_id, reason="Worker nicht erreichbar.", offline=True, wake_attempted=True,
        ))
        entry.refresh_from_db()
        self.assertIsNone(entry.worker_id)
        self.assert_counts(2, 0, 0, online=False)

    def test_only_suitable_workers_count_for_a_waiting_run(self):
        project = Project.objects.create(name="Test")
        self.worker("a", always_on=False)
        self.get.side_effect = None
        self.get.return_value = status_reply()
        assigned, _ = self.sleepers("b", "c")
        assigned.projects.add(project)
        entry = self.waiting(project=project)
        self.assert_counts(3, 1, 1, online=True)
        entry.delete()
        Worker.objects.filter(pk=assigned.pk).update(status_checked_at=timezone.now(), capabilities=["jobs"])
        self.waiting(project=project, required_capability="verify")
        self.assert_counts(3, 1, 2, online=True)

    def test_fresh_answer_of_the_first_worker_covers_a_waiting_run(self):
        self.sleepers("a", "b")
        self.waiting()
        self.get.side_effect = None
        self.get.return_value = status_reply()
        self.assert_counts(2, 1, 1, online=True)

    def test_work_held_on_purpose_is_no_outage(self):
        first, second = self.sleepers("a", "b")
        project = Project.objects.create(name="Test")
        task = Task.objects.create(project=project, title="Test")
        entry = self.waiting(task=task)
        self.assert_counts(2, 0, 0, online=False)

        with self.subTest("Worker getrennt"):
            SystemSettings.objects.update_or_create(pk=1, defaults={"worker_disconnected": True})
            self.assert_counts(2, 0, 2, online=False)
            SystemSettings.objects.filter(pk=1).update(worker_disconnected=False)
        with self.subTest("Worktree wird aufgeräumt"):
            binding = TaskWorkerBinding.objects.create(
                task=task, worker=first, cleanup_until=timezone.now() + timedelta(minutes=5),
            )
            self.assert_counts(2, 0, 2, online=False)
            binding.delete()
        with self.subTest("Vorgänger läuft"):
            up = self.worker("c", always_on=False)
            up.projects.add(project)
            WorkerQueueEntry.objects.filter(pk=entry.pk).update(project=None)
            before = AgentExecutionRun.objects.create(
                status="PENDING", task=task, worker=up, started_at=timezone.now(),
            )
            Worker.objects.filter(pk=up.pk).update(reachable=False)
            self.assert_counts(3, 0, 2, online=False)
            before.delete()
            up.delete()
        for state, automatic in (("OFF", False), ("OFF", True), ("DRAINING", False), ("DRAINING", True)):
            with self.subTest(state=state, automatic=automatic):
                Worker.objects.update(operating_state=state, state_automatic=automatic)
                self.assert_counts(2, 0, 2, online="disabled" if state == "OFF" else False)
        with self.subTest("Autoscaling startet nur einen"):
            Worker.objects.filter(pk=second.pk).update(operating_state="ACTIVE", state_automatic=False)
            Worker.objects.filter(pk=first.pk).update(operating_state="OFF", state_automatic=True)
            self.assert_counts(2, 0, 1, online="disabled")
        with self.subTest("Lauf beendet"):
            Worker.objects.update(operating_state="ACTIVE", state_automatic=False)
            AgentExecutionRun.objects.filter(pk=entry.run_id).update(status="WARNING")
            self.assert_counts(2, 0, 2, online=False)

    def test_unchecked_worker_with_bound_work_is_missing(self):
        self.worker("a")
        for always_on in (True, False):
            with self.subTest(always_on=always_on):
                unchecked = self.worker("b", always_on=always_on, reachable=None)
                self.assert_counts(2, 1, 1, online=True)
                entry = self.waiting(worker=unchecked, worker_bound=True)
                self.assert_counts(2, 1, 0, online=True)
                entry.run.delete()
                unchecked.delete()

    def test_first_worker_counts_with_the_fresh_answer(self):
        first = self.worker("a", always_on=False, reachable=False)
        self.worker("b")
        self.get.side_effect = None
        self.get.return_value = status_reply()
        self.assert_counts(2, 2, 0, online=True)
        self.get.side_effect = requests.ConnectionError()
        Worker.objects.filter(pk=first.pk).update(reachable=True)
        self.assert_counts(2, 1, 1, online=False)

    def test_none_one_and_disabled(self):
        self.assert_counts(0, 0, 0, online=False)
        worker = self.worker("a")
        self.assert_counts(1, 1, 0, online=True)
        Worker.objects.filter(pk=worker.pk).update(reachable=False)
        self.assert_counts(1, 0, 0, online=False)
        Worker.objects.filter(pk=worker.pk).update(reachable=None)
        self.assert_counts(1, 0, 1, online=None)
        Worker.objects.filter(pk=worker.pk).update(always_on=False)
        self.assert_counts(1, 0, 1, online=False)
        Worker.objects.filter(pk=worker.pk).update(operating_state=Worker.OperatingState.OFF)
        self.assert_counts(1, 0, 1, online="disabled")
        with override_settings(CLI_WORKER_ENABLED=False):
            self.assert_counts(0, 0, 0, online="disabled")

    def test_number_of_workers_costs_no_extra_request_or_query(self):
        self.worker("a", always_on=False)
        self.worker("b", reachable=False)
        with patch.object(connection, "vendor", "sqlite"), patch.object(health, "database_ready", return_value=True):
            project = Project.objects.create(name="Test")
            self.waiting(project=project, task=Task.objects.create(project=project, title="Test"))
            with self.assertNumQueries(6):  # Worker, Projekte, belegte Worker, Sperre, Wartung, wartende Läufe
                health._worker_states()
            for number in range(30):
                self.worker(f"w{number}", always_on=bool(number % 2), reachable=False).projects.add(project)
                self.waiting(project=project, task=Task.objects.create(project=project, title="Test"))
            with self.assertNumQueries(6):
                health._worker_states()
            self.get.reset_mock()
            self.values()
        self.get.assert_called_once()

    def test_hanging_first_worker_keeps_time_limit_and_stored_counts(self):
        for number in range(20):
            self.worker(f"w{number}", reachable=number != 1)
        release, closed, probes = Event(), [], []
        real_close_all = connections.close_all

        def hang(_states):
            probes.append(get_ident())
            release.wait(10)
            return True

        def close_all():
            closed.append(get_ident())
            real_close_all()

        with patch.object(connection, "vendor", "postgresql"), patch.object(
            health, "database_ready", return_value=True
        ), patch.object(health, "_postgres_oldest_run", return_value=None), patch.object(
            health, "_probe_worker_online", side_effect=hang
        ), patch.object(connections, "close_all", side_effect=close_all):
            try:
                start = monotonic()
                first = self.values()
                self.assertLess(monotonic() - start, 2)
                self.assertIsNone(first["worker_online"])
                self.assertEqual({key: first[key] for key in UNKNOWN}, counts(20, 19, 0))
                # Solange dieselbe Prüfung hängt, startet keine zweite. Ihr alter Stand gilt dann als unbekannt.
                second = self.values()
                self.assertEqual({key: second[key] for key in UNKNOWN}, UNKNOWN)
                self.assertEqual(len(probes), 1)
            finally:
                release.set()
                health._pending_worker.result(timeout=5)
            self.assertNotEqual(probes[0], get_ident())
            self.assertIn(probes[0], closed)
            self.assertEqual(self.values()["workers_reachable"], 19)

    def test_frozen_worker_query_stays_within_the_limit(self):
        release, calls = Event(), []

        def freeze():
            calls.append(get_ident())
            release.wait(10)
            return health.NO_WORKERS

        with patch.object(connection, "vendor", "postgresql"), patch.object(
            health, "database_ready", return_value=True
        ), patch.object(health, "_postgres_oldest_run", return_value=None), patch.object(
            health, "_worker_states", side_effect=freeze
        ), patch.object(health, "_probe_worker_online", return_value=True):
            try:
                start = monotonic()
                for _ in range(2):
                    values = self.values()
                    self.assertIsNone(values["worker_online"])
                    self.assertEqual({key: values[key] for key in UNKNOWN}, UNKNOWN)
                self.assertLess(monotonic() - start, 3)
                self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
                health._pending_worker.result(timeout=5)

    def test_unreachable_database_and_failed_query_report_unknown(self):
        self.worker("a")
        for vendor in ("sqlite", "postgresql"):
            with self.subTest(vendor=vendor), patch.object(connection, "vendor", vendor), patch.object(
                health, "database_ready", return_value=False
            ), patch.object(health, "_probe_worker_online", return_value=True):
                values = self.values()
                self.assertEqual({key: values[key] for key in UNKNOWN}, UNKNOWN)
            with self.subTest(vendor=vendor, query="failed"), patch.object(
                connection, "vendor", vendor
            ), patch.object(health, "database_ready", return_value=True), patch.object(
                health, "_postgres_oldest_run", return_value=None
            ), patch.object(health, "_worker_states", side_effect=OperationalError("po-test")), patch.object(
                health, "_probe_worker_online", return_value=True
            ):
                values = self.values()
                self.assertEqual({key: values[key] for key in UNKNOWN}, UNKNOWN)
                # Ältere Wächter lesen nur dieses Feld.
                self.assertIs(values["worker_online"], True)
