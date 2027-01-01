"""Öffentliche Betriebswerte für den Wächter."""
import sqlite3
from concurrent.futures import Future
from contextlib import closing
from datetime import timezone as dt_timezone
from pathlib import Path
from threading import Lock, Thread

from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.db.models import Prefetch
from django.utils import timezone

from apps.ai_assistant import worker_queue
from apps.ai_assistant.models import AgentExecutionRun, Worker
from apps.ai_assistant.worker_service import WorkerService, is_agent_reachable, is_cli_worker_enabled
from apps.doctor import api_errors
from apps.projects.models import Project


def _sqlite_ready():
    name = connection.settings_dict["NAME"]
    if connection.creation.is_in_memory_db(name):
        connection.ensure_connection()
        with closing(connection.connection.cursor()) as cursor:
            cursor.execute("SELECT 1")
            return cursor.fetchone() == (1,)
    # Auch bei fehlender Datei darf die Prüfung keine leere Datenbank anlegen.
    uri = Path(name).absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
        # SELECT 1 allein liest bei SQLite keine Datenbankseite.
        db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        return True


_probe_lock = Lock()
_pending_probe = None
_oldest_run_lock = Lock()
_pending_oldest_run = None
_worker_lock = Lock()
_pending_worker = None

WORKER_COUNTS = ("workers_configured", "workers_reachable", "workers_sleeping", "workers_token_rejected")
NO_WORKERS = ([], set(), set())

_OLDEST_RUN_SQL = (
    f'SELECT MIN("started_at") FROM "{AgentExecutionRun._meta.db_table}" '
    "WHERE \"status\" = 'PENDING' AND \"started_at\" IS NOT NULL"
)


def _postgres_params():
    params = dict(connection.get_connection_params())
    params["connect_timeout"] = 2
    params["options"] = f"{params.get('options', '')} -c statement_timeout=500"
    params["autocommit"] = True
    return params


def _check_postgres(params, result):
    reachable = False
    try:
        import psycopg

        with psycopg.connect(**params) as db:
            reachable = db.execute("SELECT 1").fetchone() == (1,)
    except Exception:
        reachable = False
    finally:
        result.set_result(reachable)


def _postgres_ready():
    global _pending_probe
    # DNS und Netzstörungen können die Treiberlimits überschreiten. Pro Prozess
    # höchstens eine laufende Prüfung, auch wenn deren Aufrufer schon abgebrochen haben.
    with _probe_lock:
        if _pending_probe is None or _pending_probe.done():
            params = _postgres_params()
            probe = Future()
            Thread(target=_check_postgres, args=(params, probe), daemon=True).start()
            _pending_probe = probe
        probe = _pending_probe
    return probe.result(timeout=1)


def _query_postgres_oldest_run(params, result):
    started = None
    try:
        import psycopg

        with psycopg.connect(**params) as db:
            row = db.execute(_OLDEST_RUN_SQL).fetchone()
            started = row[0] if row else None
    except Exception:
        started = None
    finally:
        result.set_result(started)


def _has_pending_oldest_run():
    with _oldest_run_lock:
        return _pending_oldest_run is not None and not _pending_oldest_run.done()


def _postgres_oldest_run(db_ready=None):
    global _pending_oldest_run
    if db_ready is False:
        return None
    # Läuft bereits eine hängende Abfrage in diesem Prozess, keine zweite Prüfung
    # und keine weitere Verbindung starten.
    with _oldest_run_lock:
        probe = _pending_oldest_run if _pending_oldest_run is not None and not _pending_oldest_run.done() else None
    if probe is None:
        if db_ready is None and not database_ready():
            return None
        with _oldest_run_lock:
            if _pending_oldest_run is None or _pending_oldest_run.done():
                params = _postgres_params()
                probe = Future()
                Thread(target=_query_postgres_oldest_run, args=(params, probe), daemon=True).start()
                _pending_oldest_run = probe
            probe = _pending_oldest_run
    try:
        return probe.result(timeout=1)
    except TimeoutError:
        return None


def _worker_states() -> tuple:
    """Alle Worker, der erste wie in WorkerService zuerst, und ihre offene Arbeit (siehe worker_queue.open_work).

    Nur der gespeicherte Stand: Eigene Anfragen an jeden Worker würden die Antwort verlängern.
    """
    workers = list(
        Worker.objects.only("always_on", "operating_state", "reachable", "capabilities", "status_checked_at",
                            "access_state", "token_rejected", "agents", "name", "address", "token_enc")
        .prefetch_related(Prefetch("projects", Project.objects.only("pk")))
    )
    if not workers:
        return NO_WORKERS
    return workers, *worker_queue.open_work(workers)


def _worker_counts(states, online) -> dict[str, int | None]:
    """Nicht genannt sind nur ausgefallene Worker: eingerichtet minus erreichbar minus schlafend."""
    if states is None:
        return dict.fromkeys(WORKER_COUNTS)
    workers, needed, choices = states
    reachable = {worker.pk: worker.reachable for worker in workers if not worker.is_off}
    if isinstance(online, bool) and workers and not workers[0].is_off:
        reachable[workers[0].pk] = online  # eben gemessen, neuer als der gespeicherte Stand
    # KIKokon kann sie nicht ansprechen, egal was sie zuletzt gemeldet haben (TW-806).
    disturbed = {worker.pk for worker in workers if not worker.is_off and worker.config_problem}
    up = {pk for pk, state in reachable.items() if state} - disturbed
    # Ein wartender Lauf ohne Zuordnung braucht nur einen passenden Worker. Antwortet keiner, fehlen alle passenden.
    needed = needed.union(*(suitable for suitable in choices if not suitable & up))
    missing = sum(
        worker.pk in disturbed or not reachable[worker.pk] and (
            worker.pk in needed or worker.token_rejected or (worker.always_on and reachable[worker.pk] is False))
        for worker in workers if not worker.is_off
    )
    rejected = sum(worker.rejects_token for worker in workers if not worker.is_off)
    return dict(zip(WORKER_COUNTS, (len(workers), len(up), len(workers) - len(up) - missing, rejected)))


def _probe_worker_online(states=None) -> bool | str | None:
    try:
        client = WorkerService()
        if client.is_off is True:
            return "disabled"  # absichtlich ausgeschaltet, kein Ausfall
        if client.always_on is True:
            # Der Hintergrundtakt fragt ihn jede Minute ab. Hier reicht die Zeit für seine längere Grenze nicht.
            return client.worker.answers
        status = client.get_status(timeout=0.25)
        first = states[0][0] if states and states[0] else None
        if first and first.pk == client.worker_id:
            first.token_rejected = bool(status.get("token_rejected"))  # eben gemessen wie die Erreichbarkeit
        return is_agent_reachable(status)
    except ValidationError:
        return False


class _WorkerProbe(Future):
    # Stand aller Worker. Er liegt schon vor, während der erste Worker noch befragt wird.
    states = None


def _check_postgres_worker(result):
    online = None
    try:
        try:
            result.states = _worker_states()
        except Exception:
            result.states = None
        online = _probe_worker_online(result.states)
    except Exception:
        online = None
    finally:
        try:
            connections.close_all()
        except Exception:
            pass
        result.set_result(online)


def _has_pending_worker():
    with _worker_lock:
        return _pending_worker is not None and not _pending_worker.done()


def _postgres_worker_values(db_ready=None):
    global _pending_worker
    if db_ready is False:
        return None, None
    started = False
    # Läuft bereits eine hängende Prüfung in diesem Prozess, keine zweite Prüfung
    # und keine weitere Verbindung starten.
    with _worker_lock:
        probe = _pending_worker if _pending_worker is not None and not _pending_worker.done() else None
    if probe is None:
        if db_ready is None and not database_ready():
            return None, None
        with _worker_lock:
            if _pending_worker is None or _pending_worker.done():
                probe = _WorkerProbe()
                Thread(target=_check_postgres_worker, args=(probe,), daemon=True).start()
                _pending_worker = probe
                started = True
            probe = _pending_worker
    try:
        return probe.result(timeout=1), probe.states
    except TimeoutError:
        # Der Stand einer schon länger hängenden Prüfung ist veraltet und gilt als unbekannt.
        return None, probe.states if started else None


def _sqlite_worker_values():
    states = online = None
    try:
        # Die Prüfung hat ein kurzes Zeitlimit, eine gesperrte Datei hält die Abfrage deshalb nicht auf.
        if database_ready():
            states = _worker_states()
    except Exception:
        states = None
    try:
        online = _probe_worker_online(states)
    except Exception:
        online = None
    return online, states


def database_ready():
    try:
        if connection.vendor == "sqlite":
            return _sqlite_ready()
        if connection.vendor == "postgresql":
            return _postgres_ready()
    except Exception:
        # Keine Treiberfehler oder Verbindungsdaten in der öffentlichen Antwort.
        return False
    return False


def _worker_values(db_ready=None):
    """(worker_online, Stand aller Worker) aus einer gemeinsamen Prüfung."""
    if not is_cli_worker_enabled():
        return "disabled", NO_WORKERS
    if connection.vendor == "postgresql":
        return _postgres_worker_values(db_ready=db_ready)
    return _sqlite_worker_values()


def worker_online(db_ready=None):
    return _worker_values(db_ready=db_ready)[0]


def worker_values(db_ready=None):
    online, states = _worker_values(db_ready=db_ready)
    return {"worker_online": online, **_worker_counts(states, online)}


def _age_seconds(started):
    if started is None:
        return None
    now = timezone.now()
    if timezone.is_aware(now) and timezone.is_naive(started):
        started = timezone.make_aware(started, dt_timezone.utc)
    return max(0, int((now - started).total_seconds()))


def oldest_run_age_seconds(db_ready=None):
    if connection.vendor == "postgresql":
        started = _postgres_oldest_run(db_ready=db_ready)
    else:
        if not database_ready():
            return None
        started = (
            AgentExecutionRun.objects.filter(status="PENDING", started_at__isnull=False)
            .order_by("started_at")
            .values_list("started_at", flat=True)
            .first()
        )
    return _age_seconds(started)


def _postgres_operations_db_ready():
    try:
        worker_needs_db = is_cli_worker_enabled() and not _has_pending_worker()
    except Exception:
        worker_needs_db = False
    if not worker_needs_db and _has_pending_oldest_run():
        return None
    return database_ready()


def operations():
    db_ready = _postgres_operations_db_ready() if connection.vendor == "postgresql" else None
    try:
        result = worker_values(db_ready=db_ready)
    except Exception:
        result = dict.fromkeys(("worker_online", *WORKER_COUNTS))
    for key, read in (
        ("oldest_run_age_seconds", lambda: oldest_run_age_seconds(db_ready=db_ready)),
        ("api_error_rate", api_errors.rate),
    ):
        try:
            result[key] = read()
        except Exception:
            # Einzelne Quellen dürfen weder den Health-Check blockieren noch Fehlerdetails preisgeben.
            result[key] = None
    return result
