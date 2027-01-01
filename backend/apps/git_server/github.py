"""GitHub als Git-Server (siehe `GitServer` in `base.py`). Ziel ist nur GITHUB_API_BASE_URL.

Die Anmeldung steckt allein in `_headers`, damit neben dem persönlichen Token später eine GitHub-App möglich ist.
"""
import logging
import re
import time
from collections.abc import Callable
from typing import Any, Optional
from urllib.parse import quote, urlsplit

import requests
from django.conf import settings

from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import resolve_repo, task_repo
from apps.tasks.models import Task
from config.outbound_http import CredentialedRequestError, credentialed_request, read_limited_text

from . import shared
from .base import GitServer, Timeout
from .config import GITHUB_LIMITED
from .errors import WRONG_ADDRESS, GitServerConflict, GitServerError, GitServerUnavailable, GitServerUnsupported, InvalidIssueTaskKind

# Spätere Versionen lassen Felder weg, die für fremde Merges nötig sind.
API_VERSION = "2022-11-28"
DENIED = "Token abgelaufen oder ohne Recht."
PAGE_SIZE = 100
MAX_PAGES = 100
# Nach einem Push zeigt GitHub den neuen Stand am Pull-Request erst nach einigen Sekunden.
PUSH_POLLS = 5
NO_ISSUES = {410: GitServerError("Issues sind in diesem Repo abgeschaltet.")}
NO_ISSUE = {410: GitServerError("Das Issue wurde gelöscht, oder Issues sind in diesem Repo abgeschaltet.")}
CHANGED = GitServerConflict("Der Stand des Pull-Requests hat sich geändert. Bitte neu laden und erneut freigeben.")
REFUSED_MERGE = {
    405: GitServerConflict("GitHub lehnt den Merge ab: Es gibt einen Konflikt, oder eine Schutzregel des Branches ist nicht erfüllt."),
    409: CHANGED,
    422: CHANGED,
}

COMPARE_PAGES = 10

logger = logging.getLogger(__name__)


class _Missing(GitServerError):
    """HTTP 404, wenn das ein erwartetes Ergebnis ist."""


MISSING = {404: _Missing("Nicht gefunden.")}


def _headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    token = settings.GITHUB_API_TOKEN.strip()
    if not re.fullmatch(r"[!-~]+", token):
        raise GitServerError("GITHUB_API_TOKEN enthält ungültige Zeichen.")
    return {
        "Authorization": f"Bearer {token}",
        "Accept": accept,
        "X-GitHub-Api-Version": API_VERSION,
    }


def _denied(response: requests.Response) -> str:
    headers = response.headers
    if response.status_code == 429 or headers.get("X-RateLimit-Remaining") == "0" or headers.get("Retry-After"):
        return "Das Abfragelimit von GitHub ist erreicht. Bitte später erneut versuchen."
    needed = headers.get("X-Accepted-GitHub-Permissions") or ""
    return f"{DENIED} Nötig: {needed}" if re.fullmatch(r"[a-z_]+=[a-z]+([,;] ?[a-z_]+=[a-z]+){0,9}", needed) else DENIED


def _request(
    method: str, path: str, *, timeout: Timeout = 10, missing: str = "", errors: Optional[dict[int, GitServerError]] = None,
    accept: str = "application/vnd.github+json", **options,
) -> requests.Response:
    """Ein Aufruf der GitHub-API. Meldungen nennen weder Token noch Antworttext.

    `missing` sagt, was bei HTTP 404 fehlt, `errors` nennt eigene Meldungen je HTTP-Code.
    """
    base = settings.GITHUB_API_BASE_URL.strip().rstrip("/")
    try:
        response = credentialed_request(
            getattr(requests, method), f"{base}{path}", base_url=base, headers=_headers(accept), timeout=timeout, **options,
        )
    except CredentialedRequestError as exc:
        raise GitServerError(
            "GitHub leitet die Anfrage um. Wurde das Repo umbenannt oder verschoben, bitte die neue Adresse eintragen."
        ) from exc
    except requests.RequestException as exc:
        raise GitServerUnavailable("GitHub ist nicht erreichbar.") from exc
    if response.status_code >= 400:
        response.close()
    if response.status_code == 401:
        raise GitServerError(DENIED)
    if response.status_code in (403, 429):
        raise GitServerError(_denied(response))
    if response.status_code in (errors or {}):
        raise type(errors[response.status_code])(str(errors[response.status_code]))
    if response.status_code == 404:
        raise GitServerError(f"{missing or 'Repo'} nicht gefunden oder Token ohne Zugriff.")
    if response.status_code >= 400:
        raise GitServerError(f"GitHub meldet HTTP {response.status_code}.")
    return response


def _json(response: requests.Response, expected: type):
    try:
        data = response.json()
    except ValueError as exc:
        raise GitServerError("Ungültige Antwort von GitHub.") from exc
    if not isinstance(data, expected):
        raise GitServerError("Ungültige Antwort von GitHub.")
    return data


def _web_base() -> str:
    """Webadresse zur API: https://api.<host> gehört zu https://<host>, bei Enterprise liegt die API unter /api/v3."""
    parts = urlsplit(settings.GITHUB_API_BASE_URL.strip())
    host = parts.netloc.lower()
    return f"https://{host if parts.path.strip('/') else host.removeprefix('api.')}"


def _pages(path: str, **params) -> tuple[list[dict], bool]:
    """Alle Einträge einer Liste, Seite für Seite, und ob das alle waren."""
    found: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        items = _json(_request("get", path, params={**params, "per_page": PAGE_SIZE, "page": page}, errors=NO_ISSUES), list)
        found += (item for item in items if isinstance(item, dict))
        if len(items) < PAGE_SIZE:
            return found, True
    return found, False


def _part(data: dict, name: str) -> dict:
    value = data.get(name)
    return value if isinstance(value, dict) else {}


def _is_fork(data: dict) -> bool:
    """Der Branch liegt in einem anderen Repo, oder das Repo des Branches gibt es nicht mehr."""
    head, base = (str(_part(_part(data, side), "repo").get("full_name") or "").lower() for side in ("head", "base"))
    return not head or head != base


def _summary(data: dict) -> dict:
    # Listen enthalten kein `merged`. Bei offenen PRs ist `merge_commit_sha` nur ein Probe-Merge.
    head, merged = _part(data, "head"), bool(data.get("merged_at"))
    return {
        "number": data.get("number"),
        "url": data.get("html_url") or "",
        "state": data.get("state") or "",
        "merged": merged,
        "merged_at": data.get("merged_at") or "",
        "merge_commit_sha": (data.get("merge_commit_sha") or "") if merged else "",
        "mergeable": data.get("mergeable"),
        "head_ref": head.get("ref") or "",
        "head_sha": head.get("sha") or "",
        "base_ref": _part(data, "base").get("ref") or "",
        "title": data.get("title") or "",
        "updated_at": data.get("updated_at") or "",
    }


class GitHubServer:
    def __getattr__(self, name: str):
        if name.startswith("_") or not hasattr(GitServer, name):
            raise AttributeError(name)

        def unsupported(*args, **kwargs):
            raise GitServerUnsupported(GITHUB_LIMITED)

        return unsupported

    def parse_repo(self, git_url: str) -> tuple[str, str, str]:
        base = _web_base()
        match = re.fullmatch(r"(https://[^/]+)/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?", (git_url or "").strip())
        if not match or match[1].lower() != base or {match[2], match[3]} & {".", ".."}:
            raise GitServerError(WRONG_ADDRESS)
        return base, match[2], match[3]

    def clone_name(self, git_url: str) -> str:
        return shared.clone_name(git_url, self.parse_repo)

    def check_repo(self, git_url: str) -> None:
        _, owner, name = self.parse_repo(git_url)
        data = _json(_request("get", f"/repos/{owner}/{name}"), dict)
        permissions = data.get("permissions")
        # GitHub nennt hier die Rolle des Kontos. Was das Token selbst darf, zeigt erst der erste Schreibzugriff.
        if not isinstance(permissions, dict) or permissions.get("push") is not True:
            raise GitServerError(f"{DENIED} Für dieses Repo fehlt das Schreibrecht.")
        if data.get("archived"):
            raise GitServerError("Das Repo ist archiviert und lässt sich nicht ändern.")

    def create_repo(self, owner: str, name: str) -> str:
        raise GitServerUnsupported("Repos anlegen wird mit GitHub nicht unterstützt. Bitte das Repo von Hand anlegen.")

    def repo_id(self, task: Task) -> str:
        _, owner, name = self.parse_repo(task_repo(task)[0])
        return f"{settings.GITHUB_API_BASE_URL.strip().rstrip('/')}/repos/{owner}/{name}".lower()

    def can_restart_checks(self, git_url: str) -> bool:
        return False

    def _path(self, git_url: str) -> str:
        _, owner, name = self.parse_repo(git_url)
        return f"/repos/{owner}/{name}"

    def _repo(self, task: Task) -> str:
        return self._path(task_repo(task)[0])

    def _belongs(self, task: Task, url: str) -> bool:
        """Ob eine gespeicherte Nummer zu diesem Repo gehört. Nach einem Wechsel des Git-Servers wäre sie sonst eine fremde."""
        base, owner, name = self.parse_repo(task_repo(task)[0])
        return (url or "").lower().startswith(f"{base}/{owner}/{name}/".lower())

    # Branches

    def get_branch_head(self, task: Task, branch: str) -> str:
        return self.get_repo_head(task_repo(task)[0], branch)

    def get_repo_head(self, git_url: str, branch: str = "main") -> str:
        return self._head(git_url, branch)

    def find_branch(self, git_url: str, branch: str) -> Optional[str]:
        try:
            return self._head(git_url, branch, errors=MISSING)
        except _Missing:
            return None

    def _head(self, git_url: str, branch: str, **options) -> str:
        data = _json(_request("get", f"{self._path(git_url)}/branches/{quote(branch)}", missing="Branch", **options), dict)
        sha = _part(data, "commit").get("sha")
        if data.get("name") != branch or not isinstance(sha, str) or not shared.COMMIT_SHA.fullmatch(sha):
            raise GitServerError("GitHub hat keinen gültigen Stand für den Branch geliefert.")
        return sha

    def create_branch(self, git_url: str, branch: str, sha: str) -> None:
        refused = GitServerError("Der Branch wurde nicht angelegt. Gibt es ihn schon, oder fehlt der Commit im Repo?")
        _request(
            "post", f"{self._path(git_url)}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": sha}, timeout=15,
            errors={422: refused},
        )

    def compare(self, git_url: str, older: str, newer: str) -> dict:
        path, total, messages = f"{self._path(git_url)}/compare/{older}...{newer}", 0, []
        for page in range(1, COMPARE_PAGES + 1):
            data = _json(_request("get", path, params={"per_page": PAGE_SIZE, "page": page}, missing="Commit"), dict)
            total, commits = data.get("total_commits"), data.get("commits")
            if type(total) is not int or total < 0 or not isinstance(commits, list):
                raise GitServerError("GitHub hat keinen gültigen Commit-Vergleich geliefert.")
            messages += shared.commit_messages(commits)
            if len(messages) >= total or len(commits) < PAGE_SIZE:
                break
        return {"total": total, "messages": messages, "complete": len(messages) == total}

    def commit_includes(self, task: Task, image_commit: str, merge_commit: str) -> bool:
        if not (shared.COMMIT_SHA.fullmatch(image_commit) and shared.COMMIT_SHA.fullmatch(merge_commit)):
            raise GitServerError("Ungültiger Commit für den Vergleich.")
        if image_commit == merge_commit:
            return True
        # Zählt die Commits, die dem Image-Commit zum Merge-Commit fehlen.
        response = _request(
            "get", f"{self._repo(task)}/compare/{image_commit}...{merge_commit}", params={"per_page": 1}, missing="Commit",
        )
        total = _json(response, dict).get("total_commits")
        if type(total) is not int or total < 0:
            raise GitServerError("GitHub hat keinen gültigen Commit-Vergleich geliefert.")
        return total == 0

    def is_ancestor(self, task: Task, commit: str, head: str, *, next_timeout: Callable[[], Timeout]) -> bool:
        if not (shared.COMMIT_SHA.fullmatch(commit) and shared.COMMIT_SHA.fullmatch(head)):
            raise GitServerError("Ungültiger Commit für den Vergleich.")
        # Ohne gemeinsame Historie meldet GitHub 404. „behind“ heißt: `commit` fehlt nichts, was nicht schon in `head` steckt.
        response = _request(
            "get", f"{self._repo(task)}/compare/{head}...{commit}", params={"per_page": 1}, missing="Commit", timeout=next_timeout(),
        )
        status = _json(response, dict).get("status")
        if status not in ("behind", "identical", "ahead", "diverged"):
            raise GitServerError("GitHub hat keinen gültigen Commit-Vergleich geliefert.")
        return status in ("behind", "identical")

    # Dateien

    def read_file(self, git_url: str, path: str, ref: str = "", *, max_bytes: int, timeout: float = 15) -> str:
        response = _request(
            "get", f"{self._path(git_url)}/contents/{shared.quoted_path(path)}", params={"ref": ref} if ref else None,
            accept="application/vnd.github.raw+json", timeout=timeout, stream=True, missing="Datei",
        )
        # Zu einem Ordner oder Submodul liefert GitHub statt des Inhalts eine Beschreibung.
        if (response.headers.get("Content-Type") or "").lower().startswith("application/json"):
            response.close()
            raise GitServerError("Der Pfad ist keine Datei.")
        try:
            return read_limited_text(response, max_bytes)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise GitServerUnavailable("GitHub hat die Übertragung abgebrochen.") from exc
        except requests.RequestException as exc:
            raise GitServerError(str(exc)) from exc

    def _commit(self, git_url: str, ref: str) -> dict:
        return _json(_request("get", f"{self._path(git_url)}/git/commits/{ref}", missing="Commit"), dict)

    def _tree(self, git_url: str, ref: str) -> dict:
        """Alle Dateien zu einem Stand. Die Liste kommt am Stück, bei mehr als 100.000 Einträgen gekürzt."""
        path = self._path(git_url)
        if not ref:
            ref = str(_json(_request("get", path), dict).get("default_branch") or "")
        sha = ref if shared.COMMIT_SHA.fullmatch(ref) else _request(
            "get", f"{path}/commits/{shared.quoted_path(ref)}", missing="Branch oder Commit", accept="application/vnd.github.sha",
        ).text.strip()
        if not shared.COMMIT_SHA.fullmatch(sha):
            raise GitServerError("GitHub hat keinen gültigen Commit geliefert.")
        data = _json(_request("get", f"{path}/git/trees/{sha}", params={"recursive": "1"}, timeout=20, missing="Commit"), dict)
        entries = data.get("tree")
        if not isinstance(entries, list):
            raise GitServerError("Ungültige Antwort von GitHub.")
        blobs = [item for item in entries if isinstance(item, dict) and item.get("type") == "blob" and item.get("path")]
        return {"ref": ref, "sha": sha, "blobs": blobs, "truncated": data.get("truncated") is not False}

    def list_files(self, git_url: str, ref: str = "", *, limit: int = 5000) -> dict:
        tree = self._tree(git_url, ref)
        blobs = tree.pop("blobs")
        return {
            **tree, "files": [{"path": item["path"], "size": int(item.get("size") or 0)} for item in blobs[:limit]],
            "truncated": tree["truncated"] or len(blobs) > limit,
        }

    def changed_files(self, git_url: str, older: str, newer: str) -> list[dict]:
        # Der Vergleich von GitHub nennt höchstens 300 Dateien, deshalb werden die Dateilisten verglichen.
        trees = [self._tree(git_url, ref) for ref in (older, newer)]
        if any(tree["truncated"] for tree in trees):
            raise GitServerError("Das Repo hat zu viele Dateien für einen vollständigen Vergleich.")
        before, after = ({item["path"]: item.get("sha") for item in tree["blobs"]} for tree in trees)
        return [
            {"path": path, "status": "added" if path not in before else "removed" if path not in after else "modified"}
            for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)
        ]

    def commit_files(self, git_url: str, base: str, branch: str, message: str, files: dict[str, str]) -> None:
        path, head = self._path(git_url), self._head(git_url, base)
        for name in files:
            shared.quoted_path(name)
        # Skripte bleiben ausführbar.
        modes = {item["path"]: item.get("mode") for item in self._tree(git_url, head)["blobs"]}
        tree = _json(_request("post", f"{path}/git/trees", timeout=20, json={
            "base_tree": _part(self._commit(git_url, head), "tree").get("sha"),
            "tree": [
                {"path": name, "mode": "100755" if modes.get(name) == "100755" else "100644", "type": "blob", "content": text}
                for name, text in files.items()
            ],
        }), dict)
        commit = _json(_request("post", f"{path}/git/commits", timeout=20, json={
            "message": message, "tree": tree.get("sha"), "parents": [head],
        }), dict)
        self.create_branch(git_url, branch, str(commit.get("sha") or ""))

    # Pull-Requests

    def get_pull_files(self, task: Task, number: int) -> list[dict]:
        response = _request("get", f"{self._repo(task)}/pulls/{number}/files", params={"per_page": PAGE_SIZE}, missing="Pull-Request")
        return [
            {"path": str(item.get("filename") or ""), "status": str(item.get("status") or "")}
            for item in _json(response, list) if isinstance(item, dict)
        ]

    def recent_closed_pulls(self, git_url: str) -> list[dict]:
        params = {"state": "closed", "sort": "updated", "direction": "desc", "per_page": 50}
        items = _json(_request("get", f"{self._path(git_url)}/pulls", params=params, timeout=15), list)
        return [_summary(item) for item in items if isinstance(item, dict)]

    def find_repo_pull(self, git_url: str, head: str, base: str) -> Optional[dict]:
        return self._find_open(self._path(git_url), head, base)

    def create_repo_pull(self, git_url: str, head: str, base: str, title: str, body: str) -> dict:
        return self._create_pull(self._path(git_url), {"head": head, "base": base, "title": title, "body": body})

    def get_repo_pull(self, git_url: str, number: int) -> Optional[dict]:
        try:
            data = _json(_request("get", f"{self._path(git_url)}/pulls/{number}", errors=MISSING), dict)
        except _Missing:
            return None
        return None if _is_fork(data) else {**_summary(data), "body": str(data.get("body") or "")}

    def _create_pull(self, path: str, payload: dict) -> dict:
        refused = GitServerError("Der Pull-Request wurde nicht angelegt. Gibt es den Zielbranch, und enthält der Branch Änderungen?")
        return _summary(_json(_request("post", f"{path}/pulls", json=payload, timeout=15, errors={422: refused}), dict))

    def _find_open(self, path: str, branch: str, base: str) -> Optional[dict]:
        params = {"state": "open", "head": f"{path.split('/')[2]}:{branch}", "base": base, "per_page": PAGE_SIZE}
        for data in _json(_request("get", f"{path}/pulls", params=params), list):
            if isinstance(data, dict) and not _is_fork(data):
                pull = _summary(data)
                if (pull["head_ref"], pull["base_ref"]) == (branch, base):
                    return pull
        return None

    def publish_pull(self, task: Task, branch: str, base: str, published_sha: str) -> dict:
        shared.check_published_sha(published_sha, GitServerError)
        pull = self._find_open(self._repo(task), branch, base)
        if pull is None:
            pull = self._create_pull(self._repo(task), shared.pull_payload(task, branch, base, "GitHub"))
            pull["created"] = True
        else:
            for _ in range(PUSH_POLLS):
                if pull["head_sha"] == published_sha:
                    break
                time.sleep(shared.MERGEABLE_POLL_SECONDS)
                pull = self.get_pull(task, number=pull["number"])
        return shared.link_pull(
            task, self.repo_id(task), pull, branch, base, published_sha,
            lambda: self.get_check_state(task, published_sha)["state"], GitServerError,
        )

    def get_pull(self, task: Task, *, number: Optional[int] = None, timeout: Timeout = 10) -> dict:
        if not number:
            number = task.forgejo_pr_number
            if not number:
                raise GitServerError("Für diesen Task gibt es noch keinen Pull-Request.")
            if not self._belongs(task, task.forgejo_pr_url):
                raise GitServerError("Der verknüpfte Pull-Request gehört zu einem anderen Repo. Bitte erneut „Freigeben“.")
        data = _json(_request("get", f"{self._repo(task)}/pulls/{number}", missing="Pull-Request", timeout=timeout), dict)
        pull = _summary(data)
        if pull["number"] != number:
            raise GitServerError("GitHub hat einen anderen Pull-Request zurückgegeben.")
        if _is_fork(data):
            raise GitServerError("Der Branch des Pull-Requests liegt in einem anderen Repo. Das unterstützt KIKokon nicht.")
        return pull

    def get_settled_pull(self, task: Task, max_wait: Optional[int] = None) -> dict:
        pull = self.get_pull(task)
        deadline = time.monotonic() + (shared.mergeable_wait_seconds() if max_wait is None else max(0, int(max_wait)))
        # Solange GitHub noch rechnet, ist der Wert leer. Ein `False` gilt sofort.
        while (
            pull["state"] == "open" and pull["mergeable"] is None
            and time.monotonic() + shared.MERGEABLE_POLL_SECONDS <= deadline
        ):
            time.sleep(shared.MERGEABLE_POLL_SECONDS)
            pull = self.get_pull(task)
        return pull

    def find_pull(self, task: Task, target_branch: str) -> Optional[dict]:
        if not (task.task_key or "").strip() or not target_branch:
            return None
        params = {"state": "all", "sort": "updated", "direction": "desc", "per_page": PAGE_SIZE}
        found = _json(_request("get", f"{self._repo(task)}/pulls", params=params), list)
        return shared.pick_manual_pull(
            task, target_branch, (_summary(data) for data in found if isinstance(data, dict) and not _is_fork(data)),
        )

    def merge_pull(self, task: Task, head_sha: str) -> None:
        """Jeder Merge auf GitHub geht hier durch. In der Wartung ruht er (HTTP 423 mit Grund)."""
        from apps.ai_assistant import maintenance

        with maintenance.work("Merge"):
            self._merge_pull(task, head_sha)

    def _merge_pull(self, task: Task, head_sha: str) -> None:
        pull, path = self.get_pull(task), self._repo(task)
        # GitHub vergleicht beim Merge nur den Stand. Das Ziel kann seit der Freigabe geändert worden sein.
        if not pull["base_ref"] or pull["base_ref"] != (task.forgejo_pr_approval or {}).get("base"):
            raise GitServerConflict("Der Zielbranch des Pull-Requests ist nicht der freigegebene. Bitte neu laden und erneut freigeben.")
        response = _request(
            "put", f"{path}/pulls/{pull['number']}/merge", timeout=60, errors=REFUSED_MERGE,
            json={
                "sha": head_sha,
                "merge_method": "merge",
                "commit_title": f"merge({task.task_key or 'task'}): {task.title[:80]} (#{pull['number']})",
            },
        )
        if _json(response, dict).get("merged") is not True:
            raise GitServerError("GitHub hat den Merge nicht bestätigt. Bitte den Pull-Request prüfen.")
        try:
            _request("delete", f"{path}/git/refs/heads/{quote(pull['head_ref'])}")
        except GitServerError as exc:  # Der Merge gilt trotzdem. Oft löscht GitHub den Branch schon selbst.
            logger.warning("Branch von Pull-Request #%s nicht gelöscht: %s", pull["number"], exc)

    # Issues, Projekt und Release

    def sync_task(self, task: Task) -> Task:
        if task.forgejo_issue_number:
            return task
        data = _json(_request("post", f"{self._repo(task)}/issues", json=shared.issue_payload(task), errors=NO_ISSUES), dict)
        if type(data.get("number")) is not int:
            raise GitServerError("Ungültige Antwort von GitHub.")
        task.forgejo_issue_number = data["number"]
        task.forgejo_issue_url = data.get("html_url") or ""
        task.save(update_fields=["forgejo_issue_number", "forgejo_issue_url", "updated_at"])
        return task

    def close_task_issue(self, task: Task, timeout: int = 10) -> None:
        if task.forgejo_issue_number and self._belongs(task, task.forgejo_issue_url):
            _request(
                "patch", f"{self._repo(task)}/issues/{task.forgejo_issue_number}", json={"state": "closed"}, timeout=timeout,
                missing="Issue", errors=NO_ISSUE,
            )

    def _close_finished(self, project: Project, path: str, open_numbers: set) -> tuple[int, list[str]]:
        closed, failed = 0, []
        for task in project.tasks.select_related("project", "application").filter(
            forgejo_issue_number__in=open_numbers, status__in=shared.ISSUE_CLOSING_STATUSES,
        ):
            try:
                if self._repo(task).lower() != path.lower() or not self._belongs(task, task.forgejo_issue_url):
                    continue
                self.close_task_issue(task)
                closed += 1
            except GitServerError:
                failed.append(f"#{task.forgejo_issue_number}")
        return closed, [f"Diese Issues ließen sich nicht schließen: {', '.join(failed[:20])}."] if failed else []

    def _relink(self, project: Project, path: str, issues: list[dict]) -> list[str]:
        """Nach einer Umbenennung des Repos bleiben die Nummern gültig. Als Beleg gilt die Task-ID im Issue."""
        found, foreign = {item.get("number"): item for item in issues}, []
        for task in project.tasks.select_related("project", "application").filter(forgejo_issue_number__isnull=False).exclude(forgejo_issue_url=""):
            try:
                if self._repo(task).lower() != path.lower() or self._belongs(task, task.forgejo_issue_url):
                    continue
            except GitServerError:
                continue
            item = found.get(task.forgejo_issue_number) or {}
            if str(task.id) not in (item.get("body") or ""):
                foreign.append(f"#{task.forgejo_issue_number}")
                continue
            old, new = (url.rpartition("/issues/")[0] for url in (task.forgejo_issue_url, item.get("html_url") or ""))
            task.forgejo_issue_url = item.get("html_url") or ""
            if old and new and (task.forgejo_pr_url or "").startswith(f"{old}/pull/"):
                task.forgejo_pr_url = new + task.forgejo_pr_url.removeprefix(old)
            task.save(update_fields=["forgejo_issue_url", "forgejo_pr_url", "updated_at"])
        return [f"Diese Issue-Nummern ließen sich dem Repo nicht sicher zuordnen und bleiben unberührt: {', '.join(foreign[:20])}."] if foreign else []

    def sync_project(self, project: Project) -> dict[str, Any]:
        """Wie bei Forgejo, aber ohne Wiki (dafür hat GitHub keine API) und ohne Release-Seiten. Die entstehen beim Deployment nach Prod."""
        path = self._path(resolve_repo(project=project)[0])
        created = 0
        for task in project.tasks.filter(forgejo_issue_number__isnull=True):
            self.sync_task(task)
            created += 1
        found, complete = _pages(f"{path}/issues", state="all")
        issues = [item for item in found if not item.get("pull_request")]
        relinked = self._relink(project, path, issues)
        closed, warnings = self._close_finished(project, path, {i.get("number") for i in issues if i.get("state") == "open"})
        warnings = relinked + warnings
        imported, import_warnings = shared.import_issues(project, issues, "GitHub", InvalidIssueTaskKind)
        warnings += import_warnings
        if not complete:
            warnings.insert(0, f"Nur die neuesten {MAX_PAGES * PAGE_SIZE} Issues und Pull-Requests gelesen, ältere sind nicht berücksichtigt.")
        milestones = 0
        for release in project.releases.all():
            try:
                self.sync_milestone(release, close_if_prod=release.status == "DEPLOYED_PROD")
                milestones += 1
            except GitServerError as exc:
                warnings.append(str(exc))
        return {
            "success": True,
            "message": (
                f"Abgleich abgeschlossen: {created} Issues erstellt, {imported} Issues importiert, {closed} Issues geschlossen, "
                f"{milestones} Milestones synchronisiert. Wiki und Release-Seiten gleicht KIKokon mit GitHub nicht ab."
            ),
            "issues_created": created,
            "issues_imported": imported,
            "issues_closed": closed,
            "wiki_pages_synced": 0,
            "milestones_synced": milestones,
            "warnings": warnings,
        }

    def sync_release(self, release: ProjectRelease) -> Optional[int]:
        """Legt die Release-Seite zum Tag an oder aktualisiert sie. Ein neuer Tag entsteht nur auf dem Prod-Commit."""
        repo = self._path(resolve_repo(project=release.project, application=release.application)[0])
        path = f"{repo}/releases"
        payload = shared.release_payload(release)
        if payload is None:
            return None
        tag = shared.quoted_path(payload["tag_name"])
        try:
            found = _json(_request("get", f"{path}/tags/{tag}", errors=MISSING), dict).get("id")
            if type(found) is not int:
                raise GitServerError("Ungültige Antwort von GitHub.")
            data = _json(_request("patch", f"{path}/{found}", json=payload, missing="Release"), dict)
        except _Missing:
            commit = (release.prod_commit_sha or "").strip().lower()
            if shared.COMMIT_SHA.fullmatch(commit):
                payload["target_commitish"] = commit
            else:
                # Ohne Angabe setzt GitHub einen fehlenden Tag auf den neuesten Stand des Standardbranchs.
                try:
                    _request("get", f"{repo}/git/ref/tags/{tag}", errors=MISSING)
                except _Missing:
                    return None
            refused = GitServerError("GitHub hat die Release-Seite abgelehnt. Ist der Tag gültig?")
            data = _json(_request("post", path, json=payload, errors={422: refused}), dict)
        if type(data.get("id")) is not int:
            raise GitServerError("Ungültige Antwort von GitHub.")
        return data["id"]

    def sync_milestone(self, release: ProjectRelease, close_if_prod: bool = False) -> Optional[int]:
        path = self._path(resolve_repo(project=release.project, application=release.application)[0])
        title, number = release.version.strip(), release.forgejo_milestone_id
        current = ""
        if number:
            try:
                current = _json(_request("get", f"{path}/milestones/{number}", missing="Milestone"), dict).get("title") or ""
            except GitServerError:
                pass  # Die Suche unten entscheidet.
        if current.strip() != title:
            # Die Nummer kann von einem anderen Git-Server stammen, oder der Milestone trägt noch den Entwurfsnamen.
            found = {m.get("number"): (m.get("title") or "").strip() for m in _pages(f"{path}/milestones", state="all")[0]}
            match = next((key for key, name in found.items() if name == title), None)
            if not match and number and release.draft_version and found.get(number) == release.draft_version:
                _request("patch", f"{path}/milestones/{number}", json={"title": title}, missing="Milestone")
                match = number
            number = match
        if not number:
            payload = {"title": release.version, "description": release.title}
            if release.target_date:
                payload["due_on"] = f"{release.target_date.isoformat()}T23:59:59Z"
            number = _json(_request("post", f"{path}/milestones", json=payload), dict).get("number")
        if type(number) is not int:
            raise GitServerError("Ungültige Antwort von GitHub.")
        if release.forgejo_milestone_id != number:
            # GitHub spricht Milestones über ihre Nummer an, nicht über die ID.
            release.forgejo_milestone_id = number
            release.save(update_fields=["forgejo_milestone_id", "updated_at"])
        failed = []
        for task in release.tasks.select_related("project", "application").filter(forgejo_issue_number__isnull=False):
            if not (task.forgejo_issue_url or "").lower().startswith(f"{_web_base()}{path.removeprefix('/repos')}/".lower()):
                continue
            try:
                _request("patch", f"{path}/issues/{task.forgejo_issue_number}", json={"milestone": number}, missing="Issue", errors=NO_ISSUE)
            except GitServerError:
                failed.append(f"#{task.forgejo_issue_number}")
        if close_if_prod and release.status == "DEPLOYED_PROD":
            _request("patch", f"{path}/milestones/{number}", json={"state": "closed"}, missing="Milestone")
        if failed:
            raise GitServerError(f"Milestone {title}: Diese Issues ließen sich nicht zuordnen: {', '.join(failed[:20])}.")
        return number
