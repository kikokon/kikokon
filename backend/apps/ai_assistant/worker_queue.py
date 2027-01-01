"""Dauerhafte FIFO-Warteschlange für Worker-CLI-Läufe."""
import json
import logging
import time
from contextlib import contextmanager
from datetime import timedelta
from functools import wraps
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import DatabaseError, InterfaceError, OperationalError, connection, transaction
from django.db.models import Case, Exists, F, OuterRef, Q, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.crypto import salted_hmac
from ninja.errors import HttpError

from apps.projects import secret_box
from apps.system_settings.models import SystemSettings

from . import worker_access, worker_selection
from .models import AgentExecutionRun, TaskWorkerBinding, Worker, WorkerQueueEntry
from .models_workers import WorkerDirectRun, WorkerRepoSetup
from .sandbox_service import worker_for_worktree
from .worker_service import (
    JOB_POLL_SECONDS, START_OPEN_SINCE, START_TRACKED, START_UNREADABLE, TOKEN_REJECTED_MESSAGE, WorkerService,
    worker_repo_path, worker_start_block_reason, worker_state_write,
)

logger = logging.getLogger(__name__)

# Reserve für Wecken, Start und Abholen des Ergebnisses.
DIRECT_RUN_GRACE_SECONDS = 600
CONCEPT_TIMEOUT_SECONDS = 600
# So oft wird das Speichern eines gesendeten Jobs versucht, im Abstand von JOB_POLL_SECONDS.
OPEN_JOB_STORE_ATTEMPTS = 120


def _sqlite_locked(exc):
    message = str(exc).lower().partition(":")[0]
    return message in {"database is locked", "database table is locked", "database schema is locked"}


def _run_transaction(operation, *, before=None):
    """Wiederholt nur eigene, zurückgerollte SQLite-Transaktionen."""
    retry = connection.vendor == "sqlite" and not connection.in_atomic_block and connection.get_autocommit()
    committed = False

    def mark_committed():
        nonlocal committed
        committed = True

    for attempt in range(5):
        try:
            if before is not None and not before():
                return
            with transaction.atomic():
                # Vor den Start-Callbacks registrieren. Ein Fehler nach dem Commit
                # darf weder den Lauf noch die Übergabe erneut auslösen.
                if retry:
                    transaction.on_commit(mark_committed)
                return operation()
        except OperationalError as exc:
            if not retry or committed or connection.in_atomic_block or not _sqlite_locked(exc):
                raise
            if attempt == 4:
                raise HttpError(503, "Die Datenbank ist gesperrt. Bitte den KI-Lauf später erneut starten.") from exc
            time.sleep(0.01 * (attempt + 1))


def queue_transaction(operation):
    @wraps(operation)
    def run(*args, **kwargs):
        return _run_transaction(lambda: operation(*args, **kwargs))

    return run


def is_storage_error(exc):
    """Vorübergehende Störung der Datenbank. Sie sagt nichts über das Ergebnis eines Laufs aus."""
    if isinstance(exc, HttpError):  # So meldet _run_transaction eine Sperre nach dem letzten Versuch.
        exc = exc.__cause__
    return isinstance(exc, (OperationalError, InterfaceError))


def store_open_job(operation):
    """Speichert einen gesendeten Job auch über eine längere Datenbankstörung hinweg.

    Der Auftrag kann schon laufen. Ein Fehler beim Speichern darf den Lauf deshalb nie abschließen.
    """
    for attempt in range(OPEN_JOB_STORE_ATTEMPTS):
        if attempt:
            time.sleep(JOB_POLL_SECONDS)
        try:
            _run_transaction(operation)
            return
        except (DatabaseError, HttpError) as exc:
            logger.warning("Offener Job nicht gespeichert (%s).", type(exc).__name__)
            if not connection.in_atomic_block:
                connection.close_if_unusable_or_obsolete()


def _key(run_id):
    # Eigener Schlüssel je Lauf, auch bei Installationen ohne separate Zugangsdaten-Datei.
    return salted_hmac("ai_assistant.worker_queue", str(run_id), algorithm="sha256").digest()


@queue_transaction
def bind_task(task, worker, *, run=None):
    if task is None or worker is None:
        return
    from . import worker_bindings

    lock_queue()
    _, created = TaskWorkerBinding.objects.get_or_create(
        task=task, defaults={
            "worker": worker, "source_run": run, "repo_path": lambda: worker_bindings.repo_for(worker, task),
        },
    )
    if not created:
        worker_bindings.invalidate(task.pk)


def task_starting(run, *, bound=False):
    """Hält ein anderer Lauf den Task? Ist er schon gebunden, gilt das nur, bis der Worker dessen Start bestätigt.

    Nur begonnene Läufe zählen. Wartende und zugeteilte blockieren sich deshalb nicht gegenseitig.
    """
    others = AgentExecutionRun.objects.filter(
        task_id=run.task_id, status="PENDING", started_at__isnull=False,
    ).exclude(pk=run.pk)
    if bound:
        others = others.filter(
            Q(worker_job_id="") | Q(resume_context__has_key=START_OPEN_SINCE), queue_entry__isnull=False,
        )
    return others.exists()


def enqueue(run, *, project_id, cli, worker=None, args=None, kwargs=None):
    worker = worker or worker_for_worktree(run.task)
    encrypted = None
    if args is not None:
        payload = json.dumps([args, kwargs], default=str).encode()
        encrypted = secret_box.encrypt_bytes(payload, key=_key(run.pk))
    entry = WorkerQueueEntry.objects.create(
        run=run, project_id=project_id, worker=worker, worker_bound=worker is not None,
        required_capability=worker_selection.required_capability(cli, run.task),
        start_parameters_enc=encrypted,
    )
    dispatch()
    return entry


def start_parameters(entry):
    payload = secret_box.decrypt_bytes(entry.start_parameters_enc, key=_key(entry.run_id))
    args, kwargs = json.loads(payload)
    if args[0]:
        args[0] = UUID(args[0])
    if kwargs.get("project_id"):
        kwargs["project_id"] = UUID(kwargs["project_id"])
    return args, kwargs


def recover_context(run):
    """Ergänzt die Angaben, die der Abschluss braucht, aus den Startangaben. Gegenstück zu ctx in _run_worker_async."""
    from apps.projects.models_applications import task_repo

    from .freshness import has_freshness_check
    from .router import is_implementation_run, uses_task_worktree

    context = dict(run.resume_context)
    if "post_process" in context:
        return context  # Der Start hat schon alles gespeichert.
    task = run.task
    context["task_id"] = str(task.pk) if task else None
    try:
        args, kwargs = start_parameters(run.queue_entry)
        (_, cli, prompt, timeout_sec, _, use_repo, use_worktree, _, repo, actor, post_process, read_only) = args
    except (ValueError, TypeError, IndexError, secret_box.SecretDecryptError):
        context[START_UNREADABLE] = True
        return context
    # Ohne Worktree hätte der Start den Auftrag nicht gesendet.
    in_worktree = bool(
        (task and repo and kwargs.get("require_existing_worktree"))
        or uses_task_worktree(task, use_repo, use_worktree, repo)
    )
    recovered = {
        "cli": cli,
        "timeout_sec": int(timeout_sec or 0),
        "post_process": post_process,
        "actor": actor or "",
        "repo_override": task_repo(task)[1] if task and use_repo and run.worker_id else repo,
        "implementation": has_freshness_check(prompt),
        "write_run": in_worktree and not read_only and not post_process,
        "implementation_run": is_implementation_run(
            task, use_repo=use_repo, use_worktree=use_worktree, repo=repo, post_process=post_process,
            read_only=read_only, sync_base=kwargs.get("sync_base"),
        ),
        "worktree_path": (run.worktree_path or "") if in_worktree else "",
    }
    if run.worker_id and use_repo:
        try:
            recovered["repo_path"] = worker_repo_path(run.worker, task, fallback=repo or "")
        except (ValueError, ValidationError):  # Dann bestimmt ihn der Abschluss selbst, soweit nötig.
            pass
        else:
            recovered["cwd"] = recovered["worktree_path"] or recovered["repo_path"]
    return {**recovered, **context}


def _schedule(entry):
    from . import router

    try:
        args, kwargs = start_parameters(entry)
    except (ValueError, TypeError, IndexError, secret_box.SecretDecryptError):
        reason = "Die Startangaben des wartenden KI-Laufs sind nicht lesbar."
        router._append_step(entry.run_id, "ERROR", "KI-Umsetzung nicht gestartet", reason,
                            status="FAILED", phase="", summary=reason)
        entry.delete()
        return False
    router.run_in_background(router._run_worker_async, entry.run_id, *args, **kwargs)
    return True


def lock_queue():
    # PostgreSQL sperrt die gemeinsame Einstellungszeile. SQLite braucht vor dem
    # ersten Lesen einen Schreibzugriff, da SELECT FOR UPDATE dort wirkungslos ist.
    if connection.vendor == "sqlite":
        SystemSettings.objects.filter(pk=1).update(worker_disconnected=F("worker_disconnected"))
    return SystemSettings.get_solo(for_update=True)


class WorkerStillInUse(ValueError):
    """Der Worker hat noch Arbeit und lässt sich nicht ausschalten."""


def active_work(worker):
    """Laufende oder gebundene Arbeit als Code und Text. worker_bindings.hold_reasons ergänzt, was sonst noch hält."""
    now = timezone.now()
    reasons = []
    owned = Q(worker=worker)
    if Worker.objects.values_list("pk", flat=True).first() == worker.pk:
        owned |= Q(worker__isnull=True)  # Wie bei der Platzbelegung zählen alte Läufe ohne Worker zum ersten.
    pending = AgentExecutionRun.objects.filter(status="PENDING")
    if pending.filter(owned).filter(worker_selection.OCCUPIED).exists():
        reasons.append(("RUNNING", "Auf dem Worker läuft oder startet noch ein KI-Lauf."))
    for entry in WorkerQueueEntry.objects.filter(
        state=WorkerQueueEntry.State.WAITING, run__status="PENDING",
    ).select_related("run__task").defer("start_parameters_enc"):
        resolve_binding(entry)
        if entry.worker_bound and entry.worker_id == worker.pk:
            reasons.append(("WAITING", "Ein an den Worker gebundener KI-Lauf wartet noch."))
            break
    if WorkerDirectRun.objects.filter(worker=worker, expires_at__gt=now).exists():
        reasons.append(("DIRECT_RUN", "Auf dem Worker läuft noch ein KI-Aufruf ohne Warteschlange."))
    if WorkerRepoSetup.objects.filter(
        worker=worker, status="RUNNING", started_at__gt=now - WorkerRepoSetup.TIMEOUT,
    ).exists():
        reasons.append(("REPO_SETUP", "Auf dem Worker wird gerade ein Repo angelegt."))
    return reasons


def _open_work(worker):
    """Der erste Grund, der das Ausschalten von Hand verhindert.

    Bindungen und liegen gebliebene Änderungen verhindern es nicht: Ausschalten löscht nichts, und mit nur
    einem Worker wäre es sonst fast nie möglich. Die Oberfläche nennt sie vor dem Ausschalten.
    """
    return next((text for _, text in active_work(worker)), "")


def state_fields(worker, state, *, automatic=False):
    fields = {"operating_state": state, "state_automatic": automatic, "state_changed_at": timezone.now()}
    if worker.is_off and state != Worker.OperatingState.OFF:
        # Der letzte Stand stammt aus der Zeit vor dem Ausschalten. Erst eine neue Abfrage zählt.
        fields.update(reachable=None, token_rejected=False, busy_until_next_status=False, started_at=timezone.now())
    return fields


@queue_transaction
def _change_state(worker_id, state):
    lock_queue()
    worker = Worker.objects.select_for_update().get(pk=worker_id)
    WorkerDirectRun.objects.filter(expires_at__lte=timezone.now()).delete()
    reason = _open_work(worker)
    if worker.operating_state == state:
        if worker.state_automatic:  # Ab jetzt gilt die Wahl von Hand.
            Worker.objects.filter(pk=worker_id).update(state_automatic=False)
        return
    if state == Worker.OperatingState.OFF and reason:
        raise WorkerStillInUse(f"{reason} Der Worker kann zuerst geleert werden und nimmt dann nichts Neues an.")
    Worker.objects.filter(pk=worker_id).update(**state_fields(worker, state))


def set_operating_state(worker_id, state):
    """Einziger Weg, den Betriebszustand von Hand zu ändern. Vergabe und Wechsel sehen sich unter derselben Sperre."""
    _change_state(worker_id, state)
    dispatch()


class DirectRun:
    """KI-Aufruf ohne Warteschlange auf dem Worker, der ihn annimmt."""

    def __init__(self, client, record=None):
        self.client = client
        self.record = record

    def release(self):
        if self.record is not None:
            with worker_state_write():
                WorkerDirectRun.objects.filter(pk=self.record.pk).delete()


def _direct_target(workers, client, *, cli, task, project, ai=False):
    current = next((worker for worker in workers if worker.pk == client.worker_id), None)
    if current is None:
        return None
    bound = client.explicit_worker is not None and worker_for_worktree(task) == current

    def usable(worker):
        # Nur KI-Aufrufe (mit `cli` oder `ai`) hängen an der Zugangsart (TW-820).
        return not (worker.access_refusal if cli or ai else worker.config_problem)

    open_for_run = current.accepts_run(bound=bound)
    if open_for_run and (usable(current) or client.explicit_worker is not None):
        return current  # Ein abgelehnter Worker nennt beim Aufruf seinen Grund.
    if client.explicit_worker is not None:
        raise worker_selection.WorkerClosed([current])
    assigned = worker_selection.assigned_workers(getattr(project, "pk", None), workers)
    allowed = [worker for worker in workers if not assigned or worker.pk in assigned]
    required = worker_selection.required_capability(cli, task) if cli else ""
    accepting = [
        worker for worker in allowed if worker.accepts_run() and usable(worker)
        and (not required or worker.status_checked_at is None or required in worker.capabilities)
    ]
    if not accepting:
        closed = [worker for worker in allowed if not worker.accepts_run() and usable(worker)]
        refused = [worker for worker in allowed if worker.accepts_run() and not usable(worker)]
        if not closed and refused:
            return refused[0]
        raise worker_selection.WorkerClosed(closed or [current], worker_selection.first_config_problem(refused))
    # sorted ist stabil: Unter gleich erreichbaren Workern gilt die eingestellte Reihenfolge.
    return sorted(accepting, key=lambda worker: worker.reachable is False)[0]


def claim_direct_run(client, **options):
    """Ein direkter Aufruf wartet nicht. Fehlt nur ein automatisch ausgeschalteter Worker, fordert er ihn an."""
    from . import worker_scaling

    try:
        return _claim_direct_run(client, **options)
    except worker_selection.WorkerClosed as exc:
        worker_scaling.request(exc.workers)
        raise


@queue_transaction
def _claim_direct_run(client, *, timeout_sec, cli="", task=None, project=None):
    """Prüft den Betriebszustand und vermerkt den Aufruf unter der Sperre der Platzvergabe."""
    from . import worker_bindings

    lock_queue()
    task_id = getattr(task, "pk", None)
    if worker_bindings.is_cleaning(task_id):
        raise HttpError(409, worker_bindings.CLEANING_MESSAGE)
    worker_bindings.invalidate(task_id)
    workers = list(Worker.objects.prefetch_related("projects"))
    target = _direct_target(workers, client, cli=cli, task=task, project=project)
    if target is None:
        return DirectRun(client)
    record = WorkerDirectRun.objects.create(
        worker=target, expires_at=timezone.now() + timedelta(seconds=timeout_sec + DIRECT_RUN_GRACE_SECONDS),
    )
    return DirectRun(client if target.pk == client.worker_id else WorkerService(target), record)


@queue_transaction
def _record_fixed_call(worker_id, timeout_sec):
    if not lock_queue().worker_scaling_enabled:
        return None
    worker = Worker.objects.filter(pk=worker_id).first()
    if worker is None or worker.is_off:
        if worker is not None and worker.state_automatic:
            raise worker_selection.WorkerClosed([worker])
        return None  # Von Hand ausgeschaltet: Der Aufruf scheitert selbst mit seiner Meldung.
    return WorkerDirectRun.objects.create(
        worker=worker, expires_at=timezone.now() + timedelta(seconds=timeout_sec + DIRECT_RUN_GRACE_SECONDS),
    )


@contextmanager
def hold_worker(client, *, timeout_sec):
    """Hält den festen Worker eines Aufrufs an, solange er läuft (TW-768). Ohne Skalieren ändert sich nichts."""
    from . import worker_scaling

    record = None
    if SystemSettings.objects.filter(pk=1, worker_scaling_enabled=True).exists():
        try:
            record = _record_fixed_call(client.worker_id, timeout_sec)
        except worker_selection.WorkerClosed as exc:
            worker_scaling.request(exc.workers)
            raise worker_selection.SpecialWorkerError(
                f"{exc.workers[0].closed_note()}. Bitte in einigen Minuten erneut versuchen.", sleeping=True,
            ) from None
    try:
        yield
    finally:
        DirectRun(client, record).release()


def worker_for_new_run(project=None, *, start=False, ai=False):
    """Ersatz für den ersten Worker, falls er nichts Neues annimmt. None lässt die bisherige Wahl bestehen.

    `start`: Der Aufrufer will jetzt arbeiten, nicht nur anzeigen. Ein automatisch ausgeschalteter Worker startet dafür.
    Ein Worker mit gesperrter Adresse oder unlesbarem Token zählt immer wie ein geschlossener (TW-806).
    `ai`: Es folgt ein KI-Lauf. Ein abgelehnter Worker zählt dann wie ein geschlossener (TW-820).
    """
    from . import worker_scaling

    workers = list(Worker.objects.prefetch_related("projects"))
    if not workers or (workers[0].accepts_run() and not (
        workers[0].access_refusal if ai else workers[0].config_problem
    )):
        return None
    try:
        return _direct_target(workers, WorkerService(), cli="", task=None, project=project, ai=ai)
    except worker_selection.WorkerClosed as exc:
        if start:
            worker_scaling.request(exc.workers)
        raise


def resolve_binding(entry):
    """Berücksichtigt auch die Bindung eines inzwischen gestarteten Vorgängers."""
    if not entry.run.task_id or entry.worker_bound:
        return False
    bound = worker_for_worktree(entry.run.task)
    if not bound:
        return False
    entry.worker = bound
    entry.worker_bound = True
    return True


def retry_constraints(run, now, checked, capacity):
    """Berücksichtigt die Sperrfrist nach einem abgewiesenen Start oder Weckversuch."""
    from . import router

    last_status = checked.get(run.worker_id)
    if (
        run.resume_context.get("retry_busy") and run.poll_heartbeat_at
        and run.poll_heartbeat_at > now - timedelta(seconds=JOB_POLL_SECONDS)
        and (not last_status or last_status <= run.poll_heartbeat_at)
    ):
        capacity[run.worker_id] = 0
    return bool(
        run.resume_context.get("wake_attempted") and run.poll_heartbeat_at
        and run.poll_heartbeat_at > now - timedelta(seconds=router.RESUME_AFTER_SECONDS)
    )


def open_work(workers):
    """(Worker mit eigener offener Arbeit, je wartendem Lauf ohne Zuordnung die passenden Worker), jeweils als IDs.

    Nur lesend, ohne Netz und mit fester Zahl an Abfragen, weil der öffentliche Health-Aufruf dies nutzt.
    Läufe, die _dispatch absichtlich zurückhält, zählen nicht.
    """
    own = set(
        AgentExecutionRun.objects.filter(worker_selection.OCCUPIED, status="PENDING", worker__isnull=False)
        .values_list("worker_id", flat=True)
    )
    choices = set()
    if worker_start_block_reason():
        return own, choices
    predecessor = AgentExecutionRun.objects.filter(
        task_id=OuterRef("run__task_id"), status="PENDING", started_at__isnull=False,
    ).exclude(pk=OuterRef("run_id"))
    waiting = (
        WorkerQueueEntry.objects.filter(
            state=WorkerQueueEntry.State.WAITING, run__status="PENDING", run__worker_job_id="",
        )
        .exclude(run__task__worker_binding__cleanup_until__gt=timezone.now())
        .exclude(Exists(predecessor), worker__isnull=True)
    )
    for entry in waiting.select_related("run__task").only(
        "project_id", "worker_id", "worker_bound", "required_capability", "run__task__task_kind",
    ):
        if entry.worker_id:
            own.add(entry.worker_id)
        else:
            choices.add(frozenset(
                worker.pk for worker in worker_selection.compatible_workers(entry, workers)
                if worker_selection.accepts_entry(worker, entry)
            ))
    return own, choices


def _hold(entry, reason, now):
    if entry.held_at is None or entry.held_at < now - timedelta(minutes=1):
        entry.held_at = now
        entry.save(update_fields=["held_at"])
    if reason != entry.run.summary:
        AgentExecutionRun.objects.filter(pk=entry.run_id).update(summary=reason)


def _dispatch():
    from . import router, worker_bindings, worker_repair

    settings = lock_queue()
    now = timezone.now()
    entries = WorkerQueueEntry.objects.all()
    entries.exclude(run__status="PENDING").delete()
    pending = entries.filter(run__status="PENDING")
    # Ohne Startparameter kann nur der wartende Aufrufer den Konzeptlauf starten.
    # Auch eine bereits erfolgte Zuteilung darf einen verwaisten Lauf nicht wiederbeleben.
    orphaned = pending.filter(
        run__verify_run__isnull=True,
        start_parameters_enc__isnull=True, run__started_at__isnull=True, run__worker_job_id="",
    ).alias(last_seen=Coalesce("run__poll_heartbeat_at", "arrived_at")).filter(
        last_seen__lte=now - timedelta(seconds=2 * router.RESUME_AFTER_SECONDS),
    )
    for entry in orphaned.select_related("run"):
        if router.interrupt_run(entry.run, now, 2 * router.RESUME_AFTER_SECONDS // 60):
            entry.delete()
    worker_repair.requeue(
        pending.filter(state=WorkerQueueEntry.State.ASSIGNED),
        now - timedelta(seconds=router.RESUME_AFTER_SECONDS),
    )
    waiting = pending.filter(state=WorkerQueueEntry.State.WAITING, run__worker_job_id="")
    cutoff = now - timedelta(minutes=router.CLI_QUEUE_MAX_WAIT_MINUTES)
    workers = list(Worker.objects.prefetch_related("projects"))
    checked = {worker.pk: worker.status_checked_at for worker in workers}
    capacity = worker_selection.free_slots(workers)
    cleaning = worker_bindings.cleaning_tasks()
    for entry in waiting.select_related("run__task", "run__verify_run").defer("start_parameters_enc"):
        run = entry.run
        if run.task_id in cleaning:
            continue  # Startet nach dem Aufräumen, sonst verschwände der Worktree unter dem Lauf.
        if run.task_id:
            if resolve_binding(entry):
                entry.save(update_fields=["worker", "worker_bound"])
            if task_starting(run, bound=entry.worker_bound):
                continue
        if reason := worker_selection.held_reason(entry, workers):
            _hold(entry, reason, now)
            continue
        waiting_since = max(entry.arrived_at, entry.held_at or entry.arrived_at)
        if waiting_since <= cutoff and not entry.worker_bound and not run.resume_context.get("capability_wait"):
            router.interrupt_run(run, now, router.CLI_QUEUE_MAX_WAIT_MINUTES)
            entry.delete()
            continue
        if settings.worker_disconnected:
            continue
        wake_pause = retry_constraints(run, now, checked, capacity)
        if workers:
            worker = worker_selection.select_worker(entry, workers, capacity, wake_pause=wake_pause)
            if worker is None:
                if entry.worker_bound:
                    bound = next((w for w in workers if w.pk == entry.worker_id), None)
                    if bound and bound.reachable is False and not run.resume_context.get("capability_wait"):
                        reason = f"Wartet auf den gebundenen Worker {bound.name}. " + (
                            TOKEN_REJECTED_MESSAGE if bound.token_rejected else "Er ist nicht erreichbar."
                        )
                        if reason != run.summary:
                            AgentExecutionRun.objects.filter(pk=run.pk).update(summary=reason)
                continue
            worker_id = worker.pk
        else:
            # Einzel-Worker aus SystemSettings vor der Übernahme in die Worker-Tabelle.
            if entry.worker_id or capacity[None] <= 0:
                continue
            worker_id = None
        claimed = AgentExecutionRun.objects.filter(pk=run.pk, status="PENDING", started_at__isnull=True).update(
            worker_id=worker_id, poll_heartbeat_at=now, **({"summary": ASSIGNED_SUMMARY} if entry.held_at else {}),
        )
        if not claimed:
            continue
        entry.worker_id = worker_id
        entry.state = WorkerQueueEntry.State.ASSIGNED
        entry.save(update_fields=["worker", "state"])
        if hasattr(run, "verify_run"):
            from . import verify_runs

            verify_runs.run_in_background(verify_runs._execute, run.verify_run.pk)
        elif entry.start_parameters_enc is not None and not _schedule(entry):
            continue
        capacity[worker_id] -= 1


def dispatch():
    # Die Leerprüfung muss vor der Transaktion bleiben, damit der erste Zugriff schreibt.
    _run_transaction(_dispatch, before=WorkerQueueEntry.objects.exists)


# Schlüssel in resume_context: seit wann KIKokon den Worker eines gestarteten Jobs vergeblich weckt (TW-857).
JOB_WAKE_SINCE = "job_wake_since"
ASSIGNED_SUMMARY = "Wird im Hintergrund auf dem Worker ausgeführt…"


def defer_if_offline(run, result=None):
    """Der Agent kann zwischen Statusabfrage und Worktree-Zugriff ausfallen. `result`: Antwort des Worktree-Diensts."""
    if (run.worker_id and hasattr(run, "queue_entry")
            and Worker.objects.filter(pk=run.worker_id, reachable=False).exists()):
        return defer_busy(run.pk, reason="Worker nicht erreichbar. Lauf wartet.", offline=True,
                          wake_attempted=bool((result or {}).get("wake_attempted")))
    return False


@transaction.atomic
def defer_busy(run_id, *, reason="", offline=False, wake_attempted=False):
    """Ein abgewiesener Job gibt den Thread frei und behält seinen Platz in der FIFO-Reihenfolge."""
    lock_queue()
    run = AgentExecutionRun.objects.get(pk=run_id)
    entries = WorkerQueueEntry.objects.filter(
        run_id=run_id, run__status="PENDING", state=WorkerQueueEntry.State.ASSIGNED,
    )
    if run.worktree_path:
        changed = entries.update(state=WorkerQueueEntry.State.WAITING, worker_bound=True, worker_id=run.worker_id)
    else:
        changed = entries.update(
            state=WorkerQueueEntry.State.WAITING,
            worker=Case(When(worker_bound=True, then=F("worker")), default=None),
        )
    if changed:
        if run.worktree_path:
            bind_task(run.task, run.worker, run=run)
        context = {**run.resume_context, "retry_busy": True}
        context.pop(START_OPEN_SINCE, None)
        context.pop(START_TRACKED, None)
        context.pop(JOB_WAKE_SINCE, None)
        if reason:
            context.pop("wake_attempted", None)
            if wake_attempted:
                context["wake_attempted"] = True
            context["capability_wait"] = not offline
        if offline:
            Worker.objects.filter(pk=run.worker_id).update(reachable=False)
        AgentExecutionRun.objects.filter(pk=run_id, status="PENDING").update(
            phase="WARTET", started_at=None, poll_heartbeat_at=timezone.now(), worker_job_id="",
            resume_context=context, **({"summary": reason} if reason else {}),
        )
    return bool(changed)


def ready_for_start(run, client):
    """Vor der Worktree-Vorbereitung den tatsächlichen Status des zugeteilten Workers prüfen."""
    from . import worker_repair

    entry = run.queue_entry
    result = client.ensure_awake()
    status = result.get("status") or {}
    if result.get("wake_attempted"):
        worker_repair.record(
            run.pk, "Weckversuch", "Der Weckweg des Workers wurde aufgerufen.", observation="wake",
        )
    if not client.is_agent_reachable(status):
        detail = f": {TOKEN_REJECTED_MESSAGE}" if status.get("token_rejected") else " nicht erreichbar. Lauf wartet."
        defer_busy(run.pk, reason=f"Worker {client.worker.name}{detail}",
                   offline=True, wake_attempted=result.get("wake_attempted", False))
        return None
    if entry.required_capability != "verify" and (reason := worker_access.refusal(worker_access.access_state(status))):
        defer_busy(run.pk, reason=f"Worker {client.worker.name}: {reason}")
        return None
    missing = worker_selection.required_capabilities(entry).difference(status.get("capabilities") or [])
    if missing:
        defer_busy(run.pk, reason=f"Worker {client.worker.name} fehlt die Fähigkeit {', '.join(sorted(missing))}.")
        return None
    return status


def finish(run_id):
    deleted, _ = WorkerQueueEntry.objects.filter(run_id=run_id).exclude(run__status="PENDING").delete()
    if deleted or WorkerQueueEntry.objects.filter(run_id=run_id, state=WorkerQueueEntry.State.WAITING).exists():
        dispatch()


@queue_transaction
def _enqueue_concept(thread, cli, actor):
    from . import router

    lock_queue()
    run = AgentExecutionRun.objects.create(
        title=thread.title, triggered_by=actor, model_name=router.cli_model_name(cli),
        status="PENDING", phase="WARTET", poll_heartbeat_at=timezone.now(),
    )
    enqueue(run, project_id=thread.project_id, cli=cli, worker=getattr(thread, "repo_context_worker", None))
    return run


@queue_transaction
def start_assigned(run):
    from . import worker_bindings

    lock_queue()
    if run.task_id and task_starting(run, bound=run.queue_entry.worker_bound):
        # Beide waren schon zugeteilt. Dieser Lauf wartet, bis der Start des anderen geklärt ist.
        WorkerQueueEntry.objects.filter(run=run, state=WorkerQueueEntry.State.ASSIGNED).update(
            state=WorkerQueueEntry.State.WAITING,
        )
        return 0
    worker_bindings.invalidate(run.task_id)
    now = timezone.now()
    run.resume_context[START_TRACKED] = True
    return AgentExecutionRun.objects.filter(
        pk=run.pk, status="PENDING", started_at__isnull=True, queue_entry__state=WorkerQueueEntry.State.ASSIGNED,
    ).update(phase="LAEUFT", started_at=now, poll_heartbeat_at=now, resume_context=run.resume_context)


@queue_transaction
def note_start(run, job_id):
    """Merkt Job und Worker vor dem Senden vor. Danach hält jede Bereinigung den Platz, bis der Worker den Stand klärt.

    False: Der Lauf ist nicht mehr offen. Dann darf kein Auftrag hinausgehen.
    """
    now = timezone.now()
    run.resume_context[START_OPEN_SINCE] = now.isoformat()
    return bool(AgentExecutionRun.objects.filter(pk=run.pk, status="PENDING", started_at__isnull=False).update(
        worker_id=run.worker_id, worker_job_id=job_id, resume_context=run.resume_context, poll_heartbeat_at=now,
    ))


def _keep_held_round_alive(thread, run, now):
    """Eine Runde, die nur auf einen geleerten Worker wartet, gilt nicht nach einer Viertelstunde als abgebrochen."""
    entry = WorkerQueueEntry.objects.filter(run=run).only("held_at").first()
    if not entry or not entry.held_at or entry.held_at < now - timedelta(minutes=2):
        return
    job = type(thread).objects.filter(pk=thread.pk).values_list("concept_job", flat=True).first() or {}
    if job.get("status") == "RUNNING":
        type(thread).objects.filter(pk=thread.pk).update(
            concept_job={**job, "started_at": now.isoformat(), "wait_reason": run.summary},
        )


def _clear_wait_reason(thread):
    job = type(thread).objects.filter(pk=thread.pk).values_list("concept_job", flat=True).first() or {}
    if job.pop("wait_reason", None):
        type(thread).objects.filter(pk=thread.pk).update(concept_job=job)


def execute_concept(thread, *, cli, actor, prompt, cwd):
    """Der Konzeptaufruf benötigt die Antwort im selben Thread, teilt aber die FIFO-Plätze."""
    from . import router
    from .worker_service import worker_repo_path

    # Ein Entwurf ohne gespeichertes Projekt hat noch keinen Bezug für einen DB-Eintrag.
    if not getattr(thread.project, "pk", None):
        return WorkerService().execute_cli(
            cli=cli, prompt=prompt, timeout_sec=CONCEPT_TIMEOUT_SECONDS, auto_wake=True, task=None, purpose="CUSTOM",
            cwd=cwd, thread=thread,
        )
    run = _enqueue_concept(thread, cli, actor)
    job_open = False
    try:
        while True:
            run.refresh_from_db()
            if run.status != "PENDING":
                return {"success": False, "error": run.summary}
            if WorkerQueueEntry.objects.filter(run=run, state=WorkerQueueEntry.State.WAITING).exists():
                now = timezone.now()
                # Bis zum ersten Neuversuch ist der Zeitstempel der Abweisung maßgeblich.
                retry_pending = (
                    run.resume_context.get("retry_busy") and run.poll_heartbeat_at
                    and now < run.poll_heartbeat_at + timedelta(seconds=JOB_POLL_SECONDS)
                )
                if not retry_pending:
                    AgentExecutionRun.objects.filter(
                        pk=run.pk, status="PENDING", queue_entry__state=WorkerQueueEntry.State.WAITING,
                    ).update(poll_heartbeat_at=now, resume_context={**run.resume_context, "retry_busy": False})
                _keep_held_round_alive(thread, run, now)
                time.sleep(JOB_POLL_SECONDS)
                dispatch()
                continue
            if not start_assigned(run):
                continue
            _clear_wait_reason(thread)
            worker = WorkerService(run.worker)
            run.resume_context.update(cli=cli, timeout_sec=CONCEPT_TIMEOUT_SECONDS)
            result = worker.execute_cli(
                cli=cli, prompt=prompt, timeout_sec=CONCEPT_TIMEOUT_SECONDS, auto_wake=True, task=None, purpose="CUSTOM",
                cwd=worker_repo_path(run.worker, project=thread.project) if cwd else None,
                thread=thread, execution_run=run, job_id=run.pk.hex,
                on_job_started=lambda *_: AgentExecutionRun.objects.filter(pk=run.pk, status="PENDING").update(
                    resume_context=run.resume_context,
                ),
                on_busy=lambda busy: router._update_busy_run(run.pk, busy),
                on_progress=router._progress_reporter(run.pk),
            )
            if result.get("busy"):
                dispatch()
                continue
            if result.get("unconfirmed"):
                from . import worker_repair

                job_open = True
                store_open_job(lambda: AgentExecutionRun.objects.filter(pk=run.pk, status="PENDING").update(
                    worker_job_id=run.pk.hex, poll_heartbeat_at=timezone.now(), resume_context=run.resume_context,
                ))
                worker_repair.keep_open(run.pk, result["error"])
                return result
            # Die Antwort gehört dem Aufrufer, auch wenn die Datenbank gerade gesperrt ist.
            store_open_job(lambda: AgentExecutionRun.objects.filter(pk=run.pk, status="PENDING").update(
                status="SUCCESS" if result.get("success") else "FAILED", phase="",
                summary=result.get("error") or "",
            ))
            return result
    finally:
        if not job_open:
            AgentExecutionRun.objects.filter(pk=run.pk, status="PENDING", worker_job_id="").update(
                status="FAILED", phase="",
            )
        try:
            finish(run.pk)
        except (DatabaseError, HttpError) as exc:  # Den Eintrag räumt die nächste Zuteilung weg.
            logger.warning("Platz des Konzeptlaufs nicht sofort weitergegeben (%s).", type(exc).__name__)


def tick():
    """Der Server-Watchdog übernimmt nach einem Neustart auch ohne API-Aufruf."""
    from . import router, worker_bindings, worker_repair, worker_scaling

    try:
        worker_repair.poll_always_on()
    except Exception:  # Die Statusabfrage darf die Warteschlange nie aufhalten.
        logger.exception("Abfrage der dauerhaft laufenden Worker fehlgeschlagen")
    try:
        worker_bindings.tick()
    except Exception:
        logger.exception("Prüfung der Worker-Bindungen fehlgeschlagen")
    try:
        worker_scaling.tick()
    except Exception:  # Der Stand veraltet dann, und der Endpunkt meldet einen Fehler statt eines Werts.
        logger.exception("Skalieren der Worker fehlgeschlagen")
    if WorkerQueueEntry.objects.exists():
        worker_repair.refresh_waiters()
        worker_repair.repair_verifications()
        router.reconcile_worker_runs()
