from uuid import UUID

from django.core.exceptions import ValidationError
from django.db.models import Max
from django.db.models.deletion import ProtectedError
from django.db import close_old_connections
from django.utils import timezone
from ninja import Field, Router, Schema
from ninja.errors import HttpError
from pydantic import ConfigDict, SecretStr, StrictInt, field_validator

from apps.projects import secret_box
from apps.projects.models import Project
from apps.tasks.plan_order import FINISHED_STATUSES
from config.auth import ROLE_ADMIN, allow_roles
from config.cli_adapters import CLI_ADAPTERS
from config.profiles import organisation_hint

from . import maintenance, worker_access, worker_bindings
from .models import TaskWorkerBinding, Worker, WorkerQueueEntry
from .schemas import WorkerOut
from .worker_queue import WorkerStillInUse, lock_queue, queue_transaction, set_operating_state
from .models_workers import WorkerConfigurationError, WorkerRepoSetup
from .worker_service import WorkerRepoError, WorkerService, _worker_path, clone_target

router = Router()
SETUP_TIMEOUT = WorkerRepoSetup.TIMEOUT


class RepoSetupOut(Schema):
    status: str
    message: str


def _setup_status(setup):
    if setup is None:
        return {"status": "IDLE", "message": ""}
    if setup.status == "RUNNING" and timezone.now() >= setup.started_at + SETUP_TIMEOUT:
        return {"status": "FAILED", "message": "Zeitüberschreitung beim Anlegen des Repos."}
    return setup


def _run_setup(setup_id, started_at):
    close_old_connections()
    try:
        pending = WorkerRepoSetup.objects.filter(pk=setup_id, started_at=started_at, status="RUNNING")
        setup = pending.select_related("worker", "project").first()
        if setup is None or timezone.now() >= started_at + SETUP_TIMEOUT:
            return
        try:
            with maintenance.work("Repo wird angelegt", worker_id=setup.worker_id, still_open=pending.exists):
                WorkerService(setup.worker).setup_project_repo(setup.project)
            status, message = "DONE", "Repo auf Worker bereit."
        except (WorkerRepoError, WorkerConfigurationError) as exc:
            status, message = "FAILED", str(exc)
        except Exception:
            status, message = "FAILED", "Repo konnte auf dem Worker nicht angelegt werden."
        if timezone.now() < started_at + SETUP_TIMEOUT:
            pending.update(status=status, message=message)
    finally:
        close_old_connections()


@router.get("/{worker_id}/repos/{project_id}", response=RepoSetupOut)
@allow_roles(ROLE_ADMIN, require_authenticated=True)
def repo_setup_status(request, worker_id: int, project_id: UUID):
    return _setup_status(WorkerRepoSetup.objects.filter(worker_id=worker_id, project_id=project_id).first())


@router.post("/{worker_id}/repos/{project_id}", response={202: RepoSetupOut})
@allow_roles(ROLE_ADMIN, require_authenticated=True)
@queue_transaction
def start_repo_setup(request, worker_id: int, project_id: UUID):
    from .router import run_in_background

    lock_queue()
    maintenance.require_off()
    worker = _worker(worker_id)
    if worker.is_off:
        raise HttpError(409, f"Der Worker {worker.closed_note()}.")
    project = Project.objects.filter(pk=project_id).first()
    if project is None:
        raise HttpError(404, "Projekt nicht gefunden.")
    try:
        clone_target(worker, project)
    except WorkerRepoError as exc:
        raise HttpError(422, str(exc)) from None
    setup = WorkerRepoSetup.objects.filter(worker=worker, project=project).first()
    now = timezone.now()
    if setup and setup.status == "RUNNING" and now < setup.started_at + SETUP_TIMEOUT:
        return 202, setup
    setup, _ = WorkerRepoSetup.objects.update_or_create(
        worker=worker, project=project,
        defaults={"started_at": now, "status": "RUNNING", "message": "Repo wird angelegt …"},
    )
    run_in_background(_run_setup, setup.pk, now)
    return 202, setup


class HoldReasonOut(Schema):
    code: str
    text: str
    blocks_off: bool


class WorkerAgentOut(Schema):
    label: str
    installed: bool | None  # None: unbekannt


class WorkerSettingsOut(WorkerOut):
    repo_setups: dict[str, RepoSetupOut]

    @staticmethod
    def resolve_repo_setups(obj):
        return {str(setup.project_id): _setup_status(setup) for setup in obj.workerreposetup_set.all()}

    hold_reasons: list[HoldReasonOut]

    @staticmethod
    def resolve_hold_reasons(obj):
        return worker_bindings.hold_reasons(obj)

    # Ohne Meldung oder ohne Antwort des Workers: unbekannt (TW-890).
    agents: list[WorkerAgentOut]

    @staticmethod
    def resolve_agents(obj):
        reported = obj.agents if obj.answers else {}
        return [
            {"label": adapter.label, "installed": reported.get(adapter.value)}
            for adapter in CLI_ADAPTERS
        ]

    capabilities: list[str]
    cached_models: dict[str, list[dict[str, str]]]
    position: int
    max_parallel: int
    repo_root: str
    auto_ensure_repo: bool
    always_on: bool
    operating_state: Worker.OperatingState
    state_automatic: bool
    reachable: bool | None
    access_refusal: str = ""
    token_rejected: bool = False

    @staticmethod
    def resolve_reachable(obj):
        return obj.answers

    @staticmethod
    def resolve_token_rejected(obj):
        return obj.rejects_token

    wol_mac: str
    wol_broadcast: str | None
    project_ids: list[UUID]

    @staticmethod
    def resolve_project_ids(obj):
        return [project.pk for project in obj.projects.all()]


class WorkerSettingsIn(Schema):
    model_config = ConfigDict(extra="forbid")

    max_parallel: int = Field(1, ge=1, strict=True)
    repo_root: str = ""
    auto_ensure_repo: bool = Field(False, strict=True)
    always_on: bool = Field(False, strict=True)
    wol_mac: str = Field("", pattern=r"^(?:[0-9a-fA-F]{2}[:-]?){5}[0-9a-fA-F]{2}$|^$")
    wol_broadcast: str | None = None
    project_ids: list[UUID] = Field(default_factory=list)
    token: SecretStr | None = Field(None, min_length=1)

    @field_validator("repo_root")
    @classmethod
    def validate_repo_root(cls, value: str) -> str:
        value = value.strip()
        if value:
            _worker_path(value)
        return value


class WorkerCreateIn(WorkerSettingsIn):
    name: str = Field(..., pattern=r"\S")
    address: str


class WorkerUpdateIn(WorkerSettingsIn):
    name: str = Field("", pattern=r"\S")
    address: str = ""


class WorkerTokenIn(Schema):
    token: SecretStr = Field(..., min_length=1)


class WorkerStateIn(Schema):
    model_config = ConfigDict(extra="forbid")

    operating_state: Worker.OperatingState


class WorkerOrderIn(Schema):
    worker_ids: list[StrictInt]


def _worker(worker_id: int) -> Worker:
    worker = Worker.objects.select_for_update().filter(pk=worker_id).first()
    if worker is None:
        raise HttpError(404, "Worker nicht gefunden.")
    return worker


def _check_access(worker: Worker) -> Worker:
    """Im Profil „organisation“ die Zugangsart gleich prüfen, außerhalb der Sperre und ohne zu wecken (TW-820)."""
    if not worker_access.enforced():
        return worker
    try:
        WorkerService(worker).get_status()
    except (ValidationError, secret_box.SecretsKeyMissing, secret_box.SecretDecryptError):
        pass  # Spätestens vor dem ersten Lauf wird erneut geprüft.
    current = Worker.objects.filter(pk=worker.pk).first()
    if current is None:
        raise HttpError(404, "Worker nicht gefunden.")
    return current


def _check_unbound(worker: Worker):
    waiting = WorkerQueueEntry.objects.filter(
        worker=worker, state=WorkerQueueEntry.State.WAITING, run__status="PENDING",
    )
    if worker.execution_runs.filter(status="PENDING").exists() or waiting.exists():
        raise HttpError(409, "An diesen Worker ist ein Lauf gebunden oder ein Lauf wartet auf ihn.")


def _save(worker: Worker, data: WorkerSettingsIn):
    changes = data.model_dump(exclude_unset=True, exclude={"project_ids", "token"})
    # Nach einer Änderung zählt erst wieder eine neue Statusantwort (TW-820).
    worker.access_state = ""
    if worker.token_rejected or data.token is not None:  # Die letzte Antwort galt dem bisherigen Token (TW-857).
        worker.token_rejected = False
        worker.reachable = None
    recheck = ["access_state", "token_rejected", "reachable"]
    if worker.pk and "address" in changes and changes["address"] != worker.address:
        _check_unbound(worker)
        worker_bindings.address_changed(worker)
        # Die letzte Statusantwort gehört zur bisherigen Adresse.
        worker.reachable = None
        worker.status_checked_at = None
        worker.capabilities = []
        worker.agents = {}
        worker.cached_models = {}
        worker.quota = {}
        worker.busy_until_next_status = False
    for field, value in changes.items():
        setattr(worker, field, value)

    try:
        if changes:
            worker.full_clean()
            worker.save()
        elif data.token is None:
            worker.save(update_fields=recheck)  # Speichern ohne Änderung prüft neu (TW-820).
        # Worker.save() verwirft bei einem Adresswechsel zuerst das bisherige Token.
        if data.token is not None:
            worker.set_token(data.token.get_secret_value())
            worker.save(update_fields=["token_enc", "token_set_at", *recheck])
    except ValidationError as exc:
        raise HttpError(422, " ".join(exc.messages)) from exc
    except secret_box.SecretsKeyMissing as exc:
        raise HttpError(
            503, "Das Worker-Token kann derzeit nicht verschlüsselt werden." + organisation_hint(secret_box.KEY_FILE_ENV),
        ) from exc

    if "project_ids" in data.model_fields_set:
        projects = list(Project.objects.filter(pk__in=data.project_ids))
        if len(projects) != len(set(data.project_ids)):
            raise HttpError(422, "Mindestens ein Projekt wurde nicht gefunden.")
        worker.projects.set(projects)
    return worker


@router.get("", response=list[WorkerSettingsOut])
@allow_roles(ROLE_ADMIN, require_authenticated=True)
def list_workers(request):
    return Worker.objects.prefetch_related("projects", "workerreposetup_set")


@router.post("", response={201: WorkerSettingsOut})
@allow_roles(ROLE_ADMIN, require_authenticated=True)
def create_worker(request, data: WorkerCreateIn):
    return 201, _check_access(_create(data))


@queue_transaction
def _create(data: WorkerCreateIn) -> Worker:
    lock_queue()
    position = Worker.objects.aggregate(last=Max("position"))["last"] or 0
    return _save(Worker(position=position + 1), data)


@router.put("/order", response=list[WorkerSettingsOut])
@allow_roles(ROLE_ADMIN, require_authenticated=True)
@queue_transaction
def order_workers(request, data: WorkerOrderIn):
    lock_queue()
    workers = {worker.pk: worker for worker in Worker.objects.select_for_update().prefetch_related("projects")}
    if len(data.worker_ids) != len(workers) or set(data.worker_ids) != workers.keys():
        raise HttpError(422, "Die Reihenfolge muss jeden Worker genau einmal enthalten.")
    ordered = [workers[pk] for pk in data.worker_ids]
    for position, worker in enumerate(ordered, start=1):
        worker.position = position
    Worker.objects.bulk_update(ordered, ["position"])
    return ordered


@router.patch("/{worker_id}", response=WorkerSettingsOut)
@allow_roles(ROLE_ADMIN, require_authenticated=True)
def update_worker(request, worker_id: int, data: WorkerUpdateIn):
    return _check_access(_update(worker_id, data))


@queue_transaction
def _update(worker_id: int, data: WorkerUpdateIn) -> Worker:
    lock_queue()
    return _save(_worker(worker_id), data)


@router.put("/{worker_id}/token", response=WorkerSettingsOut)
@allow_roles(ROLE_ADMIN, require_authenticated=True)
def replace_token(request, worker_id: int, data: WorkerTokenIn):
    return _check_access(_update(worker_id, WorkerUpdateIn(token=data.token)))


@router.put("/{worker_id}/state", response=WorkerSettingsOut)
@allow_roles(ROLE_ADMIN, require_authenticated=True)
def change_worker_state(request, worker_id: int, data: WorkerStateIn):
    """Normalbetrieb, leeren oder absichtlich ausschalten."""
    try:
        set_operating_state(worker_id, data.operating_state)
    except Worker.DoesNotExist:
        raise HttpError(404, "Worker nicht gefunden.") from None
    except WorkerStillInUse as exc:
        raise HttpError(409, str(exc)) from exc
    return Worker.objects.prefetch_related("projects", "workerreposetup_set").get(pk=worker_id)


@router.delete("/{worker_id}", response={204: None})
@allow_roles(ROLE_ADMIN, require_authenticated=True)
@queue_transaction
def delete_worker(request, worker_id: int):
    lock_queue()
    worker = _worker(worker_id)
    _check_unbound(worker)
    bindings = TaskWorkerBinding.objects.filter(worker=worker)
    if bindings.exclude(task__status__in=FINISHED_STATUSES).exists():
        raise HttpError(409, "An diesen Worker ist noch ein offener Task gebunden.")
    bindings.filter(task__status__in=FINISHED_STATUSES).delete()
    try:
        worker.delete()
    except ProtectedError as exc:
        raise HttpError(
            409, "Auf diesen Worker verweist noch ein Arbeitsverzeichnis. In der Übersicht der Automatikläufe den alten "
            "Worktree verwerfen oder den Auftrag streichen.",
        ) from exc
    return 204, None
