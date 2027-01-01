import json
import sqlite3
import tempfile
from io import StringIO
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import OperationalError, connection, connections
from django.test import SimpleTestCase, TestCase


def check(test, code=0):
    stdout, stderr = StringIO(), StringIO()
    options = {"stdout": stdout, "stderr": stderr}
    if code:
        with test.assertRaises(SystemExit) as exc:
            call_command("doctor_db", "check", "--json", **options)
        test.assertEqual(exc.exception.code, code)
    else:
        call_command("doctor_db", "check", "--json", **options)
    level = {0: "ok", 2: "fehler", 3: "nicht_pruefbar"}[code]
    test.assertEqual(json.loads(stdout.getvalue()), {"version": 1, "stufe": level, "exit_code": code})
    test.assertEqual(stderr.getvalue(), "")


class IntegrityTests(TestCase):
    def test_integrity_is_read_only(self):
        queries = []

        def record(execute, sql, params, many, context):
            queries.append(sql)
            self.assertIn(sql.split()[0].upper(), {"SELECT", "PRAGMA"})
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record):
            check(self)
        if connection.vendor == "sqlite":
            self.assertIn("PRAGMA integrity_check", queries)
        else:
            self.assertTrue(any("django_migrations" in sql for sql in queries))


@skipUnless(connection.vendor == "sqlite", "SQLite-Dateiprüfung")
class SQLiteIntegrityTests(SimpleTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.file = Path(directory) / "test.sqlite3"
        self.enterContext(patch.dict(connection.settings_dict, NAME=self.file))

    def test_missing_file_is_not_created(self):
        check(self, 3)
        self.assertFalse(self.file.exists())

    def test_corrupt_file_is_reported_without_changes(self):
        data = uuid4().bytes * 64
        self.file.write_bytes(data)
        check(self, 2)
        self.assertEqual(self.file.read_bytes(), data)

    def test_valid_file_is_unchanged(self):
        db = sqlite3.connect(self.file)
        db.execute("CREATE TABLE sample (value TEXT)")
        db.close()
        data = self.file.read_bytes()
        check(self)
        self.assertEqual(self.file.read_bytes(), data)

    def test_integrity_check_finding_is_not_printed(self):
        with patch("sqlite3.connect") as connect:
            connect.return_value.cursor.return_value.fetchall.return_value = [(uuid4().hex,)]
            check(self, 2)


class UnavailableTests(TestCase):
    def test_connection_error_does_not_expose_details(self):
        with patch.object(connection, "vendor", "postgresql"), patch.object(
            connections["default"], "cursor", side_effect=OperationalError(uuid4().hex)
        ):
            check(self, 3)

    def test_postgres_reads_all_tables_and_masks_errors(self):
        with patch.object(connection, "vendor", "postgresql"), patch.object(
            connections["default"], "cursor"
        ) as cursor:
            query = cursor.return_value.__enter__.return_value
            query.fetchall.return_value = [('"schema"."first"',), ('"schema"."second"',)]
            check(self)
            statements = [call.args[0] for call in query.execute.call_args_list]
            self.assertTrue(all(sql.strip().startswith("SELECT") for sql in statements))
            self.assertIn('FROM ONLY "schema"."first"', statements[1])
            self.assertIn('FROM ONLY "schema"."second"', statements[2])
            query.execute.side_effect = [None, None, OperationalError(uuid4().hex)]
            check(self, 3)
