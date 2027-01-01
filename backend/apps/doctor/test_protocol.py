import json
import os
import stat
from contextlib import redirect_stderr
from datetime import datetime
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from .protocol import append


class ProtocolTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "doctor.jsonl"
        self.enterContext(patch.dict(os.environ, KIKOKON_DOCTOR_LOG=str(self.path)))

    def test_contract(self):
        append("doctor_runs", dry_run=False, result="fehler", exit_code=2, message="Lauf nicht gefunden")
        entry = json.loads(self.path.read_bytes())
        example = Path(__file__).resolve().parents[3] / "contracts/doctor/protokoll.example.jsonl"
        fields = {"ts", "source", "command", "dry_run", "result", "exit_code", "message"}
        for line in example.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            for field in fields:
                self.assertIs(type(entry[field]), type(row[field]))
            if row["source"] == "python":
                for field in fields - {"ts"}:
                    self.assertEqual(entry[field], row[field])
        datetime.strptime(entry["ts"], "%Y-%m-%dT%H:%M:%SZ")

    def test_masks_values_in_both_fields_before_truncation(self):
        values = [os.urandom(16).hex() for _ in range(3)]
        arguments = f'--password "{values[0]} test" --token={values[1]} API_KEY={values[2]}'
        append(
            f"doctor_runs {arguments}",
            dry_run=False,
            result="ok",
            exit_code=0,
            message=f"{arguments} " + "ä" * 4096,
        )
        raw = self.path.read_bytes()
        self.assertLessEqual(len(raw), 4096)
        entry = json.loads(raw)
        masked = "--password *** --token=*** API_KEY=***"
        self.assertTrue(entry["command"] == f"doctor_runs {masked}")
        self.assertTrue(entry["message"].startswith(f"{masked} ä"))

    def test_masks_alternative_argument_forms(self):
        value = os.urandom(16).hex()
        append(
            f"doctor_runs --password={value} --token {value}",
            dry_run=True,
            result="ok",
            exit_code=0,
            message=f"service_key='{value} test' --dry-run",
        )
        entry = json.loads(self.path.read_bytes())
        self.assertTrue(entry["command"] == "doctor_runs --password=*** --token ***")
        self.assertTrue(entry["message"] == "service_key=*** --dry-run")

    def test_missing_path_warns_on_stderr(self):
        for value in (None, "  "):
            with self.subTest(value=value), redirect_stderr(StringIO()) as stderr:
                if value is None:
                    del os.environ["KIKOKON_DOCTOR_LOG"]
                else:
                    os.environ["KIKOKON_DOCTOR_LOG"] = value
                append("doctor_runs", dry_run=True, result="ok", exit_code=0, message="Nur angezeigt")
                self.assertIn("KIKOKON_DOCTOR_LOG", stderr.getvalue())
                self.assertIn("nicht protokolliert", stderr.getvalue())
                self.assertFalse(self.path.exists())

    def test_append_and_rotation(self):
        for message in ("Eins", "Zwei"):
            append("doctor_locks", dry_run=False, result="ok", exit_code=0, message=message)
        archive = self.path.rename(self.path.with_suffix(".alt"))
        append("doctor_locks", dry_run=False, result="ok", exit_code=0, message="Drei")
        self.assertEqual([json.loads(line)["message"] for line in archive.read_bytes().splitlines()], ["Eins", "Zwei"])
        self.assertEqual(json.loads(self.path.read_bytes())["message"], "Drei")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o660)

    def test_single_write_with_utf8_and_json_escapes(self):
        message = 'ä"\n' * 5000
        with patch("os.write", wraps=os.write) as write:
            append("doctor_runs", dry_run=True, result="ok", exit_code=0, message=message)
        write.assert_called_once()
        raw = self.path.read_bytes()
        self.assertTrue(raw.endswith(b"\n"))
        self.assertLessEqual(len(raw), 4096)
        self.assertGreater(len(raw), 4080)
        shortened = json.loads(raw)["message"]
        self.assertTrue(message.startswith(shortened))
        self.assertLess(len(shortened), len(message))

    def test_write_error_does_not_expose_details(self):
        detail = os.urandom(16).hex()
        with patch("os.write", side_effect=OSError(detail)), redirect_stderr(StringIO()) as stderr:
            append("doctor_runs", dry_run=False, result="fehler", exit_code=2, message="Lauf nicht gefunden")
        self.assertIn("Protokoll nicht geschrieben", stderr.getvalue())
        self.assertNotIn(detail, stderr.getvalue())

    def test_closes_file_on_permission_error(self):
        with patch("os.fchmod", side_effect=OSError), patch("os.close", wraps=os.close) as close:
            with redirect_stderr(StringIO()):
                append("doctor_runs", dry_run=False, result="ok", exit_code=0, message="Fertig")
        close.assert_called_once()
