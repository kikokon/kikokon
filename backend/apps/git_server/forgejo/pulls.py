import logging
from collections.abc import Callable
import errno
import os
import re
import time
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urljoin, urlsplit

import requests
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from ninja.errors import HttpError
from requests.exceptions import RequestException

from config.outbound_http import CredentialedRequestError, RedirectBlockedError, credentialed_request

from apps.git_server import shared
from apps.git_server.config import FORGEJO, git_server_config
from apps.git_server.errors import GitServerConflict, GitServerError, GitServerUnavailable
from apps.git_server.shared import empty_check_state as _ci_empty, job_short_name as _job_short_name
from apps.git_server.shared import _parse_iso_dt, normalize_status_context as _normalize_status_context
from apps.git_server.shared import runner_wait_note as runner_wait_note
from apps.git_server.shared import COMMIT_SHA, ISSUE_CLOSING_STATUSES, MERGEABLE_POLL_SECONDS
from apps.tasks.models import Task
# Bisherige Aufrufer holen die Freigabe weiter von hier.
from apps.tasks.pr_approval import (  # noqa: F401
    approval_for, awaiting_sync_evidence, is_current_pr_approved, mark_task_approved, record_linked_pr_approval,
    sync_approval_ready,
)


# Name wie vor dem Umzug, damit Log-Filter weiter greifen
logger = logging.getLogger("apps.tasks.services_forgejo")


# Ein Status, der so lange „läuft“, gehört zu einem hängen gebliebenen Lauf.
BUILD_STALE_AFTER = timedelta(hours=2)


class ForgejoSyncError(GitServerError):
    """Fehler bei der Validierung oder Kommunikation mit Forgejo."""


class ForgejoUnavailable(ForgejoSyncError, GitServerUnavailable):
    """Forgejo antwortet nicht."""


class ForgejoMergeConflict(ForgejoSyncError, GitServerConflict):
    """Der Stand des PRs oder die Merge-Bedingungen haben sich geändert."""


def forgejo_pr_lock_path():
    return Path(settings.DATA_DIR) / ".forgejo-pr.lock"


def serialize_pr_operations(view):
    """Koordiniert Freigaben und Merges zwischen den Backend-Workern."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        with forgejo_pr_lock_path().open("a+b") as lock:
            try:
                if os.name == "nt":
                    import msvcrt

                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                raise HttpError(409, "Eine PR-Freigabe oder ein Merge läuft bereits.") from exc
            return view(*args, **kwargs)

    return wrapped


def _require_forgejo_server() -> None:
    config = git_server_config()
    if config.server != FORGEJO:
        raise ForgejoSyncError(config.blocking_error or "Diese Funktion gibt es mit dem eingestellten Git-Server noch nicht.")


def require_forgejo_token() -> str:
    """API-Token für Forgejo. ForgejoSyncError, wenn der Git-Server nicht nutzbar eingestellt ist."""
    _require_forgejo_server()
    token = getattr(settings, "FORGEJO_API_TOKEN", "").strip()
    if not token:
        raise ForgejoSyncError("FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.")
    return token


def parse_forgejo_repo(git_url: str) -> tuple[str, str, str]:
    """
    Extrahiert (base_url, owner, repo) aus einer Projekt-git_url und prüft gegen FORGEJO_BASE_URL (SSRF-Schutz).
    """
    if not git_url:
        raise ForgejoSyncError("Projekt hat keine git_url hinterlegt.")

    _require_forgejo_server()
    allowed_base = getattr(settings, "FORGEJO_BASE_URL", "").strip().rstrip("/")
    if not allowed_base:
        raise ForgejoSyncError("FORGEJO_BASE_URL ist nicht konfiguriert.")

    try:
        allowed_parts = urlsplit(allowed_base)
        repo_parts = urlsplit(git_url.strip())
    except ValueError as exc:
        raise ForgejoSyncError("Ungültige Forgejo-URL.") from exc

    if (
        allowed_parts.scheme not in ("http", "https")
        or not allowed_parts.hostname
        or allowed_parts.username is not None
        or allowed_parts.query
        or allowed_parts.fragment
        or repo_parts.scheme.lower() != allowed_parts.scheme.lower()
        or repo_parts.netloc.lower() != allowed_parts.netloc.lower()
    ):
        raise ForgejoSyncError(
            # Ohne die Adresse selbst: Sie könnte Zugangsdaten enthalten.
            f"Die Adresse des Repos zeigt nicht auf die konfigurierte Forgejo-Instanz ({allowed_base})."
        )

    path_segments = [seg for seg in repo_parts.path.strip("/").split("/") if seg]
    if len(path_segments) < 2:
        raise ForgejoSyncError(f"Ungültiger Forgejo-Repository-Pfad in '{git_url}'.")

    owner = path_segments[-2]
    repo = path_segments[-1]
    if repo.endswith(".git"):
        repo = repo[:-4]

    if any(segment in (".", "..") or not re.fullmatch(r"[a-zA-Z0-9_.-]+", segment) for segment in (owner, repo)):
        raise ForgejoSyncError(f"Owner/Repository konnte aus '{git_url}' nicht ermittelt werden.")

    return allowed_base, owner, repo


def sync_task_to_forgejo(task: Task) -> Task:
    """
    Übergibt einen KIKokon-Task idempotent als Issue an das verknüpfte Forgejo-Repository.
    """
    if task.forgejo_issue_number:
        return task

    if not task.project and not getattr(task, "application", None):
        raise ForgejoSyncError("Task ist weder einem Projekt noch einer Anwendung zugeordnet.")

    token = require_forgejo_token()

    from apps.projects.models_applications import task_repo

    git_url, _ = task_repo(task)
    base_url, owner, repo = parse_forgejo_repo(git_url)
    api_url = f"{base_url}/api/v1/repos/{owner}/{repo}/issues"

    payload = shared.issue_payload(task)

    resp = forgejo_request(
        requests.post,
        api_url,
        json=payload,
        headers={
            "Authorization": f"token {token}",
            "Content-Type": "application/json",
        },
        timeout=10,
    )
    if resp.status_code not in (200, 201):
        raise ForgejoSyncError(
            f"Forgejo-API Fehler ({resp.status_code}): {resp.text[:300]}"
        )

    data = resp.json()
    task.forgejo_issue_number = data.get("number")
    task.forgejo_issue_url = data.get("html_url", "")
    task.save(update_fields=["forgejo_issue_number", "forgejo_issue_url", "updated_at"])
    return task


# ---------------------------------------------------------------------------
# Issues schließen: Ein erledigter Task schließt sein Issue in Forgejo (nie umgekehrt, kein Wiederöffnen)
# ---------------------------------------------------------------------------

ISSUE_PAGE_SIZE = 50
ISSUE_MAX_PAGES = 40


# ---------------------------------------------------------------------------
# Zugehörigkeit: Eine gespeicherte Nummer gilt nur in dem Repo, aus dem sie stammt
# ---------------------------------------------------------------------------

WEB_URL_CACHE_SECONDS = 300
MAX_REPO_MOVES = 5


def url_in_repo(url: str, repo_url: str) -> bool:
    """Ob die Adresse eines Issues oder Pull-Requests unter der Adresse des Repos liegt."""
    repo = (repo_url or "").strip().rstrip("/").lower().removesuffix(".git")
    return bool(repo) and (url or "").strip().lower().startswith(f"{repo}/")


def is_fork_pull(pull: dict, repository: Optional[dict] = None) -> bool:
    """True, wenn der Head-Branch des PRs in einem anderen Repository liegt als das Ziel."""
    head_repo = (pull.get("head") or {}).get("repo") or {}
    base_repo = (pull.get("base") or {}).get("repo") or repository or {}
    head_name = str(head_repo.get("full_name") or "").strip().lower()
    base_name = str(base_repo.get("full_name") or "").strip().lower()
    if head_repo.get("fork") and head_name != base_name:
        return True
    return bool(head_name and base_name and head_name != base_name)


def proves_task(task: Task, data: dict) -> bool:
    """Ob ein geladenes Issue oder ein geladener Pull-Request selbst belegt, dass er zum Task gehört.

    Das zählt, wenn die Adresse nichts mehr aussagt, etwa nach einer Umbenennung des Repos oder unter einer neuen
    Adresse des Servers. Belege sind die Task-ID im Text und der Branch, den KIKokon für den Task anlegt.
    """
    if is_fork_pull(data):
        return False
    if str(task.id) in f"{data.get('title') or ''}\n{data.get('body') or ''}".lower():
        return True
    head = data.get("head") or {}
    if not head:
        return False
    from apps.ai_assistant.sandbox_service import TaskWorktreeService

    # Ist der Branch gelöscht, steht sein Name nur noch in `label`.
    return TaskWorktreeService()._branch_name(task) in (head.get("ref"), head.get("label"))


def _repo_web_url(api: str, headers: dict, timeout: int) -> str:
    """Adresse des Repos im Browser. Sie kann anders beginnen als FORGEJO_BASE_URL. Leer, wenn Forgejo sie nicht nennt."""
    key = f"forgejo-web-url:{api}"
    url = cache.get(key)
    if not url:
        response = forgejo_request(requests.get, api, headers=headers, timeout=timeout)
        data = _pr_json(response, dict) if response.status_code == 200 else {}
        url = str(data.get("html_url") or "")
        if url:
            cache.set(key, url, WEB_URL_CACHE_SECONDS)
    return url


def _moved_to(base_url: str, name: str, headers: dict, timeout: float | tuple[float, float]) -> str:
    """Neuer Name (`besitzer/repo`), auf den Forgejo einen früheren Namen weiterleitet, sonst leer."""
    key = f"forgejo-repo-moved:{base_url}/{name}".lower()
    moved = cache.get(key)
    if moved is not None:
        return moved
    moved, url = "", f"{base_url}/api/v1/repos/{name}"
    try:
        response = forgejo_request(requests.get, url, headers=headers, timeout=timeout)
        if response.status_code not in (200, 404):
            raise ForgejoSyncError(f"Früheres Repo nicht abrufbar (HTTP {response.status_code}).")
    except ForgejoSyncError as exc:
        if not isinstance(exc.__cause__, RedirectBlockedError):
            raise
        # Nur der Name wird übernommen. Abgefragt wird immer der eingestellte Server.
        target = urlsplit(urljoin(url, exc.__cause__.location))
        found = re.search(r"/api/v1/repos/([a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+)/?$", target.path)
        if found and target.netloc.lower() == urlsplit(base_url).netloc.lower():
            moved = found[1]
    cache.set(key, moved, WEB_URL_CACHE_SECONDS)
    return moved


def was_renamed_to(
    saved: str, base_url: str, owner: str, repo: str, headers: dict, timeout: float | tuple[float, float] = 10,
) -> bool:
    """Ob die gespeicherte Adresse aus der Zeit stammt, bevor dieses Repo umbenannt oder verschoben wurde.

    Den Beleg liefert nur Forgejo selbst: Es leitet den alten Namen weiter, bis ihn ein anderes Repo bekommt. Derselbe
    Servername genügt nicht, sonst gälte jedes andere Repo dort als das eigene.
    """
    own, saved = f"{owner}/{repo}".lower(), saved.strip().lower()

    def old_name(base: str) -> str:
        found = re.match(r"([a-z0-9_.-]+/[a-z0-9_.-]+)/(?:issues|pulls)/\d+", saved.removeprefix(f"{base}/"))
        return found[1] if found and saved.startswith(f"{base}/") else ""

    name = old_name(base_url.lower())
    if not name:
        web = _repo_web_url(f"{base_url}/api/v1/repos/{owner}/{repo}", headers, timeout).rstrip("/").lower()
        name = old_name(web.removesuffix(f"/{own}")) if web.endswith(f"/{own}") else ""
    for _ in range(MAX_REPO_MOVES):
        if name in ("", own):
            break
        name = _moved_to(base_url, name, headers, timeout).lower()
    return name == own


def is_own_issue(task: Task, repo_url: str, api: str, headers: dict, timeout: int = 10) -> bool:
    """Ob die am Task gespeicherte Issue-Nummer in dieses Repo gehört. Fragt Forgejo nur, wenn die Adresse abweicht."""
    saved = task.forgejo_issue_url
    if not saved or url_in_repo(saved, repo_url) or url_in_repo(saved, _repo_web_url(api, headers, timeout)):
        return True
    found = forgejo_request(requests.get, f"{api}/issues/{task.forgejo_issue_number}", headers=headers, timeout=timeout)
    if found.status_code not in (200, 404):
        raise ForgejoSyncError(f"Issue #{task.forgejo_issue_number} nicht abrufbar (HTTP {found.status_code}).")
    if found.status_code == 200:
        base_url, owner, repo = parse_forgejo_repo(repo_url)
        if proves_task(task, _pr_json(found, dict)) or was_renamed_to(saved, base_url, owner, repo, headers, timeout):
            return True
    logger.warning(
        "Issue #%s bleibt unberührt: Es lässt sich Task %s nach dem Wechsel des Repos nicht zuordnen.",
        task.forgejo_issue_number, task.id,
    )
    return False


def foreign_issues_warning(tasks: list[Task]) -> str:
    """Hinweis zu Issues, die `is_own_issue` nicht zuordnen konnte."""
    listed = ", ".join(f"#{task.forgejo_issue_number} ({task.id})" for task in tasks[:20])
    return (
        f"Diese Issues lassen sich ihrem Task nicht zuordnen und bleiben unberührt: {listed}. "
        "Gehört ein Issue doch zum Task, die Task-ID aus der Klammer in Forgejo in seine Beschreibung eintragen."
    )


def close_task_issue(task: Task, timeout: int = 10) -> bool:
    """Schließt das Issue des Tasks in Forgejo, nie ein fremdes. False, wenn es unberührt bleibt."""
    if not task.forgejo_issue_number:
        return False
    api, base_url, owner, repo, headers = _api_parts(task)
    if not is_own_issue(task, f"{base_url}/{owner}/{repo}", api, headers, timeout):
        return False
    resp = forgejo_request(
        requests.patch,
        f"{api}/issues/{task.forgejo_issue_number}", json={"state": "closed"}, headers=headers, timeout=timeout,
    )
    if resp.status_code not in (200, 201):
        raise ForgejoSyncError(f"Issue #{task.forgejo_issue_number} nicht geschlossen (HTTP {resp.status_code}).")
    return True


def open_issue_numbers(api_url: str, headers: dict) -> set:
    """Nummern aller offenen Issues (ohne Pull-Requests) eines Repos."""
    numbers = set()
    for page in range(1, ISSUE_MAX_PAGES + 1):
        resp = forgejo_request(
            requests.get,
            api_url, params={"state": "open", "type": "issues", "limit": ISSUE_PAGE_SIZE, "page": page},
            headers=headers, timeout=10,
        )
        if resp.status_code != 200:
            raise ForgejoSyncError(f"Offene Issues nicht abrufbar (HTTP {resp.status_code}).")
        items = resp.json() or []
        if not isinstance(items, list):
            raise ForgejoSyncError("Forgejo hat keine Issue-Liste geliefert.")
        numbers.update(i.get("number") for i in items if isinstance(i, dict) and not i.get("pull_request"))
        if len(items) < ISSUE_PAGE_SIZE:
            break
    numbers.discard(None)
    return numbers


def close_finished_task_issues(tasks, api_url: str, headers: dict) -> tuple[int, list]:
    """Schließt die noch offenen Issues erledigter Tasks eines Repos. Rückgabe: (Anzahl geschlossen, Warnungen)."""
    finished = [t for t in tasks if t.forgejo_issue_number and t.status in ISSUE_CLOSING_STATUSES]
    if not finished:
        return 0, []
    try:
        still_open = open_issue_numbers(api_url, headers)
    except ForgejoSyncError as exc:
        return 0, [f"Erledigte Issues nicht geschlossen: {exc}"]
    closed, failed, foreign = 0, [], []
    for task in finished:
        if task.forgejo_issue_number not in still_open:
            continue
        try:
            if close_task_issue(task):
                closed += 1
            else:
                foreign.append(task)
        except ForgejoSyncError:
            failed.append(f"#{task.forgejo_issue_number}")
    warnings = [f"Diese Issues ließen sich nicht schließen: {', '.join(failed[:20])}."] if failed else []
    if foreign:
        warnings.append(foreign_issues_warning(foreign))
    return closed, warnings


def _close_issue_quietly(task_id) -> None:
    from django.db import close_old_connections

    from apps.git_server import git_server

    try:
        task = Task.objects.select_related("project", "application").filter(pk=task_id).first()
        if task and task.forgejo_issue_number and task.status in ISSUE_CLOSING_STATUSES:
            git_server().close_task_issue(task, timeout=5)
    except Exception as exc:  # der Statuswechsel ist längst gespeichert; der nächste Projekt-Sync holt es nach
        logger.warning("Forgejo-Issue zu Task %s nicht geschlossen: %s", task_id, exc)
    finally:
        close_old_connections()


def close_task_issue_after_commit(task_id) -> None:
    """Schließt das Issue nach dem Commit im Hintergrund. Blockiert und verhindert den Statuswechsel nie."""
    import threading

    from django.db import transaction

    if git_server_config().server == FORGEJO and not getattr(settings, "FORGEJO_API_TOKEN", "").strip():
        return
    transaction.on_commit(
        lambda: threading.Thread(target=_close_issue_quietly, args=(task_id,), daemon=True).start()
    )


# ---------------------------------------------------------------------------
# Pull-Requests für die KI-Freigabe (Freigeben = PR, Mergen = Knopf in KIKokon)
# ---------------------------------------------------------------------------

def _api_parts(task: Task):
    token = require_forgejo_token()
    if not task.project and not getattr(task, "application", None):
        raise ForgejoSyncError("Task ist weder einem Projekt noch einer Anwendung zugeordnet.")
    from apps.projects.models_applications import task_repo

    git_url, _ = task_repo(task)
    base_url, owner, repo = parse_forgejo_repo(git_url)
    headers = {"Authorization": f"token {token}", "Content-Type": "application/json"}
    return f"{base_url}/api/v1/repos/{owner}/{repo}", base_url, owner, repo, headers


def _api(task: Task):
    api, _, _, _, headers = _api_parts(task)
    return api, headers


def repo_id(task: Task) -> str:
    """API-Adresse des Repos. So steht es auch in den schon gespeicherten Freigaben."""
    return _api(task)[0]


def can_dispatch_workflow(git_url: str) -> bool:
    try:
        require_forgejo_token()
        parse_forgejo_repo(git_url)
    except ForgejoSyncError:
        return False
    return True


def _pr_summary(data: dict) -> dict:
    head = data.get("head") or {}
    return {
        "number": data.get("number"),
        "url": data.get("html_url", ""),
        "state": data.get("state", ""),
        "merged": bool(data.get("merged")),
        "merged_at": data.get("merged_at") or "",
        "merge_commit_sha": data.get("merge_commit_sha") or "",
        "mergeable": data.get("mergeable"),
        "head_ref": head.get("ref", ""),
        "head_sha": head.get("sha", ""),
        "base_ref": (data.get("base") or {}).get("ref", ""),
        "title": data.get("title", ""),
        "updated_at": data.get("updated_at") or "",
    }


def forgejo_request(
    method: Callable[..., requests.Response], url: str, *, timeout: float | tuple[float, float], **kwargs: Any,
) -> requests.Response:
    try:
        return credentialed_request(method, url, timeout=timeout, **kwargs)
    except CredentialedRequestError as exc:
        raise ForgejoSyncError(str(exc)) from exc
    except RequestException as exc:
        raise ForgejoUnavailable("Forgejo ist nicht erreichbar oder hat die Anfrage abgebrochen.") from exc


def _pr_json(response, expected_type):
    try:
        data = response.json()
    except ValueError as exc:
        raise ForgejoSyncError("Forgejo hat keine gültige JSON-Antwort geliefert.") from exc
    if not isinstance(data, expected_type):
        raise ForgejoSyncError("Forgejo hat eine unerwartete Antwort geliefert.")
    return data


def _status_entries(data: dict) -> list:
    """Einzelprüfungen eines Commits. `null` heißt keine, eine fehlende oder ungültige Liste ist ein Fehler."""
    entries = data.get("statuses")
    if entries is None and "statuses" in data:
        return []
    if not isinstance(entries, list):
        raise ForgejoSyncError("Forgejo hat keine CI-Statusliste geliefert.")
    return entries


def find_open_pr(task: Task, branch: str, base: str):
    api, headers = _api(task)
    resp = forgejo_request(
        requests.get, f"{api}/pulls", params={"state": "open", "limit": 50}, headers=headers, timeout=10,
    )
    if resp.status_code != 200:
        raise ForgejoSyncError(f"Forgejo-API Fehler ({resp.status_code}): {resp.text[:300]}")
    for pr in _pr_json(resp, list):
        if (pr.get("head") or {}).get("ref") == branch and (pr.get("base") or {}).get("ref") == base:
            return _pr_summary(pr)
    return None


def create_or_update_pr(task: Task, branch: str, base: str, published_sha: str) -> dict:
    """Verknüpft die Freigabe mit dem PR für den bestätigten Push."""
    shared.check_published_sha(published_sha, ForgejoSyncError)
    api, headers = _api(task)
    existing = find_open_pr(task, branch, base)
    if existing is None:
        resp = forgejo_request(
            requests.post,
            f"{api}/pulls",
            json=shared.pull_payload(task, branch, base, "Forgejo"),
            headers=headers,
            timeout=15,
        )
        if resp.status_code not in (200, 201):
            raise ForgejoSyncError(f"Pull-Request konnte nicht angelegt werden ({resp.status_code}): {resp.text[:300]}")
        existing = _pr_summary(_pr_json(resp, dict))
        existing["created"] = True
    return shared.link_pull(
        task, api, existing, branch, base, published_sha, lambda: get_ci_state(task, published_sha)["state"], ForgejoSyncError,
    )


def get_pr(task: Task, *, number: Optional[int] = None, timeout: float | tuple[float, float] = 10) -> dict:
    number = number or task.forgejo_pr_number
    if not number:
        raise ForgejoSyncError("Für diesen Task gibt es noch keinen Pull-Request.")
    api, base_url, owner, repo, headers = _api_parts(task)
    resp = forgejo_request(requests.get, f"{api}/pulls/{number}", headers=headers, timeout=timeout)
    if resp.status_code != 200:
        # Ohne Antworttext: Er kann interne Namen und Adressen nennen und landet in der Oberfläche.
        raise ForgejoSyncError(f"Pull-Request nicht abrufbar (HTTP {resp.status_code}).")
    data = _pr_json(resp, dict)
    summary = _pr_summary(data)
    if summary["number"] != number:
        raise ForgejoSyncError("Forgejo hat einen anderen Pull-Request zurückgegeben.")
    # Nach einem Wechsel des Git-Servers gehört die gespeicherte Nummer sonst zu einem fremden Pull-Request. Welche
    # Adresse Forgejo für dieses Repo meldet, steht schon in der Antwort.
    saved = task.forgejo_pr_url or ""
    if (
        number == task.forgejo_pr_number and saved and saved.lower() != (summary["url"] or "").lower()
        and not url_in_repo(saved, f"{base_url}/{owner}/{repo}") and not proves_task(task, data)
        and not was_renamed_to(saved, base_url, owner, repo, headers, timeout)
    ):
        logger.warning("PR #%s lässt sich Task %s nach dem Wechsel des Repos nicht zuordnen.", number, task.id)
        raise ForgejoSyncError(
            f"Pull-Request #{number} lässt sich dem Task nicht zuordnen, weil er unter einer anderen Adresse verknüpft "
            f"wurde. Gehört er zum Task, in Forgejo die Task-ID {task.id} in seine Beschreibung eintragen. Sonst legt "
            "„Freigeben“ aus dem Worktree des Tasks einen neuen an."
        )
    return summary


def get_branch_head(task: Task, branch: str) -> str:
    api, headers = _api(task)
    response = forgejo_request(requests.get, f"{api}/branches/{quote(branch, safe='')}", headers=headers, timeout=10)
    if response.status_code != 200:
        raise ForgejoSyncError("Der gepushte Task-Branch ist nicht abrufbar.")
    data = _pr_json(response, dict)
    commit = data.get("commit")
    sha = commit.get("id") if isinstance(commit, dict) else None
    if data.get("name") != branch or not isinstance(sha, str) or not COMMIT_SHA.fullmatch(sha):
        raise ForgejoSyncError("Forgejo hat keinen gültigen Stand für den Task-Branch geliefert.")
    return sha


def _repo_request(git_url: str, method: str, path: str, *, timeout: float = 10, **kwargs: Any) -> requests.Response:
    """Aufruf zu einem Repo ohne Task."""
    token = require_forgejo_token()
    base_url, owner, repo = parse_forgejo_repo(git_url)
    return forgejo_request(
        getattr(requests, method), f"{base_url}/api/v1/repos/{owner}/{repo}/{path}",
        headers={"Authorization": f"token {token}", "Content-Type": "application/json"}, timeout=timeout, **kwargs,
    )


def find_branch(git_url: str, branch: str, *, timeout: float = 10) -> Optional[str]:
    response = _repo_request(git_url, "get", f"branches/{quote(branch, safe='')}", timeout=timeout)
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise ForgejoSyncError(f"Forgejo HTTP {response.status_code}")
    commit = _pr_json(response, dict).get("commit")
    sha = str((commit if isinstance(commit, dict) else {}).get("id") or "").strip().lower()
    if not COMMIT_SHA.fullmatch(sha):
        raise ForgejoSyncError(f"Kein gültiger {branch}-Commit")
    return sha


def get_repo_head(git_url: str, branch: str = "main") -> str:
    """Stand eines Branches ohne Task, für die Anzeige des main-Builds."""
    sha = find_branch(git_url, branch, timeout=5)
    if sha is None:
        raise ForgejoSyncError("Forgejo HTTP 404")
    return sha


def create_branch(git_url: str, branch: str, sha: str) -> None:
    response = _repo_request(git_url, "post", "branches", json={"new_branch_name": branch, "old_ref_name": sha}, timeout=15)
    if response.status_code not in (200, 201):
        raise ForgejoSyncError(f"Forgejo HTTP {response.status_code}: {response.text[:200]}")


def compare(git_url: str, older: str, newer: str) -> dict:
    response = _repo_request(
        git_url, "get", f"compare/{older}...{newer}", params={"verification": "false", "files": "false", "stat": "false"}, timeout=5,
    )
    if response.status_code != 200:
        raise ForgejoSyncError(f"Forgejo HTTP {response.status_code}")
    data = _pr_json(response, dict)
    total, commits = data.get("total_commits"), data.get("commits") or []
    if type(total) is not int or total < 0 or not isinstance(commits, list):
        raise ForgejoSyncError("Forgejo hat keinen gültigen Commit-Vergleich geliefert.")
    return {"total": total, "messages": shared.commit_messages(commits), "complete": len(commits) == total}


def build_statuses(git_url: str, sha: str) -> list[dict]:
    """Stage und Build-Stand verwenden dieselbe Statusantwort."""
    from apps.cicd.services_stage_version import SHORT_CACHE_SECONDS, _cached

    def load():
        response = _repo_request(git_url, "get", f"commits/{sha}/status", timeout=5)
        if response.status_code != 200:
            raise ForgejoSyncError(f"Forgejo HTTP {response.status_code}")
        entries = _status_entries(_pr_json(response, dict))
        return _latest_statuses_per_job([item for item in entries if isinstance(item, dict)])

    return _cached(f"stage-version:status:{git_url}:{sha}", SHORT_CACHE_SECONDS, load)


def is_build_running(git_url: str, sha: str) -> bool:
    fresh = timezone.now() - BUILD_STALE_AFTER
    return any(
        _status_bucket(entry) == "pending" and (_status_timestamp(entry) or timezone.now()) > fresh
        for entry in build_statuses(git_url, sha)
    )


def get_repo_pull(git_url: str, number: int) -> Optional[dict]:
    response = _repo_request(git_url, "get", f"pulls/{number}")
    data = _pr_json(response, dict) if response.status_code == 200 else {}
    return {**_pr_summary(data), "body": str(data.get("body") or "")} if data and not is_fork_pull(data) else None


def find_repo_pull(git_url: str, head: str, base: str) -> Optional[dict]:
    response = _repo_request(git_url, "get", "pulls", params={"state": "open", "limit": 50})
    if response.status_code != 200:
        raise ForgejoSyncError(f"Forgejo-API Fehler ({response.status_code}) beim Lesen der Pull-Requests.")
    for data in _pr_json(response, list):
        pull = _pr_summary(data)
        if (pull["head_ref"], pull["base_ref"]) == (head, base):
            return pull
    return None


def create_repo_pull(git_url: str, head: str, base: str, title: str, body: str) -> dict:
    response = _repo_request(git_url, "post", "pulls", json={"head": head, "base": base, "title": title, "body": body}, timeout=15)
    if response.status_code not in (200, 201):
        raise ForgejoSyncError(f"Forgejo HTTP {response.status_code}: {response.text[:200]}")
    return _pr_summary(_pr_json(response, dict))


def commit_includes(
    task: Task, image_commit: str, merge_commit: str, *, timeout: float | tuple[float, float] = 10,
) -> bool:
    """Prüft, ob der Merge-Commit im Image-Commit enthalten ist."""
    if not (COMMIT_SHA.fullmatch(image_commit) and COMMIT_SHA.fullmatch(merge_commit)):
        raise ForgejoSyncError("Ungültiger Commit für den Forgejo-Vergleich.")
    if image_commit == merge_commit:
        return True
    api, headers = _api(task)
    # Der Drei-Punkt-Vergleich zählt die Commits vom gemeinsamen Vorfahren bis zum rechten Commit.
    resp = forgejo_request(
        requests.get, f"{api}/compare/{image_commit}...{merge_commit}",
        headers=headers, params={"verification": "false", "files": "false"}, timeout=timeout,
    )
    if resp.status_code != 200:
        raise ForgejoSyncError(f"Forgejo konnte die Commits nicht vergleichen (HTTP {resp.status_code}).")
    total = _pr_json(resp, dict).get("total_commits")
    if type(total) is not int or total < 0:
        raise ForgejoSyncError("Forgejo hat keinen gültigen Commit-Vergleich geliefert.")
    return total == 0


def commit_is_ancestor(
    task: Task, commit: str, head: str, *, next_timeout: Callable[[], float | tuple[float, float]] = lambda: 10,
) -> bool:
    """Nachweis, dass commit ein Vorfahre von head ist (oder derselbe Stand). Fragt vor jedem Aufruf nach dem Zeitlimit.

    Ohne gemeinsame Historie meldet Forgejo in beide Richtungen 0 Commits. Erst der Gegenvergleich belegt die Abstammung.
    """
    if commit == head:
        return commit_includes(task, head, commit, timeout=next_timeout())
    return (
        commit_includes(task, head, commit, timeout=next_timeout())
        and not commit_includes(task, commit, head, timeout=next_timeout())
    )


def find_pr_for_task(task: Task, target_branch: str) -> Optional[dict]:
    """TW-174: Einen von Hand angelegten Pull-Request finden, der den Task im Titel nennt und aufs Ziel zielt.

    „Freigeben“ am Task merkt sich seinen PR selbst. Wer den PR in Forgejo von Hand anlegt (wie im
    Hotfix-Probelauf 1.0.1), hat diese Verknüpfung nicht; das Release-Gate hielt den Task dann für offen.
    """
    if not (task.task_key or "").strip() or not target_branch:
        return None
    api, headers = _api(task)
    resp = forgejo_request(
        requests.get, f"{api}/pulls", params={"state": "all", "sort": "recentupdate", "limit": 50},
        headers=headers, timeout=10,
    )
    if resp.status_code != 200:
        return None
    return shared.pick_manual_pull(task, target_branch, (_pr_summary(data) for data in _pr_json(resp, list)))


def get_pr_settled(task: Task, max_wait: Optional[int] = None) -> dict:
    """Wie get_pr, wartet aber kurz, bis Forgejo die Mergebarkeit neu berechnet hat.

    Direkt nach einem Push meldet Forgejo für einen offenen PR oft noch `mergeable = false`
    oder gar nichts, obwohl kein Konflikt besteht. Erst wenn der Wert nach der Wartezeit
    nicht `true` ist, gilt er.
    """
    pr = get_pr(task)
    wait = shared.mergeable_wait_seconds() if max_wait is None else max(0, int(max_wait))
    deadline = time.monotonic() + wait
    while (
        pr["state"] == "open" and not pr["merged"] and pr["mergeable"] is not True
        and time.monotonic() + MERGEABLE_POLL_SECONDS <= deadline
    ):
        time.sleep(MERGEABLE_POLL_SECONDS)
        pr = get_pr(task)
    return pr


def _normalize_forgejo_url(raw_url: str, base_url: str) -> str:
    url = str(raw_url or "").strip()
    if not url:
        return ""
    if url.startswith("/") and not url.startswith("//"):
        url = f"{base_url.rstrip('/')}{url}"
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return ""
    return url


def _pick_timestamp(items: list, fields: tuple[str, ...]) -> str:
    best = ""
    for item in items:
        if not isinstance(item, dict):
            continue
        for field in fields:
            val = str(item.get(field) or "").strip()
            if val:
                if not best or val > best:
                    best = val
                break
    return best


_WORKFLOW_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _status_bucket(status_entry: dict) -> str:
    raw = str(status_entry.get("status") or status_entry.get("state") or "").strip().lower()
    if raw in ("failure", "error", "timed_out", "cancelled", "canceled"):
        return "failure"
    if raw in ("pending", "waiting", "running", "in_progress", "queued", "requested"):
        return "pending"
    if raw == "success":
        return "success"
    return "pending"


def _status_timestamp(status_entry: dict) -> Optional[datetime]:
    for field in ("updated_at", "created_at"):
        dt = _parse_iso_dt(status_entry.get(field) or "")
        if dt is not None:
            return dt
    return None


def _latest_statuses_per_job(statuses: list[dict]) -> list[dict]:
    """Wertet je Job den neuesten Lauf aus (TW-402), fail-closed bei Gleichstand oder fehlendem Zeitstempel."""
    groups: list[list[dict]] = []
    index_by_key: dict[str, int] = {}
    for entry in statuses:
        key = _normalize_status_context(entry.get("context") or "")
        if not key:
            groups.append([entry])
            continue
        idx = index_by_key.get(key)
        if idx is None:
            index_by_key[key] = len(groups)
            groups.append([entry])
        else:
            groups[idx].append(entry)

    severity = {"failure": 2, "pending": 1, "success": 0}
    winners: list[dict] = []
    for group in groups:
        if len(group) == 1:
            winners.append(group[0])
            continue
        dated = [(entry, _status_timestamp(entry)) for entry in group]
        all_dated = all(ts is not None for _, ts in dated)
        if all_dated:
            max_ts = max(ts for _, ts in dated if ts is not None)
            newest = [entry for entry, ts in dated if ts == max_ts]
            newest.sort(key=lambda e: severity.get(_status_bucket(e), 1), reverse=True)
            winners.append(newest[0])
            continue
        # Fail-closed: ohne belastbare Zeitstempel darf kein grüner Status einen roten überstimmen
        failing = [(e, ts) for e, ts in dated if _status_bucket(e) == "failure"]
        if failing:
            dated_fail = [(e, ts) for e, ts in failing if ts is not None]
            winners.append(max(dated_fail, key=lambda pair: pair[1])[0] if dated_fail else failing[0][0])
            continue
        pending = [e for e, _ in dated if _status_bucket(e) == "pending"]
        if pending:
            winners.append(pending[0])
            continue
        dated_ok = [(e, ts) for e, ts in dated if ts is not None]
        winners.append(max(dated_ok, key=lambda pair: pair[1])[0] if dated_ok else group[-1])
    return winners


def jobs_waiting_for_runner(statuses: list[dict]) -> list[dict]:
    """Jobs, die Forgejo noch keinem Runner zugeteilt hat. Blockierte Jobs warten auf andere Jobs und zählen nicht."""
    return [
        {"job": _job_short_name(s.get("context") or ""), "since": s.get("created_at") or s.get("updated_at") or ""}
        for s in statuses
        if _status_bucket(s) == "pending" and s.get("description") == "Waiting to run"
    ]


def _extract_run_url(run: dict, base_url: str, owner: str, repo: str) -> str:
    run_url = _normalize_forgejo_url(run.get("html_url") or "", base_url)
    if not run_url:
        raw_api_or_web = str(run.get("url") or "").strip()
        if raw_api_or_web and "/api/v1/" not in raw_api_or_web:
            run_url = _normalize_forgejo_url(raw_api_or_web, base_url)
    if not run_url:
        run_id = run.get("id")
        if isinstance(run_id, int) and not isinstance(run_id, bool) and run_id > 0:
            run_url = _normalize_forgejo_url(f"/{owner}/{repo}/actions/runs/{run_id}", base_url)
    return run_url


def _fetch_actions_runs(api: str, headers: dict, sha: str, *, require_complete: bool = False) -> Optional[list[dict]]:
    limit = 50
    try:
        resp = forgejo_request(
            requests.get, f"{api}/actions/runs", params={"head_sha": sha, "limit": limit}, headers=headers, timeout=10,
        )
    except ForgejoSyncError:
        return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    runs = data.get("workflow_runs") if isinstance(data, dict) else data
    if not isinstance(runs, list):
        return None
    if require_complete:
        # Bei voller Seite könnten neue Läufe die Seitengrenze verschieben.
        if len(runs) >= limit or (isinstance(data, dict) and data.get("total_count", len(runs)) != len(runs)):
            return None
        if any(not isinstance(r, dict) or not (r.get("head_sha") or r.get("commit_sha")) for r in runs):
            return None
    # Forgejo 15 nennt Stand und Beginn anders als GitHub
    runs = [
        {**r, "head_sha": r.get("head_sha") or r.get("commit_sha"), "created_at": r.get("created_at") or r.get("created"),
         "updated_at": r.get("updated_at") or r.get("updated")}
        for r in runs if isinstance(r, dict)
    ]
    return [
        r for r in runs
        if isinstance(r, dict) and str(r.get("head_sha") or "").strip().lower() == sha.lower()
    ]


def actions_disabled(task: Task) -> bool:
    """True nur, wenn Forgejo ausdrücklich meldet, dass Actions am Repository abgeschaltet ist."""
    api, headers = _api(task)
    try:
        resp = forgejo_request(requests.get, api, headers=headers, timeout=10)
        return resp.status_code == 200 and _pr_json(resp, dict).get("has_actions") is False
    except ForgejoSyncError:
        return False


def get_push_jobs(task: Task, sha: str, branch: str) -> tuple[Optional[int], list[dict]]:
    """Forgejo 15 liefert die Jobs mehrerer Läufe gemeinsam, neueste Tasks zuerst."""
    api, headers = _api(task)
    run_number = None
    jobs = {}
    limit = 50
    for page in range(1, 6):
        resp = forgejo_request(
            requests.get, f"{api}/actions/tasks", params={"limit": limit, "page": page},
            headers=headers, timeout=10,
        )
        if resp.status_code != 200:
            raise ForgejoSyncError(f"Jobs des CI-Laufs nicht abrufbar (HTTP {resp.status_code}).")
        data = _pr_json(resp, dict)
        entries = data.get("workflow_runs")
        if not isinstance(entries, list) or not all(isinstance(job, dict) for job in entries):
            raise ForgejoSyncError("Forgejo hat keine gültige Jobliste geliefert.")
        for job in entries:
            if (job.get("head_sha") != sha or job.get("head_branch") != branch
                    or job.get("event") != "push" or job.get("workflow_id") != "ci-cd.yml"):
                continue
            number, job_id, name = job.get("run_number"), job.get("id"), job.get("name")
            if (type(number) is not int or number <= 0 or type(job_id) is not int or job_id <= 0
                    or not isinstance(name, str) or not name):
                raise ForgejoSyncError("Forgejo hat ungültige Jobdaten geliefert.")
            if run_number is None or number > run_number:
                run_number = number
                jobs.clear()
            if number == run_number and (name not in jobs or job_id > jobs[name]["id"]):
                jobs[name] = job
        if len(entries) < limit or page * limit == data.get("total_count"):
            break
    return run_number, list(jobs.values())


def _find_actions_run(
    api: str, base_url: str, owner: str, repo: str, headers: dict, sha: str, *, failed_only: bool = False
) -> tuple[str, str]:
    """Fallback für Forgejo 15: sucht den Actions-Lauf über /actions/runs gefiltert nach head_sha."""
    matching = _fetch_actions_runs(api, headers, sha)
    if not matching:
        return "", ""
    chosen = matching[0]
    if failed_only:
        for r in matching:
            st = str(r.get("status") or "").lower()
            concl = str(r.get("conclusion") or "").lower()
            if st in ("failure", "error", "timed_out") or concl in ("failure", "error", "timed_out"):
                chosen = r
                break
    run_url = _extract_run_url(chosen, base_url, owner, repo)
    run_ts = _pick_timestamp([chosen], ("completed_at", "updated_at", "started_at", "created_at"))
    return run_url, run_ts


def _interpret_actions_run_state(run: dict) -> str:
    """Wertet Status und Conclusion eines Forgejo-Actions-Laufs fail-closed aus."""
    status = str(run.get("status") or "").strip().lower()
    conclusion = str(run.get("conclusion") or "").strip().lower()
    if status in ("queued", "waiting", "in_progress", "running", "pending", "requested", "blocked"):
        return "pending"
    if conclusion:
        if conclusion == "success":
            return "success" if status in ("success", "completed") else "unknown"
        if conclusion in ("failure", "error", "timed_out", "cancelled", "canceled", "action_required", "startup_failure", "skipped"):
            return "failure"
        return "pending" if status != "completed" else "failure"
    if status == "success":
        return "success"
    if status in ("failure", "error", "timed_out", "cancelled", "canceled", "skipped", "completed"):
        return "failure"
    return "pending"


def _dispatched_workflow(dispatch: dict) -> str:
    return str(dispatch.get("workflow") or "ci-cd.yml").rsplit("/", 1)[-1]


def _run_workflow(run: dict) -> str:
    """Dateiname des Workflows, leer ohne Angabe."""
    return str(run.get("path") or run.get("workflow_id") or "").split("@")[0].rsplit("/", 1)[-1]


def _match_dispatched_run(runs: list[dict], dispatch: dict) -> Optional[dict]:
    """Der neu gestartete Lauf. Läufe anderer Workflows desselben Commits kommen nie infrage."""
    workflow = _dispatched_workflow(dispatch)
    run_id = dispatch.get("run_id")
    if isinstance(run_id, int) and not isinstance(run_id, bool) and run_id > 0:
        by_id = next((r for r in runs if r.get("id") == run_id), None)
        if by_id is None or _run_workflow(by_id) == workflow:
            return by_id
    runs = [r for r in runs if _run_workflow(r) == workflow]

    known_ids = {
        rid for rid in (dispatch.get("known_run_ids") or [])
        if isinstance(rid, int) and not isinstance(rid, bool)
    }
    max_known = max(known_ids) if known_ids else 0
    dispatched_dt = _parse_iso_dt(dispatch.get("dispatched_at") or "")
    cutoff = (dispatched_dt - timedelta(seconds=60)) if dispatched_dt else None

    candidates: list[dict] = []
    for r in runs:
        rid = r.get("id")
        if isinstance(rid, int) and rid in known_ids:
            continue
        event = str(r.get("event") or "").strip().lower()
        if event and event != "workflow_dispatch":
            continue
        run_ts = _parse_iso_dt(_pick_timestamp([r], ("created_at", "started_at", "updated_at", "completed_at")))
        if cutoff is not None and run_ts is not None:
            if run_ts < cutoff and not (isinstance(rid, int) and max_known and rid > max_known):
                continue
        candidates.append(r)

    if not candidates:
        return None
    candidates.sort(
        key=lambda r: (
            r.get("id") if isinstance(r.get("id"), int) else -1,
            _pick_timestamp([r], ("created_at", "started_at", "updated_at", "completed_at")),
        ),
        reverse=True,
    )
    return candidates[0]


def dispatch_repo_workflow(
    git_url: str, ref: str, *, workflow: str = "ci-cd.yml", head_sha: str = ""
) -> dict:
    """Löst einen Forgejo workflow_dispatch für das angegebene Repo und den Branch aus (TW-402)."""
    token = require_forgejo_token()
    clean_ref = str(ref or "").strip()
    if not clean_ref or any(c.isspace() for c in clean_ref):
        raise ForgejoSyncError("Ungültiger Branch für den CI-Neustart.")
    clean_wf = str(workflow or "ci-cd.yml").strip()
    if not _WORKFLOW_FILE_RE.fullmatch(clean_wf):
        raise ForgejoSyncError("Ungültiger Workflow-Dateiname.")

    base_url, owner, repo = parse_forgejo_repo(git_url)
    api = f"{base_url}/api/v1/repos/{owner}/{repo}"
    headers = {"Authorization": f"token {token}", "Content-Type": "application/json"}

    known_run_ids: list[int] = []
    if head_sha and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head_sha):
        existing = _fetch_actions_runs(api, headers, head_sha) or []
        known_run_ids = [
            r["id"] for r in existing
            if isinstance(r.get("id"), int) and not isinstance(r.get("id"), bool)
        ]

    resp = forgejo_request(
        requests.post,
        f"{api}/actions/workflows/{quote(clean_wf, safe='')}/dispatches",
        json={"ref": clean_ref, "return_run_info": True},  # Forgejo 15 nennt damit den gestarteten Lauf
        headers=headers,
        timeout=15,
    )
    if resp.status_code not in (200, 201, 202, 204):
        raise ForgejoSyncError(f"Forgejo hat den CI-Neustart abgelehnt (HTTP {resp.status_code}): {resp.text[:300]}")

    dispatched_at = timezone.now().isoformat()
    run_id: Optional[int] = None
    run_url = ""
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        raw_id = body.get("id") or body.get("workflow_run_id")
        if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0:
            run_id = raw_id
        number = body.get("run_number")  # der Link nennt die laufende Nummer im Repository, nicht die ID
        if type(number) is int and number > 0:
            run_url = _normalize_forgejo_url(f"/{owner}/{repo}/actions/runs/{number}", base_url)
        else:
            run_url = _extract_run_url(body, base_url, owner, repo)

    actions_url = _normalize_forgejo_url(f"/{owner}/{repo}/actions", base_url)
    return {
        "sha": head_sha,
        "branch": clean_ref,
        "workflow": clean_wf,
        "dispatched_at": dispatched_at,
        "run_id": run_id,
        "run_url": run_url,
        "actions_url": actions_url,
        "known_run_ids": known_run_ids,
    }


def trigger_workflow_dispatch(
    task: Task, ref: str, *, head_sha: str = "", workflow: str = "ci-cd.yml"
) -> dict:
    """Löst einen Forgejo workflow_dispatch für den PR-Branch eines Tasks aus (TW-402)."""
    from apps.projects.models_applications import task_repo

    git_url, _ = task_repo(task)
    return dispatch_repo_workflow(git_url, ref, workflow=workflow, head_sha=head_sha)


WAITING_JOBS_CACHE_SECONDS = 60
MAX_OTHER_OPEN_RUNS = 5


def _run_not_started(run: dict) -> bool:
    """Vor dem ersten Job liefert Forgejo als Beginn das Jahr 1970. Fehlt der Beginn, entscheidet der Status des Laufs."""
    started = _parse_iso_dt(run.get("started") or "")
    if started is None:
        return str(run.get("status") or "").lower() == "waiting"
    return started.year <= 1970


def _waiting_jobs_of_run(api: str, headers: dict, run: dict) -> Optional[list[dict]]:
    """Jobs eines per „CI neu starten“ ausgelösten Laufs, die auf einen Runner warten. None = nicht abrufbar.

    Für solche Läufe schreibt Forgejo keinen Commit-Status, und die Jobliste nennt weder Lauf noch Beginn. Jobs anderer
    offener Läufe werden deshalb über deren Commit-Status abgezogen, und die Wartezeit zählt ab der ersten Beobachtung,
    vor dem ersten gestarteten Job ab dem Start des Laufs. Lassen sich nicht alle anderen Läufe abgleichen, sind die
    übrigen Jobs als `unclear` gekennzeichnet.
    """
    key = f"ci-dispatch-waiting:{api}:{run.get('id')}"
    hit = cache.get(key)
    if hit is None:
        try:
            hit = {"jobs": _load_waiting_jobs(api, headers, run)}
        except (ForgejoSyncError, ValueError, AttributeError, TypeError):
            hit = {"jobs": None}
        cache.set(key, hit, WAITING_JOBS_CACHE_SECONDS)
    return hit["jobs"]


def _load_waiting_jobs(api: str, headers: dict, run: dict) -> Optional[list[dict]]:
    def load(path: str, **params):
        resp = forgejo_request(requests.get, f"{api}/{path}", headers=headers, params=params, timeout=5)
        if resp.status_code != 200:
            raise ForgejoSyncError(f"HTTP {resp.status_code}")
        return resp.json()

    now = timezone.now().isoformat()
    waiting: dict[str, list[str]] = {}
    jobs = load("actions/runners/jobs")  # ohne offene Jobs liefert Forgejo null
    if jobs is not None and not isinstance(jobs, list):
        raise ForgejoSyncError("Forgejo hat keine gültige Jobliste geliefert.")
    for job in jobs or []:
        if job.get("status") != "waiting":
            continue
        seen_key = f"ci-job-waiting:{api}:{job.get('id')}:{job.get('attempt')}"
        cache.add(seen_key, now, 24 * 3600)
        waiting.setdefault(_job_short_name(job.get("name")), []).append(cache.get(seen_key) or now)
    if not waiting:
        return []
    open_runs = load("actions/runs", status=["waiting", "running"], limit=50).get("workflow_runs") or []
    others = [r for r in open_runs if r.get("id") != run.get("id") and r.get("status") in ("waiting", "running")]
    # Fehlt der eigene Lauf, ist die Liste unvollständig oder veraltet
    unclear = len(others) > MAX_OTHER_OPEN_RUNS or all(r.get("id") != run.get("id") for r in open_runs)
    for other in others[:MAX_OTHER_OPEN_RUNS]:
        try:
            statuses = [s for s in load(f"commits/{other.get('commit_sha')}/status").get("statuses") or [] if isinstance(s, dict)]
        except (ForgejoSyncError, ValueError, AttributeError, TypeError):
            statuses = []
        link = f"/actions/runs/{other.get('index_in_repo')}/"
        own = [s for s in _latest_statuses_per_job(statuses) if link in str(s.get("target_url") or "")]
        if not own:
            unclear = True
            continue
        for entry in jobs_waiting_for_runner(own):
            if waiting.get(entry["job"]):
                waiting[entry["job"]].remove(min(waiting[entry["job"]]))  # im Zweifel gilt die kürzere Wartezeit
    if not unclear and _run_not_started(run) and run.get("created_at"):
        waiting = {name: [run["created_at"]] * len(starts) for name, starts in waiting.items()}
    return [{"job": name, "since": since, "unclear": unclear} for name, starts in waiting.items() for since in starts]


def _waiting_jobs_or_run(api: str, headers: dict, run: dict) -> list[dict]:
    """Wie `_waiting_jobs_of_run`. Nennt die Jobliste keinen Job, steht ein wartender Lauf für seine Jobs.

    Ist ein Teil schon gelaufen, zählt die letzte Änderung des Laufs, sonst seine Erstellung.
    """
    jobs = _waiting_jobs_of_run(api, headers, run)
    if not jobs and str(run.get("status") or "").lower() == "waiting":
        name = str(run.get("name") or run.get("display_title") or "").strip()
        since = run.get("created_at") if _run_not_started(run) else run.get("updated_at")
        return [{"job": name or "CI-Lauf", "since": since or ""}]
    return jobs or []


def restarted_runs_waiting(git_url: str, sha: str) -> list[dict]:
    """Wartende Jobs offener, von Hand gestarteter Läufe dieses Commits. Sie fehlen im Commit-Status."""
    base_url, owner, repo = parse_forgejo_repo(git_url)
    api = f"{base_url}/api/v1/repos/{owner}/{repo}"
    headers = {"Authorization": f"token {require_forgejo_token()}"}
    waiting: list[dict] = []
    for run in _fetch_actions_runs(api, headers, sha) or []:
        if run.get("event") == "workflow_dispatch" and run.get("status") in ("waiting", "running"):
            waiting += _waiting_jobs_or_run(api, headers, run)
    return waiting


MAX_COMMIT_STATUSES = 50


def _checked_statuses(data: dict) -> list[dict]:
    """Einzelprüfungen, sofern sie vollständig sind und zum Gesamtstatus passen, sonst ForgejoSyncError.

    Forgejo bildet den Gesamtstatus aus genau diesen Prüfungen: der schlechteste zählt, ohne Prüfung ist er leer.
    """
    statuses, state, total = _status_entries(data), data.get("state"), data.get("total_count")
    if any(not isinstance(s, dict) for s in statuses) or not isinstance(state, str):
        raise ForgejoSyncError("Forgejo hat einen ungültigen CI-Status geliefert.")
    if len(statuses) >= MAX_COMMIT_STATUSES or (total is not None and total != len(statuses)):
        raise ForgejoSyncError("Forgejo hat nicht alle CI-Prüfungen geliefert.")
    buckets = {_status_bucket(s) for s in statuses}
    worst = next((b for b in ("failure", "pending", "success") if b in buckets), "")
    state = state.strip().lower()
    known = state in ("", "success", "pending", "warning", "failure", "error")
    if not known or (_status_bucket({"state": state}) if state else "") != worst:
        raise ForgejoSyncError("Gesamtstatus und CI-Prüfungen von Forgejo passen nicht zusammen.")
    return statuses


def _run_order(run: dict) -> int:
    return run["id"] if type(run.get("id")) is int else -1


def _run_number(run: dict) -> str:
    return str(run.get("index_in_repo") or run.get("run_number") or "")


def _unexplained_runs(runs: list[dict], reported: set[str]) -> list[dict]:
    """Nicht grüne Läufe, die der Commit-Status nicht erklärt.

    Aktuell ist je Workflow und Auslöser der neueste Lauf. Ein späterer grüner Lauf desselben Workflows mit anderem
    Auslöser löst ihn nur ab, wenn er im Commit-Status steht (`reported`).
    """
    unexplained = []
    seen = set()
    green: set[str] = set()
    for run in sorted(runs, key=_run_order, reverse=True):
        workflow = _run_workflow(run)
        if str(run.get("status") or "").lower() == "skipped" and not run.get("conclusion"):
            continue
        event = run.get("event")
        if workflow in green or (workflow, event) in seen:
            continue
        if _interpret_actions_run_state(run) != "success":
            unexplained.append(run)
            continue
        if workflow and event:
            seen.add((workflow, event))
        if workflow and _run_number(run) in reported:
            green.add(workflow)
    return unexplained


def _other_workflows_state(api: str, headers: dict, sha: str, runs: list[dict], restarted: dict) -> tuple[str, list[dict]]:
    """Zustand der Prüfungen, die der Neustart nicht wiederholt hat: success | pending | failure | unknown.

    Frühere Läufe desselben Workflows ersetzt der Neustart. Ohne erkennbaren Lauf zählt ein Status mit. Grün gilt nur,
    wenn auch die Laufliste keinen anderen roten oder offenen Lauf nennt.
    """
    ids = {_run_order(r) for r in runs}
    if len(ids) != len(runs) or min(ids) <= 0:
        return "unknown", []

    def is_replaced(run: dict) -> bool:
        same = _run_workflow(run) == _run_workflow(restarted)
        return run is restarted or (same and _run_order(run) < _run_order(restarted))

    replaced = {_run_number(r) for r in runs if is_replaced(r)}
    try:
        resp = forgejo_request(
            requests.get, f"{api}/commits/{sha}/status", params={"limit": MAX_COMMIT_STATUSES}, headers=headers, timeout=10,
        )
        if resp.status_code != 200:
            return "unknown", []
        statuses = _checked_statuses(_pr_json(resp, dict))
    except ForgejoSyncError:
        return "unknown", []
    others, reported = [], set()
    for entry in _latest_statuses_per_job(statuses):
        number = re.search(r"/actions/runs/(\d+)", str(entry.get("target_url") or ""))
        if not number or number.group(1) not in replaced:
            others.append(entry)
            reported.add(number.group(1) if number else "")
    for bucket in ("failure", "pending"):
        hits = [s for s in others if _status_bucket(s) == bucket]
        if hits:
            return bucket, hits
    unexplained = _unexplained_runs([r for r in runs if not is_replaced(r)], reported - {""})
    if unexplained:
        return "unknown", unexplained
    return "success", []


def get_dispatched_run_state(task: Task, sha: str, dispatch: dict) -> dict:
    """Wertet ausschließlich den per „CI neu starten“ ausgelösten Forgejo-Actions-Lauf aus (TW-402)."""
    api, base_url, owner, repo, headers = _api_parts(task)
    runs = _fetch_actions_runs(api, headers, sha, require_complete=True)
    if runs is None:
        return _ci_empty("unknown", "Forgejo-Actions-Läufe konnten nicht abgerufen werden.", sha)
    matched = _match_dispatched_run(runs, dispatch)
    if matched is None:
        out = _ci_empty("pending", "Neu gestarteter CI-Lauf wartet auf Start in Forgejo.", sha)
        out["run_id"] = dispatch.get("run_id")
        out["run_url"] = str(dispatch.get("run_url") or "")
        return out

    state = _interpret_actions_run_state(matched)
    run_id = matched.get("id") if isinstance(matched.get("id"), int) and not isinstance(matched.get("id"), bool) else dispatch.get("run_id")
    run_url = _extract_run_url(matched, base_url, owner, repo) or str(dispatch.get("run_url") or "")
    checked_at = _pick_timestamp([matched], ("completed_at", "updated_at", "started_at", "created_at"))
    run_name = str(matched.get("name") or matched.get("display_title") or "").strip()
    failed_jobs = [run_name] if state == "failure" and run_name else []
    desc = (
        f"Neu gestarteter CI-Lauf fehlgeschlagen ({run_name})" if state == "failure" and run_name
        else "Neu gestarteter CI-Lauf fehlgeschlagen" if state == "failure"
        else "Neu gestarteter CI-Lauf erfolgreich" if state == "success"
        else "Neu gestarteter CI-Lauf läuft"
    )
    waiting_jobs = _waiting_jobs_or_run(api, headers, matched) if state == "pending" else []
    if state == "success":
        # Neu gestartet wurde nur ein Workflow. Rote oder offene Prüfungen der anderen überstimmt er nicht.
        state, others = _other_workflows_state(api, headers, sha, runs, matched)
        names = [str(s.get("context") or "").strip() for s in others]
        if state == "failure":
            failed_jobs = names
            desc = f"Neu gestarteter CI-Lauf erfolgreich, andere Prüfungen fehlgeschlagen: {', '.join(names)}"
            run_url = _normalize_forgejo_url(others[0].get("target_url") or "", base_url) or run_url
        elif state == "pending":
            desc = f"Neu gestarteter CI-Lauf erfolgreich, andere Prüfungen noch offen: {', '.join(names)}"
            waiting_jobs = jobs_waiting_for_runner(others)
        elif state == "unknown":
            for other in others:
                if _interpret_actions_run_state(other) == "pending":
                    waiting_jobs.extend(_waiting_jobs_or_run(api, headers, other))
            desc = "Neu gestarteter CI-Lauf erfolgreich, der Stand der übrigen Prüfungen des Commits ist unklar."
    return {
        "state": state,
        "description": desc,
        "sha": sha,
        "sha7": sha[:7],
        "failed_job": failed_jobs[0] if failed_jobs else "",
        "failed_jobs": failed_jobs,
        "run_url": run_url,
        "checked_at": checked_at,
        "run_id": run_id,
        "waiting_jobs": waiting_jobs,
    }


def _active_ci_dispatch(task: Task, sha: str) -> Optional[dict]:
    """Liefert den aktiven Dispatch-Lauf des Tasks, sofern er genau für diesen Head-Commit ausgelöst wurde."""
    if not getattr(task, "pk", None):
        return None
    from apps.ai_assistant.models import AutomationRun

    latest = (
        AutomationRun.objects.filter(task_id=task.pk)
        .order_by("-created_at")
        .only("state", "context")
        .first()
    )
    if latest is None or latest.state not in AutomationRun.OPEN_STATES:
        return None
    dispatch = (latest.context or {}).get("ci_dispatch")
    if not isinstance(dispatch, dict) or dispatch.get("pending_dispatch"):
        return None
    if str(dispatch.get("sha") or "").strip().lower() != sha.lower():
        return None
    if not dispatch.get("dispatched_at"):
        return None
    return dispatch


def get_ci_state(
    task: Task,
    sha: str,
    *,
    exclude_pull_request: bool = False,
    include_run_fallback: bool = False,
    dispatch: Optional[dict] = None,
) -> dict:
    """Kombinierter CI-Status des PR-Kopfs: success | pending | failure | none.

    `exclude_pull_request` zählt nur Prüfungen aus Push-Läufen (TW-344): Bei einem Fast-Forward-Merge trägt
    der Merge-Commit auch die Statusmeldungen des PR-Builds, die für den Zielbranch nichts belegen.
    `include_run_fallback` sucht bei fehlender `target_url` den passenden Lauf über `/actions/runs` (TW-403).
    `dispatch` (oder ein aktiver Dispatch-Lauf am Automatiklauf) wertet gezielt den neu gestarteten
    workflow_dispatch-Lauf über `/actions/runs` aus (TW-402).
    """
    if not sha:
        return _ci_empty("none", "")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        return _ci_empty("unknown", "Forgejo hat keinen gültigen PR-Head geliefert.")
    if not exclude_pull_request:
        active_dispatch = dispatch if isinstance(dispatch, dict) else _active_ci_dispatch(task, sha)
        if (
            active_dispatch
            and not active_dispatch.get("pending_dispatch")
            and str(active_dispatch.get("sha") or "").strip().lower() == sha.lower()
            and active_dispatch.get("dispatched_at")
        ):
            try:
                return get_dispatched_run_state(task, sha, active_dispatch)
            except ForgejoSyncError as exc:
                return _ci_empty("unknown", str(exc), sha)
    api, base_url, owner, repo, headers = _api_parts(task)
    try:
        resp = forgejo_request(requests.get, f"{api}/commits/{sha}/status", headers=headers, timeout=10)
    except ForgejoSyncError as exc:
        return _ci_empty("unknown", str(exc), sha)
    if resp.status_code != 200:
        return {**_ci_empty("unknown", f"HTTP {resp.status_code}", sha), "http_status": resp.status_code}
    try:
        data = _pr_json(resp, dict)
        statuses = [s for s in _status_entries(data) if isinstance(s, dict)]
    except ForgejoSyncError as exc:
        return _ci_empty("unknown", str(exc), sha)
    if exclude_pull_request:
        statuses = [s for s in statuses if "(pull_request" not in str(s.get("context") or "")]
    if not statuses:
        return _ci_empty("none", "Keine CI-Prüfung für diesen Stand gemeldet.", sha)

    effective_statuses = _latest_statuses_per_job(statuses)
    buckets = [_status_bucket(s) for s in effective_statuses]
    failed_statuses = [s for s, b in zip(effective_statuses, buckets) if b == "failure"]
    failed_jobs: list[str] = []
    for s in failed_statuses:
        ctx = str(s.get("context") or "").strip()
        if ctx and ctx not in failed_jobs:
            failed_jobs.append(ctx)

    if failed_statuses:
        state = "failure"
    elif any(b == "pending" for b in buckets):
        state = "pending"
    elif all(b == "success" for b in buckets):
        state = "success"
    else:
        raw_state = (data.get("state") or "").lower() or "pending"
        state = "failure" if raw_state == "error" else raw_state

    if exclude_pull_request and state != "success":
        # TW-344-Semantik beibehalten: nicht-grüne Nicht-PR-Prüfungen gelten beim Release-Gate als pending/failure
        if not failed_statuses:
            state = "pending"

    primary_statuses = failed_statuses if state == "failure" and failed_statuses else effective_statuses
    run_url = ""
    for s in primary_statuses:
        candidate = _normalize_forgejo_url(s.get("target_url") or "", base_url)
        if candidate:
            run_url = candidate
            break
    checked_at = _pick_timestamp(primary_statuses, ("updated_at", "created_at"))
    if not checked_at and primary_statuses is not effective_statuses:
        checked_at = _pick_timestamp(effective_statuses, ("updated_at", "created_at"))
    if include_run_fallback and not run_url and state in ("failure", "pending", "success"):
        fallback_url, fallback_ts = _find_actions_run(
            api, base_url, owner, repo, headers, sha, failed_only=(state == "failure"),
        )
        if fallback_url:
            run_url = fallback_url
        if not checked_at and fallback_ts:
            checked_at = fallback_ts
    desc = f"Fehlgeschlagen: {', '.join(failed_jobs)}" if failed_jobs else f"{len(effective_statuses)} Prüfung(en)"
    result = {
        "state": state,
        "description": desc,
        "sha": sha,
        "sha7": sha[:7],
        "failed_job": failed_jobs[0] if failed_jobs else "",
        "failed_jobs": failed_jobs,
        "run_url": run_url,
        "checked_at": checked_at,
        "waiting_jobs": jobs_waiting_for_runner(effective_statuses),
    }
    if exclude_pull_request:
        result["jobs"] = [str(s.get("context") or "").strip() for s in effective_statuses]
        result["pending_jobs"] = [
            str(s.get("context") or "").strip() for s, b in zip(effective_statuses, buckets) if b == "pending"
        ]
        result["pending_push_jobs"] = {
            _job_short_name(s["context"]): s.get("description")
            for s in effective_statuses
            if s.get("status") == "pending" and str(s.get("context") or "").endswith(" (push)")
        }
    return result


CI_LOG_MAX_BYTES = 4 * 1024 * 1024


def _read_log_body(resp) -> str:
    """Liest höchstens CI_LOG_MAX_BYTES (bei längeren Logs zählt das Ende mit der Fehlermeldung)."""
    chunks: list[bytes] = []
    total = 0
    try:
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            chunks.append(chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8", "replace"))
            total += len(chunks[-1])
            while total > CI_LOG_MAX_BYTES and len(chunks) > 1:
                total -= len(chunks.pop(0))
    except (TypeError, RequestException):
        chunks = []
    finally:
        close = getattr(resp, "close", None)
        if callable(close):
            close()
    if not chunks:
        text = getattr(resp, "text", "")
        return text[-CI_LOG_MAX_BYTES:] if isinstance(text, str) else ""
    return b"".join(chunks)[-CI_LOG_MAX_BYTES:].decode("utf-8", "replace")


def _looks_like_log(resp) -> bool:
    content_type = str((getattr(resp, "headers", None) or {}).get("Content-Type") or "").lower()
    return resp.status_code == 200 and "text/html" not in content_type


def fetch_ci_job_log(task: Task, run_url: str, job_name: str = "") -> str:
    """Holt das Log des fehlgeschlagenen CI-Jobs aus Forgejo (nur lesend, TW-514).

    Erst die Log-Route des Jobs aus dem Statuslink (…/actions/runs/{run}/jobs/{job}/logs), sonst die Actions-API
    (Jobs des Laufs → …/actions/jobs/{id}/logs). Nur Links in das Repo des Tasks werden abgerufen.
    """
    api, base_url, owner, repo, headers = _api_parts(task)
    target = urlsplit(_normalize_forgejo_url(run_url, base_url) or "")
    same_host = target.netloc.lower() == urlsplit(base_url).netloc.lower() and target.scheme == urlsplit(base_url).scheme
    path = target.path if same_host else ""
    match = re.fullmatch(
        rf"/{re.escape(owner)}/{re.escape(repo)}/actions/runs/(\d+)(?:/jobs/(\d+))?(?:/.*)?", path or "",
        flags=re.IGNORECASE,
    )
    if not match:
        raise ForgejoSyncError("Kein Link auf einen CI-Lauf dieses Repos vorhanden.")
    run_id, job_index = match.group(1), match.group(2)
    read_headers = {"Authorization": headers["Authorization"], "Accept": "text/plain, application/json"}
    if job_index is not None:
        try:  # Web-Route; leitet sie z. B. zur Anmeldung um, folgt die Actions-API
            resp = forgejo_request(
                requests.get, f"{base_url}/{owner}/{repo}/actions/runs/{run_id}/jobs/{job_index}/logs",
                headers=read_headers, timeout=20, stream=True,
            )
        except ForgejoSyncError:
            resp = None
        if resp is not None and _looks_like_log(resp):
            return _read_log_body(resp)
    resp = forgejo_request(requests.get, f"{api}/actions/runs/{run_id}/jobs", headers=headers, timeout=10)
    if resp.status_code != 200:
        raise ForgejoSyncError(f"Jobs des CI-Laufs nicht abrufbar (HTTP {resp.status_code}).")
    try:
        data = resp.json()
    except ValueError as exc:
        raise ForgejoSyncError("Forgejo hat keine gültige Jobliste geliefert.") from exc
    jobs = data.get("jobs") if isinstance(data, dict) else data
    jobs = [j for j in (jobs or []) if isinstance(j, dict) and isinstance(j.get("id"), int)]
    wanted = _job_short_name(job_name).lower()
    failed = [
        j for j in jobs
        if str(j.get("conclusion") or j.get("status") or "").lower() in ("failure", "error", "timed_out", "cancelled")
    ]
    chosen = next((j for j in failed if wanted and str(j.get("name") or "").strip().lower() == wanted), None)
    chosen = chosen or next((j for j in jobs if wanted and str(j.get("name") or "").strip().lower() == wanted), None)
    chosen = chosen or (failed[0] if failed else None)
    if chosen is None:
        raise ForgejoSyncError("Kein fehlgeschlagener Job im CI-Lauf gefunden.")
    resp = forgejo_request(
        requests.get, f"{api}/actions/jobs/{chosen['id']}/logs",
        headers=read_headers, timeout=20, stream=True,
    )
    if not _looks_like_log(resp):
        raise ForgejoSyncError(f"Job-Log nicht abrufbar (HTTP {resp.status_code}).")
    return _read_log_body(resp)


def merge_pr(task: Task, head_sha: str) -> None:
    """Jeder Merge auf Forgejo geht hier durch. In der Wartung ruht er (HTTP 423 mit Grund)."""
    from apps.ai_assistant import maintenance

    with maintenance.work("Merge"):
        _merge_pr(task, head_sha)


def _merge_pr(task: Task, head_sha: str) -> None:
    api, headers = _api(task)
    resp = forgejo_request(
        requests.post,
        f"{api}/pulls/{task.forgejo_pr_number}/merge",
        json={
            "Do": "merge",
            "head_commit_id": head_sha,
            "merge_title_field": f"merge({task.task_key or 'task'}): {task.title[:80]}",
            "delete_branch_after_merge": True,
        },
        headers=headers,
        timeout=60,
    )
    if resp.status_code == 201 and get_pr(task)["merged"]:
        return
    if resp.status_code == 409:
        raise ForgejoMergeConflict("Forgejo meldet einen Konflikt oder einen geänderten PR-Stand.")
    if resp.status_code not in (200, 204):
        raise ForgejoSyncError(f"Merge auf Forgejo abgelehnt ({resp.status_code}): {resp.text[:300]}")
