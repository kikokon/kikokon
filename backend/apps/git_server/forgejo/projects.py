import base64
import logging
import re
from typing import Any, Dict, List, Optional
import requests
from django.conf import settings

from apps.git_server import errors, shared
from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import resolve_repo
from apps.tasks.models import Task
from .pulls import (
    ISSUE_CLOSING_STATUSES,
    ForgejoSyncError,
    ForgejoUnavailable,
    close_finished_task_issues,
    foreign_issues_warning,
    is_own_issue,
    parse_forgejo_repo,
    require_forgejo_token,
    forgejo_request,
    sync_task_to_forgejo,
)

logger = logging.getLogger("apps.projects.services_forgejo")


class InvalidIssueTaskKind(ForgejoSyncError, errors.InvalidIssueTaskKind):
    """Ein zu importierendes Issue enthält eine ungültige Task-Art."""


def _b64(text: str) -> str:
    return base64.b64encode((text or "").encode("utf-8")).decode("ascii")


def _slug_page_name(title: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9äöüÄÖÜß_-]+", "-", title.strip()).strip("-")
    return cleaned[:80] or "Page"


def _build_home_wiki_markdown(project: Project) -> str:
    stages = list(project.stages.all().order_by("order", "name"))
    lines = [
        f"# {project.name}",
        "",
        f"**Status:** {project.get_status_display()} | **Priorität:** {project.get_portfolio_prio_display()}",
        "",
        "## Beschreibung",
        project.description.strip() if project.description else "_Keine Beschreibung hinterlegt._",
        "",
        "## Projekt-Ziel (PO / Leitplanken)",
        project.target_objective.strip() if project.target_objective else "_Kein Projektziel hinterlegt._",
        "",
        "## Architektur- & Code-Regeln",
        project.architectural_rules.strip() if project.architectural_rules else "_Keine Architekturregeln hinterlegt._",
        "",
        "## Deployment-Stages",
    ]
    if stages:
        for st in stages:
            ver = f" (aktuell: `{st.current_release_version}`)" if st.current_release_version else ""
            url = f" – {st.target_url}" if st.target_url else ""
            lines.append(f"- **{st.name}** (`{st.stage_type}`){ver}{url}")
    else:
        lines.append("- _Keine Stages konfiguriert._")
    return "\n".join(lines)


def _upsert_wiki_page(
    base_url: str,
    owner: str,
    repo: str,
    headers: Dict[str, str],
    existing_pages: set[str],
    page_title: str,
    markdown_content: str,
) -> bool:
    payload = {
        "title": page_title,
        "content_base64": _b64(markdown_content),
        "message": f"Sync from KIKokon: {page_title}",
    }
    if page_title.lower() in existing_pages:
        url = f"{base_url}/api/v1/repos/{owner}/{repo}/wiki/page/{page_title}"
        resp = forgejo_request(requests.patch, url, json=payload, headers=headers, timeout=10)
    else:
        url = f"{base_url}/api/v1/repos/{owner}/{repo}/wiki/new"
        resp = forgejo_request(requests.post, url, json=payload, headers=headers, timeout=10)

    if resp.status_code in (200, 201):
        existing_pages.add(page_title.lower())
        return True
    raise ForgejoSyncError(f"Wiki-Sync '{page_title}' fehlgeschlagen ({resp.status_code}): {resp.text[:200]}")


ISSUE_IMPORT_PAGE_SIZE = 50
ISSUE_IMPORT_MAX_PAGES = 40


def _all_issues(api_url: str, headers: Dict[str, str]):
    """Alle Issues eines Repos, Seite für Seite. Rückgabe: (Liste oder None, Warnung oder "")."""
    items: List[Dict[str, Any]] = []
    for page in range(1, ISSUE_IMPORT_MAX_PAGES + 1):
        try:
            resp = forgejo_request(
                requests.get,
                api_url, params={"state": "all", "limit": ISSUE_IMPORT_PAGE_SIZE, "page": page},
                headers=headers, timeout=10,
            )
        except ForgejoSyncError as exc:
            return (items or None), f"Issues-Abruf abgebrochen (Seite {page}): {exc}."
        if resp.status_code != 200:
            return (items or None), f"Issues-Abruf lieferte HTTP {resp.status_code} (Seite {page})."
        batch = resp.json() or []
        if not isinstance(batch, list):
            return (items or None), "Forgejo hat keine Issue-Liste geliefert."
        items.extend(i for i in batch if isinstance(i, dict))
        if len(batch) < ISSUE_IMPORT_PAGE_SIZE:
            return items, ""
    return items, (
        f"Issues-Abruf nach {ISSUE_IMPORT_MAX_PAGES} Seiten beendet; weitere Issues wurden nicht berücksichtigt."
    )


def sync_project_with_forgejo(project: Project) -> Dict[str, Any]:
    """
    Gleicht ein KIKokon-Projekt idempotent mit Forgejo ab:
    1. Outbound: Tasks ohne Issue-Nummer als Forgejo-Issues anlegen.
    2. Inbound: Bestehende Forgejo-Issues (keine PRs, alle Seiten) als Tasks importieren/verknüpfen.
    3. Wiki: Projekt-Startseite + Thread-Dokumentation/Runbooks ins Forgejo-Wiki schreiben.
    """
    token = require_forgejo_token()

    git_url, _ = resolve_repo(project=project)
    base_url, owner, repo = parse_forgejo_repo(git_url)
    headers = {
        "Authorization": f"token {token}",
        "Content-Type": "application/json",
    }

    issues_created = 0
    issues_imported = 0
    wiki_pages_synced = 0
    warnings: List[str] = []

    # 1. Outbound: offene KIKokon-Tasks -> Forgejo
    for task in project.tasks.filter(forgejo_issue_number__isnull=True):
        sync_task_to_forgejo(task)
        issues_created += 1

    # 1b. Erledigte Tasks schließen ihr Issue in Forgejo (nur im Repo dieses Projekts, kein Wiederöffnen)
    from apps.projects.models_applications import task_repo

    own_repo = (base_url, owner, repo)
    finished = []
    for task in project.tasks.select_related("project", "application").filter(
        forgejo_issue_number__isnull=False, status__in=ISSUE_CLOSING_STATUSES
    ):
        try:
            if parse_forgejo_repo(task_repo(task)[0]) == own_repo:
                finished.append(task)
        except ForgejoSyncError:
            continue
    issues_closed, close_warnings = close_finished_task_issues(
        finished, f"{base_url}/api/v1/repos/{owner}/{repo}/issues", headers
    )
    warnings.extend(close_warnings)

    # 2. Inbound: Forgejo-Issues -> KIKokon
    remote_issues, issues_error = _all_issues(f"{base_url}/api/v1/repos/{owner}/{repo}/issues", headers)
    if issues_error:
        warnings.append(issues_error)
    if remote_issues is not None:
        issues_imported, import_warnings = shared.import_issues(project, remote_issues, "Forgejo", InvalidIssueTaskKind)
        warnings.extend(import_warnings)

    # 3. Wiki: KIKokon Projekt & Threads -> Forgejo Wiki
    wiki_list_url = f"{base_url}/api/v1/repos/{owner}/{repo}/wiki/pages"
    resp_wiki = forgejo_request(requests.get, wiki_list_url, headers=headers, timeout=10)
    if resp_wiki.status_code in (200, 404):
        existing_pages = set()
        if resp_wiki.status_code == 200:
            existing_pages = {
                (p.get("title") or p.get("sub_url") or "").strip().lower()
                for p in (resp_wiki.json() or [])
                if (p.get("title") or p.get("sub_url"))
            }
        try:
            _upsert_wiki_page(
                base_url, owner, repo, headers, existing_pages,
                "Home",
                _build_home_wiki_markdown(project),
            )
            wiki_pages_synced += 1

            for th in project.threads.all():
                if not (th.objective or th.documentation_markdown or th.runbook_markdown or th.training_markdown):
                    continue
                page_name = f"Thread-{_slug_page_name(th.title)}"
                md = "\n".join([
                    f"# {th.title}",
                    "",
                    f"**Status:** {th.status} | **Phase:** {th.phase}",
                    "",
                    "## Ziel / User Story",
                    th.objective or "_Kein Ziel hinterlegt._",
                    "",
                    "## Architektur & Dokumentation",
                    th.documentation_markdown or "_Noch keine Dokumentation generiert._",
                    "",
                    "## Betriebshandbuch / Runbook",
                    th.runbook_markdown or "_Noch kein Runbook hinterlegt._",
                    "",
                    "## Schulungsunterlagen & Anwenderleitfaden",
                    th.training_markdown or "_Noch keine Schulungsunterlagen generiert._",
                ])
                _upsert_wiki_page(base_url, owner, repo, headers, existing_pages, page_name, md)
                wiki_pages_synced += 1
        except ForgejoSyncError as exc:
            warnings.append(str(exc))
    else:
        warnings.append(
            f"Wiki-Sync übersprungen (HTTP {resp_wiki.status_code} – in Forgejo ggf. Wiki im Repo aktivieren)."
        )

    # 4. Releases -> Forgejo Milestones & Releases (KIKokon bleibt Master)
    milestones_synced = 0
    foreign: List[Task] = []
    for rel in project.releases.prefetch_related("tasks").all():
        try:
            sync_release_milestone_to_forgejo(rel, close_if_prod=(rel.status == "DEPLOYED_PROD"), foreign=foreign)
            if rel.status == "DEPLOYED_PROD" or (rel.git_tag or "").strip():
                sync_release_to_forgejo_releases(rel)
            milestones_synced += 1
        except ForgejoSyncError as exc:
            warnings.append(str(exc))
    if foreign:
        warnings.append(foreign_issues_warning(foreign))

    return {
        "success": True,
        "message": (
            f"Abgleich abgeschlossen: {issues_created} Issues erstellt, "
            f"{issues_imported} Issues importiert, {issues_closed} Issues geschlossen, {wiki_pages_synced} Wiki-Seiten & "
            f"{milestones_synced} Milestones synchronisiert."
        ),
        "issues_created": issues_created,
        "issues_imported": issues_imported,
        "issues_closed": issues_closed,
        "wiki_pages_synced": wiki_pages_synced,
        "milestones_synced": milestones_synced,
        "warnings": warnings,
    }


def _find_milestone(release: ProjectRelease, url: str, headers: Dict[str, str]) -> Optional[int]:
    """ID des Milestones zum Release. Die gespeicherte Nummer kann von einem anderen Git-Server stammen, es zählt der Titel."""
    saved, title = release.forgejo_milestone_id, release.version.strip()
    if saved:
        resp = forgejo_request(requests.get, f"{url}/{saved}", headers=headers, timeout=10)
        if resp.status_code not in (200, 404):
            raise ForgejoSyncError(f"Milestone '{title}' konnte nicht geprüft werden (HTTP {resp.status_code}).")
        # Ohne passende ID sucht Forgejo nach dem Namen und kann einen anderen Milestone liefern.
        data = resp.json() if resp.status_code == 200 else {}
        if data.get("id") == saved and (data.get("title") or "").strip() == title:
            return saved
    titles: Dict[int, str] = {}
    for page in range(1, ISSUE_IMPORT_MAX_PAGES + 1):
        resp = forgejo_request(
            requests.get, url, params={"state": "all", "limit": ISSUE_IMPORT_PAGE_SIZE, "page": page}, headers=headers, timeout=10,
        )
        if resp.status_code != 200:
            raise ForgejoSyncError(f"Milestones konnten nicht gelesen werden (HTTP {resp.status_code}).")
        batch = resp.json() or []
        titles.update({item.get("id"): (item.get("title") or "").strip() for item in batch})
        if not batch:
            break
    match = next((key for key, name in titles.items() if name == title), None)
    if not match and saved and release.draft_version and titles.get(saved) == release.draft_version:
        # Der Milestone trägt noch den Entwurfsnamen des Releases.
        resp = forgejo_request(requests.patch, f"{url}/{saved}", json={"title": title}, headers=headers, timeout=10)
        if resp.status_code not in (200, 201):
            raise ForgejoSyncError(f"Milestone '{title}' konnte nicht umbenannt werden (HTTP {resp.status_code}).")
        match = saved
    return match


def sync_release_milestone_to_forgejo(
    release: ProjectRelease, close_if_prod: bool = False, *, foreign: Optional[List[Task]] = None,
) -> Optional[int]:
    """
    Legt ein ProjectRelease idempotent als Milestone in Forgejo an, ordnet verknüpfte Issues zu
    und schließt den Milestone optional bei prod-Deployment. `foreign` nimmt Tasks auf, deren Issue unberührt blieb.
    """
    token = require_forgejo_token()

    git_url, _ = resolve_repo(project=release.project, application=release.application)
    base_url, owner, repo = parse_forgejo_repo(git_url)
    headers = {
        "Authorization": f"token {token}",
        "Content-Type": "application/json",
    }

    create_url = f"{base_url}/api/v1/repos/{owner}/{repo}/milestones"
    milestone_id = _find_milestone(release, create_url, headers)
    if not milestone_id:
        payload: Dict[str, Any] = {
            "title": release.version,
            "description": release.title,
        }
        if release.target_date:
            payload["due_on"] = f"{release.target_date.isoformat()}T23:59:59Z"
        resp_create = forgejo_request(requests.post, create_url, json=payload, headers=headers, timeout=10)
        if resp_create.status_code not in (200, 201):
            raise ForgejoSyncError(
                f"Milestone '{release.version}' konnte nicht angelegt werden ({resp_create.status_code})."
            )
        milestone_id = resp_create.json().get("id")

    if milestone_id and release.forgejo_milestone_id != milestone_id:
        release.forgejo_milestone_id = milestone_id
        release.save(update_fields=["forgejo_milestone_id", "updated_at"])

    if not milestone_id:
        return None

    # Verknüpfte Issues diesem Milestone zuordnen
    for task in release.tasks.filter(forgejo_issue_number__isnull=False):
        api = f"{base_url}/api/v1/repos/{owner}/{repo}"
        try:
            own = is_own_issue(task, f"{base_url}/{owner}/{repo}", api, headers)
        except ForgejoUnavailable:
            raise
        except ForgejoSyncError as exc:  # Ein einzelnes Issue hält das Release nicht auf.
            logger.warning("Milestone für Task %s nicht gesetzt: %s", task.id, exc)
            own = False
        if not own:
            if foreign is not None:
                foreign.append(task)
            continue
        issue_url = f"{api}/issues/{task.forgejo_issue_number}"
        forgejo_request(requests.patch, issue_url, json={"milestone": milestone_id}, headers=headers, timeout=10)

    if close_if_prod and release.status == "DEPLOYED_PROD":
        ms_url = f"{base_url}/api/v1/repos/{owner}/{repo}/milestones/{milestone_id}"
        forgejo_request(requests.patch, ms_url, json={"state": "closed"}, headers=headers, timeout=10)
    return milestone_id


def sync_release_to_forgejo_releases(release: ProjectRelease) -> Optional[int]:
    """
    Legt ein ProjectRelease idempotent als echtes Forgejo-Release (inkl. Tag & Enduser-Release-Notes) an
    oder aktualisiert ein bestehendes Release zum Tag.
    """
    token = require_forgejo_token()

    git_url, _ = resolve_repo(project=release.project, application=release.application)
    base_url, owner, repo = parse_forgejo_repo(git_url)
    headers = {
        "Authorization": f"token {token}",
        "Content-Type": "application/json",
    }

    payload = shared.release_payload(release)
    if payload is None:
        return None
    tag_name = payload["tag_name"]

    tag_url = f"{base_url}/api/v1/repos/{owner}/{repo}/releases/tags/{tag_name}"
    resp_existing = forgejo_request(requests.get, tag_url, headers=headers, timeout=10)
    if resp_existing.status_code == 200:
        rel_id = resp_existing.json().get("id")
        if rel_id:
            patch_url = f"{base_url}/api/v1/repos/{owner}/{repo}/releases/{rel_id}"
            resp_patch = forgejo_request(requests.patch, patch_url, json=payload, headers=headers, timeout=10)
            if resp_patch.status_code not in (200, 201):
                raise ForgejoSyncError(
                    f"Forgejo-Release '{tag_name}' konnte nicht aktualisiert werden ({resp_patch.status_code})."
                )
            return rel_id

    create_url = f"{base_url}/api/v1/repos/{owner}/{repo}/releases"
    resp_create = forgejo_request(requests.post, create_url, json=payload, headers=headers, timeout=10)
    if resp_create.status_code not in (200, 201):
        raise ForgejoSyncError(
            f"Forgejo-Release '{tag_name}' konnte nicht angelegt werden ({resp_create.status_code})."
        )
    return resp_create.json().get("id")

    return milestone_id
