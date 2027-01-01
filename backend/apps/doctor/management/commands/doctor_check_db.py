"""Lesende Betriebsdiagnose gemäß contracts/doctor/check-output.example.json."""
import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.db import Error, connection
from django.db.migrations.exceptions import InconsistentMigrationHistory, NodeNotFoundError
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from apps.ai_assistant import automation_overview, router, verify_runs
from apps.ai_assistant.worker_service import WorkerService, is_agent_reachable
from apps.git_server.config import git_server_config
from apps.projects import secret_box, services_apex, services_container


def point(id, message, level="ok", step=None, anchor=None):
    result = {"id": id, "stufe": level, "meldung": message}
    if step:
        result.update(naechster_schritt=step, runbook=anchor)
    return result


def database_reachable():
    # SQLite würde beim ersten Verbindungsaufbau eine fehlende Datei anlegen.
    if connection.vendor == "sqlite":
        name = connection.settings_dict["NAME"]
        if not connection.creation.is_in_memory_db(name) and not Path(name).is_file():
            return False
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            return cursor.fetchone() == (1,)
    except Error:
        return False


def migrations():
    try:
        executor = MigrationExecutor(connection)
        count = len(executor.migration_plan(executor.loader.graph.leaf_nodes()))
    except (Error, InconsistentMigrationHistory, NodeNotFoundError):
        return point("migrationen", "Migrationsstand nicht lesbar", "fehler", "Migrationen prüfen", "migrationen")
    if count:
        return point("migrationen", f"Offene Migrationen: {count}", "fehler", "Migrationen prüfen", "migrationen")
    return point("migrationen", "Schema ist aktuell")


def secrets_key():
    try:
        configured = secret_box.key_configured()
    except (UnicodeError, ValueError):
        configured = False
    if configured:
        return point("secrets_key", "ja")
    return point("secrets_key", "nein", "warnung", "Schlüsselkonfiguration prüfen", "konfiguration")


def worker_status():
    client = WorkerService()
    if client.is_off is True:
        return point("worker", "Worker absichtlich ausgeschaltet")
    try:
        status = client.get_status()
    except ValidationError:  # Adresse nicht (mehr) freigegeben
        status = {}
    if is_agent_reachable(status):
        return point("worker", "Worker-Agent erreichbar")
    if status.get("token_rejected"):
        # Ein älterer Doctor verwirft bei einem unbekannten Text den ganzen Bericht. Den Grund nennt ein eigenes Feld.
        return {**point("worker", "Worker-Agent antwortet nicht", "warnung", "Worker-Agent prüfen", "backend"),
                "token_rejected": True}
    if status.get("host_reachable"):
        return point("worker", "Worker-Agent antwortet nicht", "warnung", "Worker-Agent prüfen", "backend")
    return point("worker", "Worker nicht erreichbar", "nicht_pruefbar", "Worker-Konfiguration prüfen", "konfiguration")


def stale_runs():
    now = timezone.now()
    count = (
        automation_overview.stale_run_count(now)
        + router.stale_pending_runs(now).count()
        + verify_runs.stale_run_count(now)
        + services_container.stale_jobs(now).count()
        + services_apex.stale_jobs(now).count()
    )
    if count:
        return point("laeufe", f"Hängende Läufe: {count}", "warnung", "Läufe prüfen", "backend")
    return point("laeufe", "Keine hängenden Läufe")


def orphaned_locks():
    count = services_container.orphaned_locks(timezone.now()).count()
    if count:
        return point("sperren", f"Verwaiste Migrationssperren: {count}", "warnung", "Sperren prüfen", "migrationen")
    return point("sperren", "Keine verwaisten Migrationssperren")


def git_server():
    """Texte aus contracts/doctor/git-server.json. Ohne GIT_SERVER gilt Forgejo, auch wenn es nicht eingerichtet ist."""
    config = git_server_config()
    if config.blocking_error:
        return point("git_server", config.blocking_error, "fehler", "Git-Server-Einstellung prüfen", "konfiguration")
    return point("git_server", f"Git-Server: {config.server}")


def checks():
    reachable = database_reachable()
    if reachable:
        yield point("datenbank", "Datenbank antwortet")
        yield migrations()
    else:
        yield point("datenbank", "Datenbank antwortet nicht", "fehler", "Verbindung prüfen", "datenbank")
        yield point("migrationen", "Datenbank antwortet nicht", "nicht_pruefbar", "Verbindung prüfen", "datenbank")
    yield secrets_key()
    for id, check in (("worker", worker_status), ("laeufe", stale_runs), ("sperren", orphaned_locks)):
        if reachable:
            try:
                yield check()
                continue
            except Error:
                pass
        yield point(id, "Datenbankabfrage fehlgeschlagen", "nicht_pruefbar", "Datenbank prüfen", "datenbank")


class Command(BaseCommand):
    help = "Prüft Datenbank, Migrationen, Schlüssel, Worker, Läufe, Sperren und Git-Server lesend."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", required=True)

    def handle(self, *args, **options):
        points = list(checks())
        token_rejected = any([p.pop("token_rejected", False) for p in points])
        levels = {p["stufe"] for p in points}
        for level, code in (("fehler", 2), ("warnung", 1), ("nicht_pruefbar", 3), ("ok", 0)):
            if level in levels:
                break
        report = {"version": 1, "stufe": level, "exit_code": code, "punkte": points}
        # Getrennt und ohne Einfluss auf Stufe und Exit-Code: Ältere doctor-Versionen verlangen genau sechs Punkte.
        report["zusatz"] = [git_server()]
        if token_rejected:
            report["worker_token_rejected"] = True
        self.stdout.write(json.dumps(report, ensure_ascii=False))
        if code:
            raise SystemExit(code)
