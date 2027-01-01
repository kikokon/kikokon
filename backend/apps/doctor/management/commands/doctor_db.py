"""Lesende Integritätsprüfung für kikokon doctor db check."""
import json
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import Error, connection


def sqlite_integrity():
    name = connection.settings_dict["NAME"]
    with ExitStack() as stack:
        if connection.creation.is_in_memory_db(name):
            cursor = stack.enter_context(connection.cursor())
        else:
            # mode=ro verhindert auch bei einem verschwundenen Pfad das Anlegen einer Datei.
            uri = Path(name).absolute().as_uri() + "?mode=ro"
            db = stack.enter_context(closing(sqlite3.connect(uri, uri=True)))
            cursor = db.cursor()
        cursor.execute("PRAGMA integrity_check")
        return cursor.fetchall() == [("ok",)]


def postgres_integrity():
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT pg_catalog.quote_ident(n.nspname) || '.' || pg_catalog.quote_ident(c.relname)
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE c.relkind = 'r' AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
        """)
        tables = cursor.fetchall()
        for (table,) in tables:
            # Die ganze Zeile erzwingt einen Tabellenzugriff. Nur das Aggregat verlässt den Server.
            cursor.execute(f"SELECT sum(pg_catalog.pg_column_size(t)) FROM ONLY {table} AS t")
        return True


def integrity_status():
    check = {"sqlite": sqlite_integrity, "postgresql": postgres_integrity}.get(connection.vendor)
    if check is None:
        return "nicht_pruefbar", 3
    try:
        return ("ok", 0) if check() else ("fehler", 2)
    except (Error, sqlite3.Error) as exc:
        # Nur bestätigte Korruption ist ein Befund. Verbindungs- und Rechtefehler verhindern die Prüfung.
        cause = exc.__cause__ or exc
        if getattr(cause, "sqlite_errorcode", None) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return "fehler", 2
        if getattr(cause, "sqlstate", None) in ("XX001", "XX002"):
            return "fehler", 2
        return "nicht_pruefbar", 3


class Command(BaseCommand):
    help = "Prüft die Datenbankintegrität lesend."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["check"])
        parser.add_argument("--json", action="store_true", required=True)

    def handle(self, *args, **options):
        level, code = integrity_status()
        self.stdout.write(json.dumps({"version": 1, "stufe": level, "exit_code": code}))
        if code:
            raise SystemExit(code)
