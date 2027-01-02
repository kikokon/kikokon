"""Versionsnummern von Releases: vorschlagen, prüfen und vor dem Promote auf Prod verlangen (TW-895)."""
import re
from typing import Optional

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from ninja.errors import HttpError

from apps.git_server import GitServerError, git_server

from .models import ProjectStage
from .short_links import remember_draft_version

Number = tuple[int, int, int]
# Erste vorhandene Datei gilt. Ohne eine davon entfällt der Abgleich.
VERSION_FILES = ("backend/VERSION", "VERSION")


def parse(version: str) -> Optional[Number]:
    part = r"(0|[1-9][0-9]{0,8})"
    match = re.fullmatch(rf"v?{part}\.{part}\.{part}", (version or "").strip(), re.IGNORECASE)
    return tuple(int(part) for part in match.groups()) if match else None


def label(number: Number) -> str:
    return "v" + ".".join(map(str, number))


def _numbers(releases, release_id=None) -> list[Number]:
    """Nummern der anderen Releases. Das eigene zählt nie mit, sonst wichen Vorschlag und Vergabe voneinander ab."""
    return [number for version in releases.exclude(id=release_id).values_list("version", flat=True) if (number := parse(version))]


def next_number(releases, bump_type: str, release_id=None) -> str:
    numbers = _numbers(releases, release_id)
    if not numbers:
        return "v1.0.1" if bump_type == "PATCH" else "v1.0.0"
    major, minor, patch = max(numbers)
    return label({"MAJOR": (major + 1, 0, 0), "MINOR": (major, minor + 1, 0)}.get(bump_type, (major, minor, patch + 1)))


def preview(releases, release=None, stage_id=None) -> dict:
    release_id = release.id if release else None
    numbers = _numbers(releases, release_id)
    return {
        "current_highest": label(max(numbers)) if numbers else "keine",
        **{f"next_{kind.lower()}": next_number(releases, kind, release_id) for kind in ("PATCH", "MINOR", "MAJOR")},
        "code_version": code_version(release, stage_id) if release else "",
    }


def code_version(release, stage_id=None) -> str:
    """Version im Code des Stands, der auf diese oder irgendeine Prod-Stage ginge; leer ohne Versionsdatei oder ohne Antwort des Git-Servers."""
    from .models_applications import resolve_repo
    from .services_container import tested_image
    from .services_release_deploy import promoted_commit

    git_url, _ = resolve_repo(project=release.project, application=release.application)
    if not git_url:
        return ""
    owner = Q(project=release.project) if release.project_id else Q(application=release.application)
    targets = ProjectStage.objects.filter(owner, role="PROD", is_active=True)
    if stage_id:
        targets = ProjectStage.objects.filter(id=stage_id)
    if targets.filter(deploy_kind="container").exists():
        # Auf Prod geht dort genau das getestete Image, nicht der neueste Build.
        ref = tested_image(release, expire=False).get("commit")
        if not ref:
            return ""
    else:
        ref = promoted_commit(release) or release.target_branch or "main"
    for path in VERSION_FILES:
        try:
            number = parse(git_server().read_file(git_url, path, ref, max_bytes=200, timeout=5))
        except GitServerError:
            continue
        except OSError:
            return ""
        return label(number)[1:] if number else ""
    return ""


def is_deployed(release) -> bool:
    return release.status == "DEPLOYED_PROD" or release.deployed_prod_at is not None


def check_free(releases, number: Number, kind: str, release_id=None) -> None:
    """Die Nummer muss frei sein und darf außer bei Hotfixes nicht kleiner als die höchste ausgerollte Nummer sein."""
    version = label(number)
    if number in _numbers(releases, release_id):
        raise HttpError(409, f"Version '{version}' existiert in diesem Projekt bzw. dieser Anwendung bereits.")
    deployed = releases.filter(Q(status="DEPLOYED_PROD") | Q(deployed_prod_at__isnull=False))
    highest = max(_numbers(deployed, release_id), default=None)
    if highest and number < highest and kind != "HOTFIX":
        raise HttpError(400, f"Version '{version}' ist kleiner als die höchste ausgerollte Version {label(highest)}.")


def check_new(releases, version: str, kind: str) -> None:
    """Neues Release: Eine Versionsnummer muss frei und hoch genug sein. Freie Namen bleiben erlaubt."""
    if (number := parse(version)) is not None:
        check_free(releases, number, kind)


def check_edit(release, updates: dict) -> None:
    """Beim Bearbeiten gelten dieselben Regeln wie bei der Vergabe. Nach Prod bleiben Nummer und Tag, wie sie sind."""
    changed = {name for name in ("version", "git_tag") if updates.get(name) is not None and updates[name] != getattr(release, name)}
    if is_deployed(release) and changed:
        raise HttpError(400, "Nummer und Tag eines auf Prod ausgerollten Releases lassen sich nicht mehr ändern.")
    version, kind = updates.get("version"), updates.get("release_kind") or release.release_kind
    if version is not None and not version.strip():
        raise HttpError(400, "Die Version darf nicht leer sein.")
    number = parse(version if version is not None else release.version)
    if number is None and updates.get("status") == "DEPLOYED_PROD" and not is_deployed(release):
        raise HttpError(400, "Das Release hat noch keine Versionsnummer wie v1.2.3. Bitte vergib zuerst eine.")
    if number is None or is_deployed(release) or not ("version" in changed or kind != release.release_kind):
        return
    owner = Q(pk__in=[])
    if release.project_id:
        owner |= Q(project_id=release.project_id)
    if release.application_id:
        owner |= Q(application_id=release.application_id)
    check_free(type(release).objects.filter(owner), number, kind, release.id)


def assign(releases, release, bump_type: str, custom: Optional[str] = None) -> None:
    """Vergibt die nächste Nummer nach SemVer oder die gewünschte."""
    if is_deployed(release):
        raise HttpError(400, "Bereits auf Prod ausgerollte Releases können nicht neu nummeriert werden.")
    if custom and custom.strip():
        number = parse(custom)
        if number is None:
            raise HttpError(400, f"„{custom.strip()[:50]}“ ist keine gültige Versionsnummer. Erwartet wird zum Beispiel v1.2.3.")
        version = label(number)
        check_free(releases, number, release.release_kind, release.id)
    else:
        version = next_number(releases, bump_type, release.id)
    remember_draft_version(release, version)
    release.version = release.git_tag = version
    release.unnumbered_promote_by = ""
    try:
        with transaction.atomic():
            release.save(update_fields=["version", "draft_version", "git_tag", "unnumbered_promote_by", "updated_at"])
    except IntegrityError:
        raise HttpError(409, f"Version '{version}' wurde gerade anderweitig vergeben. Bitte lade die Vorschläge neu.")


def require_number(release, stage, without_version: bool, actor: str) -> None:
    """Zum ersten Mal geht ein Release nur mit Versionsnummer oder bewusster Bestätigung auf Prod."""
    if stage.role != "PROD" or parse(release.version) or is_deployed(release):
        return
    if not without_version:
        raise HttpError(
            409, f"Release {release.version or release.title} hat noch keine Versionsnummer wie v1.2.3. Bitte vergib zuerst eine. "
                 "Ohne Nummer geht es nur mit ausdrücklicher Bestätigung weiter.")
    release.unnumbered_promote_by = (actor or "unbekannt")[:150]
    type(release).objects.filter(pk=release.pk).update(
        unnumbered_promote_by=release.unnumbered_promote_by, updated_at=timezone.now())
