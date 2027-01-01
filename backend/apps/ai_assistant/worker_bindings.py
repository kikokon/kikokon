"""Bindung von Tasks an Worker: Stand der Worktrees prüfen, aufräumen, freigeben (TW-767).

Eine Bindung endet nur, wenn der Task fertig oder gemergt ist und der Worker danach meldet, dass kein
Worktree des Tasks mehr da ist. Ein Fehler oder eine unklare Antwort bestätigt nichts. Jede Entscheidung
fällt unter der Sperre der Warteschlange, jede Anfrage an Worker oder Git-Server läuft ohne sie.
"""
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from threading import Lock

from django.db.models import F, Q
from django.utils import timezone
from ninja.errors import HttpError

from apps.git_server import git_server
from apps.projects.models_applications import task_repo
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from apps.tasks.plan_order import FINISHED_STATUSES

from . import maintenance, worker_queue, worker_selection
from .models import AgentExecutionRun, RetiredWorktree, TaskWorkerBinding, Worker
from .models_preview import PreviewSlot, PreviewWorker
from .models_workers import WorkerDirectRun
from .sandbox_service import WORKTREE_DIRS, TaskWorktreeService, worker_for_worktree
from .worker_service import WorkerRepoError, WorkerRepoMissing, is_cli_worker_enabled, worker_repo_path

logger = logging.getLogger(__name__)

UNKNOWN, YES, NO = TaskWorkerBinding.Unpublished.values
# Kein Worktree mehr vorhanden, vom Worker bestätigt.
GONE = "GONE"

CHECKS_PER_TICK = 20
RETRY_AFTER = timedelta(minutes=5)
# Deckt alle Anfragen eines Vorgangs ab. Danach dürfen Läufe des Tasks wieder starten.
CLEANUP_LEASE = timedelta(minutes=5)
STATUS_TIMEOUT = 15
# Mit merge_head prüft der Worker streng, ob der Ordner fehlt. Der Wert zählt nur bei vorhandenem Worktree.
NO_HEAD = "0" * 40
ADDRESS_NOTE = (
    "Die Adresse des Workers wurde geändert. Ob die Worktrees noch auf dem früheren Rechner liegen, ist unbekannt."
)
CLEANING_MESSAGE = "Der Worktree des Tasks wird gerade aufgeräumt. Bitte gleich erneut versuchen."

_active_lock = Lock()
_active: set[int] = set()


@dataclass(frozen=True)
class HoldReason:
    """Grund, warum ein Worker noch gebraucht wird."""

    code: str
    text: str
    # Laufende Arbeit verhindert das Ausschalten von Hand. Was nur auf der Platte liegt, bleibt dabei erhalten.
    blocks_off: bool = False


@dataclass(frozen=True)
class Target:
    repo_path: str
    slug: str

    @property
    def branch(self):
        return f"ai/{self.slug}"


@dataclass
class Claim:
    """Vorgemerkte Prüfung einer Bindung. Sie zählt nur, solange `token` unverändert in der Datenbank steht."""

    binding_id: int
    task: Task
    worker: Worker
    token: datetime
    # Nur nach einem Merge räumt der Takt selbst auf. Sonst kann im Worktree Ungesichertes liegen, das Git
    # nicht meldet: ignorierte Dateien wie .env oder eine lokale Datenbank.
    removable: bool


def is_settled(task) -> bool:
    """Fertig oder gemergt. Ein nach dem Merge wieder geöffneter Task braucht seinen Worktree noch."""
    return task.status in FINISHED_STATUSES or bool(
        task.forgejo_pr_merged and task.status in ("REVIEW", "APPROVED")
    )


SETTLED = Q(task__status__in=FINISHED_STATUSES) | Q(
    task__forgejo_pr_merged=True, task__status__in=("REVIEW", "APPROVED"),
)


def _validity() -> timedelta:
    return timedelta(hours=max(1, SystemSettings.get_solo().worker_change_check_hours))


def unpublished_state(binding, *, validity=None) -> str:
    """UNKNOWN zählt überall wie YES. Ein abgelaufener Stand ist unbekannt."""
    if binding.checked_at is None or binding.checked_at <= timezone.now() - (validity or _validity()):
        return UNKNOWN
    return binding.unpublished


def repo_for(worker, task, **options) -> str | None:
    """Repo für die Bindung: leer ohne eingerichteten Pfad, None bei einem ungültigen."""
    try:
        return worker_repo_path(worker, task, **options)
    except WorkerRepoMissing:
        return ""
    except WorkerRepoError:
        return None


# --- Schreibzugriffe und Läufe -------------------------------------------------------------------


@worker_queue.queue_transaction
def invalidate(task_id) -> None:
    """Der Worktree kann sich gerade ändern. Auch eine schon laufende Prüfung zählt danach nicht mehr."""
    if task_id:
        TaskWorkerBinding.objects.filter(task_id=task_id).update(
            unpublished=UNKNOWN, checked_at=None, attempted_at=None, next_check_at=None,
        )


def cleaning_tasks() -> set:
    """Tasks, deren Worktree gerade entfernt wird, auch über den Auftrag eines gelöschten Tasks gleicher Nummer."""
    now = timezone.now()
    tasks = set(TaskWorkerBinding.objects.filter(cleanup_until__gt=now).values_list("task_id", flat=True))
    for branch in RetiredWorktree.objects.filter(cleanup_until__gt=now).values_list("branch", flat=True):
        tasks.update(_branch_tasks(branch).values_list("pk", flat=True))
    return tasks


def is_cleaning(task_id) -> bool:
    return bool(task_id) and task_id in cleaning_tasks()


@worker_queue.queue_transaction
def begin_write(task_id) -> bool:
    """Vor jeder schreibenden Anfrage. Unter der Sperre, damit kein Aufräumen unbemerkt dazwischenkommt."""
    worker_queue.lock_queue()
    if is_cleaning(task_id):
        return False
    invalidate(task_id)
    return True


def _unrecorded():
    """Worktrees ohne Bindung: aus der Zeit davor oder weil der Job nach dem Anlegen nicht startete.

    Gleiche Regel wie in `worker_for_worktree`: Der letzte Lauf mit Worktree ist maßgeblich.
    """
    latest = {}
    runs = AgentExecutionRun.objects.filter(
        task__isnull=False, task__worker_binding__isnull=True, worker__isnull=False,
        worktree_path__isnull=False, queue_entry__isnull=True,
    ).exclude(worktree_path="").values_list("task_id", "worker_id", "pk")
    for task_id, worker_id, run_id in runs:
        latest.setdefault(task_id, (worker_id, run_id))
    return latest


@worker_queue.queue_transaction
def _adopt() -> None:
    worker_queue.lock_queue()
    TaskWorkerBinding.objects.bulk_create([
        TaskWorkerBinding(task_id=task_id, worker_id=worker_id, source_run_id=run_id)
        for task_id, (worker_id, run_id) in _unrecorded().items()
    ], ignore_conflicts=True)


def address_changed(worker) -> None:
    """Unter der neuen Adresse kann ein anderer Rechner antworten. Dort fehlt der Worktree ohnehin."""
    _adopt()
    TaskWorkerBinding.objects.filter(worker=worker).update(
        unpublished=UNKNOWN, checked_at=None, attempted_at=None, next_check_at=None, hold_note=ADDRESS_NOTE,
    )


# --- Prüfen und Aufräumen ------------------------------------------------------------------------


def _has_open_runs(task_id) -> bool:
    return AgentExecutionRun.objects.filter(task_id=task_id, status="PENDING").exists()


@worker_queue.queue_transaction
def _claim(binding_id, *, due_only=False):
    """Merkt die Prüfung vor. Kann sie den Worktree entfernen, startet bis zum Abschluss kein Lauf des Tasks."""
    worker_queue.lock_queue()
    now = timezone.now()
    rows = TaskWorkerBinding.objects.filter(pk=binding_id).exclude(cleanup_until__gt=now)
    binding = (_due(rows, now) if due_only else rows).select_related("worker", "task__project").first()
    if binding is None or _has_open_runs(binding.task_id):
        return None
    # Aufrufe ohne Warteschlange nennen ihren Task nicht. Einer davon könnte in diesem Worktree arbeiten.
    if WorkerDirectRun.objects.filter(worker=binding.worker, expires_at__gt=now).exists():
        return None
    removable = is_settled(binding.task) and binding.task.forgejo_pr_merged
    TaskWorkerBinding.objects.filter(pk=binding.pk).update(
        attempted_at=now, next_check_at=now + _validity() / 2,
        cleanup_until=now + CLEANUP_LEASE if removable or not due_only else None,
    )
    return Claim(binding.pk, binding.task, binding.worker, now, removable)


@worker_queue.queue_transaction
def _settle(claim, state, *, confirmed=False, reachable=True, note="", wrote=False) -> bool:
    """Speichert das Ergebnis oder löst die Bindung. Hat sich inzwischen etwas geändert, bleibt sie bestehen."""
    worker_queue.lock_queue()
    rows = TaskWorkerBinding.objects.filter(pk=claim.binding_id, attempted_at=claim.token)
    binding = rows.select_related("task").first()
    if binding is None:
        return False  # Ein Schreibzugriff hat die Prüfung überholt.
    trusted = state == GONE and (confirmed or not binding.hold_note) and not note
    if trusted and is_settled(binding.task) and not _has_open_runs(binding.task_id):
        # Ohne diesen Schritt würde worker_for_worktree weiter auf den entfernten Worktree verweisen.
        AgentExecutionRun.objects.filter(task_id=binding.task_id, worktree_path__isnull=False).update(
            worktree_path=None,
        )
        binding.delete()
        return True
    fields = {"cleanup_until": None}
    if note:
        fields["hold_note"] = note[:300]
    elif trusted:
        fields["hold_note"] = ""
        # Der Worktree ist weg, der nächste entsteht im eingestellten Repo.
        fields["repo_path"] = ""
        if not _has_open_runs(binding.task_id):
            AgentExecutionRun.objects.filter(
                task_id=binding.task_id, worker=claim.worker, worktree_path__isnull=False,
            ).exclude(worktree_path="").update(worktree_path=None)
    if state == GONE:
        state = NO if trusted else UNKNOWN
    if not reachable:
        state = UNKNOWN
        fields["next_check_at"] = timezone.now() + RETRY_AFTER
    # Ohne Antwort und ohne Schreibversuch gilt der letzte Stand bis zu seinem Ablauf weiter.
    if reachable or wrote:
        fields.update(unpublished=state, checked_at=None if state == UNKNOWN else claim.token)
    rows.update(**fields)
    return False


@worker_queue.queue_transaction
def _end_lease(claim) -> None:
    TaskWorkerBinding.objects.filter(
        pk=claim.binding_id, cleanup_until=claim.token + CLEANUP_LEASE,
    ).update(cleanup_until=None)


def _finish(claim) -> None:
    """Beendet auch nach einem Fehler die eigene Sperrfrist. Läufe, die darauf warten, starten sofort."""
    _end_lease(claim)
    worker_queue.dispatch()


def _slugs(service, task) -> set:
    """Auch frühere Dummy-Runden haben eigene Worktrees."""
    base = service.base_slug(task)
    rounds = task.initialized_dummy_state()["round"] if task.dummy_state or task.dummy_round_started_at else 0
    return {base, service._task_slug(task), *(f"{base}-dummy-{number}" for number in range(1, rounds + 1))}


def _recorded_target(path, slugs):
    """Repo und Slug aus dem gemeldeten Pfad `<Ordner>/<Worktree-Ordner>/<Repo>-<Slug>`."""
    path = PurePosixPath(path)
    for slug in sorted(slugs, key=len, reverse=True):
        name = path.name.removesuffix(f"-{slug}")
        if path.parent.name in WORKTREE_DIRS and name and name != path.name:
            return Target(str(path.parent.parent / name), slug)
    return None


def _targets(service, task, worker):
    """Alle Orte, an denen ein Worktree des Tasks liegen kann. None steht für einen nicht bestimmbaren Ort."""
    slugs = _slugs(service, task)
    recorded = AgentExecutionRun.objects.filter(
        task=task, worker=worker, worktree_path__isnull=False,
    ).exclude(worktree_path="").order_by().values_list("worktree_path", flat=True).distinct()
    targets = {_recorded_target(path, slugs) for path in recorded}
    # Ohne Repo-Angaben am Projekt konnte dort nie ein Worktree entstehen.
    if any(task_repo(task)) or TaskWorkerBinding.objects.filter(
        task=task, worker=worker, repo_path__isnull=False,
    ).exclude(repo_path="").exists():
        try:
            repo = service._raw_repo_path(task)
        except WorkerRepoError:
            repo = ""
        targets |= {Target(repo, slug) for slug in slugs} if repo else {None}
    return targets


def _request(service, task, action, target, **extra) -> dict:
    reply = service._call_remote_worktree(action, {
        "repo_path": target.repo_path, "branch": target.branch, "slug": target.slug, **extra,
    }, task=task, timeout=STATUS_TIMEOUT if action == "status" else 30)
    return reply if isinstance(reply, dict) else {}


def _target_state(service, task, target, base="") -> str:
    reply = _request(service, task, "status", target, merge_head=NO_HEAD)
    if reply.get("supported") is not True:
        return UNKNOWN
    if reply.get("exists") is False:
        return GONE
    reply = _request(service, task, "status", target, base_branch=base)
    files, changed = reply.get("uncommitted_files"), reply.get("changed_files")
    if (reply.get("supported") is not True or reply.get("exists") is not True
            or reply.get("changed_files_available") is not True
            or not isinstance(files, list) or not isinstance(changed, list)):
        return UNKNOWN
    if files:
        return YES
    return NO if reply.get("pushed") is True or not changed else YES


def _combined(states) -> str:
    for state in (YES, UNKNOWN, NO):
        if state in states:
            return state
    return GONE


def _reachable(worker) -> bool:
    return Worker.objects.filter(pk=worker.pk).values_list("reachable", flat=True).first() is not False


def _published_head(task, target, current_branch) -> str:
    """Stand, der auf dem Git-Server sicher liegt. Ohne ihn räumt der Hintergrund nichts auf."""
    try:
        if task.forgejo_pr_merged and task.forgejo_pr_number and target.branch == current_branch:
            pr = git_server().get_pull(task)
            return (pr.get("head_sha") or "") if pr.get("merged") is True else ""
        return git_server().get_branch_head(task, target.branch)
    except Exception as exc:  # Git-Server nicht erreichbar oder Zweig unbekannt: nichts aufräumen
        logger.info("Veröffentlichter Stand von %s nicht abrufbar: %s", target.branch, type(exc).__name__)
        return ""


def _preview_idle(service, task, target) -> bool:
    """Die statische Vorschau liest direkt aus dem Worktree. Nur ein klares „läuft nicht“ erlaubt das Aufräumen."""
    if not PreviewWorker.objects.filter(slug=target.slug, worker=service.worker).exists():
        return True  # Jeder Start trägt den Worker vorher ein.
    reply = _request(service, task, "preview/status", target, limits=service._preview_limits())
    return reply.get("supported") is True and (
        reply.get("running") is False or reply.get("active_for_task") is False
    )


def _refusal(reply) -> str:
    """Meldung, wenn der Worker selbst abgelehnt hat. Ausfälle meldet der Client mit supported=False."""
    if reply.get("success") is False and reply.get("supported") is not False:
        return str(reply.get("message") or "Der Worker hat das Aufräumen abgelehnt.")
    return ""


def _check(claim) -> bool:
    """Prüft eine Bindung und räumt nach einem Merge auf. Falsch, wenn der Worker nicht antwortet."""
    task, worker = claim.task, claim.worker
    service = TaskWorktreeService(worker=worker)
    service.cleaning = True
    targets = _targets(service, task, worker)
    if None in targets:
        _settle(claim, UNKNOWN)
        return True
    base, note = service.release_base_branch(task), ""
    states = {}
    for target in targets:
        states[target] = _target_state(service, task, target, base)
        if states[target] == UNKNOWN and not _reachable(worker):
            _settle(claim, UNKNOWN, reachable=False)
            return False
    removed = wrote = False
    if claim.removable:
        for target in [item for item, state in states.items() if state != GONE]:
            head = _published_head(task, target, service._branch_name(task))
            if not head or not _preview_idle(service, task, target):
                continue
            # Der Worker entfernt nur einen sauberen, unbenutzten Worktree, dessen Stand in `head` enthalten ist.
            wrote = True
            reply = _request(service, task, "cleanup-merged", target, merge_head=head)
            states[target] = _target_state(service, task, target, base)
            if states[target] == GONE:
                removed = reply.get("success") is True
                note = note or _refusal(reply)
    reachable = _reachable(worker)
    _settle(claim, _combined(states.values()), reachable=reachable, note=note, wrote=wrote,
            confirmed=removed and len(targets) == 1)
    return reachable


def _recorded_runs(task, service) -> list:
    """Läufe, die auf genau den Worktree verweisen, den `service` verwirft."""
    runs = AgentExecutionRun.objects.filter(task_id=task.pk, worktree_path__isnull=False).exclude(worktree_path="")
    if not runs.exists():
        return []
    try:
        target = Target(service._raw_repo_path(task), service._task_slug(task))
    except WorkerRepoError:
        return []
    slugs = _slugs(service, task)
    rows = runs.filter(Q(worker=service._worker_client(task).worker) | Q(worker__isnull=True))
    return [pk for pk, path in rows.values_list("pk", "worktree_path") if _recorded_target(path, slugs) == target]


@worker_queue.queue_transaction
def _forget_worktree(task_id, run_ids) -> None:
    """Nach dem Verwerfen ohne Bindung. Mit neuer Bindung oder offenem Lauf kann wieder ein Worktree entstehen."""
    worker_queue.lock_queue()
    if not TaskWorkerBinding.objects.filter(task_id=task_id).exists() and not _has_open_runs(task_id):
        AgentExecutionRun.objects.filter(pk__in=run_ids).update(worktree_path=None)


@maintenance.guarded("Worktree aufräumen")
def clean_up(task, service, *, explicit=False, **options) -> dict:
    """Verwirft den Worktree über `service` und löst danach die Bindung, falls der Worker das bestätigt.

    `explicit`: Ein Benutzer verwirft den Worktree bewusst. Nur das oder ein bestätigtes Entfernen eines
    vorhandenen Worktrees (`merge_head`) räumt auch eine Bindung mit `hold_note` auf.
    """
    binding_id = TaskWorkerBinding.objects.filter(task_id=task.pk).values_list("pk", flat=True).first()
    claim = _claim(binding_id) if binding_id else None
    if claim is None:
        # Ohne Bindung, während eines Laufs oder während eines anderen Aufräumens bleibt es beim bisherigen Weg.
        recorded = [] if binding_id else _recorded_runs(task, service)
        result = service.discard_worktree(task, **options)
        if recorded and isinstance(result, dict) and result.get("success") is True:
            _forget_worktree(task.pk, recorded)
        return result
    try:
        service.cleaning = True
        result = service.discard_worktree(task, **options)
        reply = result if isinstance(result, dict) else {}
        checker = TaskWorktreeService(worker=claim.worker)
        checker.cleaning = True
        targets = _targets(checker, claim.task, claim.worker)
        success = reply.get("success") is True
        if None in targets:
            state = UNKNOWN
        elif not success and not _refusal(reply):
            state = UNKNOWN
        else:
            base = checker.release_base_branch(claim.task)
            state = _combined([_target_state(checker, claim.task, target, base) for target in targets])
        _settle(
            claim, state, confirmed=success and (explicit or "merge_head" in options), wrote=True,
            reachable=_reachable(claim.worker), note=_refusal(reply) if state == GONE and targets else "",
        )
        return result
    except Exception:
        _settle(claim, UNKNOWN, reachable=False, wrote=True)
        raise
    finally:
        _finish(claim)


# --- Hintergrundtakt -----------------------------------------------------------------------------


def _due(rows, now):
    """Fällig sind ungeprüfte und ältere Stände und Tasks, die seit der letzten Prüfung fertig wurden."""
    return rows.filter(
        Q(next_check_at__isnull=True) | Q(next_check_at__lte=now)
        | (SETTLED & Q(attempted_at__isnull=False, task__updated_at__gte=F("attempted_at")))
    )


def _due_bindings(worker, now):
    return _due(TaskWorkerBinding.objects.filter(worker=worker), now).exclude(task__execution_runs__status="PENDING")


def _due_retired(worker, now):
    return RetiredWorktree.objects.filter(worker=worker, address=worker.address).filter(
        Q(next_check_at__isnull=True) | Q(next_check_at__lte=now),
    )


def _branch_tasks(branch):
    """Tasks mit der Nummer aus dem Zweig, in jeder Dummy-Runde. Nach dem Löschen wird die höchste neu vergeben."""
    number = re.fullmatch(r"ai/tw-([0-9]{1,9})(?:-dummy-[0-9]+)?", branch)
    return Task.objects.filter(task_number=int(number[1])) if number else Task.objects.none()


def _reused_by(old):
    return _branch_tasks(old.branch).first() if old.task_id is None else None


@worker_queue.queue_transaction
def drop_if_reused(order_id) -> str:
    """Streicht den Auftrag eines gelöschten Tasks, wenn ein neuer Task Nummer und Ordner übernommen hat."""
    worker_queue.lock_queue()
    old = RetiredWorktree.objects.filter(pk=order_id).first()
    task = _reused_by(old) if old else None
    if task is None:
        return ""
    old.delete()
    return (
        f"Auftrag gestrichen, nichts verworfen: {task.task_key} benutzt dieselbe Nummer und denselben Ordner "
        f"wie der gelöschte Task."
    )


@worker_queue.queue_transaction
def claim_order(order_id) -> str:
    """Merkt das Verwerfen unmittelbar vor der Anfrage vor. Ein Text heißt: Der Auftrag wurde gestrichen.

    Danach kann ein neuer Task die Nummer noch bekommen, aber bis zum Ablauf der Frist nichts starten.
    """
    if message := drop_if_reused(order_id):
        return message
    worker_queue.lock_queue()
    now = timezone.now()
    old = RetiredWorktree.objects.select_related("task", "worker").filter(pk=order_id).first()
    if old is None:
        raise HttpError(404, "Der alte Worktree ist nicht mehr eingetragen.")
    if old.cleanup_until and old.cleanup_until > now:
        raise HttpError(409, CLEANING_MESSAGE)
    current = worker_for_worktree(old.task)
    if current and current.address == old.address:
        raise HttpError(409, "Der Worker ist wieder an den Task gebunden.")
    RetiredWorktree.objects.filter(pk=order_id).update(cleanup_until=now + CLEANUP_LEASE)
    return ""


@worker_queue.queue_transaction
def finish_order(order_id, reply) -> None:
    """Ohne klare Antwort kann der Worker noch löschen. Dann läuft die Frist weiter."""
    worker_queue.lock_queue()
    rows = RetiredWorktree.objects.filter(pk=order_id)
    if reply.get("success") is True:
        rows.delete()
    elif _refusal(reply):
        rows.update(cleanup_until=None)


@worker_queue.queue_transaction
def forget_order(order_id) -> None:
    """Streicht den Auftrag, ohne den Worker anzusprechen."""
    worker_queue.lock_queue()
    if RetiredWorktree.objects.filter(pk=order_id, cleanup_until__gt=timezone.now()).exists():
        raise HttpError(409, CLEANING_MESSAGE)
    RetiredWorktree.objects.filter(pk=order_id).delete()


def _check_retired(worker, now) -> bool:
    """Schließt offene Aufräumaufträge, deren Worktree fehlt. Verwerfen darf nur der PO."""
    service = TaskWorktreeService(worker=worker)
    for old in _due_retired(worker, now).order_by("pk")[:CHECKS_PER_TICK]:
        if drop_if_reused(old.pk):
            continue
        RetiredWorktree.objects.filter(pk=old.pk).update(next_check_at=now + _validity() / 2)
        reply = _request(service, None, "status", Target(old.repo_path, old.branch.removeprefix("ai/")),
                         merge_head=NO_HEAD)
        if reply.get("supported") is True and reply.get("exists") is False:
            RetiredWorktree.objects.filter(pk=old.pk).delete()
        elif not _reachable(worker):
            RetiredWorktree.objects.filter(pk=old.pk).update(next_check_at=now + RETRY_AFTER)
            return False
    return True


def _check_worker(worker) -> None:
    from . import router

    router.close_old_connections()
    try:
        now = timezone.now()
        due = _due_bindings(worker, now).order_by(F("next_check_at").asc(nulls_first=True), "pk")
        for binding_id in list(due.values_list("pk", flat=True)[:CHECKS_PER_TICK]):
            with maintenance.work("Worktree prüfen und aufräumen", worker_id=worker.pk):
                claim = _claim(binding_id, due_only=True)
                if claim is None:
                    continue
                try:
                    if not _check(claim):
                        return
                finally:
                    _finish(claim)
        _check_retired(worker, now)
    except maintenance.MaintenanceActive:
        return  # Aufräumen ruht. Der nächste Takt nach der Wartung holt es nach.
    except Exception:
        logger.exception("Prüfung der Worktrees auf Worker %s abgebrochen", worker.pk)
    finally:
        with _active_lock:
            _active.discard(worker.pk)
        router.close_old_connections()


def tick() -> None:
    """Prüft fällige Bindungen im Hintergrund. Nur Worker, die zuletzt erreichbar waren, werden gefragt.

    So bleibt ein schlafender Worker ungestört, und nichts sendet hier ein Weckpaket.
    """
    from . import router

    if not is_cli_worker_enabled() or SystemSettings.worker_is_disconnected() or maintenance.is_active():
        return
    if _unrecorded():
        _adopt()
    now = timezone.now()
    for worker in Worker.objects.filter(reachable=True).exclude(operating_state=Worker.OperatingState.OFF):
        if not _due_bindings(worker, now).exists() and not _due_retired(worker, now).exists():
            continue
        with _active_lock:
            if worker.pk in _active:
                continue
            _active.add(worker.pk)
        try:
            router.run_in_background(_check_worker, worker)
        except Exception as exc:
            with _active_lock:
                _active.discard(worker.pk)
            logger.warning("Prüfung der Worktrees auf Worker %s nicht gestartet: %s", worker.pk, type(exc).__name__)


# --- Gelöschte Tasks -----------------------------------------------------------------------------


def keep_cleanup_order(task) -> None:
    """Vor dem Löschen eines Tasks: Der Worktree bleibt als offener Aufräumauftrag bekannt."""
    binding = TaskWorkerBinding.objects.select_related("worker").filter(task=task).first()
    if binding is not None:
        worker = binding.worker
    else:
        worker_id = _unrecorded().get(task.pk, (None,))[0]
        worker = Worker.objects.filter(pk=worker_id).first()
    if worker is None:
        return
    targets = _targets(TaskWorktreeService(worker=worker), task, worker)
    if None in targets:
        logger.warning("Worktree des gelöschten Tasks %s auf Worker %s nicht bestimmbar.", task.pk, worker.pk)
    RetiredWorktree.objects.bulk_create([
        RetiredWorktree(worker=worker, address=worker.address, repo_path=item.repo_path, branch=item.branch)
        for item in sorted(targets - {None}, key=lambda item: (item.repo_path, item.slug))
    ])


# --- Wird der Worker noch gebraucht? -------------------------------------------------------------


def _names(tasks) -> str:
    names = sorted({task.task_key or task.title[:30] for task in tasks})
    more = f" und {len(names) - 3} weitere" if len(names) > 3 else ""
    return ", ".join(names[:3]) + more


def _deployment_running(worker) -> bool:
    """APEX- und Container-Aufträge nennen ihren Worker nicht. Deshalb zählt jeder, auf dem sie laufen können."""
    from apps.projects import services_apex, services_apex_preview, services_container
    from apps.projects.models import ApexJob, ApexPreview, ContainerJob

    now = timezone.now()
    started = previews = Q()
    if worker.is_off:
        if worker.state_automatic or worker.state_changed_at is None:
            return False
        # Von Hand ausgeschaltet: Nur was vorher begonnen hat, kann ihn noch benutzen.
        started = Q(created_at__lte=worker.state_changed_at)
        previews = Q(next_attempt_at__lte=worker.state_changed_at + services_apex_preview.CLAIM_FOR)
    # Container-Stages und ihr Smoke-Test benutzen fest den ersten Worker.
    if Worker.objects.values_list("pk", flat=True).first() == worker.pk and ContainerJob.objects.filter(
        started, status="RUNNING",
    ).exclude(pk__in=services_container.stale_jobs(now)).exists():
        return True
    may_run = worker.status_checked_at is None or worker_selection.supports_special(worker.capabilities, "apex")
    return may_run and (
        ApexJob.objects.filter(started, status="RUNNING").exclude(pk__in=services_apex.stale_jobs(now)).exists()
        or ApexPreview.objects.filter(previews, status="running", next_attempt_at__gt=now).exists()
    )


def hold_reasons(worker) -> list[HoldReason]:
    """Alle Gründe, warum der Worker noch gebraucht wird. Leer heißt: Er hält nichts mehr.

    Liest nur die Datenbank. Einzige Quelle für die Anzeige und für jede Entscheidung, einen Worker
    abzuschalten. Das Ausschalten von Hand beachtet davon die Gründe mit `blocks_off`.
    """
    reasons = [HoldReason(code, text, True) for code, text in worker_queue.active_work(worker)]
    if _deployment_running(worker):
        reasons.append(HoldReason("DEPLOYMENT", "Ein APEX- oder Container-Auftrag läuft und kann diesen Worker benutzen."))
    validity = _validity()
    open_tasks, changed, unknown, cleanup, leftover, notes = [], [], [], [], [], set()
    for binding in TaskWorkerBinding.objects.filter(worker=worker).select_related("task"):
        settled = is_settled(binding.task)
        state = unpublished_state(binding, validity=validity)
        # Ein bekannter Stand heißt: Der Worktree war bei der letzten Prüfung noch da.
        (open_tasks if not settled else cleanup if state == UNKNOWN else leftover).append(binding.task)
        if state != NO:
            (changed if state == YES else unknown).append(binding.task)
        if binding.hold_note:
            notes.add(binding.hold_note)
    unrecorded = [task_id for task_id, (worker_id, _) in _unrecorded().items() if worker_id == worker.pk]
    for task in Task.objects.filter(pk__in=unrecorded):
        (cleanup if is_settled(task) else open_tasks).append(task)
        unknown.append(task)
    if open_tasks:
        reasons.append(HoldReason("BINDING", f"Offene Tasks sind an den Worker gebunden: {_names(open_tasks)}."))
    if changed:
        reasons.append(HoldReason("UNPUBLISHED", f"Unveröffentlichte Änderungen im Worktree: {_names(changed)}."))
    if unknown:
        reasons.append(HoldReason(
            "UNKNOWN", f"Stand der Worktrees unbekannt, zählt wie unveröffentlichte Änderungen: {_names(unknown)}.",
        ))
    if leftover:
        reasons.append(HoldReason(
            "CLEANUP", f"Task fertig, Arbeitskopie noch da: {_names(leftover)}. Zum Aufräumen im Task den "
            "Worktree öffnen und dort „Verwerfen“ wählen.",
        ))
    if cleanup:
        reasons.append(HoldReason(
            "CLEANUP", f"Aufräumen fertiger Tasks noch nicht bestätigt: {_names(cleanup)}.",
        ))
    retired = list(RetiredWorktree.objects.filter(worker=worker).order_by("pk").values_list("branch", flat=True))
    if retired:
        more = f" und {len(retired) - 3} weitere" if len(retired) > 3 else ""
        reasons.append(HoldReason("CLEANUP", f"Alte Worktrees noch nicht verworfen: {', '.join(retired[:3])}{more}."))
    previews = set(PreviewWorker.objects.filter(worker=worker).values_list("slug", flat=True))
    if previews and any(slot.slug in previews for slot in PreviewSlot.objects.filter(cleanup_requested=True)):
        reasons.append(HoldReason("CLEANUP", "Eine Vorschau ist noch nicht abgeräumt."))
    reasons.extend(HoldReason("CLEANUP", note) for note in sorted(notes))
    return reasons
