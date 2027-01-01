"""Wartung für ganz KIKokon (TW-826): Nichts Neues beginnt, Laufendes endet, Wartendes behält seinen Platz.

Der Schalter ist `SystemSettings.automation_paused`, derselbe wie bei `kikokon doctor automation pause`.
Er wird unter der Sperre der Warteschlange gesetzt. Unter derselben Sperre fällt jede Entscheidung über einen Start:

- `worker_queue._dispatch` teilt keinen Platz zu, `worker_queue._claim_direct_run` lehnt ab.
- Alles andere braucht eine Erlaubnis aus `work`: jeder schreibende Aufruf am Worker (`WorkerService._request`),
  jeder Aufruf eines Modells, jeder Schritt eines Automatiklaufs, Merge und Aufräumen.

Eine Erlaubnis steht als `ActiveWork` in der Datenbank, bis die Arbeit fertig ist. „Bereit“ heißt deshalb: Es gibt
keinen Vermerk mehr, und jeder Worker hat danach geantwortet. Die Wartung endet nur von Hand.
"""
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from functools import wraps

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone
from ninja.errors import HttpError

from apps.system_settings.models import SystemSettings

from .models_maintenance import ActiveWork, Maintenance, MaintenanceCheck

logger = logging.getLogger(__name__)
audit = logging.getLogger("kikokon.api")

DOCTOR_ACTOR = "kikokon doctor"
# So lange gilt eine Erlaubnis ohne Verlängerung. Nach einem Absturz verzögert sie „bereit“ höchstens um diese Zeit.
LEASE = timedelta(minutes=10)
RESERVE = timedelta(minutes=1)
# Vermerke der Threads, die einen Lauf ausführen
RUN_LABELS = ("KI-Lauf", "Prüflauf im Worktree")
WAIT_PREFIX = "KIKokon ist in Wartung"
QUEUED_SUMMARY = "Wartet in der Warteschlange auf einen passenden Worker…"
CHECK_EVERY = timedelta(seconds=10)
WAKE_EVERY = timedelta(minutes=10)
CHECK_TIMEOUT_SECONDS = 5
# So lange gilt die Antwort eines Workers. Danach kann er ausgefallen sein. Länger als der Abfragetakt der Oberfläche.
CONFIRMED_FOR = timedelta(seconds=50)

# Schreibende Aufrufe am Worker, die nichts beginnen: lesen, beenden, schlafen legen, wecken.
HARMLESS_PATHS = frozenset({"/sleep", "/wake", "/repo/health"})


class MaintenanceActive(HttpError):
    """Die Wartung verhindert einen Start. Der Text ist für die Anzeige geeignet."""

    code = "maintenance"

    def __init__(self, reason=""):
        super().__init__(423, refusal_text(reason))


class AlreadyActive(Exception):
    pass


def _with_reason(reason):
    return f"{WAIT_PREFIX}: {reason.rstrip('.')}." if reason else f"{WAIT_PREFIX}."


def refusal_text(reason=""):
    return f"{_with_reason(reason)} Bitte nach dem Ende der Wartung erneut versuchen."


def is_active():
    return SystemSettings.automation_is_paused()


def _open():
    return Maintenance.objects.filter(ended_at__isnull=True).order_by("-started_at").first()


def reason():
    row = _open()
    return row.reason if row else ""


def wait_text():
    return f"{_with_reason(reason())} Geht nach dem Ende der Wartung weiter."


def wait_reason():
    """Sichtbarer Grund für alles, was wartet. Leer heißt: keine Wartung."""
    return wait_text() if is_active() else ""


def require_off():
    """Für Anfragen ohne Warteschlange: vor dem Speichern mit Grund ablehnen, statt sie zu verlieren."""
    if is_active():
        raise MaintenanceActive(reason())


def effective_since(moment):
    """Beginn einer Wartefrist: Während der Wartung läuft sie nicht, danach beginnt sie neu."""
    if moment is None:
        return None
    if is_active():
        return timezone.now()
    if _open():  # Ein älterer Doctor hat nur den Schalter gelöst, siehe tick.
        return timezone.now()
    ended = Maintenance.objects.order_by("-ended_at").values_list("ended_at", flat=True).first()
    return max(moment, ended) if ended else moment


# --- Erlaubnis für laufende Arbeit ----------------------------------------------------------------


def _locked(operation):
    from .worker_queue import lock_queue, queue_transaction

    return queue_transaction(lambda: operation(lock_queue()))()


class Permit:
    """Vermerk über laufende Arbeit. Er gehört dem Thread, der ihn geholt hat, und gilt für alles darin."""

    def __init__(self, label, worker_id=None, *, model=ActiveWork, record_id=None, expires_at=None):
        self.label, self.worker_id = str(label)[:200], worker_id
        self.model, self.record_id, self.expires_at = model, record_id, expires_at

    def _create(self, until):
        self.model = ActiveWork
        self.record_id = ActiveWork.objects.create(
            label=self.label, worker_id=self.worker_id, expires_at=until,
        ).pk

    def begin(self, duration=LEASE, *, still_open=None):
        """`still_open`: Ist die Arbeit schon anderswo als laufend vermerkt, darf sie auch in der Wartung weitergehen."""
        if self.record_id is not None:
            return self.extend(duration)

        def take(settings):
            until = timezone.now() + duration
            if settings.automation_paused and not (still_open and still_open()):
                raise MaintenanceActive(reason())
            self._create(until)
            return until

        self.expires_at = _locked(take)

    def extend(self, duration=LEASE):
        if self.record_id is None:
            return self.begin(duration)
        if self.expires_at - timezone.now() >= duration:
            return

        def renew(settings):
            now = timezone.now()
            until = now + duration + RESERVE
            # Ein abgelaufener Vermerk zählt nicht mehr für „bereit“. In der Wartung lebt er nicht wieder auf.
            if self.model.objects.filter(pk=self.record_id, expires_at__gt=now).update(expires_at=until):
                return until
            if settings.automation_paused:
                raise MaintenanceActive(reason())
            if not self.model.objects.filter(pk=self.record_id).update(expires_at=until):
                self._create(until)
            return until

        self.expires_at = _locked(renew)

    def pause(self):
        """Die Arbeit wartet nur noch und hält „bereit“ nicht auf. Weiter geht es mit `begin`."""
        self.end()

    def end(self):
        from .worker_service import worker_state_write

        if self.record_id is not None and self.model is ActiveWork:
            with worker_state_write():
                ActiveWork.objects.filter(pk=self.record_id).delete()
        self.record_id = None


_permit: ContextVar[Permit | None] = ContextVar("kikokon_maintenance_permit", default=None)


def current_permit():
    return _permit.get()


@contextmanager
def _holding(permit):
    token = _permit.set(permit)
    try:
        yield permit
    finally:
        _permit.reset(token)


@contextmanager
def work(label, *, worker_id=None, timeout_sec=0, still_open=None):
    """Einzige Erlaubnis für neue Arbeit außerhalb der Warteschlange. In der Wartung: MaintenanceActive.

    Wer schon eine Erlaubnis hat, führt seine Arbeit damit zu Ende.
    """
    duration = max(LEASE, timedelta(seconds=timeout_sec))
    held = _permit.get()
    if held is not None:
        held.extend(timedelta(seconds=timeout_sec) + RESERVE)
        yield held
        return
    permit = Permit(label, worker_id)
    permit.begin(duration, still_open=still_open)
    with _holding(permit):
        try:
            yield permit
        finally:
            permit.end()


@contextmanager
def covered(record):
    """Ein bereits unter der Sperre angelegter WorkerDirectRun gilt selbst als Erlaubnis."""
    if record is None or _permit.get() is not None:
        yield
        return
    with _holding(Permit("KI-Aufruf", record.worker_id, model=type(record), record_id=record.pk,
                         expires_at=record.expires_at)):
        yield


def keep():
    """Verlängert beim Abfragen eines langen Laufs. Die Erlaubnis soll nicht vor dem Nachlauf enden."""
    held = _permit.get()
    if held is not None and held.record_id is not None and held.expires_at - timezone.now() < LEASE / 2:
        try:
            held.extend(LEASE)
        except HttpError:
            logger.info("Vermerk über laufende Arbeit nicht verlängert.")


def guarded(label):
    """Dekorator: Der Aufruf braucht eine Erlaubnis und wird in der Wartung mit HTTP 423 und Grund abgelehnt."""
    def deco(fn):
        @wraps(fn)
        def run(*args, **kwargs):
            with work(label):
                return fn(*args, **kwargs)
        return run
    return deco


def run_wait_reason(run, execution_run=None):
    """Warum ein Automatiklauf gerade nicht weitergeht. Leer, solange sein KI-Lauf noch arbeitet."""
    if run.state != "ACTIVE" or (execution_run is not None and run_occupied(execution_run.pk)):
        return ""
    return wait_reason()


def automation_step(fn):
    """Dekorator für einen Schritt eines Automatiklaufs. In der Wartung bleibt der Lauf aktiv und wartet vor ihm."""
    @wraps(fn)
    def run(automation_run):
        if automation_run.state != "ACTIVE":
            return fn(automation_run)
        try:
            with work("Schritt eines Automatiklaufs"):
                return fn(automation_run)
        except MaintenanceActive:
            return "wait"
    return run


def continues_run(fn):
    """Dekorator für den Thread eines KI-Laufs (erstes Argument: Lauf-ID). Ein zugeteilter Lauf läuft zu Ende."""
    @wraps(fn)
    def run(run_id, *args, **kwargs):
        try:
            with work("KI-Lauf", still_open=lambda: run_occupied(run_id)):
                return fn(run_id, *args, **kwargs)
        except MaintenanceActive:
            logger.info("KI-Lauf %s wartet auf das Ende der Wartung.", run_id)
    return run


def run_occupied(run_id):
    from .models import AgentExecutionRun
    from .worker_selection import OCCUPIED

    return AgentExecutionRun.objects.filter(pk=run_id, status="PENDING").filter(OCCUPIED).exists()


def is_harmless(path):
    from .sandbox_service import READ_ACTIONS

    if path in HARMLESS_PATHS or (path.startswith("/jobs/") and path.endswith("/cancel")):
        return True
    return path.startswith("/worktree/") and path.removeprefix("/worktree/") in READ_ACTIONS


# --- Einschalten und beenden ----------------------------------------------------------------------


def _note(action, actor, text=""):
    audit.info("[AUDIT] maintenance | action=%s | user=%s | reason=%s", action, actor or "?", " ".join(text.split()))


def begin(text="", *, actor="", source=Maintenance.Source.APP):
    """Schaltet die Wartung ein. AlreadyActive, falls sie schon an ist."""
    text = " ".join((text or "").split())[:300]

    def switch(settings):
        now = timezone.now()
        if settings.automation_paused:
            raise AlreadyActive
        Maintenance.objects.filter(ended_at__isnull=True).update(ended_at=now)
        row = Maintenance.objects.create(reason=text, actor=(actor or "")[:150], source=source, started_at=now)
        SystemSettings.objects.filter(pk=settings.pk).update(automation_paused=True, updated_at=now)
        _hold_waiting(now)
        return row

    row = _locked(switch)
    _note("on", actor, text)
    return row


def end(*, actor="", dispatch=True):
    """Beendet die Wartung. False, falls sie nicht an war. Ohne `dispatch` übernimmt der Watchdog des Servers alles Weitere."""
    def switch(settings):
        now = timezone.now()
        was_active = settings.automation_paused
        SystemSettings.objects.filter(pk=settings.pk).update(automation_paused=False, updated_at=now)
        Maintenance.objects.filter(ended_at__isnull=True).update(ended_at=now, ended_by=(actor or "")[:150])
        if was_active:
            _release_waiting(now)
        return was_active

    was_active = _locked(switch)
    if was_active:
        _note("off", actor)
        if dispatch:
            from .worker_queue import dispatch as assign

            assign()
            _catch_up()
    return was_active


def _catch_up():
    """Holt nach, was in der Wartung ruhte und keinen eigenen Takt hat.

    Der Watchdog ruft das auch nach einem Ende über den Doctor und nach einem Neustart auf. Wiederholen schadet nicht.
    """
    from apps.notifications import service as notifications
    from apps.projects.dummy_stage import catch_up_previews

    reminded = Maintenance.objects.filter(
        reminded_at__isnull=False, ended_at__gt=timezone.now() - timedelta(days=1),
    ).order_by("-ended_at").first()
    if reminded:
        notifications.halt_ended(reminded, "erledigt")
    catch_up_previews()


def _waiting_entries():
    from .models import WorkerQueueEntry

    return WorkerQueueEntry.objects.filter(state=WorkerQueueEntry.State.WAITING, run__status="PENDING")


def _hold_waiting(now):
    """Alle wartenden Läufe zeigen den Grund. Ihre Höchstwartezeit beginnt nach der Wartung neu."""
    from .models import AgentExecutionRun

    entries = _waiting_entries()
    entries.update(held_at=now)
    AgentExecutionRun.objects.filter(pk__in=list(entries.values_list("run_id", flat=True))).update(summary=wait_text())


def _release_waiting(now):
    from .models import AgentExecutionRun

    entries = _waiting_entries()
    entries.update(held_at=now)
    AgentExecutionRun.objects.filter(
        pk__in=list(entries.values_list("run_id", flat=True)), summary__startswith=WAIT_PREFIX,
    ).update(summary=QUEUED_SUMMARY)


def hold_queue():
    """Statt einer Zuteilung (unter der Sperre der Warteschlange): Wartendes behält Platz, Grund und Frist."""
    from .models import AgentExecutionRun

    now = timezone.now()
    entries = _waiting_entries()
    entries.filter(Q(held_at__isnull=True) | Q(held_at__lt=now - timedelta(minutes=1))).update(held_at=now)
    text = wait_text()
    AgentExecutionRun.objects.filter(
        pk__in=list(entries.values_list("run_id", flat=True)),
    ).exclude(summary=text).update(summary=text)


# --- Was läuft noch? ------------------------------------------------------------------------------


def _item(label, worker="", detail=""):
    return {"label": label, "worker": worker or "", "detail": detail or ""}


def open_items():
    """Alles, was noch läuft und worauf „bereit“ wartet. Liest nur die Datenbank.

    Läufe werden vor den Vermerken gelesen: Der Thread eines Laufs hält seinen Vermerk über dessen Ende hinaus.
    """
    from apps.projects import services_apex, services_container
    from apps.projects.models import ApexJob, ApexPreview, ContainerJob

    from .models import AgentExecutionRun, RetiredWorktree, TaskWorkerBinding, VerifyRun
    from .models_workers import WorkerDirectRun, WorkerRepoSetup
    from .worker_selection import OCCUPIED

    now = timezone.now()
    items = [
        _item(run.title or "KI-Lauf", run.worker.name if run.worker else "")
        for run in AgentExecutionRun.objects.filter(status="PENDING").filter(OCCUPIED).select_related("worker").only(
            "title", "worker__name",
        )
    ]
    has_runs = bool(items)
    if VerifyRun.objects.filter(state="RUNNING", execution_run__isnull=True).exists():
        items.append(_item("Prüflauf im Worktree"))
    items += [
        _item("KI-Aufruf ohne Warteschlange", row.worker.name)
        for row in WorkerDirectRun.objects.filter(expires_at__gt=now).select_related("worker")
    ]
    items += [
        _item("Repo wird angelegt", row.worker.name)
        for row in WorkerRepoSetup.objects.filter(
            status="RUNNING", started_at__gt=now - WorkerRepoSetup.TIMEOUT,
        ).select_related("worker")
    ]
    for model in (TaskWorkerBinding, RetiredWorktree):
        items += [
            _item("Worktree wird aufgeräumt", row.worker.name)
            for row in model.objects.filter(cleanup_until__gt=now).select_related("worker")
        ]
    if ApexJob.objects.filter(status="RUNNING").exclude(pk__in=services_apex.stale_jobs(now)).exists():
        items.append(_item("APEX-Auftrag"))
    if ApexPreview.objects.filter(status="running", next_attempt_at__gt=now).exists():
        items.append(_item("APEX-Vorschau"))
    if ContainerJob.objects.filter(status="RUNNING").exclude(pk__in=services_container.stale_jobs(now)).exists():
        items.append(_item("Container-Auftrag"))
    items += [
        _item(row.label, row.worker.name if row.worker else "")
        for row in ActiveWork.objects.filter(expires_at__gt=now).select_related("worker").order_by("started_at")
        if not (has_runs and row.label in RUN_LABELS)  # Der Lauf selbst steht schon in der Liste.
    ]
    return items


# --- Antworten der Worker -------------------------------------------------------------------------


def _targets():
    """Eingeschaltete Worker, sonst der einzelne Worker aus den Umgebungsvariablen (None)."""
    from .models import Worker
    from .worker_service import WorkerService, is_cli_worker_enabled

    if not is_cli_worker_enabled():
        return []
    workers = list(Worker.objects.all())
    if workers:
        return [worker for worker in workers if not worker.is_off]
    try:
        return [None] if WorkerService().base_url else []
    except ValidationError:
        return []


def _answered(check):
    return bool(check and check.answered_at and check.answered_at > timezone.now() - CONFIRMED_FOR)


def _confirmed(check):
    """Nur eine frische Antwort mit ausdrücklich null Jobs zählt. Eine fehlende Zahl belegt nichts."""
    return _answered(check) and check.active_jobs == 0


def check_workers():
    """Fragt im Hintergrund jeden Worker, höchstens alle zehn Sekunden. Auch eine Bestätigung wird so aufgefrischt."""
    from .router import run_in_background

    row = _open()
    if not is_active() or row is None:
        return
    now = timezone.now()
    for worker in _targets():
        check, _ = MaintenanceCheck.objects.get_or_create(maintenance=row, worker=worker)
        claimed = MaintenanceCheck.objects.filter(pk=check.pk).filter(
            Q(asked_at__isnull=True) | Q(asked_at__lte=now - CHECK_EVERY),
        ).update(asked_at=now)
        if claimed:
            run_in_background(_ask_worker, check.pk)


def _ask_worker(check_id):
    from django.db import close_old_connections

    from .worker_service import WorkerService, is_agent_reachable

    try:
        check = MaintenanceCheck.objects.select_related("worker").get(pk=check_id)
        # Erst danach gefragt zählt die Antwort: In der Wartung kann dazwischen nichts mehr beginnen.
        idle = not open_items()
        try:
            client = WorkerService(check.worker)
            status = client.get_status(timeout=CHECK_TIMEOUT_SECONDS)
            paused = check.worker is not None and check.worker.wake_paused  # Weckabstand je Worker (TW-743)
            if not is_agent_reachable(status) and idle and not paused and client.can_wake() and _claim_wake(check):
                client.wake(wait_for_online=True, limited=True)
                status = client.get_status(timeout=CHECK_TIMEOUT_SECONDS)
        except ValidationError:
            status = {}
        reachable = bool(is_agent_reachable(status))
        jobs = status.get("active_jobs") if reachable else None
        jobs = jobs if isinstance(jobs, int) and not isinstance(jobs, bool) and jobs >= 0 else None

        def store(settings):
            if settings.automation_paused:
                MaintenanceCheck.objects.filter(pk=check_id, maintenance__ended_at__isnull=True).update(
                    reachable=reachable, active_jobs=jobs,
                    answered_at=timezone.now() if reachable and idle else None,
                )

        _locked(store)
    except MaintenanceCheck.DoesNotExist:
        pass
    except Exception:
        logger.exception("Worker während der Wartung nicht geprüft")
    finally:
        close_old_connections()


def _claim_wake(check):
    """Ein schlafender Worker wird für die Frage geweckt. Ein Weckruf startet keine Arbeit."""
    now = timezone.now()
    return MaintenanceCheck.objects.filter(pk=check.pk).filter(
        Q(wake_at__isnull=True) | Q(wake_at__lte=now - WAKE_EVERY),
    ).update(wake_at=now)


def _worker_states(row):
    checks = {check.worker_id: check for check in row.checks.all()} if row else {}
    states = []
    for worker in _targets():
        check = checks.get(worker.pk if worker else None)
        name = worker.name if worker else "Worker"
        if _confirmed(check):
            state, text = "READY", "Hat geantwortet, dort läuft nichts."
        elif check and check.reachable and check.active_jobs:
            state, text = "BUSY", f"Meldet noch laufende Jobs ({check.active_jobs})."
        elif check and check.reachable is False:
            state, text = "UNREACHABLE", "Nicht erreichbar. Ob dort noch etwas läuft, ist unbekannt."
        elif _answered(check) and check.active_jobs is None:
            state, text = "WAITING", "Ob dort noch etwas läuft, ist unbekannt. Bitte den Worker aktualisieren."
        else:
            state, text = "WAITING", "Antwort steht noch aus."
        states.append({"name": name, "state": state, "text": text})
    return states


# --- Stand für Oberfläche und API -----------------------------------------------------------------


def _running_commit():
    return (os.getenv("CI_COMMIT_SHA") or "").strip().lower()


def _promote_done(row):
    """Die neue Version läuft. Vorher wäre das Ende zu früh: Der Neustart träfe die gerade begonnenen Läufe."""
    if row is None or row.promote_state != Maintenance.Promote.STARTED:
        return False
    running = _running_commit()
    return not running or running == row.promote_commit or running != row.promoted_from


def status(with_running=False):
    """`with_running`: laufende Arbeit auch ohne Wartung nennen, für die Warnung vor einem Promote."""
    active = is_active()
    row = _open() if active else None
    items = open_items() if active or with_running else []
    workers = _worker_states(row) if active else []
    ready = active and not items and all(worker["state"] == "READY" for worker in workers)
    hours = SystemSettings.get_solo().maintenance_reminder_hours if active else 0
    started = row.started_at if row else None
    return {
        "active": active,
        "reason": row.reason if row else "",
        "actor": (row.actor or (DOCTOR_ACTOR if row.source == Maintenance.Source.DOCTOR else "")) if row else (
            DOCTOR_ACTOR if active else ""),
        "source": row.source if row else (Maintenance.Source.DOCTOR if active else ""),
        "started_at": started,
        "ready": ready,
        "running": items,
        "workers": workers,
        "waiting": _waiting_entries().count() if active else 0,
        "suggest_end": active and _promote_done(row),
        "promote_state": row.promote_state if row else "",
        "overdue": bool(started and hours and timezone.now() - started >= timedelta(hours=hours)),
    }


def note_promote(state, commit=""):
    """Merkt das Ergebnis eines Promotes von KIKokon. Nach einem Fehlschlag schlägt nichts das Ende vor."""
    Maintenance.objects.filter(ended_at__isnull=True).update(
        promote_state=state, promote_commit=(commit or "").lower(), promoted_from=_running_commit(),
    )


# --- Hintergrundtakt ------------------------------------------------------------------------------


def _adopt(settings):
    """Gleicht die Angaben mit dem Schalter ab, falls ein älterer `kikokon doctor` nur ihn geändert hat."""
    now = timezone.now()
    row = _open()
    if settings.automation_paused and row is None:
        Maintenance.objects.create(source=Maintenance.Source.DOCTOR, started_at=min(settings.updated_at, now))
    elif not settings.automation_paused and row is not None:
        Maintenance.objects.filter(ended_at__isnull=True).update(ended_at=now)
        _release_waiting(now)


def tick():
    """Watchdog des Servers. Beendet die Wartung nie."""
    ActiveWork.objects.filter(expires_at__lte=timezone.now() - timedelta(days=1)).delete()
    if is_active() != bool(_open()):
        _locked(_adopt)
    if not is_active():
        _catch_up()
        return
    check_workers()
    _remind()


def _remind():
    row = _open()
    hours = SystemSettings.get_solo().maintenance_reminder_hours
    if row is None or not hours or timezone.now() - row.started_at < timedelta(hours=hours):
        return
    # Nur ein Prozess erinnert, und nur einmal je Wartung.
    if Maintenance.objects.filter(pk=row.pk, reminded_at__isnull=True).update(reminded_at=timezone.now()):
        from apps.notifications import service as notifications

        notifications.emit(
            "halt", row, code="MAINTENANCE", gruppe="entscheidung", aktionen=["end"],
            text=f"Die Wartung läuft seit mehr als {hours} Stunden. Bis zum Ende startet nichts Neues.",
        )
