"""Automatische Worker-Reparaturen und explizite Eingriffe durch den PO."""
import logging
import re
from datetime import timedelta
from threading import Lock

import requests
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import Error as DjangoDatabaseError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja.errors import HttpError

from apps.git_server import GitServerError, git_server
from apps.projects import secret_box
from apps.tasks.models import Task

from . import maintenance, worker_bindings, worker_queue, worker_selection
from .check_tasks import is_check_task
from .models import AgentExecutionRun, RetiredWorktree, TaskWorkerBinding, Worker, WorkerQueueEntry
from .models_workers import WorkerConfigurationError, WorkerCounters
from .sandbox_service import TaskWorktreeService, worker_for_worktree
from .worker_service import (
    JOB_START_GRACE_SECONDS, START_OPEN_SINCE, WorkerRepoError, WorkerService, is_cli_worker_enabled,
    start_open_since, worker_repo_path, worker_start_block_reason, worker_state_write,
)

logger = logging.getLogger(__name__)

_open_polls_lock = Lock()
_open_polls: set[int] = set()


@worker_queue.queue_transaction
def record(run_id, title, detail, *, observation=None, step_type="INFO", repaired_worker_id=None, **fields):
    """Pro Statusquelle nur Änderungen protokollieren, tatsächliche Reparaturen immer."""
    from . import router

    added = router._append_step(
        run_id, step_type, title, detail, code="WORKER_REPAIR", observation=observation, **fields,
    )
    if added and repaired_worker_id is not None:
        with worker_state_write():
            WorkerCounters.increment(repaired_worker_id, "repairs")


def keep_open(run_id, detail, **fields):
    """Vermerkt einen Job ohne bestätigten Abschluss. Misslingt das, bleibt der Lauf trotzdem offen."""
    try:
        record(run_id, "Jobabschluss offen", detail, **fields)
    except (DjangoDatabaseError, HttpError) as exc:
        logger.warning("Offener Job für Lauf %s nicht vermerkt: %s", run_id, type(exc).__name__)


def requeue(assigned, cutoff):
    """Unter der Warteschlangensperre nur eine ausgefallene Übergabe wiederholen."""
    stalled = assigned.filter(
        Q(start_parameters_enc__isnull=False) | Q(run__verify_run__isnull=False),
        run__started_at__isnull=True, run__worker_job_id="",
    ).filter(
        Q(run__poll_heartbeat_at__lt=cutoff) | Q(run__poll_heartbeat_at__isnull=True, arrived_at__lt=cutoff)
    )
    for entry in stalled.select_related("run").defer("start_parameters_enc"):
        worker_id = entry.worker_id or entry.run.worker_id
        if entry.run.worktree_path:
            if not entry.run.worker_id:
                continue
            entry.worker_id = entry.run.worker_id
            entry.worker_bound = True
        if not entry.worker_bound:
            entry.worker = None
        entry.state = WorkerQueueEntry.State.WAITING
        entry.save(update_fields=["state", "worker", "worker_bound"])
        record(
            entry.run_id, "Wieder eingereiht", "Die Zuteilung blieb ohne Start. Die Ankunftszeit bleibt erhalten.",
            repaired_worker_id=worker_id,
        )


def _mark_unreachable(worker, reason):
    logger.warning("Dauerhaft laufender Worker %s ist nicht erreichbar: %s", worker.pk, reason)
    with worker_state_write():
        # Ein inzwischen neues Token hat noch niemand geprüft.
        Worker.objects.filter(
            pk=worker.pk, address=worker.address, token_enc=worker.token_enc,
        ).update(reachable=False)


def _poll_status(worker):
    from . import router

    router.close_old_connections()
    try:
        WorkerService(worker).get_status()
    except DjangoDatabaseError as exc:
        # Sagt nichts über den Worker aus: letzten Zustand behalten.
        logger.warning("Statusabfrage für Worker %s ohne Datenbank: %s", worker.pk, type(exc).__name__)
    except Exception as exc:
        # Adresse nicht freigegeben oder Token nicht lesbar: Auch dann arbeitet der Worker nicht.
        _mark_unreachable(worker, type(exc).__name__)
    finally:
        with _open_polls_lock:
            _open_polls.discard(worker.pk)
        router.close_old_connections()


def poll_always_on():
    """Fragt dauerhaft laufende Worker auch ohne wartende Arbeit ab, jeden in einem eigenen Thread.

    Je Worker ist höchstens eine Abfrage offen. Hängt sie bis zum nächsten Takt, gilt er als nicht erreichbar.
    """
    from . import router

    if not is_cli_worker_enabled():
        return
    # Ein absichtlich ausgeschalteter Worker antwortet nicht. Das ist kein Ausfall.
    for worker in Worker.objects.filter(always_on=True).exclude(operating_state=Worker.OperatingState.OFF):
        with _open_polls_lock:
            pending = worker.pk in _open_polls
            _open_polls.add(worker.pk)
        if pending:
            _mark_unreachable(worker, "Statusabfrage hängt")
            continue
        try:
            router.run_in_background(_poll_status, worker)
        except Exception as exc:
            with _open_polls_lock:
                _open_polls.discard(worker.pk)
            logger.warning("Statusabfrage für Worker %s nicht gestartet: %s", worker.pk, type(exc).__name__)


def refresh_waiters():
    """Statusabfragen laufen außerhalb der Warteschlangensperre."""
    waiting = WorkerQueueEntry.objects.filter(state=WorkerQueueEntry.State.WAITING, run__status="PENDING")
    if not waiting.exists() or worker_start_block_reason() or maintenance.is_active():
        return
    entries = list(waiting.select_related("run__task").defer("start_parameters_enc"))
    workers = list(Worker.objects.all())
    for worker in workers:
        candidates = [
            entry for entry in entries
            if (not entry.worker_id or entry.worker_id == worker.pk) and worker_selection.accepts_entry(worker, entry)
        ]
        if not candidates:
            # Ein abgelehnter Worker kann inzwischen umgestellt sein (TW-820). Die Abfrage weckt ihn nicht.
            if worker.access_refusal and not worker.always_on:
                try:
                    WorkerService(worker).get_status()
                except ValidationError:
                    pass
            continue
        required = set().union(*(worker_selection.required_capabilities(entry) for entry in candidates))
        if not worker.busy_until_next_status and (
            (worker.reachable is None and len(workers) == 1 and not required)
            or (worker.reachable and required.issubset(worker.capabilities)
                and not any(worker_selection.missing_agent(entry, workers) for entry in candidates))
        ):
            continue
        if worker.always_on:
            # Den Status liefert poll_always_on, damit ein hängender Worker die anderen nicht aufhält.
            if worker.reachable is None:
                continue
            reachable = worker.reachable
        else:
            try:
                reachable = WorkerService.is_agent_reachable(WorkerService(worker).get_status())
            except ValidationError:
                continue
        detail = "erreichbar" if reachable else "nicht erreichbar"
        with transaction.atomic():
            worker_queue.lock_queue()
            for entry in waiting.filter(pk__in=[item.pk for item in candidates]):
                record(
                    entry.run_id, "Worker-Status geprüft", f"{worker.name} ist {detail}.",
                    observation=f"worker:{worker.pk}",
                )


def probe_job(run, *, resume=False):
    """Eine fehlende Antwort hält den Platz bis zur nächsten Wiederaufnahme belegt."""
    from . import router

    data = None
    client = None
    offline = False
    title = "Worker-Job geprüft"
    step_type = "INFO"
    repaired_worker_id = None
    fields = {}
    open_since = start_open_since(run.resume_context)
    awaiting_start = False
    # Ein nie bestätigter Start hält den Platz höchstens so lange, wie der Job laufen dürfte.
    expired = bool(open_since and timezone.now() >= open_since + timedelta(
        seconds=router._run_stale_seconds(run, router.implementation_timeout_seconds()),
    ))
    try:
        if run.worker_id is None and Worker.objects.exists():
            raise ValidationError("Dem Job fehlt die Worker-Zuordnung.")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", run.worker_job_id):
            raise ValidationError("Ungültige Worker-Job-ID.")
        client = WorkerService(run.worker)
        if not client.cli_enabled or not client.base_url:
            raise ValidationError("Worker-Zugriff nicht verfügbar.")
        token_enc = client._token_version()
        status, view = client.get_job(run.worker_job_id, timeout=5)
        data = client.job_view(run.worker_job_id, status, view)
    except requests.RequestException:
        offline = True
        detail = "Worker nicht erreichbar. Der Platz bleibt belegt."
    except WorkerConfigurationError as exc:
        detail = f"{exc} Der Platz bleibt belegt."
    except (ValueError, ValidationError):
        detail = "Jobstatus nicht abrufbar. Der Platz bleibt belegt."
    else:
        if status == 404 and open_since and timezone.now() < open_since + timedelta(seconds=JOB_START_GRACE_SECONDS):
            awaiting_start = True
            detail = "Der Worker kennt den Job noch nicht. Der Startauftrag kann noch ankommen. Der Platz bleibt belegt."
        elif status == 404:
            repaired_worker_id = run.worker_id
            detail = "Der Worker meldet HTTP 404. Der Job ist verloren."
            if open_since:
                detail = "Der Worker meldet HTTP 404. Der Lauf wurde dort nicht gestartet."
                data = {**data, "error": "Der Lauf wurde auf dem Worker nicht gestartet.", "never_confirmed": True}
        elif data.get("state") == "DONE" and not data.get("unconfirmed"):
            repaired_worker_id = run.worker_id
            detail = "Der Worker meldet den Job als beendet."
        elif data.get("state") == "RUNNING" and resume:
            repaired_worker_id = run.worker_id
            title = "Lauf wieder aufgenommen"
            step_type = "RESUMED"
            detail = "Der Job läuft auf dem Worker weiter."
            fields["phase"] = "LAEUFT"
        else:
            detail = "Der Job ist noch offen. Der Platz bleibt belegt."
    answered = data is not None
    # Nur ein eindeutiger Zustand bestätigt den Job. Eine leere oder offene Antwort hebt die Frist nicht auf.
    confirmed = bool(data) and not data.get("unconfirmed") and data.get("state") in ("DONE", "RUNNING")
    if expired and not confirmed:
        repaired_worker_id = run.worker_id
        detail = "Der Worker hat den Start bis zum Ende der Frist nicht bestätigt. Der Platz wird frei."
        data = {
            "state": "DONE", "outcome": "UNREACHABLE", "success": False, "never_confirmed": True,
            "error": "Der Worker hat den Start bis zum Ende der Frist nicht bestätigt. Der Job kann dort noch laufen.",
        }
    start_confirmed = bool(open_since and confirmed and status != 404)
    if start_confirmed:
        fields["resume_context"] = {k: v for k, v in run.resume_context.items() if k != START_OPEN_SINCE}
    wake = offline and not expired and client and client.can_wake() and not worker_start_block_reason()
    if wake and Worker.objects.filter(pk=run.worker_id, operating_state=Worker.OperatingState.OFF).exists():
        wake = False  # inzwischen absichtlich ausgeschaltet
    context = fields.get("resume_context", run.resume_context or {})
    if answered and worker_queue.JOB_WAKE_SINCE in context:
        fields["resume_context"] = {key: value for key, value in context.items() if key != worker_queue.JOB_WAKE_SINCE}

    current = AgentExecutionRun.objects.filter(
        pk=run.pk, status="PENDING", worker_id=run.worker_id, worker_job_id=run.worker_job_id,
        poll_heartbeat_at=run.poll_heartbeat_at,
    )
    woke = False
    # Erst reservieren und wecken, dann vermerken: Hat gerade ein anderer geweckt oder antwortet der Worker
    # inzwischen, gab es keinen Versuch.
    wake = bool(wake and current.exists() and client.claim_wake())
    if wake:
        client._update_worker(reachable=False)
        woke = bool(client.wake(wait_for_online=False).get("wake_attempted"))
    woken_before = offline and not expired and context.get(worker_queue.JOB_WAKE_SINCE)
    if woke or woken_before:  # Ein Eintrag je Ausfall, nicht einer je Versuch.
        title = "Weckversuch"
        detail += " Der Weckweg des Workers wurde aufgerufen."
    if woke and not woken_before:
        # Nur der erste Versuch zählt, sonst begänne die Frist bei jeder Wiederaufnahme neu.
        fields["resume_context"] = {**context, worker_queue.JOB_WAKE_SINCE: timezone.now().isoformat()}

    seen_at = timezone.now()

    @worker_queue.queue_transaction
    def store():
        if start_confirmed:
            worker_queue.lock_queue()  # Gleiche Reihenfolge wie überall: erst die Warteschlange, dann der Lauf.
        if not current.select_for_update().update(poll_heartbeat_at=seen_at):
            return False
        if start_confirmed:
            # Zusammen mit dem Merkmal speichern. Sonst ginge die Bindung bei einem weiteren Abbruch verloren.
            worker_queue.bind_task(run.task, run.worker, run=run)
        record(
            run.pk, title, detail, observation="job", step_type=step_type,
            repaired_worker_id=repaired_worker_id, **fields,
        )
        return True

    if not store():
        return None
    run.poll_heartbeat_at = seen_at  # Daran erkennt der Abschluss, ob sich der Lauf seither geändert hat.
    if answered:
        client._update_worker(token_enc=token_enc, reachable=True)
    elif offline and client and not wake:
        client._update_worker(reachable=False)
    # Eine abgelaufene Frist hat data oben durch den Abschluss ersetzt.
    return data if (confirmed or expired) and not awaiting_start else None


def repair_verifications():
    from . import router, verify_runs

    verify_runs.end_overdue_waits(timezone.now())
    cutoff = timezone.now() - timedelta(seconds=router.RESUME_AFTER_SECONDS)
    checks = AgentExecutionRun.objects.filter(
        status="PENDING", verify_run__state="RUNNING", started_at__isnull=False,
    ).exclude(worker_job_id="").filter(
        Q(poll_heartbeat_at__lt=cutoff) | Q(poll_heartbeat_at__isnull=True)
    )
    for run in checks.select_related("verify_run", "worker"):
        try:
            verify_runs.reconcile(run.verify_run)
        except (DjangoDatabaseError, HttpError) as exc:  # Der nächste Durchlauf versucht es erneut.
            logger.warning("Prüflauf %s nicht geklärt: %s", run.verify_run.pk, type(exc).__name__)
    # Frühere Versionen speicherten beide Ergebnisse getrennt. Dabei konnte der Platz belegt bleiben.
    split = AgentExecutionRun.objects.filter(status="PENDING", verify_run__state__in=("PASSED", "FAILED"))
    for run in split.select_related("verify_run"):
        AgentExecutionRun.objects.filter(pk=run.pk, status="PENDING").update(
            status="SUCCESS" if run.verify_run.state == "PASSED" else "FAILED", phase="", summary=run.verify_run.error,
        )
        worker_queue.finish(run.pk)


def _waiting(run_id):
    entry = get_object_or_404(
        WorkerQueueEntry.objects.select_related("run__task__project", "worker"),
        run_id=run_id, state=WorkerQueueEntry.State.WAITING, worker_bound=True,
        run__status="PENDING", run__started_at__isnull=True, run__worker_job_id="",
    )
    task = entry.run.task
    bound = worker_for_worktree(task)
    # Vor dem ersten Job konnte bereits ein Worktree mit Warteschlangenzuordnung entstehen.
    if not bound and entry.run.worktree_path and entry.run.worker_id == entry.worker_id:
        bound = entry.worker
    if not task or not entry.worker or entry.worker != bound:
        raise HttpError(409, "Die Worker-Bindung hat sich geändert.")
    if task.forgejo_pr_merged or task.is_paused or (task.project and task.project.is_paused):
        raise HttpError(409, "Der Task ist pausiert oder bereits gemergt.")
    if task.execution_runs.filter(status="PENDING").exclude(pk=run_id).exists():
        raise HttpError(409, "Für den Task gibt es weitere offene Läufe.")
    if entry.worker.reachable is not False and not entry.worker.is_off and not entry.worker.access_refusal:
        raise HttpError(409, "Der gebundene Worker ist nicht als unerreichbar gemeldet.")
    try:
        args, kwargs = worker_queue.start_parameters(entry)
        if (args[0] != task.pk or is_check_task(task) or not args[5] or not args[6]
                or kwargs.get("require_existing_worktree") or kwargs.get("sync_base")):
            raise HttpError(409, "Nur eine wartende Umsetzung im Task-Worktree kann neu beginnen.")
    except (ValueError, TypeError, IndexError, secret_box.SecretDecryptError):
        raise HttpError(409, "Der Auftrag ist für einen Neubeginn nicht verfügbar.") from None
    return entry


def restart(run_id, actor):
    from . import router

    entry = _waiting(run_id)
    task = entry.run.task
    router._ensure_task_ready_for_ai_implementation(task)
    branch = TaskWorktreeService()._branch_name(task)
    try:
        head = git_server().get_branch_head(task, branch)
    except GitServerError as exc:
        raise HttpError(409, str(exc)) from exc
    return _rebind(entry, branch, head, actor)


@worker_queue.queue_transaction
def _rebind(original, branch, head, actor):
    from . import router

    worker_queue.lock_queue()
    if reason := worker_start_block_reason(for_update=True):
        raise HttpError(423, reason)
    get_object_or_404(Task.objects.select_for_update(), pk=original.run.task_id)
    entry = _waiting(original.run_id)
    task = entry.run.task
    old = entry.worker
    if (old != original.worker or old.address != original.worker.address
            or branch != TaskWorktreeService()._branch_name(task)
            or TaskWorktreeService()._git_url(task) != TaskWorktreeService()._git_url(original.run.task)):
        raise HttpError(409, "Die Ausgangslage hat sich geändert. Bitte erneut prüfen.")
    router._ensure_task_ready_for_ai_implementation(task)
    workers = list(Worker.objects.select_for_update().prefetch_related("projects"))
    slots = worker_selection.free_slots(workers)
    retired = set(RetiredWorktree.objects.filter(task=task).values_list("address", flat=True))
    for worker in workers:
        if worker.address == old.address or worker.address in retired:
            slots[worker.pk] = 0
            continue
        try:
            WorkerService(worker)
            worker_repo_path(worker, task)
        except (ValidationError, WorkerRepoError):
            slots[worker.pk] = 0
    entry.worker = None
    target = worker_selection.select_worker(entry, workers, slots)
    if not target:
        raise HttpError(409, "Kein anderer passender Worker ist verfügbar.")
    try:
        repo = worker_repo_path(old, task)
    except WorkerRepoError as exc:
        raise HttpError(409, str(exc)) from exc
    cleanup = RetiredWorktree.objects.create(
        task=task, worker=old, address=old.address, repo_path=repo, branch=branch,
    )
    TaskWorkerBinding.objects.update_or_create(task=task, defaults={
        "worker": target, "source_run": None, "repo_path": worker_bindings.repo_for(target, task),
    })
    entry.worker = target
    entry.restart_head = head
    entry.save(update_fields=["worker", "restart_head"])
    run = entry.run
    router._append_step(
        run.pk, "INFO", "Neubeginn auf anderem Worker",
        f"{actor} hat den Neubeginn auf {target.name} ab Commit {head} veranlasst.",
        worker_id=target.pk, worktree_path=None, resume_context={
            key: run.resume_context.get(key) for key in ("timeout_sec", "implementation_run", "rework_of", "read_only")
            if key in run.resume_context
        },
    )
    worker_queue.dispatch()
    return {"run_id": run.pk, "worker_id": target.pk, "head_sha": head, "cleanup_id": cleanup.pk}


def _confirmed(old, actor, action, confirmation):
    """Prüft die Rückfrage. Ohne Antwort liefert sie den Schlüssel, der genau diese Aktion bestätigt."""
    key = [old.pk, actor, old.address, old.repo_path, old.branch, action]
    salt = "ai_assistant.retired_worktree"
    if not confirmation:
        return signing.dumps(key, salt=salt)
    try:
        confirmed = signing.loads(confirmation, salt=salt, max_age=300)
    except signing.BadSignature:
        confirmed = None
    if confirmed != key:
        raise HttpError(409, "Bitte den alten Worktree erneut bestätigen.")
    return None


def forget(cleanup_id, actor, confirmation):
    """Streicht den Auftrag, zum Beispiel wenn der Worker nicht mehr existiert. Der Worktree bleibt dort liegen."""
    old = get_object_or_404(RetiredWorktree.objects.select_related("worker"), pk=cleanup_id)
    if token := _confirmed(old, actor, "forget", confirmation):
        return {
            "question": (
                f"Auftrag {old.branch} streichen, ohne {old.worker.name} anzusprechen? Der Worktree bleibt auf dem "
                "Rechner liegen, auch mit ungesicherten Änderungen. KIKokon kennt ihn danach nicht mehr."
            ),
            "confirmation": token,
        }
    worker_bindings.forget_order(old.pk)
    return {"success": True}


@maintenance.guarded("Worktree aufräumen")
def cleanup(cleanup_id, actor, confirmation):
    if message := worker_bindings.drop_if_reused(cleanup_id):
        return {"success": True, "message": message}
    old = get_object_or_404(RetiredWorktree.objects.select_related("task", "worker"), pk=cleanup_id)
    service = TaskWorktreeService(worker=old.worker)
    # Ohne Task wurde er gelöscht. Dann gelten allein die gespeicherten Angaben.
    if old.address != old.worker.address or (old.task and old.branch != service._branch_name(old.task)):
        raise HttpError(409, "Die Zuordnung des alten Worktrees hat sich geändert.")
    try:
        client = WorkerService(old.worker)
    except ValidationError as exc:
        raise HttpError(409, "Die alte Worker-Adresse ist nicht freigegeben.") from exc
    if not client.is_agent_reachable(client.get_status()):
        raise HttpError(409, "Der alte Worker ist nicht erreichbar. Der Worktree bleibt erhalten.")
    if token := _confirmed(old, actor, "discard", confirmation):
        return {
            "question": f"Worktree {old.branch} auf {old.worker.name} verwerfen? Lokale Änderungen gehen verloren.",
            "confirmation": token,
        }
    if message := worker_bindings.claim_order(old.pk):
        return {"success": True, "message": message}
    service.cleaning = True
    result = service._call_remote_worktree("discard", {
        "repo_path": old.repo_path, "branch": old.branch, "slug": old.branch.removeprefix("ai/"),
    })
    worker_bindings.finish_order(old.pk, result)
    # Ein Task, der inzwischen dieselbe Nummer bekommen hat, wartet auf das Ende.
    worker_queue.dispatch()
    if result.get("success") is not True:
        raise HttpError(409, result.get("message") or "Der alte Worktree konnte nicht verworfen werden.")
    return {"success": True}
