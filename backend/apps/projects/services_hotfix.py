"""Hotfix-Release vom Prod-Stand (TH-30, Fall 3, TW-125).

Ein Hotfix baut nicht auf main auf, sondern auf dem, was auf Prod läuft: Das Patch-Release bekommt
das zuletzt ausgerollte Release als Basis, die Version „Prod plus Patch“ und einen eigenen Zweig
`hotfix/x.y.z`, der über die Forgejo-API genau vom Prod-Commit des Basis-Release abzweigt. Der Zweig
ist der Zielbranch des Release: Der Worker zweigt Tasks davon ab, und ihre Pull-Requests zielen dorthin.
"""
import os
import re
from typing import Any, Dict, Optional
from urllib.parse import quote

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import F, Q

from config.outbound_http import credentialed_request

from apps.tasks.services_forgejo import parse_forgejo_repo

from .models import Project, ProjectRelease
from .models_applications import Application, is_self_application, resolve_repo
from .services_release_merge import project_release_scope

SHA_RE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")
VERSION_RE = re.compile(r"^v?\d+\.\d+\.\d+$", re.I)


class HotfixError(ValueError):
    def __init__(self, message: str, status: int = 409, code: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code


def running_prod_commit(project: Project | None, application: Application | None = None) -> str:
    """Commit der eigenen Anwendung auf der Produktions-Instanz; für fremde Anwendungen unbekannt.

    TW-172: Der Übergangsweg promotet main, ohne ein Release als ausgerollt zu vermerken. Der vermerkte
    Prod-Stand kann deshalb veraltet sein; der laufende Build sagt, was wirklich auf Prod ist.
    """
    from config.profiles import tracks_running_prod_commit

    if not tracks_running_prod_commit() or not is_self_application(project, application):
        return ""
    sha = (os.getenv("CI_COMMIT_SHA") or "").strip().lower()
    return sha if SHA_RE.match(sha) else ""


def stale_prod_state_message(base: ProjectRelease, running: str) -> str:
    """Hinweis, wenn der vermerkte Prod-Stand nicht dem laufenden Build entspricht ("" = passt oder unbekannt)."""
    recorded = (base.prod_commit_sha or "").strip().lower()
    if not running or not recorded or running == recorded:
        return ""
    return (
        f"Auf Prod läuft {running[:7]}, vermerkt ist {recorded[:7]} (Release {base.version}). "
        "Ein Hotfix vom vermerkten Stand würde Prod auf einen älteren Stand zurücksetzen."
    )


def base_release(project: Project) -> Optional[ProjectRelease]:
    """Das zuletzt auf Prod ausgerollte Release der Ziel-Anwendung des Projekts."""
    return (
        ProjectRelease.objects.filter(project_release_scope(project), status="DEPLOYED_PROD")
        .order_by(F("deployed_prod_at").desc(nulls_last=True), "-updated_at")
        .first()
    )


def next_patch_version(version: str) -> str:
    from .router import _parse_semver

    parsed = _parse_semver(version)
    if parsed is None:
        return ""
    prefix = "v" if (version or "").strip().lower().startswith("v") else ""
    return f"{prefix}{parsed[0]}.{parsed[1]}.{parsed[2] + 1}"


def _api(project: Project, base: ProjectRelease):
    token = getattr(settings, "FORGEJO_API_TOKEN", "").strip()
    if not token:
        raise HotfixError("FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.")
    git_url, _ = resolve_repo(project=project, application=base.application)
    try:
        base_url, owner, repo = parse_forgejo_repo(git_url)
    except ValueError as exc:
        raise HotfixError(str(exc))
    return f"{base_url}/api/v1/repos/{owner}/{repo}", {"Authorization": f"token {token}", "Content-Type": "application/json"}


def _branch_commit(api: str, headers: dict, branch: str) -> Optional[str]:
    """Commit, auf den der Zweig zeigt (None = Zweig gibt es nicht)."""
    try:
        resp = credentialed_request(requests.get, f"{api}/branches/{quote(branch, safe='')}", headers=headers, timeout=10)
    except requests.RequestException as exc:
        raise HotfixError(f"Forgejo ist nicht erreichbar: {exc}", 502)
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise HotfixError(f"Forgejo-API Fehler ({resp.status_code}) beim Lesen des Zweigs.", 502)
    try:
        return str((resp.json().get("commit") or {}).get("id") or "").lower()
    except ValueError as exc:
        raise HotfixError("Forgejo lieferte keine lesbare Antwort zum Zweig.", 502) from exc


def ensure_branch(project: Project, base: ProjectRelease, branch: str, sha: str) -> Dict[str, Any]:
    """Legt den Zweig vom Prod-Commit an und prüft, dass er genau dorthin zeigt."""
    api, headers = _api(project, base)
    created = False
    current = _branch_commit(api, headers, branch)
    if current is None:
        try:
            resp = credentialed_request(
                requests.post,
                f"{api}/branches", json={"new_branch_name": branch, "old_ref_name": sha}, headers=headers, timeout=15,
            )
        except requests.RequestException as exc:
            raise HotfixError(f"Forgejo ist nicht erreichbar: {exc}", 502)
        if resp.status_code not in (200, 201):
            raise HotfixError(f"Der Zweig {branch} konnte nicht angelegt werden ({resp.status_code}): {resp.text[:200]}", 502)
        created = True
        current = _branch_commit(api, headers, branch)
    if current != sha:
        raise HotfixError(
            f"Der Zweig {branch} zeigt nicht auf den Prod-Commit ({(current or 'unbekannt')[:12]} statt {sha[:12]})."
        )
    return {"branch": branch, "commit": sha, "created": created}


def preview(project: Project) -> Dict[str, Any]:
    """Was ein Hotfix-Release wäre – ohne etwas anzulegen."""
    base = base_release(project)
    if base is None:
        return {"possible": False, "reason": "Es gibt noch kein auf Prod ausgerolltes Release als Basis."}
    version = next_patch_version(base.version)
    running = running_prod_commit(project, base.application)
    return {
        "possible": True,
        "reason": "",
        "running_commit": running,
        "stale": bool(stale_prod_state_message(base, running)),
        "stale_message": stale_prod_state_message(base, running),
        "base_release_id": str(base.id),
        "base_version": base.version,
        "base_title": base.title,
        "prod_commit_sha": base.prod_commit_sha,
        "needs_commit": not base.prod_commit_sha,
        "version": version,
        "needs_version": not version,
        "branch": f"hotfix/{version}" if version else "",
    }


def create_hotfix_release(
    project: Project, *, version: str = "", title: str = "", prod_commit_sha: str = "", actor: str = "",
    use_running_commit: bool = False,
) -> ProjectRelease:
    base = base_release(project)
    if base is None:
        raise HotfixError("Es gibt noch kein auf Prod ausgerolltes Release als Basis.")
    running = running_prod_commit(project, base.application)
    stale = stale_prod_state_message(base, running)
    if stale and not use_running_commit:
        raise HotfixError(
            f"{stale} Bitte den Hotfix vom laufenden Stand abzweigen oder zuerst den Prod-Stand nachtragen.",
            409, "prod_state_stale",
        )
    sha = (running if stale else (base.prod_commit_sha or prod_commit_sha or "")).strip().lower()
    if not sha:
        raise HotfixError(
            f"Am Basis-Release {base.version} ist kein Prod-Commit hinterlegt. Bitte den Commit, der auf Prod läuft, einmal nachtragen.",
            409, "prod_commit_required",
        )
    if not SHA_RE.match(sha):
        raise HotfixError("Der Prod-Commit muss ein vollständiger Commit-Hash sein (40 oder 64 Hex-Zeichen).", 400)
    version = (version or "").strip() or next_patch_version(base.version)
    if not version:
        raise HotfixError(
            f"Die Version {base.version} des Basis-Release ist keine x.y.z-Version. Bitte die Hotfix-Version angeben.",
            400, "version_required",
        )
    if not VERSION_RE.match(version):
        raise HotfixError("Die Hotfix-Version muss die Form x.y.z haben.", 400)
    scope = project_release_scope(project)
    # Versionen müssen zusätzlich zur Anwendungs-Reihenfolge pro Projekt eindeutig sein.
    if ProjectRelease.objects.filter(scope | Q(project=project), version=version).exists():
        raise HotfixError(f"Die Version {version} gibt es bereits.", 400)

    branch = f"hotfix/{version.lstrip('vV')}"
    # Erst der Zweig (lässt sich gefahrlos wiederholen), dann das Release
    ensure_branch(project, base, branch, sha)
    with transaction.atomic():
        if not base.prod_commit_sha:
            ProjectRelease.objects.filter(pk=base.pk, prod_commit_sha="").update(prod_commit_sha=sha)
        # Der Hotfix geht vor allen offenen Releases: Nur das vorderste darf gemergt werden
        open_releases = list(
            ProjectRelease.objects.select_for_update()
            .filter(scope, order__isnull=False)
            .exclude(status="DEPLOYED_PROD")
            .order_by("-order")
        )
        first = min((r.order for r in open_releases), default=1)
        for rel in open_releases:
            ProjectRelease.objects.filter(pk=rel.pk).update(order=rel.order + 1)
        return ProjectRelease.objects.create(
            project=project,
            application=base.application or project.primary_application,
            release_kind="HOTFIX",
            version=version,
            title=(title or f"Hotfix für {base.version}")[:200],
            order=first,
            goal=f"Dringende Korrektur auf dem Prod-Stand {base.version}"[:500],
            target_date_kind="SOFT",
            target_branch=branch,
            base_release=base,
        )
