"""Dateien und Commits eines Repos über die Forgejo-API."""
import base64
import time
from typing import Any
from urllib.parse import quote

import requests
from django.conf import settings

from apps.git_server.shared import quoted_path
from apps.projects.models_applications import task_repo
from apps.tasks.models import Task
from config.outbound_http import read_limited_text

from .pulls import (
    ForgejoSyncError, ForgejoUnavailable, _pr_json, _pr_summary, _repo_request, forgejo_request, parse_forgejo_repo,
)

TREE_PAGE_SIZE = 1000
MAX_TREE_PAGES = 10
# Danach beginnt keine weitere Seite mehr. Die Code-Karte wartet im Request, und der endet nach 120 Sekunden.
TREE_BUDGET_SECONDS = 60


def _read(git_url: str, path: str, *, timeout: float, **kwargs: Any) -> requests.Response:
    """Lesender Aufruf. Öffentliche Repos lassen sich wie bisher auch ohne Token lesen."""
    base_url, owner, repo = parse_forgejo_repo(git_url)
    token = str(getattr(settings, "FORGEJO_API_TOKEN", "") or "").strip()
    return forgejo_request(
        requests.get, f"{base_url}/api/v1/repos/{owner}/{repo}{path}",
        headers={"Authorization": f"token {token}"} if token else {}, timeout=timeout, **kwargs,
    )


def read_file(git_url: str, path: str, ref: str, *, max_bytes: int, timeout: float) -> str:
    response = _read(
        git_url, f"/raw/{quoted_path(path)}", params={"ref": ref} if ref else None, timeout=timeout, stream=True,
    )
    if response.status_code != 200:
        response.close()
        raise ForgejoSyncError(f"Repository-Datei nicht lesbar (HTTP {response.status_code}).")
    try:
        return read_limited_text(response, max_bytes)
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise ForgejoUnavailable("Forgejo hat die Übertragung abgebrochen.") from exc
    except requests.RequestException as exc:
        raise ForgejoSyncError(str(exc)) from exc


def list_files(git_url: str, ref: str, *, limit: int) -> dict:
    end = time.monotonic() + TREE_BUDGET_SECONDS
    if not ref:
        response = _read(git_url, "", timeout=10)
        if response.status_code != 200:
            raise ForgejoSyncError(f"Repo nicht gefunden oder kein Zugriff (HTTP {response.status_code}).")
        ref = _pr_json(response, dict).get("default_branch") or "main"
    files, data = [], {}
    for page in range(1, MAX_TREE_PAGES + 1):
        response = _read(
            git_url, f"/git/trees/{quote(ref, safe='')}", timeout=20,
            params={"recursive": "true", "per_page": TREE_PAGE_SIZE, "page": page},
        )
        if response.status_code != 200:
            raise ForgejoSyncError(f"Dateibaum nicht lesbar (HTTP {response.status_code}).")
        data = _pr_json(response, dict)
        entries = [item for item in data.get("tree") or [] if isinstance(item, dict)]
        files += [
            {"path": item["path"], "size": int(item.get("size") or 0)}
            for item in entries if item.get("type") == "blob" and item.get("path")
        ]
        if not data.get("truncated") or not entries or len(files) >= limit or time.monotonic() > end:
            break
    return {"ref": ref, "sha": str(data.get("sha") or ""), "files": files, "truncated": bool(data.get("truncated"))}


def _file_list(items: list) -> list[dict]:
    return [
        {"path": str(item.get("filename") or "").strip(), "status": str(item.get("status") or "").strip()}
        for item in items if isinstance(item, dict) and item.get("filename")
    ]


def changed_files(git_url: str, older: str, newer: str) -> list[dict]:
    response = _repo_request(git_url, "get", f"compare/{older}...{newer}", timeout=20)
    if response.status_code != 200:
        raise ForgejoSyncError(f"Forgejo konnte die Stände nicht vergleichen (HTTP {response.status_code}).")
    files = _pr_json(response, dict).get("files")
    if not isinstance(files, list):
        raise ForgejoSyncError("Forgejo hat beim Vergleich keine Dateiliste geliefert.")
    return _file_list(files)


def get_pull_files(task: Task, number: int) -> list[dict]:
    response = _repo_request(task_repo(task)[0], "get", f"pulls/{number}/files", timeout=5)
    if response.status_code != 200:
        raise ForgejoSyncError(f"Forgejo HTTP {response.status_code}")
    return _file_list(_pr_json(response, list))


def recent_closed_pulls(git_url: str) -> list[dict]:
    response = _repo_request(
        git_url, "get", "pulls", params={"state": "closed", "sort": "recentupdate", "limit": 50}, timeout=15,
    )
    if response.status_code != 200:
        raise ForgejoSyncError(f"Forgejo HTTP {response.status_code}")
    return [_pr_summary(item) for item in _pr_json(response, list) if isinstance(item, dict)]


def get_repo_check_state(git_url: str, sha: str) -> str:
    response = _repo_request(git_url, "get", f"commits/{sha}/status")
    if response.status_code != 200:
        return "none"
    data = _pr_json(response, dict)
    state = str(data.get("state") or "").lower()
    if not data.get("statuses"):
        return "none"
    return {"success": "success", "failure": "failure", "error": "failure"}.get(state, "pending")


def commit_files(git_url: str, base: str, branch: str, message: str, files: dict[str, str]) -> None:
    entries = []
    for path, content in files.items():
        response = _repo_request(git_url, "get", f"contents/{quoted_path(path)}", params={"ref": base}, timeout=20)
        if response.status_code not in (200, 404):
            raise ForgejoSyncError(f"Forgejo-API Fehler ({response.status_code}) beim Lesen von {path}.")
        sha = str(_pr_json(response, dict).get("sha") or "") if response.status_code == 200 else ""
        entry = {
            "operation": "update" if sha else "create", "path": path,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        }
        entries.append({**entry, "sha": sha} if sha else entry)
    response = _repo_request(
        git_url, "post", "contents", timeout=20,
        json={"branch": base, "new_branch": branch, "message": message, "files": entries},
    )
    if response.status_code not in (200, 201):
        raise ForgejoSyncError(f"Forgejo HTTP {response.status_code}")
