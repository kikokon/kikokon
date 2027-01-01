"""Tests für TW-763: Auswertung von DATABASE_URL (Sonderzeichen, TLS-Angaben, Meldungen ohne Zugangsdaten)."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.database_url import database_config

BACKEND_DIR = Path(__file__).resolve().parents[1]
SQLITE_FILE = Path("db.sqlite3")
SQLITE = {"ENGINE": "django.db.backends.sqlite3", "NAME": SQLITE_FILE}
BASE = "postgresql://konto-eins:testwort@db.example.org:5433/kikokon"


def _postgres(**overrides):
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "kikokon",
        "USER": "konto-eins",
        "PASSWORD": "testwort",
        "HOST": "db.example.org",
        "PORT": "5433",
        **overrides,
    }


class ExistingValueTests(SimpleTestCase):
    """Vorhandene Werte ohne Zusatzangaben ergeben dieselbe Konfiguration wie vor TW-763."""

    def test_sqlite(self):
        for url in ("", "sqlite:///db.sqlite3", "SQLite:///anders.sqlite3"):
            with self.subTest(url=url):
                self.assertEqual(database_config(url, SQLITE_FILE), SQLITE)

    def test_postgresql_without_options(self):
        cases = {
            BASE: _postgres(),
            BASE.replace("postgresql", "postgres"): _postgres(),
            BASE + "?": _postgres(),
            "postgresql://konto-eins@postgres/kikokon": _postgres(PASSWORD="", HOST="postgres", PORT="5432"),
            "postgresql:///kikokon": _postgres(USER="", PASSWORD="", HOST="localhost", PORT="5432"),
            "postgresql://konto-eins:testwort@[2001:db8::1]:5433/kikokon": _postgres(HOST="2001:db8::1"),
            "postgresql://konto-eins:testwort@[2001:db8::1]/kikokon": _postgres(HOST="2001:db8::1", PORT="5432"),
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(database_config(url, SQLITE_FILE), expected)

    def test_unencoded_password_stays_unchanged(self):
        # Kein durchgehend gültiger URL-Text: Das Passwort steht im Klartext in der URL.
        for password in ("test%", "50%wort", "test%zz", "50%wort%21", "a@b:c+d", "test%ff", "test%00", "test%0a", "test\udcfc"):
            with self.subTest(password=password):
                config = database_config(f"postgresql://konto-eins:{password}@db.example.org/kikokon", SQLITE_FILE)
                self.assertEqual(config["PASSWORD"], password)


class SpecialCharacterTests(SimpleTestCase):
    def test_encoded_user_and_password_are_decoded(self):
        url = "postgresql://konto-eins%40example:t%40e%3As%2Ft%3F%23%25%20%C3%BC+@db.example.org:5433/kikokon"
        self.assertEqual(
            database_config(url, SQLITE_FILE), _postgres(USER="konto-eins@example", PASSWORD="t@e:s/t?#% ü+"),
        )


class ConnectionOptionTests(SimpleTestCase):
    def test_encoded_spaces_around_the_certificate_path_are_kept(self):
        for value, expected in (
            ("/etc/ssl/db.pem%20", "/etc/ssl/db.pem "), ("%20/etc/ssl/db.pem", " /etc/ssl/db.pem"),
            ("/etc/ssl/db.pem", "/etc/ssl/db.pem"), ("/etc/ssl/db.pem ", "/etc/ssl/db.pem"),
        ):
            with self.subTest(value=value):
                config = database_config(f"{BASE}?sslrootcert={value}&sslmode=%20require%20", SQLITE_FILE)
                self.assertEqual(config["OPTIONS"], {"sslrootcert": expected, "sslmode": "require"})

    def test_tls_options_are_in_the_database_config(self):
        url = BASE + "?sslmode=verify-full&sslrootcert=%2Fetc%2Fssl%2Fdb%20ca.pem&connect_timeout=10"
        config = database_config(url, SQLITE_FILE)
        options = {"sslmode": "verify-full", "sslrootcert": "/etc/ssl/db ca.pem", "connect_timeout": 10}
        self.assertEqual(config, _postgres(OPTIONS=options))

    @unittest.skipUnless(importlib.util.find_spec("psycopg"), "PostgreSQL-Treiber nicht installiert")
    def test_options_are_passed_to_the_driver(self):
        from django.db.backends.postgresql.base import DatabaseWrapper

        options = {"sslmode": "verify-full", "sslrootcert": "/etc/ssl/db.pem", "connect_timeout": 10}
        query = "&".join(f"{key}={value}" for key, value in options.items())
        config = database_config(f"{BASE}?{query}", SQLITE_FILE)
        settings_dict = {"CONN_MAX_AGE": 0, "TIME_ZONE": None, **config}
        params = DatabaseWrapper(settings_dict).get_connection_params()
        self.assertEqual({key: params[key] for key in options}, options)

    def test_all_sslmodes(self):
        for mode in ("disable", "allow", "prefer", "require", "verify-ca", "verify-full"):
            with self.subTest(mode=mode):
                config = database_config(f"{BASE}?sslmode={mode}", SQLITE_FILE)
                self.assertEqual(config["OPTIONS"], {"sslmode": mode})

    def test_empty_segments_are_ignored(self):
        self.assertEqual(database_config(BASE + "?&sslmode=require&", SQLITE_FILE)["OPTIONS"], {"sslmode": "require"})


class ErrorMessageTests(SimpleTestCase):
    def _error(self, url: str) -> str:
        with self.assertRaises(ImproperlyConfigured) as caught:
            database_config(url, SQLITE_FILE)
        # Auch die Ausnahmekette darf die URL nicht mitführen.
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        message = str(caught.exception)
        self.assertIn("DATABASE_URL", message)
        for secret in ("konto-eins", "testwort", "example", "5433", "geheim"):
            self.assertNotIn(secret, message)
        return message

    def test_option_errors_name_only_the_key(self):
        cases = {
            "application_name=geheim": "application_name",
            "SSLMODE=require": "SSLMODE",
            "password=geheim&geheim2": "password",
            "sslmode=geheim": "sslmode",
            "sslmode=": "sslmode",
            "sslmode": "sslmode",
            "sslrootcert=": "sslrootcert",
            "sslrootcert=%20": "sslrootcert",
            "sslmode=require&sslmode=require": "sslmode",
            "connect_timeout=0": "connect_timeout",
            "connect_timeout=-1": "connect_timeout",
            "connect_timeout=1.5": "connect_timeout",
            "connect_timeout=geheim": "connect_timeout",
            "connect_timeout=%C2%B2": "connect_timeout",
            "connect_timeout=" + "9" * 5000: "connect_timeout",
        }
        for query, key in cases.items():
            with self.subTest(query=query[:40]):
                self.assertIn(key, self._error(f"{BASE}?{query}"))

    def test_unprintable_key_is_not_repeated(self):
        self._error(BASE + "?geheim%20wort%0a=1")

    def test_unencoded_special_characters_do_not_leak_the_password(self):
        for url in (
            "postgresql://konto-eins:geheim#wort@db.example.org/kikokon",
            "postgresql://konto-eins:geheim/wort@db.example.org/kikokon",
            "postgresql://konto-eins:12?geheim=wort@db.example.org/kikokon",
            "postgresql://konto-eins:12#geheim@db.example.org/kikokon",
            "postgresql://konto-eins:geheim[wort@db.example.org/kikokon",
            "postgresql://konto-eins:geheim\u2100@db.example.org/kikokon",
            "postgresql://konto-eins:testwort@db.example.org:geheim/kikokon",
            BASE + "?sslrootcert=/etc/geheim#wort",
        ):
            with self.subTest(url=url):
                self._error(url)

    def test_wrong_scheme_does_not_silently_use_sqlite(self):
        for url in ("mysql://konto-eins:testwort@db.example.org/x", "postgresql:/geheim", "POSTGRESQL://geheim", "geheim"):
            with self.subTest(url=url):
                self._error(url)


class SettingsTests(SimpleTestCase):
    def _run(self, url: str):
        with tempfile.TemporaryDirectory() as data_dir:
            env = {**os.environ, "KIKOKON_PROFILE": "entwicklung", "KIKOKON_DATA_DIR": data_dir, "DATABASE_URL": url}
            env.pop("KIKOKON_CONFIG_FILE", None)
            code = "import json; from config.settings import DATABASES; print(json.dumps(DATABASES, default=str))"
            return subprocess.run(
                [sys.executable, "-c", code], cwd=BACKEND_DIR, env=env,
                capture_output=True, text=True, encoding="utf-8", timeout=120,
            )

    def test_settings_use_the_parsed_url(self):
        result = self._run(BASE.replace("testwort", "test%40wort") + "?sslmode=require")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout)["default"], _postgres(PASSWORD="test@wort", OPTIONS={"sslmode": "require"}),
        )

    def test_unknown_option_is_reported_without_credentials(self):
        result = self._run(BASE + "?unbekannt=geheim")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unbekannt", result.stderr)
        for secret in ("konto-eins", "testwort", "db.example.org", "geheim"):
            self.assertNotIn(secret, result.stderr)


@unittest.skipUnless(shutil.which("sh"), "Keine POSIX-Shell vorhanden")
class EntrypointTests(SimpleTestCase):
    """Der Start legt nur dann eine SQLite-Sicherung an, wenn die Datenbank-Art feststeht."""

    def _run(self, url: str):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            (data / "backups").mkdir(parents=True)
            (data / "db.sqlite3").write_text("alt", encoding="utf-8")
            for number in range(8):
                (data / "backups" / f"db_2000010{number}_000000.sqlite3").touch()
            # Ersetzt nur manage.py: Die Datenbank-Art kommt aus den echten Einstellungen.
            (root / "python").write_text(
                '#!/bin/sh\nif [ "$1" = "manage.py" ]; then echo "manage $2"; exit 1; fi\nexec "$REAL_PYTHON" "$@"\n',
                encoding="utf-8", newline="\n",
            )
            (root / "python").chmod(0o755)
            source = (BACKEND_DIR / "entrypoint.sh").read_text(encoding="utf-8")
            script = root / "entrypoint.sh"
            script.write_text(source.replace("/app/data", data.as_posix()), encoding="utf-8", newline="\n")
            env = {
                **os.environ, "PATH": f"{root}{os.pathsep}{os.environ['PATH']}", "REAL_PYTHON": sys.executable,
                "KIKOKON_PROFILE": "entwicklung", "KIKOKON_DATA_DIR": str(data), "DATABASE_URL": url,
            }
            env.pop("KIKOKON_CONFIG_FILE", None)
            result = subprocess.run(
                [shutil.which("sh"), script.as_posix()], cwd=BACKEND_DIR, env=env,
                capture_output=True, text=True, encoding="utf-8", timeout=120,
            )
            return result, sorted(path.name for path in (data / "backups").iterdir())

    def test_invalid_url_stops_before_backup_and_migration(self):
        result, backups = self._run(BASE + "?unbekannt=geheim")
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(backups), 8, output)
        self.assertTrue(all(name.startswith("db_2000") for name in backups))
        self.assertNotIn("manage migrate", output)
        self.assertIn("unbekannt", output)
        for secret in ("konto-eins", "testwort", "db.example.org", "geheim"):
            self.assertNotIn(secret, output)

    def test_sqlite_still_gets_a_backup(self):
        result, backups = self._run("")
        self.assertIn("manage migrate", result.stdout, result.stderr)
        self.assertEqual(len(backups), 7)
        self.assertFalse(backups[-1].startswith("db_2000"))

    def test_postgresql_with_options_gets_no_sqlite_backup(self):
        result, backups = self._run(BASE + "?sslmode=require")
        self.assertIn("manage migrate", result.stdout, result.stderr)
        self.assertIn("PostgreSQL aktiv", result.stdout)
        self.assertEqual(len(backups), 8)
