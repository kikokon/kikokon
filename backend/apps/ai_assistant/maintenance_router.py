"""API der Wartung (TW-826): Stand für alle, Schalten nur für PRODUCT_OWNER und ADMIN."""
from datetime import datetime
from typing import List, Optional

from ninja import Field, Router, Schema
from ninja.errors import HttpError

from config.actor import actor_name
from config.auth import ROLES_PO_ADMIN, allow_roles

from . import maintenance

router = Router(tags=["Wartung"])
FORBIDDEN = "Die Wartung schalten nur PRODUCT_OWNER und ADMIN."


class MaintenanceIn(Schema):
    reason: str = Field(..., max_length=300)


class MaintenanceItemOut(Schema):
    label: str
    worker: str = ""


class MaintenanceWorkerOut(Schema):
    name: str
    state: str  # READY, BUSY, WAITING oder UNREACHABLE
    text: str = ""


class MaintenanceOut(Schema):
    active: bool
    reason: str = ""
    actor: str = ""
    source: str = ""
    started_at: Optional[datetime] = None
    # Nichts läuft mehr, und jeder Worker hat das danach bestätigt: bereit für den Promote
    ready: bool = False
    running: List[MaintenanceItemOut] = []
    workers: List[MaintenanceWorkerOut] = []
    waiting: int = 0
    suggest_end: bool = False
    promote_state: str = ""
    overdue: bool = False


@router.get("", response=MaintenanceOut)
def get_maintenance(request, running: bool = False):
    """Stand der Wartung. Fragt dabei Worker nach, deren Bestätigung noch fehlt (im Hintergrund)."""
    if maintenance.is_active():
        maintenance.check_workers()
    return maintenance.status(with_running=running)


@router.post("", response=MaintenanceOut)
@allow_roles(ROLES_PO_ADMIN, message=FORBIDDEN)
def begin_maintenance(request, payload: MaintenanceIn):
    """Schaltet die Wartung ein: Nichts Neues beginnt, Laufendes endet, Wartendes behält seinen Platz."""
    if not payload.reason.strip():
        raise HttpError(422, "Bitte einen Grund angeben.")
    try:
        maintenance.begin(payload.reason.strip(), actor=actor_name(request))
    except maintenance.AlreadyActive:
        raise HttpError(409, "Die Wartung ist schon an.") from None
    maintenance.check_workers()
    return maintenance.status()


@router.post("/end", response=MaintenanceOut)
@allow_roles(ROLES_PO_ADMIN, message=FORBIDDEN)
def end_maintenance(request):
    """Beendet die Wartung. Wartende Aufträge laufen in ihrer Reihenfolge weiter."""
    maintenance.end(actor=actor_name(request))
    return maintenance.status()
