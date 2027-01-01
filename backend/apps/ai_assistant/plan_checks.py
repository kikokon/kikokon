"""
Prüfungen am Plan-Entwurf eines Konzepts, bevor Tasks angelegt werden.

- Jeder Task hat eine Ziel-Anwendung (Repo). Ohne Angabe ist es die Hauptanwendung des Projekts.
- Dateipfade, die ein Task nennt, werden gegen das Repo seiner Ziel-Anwendung geprüft. Liegt der
  Pfad in einem anderen Repo des Projekts oder in keinem, erscheint eine Warnung in der Vorschau.
  So fällt vor dem Anlegen auf, wenn ein Task gegen das falsche Repo geplant ist.

Die Dateilisten kommen aus dem Grundriss des Projekts (code_map_cache) oder über die Forgejo-API.
Das kann dauern und läuft deshalb nur im Hintergrund (nach dem Ableiten oder auf Knopfdruck).
"""
import logging
import re
from typing import Any, Dict, List, Optional

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_WARNINGS = 200
MAX_PATHS_PER_TASK = 40
FILE_LIST_CACHE_SECONDS = 600
KIND_UNKNOWN_APP = "UNKNOWN_APPLICATION"
KIND_OTHER_APP = "OTHER_APPLICATION"
KIND_NOT_FOUND = "NOT_FOUND"

_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I)
# mindestens ein Ordner und eine Dateiendung: backend/apps/x/models.py, docs/PLAN.md
_PATH_RE = re.compile(r"(?<![\w/.@-])((?:[\w.@-]+/)+[\w.@-]+\.[A-Za-z][A-Za-z0-9]{0,7})(?![\w/-])")


def mentioned_paths(text: str) -> List[str]:
    """Dateipfade, die ein Text nennt (ohne URLs), in der Reihenfolge des Auftretens."""
    cleaned = _URL_RE.sub(" ", text or "")
    found: List[str] = []
    for match in _PATH_RE.finditer(cleaned):
        raw = match.group(1)
        if ".." in raw.split("/"):  # Pfade aus dem Repo hinaus prüfen wir nicht
            continue
        path = re.sub(r"^(?:\./)+", "", raw)
        if path and path not in found:
            found.append(path)
        if len(found) >= MAX_PATHS_PER_TASK:
            break
    return found


def project_applications(project) -> List[Any]:
    """Anwendungen des Projekts, die Hauptanwendung zuerst."""
    if project is None:
        return []
    links = project.application_links.select_related("application").all()
    return [link.application for link in links]


def find_application(apps: List[Any], name: str):
    wanted = (name or "").strip().lower()
    if not wanted:
        return None
    return next((a for a in apps if (a.name or "").strip().lower() == wanted), None)


def applications_prompt(project) -> str:
    """Liste der Anwendungen für den Ableitungs-Prompt; leer, wenn das Projekt keine hat."""
    apps = project_applications(project)
    if not apps:
        return ""
    primary = getattr(project, "primary_application", None)
    lines = []
    for app in apps:
        marker = " (Hauptanwendung)" if primary is not None and primary.id == app.id else ""
        repo = (app.git_url or app.repo_path or "").strip()
        lines.append(f"- {app.name}{marker}{f': {repo}' if repo else ''}")
    return (
        "=== ANWENDUNGEN DES PROJEKTS (Repos) ===\n" + "\n".join(lines) + "\n"
        'Setze bei jedem Task "application" auf den Namen der Anwendung, in deren Repo er arbeitet. '
        "Ohne Angabe gilt die Hauptanwendung."
    )


def _scan(git_url: str) -> Optional[List[str]]:
    from apps.projects.code_map import _scan_via_git_server

    result = _scan_via_git_server(git_url, max_files=50000)
    if not result.get("success"):
        logger.info("Dateiliste für %s nicht abrufbar: %s", git_url, result.get("message"))
        return None
    return [f["path"] for f in result.get("files") or [] if f.get("path")]


def repo_files(project, application) -> Optional[set]:
    """Dateien im Repo der Anwendung (bzw. des Projekts); None, wenn die Liste nicht zu bekommen ist."""
    from apps.projects.models_applications import resolve_repo

    primary = getattr(project, "primary_application", None) if project is not None else None
    is_project_repo = application is None or (primary is not None and primary.id == application.id)
    if is_project_repo:
        cached = (getattr(project, "code_map_cache", None) or {}).get("files") or []
        paths = [f.get("path") for f in cached if isinstance(f, dict) and f.get("path")]
        if paths:
            return set(paths)
        git_url = resolve_repo(project=project, application=application)[0]
    else:
        git_url = (application.git_url or "").strip()
    if not git_url:
        return None
    key = f"plan-check-files:{git_url}"
    paths = cache.get(key)
    if paths is None:
        paths = _scan(git_url)
        if paths is None:
            return None
        cache.set(key, paths, FILE_LIST_CACHE_SECONDS)
    return set(paths)


def _in_repo(path: str, files: set) -> bool:
    if path in files:
        return True
    suffix = "/" + path
    return any(f.endswith(suffix) for f in files)


def check_plan(thread, draft: Dict[str, Any], with_paths: bool = False) -> Dict[str, Any]:
    """Warnungen zum Plan-Entwurf. `with_paths` fragt Dateilisten ab und gehört in den Hintergrund."""
    project = getattr(thread, "project", None)
    apps = project_applications(project)
    primary = getattr(project, "primary_application", None) if project is not None else None
    warnings: List[Dict[str, str]] = []
    unchecked: List[str] = []
    file_lists: Dict[str, Optional[set]] = {}

    def files_of(app) -> Optional[set]:
        key = str(app.id) if app is not None else ""
        if key not in file_lists:
            try:
                file_lists[key] = repo_files(project, app)
            except Exception as exc:  # eine nicht erreichbare Quelle darf die Prüfung nie abbrechen
                logger.info("Dateiliste nicht abrufbar: %s", exc)
                file_lists[key] = None
            if file_lists[key] is None:
                unchecked.append(app.name if app is not None else (getattr(project, "name", "") or "Projekt"))
        return file_lists[key]

    for th in draft.get("threads") or []:
        for task in th.get("tasks") or []:
            key = task.get("key") or ""
            wanted = (task.get("application") or "").strip()
            target = find_application(apps, wanted)
            if wanted and target is None:
                names = ", ".join(a.name for a in apps) or "keine"
                warnings.append({
                    "task_key": key, "kind": KIND_UNKNOWN_APP, "path": "",
                    "message": f"{key}: Anwendung „{wanted}“ gehört nicht zum Projekt (bekannt: {names}). Es gilt die Hauptanwendung.",
                })
            if target is None:
                target = primary
            if not with_paths or len(warnings) >= MAX_WARNINGS:
                continue
            text = "\n".join([task.get("title") or "", task.get("description") or ""] + list(task.get("acceptance_criteria") or []))
            paths = mentioned_paths(text)
            if not paths:
                continue
            own = files_of(target)
            if own is None:
                continue
            target_name = target.name if target is not None else (getattr(project, "name", "") or "Projekt")
            for path in paths:
                if _in_repo(path, own):
                    continue
                elsewhere = [
                    a.name for a in apps
                    if (target is None or a.id != target.id) and (files_of(a) or set()) and _in_repo(path, files_of(a))
                ]
                if elsewhere:
                    warnings.append({
                        "task_key": key, "kind": KIND_OTHER_APP, "path": path,
                        "message": f"{key}: `{path}` liegt nicht in {target_name}, sondern in {', '.join(elsewhere)}. Ziel-Anwendung prüfen.",
                    })
                else:
                    warnings.append({
                        "task_key": key, "kind": KIND_NOT_FOUND, "path": path,
                        "message": f"{key}: `{path}` gibt es in {target_name} nicht (neue Datei oder falscher Pfad?).",
                    })
                if len(warnings) >= MAX_WARNINGS:
                    break
    return {
        "warnings": warnings[:MAX_WARNINGS],
        "paths_checked": bool(with_paths),
        "unchecked": list(dict.fromkeys(unchecked)),
        "checked_at": timezone.now().isoformat(),
    }
