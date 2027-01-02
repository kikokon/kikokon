"""Worker-Auswahl für Sonderaufrufe und Zuteilungen unter der Warteschlangensperre."""
from collections import Counter
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from config.cli_adapters import get_adapter, installed_agents

from . import worker_access
from .check_tasks import is_check_task
from .models import AgentExecutionRun, Worker, WorkerQueueEntry
from .worker_service import TOKEN_REJECTED_MESSAGE, WorkerService


class SpecialWorkerError(ValueError):
    """Der Sonderaufruf kann aktuell nicht ausgeführt werden."""

    def __init__(self, message, *, status=None, sleeping=False):
        super().__init__(message)
        self.status = status
        self.sleeping = sleeping


class MissingSpecialCapability(SpecialWorkerError):
    """Kein zulässiger Worker meldet die geforderte Fähigkeit."""


class WorkerClosed(ValueError):
    """Alle infrage kommenden Worker werden geleert oder sind absichtlich ausgeschaltet."""

    def __init__(self, workers, problem=""):
        super().__init__(closed_message(workers, problem))
        self.workers = workers


class NoSuitableWorker(WorkerClosed):
    """Agent oder Projektzuordnung schließen alle Worker aus. Einen Worker zu starten, hilft nicht."""

    def __init__(self, message):
        ValueError.__init__(self, message)
        self.workers = []


def first_config_problem(workers):
    return next((problem for worker in workers if (problem := worker.config_problem)), "")


def closed_message(workers, problem=""):
    names = ", ".join(worker.closed_note() for worker in workers)
    message = f"Kein Worker nimmt neue Läufe an: {names}."
    return f"{message} {problem}" if problem else message


def supports_special(capabilities, capability):
    if not isinstance(capabilities, list):
        return False
    return capability in capabilities or (
        "cli_versions" in capabilities and capability in {"preview", "container_tests", "sleep", "self_update"}
    )


def can_put_other_worker_to_sleep():
    """Gibt es einen nicht dauerhaft laufenden Worker, der schlafen kann oder noch nicht geprüft ist?"""
    return any(
        worker.status_checked_at is None or supports_special(worker.capabilities, "sleep")
        for worker in Worker.objects.filter(always_on=False).exclude(operating_state=Worker.OperatingState.OFF)
    )


def special_worker(capability, *, bound=None, client=None, wake=True, timeout=1.5, max_wait=25, validate=None):
    """Prüft die Reihenfolge und bestätigt die Fähigkeit vor dem Aufruf am aktuellen Status."""
    if client is not None:
        bound = getattr(client, "worker", None)
        workers = [bound]
    else:
        workers = [bound] if bound is not None else list(Worker.objects.all())
        if not workers:
            workers = [None]  # Bestehende Konfiguration über WORKER_HOST.
    unconfirmed = False
    unconfirmed_wake = ""
    disturbed = ""
    closed = []
    # Schlafen und Aktualisieren sind keine neue Arbeit und bleiben beim Leeren erlaubt.
    maintenance = capability in {"sleep", "self_update"}
    for worker in workers:
        if capability == "sleep" and worker is not None and worker.always_on:
            continue
        known = worker is not None and worker.status_checked_at is not None
        if known and not supports_special(worker.capabilities, capability):
            continue
        if worker is not None and not worker.accepts_run(bound=bound is not None or maintenance):
            if capability == "self_update":
                # Kein anderer Worker darf den Stand für diesen bestätigen. Der Auftrag bleibt offen.
                raise SpecialWorkerError(f"{worker.closed_note()}.", sleeping=True)
            closed.append(worker)
            continue
        if worker is not None and (problem := worker.config_problem):
            if bound is not None or capability == "self_update":
                raise SpecialWorkerError(problem, sleeping=capability == "self_update")
            disturbed = disturbed or problem
            continue
        candidate = client or WorkerService(worker)
        if not candidate.base_url:
            continue
        if validate:
            validate(candidate.base_url)
        status = candidate.get_status(timeout=timeout)
        wake_message = TOKEN_REJECTED_MESSAGE if status.get("token_rejected") else ""
        if not status.get("is_awake") and wake and not wake_message:
            result = candidate.wake(wait_for_online=True, max_wait_sec=max_wait)
            if result.get("is_awake"):
                status = result.get("status") or candidate.get_status(timeout=timeout)
            else:
                wake_message = str(result.get("message") or "").strip()
        if not status.get("is_awake"):
            detail = f": {wake_message}" if wake_message else "."
            if known:
                raise SpecialWorkerError(
                    f"Worker {worker.name} für {capability} nicht erreichbar{detail}",
                    status=status,
                    sleeping=True,
                )
            if len(workers) == 1:
                label = f"Worker {worker.name}" if worker is not None else "Worker"
                raise SpecialWorkerError(
                    f"{label} für {capability} nicht erreichbar{detail}",
                    status=status,
                    sleeping=True,
                )
            unconfirmed = True
            if wake_message and not unconfirmed_wake:
                unconfirmed_wake = wake_message
            continue
        if supports_special(status.get("capabilities"), capability):
            return candidate, status
    if unconfirmed:
        if unconfirmed_wake:
            raise SpecialWorkerError(
                f"Kein Worker für {capability} bestätigt: {unconfirmed_wake}",
                sleeping=True,
            )
        raise SpecialWorkerError(
            f"Kein Worker für {capability} bestätigt. Statusabfrage fehlgeschlagen.",
            sleeping=wake,
        )
    if closed:
        if wake and not maintenance:
            from . import worker_scaling

            worker_scaling.request(closed)
        raise SpecialWorkerError(closed_message(closed, disturbed), sleeping=True)
    if disturbed:
        raise SpecialWorkerError(disturbed)
    if bound is not None:
        raise MissingSpecialCapability(f"Worker {bound.name} meldet die Fähigkeit {capability} nicht.")
    raise MissingSpecialCapability(f"Kein Worker meldet die Fähigkeit {capability}.")


def required_capability(cli, task, purpose="CUSTOM"):
    if cli == "verify":
        return "verify"
    _, adapter, _ = WorkerService.resolve_cli_profile(cli, purpose)
    spec = get_adapter(adapter or cli)
    if spec and spec.required_capability:
        return spec.required_capability
    return "read_only" if is_check_task(task) else ""


def required_agent(cli, purpose="CUSTOM"):
    """CLI-Adapter hinter Profil, Alias oder Route. Leer für Prüfläufe, Gateways und unbekannte Profile."""
    if cli == "verify":
        return ""
    _, adapter, error = WorkerService.resolve_cli_profile(cli, purpose)
    spec = None if error else get_adapter(adapter)
    return spec.value if spec else ""


def lacks_agent(worker, agent, workers=None):
    """Meldet der Worker, dass der Agent fehlt? Ohne Angabe gilt er als vorhanden, ebenso bei nur einem Worker."""
    spec = get_adapter(agent)
    if spec is None or (len(workers) if workers is not None else Worker.objects.count()) < 2:
        return False
    if worker.agents.get(spec.value) is False:
        return True
    return bool(
        spec.required_capability and worker.status_checked_at and spec.required_capability not in worker.capabilities
    )


AGENT_REMEDY = "ein anderes Worker-Profil wählen."


def agent_missing_message(agent, workers, *, bound=False, assigned=False):
    label = get_adapter(agent).label
    names = ", ".join(worker.name for worker in workers)
    if bound:
        return f"Der gebundene Worker {names} hat {label} nicht. Bitte {label} dort installieren oder {AGENT_REMEDY}"
    if assigned:
        return (f"Das Projekt ist nur {names} zugeordnet, und dort fehlt {label}. Bitte {label} dort installieren, dem "
                f"Projekt einen weiteren Worker zuordnen oder {AGENT_REMEDY}")
    return f"Kein Worker hat {label}. Bitte {label} auf einem Worker installieren oder {AGENT_REMEDY}"


def reported_missing(worker, status, agent, *, bound=False):
    """Grund, wenn der Worker den Agenten gerade als fehlend meldet. Wie lacks_agent nur bei mehreren Workern."""
    spec = get_adapter(agent)
    if (spec is None or worker is None or installed_agents(status).get(spec.value) is not False
            or Worker.objects.count() < 2):
        return ""
    if bound:
        return agent_missing_message(spec.value, [worker], bound=True)
    return f"Worker {worker.name} hat {spec.label} nicht. Bitte {spec.label} dort installieren oder {AGENT_REMEDY}"


def check_before_preparation(client, *, agent, required, wake, bound=False):
    """(Grund, ob ein anderer Worker passen kann) am aktuellen Status, bevor ein Worktree entsteht.

    Danach gehört der Lauf zu diesem Worker und könnte nicht mehr zu einem anderen wechseln.
    """
    several = bool(client.worker_id and (agent or required)) and Worker.objects.count() > 1
    if not several and not worker_access.enforced():
        return "", False
    refused, status = worker_access.status_before_preparation(client, wake=wake)
    if refused or not several or not status:
        return refused, False
    reason = reported_missing(client.worker, status, agent, bound=bound)
    if not reason and (missing := set(required).difference(status.get("capabilities") or [])):
        reason = f"Worker {client.worker.name} fehlt die Fähigkeit {', '.join(sorted(missing))}."
    return reason, bool(reason)


def missing_agent(entry, workers):
    """Grund, wenn nach Bindung und Projektzuordnung kein Worker den Agenten samt nötiger Fähigkeit hat, sonst leer."""
    assigned = assigned_workers(entry.project_id, workers)
    allowed = [
        worker for worker in workers
        if (worker.pk == entry.worker_id if entry.worker_id else not assigned or worker.pk in assigned)
    ]
    if reason := cannot_read(allowed, required_capabilities(entry)):
        return reason
    if not entry.required_agent:
        return ""
    having = [worker for worker in allowed if not lacks_agent(worker, entry.required_agent, workers)]
    if len(having) == len(allowed):
        return ""
    if having:
        # Haben zwei Worker je nur eine Hälfte, endet das Warten sonst nie.
        required = required_capabilities(entry)
        if any(worker.status_checked_at is None or required.issubset(worker.capabilities) for worker in having):
            return ""
        label = get_adapter(entry.required_agent).label
        return (f"Kein Worker hat {label} und zugleich die Fähigkeit {', '.join(sorted(required))}. Bitte {label} auf einem "
                f"Worker mit dieser Fähigkeit installieren oder {AGENT_REMEDY}")
    return agent_missing_message(entry.required_agent, allowed, bound=bool(entry.worker_id), assigned=bool(assigned))


def required_for(capability, task, *, read_only=False):
    required = {capability} if capability else set()
    if is_check_task(task):
        # Ohne frischen Checkout läse die Prüfung den Stand vom letzten Holen (TW-888). Testläufe bringen ihren Worktree mit.
        return required | ({"read_only"} if capability == "verify" else {"read_only", "check_checkout"})
    return required | ({"read_only"} if read_only else set())


def required_capabilities(entry):
    return required_for(entry.required_capability, entry.run.task, read_only=reads_only(entry.run))


def reads_only(run):
    """Wurde der Lauf zum Lesen angelegt (TW-887)? Prüfaufgaben lesen unabhängig davon immer nur."""
    return bool((run.resume_context or {}).get("read_only"))


READ_REMEDY = "Bitte den Worker aktualisieren."
CANNOT_READ = {
    "read_only": "kann nur lesen",
    "check_checkout": "kann für Prüfaufgaben den neuesten Stand holen",
}


def cannot_read(workers, required=("read_only",)):
    """Grund, wenn nach ihrem letzten Status keiner dieser Worker so lesen kann, wie der Lauf es braucht, sonst leer."""
    for capability, text in CANNOT_READ.items():
        if capability in required and workers and all(
            worker.status_checked_at is not None and capability not in worker.capabilities for worker in workers
        ):
            names = ", ".join(worker.name for worker in workers)
            return f"Kein passender Worker {text} ({names}: Fähigkeit {capability} fehlt). {READ_REMEDY}"
    return ""


def read_only_refusal(project_id, bound):
    """Grund, wenn kein infrage kommender Worker Nur-Lese-Läufe kann, sonst leer.

    Ist ein Status älter, kann der Worker inzwischen aktualisiert sein. Dann entscheidet die Warteschlange am neuen Status.
    """
    workers = [bound] if bound else list(Worker.objects.prefetch_related("projects"))
    assigned = set() if bound else assigned_workers(project_id, workers)
    allowed = [worker for worker in workers if not assigned or worker.pk in assigned]
    recent = timezone.now() - timedelta(minutes=5)
    if any(worker.status_checked_at and worker.status_checked_at < recent for worker in allowed):
        return ""
    return cannot_read(allowed)


OCCUPIED = (
    Q(queue_entry__state=WorkerQueueEntry.State.ASSIGNED)
    | Q(started_at__isnull=False) | ~Q(worker_job_id="")
)


def free_slots(workers, occupied_ids=None):
    if occupied_ids is None:
        occupied_ids = AgentExecutionRun.objects.filter(status="PENDING").filter(OCCUPIED).values_list(
            "worker_id", flat=True,
        )
    counts = Counter(occupied_ids)
    if not workers:
        return {None: 1 - counts[None]}
    counts[workers[0].pk] += counts[None]
    return {worker.pk: worker.max_parallel - counts[worker.pk] for worker in workers}


def has_free_slot(worker, slots, entry, *, wake_pause, allow_unknown):
    if slots[worker.pk] <= 0 or worker.busy_until_next_status:
        return False
    if worker.reachable is None:
        return entry.worker_bound or allow_unknown
    if worker.reachable is False:
        return not worker.token_rejected and not (
            entry.run.worker_id == worker.pk and (wake_pause or entry.run.resume_context.get("capability_wait"))
        )
    return True


def select_worker(entry, workers, slots, *, wake_pause=False):
    return selection(entry, workers, slots, wake_pause=wake_pause)[0]


def assigned_workers(project_id, workers):
    return {
        worker.pk for worker in workers
        if project_id and any(project.pk == project_id for project in worker.projects.all())
    }


def refusal_for(worker, entry):
    """Prüfläufe rufen kein Modell auf und sind von der Zugangsart unabhängig (TW-820)."""
    return worker.config_problem if entry.required_capability == "verify" else worker.access_refusal


def accepts_entry(worker, entry):
    # _rebind sucht für gebundene Läufe einen neuen Worker. Dort gilt der Lauf als neue Arbeit.
    return not refusal_for(worker, entry) and worker.accepts_run(bound=entry.worker_bound and entry.worker_id == worker.pk)


def held_reason(entry, workers):
    """Wartegrund, wenn kein passender Worker den Lauf annehmen darf (leeren, aus, Zugangsart), sonst leer."""
    if all(accepts_entry(worker, entry) for worker in workers):
        return ""
    matching = compatible_workers(entry, workers)
    if not matching or any(accepts_entry(worker, entry) for worker in matching):
        return ""
    refused = [worker for worker in matching if refusal_for(worker, entry)]
    if entry.worker_bound and entry.worker_id:
        if refused:
            return f"Der gebundene Worker {matching[0].name} wartet. {refusal_for(matching[0], entry)}"
        return f"Der gebundene Worker {matching[0].closed_note()}. Der Lauf wartet, bis er wieder läuft."
    if len(refused) == len(matching):
        return f"Kein passender Worker: {refusal_for(refused[0], entry)}"
    closed = [worker for worker in matching if worker not in refused]
    return closed_message(closed, first_config_problem(refused))


def compatible_workers(entry, workers):
    """Worker, die der Lauf nach Bindung, Projektzuordnung, Fähigkeiten und Agent nutzen darf."""
    assigned = assigned_workers(entry.project_id, workers)
    required = required_capabilities(entry)
    result = []
    for worker in workers:
        if entry.worker_id:
            if entry.worker_id != worker.pk:
                continue
        elif assigned and worker.pk not in assigned:
            continue
        # Ein nie geprüfter Worker mit gestörter Konfiguration zählt mit, damit sein Problem als Wartegrund erscheint.
        unknown = (worker.status_checked_at is None and not worker.capabilities
                   and (worker.reachable is False or entry.worker_bound or worker.config_problem))
        if not unknown and not required.issubset(worker.capabilities):
            continue
        if lacks_agent(worker, entry.required_agent, workers):
            continue
        result.append(worker)
    return result


def selection(entry, workers, slots, *, wake_pause=False):
    """Liefert den Worker oder den Wartegrund. Projektzuordnungen gelten auch bei Ausfällen."""
    if reason := held_reason(entry, workers) or missing_agent(entry, workers):
        return None, reason
    assigned = assigned_workers(entry.project_id, workers)
    sleeping = []
    token_rejected = None
    reachable = False
    compatible = False
    for worker in compatible_workers(entry, workers):
        if not accepts_entry(worker, entry):
            continue
        compatible = True
        if worker.reachable:
            reachable = True
        elif worker.token_rejected:  # Er läuft schon, Wecken hilft nicht.
            token_rejected = token_rejected or worker
            continue
        # Der Weckabstand zählt ab dem Versuch. Nur ohne dessen Zeitpunkt gilt ersatzweise das Zurückstellen des Laufs.
        paused = wake_pause and worker.last_wake_at is None
        if not has_free_slot(worker, slots, entry, wake_pause=paused, allow_unknown=len(workers) == 1):
            continue
        if worker.reachable is not False:
            return worker, ""
        if not worker.wake_paused:
            sleeping.append(worker)
    if not reachable:
        for worker in sleeping:
            try:
                if WorkerService(worker).can_wake():
                    return worker, ""
            except ValidationError:
                continue
        if token_rejected:
            return None, f"Worker {token_rejected.name}: {TOKEN_REJECTED_MESSAGE}"
    if entry.worker_bound and any(worker.pk == entry.worker_id and worker.reachable is False for worker in workers):
        return None, "Der gebundene Worker ist nicht erreichbar."
    if not compatible:
        return None, "Kein Worker hat die nötige Fähigkeit."
    if entry.worker_bound:
        return None, "Der gebundene Worker ist belegt."
    if reachable:
        return None, "Alle passenden Worker sind belegt."
    if assigned:
        return None, "Kein zugeordneter Worker ist erreichbar."
    return None, "Kein passender Worker ist erreichbar."
