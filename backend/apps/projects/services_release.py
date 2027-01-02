from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja.errors import HttpError

from apps.projects.models import ProjectRelease, ProjectStage
from apps.projects.release_numbers import check_edit
from apps.projects.schemas import ProjectReleaseUpdateIn, ReleaseAssignTasksIn, ReleaseOrderIn
from apps.projects.short_links import remember_draft_version
from apps.tasks.models import Task
from apps.tasks.plan_order import append_to_release, detach_from_release, release_order_version, sort_release_tasks
from apps.tasks.release_gate import validate_release_assignment


_DEPLOYMENT_HISTORY_DELETE_MESSAGE = (
    "Release {version} hat Deployment-Nachweise oder wurde bereits ausgerollt. Es kann nicht gelöscht werden."
)


def validate_base_release_id(base_release_id: UUID | None, current_release_id: UUID | None = None) -> None:
    if base_release_id is None:
        return
    if base_release_id == current_release_id:
        raise HttpError(400, "Ein Release kann nicht sein eigenes Basis-Release sein.")
    if not ProjectRelease.objects.filter(id=base_release_id).exists():
        raise HttpError(400, f"Unbekanntes Basis-Release: {base_release_id}")


@transaction.atomic
def update_release_metadata(release: ProjectRelease, payload: ProjectReleaseUpdateIn, actor: str = "") -> ProjectRelease:
    release = get_object_or_404(ProjectRelease.objects.select_for_update(), pk=release.pk)
    updates = payload.dict(exclude_unset=True)
    # TW-418: Wer den Enduser-Bericht ändert, wird mit Zeitpunkt vermerkt (nur bei echter Änderung)
    notes = updates.get("release_notes_user")
    if notes is not None and notes != release.release_notes_user:
        release.release_notes_updated_by = (actor or "").strip()[:150] or "unbekannt"
        release.release_notes_updated_at = timezone.now()
        updates_info = ["release_notes_updated_by", "release_notes_updated_at"]
    else:
        updates_info = []
    if "base_release_id" in updates:
        validate_base_release_id(updates["base_release_id"], current_release_id=release.id)

    check_edit(release, updates)

    nullable_fields = {"order", "target_date", "base_release_id"}
    changed_fields = ["updated_at", *updates_info]
    if updates.get("version") and remember_draft_version(release, updates["version"]):
        changed_fields.append("draft_version")
    for attr, value in updates.items():
        if value is None and attr not in nullable_fields:
            continue
        if attr in ("target_structure", "process_diagram"):
            value = value.strip()
        if attr == "prod_commit_sha":
            value = value.strip().lower()
        setattr(release, attr, value)
        changed_fields.append(attr)

    # TW-174: Auch bei einem von Hand vermerkten Rollout den Zeitpunkt festhalten.
    if updates.get("status") == "DEPLOYED_PROD" and release.deployed_prod_at is None:
        release.deployed_prod_at = timezone.now()
        changed_fields.append("deployed_prod_at")
    if updates.get("status") == "DEPLOYED_TEST" and release.deployed_test_at is None:
        release.deployed_test_at = timezone.now()
        changed_fields.append("deployed_test_at")

    try:
        with transaction.atomic():
            release.save(update_fields=changed_fields)
    except IntegrityError:
        # Die beiden Eindeutigkeitsregeln des Modells gelten auch bei konkurrierenden Änderungen.
        owners = Q(pk__in=[])
        if release.project_id:
            owners |= Q(project_id=release.project_id)
        if release.application_id:
            owners |= Q(application_id=release.application_id)
        if ProjectRelease.objects.filter(owners, version=release.version).exclude(pk=release.pk).exists():
            raise HttpError(409, f"Version '{release.version}' existiert bereits für dieses Projekt bzw. diese Anwendung.")
        raise
    if updates.get("status") == "DEPLOYED_PROD":
        from .release_artifacts import capture_on_promote

        capture_on_promote(release.pk)
        release.refresh_from_db()
    return release


def release_task_label(task: Task) -> str:
    return task.task_key or task.title


def validate_release_task_removal(release: ProjectRelease, tasks: list[Task]) -> None:
    """TW-227: Erledigte Tasks und Zuordnungen zu Prod-Releases schützen."""
    if not tasks:
        return
    if release.status == "DEPLOYED_PROD" or release.deployed_prod_at is not None:
        keys = ", ".join(release_task_label(task) for task in tasks)
        raise HttpError(
            400,
            f"Release {release.version} ist bereits auf Prod ausgerollt. Diese Tasks können nicht "
            f"mehr aus dem Release gelöst werden: {keys}",
        )
    done = [task for task in tasks if task.status == "DONE"]
    if done:
        keys = ", ".join(release_task_label(task) for task in done)
        raise HttpError(400, f"Erledigte Tasks (DONE) können nicht aus dem Release {release.version} gelöst werden: {keys}")


@transaction.atomic
def assign_release_tasks(release: ProjectRelease, payload: ReleaseAssignTasksIn) -> tuple[list[str], list[str]]:
    """Ordnet Tasks nach ihrer effektiven Ziel-Anwendung bzw. ihrem Projekt zu."""
    release = get_object_or_404(ProjectRelease.objects.select_for_update(), pk=release.pk)
    wanted_ids = set(payload.task_ids)
    scope = Q(pk__in=wanted_ids)
    if payload.mode == "replace":
        scope |= Q(release=release)
    tasks = list(Task.objects.select_for_update().filter(scope).order_by("task_number", "created_at", "pk"))

    missing_ids = wanted_ids - {task.id for task in tasks}
    if missing_ids:
        raise HttpError(400, f"Unbekannte Tasks: {', '.join(sorted(map(str, missing_ids)))}")

    to_remove = [task for task in tasks if task.id not in wanted_ids]
    to_add = [task for task in tasks if task.id in wanted_ids and task.release_id != release.id]
    validate_release_task_removal(release, to_remove)

    # Eine Neuzuordnung löst zugleich die bisherige Zuordnung. Dafür gelten dieselben Schutzregeln.
    source_ids = {task.release_id for task in to_add if task.release_id is not None}
    sources = ProjectRelease.objects.select_for_update().filter(pk__in=source_ids).order_by("pk")
    for source in sources:
        validate_release_task_removal(source, [task for task in to_add if task.release_id == source.id])

    for task in to_add:
        try:
            validate_release_assignment(release.id, task.project_id, task.application_id)
        except HttpError as exc:
            raise HttpError(exc.status_code, f"{release_task_label(task)}: {exc.message}") from exc

    if to_remove:
        detach_from_release(Task.objects.filter(pk__in=[task.id for task in to_remove]))
    if to_add:
        append_to_release(to_add, release)
    return [release_task_label(task) for task in to_add], [release_task_label(task) for task in to_remove]


@transaction.atomic
def save_release_order(release: ProjectRelease, payload: ReleaseOrderIn) -> None:
    """TW-337: Speichert die vollständige Reihenfolge transaktional (Positionen 1..n).

    Widersprüche zu Abhängigkeiten sind erlaubt und erscheinen als Warnung in der Ausgabe.
    """
    release = get_object_or_404(ProjectRelease.objects.select_for_update(), pk=release.pk)
    locked_ids = list(Task.objects.select_for_update().filter(release=release).values_list("pk", flat=True))
    current = sort_release_tasks(Task.objects.filter(pk__in=locked_ids).select_related("thread"))
    if release_order_version(current) != payload.order_version:
        raise HttpError(409, "Die Release-Reihenfolge wurde inzwischen geändert. Bitte neu laden und erneut sortieren.")

    wanted = payload.task_ids
    by_id = {task.id: task for task in current}
    seen: set = set()
    duplicates = [task_id for task_id in wanted if task_id in seen or seen.add(task_id)]
    foreign_ids = [task_id for task_id in dict.fromkeys(wanted) if task_id not in by_id]
    missing = [task for task in current if task.id not in seen]
    problems = []
    if duplicates:
        labels = [release_task_label(by_id[i]) if i in by_id else str(i) for i in dict.fromkeys(duplicates)]
        problems.append(f"Doppelt: {', '.join(labels)}")
    if foreign_ids:
        known = {task.id: release_task_label(task) for task in Task.objects.filter(pk__in=foreign_ids)}
        problems.append(f"Nicht in diesem Release: {', '.join(known.get(i, str(i)) for i in foreign_ids)}")
    if missing:
        problems.append(f"Fehlend: {', '.join(release_task_label(task) for task in missing)}")
    if problems:
        raise HttpError(400, f"Die Reihenfolge muss jeden Task des Releases genau einmal enthalten. {'; '.join(problems)}.")

    for position, task_id in enumerate(wanted, start=1):
        if by_id[task_id].release_position != position:
            Task.objects.filter(pk=task_id).update(release_position=position)


def _has_current_stage(release: ProjectRelease) -> bool:
    if not release.version:
        return False
    owners = Q(pk__in=[])
    application_id = release.application_id
    if release.project_id:
        owners |= Q(project_id=release.project_id)
        if application_id is None:
            primary = release.project.primary_application
            if primary:
                application_id = primary.id
    if application_id:
        owners |= Q(application_id=application_id)
        owners |= Q(
            application__isnull=True,
            project__application_links__application_id=application_id,
            project__application_links__is_primary=True,
        )
    return ProjectStage.objects.filter(owners, current_release_version=release.version).exists()


def _has_deployment_history(release: ProjectRelease) -> bool:
    return bool(
        release.status in ("DEPLOYED_TEST", "DEPLOYED_PROD")
        or release.deployed_test_at or release.deployed_prod_at or release.prod_commit_sha
        or release.rollback or release.backmerge or release.stage_deployments.exists()
        or release.apex_jobs.exists() or release.container_jobs.exists() or _has_current_stage(release)
    )


def validate_release_deletion(release: ProjectRelease, tasks: list[Task]) -> None:
    if _has_deployment_history(release):
        raise HttpError(
            400,
            _DEPLOYMENT_HISTORY_DELETE_MESSAGE.format(version=release.version),
        )
    if release.derived_releases.exists():
        raise HttpError(400, f"Release {release.version} ist Basis eines anderen Releases und kann nicht gelöscht werden.")

    validate_release_task_removal(release, tasks)


def release_delete_block_reason(release: ProjectRelease, tasks: list[Task]) -> str:
    try:
        validate_release_deletion(release, tasks)
    except HttpError as exc:
        return exc.message
    return ""


@transaction.atomic
def delete_release(release: ProjectRelease) -> None:
    """Ein ungenutztes Release löschen und seine offenen Task-Zuordnungen lösen."""
    release = get_object_or_404(ProjectRelease.objects.select_for_update(), pk=release.pk)
    tasks = list(release.tasks.select_for_update().order_by("task_number", "created_at"))
    validate_release_deletion(release, tasks)
    detach_from_release(release.tasks.all())
    try:
        release.delete()
    except ProtectedError as exc:
        raise HttpError(400, _DEPLOYMENT_HISTORY_DELETE_MESSAGE.format(version=release.version)) from exc


def save_user_release_notes_draft(release: ProjectRelease) -> None:
    release.release_notes_user = build_user_release_notes_draft(release)
    release.save(update_fields=["release_notes_user", "updated_at"])


def build_user_release_notes_draft(release: ProjectRelease) -> str:
    """
    Erzeugt aus den zugeordneten Tasks eines Releases einen leicht lesbaren,
    nicht-technischen Änderungsbericht für Endanwender / Fachabteilung.
    """
    tasks = list(release.tasks.all().order_by("created_at"))
    project_name = release.owner_name
    date_hint = release.target_date.strftime("%d.%m.%Y") if release.target_date else "nach Freigabe"

    features = []
    fixes_and_security = []
    general_improvements = []
    previews = []

    for t in tasks:
        description = (t.description or "").strip()
        desc = description.splitlines()[0] if description else ""
        short_desc = f" – {desc[:140]}" if desc else ""
        bullet = f"- **{t.title}**{short_desc}"
        if t.ui_phase == Task.UiPhase.DUMMY:
            previews.append(bullet)
        elif t.category in ("FEATURE_FULLSTACK", "FRONTEND_UI", "BACKEND_SERVICE", "HOME_ASSISTANT"):
            features.append(bullet)
        elif t.category in ("BUGFIX", "SECURITY_COMPLIANCE", "DATABASE_MIGRATION"):
            fixes_and_security.append(bullet)
        else:
            general_improvements.append(bullet)

    lines = [
        f"# Update {release.version}: {release.title}",
        f"**Projekt:** {project_name} | **Geplantes Rollout-Datum:** {date_hint}",
        "",
        "Liebe Anwenderinnen und Anwender,",
        f"mit dem Release **{release.version}** stellen wir folgende Neuerungen und Verbesserungen bereit:",
        "",
    ]

    if features:
        lines.append("## Was ist neu?")
        lines.extend(features)
        lines.append("")

    if general_improvements:
        lines.append("## Weitere Verbesserungen")
        lines.extend(general_improvements)
        lines.append("")

    if fixes_and_security:
        lines.append("## Sicherheit & Stabilität")
        lines.extend(fixes_and_security)
        lines.append("")

    if previews:
        lines.append("## Vorschau-Funktionen (auf Prod aus)")
        lines.extend(previews)
        lines.append("")

    if not tasks:
        lines.append("_Diesem Release sind aktuell noch keine Aufgaben zugeordnet._")
        lines.append("")

    lines.extend([
        "## Was müssen Sie tun?",
        "- In der Regel ist kein Eingriff nötig. Nach dem Rollout einmal die Seite im Browser neu laden.",
        "- Bei Rückfragen melden Sie sich gerne beim Product Owner oder Support.",
    ])

    return "\n".join(lines)
