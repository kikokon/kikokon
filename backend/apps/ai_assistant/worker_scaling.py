"""Benötigte Worker berechnen, überzählige leeren und die Werte für den Cluster ausgeben (TW-768).

Der Hintergrundtakt leert und schaltet unter der Sperre der Warteschlange. Der Endpunkt liest nur und rechnet
jedes Mal neu aus der Datenbank. Was sich nicht sicher bestimmen lässt, ist ein Fehler und nie eine 0.
Ob ein Worker noch gebraucht wird, sagt allein worker_bindings.hold_reasons.
"""
import hmac
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.system_settings.models import SystemSettings
from config.auth import ROLE_ADMIN, allow_roles, role_exempt

from . import worker_bindings, worker_queue, worker_selection
from .models import AgentExecutionRun, Worker, WorkerQueueEntry
from .worker_service import TOKEN_REJECTED_MESSAGE, WorkerService, worker_state_write

logger = logging.getLogger(__name__)
router = Router(tags=["Worker"])

ACTIVE, DRAINING, OFF = Worker.OperatingState.values
# Mindestens ein Takt des Watchdogs (automation.WATCHDOG_SECONDS). Die Zeit zählt, weil jeder Serverprozess taktet.
RECHECK_AFTER = timedelta(seconds=60)
# Älter darf der letzte erfolgreiche Takt nicht sein, sonst gibt es keinen Wert.
STALE_AFTER = timedelta(minutes=5)
# So lange bleibt ein angeforderter Worker an: genug für den Start des Pods und einen neuen Versuch.
DEMAND_FOR = timedelta(minutes=15)
# Der Cluster fragt oft nach. Derselbe Grund steht je Serverprozess höchstens so oft im Log.
WARN_EVERY_SECONDS = 600
_warned: dict[str, float] = {}


def _warn(reason) -> None:
    now = time.monotonic()
    if reason not in _warned or now - _warned[reason] >= WARN_EVERY_SECONDS:
        _warned[reason] = now
        logger.warning("Keine Werte zum Skalieren der Worker: %s", reason)


class ScalingUnavailable(Exception):
    """Es gibt keinen sicheren Wert. Der Text ist für Anzeige und Antwort geeignet."""


class ScalingDisabled(ScalingUnavailable):
    """Gewollt ausgeschaltet, also nichts für das Log."""


@dataclass
class Plan:
    workers: list
    # Diese Worker bleiben an, davon nehmen die in `accepting` neue Läufe an.
    on: set = field(default_factory=set)
    accepting: set = field(default_factory=set)
    # In der Reihenfolge, in der die Rechnung sie einschaltet. Der wichtigste steht vorn.
    chosen: list = field(default_factory=list)
    holding: set = field(default_factory=set)
    warnings: list = field(default_factory=list)


def value_key(worker_id) -> str:
    """Name des Werts in der Antwort. Er bleibt gleich, solange der Worker eingetragen ist."""
    return f"worker_{worker_id}"


def _runs(count) -> str:
    return "1 wartender Lauf" if count == 1 else f"{count} wartende Läufe"


def _unbound_entries():
    """Wartende Läufe, die noch auf keinen Worker festgelegt sind. Je Task zählt einer, der nächste folgt ihm."""
    tasks = set()
    for entry in WorkerQueueEntry.objects.filter(
        state=WorkerQueueEntry.State.WAITING, run__status="PENDING", run__worker_job_id="",
    ).select_related("run__task").defer("start_parameters_enc"):
        worker_queue.resolve_binding(entry)
        task_id = entry.run.task_id
        if entry.worker_bound or task_id in tasks or (task_id and worker_queue.task_starting(entry.run)):
            continue
        if task_id:
            tasks.add(task_id)
        yield entry


def _has_wake_path(worker) -> bool:
    try:
        return WorkerService(worker).has_wake_path()
    except ValidationError:  # Adresse nicht mehr freigegeben
        return False


def _unresponsive(worker, now) -> bool:
    """Eingeschaltet, hatte Zeit zum Starten und antwortet nicht. Ein schlafender Worker, den KIKokon wecken kann, zählt nicht."""
    if worker.is_off:
        return False
    if worker.config_problem:  # KIKokon kann ihn nicht ansprechen, egal was er zuletzt gemeldet hat (TW-806).
        return True
    if worker.reachable is not False:
        return False
    if worker.token_rejected:  # Er läuft schon, Warten hilft nicht.
        return True
    # Die Zeit zum Starten zählt ab dem Einschalten. Leeren unterbricht sie nicht und beginnt sie nicht neu.
    if worker.started_at and worker.started_at > now - DEMAND_FOR:
        return False
    return not _has_wake_path(worker)


def _wake_failed(workers, now) -> set:
    """Worker, die ein lange wartender Lauf oder ein schon gestarteter Job vergeblich geweckt hat (TW-857).

    Ein schlafender Worker allein ist kein Ausfall. Erst der vermerkte Weckversuch und die Zeit zum Starten zählen.
    Das Ergebnis dient nur der Anzeige: Der Worker behält seinen Platz, damit kein laufender Job verloren geht.
    """
    since = now - DEMAND_FOR
    by_id = {worker.pk: worker for worker in workers}

    def tried(entry):
        # Je Weckabstand weckt nur ein Aufrufer für alle wartenden Läufe (TW-743).
        worker = by_id.get(entry.run.worker_id)
        if worker and worker.wake_since and worker.wake_since > since:
            return False  # Auch nach langem Warten braucht der Worker ab dem ersten Versuch Zeit zum Starten.
        shared = worker and worker.last_wake_at and worker.last_wake_at >= entry.arrived_at
        return bool(entry.run.resume_context.get("wake_attempted") or shared)

    def job_woken(run):
        # Nicht der Zeitpunkt am Lauf: Er kann aus einem früheren Ausfall stammen.
        worker = by_id.get(run.worker_id)
        return worker.wake_since if worker else None

    waiting = {
        entry.run.worker_id
        for entry in WorkerQueueEntry.objects.filter(
            state=WorkerQueueEntry.State.WAITING, run__status="PENDING", run__worker_job_id="",
            run__worker__reachable=False, arrived_at__lte=since,
        ).select_related("run").only("held_at", "arrived_at", "run__worker_id", "run__resume_context")
        if tried(entry) and (entry.held_at is None or entry.held_at <= since)
    }
    running = {
        run.worker_id
        for run in AgentExecutionRun.objects.filter(status="PENDING", worker__reachable=False)
        .exclude(worker_job_id="").only("worker_id")
        if (woken := job_woken(run)) and woken <= since
    }
    return {
        worker.pk for worker in workers
        if worker.pk in waiting | running and not worker.is_off
        and (worker.started_at is None or worker.started_at <= since)
        and (worker.status_checked_at is None or worker.status_checked_at <= since)
    }


def _failed_before(worker) -> bool:
    """Aus, und beim letzten Mal unbrauchbar. Er startet erst nach den anderen, sonst käme nie ein Ersatz an die Reihe."""
    return worker.is_off and (
        worker.token_rejected or (worker.reachable is False and not _has_wake_path(worker))
    )


def _switched_off(worker, now) -> bool:
    """Aus und lange genug, um 0 zu melden. Der Takt wartet damit schon, bevor er selbst ausschaltet."""
    return worker.is_off and (
        worker.state_automatic or worker.state_changed_at is None or worker.state_changed_at <= now - RECHECK_AFTER
    )


def _wait_for_place(plan, now, highest) -> None:
    """Ein neuer Worker startet erst, wenn dafür ein anderer wirklich 0 meldet (TW-857).

    Sonst liefen beim Ersatz beide zugleich, und die Höchstzahl wäre überschritten. Wer noch etwas hält, bleibt an.
    """
    running = {worker.pk for worker in plan.workers if not _switched_off(worker, now)} | (plan.on & plan.holding)
    starting = [pk for pk in plan.chosen if pk not in running]
    for pk in starting[max(highest - len(running), 0):]:
        plan.on.discard(pk)
        plan.accepting.discard(pk)


def _occupied_by(plan, held, named) -> str:
    """Wer die Plätze sonst noch belegt und warum, damit eine blockierte Arbeit nie ohne Erklärung bleibt."""
    return " ".join(
        f"{worker.name} ("
        + (" ".join(reason.text for reason in held[worker.pk])
           or ("wird von Hand geleert" if worker.closed_by_hand else "wird für andere Arbeit gebraucht"))
        + ")"
        for worker in plan.workers if worker.pk in plan.on and worker.pk not in named
    )


def _blocked_places(plan, held, unresponsive, asleep, silent, highest) -> dict[int, str]:
    """Worker, die nichts ausführen können und einem Ersatz den Platz nehmen (TW-857).

    Sie halten noch Arbeit, oder ein Lauf wartet nach vergeblichem Wecken weiter auf sie. `silent` antworten nicht und
    lassen sich wecken. Ob sie nur schlafen, ist offen, weil die blockierte Arbeit sie nicht braucht und nicht weckt.

    Die Höchstzahl gilt trotzdem: Sie begrenzt Kosten und Lizenzen. Deshalb nennt KIKokon Worker und Abhilfe.
    """
    if len(plan.on) < highest or all(worker.pk in plan.on or worker.closed_by_hand for worker in plan.workers):
        return {}
    place = "den einzigen Platz" if highest == 1 else f"einen von {highest} Plätzen"
    notes = {}
    for worker in plan.workers:
        if worker.pk not in plan.holding and not (worker.pk in asleep and worker.pk in plan.on):
            continue
        if worker.closed_by_hand and worker.is_off:
            state, action = "ist aber von Hand ausgeschaltet", "ihn auf „Normalbetrieb“ stellen"
        elif worker.pk in asleep and worker not in unresponsive:
            state, action = "antwortet aber trotz Wecken nicht", "Gerät, Weckweg und Adresse prüfen"
        elif worker not in unresponsive and worker.pk in silent:
            state, action = "antwortet aber nicht (schläft oder ausgefallen)", "Gerät prüfen, die Arbeit abschließen"
        elif worker not in unresponsive:
            continue
        elif worker.config_problem:
            state, action = "KIKokon kann ihn aber nicht ansprechen", "seine Konfiguration berichtigen"
        elif worker.token_rejected:
            state, action = "sein Token passt aber nicht", "das Token abgleichen"
        else:
            state, action = "antwortet aber nicht", "Pod und Adresse prüfen"
        reasons = " ".join(reason.text for reason in held[worker.pk])
        work = "Er hält noch Arbeit" if reasons else "Ein Lauf wartet auf ihn, er"
        notes[worker.pk] = (
            f"{worker.name} blockiert {place}: {work}{',' if reasons else ''} {state}. Ein Ersatz startet nicht. "
            f"Bitte {action} oder die Höchstzahl erhöhen. {reasons}".rstrip()
        )
    return notes


def _plan(config) -> Plan:
    """Rechnet nur lesend, welche Worker an bleiben. Reihenfolge: haltende, angeforderte, für Läufe, Mindestzahl."""
    workers = list(Worker.objects.prefetch_related("projects"))
    if not workers:
        raise ScalingUnavailable("Es ist kein Worker eingetragen.")
    now = timezone.now()
    unresponsive = [worker for worker in workers if _unresponsive(worker, now)]
    failed = {worker.pk for worker in workers if _failed_before(worker)}
    silent = {
        worker.pk for worker in workers if worker.reachable is False and not worker.is_off
        and not (worker.started_at and worker.started_at > now - DEMAND_FOR)
    }
    for worker in workers:
        if worker.status_checked_at is None and not worker.capabilities:
            worker.reachable = False  # Noch nie erreicht: Was er kann, zeigt erst sein Start.
    highest = min(config.worker_scaling_max, len(workers))
    lowest = min(config.worker_scaling_min, highest)
    plan = Plan(workers)
    held_by = {worker.pk: worker_bindings.hold_reasons(worker) for worker in workers}
    plan.holding = {pk for pk, reasons in held_by.items() if reasons}
    by_hand = [worker for worker in workers if worker.closed_by_hand]
    # Laufende Worker zuerst, damit keiner ohne Grund wechselt. Sonst gilt die eingestellte Reihenfolge.
    # Einen gestörten Worker kann KIKokon nicht ansprechen: Er steht hinten und nimmt keinem gesunden den Platz.
    automatic = sorted(
        (worker for worker in workers if not worker.closed_by_hand),
        key=lambda worker: (
            bool(worker.config_problem), (ACTIVE, DRAINING, OFF).index(worker.operating_state), worker.pk in failed,
        ),
    )
    plan.on = plan.holding | {worker.pk for worker in by_hand if not worker.is_off}
    # Halten geht vor Höchstzahl. Die überzähligen nehmen aber nichts Neues mehr an, damit sie leer werden.
    held = [worker.pk for worker in automatic if worker.pk in plan.on]
    plan.accepting = set(held[:max(highest - len(plan.on) + len(held), lowest)])

    def switch_on(worker) -> bool:
        if worker.pk in plan.on or len(plan.on) >= highest:
            return False
        plan.on.add(worker.pk)
        plan.accepting.add(worker.pk)
        plan.chosen.append(worker.pk)
        return True

    refused_call = False
    for worker in automatic:
        if worker.wanted_until and worker.wanted_until > now and not switch_on(worker) \
                and worker.pk not in plan.accepting:
            refused_call = True
            plan.warnings.append(
                f"{worker.name} wird für einen Aufruf gebraucht, darf wegen der Höchstzahl {highest} aber nichts annehmen."
            )
    slots = worker_selection.free_slots(workers)
    checked = {worker.pk: worker.status_checked_at for worker in workers}
    for worker in unresponsive:
        slots[worker.pk] = 0
        plan.warnings.append(
            f"{worker.name}: {problem} Seine Plätze zählen nicht."
            if (problem := worker.config_problem or (TOKEN_REJECTED_MESSAGE if worker.token_rejected else ""))
            else f"{worker.name} antwortet nicht. Seine Plätze zählen nicht. Bitte Pod und Adresse prüfen."
        )
    unusable, blocked = Counter(), 0
    for entry in _unbound_entries():
        suitable = worker_selection.compatible_workers(entry, workers)
        refused = [worker for worker in suitable if worker_selection.refusal_for(worker, entry)]
        usable = {worker.pk for worker in suitable if not worker.closed_by_hand and worker not in refused}
        if not usable:
            unusable[worker_selection.refusal_for(refused[0], entry) if refused
                     else worker_selection.closed_message(suitable) if suitable
                     else worker_selection.missing_agent(entry, workers) or "Kein Worker hat die nötige Fähigkeit."] += 1
            continue
        wake_pause = worker_queue.retry_constraints(entry.run, now, checked, slots)
        reachable = any(worker.pk in usable and worker.accepts_run() and worker.reachable for worker in suitable)
        available = set()
        for worker in suitable:
            if worker.pk not in usable:
                continue
            if worker.reachable is False and reachable and not worker.is_off:
                continue
            # Nach dem Einschalten wird der Status erst neu geprüft.
            if worker_selection.has_free_slot(
                worker, slots, entry, wake_pause=wake_pause, allow_unknown=len(workers) == 1 or worker.is_off,
            ):
                available.add(worker.pk)
        target = next((worker for worker in workers if worker.pk in available & plan.accepting), None)
        if target is None:
            target = next((worker for worker in automatic
                           if worker.pk in available and switch_on(worker)), None)
        if target is not None:
            slots[target.pk] -= 1
        elif usable - plan.on:
            blocked += 1
    for worker in automatic:
        if len(plan.accepting) >= lowest:
            break
        switch_on(worker)
    for worker in by_hand:
        if len(plan.on) >= lowest:
            break
        plan.chosen.append(worker.pk)
        plan.on.add(worker.pk)  # Von Hand ausgeschaltet: Er bleibt nur wegen der Mindestzahl an.

    if config.worker_scaling_max > len(workers):
        plan.warnings.append(
            f"Die Höchstzahl {config.worker_scaling_max} ist größer als die Zahl der eingetragenen Worker. "
            f"Es gelten höchstens {highest}."
        )
    if len(plan.on) > highest:
        names = ", ".join(worker.name for worker in workers if worker.pk in plan.on)
        plan.warnings.append(
            f"Mehr Worker an als die Höchstzahl {highest}, weil sie noch gebraucht werden oder von Hand geleert "
            f"werden: {names}."
        )
    demand = bool(blocked or refused_call)
    notes = _blocked_places(
        plan, held_by, unresponsive, _wake_failed(workers, now), silent if demand else set(), highest,
    )
    plan.warnings += notes.values()
    if demand and (others := _occupied_by(plan, held_by, notes)):
        plan.warnings.append(f"Die Höchstzahl {highest} ist erreicht. Belegt von: {others}")
    if not plan.accepting:
        plan.warnings.append("Kein Worker nimmt neue Läufe an. Bitte mindestens einen auf „Normalbetrieb“ stellen.")
    named = " ".join(plan.warnings)
    plan.warnings += [
        f"{_runs(count)} ohne nutzbaren Worker" + (". Der Grund steht oben." if reason in named else f": {reason}")
        for reason, count in unusable.items()
    ]
    if blocked:
        plan.warnings.append(f"{_runs(blocked)} über der Höchstzahl {highest}: Kein weiterer Worker darf starten.")
    _wait_for_place(plan, now, highest)
    return plan


# --- Hintergrundtakt -----------------------------------------------------------------------------


def _set_state(worker, state, now) -> None:
    fields = worker_queue.state_fields(worker, state, automatic=state != ACTIVE)
    Worker.objects.filter(pk=worker.pk).update(**{**fields, "state_changed_at": now})


def _apply(plan, now) -> None:
    for worker in plan.workers:
        if worker.closed_by_hand:
            continue
        state = worker.operating_state
        if worker.pk in plan.accepting:
            if state != ACTIVE:
                _set_state(worker, ACTIVE, now)
        elif worker.pk in plan.holding or state == ACTIVE:
            # Solange etwas hält, beginnt die Wartezeit in jedem Takt neu.
            _set_state(worker, DRAINING, now)
        elif state == DRAINING and (worker.state_changed_at is None or worker.state_changed_at <= now - RECHECK_AFTER):
            _set_state(worker, OFF, now)


@worker_queue.queue_transaction
def _tick() -> None:
    config = worker_queue.lock_queue()
    now = timezone.now()
    if not config.worker_scaling_enabled:
        for worker in Worker.objects.filter(state_automatic=True):
            _set_state(worker, ACTIVE, now)
        return
    if Worker.objects.exists():
        _apply(_plan(config), now)
    SystemSettings.objects.filter(pk=config.pk).update(worker_scaling_checked_at=now)


def tick() -> None:
    """Ausgeschaltet nimmt der Takt nur eigene Eingriffe zurück und fasst sonst nichts an."""
    enabled = SystemSettings.objects.filter(pk=1, worker_scaling_enabled=True).exists()
    if enabled or Worker.objects.filter(state_automatic=True).exists():
        _tick()


def request(workers) -> None:
    """Ein Aufruf ohne Warteschlange braucht einen dieser Worker. Von Hand geschlossene bleiben unberührt."""
    closed = [worker.pk for worker in workers if worker.state_automatic and worker.operating_state != ACTIVE]
    if closed:
        with worker_state_write():
            Worker.objects.filter(pk=closed[0], state_automatic=True).update(wanted_until=timezone.now() + DEMAND_FOR)


# --- Ausgabe -------------------------------------------------------------------------------------


def _current():
    """Plan und Wert je Worker. 0 gibt es nur für ausgeschaltete Worker, die der Plan nicht braucht."""
    config = SystemSettings.objects.filter(pk=1).first()
    if config is None or not config.worker_scaling_enabled:
        raise ScalingDisabled("Das automatische Skalieren der Worker ist ausgeschaltet.")
    plan = _plan(config)
    now = timezone.now()
    checked = config.worker_scaling_checked_at
    if checked is None or not now - STALE_AFTER <= checked <= now + STALE_AFTER:
        raise ScalingUnavailable("Der Hintergrundtakt hat den Stand der Worker noch nicht oder zu lange nicht geprüft.")
    off = {
        worker.pk for worker in plan.workers
        if worker.pk not in plan.on and _switched_off(worker, now)
    }
    # Hat der Takt während der Berechnung einen Worker eingeschaltet, zählt das schon.
    off &= set(Worker.objects.filter(pk__in=off, operating_state=OFF).values_list("pk", flat=True))
    return plan, {worker.pk: int(worker.pk not in off) for worker in plan.workers}


def _checked():
    try:
        return _current()
    except ScalingDisabled:
        raise
    except ScalingUnavailable as exc:
        _warn(str(exc))
        raise
    except Exception as exc:
        _warn(type(exc).__name__)
        raise ScalingUnavailable("Die benötigten Worker lassen sich gerade nicht sicher bestimmen.") from None


def current_values() -> dict[str, int]:
    return {value_key(pk): value for pk, value in _checked()[1].items()}


class ScalingWorkerOut(Schema):
    id: int
    name: str
    key: str
    value: int


class ScalingOverviewOut(Schema):
    error: str
    token_set: bool
    warnings: list[str]
    workers: list[ScalingWorkerOut]


def overview() -> dict:
    result = {"error": "", "token_set": bool(settings.KIKOKON_SCALING_TOKEN), "warnings": [], "workers": []}
    try:
        plan, values = _checked()
    except ScalingUnavailable as exc:
        return {**result, "error": str(exc)}
    return {**result, "warnings": plan.warnings, "workers": [
        {"id": worker.pk, "name": worker.name, "key": value_key(worker.pk), "value": values[worker.pk]}
        for worker in plan.workers
    ]}


@router.get("", auth=None, response=dict[str, int])
@role_exempt("Der Cluster benötigt den ausschließlich für diese Werte gültigen Bearer-Token.")
def scaling_values(request):
    """Je Worker 1 (wird gebraucht) oder 0. Jeder Zweifel ist ein Fehler."""
    token = settings.KIKOKON_SCALING_TOKEN
    sent = request.headers.get("Authorization", "").encode("utf-8", "replace")
    if not token or not hmac.compare_digest(sent, f"Bearer {token}".encode()):
        raise HttpError(401, "Unauthorized")
    try:
        return current_values()
    except ScalingUnavailable as exc:
        response = JsonResponse({"detail": str(exc)}, status=503)
        # Sonst stünde jede Abfrage als ERROR im Log und zählte als API-Fehler. Was zählt, meldet _warn.
        response.self_reported = response._has_been_logged = True
        return response


@router.get("/overview", response=ScalingOverviewOut)
@allow_roles(ROLE_ADMIN, require_authenticated=True)
def scaling_overview(request):
    return overview()
