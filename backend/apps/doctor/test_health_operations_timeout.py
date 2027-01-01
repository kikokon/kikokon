import tempfile
from datetime import timedelta
from pathlib import Path
from threading import Event
from time import monotonic
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.db import connection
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


NO_WORKERS = dict.fromkeys(health.WORKER_COUNTS, 0)


class OperationsTimeoutTests(TestCase):
    url = "/api/v1/health/operations"

    def _wait_for_probes(self):
        for attr in ("_pending_probe", "_pending_oldest_run"):
            probe = getattr(health, attr, None)
            if probe is not None:
                try:
                    probe.result(timeout=2)
                except Exception:
                    pass

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_frozen_before_query_skips_query_and_recovers(self):
        now = timezone.now()
        started = now - timedelta(seconds=90)
        ready_release = Event()
        ready_entered = Event()
        query_calls = []

        def fake_execute(sql):
            if sql == "SELECT 1":
                ready_entered.set()
                ready_release.wait(5)
                return _cursor_with((1,))
            query_calls.append(sql)
            return _cursor_with((started,))

        with patch.object(api_errors, "counters", api_errors.new_counters()), patch.object(
            api_errors, "monotonic", return_value=1000
        ), patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "get_connection_params", return_value={"dbname": "test"}
        ), patch("django.utils.timezone.now", return_value=now), patch("psycopg.connect") as connect:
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
                        "worker_online": "disabled",
                        "oldest_run_age_seconds": None,
                        "api_error_rate": 0.5,
                        **NO_WORKERS,
                    },
                )
                self.assertTrue(ready_entered.is_set())
                self.assertEqual(query_calls, [])

                # Weitere Abfrage während der Störung: höchstens eine laufende Prüfung, /health bleibt 200.
                second = self.client.get(self.url)
                self.assertEqual(second.status_code, 200)
                self.assertIsNone(second.json()["oldest_run_age_seconds"])
                self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
                self.assertEqual(connect.call_count, 1)
                self.assertEqual(query_calls, [])
            finally:
                ready_release.set()
                self._wait_for_probes()

            # Verbindung der hängenden Prüfung wurde sauber geschlossen.
            self.assertEqual(connect.return_value.__exit__.call_count, 1)

            # Nach Ende der Störung kommen ohne Neustart wieder echte Werte.
            recovered = self.client.get(self.url)
            self.assertEqual(recovered.status_code, 200)
            self.assertEqual(
                recovered.json(),
                {
                    "worker_online": "disabled",
                    "oldest_run_age_seconds": 90,
                    "api_error_rate": 0.5,
                    **NO_WORKERS,
                },
            )
            self.assertEqual(len(query_calls), 1)
            self.assertEqual(connect.return_value.__exit__.call_count, connect.call_count)

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_frozen_during_query_bounds_wait_avoids_pileup_and_recovers(self):
        now = timezone.now()
        started = now - timedelta(seconds=45)
        query_release = Event()
        query_entered = Event()
        query_calls = []

        def fake_execute(sql):
            if sql == "SELECT 1":
                return _cursor_with((1,))
            query_calls.append(sql)
            query_entered.set()
            query_release.wait(5)
            return _cursor_with((started,))

        with patch.object(api_errors, "counters", api_errors.new_counters()), patch.object(
            api_errors, "monotonic", return_value=1000
        ), patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "get_connection_params", return_value={"dbname": "test"}
        ), patch("django.utils.timezone.now", return_value=now), patch("psycopg.connect") as connect:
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
                        "worker_online": "disabled",
                        "oldest_run_age_seconds": None,
                        "api_error_rate": 0.5,
                        **NO_WORKERS,
                    },
                )
                self.assertTrue(query_entered.is_set())
                self.assertEqual(len(query_calls), 1)
                calls_after_first = connect.call_count

                # Weitere Abfragen während der laufenden Blockade sammeln keine neuen Prüfungen an.
                second = self.client.get(self.url)
                self.assertEqual(second.status_code, 200)
                self.assertIsNone(second.json()["oldest_run_age_seconds"])
                self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
                self.assertEqual(connect.call_count, calls_after_first)
                self.assertEqual(len(query_calls), 1)
            finally:
                query_release.set()
                self._wait_for_probes()

            # Alle geöffneten Verbindungen wurden sauber geschlossen.
            self.assertEqual(connect.return_value.__exit__.call_count, connect.call_count)

            # Nach der Störung liefern neue Abfragen wieder echte Werte.
            recovered = self.client.get(self.url)
            self.assertEqual(recovered.status_code, 200)
            self.assertEqual(
                recovered.json(),
                {
                    "worker_online": "disabled",
                    "oldest_run_age_seconds": 45,
                    "api_error_rate": 0.5,
                    **NO_WORKERS,
                },
            )
            self.assertEqual(len(query_calls), 2)
            self.assertEqual(connect.return_value.__exit__.call_count, connect.call_count)

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_healthy_postgresql_returns_age_and_none_without_pending_runs(self):
        now = timezone.now()
        started = now - timedelta(seconds=120)
        rows = iter([(1,), (started,), (1,), (None,)])

        with patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "get_connection_params", return_value={"dbname": "test"}
        ), patch("django.utils.timezone.now", return_value=now), patch("psycopg.connect") as connect:
            db = connect.return_value.__enter__.return_value
            db.execute.side_effect = lambda sql: _cursor_with(next(rows))

            with_run = self.client.get(self.url)
            without_run = self.client.get(self.url)

        self.assertEqual(with_run.status_code, 200)
        self.assertEqual(with_run.json()["oldest_run_age_seconds"], 120)
        self.assertEqual(without_run.status_code, 200)
        self.assertIsNone(without_run.json()["oldest_run_age_seconds"])
        for call in connect.call_args_list:
            self.assertEqual(call.kwargs["connect_timeout"], 2)
            self.assertIn("statement_timeout", call.kwargs["options"])
            self.assertTrue(call.kwargs["autocommit"])

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_postgresql_error_hides_details_and_keeps_http_200(self):
        import psycopg

        secret = uuid4().hex
        with patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "get_connection_params", return_value={"dbname": "test"}
        ), patch("psycopg.connect", side_effect=psycopg.OperationalError(secret)) as connect:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["oldest_run_age_seconds"])
        self.assertNotContains(response, secret)
        connect.assert_called_once()

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_sqlite_unready_skips_query_and_does_not_create_file(self):
        now = timezone.now()
        AgentExecutionRun.objects.create(status="PENDING", started_at=now - timedelta(seconds=30))
        with patch.object(health, "database_ready", return_value=False), patch(
            "django.utils.timezone.now", return_value=now
        ):
            with self.assertNumQueries(0):
                response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["oldest_run_age_seconds"])

        directory = self.enterContext(tempfile.TemporaryDirectory())
        missing = Path(directory) / "missing.sqlite3"
        with patch.object(connection, "vendor", "sqlite"), patch.dict(connection.settings_dict, NAME=missing):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["oldest_run_age_seconds"])
        self.assertFalse(missing.exists())

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_healthy_sqlite_returns_expected_age(self):
        now = timezone.now()
        oldest_started = now - timedelta(seconds=75)
        AgentExecutionRun.objects.create(status="PENDING", started_at=now - timedelta(seconds=10))
        AgentExecutionRun.objects.create(status="PENDING", started_at=oldest_started)
        AgentExecutionRun.objects.create(status="PENDING")
        AgentExecutionRun.objects.create(status="SUCCESS", started_at=now - timedelta(hours=1))
        with patch("django.utils.timezone.now", return_value=now):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["oldest_run_age_seconds"], 75)

        # Prüft zusätzlich, dass das PostgreSQL-SQL gegen das echte Tabellen-Schema gültig ist.
        with connection.cursor() as cursor:
            cursor.execute(health._OLDEST_RUN_SQL)
            row = cursor.fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(str(row[0])[:19], oldest_started.strftime("%Y-%m-%d %H:%M:%S"))
