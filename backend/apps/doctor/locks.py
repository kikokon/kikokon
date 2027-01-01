"""Laufreservierungen und Migrationssperren mit den Kriterien der bestehenden Diagnose."""
import os
from pathlib import Path
from uuid import UUID

from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.ai_assistant.models import AutomationRun
from apps.doctor import runs
from apps.projects.models_container import MigrationLock
from apps.projects.services_container import orphaned_locks
from apps.tasks.services_forgejo import forgejo_pr_lock_path

KINDS = {"KI": "worktree", "TASK": "automatik", "CONCEPT": "automatik", "RELEASE": "release", "migration": "migration"}
FILE_LOCKS = {("forgejo", "pr"): forgejo_pr_lock_path}


def reservations(now):
    for run_kind, stale in runs.stale_runs(now):
        if run_kind == "KI":
            active = stale.model.objects.filter(status="PENDING")
        else:
            active = stale.model.objects.filter(state__in=AutomationRun.OPEN_STATES)
        yield run_kind, active.annotate(orphaned=Exists(stale.filter(pk=OuterRef("pk"))))
    stale = orphaned_locks(now)
    yield "migration", MigrationLock.objects.annotate(orphaned=Exists(stale.filter(pk=OuterRef("pk"))))


def file_locks(now):
    for (kind, identifier), path in FILE_LOCKS.items():
        try:
            with Path(path()).open("rb") as file:
                # Die Datei bleibt nach dem Schließen bestehen. Ihr Alter beschreibt nur die Datei.
                age = max(0, int(now.timestamp() - os.fstat(file.fileno()).st_mtime))
                held = is_held(file)
        except FileNotFoundError:
            continue
        yield {
            "kind": kind, "id": identifier, "age_seconds": age, "age_basis": "file",
            "orphaned": False, "held": held, "read_only": True,
        }


def is_held(file):
    try:
        import fcntl
    except ImportError:
        return None
    try:
        # Nur eine gemeinsame, nicht blockierende Probe. Schließen gibt allein die eigene Probe frei.
        fcntl.flock(file.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    return False


def list_locks():
    now = timezone.now()
    for run_kind, candidates in reservations(now):
        for lock in candidates.order_by("pk"):
            start = (lock.started_at or lock.created_at) if run_kind == "KI" else lock.created_at
            yield {
                "kind": KINDS[run_kind], "id": str(lock.pk),
                "age_seconds": max(0, int((now - start).total_seconds())), "orphaned": lock.orphaned,
            }
    yield from file_locks(now)


def find(kind, identifier, *, for_update=False):
    if kind == "migration":
        if not identifier.isascii() or not identifier.isdecimal() or len(identifier) > 19:
            return None
        pk = int(identifier)
        if not 0 < pk < 2**63:
            return None
    elif kind in KINDS.values():
        try:
            pk = UUID(identifier)
        except ValueError:
            return None
    else:
        return None

    matches = []
    for run_kind, candidates in reservations(timezone.now()):
        if KINDS[run_kind] != kind:
            continue
        if for_update:
            candidates = candidates.select_for_update()
        matches.extend((run_kind, lock) for lock in candidates.filter(pk=pk))
    return matches[0] if len(matches) == 1 else None


def snapshot(run_kind, lock):
    """Auch bei --force gilt die Bestätigung nur für den zuvor geprüften Zustand."""
    identity = (run_kind, lock.pk, lock.created_at, lock.orphaned)
    if run_kind == "migration":
        return identity + (lock.job_id, lock.target)
    if run_kind == "KI":
        return identity + (lock.started_at, lock.poll_heartbeat_at, lock.worker_job_id)
    return identity + (lock.state, lock.heartbeat_at)


def release(run_kind, lock):
    if run_kind == "migration":
        deleted, _ = lock.delete()
        return deleted == 1
    return runs.abort(run_kind, lock, orphaned=lock.orphaned)
