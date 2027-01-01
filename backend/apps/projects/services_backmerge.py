"""Rückführung eines Hotfix nach main (TH-30, Fall 3, TW-127).

Nach dem Prod-Deploy eines Hotfix legt KIKokon einen Pull-Request vom Hotfix-Zweig nach main an.
Gemergt wird er nie von selbst. Solange er offen ist, sind Releases der betroffenen Anwendung von main
für Prod gesperrt: Sonst ginge der nächste Stand von main ohne die Korrektur auf Prod. Hat der Pull-Request einen Konflikt,
steht der Hinweis „Mit main abgleichen“ am Release und an den Tasks des Hotfix.
"""
import logging
from typing import Any, Dict, Optional

from django.db.models import Q
from django.utils import timezone

from apps.git_server import GitServerError, git_server

from .models import Project, ProjectRelease
from .services_hotfix import HotfixError, repo_url
from .services_release import release_delete_block_reason
from .services_release_deploy import is_hotfix
from .services_release_merge import application_release_scope, project_release_scope, release_scope

logger = logging.getLogger(__name__)

GUARD_NAME = "KIKokon Guard"
MAIN = "main"


class BackmergeError(ValueError):
    """Für dieses Release gibt es keine Rückführung."""


def _save(rel: ProjectRelease, **fields) -> Dict[str, Any]:
    data = {**(rel.backmerge or {}), **fields, "checked_at": timezone.now().isoformat()}
    ProjectRelease.objects.filter(pk=rel.pk).update(backmerge=data, updated_at=timezone.now())
    rel.backmerge = data
    return data


def _marker(rel: ProjectRelease) -> str:
    return f"Release: {rel.id}"


def _is_backmerge(pr: Dict[str, Any], saved_url: str, rel: ProjectRelease) -> bool:
    """Nach einem Wechsel des Git-Servers gehört die gespeicherte Nummer zu einem fremden Pull-Request.

    Nach dem Löschen des Branches nennt Forgejo seinen Namen nicht mehr. Dann belegen es dieselbe Adresse oder, auch nach
    einer Umbenennung des Repos, die Release-ID in der Beschreibung.
    """
    same_address = bool(pr["url"]) and pr["url"].lower() == saved_url.lower()
    return pr["base_ref"] == MAIN and (pr["head_ref"] == rel.target_branch or same_address or _marker(rel) in pr["body"])


def _find_or_create(rel: ProjectRelease) -> Dict[str, Any]:
    git_url, server, head = repo_url(rel.project, rel), git_server(), rel.target_branch
    saved, hint = rel.backmerge or {}, ""
    if saved.get("number"):
        pr = server.get_repo_pull(git_url, saved["number"])
        if pr and _is_backmerge(pr, saved.get("url") or "", rel):
            return pr
        if pr:
            hint = (
                f" Der gespeicherte Pull-Request #{saved['number']} lässt sich dem Hotfix nicht zuordnen. Gehört er dazu, "
                f"„{_marker(rel)}“ in seine Beschreibung eintragen und am Release „Erneut anlegen“ wählen."
            )
    pr = server.find_repo_pull(git_url, head, MAIN)
    if pr:
        return pr
    try:
        return server.create_repo_pull(
            git_url, head, MAIN, f"Rückführung Hotfix {rel.version} nach {MAIN}"[:250],
            f"Der Hotfix {rel.version} ist auf Prod ausgerollt. Dieser Pull-Request bringt die Korrektur nach {MAIN}.\n\n"
            "Von KIKokon angelegt; gemergt wird er von einem Menschen. Solange er offen ist, sind Releases "
            f"der betroffenen Anwendung von {MAIN} für Prod gesperrt.\n\n{_marker(rel)}",
        )
    except GitServerError as exc:
        raise HotfixError(f"Der Rückführungs-PR konnte nicht angelegt werden: {str(exc)[:200]}{hint}", 502) from exc


def _note_conflict(rel: ProjectRelease, number) -> None:
    """Hinweis „Mit main abgleichen“ an den Tasks des Hotfix (einmal je Pull-Request)."""
    from apps.collaboration.models import Comment

    marker = f"Rückführungs-PR #{number}"
    for task in rel.tasks.all():
        if Comment.objects.filter(task=task, agent_name=GUARD_NAME, content__contains=marker).exists():
            continue
        Comment.objects.create(
            task=task, author=None, author_name=GUARD_NAME, is_ai_agent=True, agent_name=GUARD_NAME,
            content=(
                f"⚠️ **Mit main abgleichen:** Der {marker} des Hotfix {rel.version} hat einen Konflikt mit {MAIN}. "
                f"Bitte den Zweig {rel.target_branch} mit {MAIN} abgleichen; danach lässt sich der Pull-Request mergen."
            ),
        )


def ensure_backmerge(rel: ProjectRelease) -> Dict[str, Any]:
    """Legt den Rückführungs-PR an (falls nötig) und liest seinen Stand. Mergt nie."""
    if not is_hotfix(rel) or (rel.target_branch or MAIN) == MAIN:
        raise BackmergeError("Eine Rückführung gibt es nur für ein Hotfix-Release mit eigenem Zweig.")
    if rel.status != "DEPLOYED_PROD":
        raise BackmergeError("Die Rückführung beginnt erst, wenn der Hotfix auf Prod ausgerollt ist.")
    if (rel.backmerge or {}).get("state") == "MERGED":
        return rel.backmerge
    try:
        pr = _find_or_create(rel)
    except ValueError as exc:
        logger.warning("[Release %s] Rückführung nicht lesbar/anlegbar: %s", rel.version, exc)
        return _save(rel, state="ERROR", message=str(exc)[:500])
    if pr["merged"]:
        return _save(rel, state="MERGED", number=pr["number"], url=pr["url"], conflict=False,
                     message=f"Rückführungs-PR #{pr['number']} ist gemergt.")
    is_open = pr["state"] == "open"
    conflict = is_open and pr["mergeable"] is False
    if not is_open:
        message = f"Rückführungs-PR #{pr['number']} ist geschlossen, aber nicht gemergt. Bitte wieder öffnen oder neu anlegen."
    elif conflict:
        message = f"Rückführungs-PR #{pr['number']} hat einen Konflikt: Bitte {rel.target_branch} mit {MAIN} abgleichen."
        _note_conflict(rel, pr["number"])
    else:
        message = f"Rückführungs-PR #{pr['number']} ist offen und wartet auf den Merge durch einen Menschen."
    return _save(rel, state="OPEN", number=pr["number"], url=pr["url"], conflict=bool(conflict), message=message)


def after_hotfix_prod(rel: ProjectRelease) -> str:
    """Nach dem Prod-Deploy eines Hotfix: Rückführung anstoßen. Fehler kippen den Deploy nicht."""
    if not is_hotfix(rel) or (rel.target_branch or MAIN) == MAIN:
        return ""
    try:
        data = ensure_backmerge(rel)
    except BackmergeError:
        return ""
    except Exception as exc:  # der Prod-Deploy ist durch
        logger.exception("[Release %s] Rückführung fehlgeschlagen", rel.version)
        data = _save(rel, state="ERROR", message=str(exc)[:500])
    if data.get("state") == "ERROR":
        return f"Der Rückführungs-PR nach {MAIN} konnte nicht angelegt werden ({data.get('message', '')}). Bitte am Release erneut versuchen."
    return data.get("message", "")


def prod_block_message(rel) -> Optional[str]:
    """Sperrgrund für den Prod-Promote eines Release von main, solange eine Rückführung offen ist (None = frei)."""
    if rel is None or is_hotfix(rel) or (rel.target_branch or MAIN) != MAIN:
        return None
    if rel.project_id is None and rel.application_id is None:
        return None
    return _scope_block_message(release_scope(rel))


def project_block_message(project_id, application_id=None) -> Optional[str]:
    """Sperrgrund für die explizite Ziel-Anwendung oder die Hauptanwendung eines Projekts."""
    if application_id is not None:
        return _scope_block_message(application_release_scope(application_id))
    project = Project.objects.filter(pk=project_id).first()
    return _scope_block_message(project_release_scope(project)) if project else None


def _scope_block_message(scope: Q) -> Optional[str]:
    # TW-172: Ein angelegter, aber noch nicht ausgerollter Hotfix ist vom alten Prod-Stand abgezweigt.
    # Ginge main vorher auf Prod, würde der Hotfix den neueren Stand danach wieder überschreiben.
    open_hotfix = (
        ProjectRelease.objects.filter(scope)
        .filter(Q(release_kind="HOTFIX") | Q(target_branch__startswith="hotfix/"))
        .exclude(status="DEPLOYED_PROD")
        .select_related("project", "application")
        .order_by("created_at")
        .first()
    )
    if open_hotfix is not None:
        tasks = list(open_hotfix.tasks.order_by("task_number", "created_at"))
        delete_block_reason = release_delete_block_reason(open_hotfix, tasks)
        advice = (
            f"Bitte zuerst den Hotfix ausrollen. Löschung gesperrt: {delete_block_reason}"
            if delete_block_reason
            else "Bitte zuerst den Hotfix ausrollen oder das Hotfix-Release löschen."
        )
        return (
            f"Prod-Promote gesperrt: Hotfix {open_hotfix.version} ist angelegt, aber noch nicht auf Prod. "
            f"Ginge {MAIN} jetzt auf Prod, würde der Hotfix den neueren Stand danach überschreiben. "
            f"{advice}"
        )
    pending = (
        ProjectRelease.objects.filter(scope, status="DEPLOYED_PROD")
        .exclude(backmerge={})
        .select_related("project", "application")
    )
    for hotfix in pending:
        state = (hotfix.backmerge or {}).get("state")
        if state == "MERGED":
            continue
        data = ensure_backmerge(hotfix)  # aktuellen Stand vom Git-Server holen: der Merge hebt die Sperre auf
        if data.get("state") == "MERGED":
            continue
        number = f" (PR #{data['number']})" if data.get("number") else ""
        return (
            f"Prod-Promote gesperrt: Die Rückführung des Hotfix {hotfix.version} nach {MAIN} ist noch offen{number}. "
            f"Sonst ginge {MAIN} ohne die Korrektur auf Prod. {data.get('message', '')}".strip()
        )
    return None
