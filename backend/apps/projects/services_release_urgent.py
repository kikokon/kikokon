"""Dringende Änderungen am Releaseplan (TH-30, TW-124): Vorziehen (Fall 1) und Release-Schnitt (Fall 2).

Ein dringender Task X soll vor dem laufenden Release A ausgeliefert werden.

- **Vorziehen:** X bekommt ein eigenes Release vor A. A rückt nach hinten; seine Pull-Requests warten,
  weil nur das vorderste offene Release gemergt werden darf.
- **Schnitt:** A wird geteilt. A1 (= A) behält genau die schon gemergten Tasks plus X, der Rest wandert
  in ein neues Release A2 direkt dahinter. Die Änderungsberichte beider werden neu erstellt.

Die Vorschau ändert nichts. Die Empfehlung folgt festen Regeln (was liegt schon auf main, ist der
Zieltermin fix oder weich); entschieden und bestätigt wird vom PO.
"""
from typing import Any, Dict, List, Optional

from django.db import transaction
from django.db.models import F, Q
from ninja.errors import HttpError

from apps.cicd.services_forgejo import FINAL_TASK_STATUSES, recalculate_release_readiness
from apps.tasks.models import Task
from apps.tasks.plan_order import append_to_release, release_order_key
from apps.tasks.release_gate import OPEN_RELEASE_STATUSES, validate_release_assignment

from .models import ProjectRelease
from .services_release import build_user_release_notes_draft

ACTIONS = ("ADVANCE", "CUT")


class UrgentChangeError(ValueError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _on_main(task: Task) -> bool:
    return bool(task.forgejo_pr_merged) or task.status in FINAL_TASK_STATUSES


def _row(task: Task) -> Dict[str, Any]:
    return {
        "task_id": str(task.id), "task_key": task.task_key, "title": task.title, "status": task.status,
        "pr_number": task.forgejo_pr_number, "on_main": _on_main(task),
    }


def _needs_sync(task: Task) -> bool:
    """Hat der Task schon einen Zweig oder Pull-Request, muss er nach dem Merge von X abgeglichen werden."""
    return not _on_main(task) and (bool(task.forgejo_pr_number) or task.status in ("IN_PROGRESS", "REVIEW", "APPROVED"))


def _check(release: ProjectRelease, task: Task) -> None:
    if release.status not in OPEN_RELEASE_STATUSES:
        raise UrgentChangeError("Vorziehen und Schnitt gehen nur an einem geplanten oder bereiten Release.")
    try:
        validate_release_assignment(release.id, task.project_id, task.application_id)
    except HttpError as exc:
        raise UrgentChangeError(exc.message, exc.status_code) from exc
    if _on_main(task):
        raise UrgentChangeError("Der Task ist bereits gemergt oder abgeschlossen.")
    if task.release_id and task.release_id != release.id and task.release.status not in OPEN_RELEASE_STATUSES:
        raise UrgentChangeError("Der Task gehört zu einem bereits ausgerollten Release.")


def _target_application(release: ProjectRelease):
    return release.application or (release.project.primary_application if release.project_id else None)


def _release_queue(release: ProjectRelease):
    """Releases der Ziel-Anwendung einschließlich ihrer älteren Projekt-Releases."""
    from .applications_router import _app_releases_qs

    application = _target_application(release)
    if application:
        return _app_releases_qs(application)
    return ProjectRelease.objects.filter(project_id=release.project_id, application__isnull=True)


def _later_releases(release: ProjectRelease) -> List[ProjectRelease]:
    """Offene Releases derselben Ziel-Anwendung bzw. desselben Projekts nach A."""
    if release.order is None:
        return []
    return list(
        _release_queue(release).filter(order__gt=release.order)
        .exclude(status="DEPLOYED_PROD")
        .order_by("order")
    )


def preview(release: ProjectRelease, task: Task) -> Dict[str, Any]:
    """Was Vorziehen bzw. Schnitt bewirken würden – ohne etwas zu ändern."""
    _check(release, task)
    tasks = list(release.tasks.exclude(pk=task.pk).order_by(F("plan_step").asc(nulls_last=True), "created_at"))
    merged = [t for t in tasks if _on_main(t)]
    rest = [t for t in tasks if not _on_main(t)]
    to_sync = [t for t in rest if _needs_sync(t)]
    fixed = release.target_date_kind == "FIXED" and release.target_date is not None
    date = release.target_date.strftime("%d.%m.%Y") if release.target_date else ""

    if merged:
        recommendation = "CUT"
        reason = (
            f"{len(merged)} Task(s) von {release.version} liegen schon auf main. Ein Release vor {release.version} "
            "würde sie zwangsläufig mit ausliefern. Der Schnitt macht das sichtbar: A1 enthält das Gemergte plus den dringenden Task."
        )
    else:
        recommendation = "ADVANCE"
        reason = (
            f"Von {release.version} liegt noch nichts auf main. Der dringende Task kann als eigenes Release vor "
            f"{release.version} gehen, ohne dieses zu teilen."
        )
    if fixed:
        reason += (
            f" Der Zieltermin von {release.version} ist fix ({date})."
            + (" Beim Schnitt behält A1 diesen Termin; für den Rest (A2) braucht es einen neuen." if merged
               else f" Prüfe, ob {release.version} den Termin hält, wenn er nach hinten rückt.")
        )
    elif release.target_date:
        reason += f" Der Zieltermin von {release.version} ist weich ({date}) und lässt sich verschieben."

    shifted = [{"release_id": str(r.id), "version": r.version, "order": r.order} for r in _later_releases(release)]
    return {
        "release_id": str(release.id),
        "release_version": release.version,
        "task": _row(task),
        "recommendation": recommendation,
        "reason": reason,
        "target_date_fixed": fixed,
        "advance": {
            "moving": [_row(task)],
            "waiting": [_row(t) for t in rest],
            "to_sync": [_row(t) for t in to_sync],
            "note": f"{release.version} bleibt, wie er ist, rückt aber eine Stelle nach hinten. Seine Pull-Requests warten, bis das neue Release ausgerollt ist.",
        },
        "cut": {
            "a1": [_row(t) for t in merged] + [_row(task)],
            "a2": [_row(t) for t in rest],
            "to_sync": [_row(t) for t in to_sync],
            "note": f"{release.version} (A1) behält das Gemergte plus den dringenden Task. Der Rest wandert in ein neues Release direkt dahinter.",
        },
        "shifted_releases": shifted,
    }


def _shift_later(release: ProjectRelease) -> None:
    """Macht hinter A eine Stelle frei (alle späteren offenen Releases rücken um eins)."""
    for later in reversed(_later_releases(release)):
        ProjectRelease.objects.filter(pk=later.pk).update(order=later.order + 1)


def _unique_version(release: ProjectRelease, wanted: str) -> str:
    from .router import _next_draft_version_for_qs

    # Zusätzlich zur Anwendungs-Reihenfolge gilt die eindeutige Version pro Projekt.
    versions = _release_queue(release)
    if release.project_id:
        versions = ProjectRelease.objects.filter(Q(pk__in=versions.values("pk")) | Q(project_id=release.project_id))
    wanted = (wanted or "").strip()[:50]
    if not wanted:
        return _next_draft_version_for_qs(versions)
    if versions.filter(version=wanted).exists():
        raise UrgentChangeError(f"Die Version {wanted} gibt es bereits.", 400)
    return wanted


def _refresh_notes(*releases: ProjectRelease) -> None:
    for rel in releases:
        rel.release_notes_user = build_user_release_notes_draft(rel)
        rel.save(update_fields=["release_notes_user", "updated_at"])


def apply(release: ProjectRelease, task: Task, action: str, *, version: str = "", title: str = "", actor: str = "") -> Dict[str, Any]:
    """Führt Vorziehen oder Schnitt nach Bestätigung durch den PO aus – in einer Transaktion."""
    action = (action or "").strip().upper()
    if action not in ACTIONS:
        raise UrgentChangeError("Unbekannte Aktion (erlaubt: ADVANCE, CUT).", 400)
    with transaction.atomic():
        # Auch Änderungen an unterschiedlichen Releases derselben Reihenfolge serialisieren.
        queue_ids = _release_queue(release).values("pk")
        list(ProjectRelease.objects.filter(pk__in=queue_ids).order_by("pk").select_for_update().values_list("pk", flat=True))
        release = ProjectRelease.objects.select_for_update().get(pk=release.pk)
        task = Task.objects.select_for_update().get(pk=task.pk)
        _check(release, task)
        application = _target_application(release)
        new_version = _unique_version(release, version)
        previous = task.release if task.release_id and task.release_id != release.id else None
        if release.order is None:
            # Ohne feste Reihenfolge lässt sich nichts davor oder dahinter einordnen: A kommt ans Ende
            highest = (
                _release_queue(release).filter(order__isnull=False)
                .exclude(status="DEPLOYED_PROD").order_by("-order").values_list("order", flat=True).first()
            )
            release.order = (highest or 0) + 1
            release.save(update_fields=["order", "updated_at"])

        if action == "ADVANCE":
            position = release.order
            _shift_later(release)
            ProjectRelease.objects.filter(pk=release.pk).update(order=position + 1)
            new = ProjectRelease.objects.create(
                project=release.project,
                application=application,
                version=new_version,
                title=(title or f"Vorgezogen: {task.title}")[:200],
                order=position,
                goal=f"Dringend vor {release.version}: {task.title}"[:500],
                target_date_kind="SOFT",
                target_branch=release.target_branch or "main",
                release_kind=release.release_kind,
            )
            task.release = new
            task.save(update_fields=["release", "updated_at"])
            release.refresh_from_db()
            _refresh_notes(new, release, *([previous] if previous else []))
            result = {"action": action, "new_release_id": str(new.id), "new_version": new.version,
                      "release_id": str(release.id), "release_order": release.order, "new_order": new.order}
        else:
            keep = [t for t in release.tasks.exclude(pk=task.pk) if _on_main(t)]
            move = [t for t in release.tasks.exclude(pk=task.pk) if not _on_main(t)]
            _shift_later(release)
            a2 = ProjectRelease.objects.create(
                project=release.project,
                application=application,
                version=new_version,
                title=(title or f"{release.title} (Teil 2)")[:200],
                order=release.order + 1,
                goal=release.goal,
                constraints=release.constraints,
                target_structure=release.target_structure,
                target_date_kind="SOFT",
                target_branch=release.target_branch or "main",
                release_kind=release.release_kind,
                base_release=release,
            )
            append_to_release(sorted(move, key=release_order_key), a2)
            task.release = release
            task.save(update_fields=["release", "updated_at"])
            _refresh_notes(release, a2, *([previous] if previous else []))
            if release.status == "READY":
                # Mit dem neuen, noch offenen Task ist A1 nicht mehr „bereit“
                ProjectRelease.objects.filter(pk=release.pk).update(status="PLANNED")
            recalculate_release_readiness(a2)
            result = {"action": action, "new_release_id": str(a2.id), "new_version": a2.version,
                      "release_id": str(release.id), "release_order": release.order, "new_order": a2.order,
                      "kept": len(keep) + 1, "moved": len(move)}
    return result
