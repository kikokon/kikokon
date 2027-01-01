"""Dateien und Ordner, die ein Mensch der KI im Konzept-Chat von Hand mitgibt: suchen und prüfen."""
from __future__ import annotations

import logging
from typing import Any, List, Optional, Tuple

import requests
from django.core.cache import cache

from apps.ai_assistant.inventory_context import InventoryError, repo_tree
from apps.ai_assistant.repo_context import _fold, _is_source, _safe_path

logger = logging.getLogger(__name__)

FILE_LIST_CACHE_SECONDS = 600
MAX_RESULTS = 30


def clean_context_paths(paths: List[str]) -> List[str]:
    """Bereinigte Auswahl ohne Doppelte; Ordner enden mit „/“. ValueError bei Pfaden aus dem Repo hinaus oder Geheimnissen."""
    result: List[str] = []
    for raw in paths:
        path = str(raw or "").strip()
        if "\\" in path or not _safe_path(path) or not _safe_path(path.rstrip("/")):
            raise ValueError(path)
        if path not in result:
            result.append(path)
    return result


def _load_paths(project: Any) -> Optional[List[str]]:
    from apps.projects.code_map import _scan_via_worker
    from apps.projects.models_applications import resolve_repo

    git_url = resolve_repo(project=project)[0]
    if git_url:
        try:
            return repo_tree(git_url)[1]
        except (InventoryError, requests.RequestException) as exc:
            logger.info("Dateiliste über Forgejo nicht abrufbar: %s", exc)
    if project.repo_path:
        scan = _scan_via_worker(project.repo_path, max_files=10000)  # weckt den Worker nicht
        if scan.get("success"):
            return [f["path"] for f in scan["files"]]
    cached = (project.code_map_cache or {}).get("files") or []
    return [f["path"] for f in cached if isinstance(f, dict) and f.get("path")] or None


def _project_paths(project: Any) -> Optional[List[str]]:
    key = f"concept-files:{project.id}"
    paths = cache.get(key)
    if paths is None:
        paths = _load_paths(project)
        if paths is not None:
            paths = [p for p in paths if _is_source(p) and _safe_path(p)]
            cache.set(key, paths, FILE_LIST_CACHE_SECONDS)
    return paths


def search_files(project: Any, query: str) -> Tuple[List[str], str]:
    """(Treffer, Hinweis): Ordner zuerst, je alle Suchwörter im Pfad; Hinweis, wenn keine Dateiliste da ist."""
    paths = _project_paths(project)
    if paths is None:
        return [], "Dateiliste nicht abrufbar: Forgejo und Worker antworten nicht. Bitte später erneut suchen."
    words = _fold(query).split()
    if not words:
        return [], ""
    folders = {
        "/".join(parts[:depth]) + "/"
        for parts in (p.split("/")[:-1] for p in paths) for depth in range(1, len(parts) + 1)
    }

    def hits(candidates) -> List[str]:
        found = [p for p in candidates if all(w in _fold(p) for w in words)]
        return sorted(found, key=lambda p: (words[-1] not in _fold(p.rstrip("/").rsplit("/", 1)[-1]), len(p), p))

    found_folders = hits(folders)[: MAX_RESULTS // 3]
    return found_folders + hits(paths)[: MAX_RESULTS - len(found_folders)], ""
