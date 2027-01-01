"""Was beim Abgleich mit jedem Git-Server gleich ist: Texte, Verknüpfen des Pull-Requests und Import von Issues.

`error` ist die Fehlerklasse des Adapters. Viele Aufrufer fangen bei Forgejo nur dessen eigene.
"""
import re
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any, Optional
from urllib.parse import quote, urlsplit

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.projects.models import ProjectRelease
from apps.tasks.models import Task
from apps.tasks.pr_approval import approval_for, sync_approval_ready

from .errors import GitServerError

_EVENT_SUFFIX_RE = re.compile(r"\s+\((?:pull_request|pull_request_target|push|workflow_dispatch)\)\s*$", re.I)
_JOB_SUFFIX_RE = re.compile(r"\s*\((?:pull_request|push|workflow_dispatch|schedule)[^)]*\)\s*$")
COMMIT_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# In diesen Status gilt ein Task als erledigt; sein Issue wird dann geschlossen.
ISSUE_CLOSING_STATUSES = ("DONE", "CLOSED", "WONT_DO")
DEFAULT_MERGEABLE_WAIT_SECONDS = 20
MERGEABLE_POLL_SECONDS = 2
UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def empty_check_state(state: str, description: str, sha: str = "") -> dict:
    """Prüfstatus ohne einzelne Prüfungen."""
    return {
        "state": state,
        "description": description,
        "sha": sha,
        "sha7": sha[:7] if sha else "",
        "failed_job": "",
        "failed_jobs": [],
        "waiting_jobs": [],
        "run_url": "",
        "checked_at": "",
    }


def quoted_path(path: str) -> str:
    """Pfad für die Adresse einer Anfrage. Lehnt alles ab, was aus dem Repo hinausführen könnte."""
    if "\\" in path or any(ord(char) < 32 or ord(char) == 127 for char in path) or {"", ".", ".."} & set(path.split("/")):
        raise GitServerError("Dieser Pfad ist im Repo nicht erlaubt.")
    return quote(path)


def clone_name(git_url: str, parse_repo: Callable[[str], tuple[str, str, str]]) -> str:
    """Prüft eine Adresse vor dem Klonen auf einem Worker und liefert den Namen des Repos."""
    try:
        parts = urlsplit(git_url)
    except ValueError:
        raise GitServerError("Die Git-Adresse ist ungültig.") from None
    if parts.username is not None or any(char in git_url for char in "?#"):
        raise GitServerError("Die Git-Adresse darf keine Zugangsdaten, Query oder Fragmente enthalten.")
    try:
        base, owner, name = parse_repo(git_url)
    except GitServerError:
        raise GitServerError("Die Git-Adresse fehlt oder gehört nicht zum eingestellten Git-Server.") from None
    path = f"{urlsplit(base).path.rstrip('/')}/{owner}/{name}"
    if parts.path not in (path, path + ".git") or any(char.isspace() or ord(char) < 32 for char in git_url):
        raise GitServerError("Die Git-Adresse ist ungültig.")
    return name


def release_payload(release: ProjectRelease) -> Optional[dict[str, Any]]:
    """Inhalt der Release-Seite. None ohne Tag und Version."""
    tag = (release.git_tag or release.version).strip()
    if not tag:
        return None
    notes = (release.release_notes_user or "").strip()
    if not notes:
        notes = "\n".join([f"### {release.title}", "", *(f"- {task.title}" for task in release.tasks.all())]).strip()
    return {
        "tag_name": tag, "name": f"{release.version} – {release.title}", "body": notes, "draft": False,
        "prerelease": release.status != "DEPLOYED_PROD",
    }


def commit_messages(commits: list) -> list[str]:
    """Texte der Commits aus einer Vergleichsantwort, leer bei unbrauchbaren Einträgen."""
    found = ((item.get("commit") if isinstance(item, dict) else None) for item in commits)
    return [str(commit.get("message") or "") if isinstance(commit, dict) else "" for commit in found]


def _parse_iso_dt(value: str) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    dt = parse_datetime(raw)
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=dt_timezone.utc)
    return dt.astimezone(dt_timezone.utc)


def normalize_status_context(context: str) -> str:
    cleaned = str(context or "").strip()
    if not cleaned:
        return ""
    return _EVENT_SUFFIX_RE.sub("", cleaned).strip().lower()


def runner_wait_note(waiting: Optional[list[dict]]) -> str:
    """Hinweis zu Jobs, die länger als eingestellt auf einen Runner warten, sonst leer.

    Der Text nennt den Beginn statt der Dauer: So ändert er sich nicht bei jeder Abfrage.
    """
    if not waiting:
        return ""
    from apps.system_settings.models import SystemSettings

    limit = timedelta(minutes=max(1, int(SystemSettings.get_solo().ci_runner_wait_minutes or 15)))
    own, unclear = [], []
    for entry in waiting:
        since = _parse_iso_dt(entry.get("since") or "")
        if since is not None and timezone.now() - since > limit:
            text = f"„{entry.get('job')}“ (seit {timezone.localtime(since):%d.%m. %H:%M} Uhr)"
            target = unclear if entry.get("unclear") else own
            if text not in target:
                target.append(text)
    notes = []
    if own:
        notes.append(f"Wartet auf einen Runner: {', '.join(own)}.")
    if unclear:
        notes.append(f"Im Repository warten Jobs auf einen Runner, vielleicht aus einem anderen Lauf: {', '.join(unclear)}.")
    return " ".join([*notes, "Läuft der Rechner mit dem Runner?"]) if notes else ""


def job_short_name(name: str) -> str:
    """„CI / Secret-Scan … (pull_request)“ → „Secret-Scan …“ (Statuskontext → Job-Name)."""
    text = _JOB_SUFFIX_RE.sub("", str(name or "").strip())
    return text.split(" / ", 1)[1].strip() if " / " in text else text


def issue_payload(task: Task) -> dict[str, str]:
    lines = [
        task.description.strip() if task.description else "*Keine Beschreibung hinterlegt.*",
        "",
        "---",
        f"- **KIKokon Task-ID:** `{task.id}`",
        f"- **Priorität:** {task.priority} | **Story Points:** {task.story_points}",
        f"- **Kategorie:** {task.category}",
    ]
    if task.thread:
        lines.append(f"- **Feature-Thread:** {task.thread.title}")
    if task.release:
        lines.append(f"- **Geplantes Release:** {task.release.version} ({task.release.title})")
    return {"title": f"[TW] {task.title}", "body": "\n".join(lines)}


def pull_payload(task: Task, branch: str, base: str, server: str) -> dict[str, str]:
    key = f"[{task.task_key}] " if task.task_key else ""
    lines = [
        (task.description or "").strip()[:4000] or "*Keine Beschreibung.*",
        "",
        "---",
        f"- **KIKokon Task-ID:** `{task.id}`",
        f"- Erstellt durch „Freigeben“ in KIKokon (KI-Umsetzung). Mergen über KIKokon oder {server}.",
    ]
    if task.release_id and task.release:
        lines.append(f"- **Release:** {task.release.version}")
    return {"head": branch, "base": base, "title": f"{key}{task.title}"[:250], "body": "\n".join(lines)}


def check_published_sha(published_sha: str, error: type[Exception]) -> None:
    if not COMMIT_SHA.fullmatch(published_sha):
        raise error("Der Worker hat keinen gültigen SHA für den gepushten Stand bestätigt.")


def link_pull(
    task: Task, repo: str, pull: dict, branch: str, base: str, published_sha: str, check_state: Callable[[], str],
    error: type[Exception],
) -> dict:
    """Verknüpft Task und Freigabe mit dem Pull-Request, wenn er genau dem gepushten Stand entspricht."""
    if (
        not isinstance(pull["number"], int)
        or pull["number"] <= 0
        or task.has_archived_dummy_pr(pull["number"])
        or pull["state"] != "open"
        or pull["merged"]
        or pull["head_ref"] != branch
        or pull["base_ref"] != base
        or pull["head_sha"] != published_sha
    ):
        raise error("Der Pull-Request entspricht nicht dem gepushten Stand. Bitte erneut „Freigeben“.")
    approval = approval_for(repo, pull)
    waiting = False
    if task.sync_ci_required:
        ci = check_state()
        waiting = not sync_approval_ready(task, published_sha, ci)
        if waiting:
            # Ein späterer Prüflauf oder eine PO-Begründung gilt nur für diesen Push.
            approval = {"pending": approval} if ci == "none" else {}
            pull["ci_state"] = ci
        else:
            approval["after_sync"] = True
    elif (task.forgejo_pr_approval or {}).get("after_sync"):
        approval["after_sync"] = True
    if waiting:
        pull["waiting_for_ci"] = True
    if not Task.objects.filter(
        pk=task.pk, forgejo_pr_number=task.forgejo_pr_number, forgejo_pr_merged=False,
        sync_ci_required=task.sync_ci_required, forgejo_pr_approval=task.forgejo_pr_approval,
    ).update(
        forgejo_pr_number=pull["number"], forgejo_pr_url=pull["url"],
        forgejo_pr_approval=approval, sync_ci_required=waiting, updated_at=timezone.now(),
    ):
        raise error("Der Pull-Request des Tasks wurde inzwischen geändert oder gemergt.")
    return pull


def pick_manual_pull(task: Task, target_branch: str, pulls: Iterable[dict]) -> Optional[dict]:
    """Der erste PR, der den Task im Titel nennt, aufs Ziel zeigt und nicht verworfen wurde."""
    key = (task.task_key or "").strip()
    pattern = re.compile(rf"(?<![A-Za-z0-9-]){re.escape(key)}(?![0-9])")
    for pull in pulls:
        if task.has_archived_dummy_pr(pull["number"]):
            continue
        if pull["base_ref"] == target_branch and pattern.search(pull["title"] or ""):
            if pull["state"] == "closed" and not pull["merged"]:
                continue
            return pull
    return None


def mergeable_wait_seconds() -> int:
    try:
        from apps.system_settings.models import SystemSettings

        return max(0, min(60, int(SystemSettings.get_solo().forgejo_mergeable_wait_seconds)))
    except Exception:
        return DEFAULT_MERGEABLE_WAIT_SECONDS


def import_issues(project, items: list[dict[str, Any]], server: str, error: type[Exception]) -> tuple[int, list[str]]:
    """Legt Issues als Tasks an oder verknüpft sie. Rückgabe: (Anzahl neuer Tasks, Warnungen)."""
    from pydantic import ValidationError

    from apps.tasks.schemas import TaskKindIn

    imported = skipped = 0
    collided: list[str] = []
    for item in items:
        if item.get("pull_request"):
            continue
        num = item.get("number")
        if not num:
            continue
        html_url = item.get("html_url", "")
        title = (item.get("title") or "").strip()
        body = item.get("body", "") or ""

        linked = list(Task.objects.filter(project=project, forgejo_issue_number=num))
        if linked:
            # Dieselbe Nummer von einem anderen Server: nicht stillschweigend übergehen.
            host = urlsplit(html_url).netloc.lower()
            if all(t.forgejo_issue_url and urlsplit(t.forgejo_issue_url).netloc.lower() != host and str(t.id) not in body for t in linked):
                collided.append(f"#{num}")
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
            skipped += 1
            continue
        if "task_kind" not in item and any(
            label.get("name") == "PRUEFUNG" for label in item.get("labels") or [] if isinstance(label, dict)
        ):
            item = {**item, "task_kind": "PRUEFUNG"}
        try:
            task_kind = TaskKindIn.model_validate(item).task_kind
        except ValidationError as exc:
            raise error(f"Issue #{num} braucht die Art UMSETZUNG oder PRUEFUNG.") from exc
        Task.objects.create(
            task_kind=task_kind,
            project=project,
            title=title[:200] or f"{server} Issue #{num}",
            description=body,
            status="TODO" if item.get("state") == "open" else "REVIEW",
            forgejo_issue_number=num,
            forgejo_issue_url=html_url,
        )
        imported += 1
    warnings = [
        f"{skipped} von KIKokon angelegte Issues haben keinen Task mehr und wurden nicht erneut importiert."
    ] if skipped else []
    if collided:
        warnings.append(
            f"Unter einer anderen Serveradresse schon mit einem Task verknüpft und deshalb nicht importiert: {', '.join(collided[:20])}. "
            "Fehlt dazu ein Task, ihn bitte von Hand anlegen."
        )
    return imported, warnings
