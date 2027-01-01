"""Kurzlinks: /TW-123, /TH-12, /DRAFT-13, /v1.4.0, /KASSE und /KASSE/DRAFT-13.

Das Kürzel eines Projekts ist zugleich als späterer Task-Präfix vorgesehen (TW-494). Bis dahin heißen alle Tasks TW-….
"""
from __future__ import annotations

import re
from typing import Optional

from django.db.models import Q
from ninja import Router, Schema
from ninja.errors import HttpError

from .models import Application, Project, ProjectRelease, ProjectThread

router = Router(tags=["Kurzlinks"])

SHORT_KEY_RE = re.compile(r"[A-Z][A-Z0-9]{1,9}")
_TASK_RE = re.compile(r"TW-(\d{1,9})")
_THREAD_RE = re.compile(r"TH-(\d{1,9})")
_DRAFT_RE = re.compile(r"DRAFT-(\d+)", re.IGNORECASE)
MAX_KEY_LENGTH = 100
MAX_HITS = 50

# Präfixe der übrigen Kürzel, Seiten des Frontends (Abgleich: ShortLinkPage.test.tsx) und feste Serverpfade
RESERVED_KEYS = frozenset("""
    TH DRAFT
    TASKS INBOX INCIDENTS PROJECTS APPLICATIONS SPECS WHITEBOARDS DOCS SERVICEDESK SCHWACHSTELLEN COMPLIANCE
    AI PULSE LOGS SETTINGS
    API ADMIN MEDIA STATIC ASSETS BRAND
""".split())
SYSTEM_KEY = "TW"


class ShortLinkHit(Schema):
    kind: str
    id: str
    label: str
    title: str
    context: str = ""
    route: str


def clean_short_key(value: Optional[str], owner: Project | Application | None = None) -> str:
    """Kürzel prüfen und in Großbuchstaben liefern; leer = kein Kürzel."""
    key = (value or "").strip().upper()
    if not key:
        return ""
    if not SHORT_KEY_RE.fullmatch(key):
        raise HttpError(400, "Das Kürzel braucht 2 bis 10 Zeichen, nur Buchstaben A–Z und Ziffern, und beginnt mit einem Buchstaben.")
    if key in RESERVED_KEYS or (key == SYSTEM_KEY and not getattr(owner, "is_self", False)):
        raise HttpError(400, f"Das Kürzel {key} ist reserviert. Bitte ein anderes wählen.")
    for model in (Project, Application):
        taken = model.objects.filter(short_key=key)
        if isinstance(owner, model):
            taken = taken.exclude(pk=owner.pk)
        other = taken.first()
        if other:
            raise HttpError(409, f"Das Kürzel {key} gehört schon zu „{other.name}“.")
    return key


def remember_draft_version(release: ProjectRelease, new_version: str) -> bool:
    """Entwurfsnamen merken, wenn das Release eine andere Version bekommt. True = Feld geändert."""
    if _DRAFT_RE.fullmatch(release.version or "") and release.version != new_version:
        release.draft_version = release.version
        return True
    return False


def next_draft_version(releases) -> str:
    """Nächster freier Entwurfsname; Namen umbenannter Entwürfe bleiben vergeben."""
    names = [name for pair in releases.values_list("version", "draft_version") for name in pair]
    numbers = [int(m.group(1)) for name in names if (m := _DRAFT_RE.fullmatch((name or "").strip()))]
    return f"DRAFT-{max(numbers, default=0) + 1}"


def _project_hit(project: Project) -> ShortLinkHit:
    return ShortLinkHit(
        kind="PROJECT", id=str(project.id), label=project.short_key, title=project.name, route=f"/projects?project={project.id}",
    )


def _application_hit(app: Application) -> ShortLinkHit:
    return ShortLinkHit(
        kind="APPLICATION", id=str(app.id), label=app.short_key, title=app.name, route=f"/applications?application={app.id}",
    )


def _release_hit(release: ProjectRelease) -> ShortLinkHit:
    if release.project_id:
        route = f"/projects?project={release.project_id}&release={release.id}"
    else:
        route = f"/applications?application={release.application_id}&release={release.id}"
    owner = release.project or release.application
    return ShortLinkHit(
        kind="RELEASE", id=str(release.id), label=release.version, title=release.title,
        context=owner.name if owner else "", route=route,
    )


def _find(key: str, project: Optional[Project], app: Optional[Application]) -> list[ShortLinkHit]:
    from apps.tasks.models import Task

    in_scope = Q()
    if project:
        in_scope = Q(project=project)
    elif app:
        in_scope = Q(project__application_links__application=app)

    if match := _TASK_RE.fullmatch(key.upper()):
        tasks = Task.objects.filter(in_scope, task_number=int(match.group(1))).select_related("project").distinct()
        return [
            ShortLinkHit(kind="TASK", id=str(t.id), label=t.task_key, title=t.title,
                         context=t.project.name if t.project else "", route=f"/tasks?task={t.id}")
            for t in tasks
        ]
    if match := _THREAD_RE.fullmatch(key.upper()):
        threads = ProjectThread.objects.filter(in_scope, thread_number=int(match.group(1))).select_related("project").distinct()
        return [
            ShortLinkHit(kind="THREAD", id=str(t.id), label=t.thread_key, title=t.title,
                         context=t.project.name, route=f"/projects?project={t.project_id}&thread={t.id}")
            for t in threads
        ]

    from .applications_router import _app_releases_qs
    from .router import _project_releases_q

    releases = ProjectRelease.objects.all()
    if project:
        releases = releases.filter(_project_releases_q(project))
    elif app:
        releases = _app_releases_qs(app)
    named = releases.filter(Q(version__iexact=key) | Q(draft_version__iexact=key)).select_related("project", "application")
    return [_release_hit(r) for r in named.distinct().order_by("-created_at")[:MAX_HITS]]


@router.get("/resolve", response=list[ShortLinkHit])
def resolve_short_link(request, key: str = ""):
    """Ziele zu einem Kürzel. Leere Liste = unbekannt, mehrere Einträge = Auswahl im Frontend."""
    parts = [part.strip() for part in key.strip().strip("/").split("/")]
    if len(key) > MAX_KEY_LENGTH or not all(parts) or len(parts) > 2:
        return []
    owner_key = parts[0].upper()
    project = Project.objects.filter(short_key=owner_key).first()
    app = Application.objects.filter(short_key=owner_key).first()
    if len(parts) == 2:
        return _find(parts[1], project, app) if project or app else []
    hits = ([_project_hit(project)] if project else []) + ([_application_hit(app)] if app else [])
    return hits or _find(parts[0], None, None)
