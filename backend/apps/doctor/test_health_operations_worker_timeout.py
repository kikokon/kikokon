from datetime import timedelta
from threading import Event, get_ident
from time import monotonic
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.db import OperationalError, connection, connections
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun
from apps.doctor import api_errors, health
from config.middleware import ApiErrorLoggingMiddleware


def _cursor_with(row):
    cursor = MagicMock()
    cursor.fetchone.return_value = row
    return cursor


def _record_api_error_rate():
    factory = RequestFactory()
    for path, code in (("/api/v1/tasks", 200), ("/api/v1/tasks", 503)):
        middleware = ApiErrorLoggingMiddleware(lambda request: HttpResponse(status=code))
        middleware(factory.get(path))


UNKNOWN = dict.fromkeys(health.WORKER_COUNTS)
NO_WORKERS = dict.fromkeys(health.WORKER_COUNTS, 0)


class OperationsWorkerTimeoutTests(TestCase):
    url = "/api/v1/health/operations"

    def setUp(self):
        # Die Tests ersetzen den Datenbanktreiber. Die Zahlen prüft test_health_worker_counts.
        self.enterContext(patch.object(health, "_worker_states", return_value=health.NO_WORKERS))

    def _wait_for_probes(self):
        for attr in ("_pending_probe", "_pending_oldest_run", "_pending_worker"):
            probe = getattr(health, attr, None)
            if probe is not None:
                try:
                    probe.result(timeout=2)
                except Exception:
                    pass

    @override_settings(CLI_WORKER_ENABLED=True)
    def test_frozen_before_query_skips_worker_service_and_recovers(self):
        now = timezone.now()
        started = now - timedelta(seconds=90)
        ready_release = Event()
        ready_entered = Event()
        query_calls = []
        worker_threads = []
        closed_threads = []
        real_close_all = connections.close_all

        def spy_close_all():
            closed_threads.append(get_ident())
            return real_close_all()

        def fake_execute(sql):
            if sql == "SELECT 1":
                ready_entered.set()
                ready_release.wait(5)
                return _cursor_with((1,))
            query_calls.append(sql)
            return _cursor_with((started,))

        def fake_worker_service():
            worker_threads.append(get_ident())
            service = MagicMock()
            service.get_status.return_value = {"is_awake": True, "agent_reachable": True}
            return service

        with patch.object(api_errors, "counters", api_errors.new_counters()), patch.object(
            api_errors, "monotonic", return_value=1000
        ), patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "get_connection_params", return_value={"dbname": "test"}
        ), patch("django.utils.timezone.now", return_value=now), patch("psycopg.connect") as connect, patch.object(
            health, "WorkerService", side_effect=fake_worker_service
        ) as worker_cls, patch.object(connections, "close_all", side_effect=spy_close_all):
            _record_api_error_rate()
            db = connect.return_value.__enter__.return_value
            db.execute.side_effect = fake_execute

            start = monotonic()
            try:
                first = self.client.get(self.url)
                elapsed = monotonic() - start
                self.assertEqual(first.status_code, 200)
                self.assertLess(elapsed, 2.0)
                self.assertEqual(
                    first.json(),
                    {
                        "worker_online": None,
                        "oldest_run_age_seconds": None,
                        "api_error_rate": 0.5,
                        **UNKNOWN,
                    },
                )
                self.assertTrue(ready_entered.is_set())
                worker_cls.assert_not_called()
                self.assertEqual(query_calls, [])

                second = self.client.get(self.url)
                self.assertEqual(second.status_code, 200)
                self.assertEqual(
                    second.json(),
                    {
                        "worker_online": None,
                        "oldest_run_age_seconds": None,
                        "api_error_rate": 0.5,
                        **UNKNOWN,
                    },
                )
                self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
                worker_cls.assert_not_called()
                self.assertEqual(connect.call_count, 1)
                self.assertEqual(query_calls, [])
            finally:
                ready_release.set()
                self._wait_for_probes()

            # Nach Ende der Störung kommen ohne Neustart wieder echte Werte.
            recovered = self.client.get(self.url)
            self.assertEqual(recovered.status_code, 200)
            self.assertEqual(
                recovered.json(),
                {
                    "worker_online": True,
                    "oldest_run_age_seconds": 90,
                    "api_error_rate": 0.5,
                    **NO_WORKERS,
                },
            )
            self.assertEqual(worker_cls.call_count, 1)
            self.assertEqual(len(worker_threads), 1)
            self.assertNotEqual(worker_threads[0], get_ident())
            self.assertIn(worker_threads[0], closed_threads)

    @override_settings(CLI_WORKER_ENABLED=True)
    def test_frozen_during_worker_query_bounds_wait_avoids_pileup_and_recovers(self):
        now = timezone.now()
        started = now - timedelta(seconds=45)
        freeze_release = Event()
        worker_entered = Event()
        worker_threads = []
        closed_threads = []
        frozen = {"active": True}
        real_close_all = connections.close_all

        def spy_close_all():
            closed_threads.append(get_ident())
            return real_close_all()

        def fake_execute(sql):
            if sql == "SELECT 1":
                return _cursor_with((1,))
            if frozen["active"]:
                freeze_release.wait(5)
            return _cursor_with((started,))

        def fake_worker_service():
            worker_threads.append(get_ident())
            service = MagicMock()

            def get_status(timeout=0.25):
                if frozen["active"]:
                    worker_entered.set()
                    freeze_release.wait(5)
                return {"is_awake": True, "agent_reachable": True}

            service.get_status.side_effect = get_status
            return service

        with patch.object(api_errors, "counters", api_errors.new_counters()), patch.object(
            api_errors, "monotonic", return_value=1000
        ), patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "get_connection_params", return_value={"dbname": "test"}
        ), patch("django.utils.timezone.now", return_value=now), patch("psycopg.connect") as connect, patch.object(
            health, "WorkerService", side_effect=fake_worker_service
        ) as worker_cls, patch.object(connections, "close_all", side_effect=spy_close_all):
            _record_api_error_rate()
            db = connect.return_value.__enter__.return_value
            db.execute.side_effect = fake_execute

            start = monotonic()
            try:
                first = self.client.get(self.url)
                elapsed = monotonic() - start
                self.assertEqual(first.status_code, 200)
                self.assertLess(elapsed, 3.0)
                self.assertEqual(
                    first.json(),
                    {
                        "worker_online": None,
                        "oldest_run_age_seconds": None,
                        "api_error_rate": 0.5,
                        **NO_WORKERS,
                    },
                )
                self.assertTrue(worker_entered.is_set())
                self.assertEqual(worker_cls.call_count, 1)

                # Weitere Abfragen während der laufenden Blockade starten keine zweite Worker-Prüfung.
                second_start = monotonic()
                second = self.client.get(self.url)
                self.assertEqual(second.status_code, 200)
                self.assertLess(monotonic() - second_start, 3.0)
                self.assertEqual(
                    second.json(),
                    {
                        "worker_online": None,
                        "oldest_run_age_seconds": None,
                        "api_error_rate": 0.5,
                        **UNKNOWN,
                    },
                )
                self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
                self.assertEqual(worker_cls.call_count, 1)
            finally:
                frozen["active"] = False
                freeze_release.set()
                self._wait_for_probes()

            # Der Hintergrund-Thread hat seine Django-Verbindung selbst geschlossen.
            self.assertEqual(len(worker_threads), 1)
            self.assertNotEqual(worker_threads[0], get_ident())
            self.assertIn(worker_threads[0], closed_threads)

            # Nach der Störung liefern neue Abfragen wieder echte Werte.
            recovered = self.client.get(self.url)
            self.assertEqual(recovered.status_code, 200)
            self.assertEqual(
                recovered.json(),
                {
                    "worker_online": True,
                    "oldest_run_age_seconds": 45,
                    "api_error_rate": 0.5,
                    **NO_WORKERS,
                },
            )
            self.assertEqual(worker_cls.call_count, 2)
            self.assertIn(worker_threads[1], closed_threads)

    @override_settings(CLI_WORKER_ENABLED=True)
    def test_postgresql_worker_exception_returns_null_hides_details_and_closes_connection(self):
        now = timezone.now()
        secret = uuid4().hex
        worker_threads = []
        closed_threads = []
        real_close_all = connections.close_all

        def spy_close_all():
            closed_threads.append(get_ident())
            return real_close_all()

        def failing_worker_service():
            worker_threads.append(get_ident())
            raise OperationalError(secret)

        with patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "get_connection_params", return_value={"dbname": "test"}
        ), patch("django.utils.timezone.now", return_value=now), patch("psycopg.connect") as connect, patch.object(
            health, "WorkerService", side_effect=failing_worker_service
        ), patch.object(connections, "close_all", side_effect=spy_close_all):
            db = connect.return_value.__enter__.return_value
            db.execute.side_effect = lambda sql: _cursor_with((1,) if sql == "SELECT 1" else (None,))
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["worker_online"])
        self.assertNotContains(response, secret)
        self.assertEqual(len(worker_threads), 1)
        self.assertIn(worker_threads[0], closed_threads)

    def test_healthy_postgresql_reports_true_false_and_disabled_with_single_ready_check(self):
        now = timezone.now()
        started = now - timedelta(seconds=120)

        for enabled, status_payload, expected_worker in (
            (True, {"is_awake": True, "agent_reachable": True}, True),
            (True, {"is_awake": False, "agent_reachable": False}, False),
            (True, {"is_awake": True, "agent_reachable": False}, False),
            (False, None, "disabled"),
        ):
            select_one_calls = []
            worker_threads = []
            closed_threads = []
            real_close_all = connections.close_all

            def spy_close_all():
                closed_threads.append(get_ident())
                return real_close_all()

            def fake_execute(sql):
                if sql == "SELECT 1":
                    select_one_calls.append(sql)
                    return _cursor_with((1,))
                return _cursor_with((started,))

            def fake_worker_service():
                worker_threads.append(get_ident())
                service = MagicMock()
                service.get_status.return_value = status_payload
                return service

            with self.subTest(enabled=enabled, status=status_payload):
                with override_settings(CLI_WORKER_ENABLED=enabled), patch.object(
                    connection, "vendor", "postgresql"
                ), patch.object(connection, "get_connection_params", return_value={"dbname": "test"}), patch(
                    "django.utils.timezone.now", return_value=now
                ), patch("psycopg.connect") as connect, patch.object(
                    health, "WorkerService", side_effect=fake_worker_service
                ) as worker_cls, patch.object(connections, "close_all", side_effect=spy_close_all):
                    db = connect.return_value.__enter__.return_value
                    db.execute.side_effect = fake_execute
                    response = self.client.get(self.url)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["worker_online"], expected_worker)
                self.assertEqual(response.json()["oldest_run_age_seconds"], 120)
                self.assertEqual(len(select_one_calls), 1)
                if enabled:
                    self.assertEqual(worker_cls.call_count, 1)
                    self.assertEqual(len(worker_threads), 1)
                    self.assertNotEqual(worker_threads[0], get_ident())
                    self.assertIn(worker_threads[0], closed_threads)
                else:
                    worker_cls.assert_not_called()
                    self.assertEqual(worker_threads, [])

    def test_healthy_sqlite_reports_true_false_and_disabled_without_thread(self):
        now = timezone.now()
        AgentExecutionRun.objects.create(status="PENDING", started_at=now - timedelta(seconds=60))
        main_thread = get_ident()

        for enabled, status_payload, expected_worker in (
            (True, {"is_awake": True, "agent_reachable": True}, True),
            (True, {"is_awake": False, "agent_reachable": False}, False),
            (False, None, "disabled"),
        ):
            worker_threads = []

            def fake_worker_service():
                worker_threads.append(get_ident())
                service = MagicMock()
                service.get_status.return_value = status_payload
                return service

            with self.subTest(enabled=enabled, status=status_payload):
                with override_settings(CLI_WORKER_ENABLED=enabled), patch(
                    "django.utils.timezone.now", return_value=now
                ), patch.object(health, "WorkerService", side_effect=fake_worker_service) as worker_cls:
                    response = self.client.get(self.url)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["worker_online"], expected_worker)
                self.assertEqual(response.json()["oldest_run_age_seconds"], 60)
                if enabled:
                    self.assertEqual(worker_cls.call_count, 1)
                    self.assertEqual(worker_threads, [main_thread])
                else:
                    worker_cls.assert_not_called()
                    self.assertEqual(worker_threads, [])
