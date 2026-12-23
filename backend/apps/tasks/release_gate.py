from uuid import UUID

from django.db.models import Q
from ninja.errors import HttpError

from apps.projects.models import ProjectRelease
from apps.projects.models_applications import ProjectApplication


OPEN_RELEASE_STATUSES = ("PLANNED", "READY")


class ReleaseRequiredError(HttpError):
    code = "release_required"

    def __init__(self):
        super().__init__(409, "Bitte dem Task einen Release im Status „Geplant“ oder „Bereit für Release“ zuordnen.")


def ensure_implementation_release(release_id: UUID | None) -> None:
    if release_id is None or not ProjectRelease.objects.filter(
        pk=release_id, status__in=OPEN_RELEASE_STATUSES
    ).exists():
        raise ReleaseRequiredError()


def validate_release_assignment(release_id: UUID, project_id: UUID | None, application_id: UUID | None) -> None:
    if application_id:
        primary_projects = ProjectApplication.objects.filter(application_id=application_id, is_primary=True)
        scope = Q(application_id=application_id) | Q(
            project_id__in=primary_projects.values("project_id"), application_id__isnull=True
        )
    elif project_id:
        primary_app = ProjectApplication.objects.filter(project_id=project_id, is_primary=True)
        scope = Q(project_id=project_id, application_id__isnull=True) | Q(
            application_id__in=primary_app.values("application_id")
        )
    else:
        raise HttpError(400, "Für die Release-Zuordnung braucht der Task ein Projekt oder eine Ziel-Anwendung.")

    if not ProjectRelease.objects.filter(scope, pk=release_id, status__in=OPEN_RELEASE_STATUSES).exists():
        raise HttpError(400, "Wähle ein geplantes oder bereites Release der Ziel-Anwendung bzw. des Projekts.")
