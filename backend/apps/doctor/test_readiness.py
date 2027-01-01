import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from threading import Event
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import TestCase


class ReadinessTests(TestCase):
    url = "/api/v1/health/ready"

    def test_anonymous_readiness(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"database": "ok"})

    def test_missing_sqlite_file_keeps_process_alive(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        name = Path(directory) / "missing.sqlite3"
        with patch.object(connection, "vendor", "sqlite"), patch.dict(connection.settings_dict, NAME=name):
            response = self.client.get(self.url)
            self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"database": "down"})
        self.assertFalse(name.exists())

    def test_sqlite_recovers_after_file_is_replaced(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        name = Path(directory) / "test.sqlite3"
        name.write_bytes(uuid4().bytes)
        with patch.object(connection, "vendor", "sqlite"), patch.dict(connection.settings_dict, NAME=name):
            self.assertEqual(self.client.get(self.url).status_code, 503)
            name.unlink()
            with closing(sqlite3.connect(name)) as db:
                db.execute("CREATE TABLE probe (id INTEGER)")
            self.assertEqual(self.client.get(self.url).json(), {"database": "ok"})

    def test_postgres_connection_failure_hides_details(self):
        import psycopg

        with patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "get_connection_params", return_value={"dbname": "test"}
        ), patch("psycopg.connect", side_effect=psycopg.OperationalError(uuid4().hex)) as connect:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"database": "down"})
        self.assertEqual(connect.call_args.kwargs["connect_timeout"], 2)

    def test_postgres_query_and_timeout(self):
        release = Event()
        with patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "get_connection_params", return_value={"dbname": "test"}
        ), patch("psycopg.connect") as connect:
            db = connect.return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value = (1,)
            self.assertEqual(self.client.get(self.url).status_code, 200)
            db.execute.assert_called_once_with("SELECT 1")
            self.assertIn("statement_timeout", connect.call_args.kwargs["options"])
            db.execute.side_effect = lambda sql: release.wait(5)
            start = monotonic()
            try:
                self.assertEqual(self.client.get(self.url).status_code, 503)
                self.assertLess(monotonic() - start, 2)
                self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
                self.assertEqual(self.client.get(self.url).status_code, 503)
                self.assertEqual(connect.call_count, 2)
            finally:
                release.set()
