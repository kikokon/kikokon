import base64
import re
from typing import Any, Dict, List, Optional
import requests
from django.conf import settings
from pydantic import ValidationError

from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import resolve_repo
from apps.tasks.models import Task
from apps.tasks.schemas import TaskKindIn
from apps.tasks.services_forgejo import (
    ISSUE_CLOSING_STATUSES,
    ForgejoSyncError,
    close_finished_task_issues,
    parse_forgejo_repo,
    forgejo_request,
    sync_task_to_forgejo,
)


UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class InvalidIssueTaskKind(ForgejoSyncError):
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
    token = getattr(settings, "FORGEJO_API_TOKEN", "").strip()
    if not token:
        raise ForgejoSyncError("FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.")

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
    issues_skipped = 0
    remote_issues, issues_error = _all_issues(f"{base_url}/api/v1/repos/{owner}/{repo}/issues", headers)
    if issues_error:
        warnings.append(issues_error)
    if remote_issues is not None:
        for item in remote_issues:
            if item.get("pull_request"):
                continue
            num = item.get("number")
            if not num:
                continue
            html_url = item.get("html_url", "")
            title = item.get("title", "").strip()
            body = item.get("body", "") or ""

            if Task.objects.filter(project=project, forgejo_issue_number=num).exists():
                continue

            # Falls Task-UUID im Body steht, bestehenden Task verknüpfen
            linked_existing = False
            for match in UUID_RE.findall(body):
                existing = Task.objects.filter(project=project, id=match).first()
                if existing:
                    existing.forgejo_issue_number = num
                    existing.forgejo_issue_url = html_url
                    existing.save(update_fields=["forgejo_issue_number", "forgejo_issue_url", "updated_at"])
                    linked_existing = True
                    break
            if linked_existing:
                continue

            if title.startswith("[TW]"):
                # Von KIKokon selbst angelegt, der Task dazu ist gelöscht: nicht wieder als Task anlegen
                issues_skipped += 1
                continue
            clean_title = title
            if "task_kind" not in item and any(
                label.get("name") == "PRUEFUNG" for label in item.get("labels") or [] if isinstance(label, dict)
            ):
                item = {**item, "task_kind": "PRUEFUNG"}
            try:
                task_kind = TaskKindIn.model_validate(item).task_kind
            except ValidationError as exc:
                raise InvalidIssueTaskKind(f"Issue #{num} braucht die Art UMSETZUNG oder PRUEFUNG.") from exc
            Task.objects.create(
                task_kind=task_kind,
                project=project,
                title=clean_title[:200] or f"Forgejo Issue #{num}",
                description=body,
                status="TODO" if item.get("state") == "open" else "REVIEW",
                forgejo_issue_number=num,
                forgejo_issue_url=html_url,
            )
            issues_imported += 1
    if issues_skipped:
        warnings.append(
            f"{issues_skipped} von KIKokon angelegte Issues haben keinen Task mehr und wurden nicht erneut importiert."
        )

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
    for rel in project.releases.prefetch_related("tasks").all():
        try:
            sync_release_milestone_to_forgejo(rel, close_if_prod=(rel.status == "DEPLOYED_PROD"))
            if rel.status == "DEPLOYED_PROD" or (rel.git_tag or "").strip():
                sync_release_to_forgejo_releases(rel)
            milestones_synced += 1
        except ForgejoSyncError as exc:
            warnings.append(str(exc))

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


def sync_release_milestone_to_forgejo(release: ProjectRelease, close_if_prod: bool = False) -> Optional[int]:
    """
    Legt ein ProjectRelease idempotent als Milestone in Forgejo an, ordnet verknüpfte Issues zu
    und schließt den Milestone optional bei prod-Deployment.
    """
    token = getattr(settings, "FORGEJO_API_TOKEN", "").strip()
    if not token:
        raise ForgejoSyncError("FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.")

    git_url, _ = resolve_repo(project=release.project, application=release.application)
    base_url, owner, repo = parse_forgejo_repo(git_url)
    headers = {
        "Authorization": f"token {token}",
        "Content-Type": "application/json",
    }

    milestone_id = release.forgejo_milestone_id
    if not milestone_id:
        list_url = f"{base_url}/api/v1/repos/{owner}/{repo}/milestones?state=all"
        resp_list = forgejo_request(requests.get, list_url, headers=headers, timeout=10)
        if resp_list.status_code == 200:
            for m in resp_list.json() or []:
                if (m.get("title") or "").strip() == release.version.strip():
                    milestone_id = m.get("id")
                    break

    if not milestone_id:
        create_url = f"{base_url}/api/v1/repos/{owner}/{repo}/milestones"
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
        issue_url = f"{base_url}/api/v1/repos/{owner}/{repo}/issues/{task.forgejo_issue_number}"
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
    token = getattr(settings, "FORGEJO_API_TOKEN", "").strip()
    if not token:
        raise ForgejoSyncError("FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.")

    git_url, _ = resolve_repo(project=release.project, application=release.application)
    base_url, owner, repo = parse_forgejo_repo(git_url)
    headers = {
        "Authorization": f"token {token}",
        "Content-Type": "application/json",
    }

    tag_name = (release.git_tag or release.version).strip()
    if not tag_name:
        return None

    notes = (release.release_notes_user or "").strip()
    if not notes:
        task_lines = [f"- {t.title}" for t in release.tasks.all()]
        notes = "\n".join([f"### {release.title}", "", *task_lines]).strip()

    payload = {
        "tag_name": tag_name,
        "name": f"{release.version} – {release.title}",
        "body": notes,
        "draft": False,
        "prerelease": release.status != "DEPLOYED_PROD",
    }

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
