"""Repo-Pfad auf dem Worker beim Speichern von Projekten, Anwendungen und Vorlagen (TW-889)."""
import os
import re
from pathlib import PurePosixPath
from typing import Iterable, Optional
from urllib.parse import urlsplit

DEFAULT_BASE_DIR = "/home/runner/repos"


class RepoPathInvalid(ValueError):
    """Der eingetragene Repo-Pfad passt nicht zum Worker. Der Text erscheint am Feld."""

    code = "repo_path_invalid"


def _worker_for(projects: Iterable):
    """Worker, für den der Pfad gilt, und ob er zugewiesen ist. Ist der erste dabei, zählt er."""
    from apps.ai_assistant.models_workers import Worker

    assigned = list(Worker.objects.filter(projects__in=list(projects)).distinct())
    first = Worker.objects.first()
    if first in assigned or not assigned:
        return first, bool(assigned)
    return assigned[0], True


def _check(path: str, roots: Iterable[str] = ()) -> None:
    parts = PurePosixPath(path)
    if not path.startswith("/") or path.startswith("//") or "\\" in path or "\x00" in path or ".." in parts.parts:
        raise RepoPathInvalid("Der Repo-Pfad muss ein absoluter Pfad auf dem Worker sein, ohne „..“ und ohne „\\“.")
    roots = [root for root in dict.fromkeys(roots) if root]
    if roots and not any(parts != PurePosixPath(root) and parts.is_relative_to(root) for root in roots):
        raise RepoPathInvalid(
            f"Der Repo-Pfad muss unterhalb der Repo-Wurzel {' oder '.join(roots)} liegen. "
            "Leer lassen, dann trägt KIKokon ihn ein."
        )


def resolve_repo_path(
    name: str, git_url: Optional[str], repo_path: Optional[str], *, current: Optional[str] = "", projects: Iterable = (),
) -> Optional[str]:
    """Prüft einen neuen Pfad und leitet einen leeren ab. Ein unveränderter Pfad bleibt, auch wenn er nicht passt."""
    path = (repo_path or "").strip()
    if path and path == (current or "").strip():
        return path
    git = (git_url or "").strip()
    if not path and not git:
        return repo_path
    worker, assigned = _worker_for(projects)
    root = worker.repo_root.strip() if worker else ""
    configured = os.getenv("WORKER_REPOS_BASE_DIR", "").strip()
    try:
        address = urlsplit(git)
    except ValueError:
        raise RepoPathInvalid("Die Git-Adresse ist ungültig. KIKokon kann daraus keinen Repo-Pfad ableiten.") from None
    slug = address.path.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    if assigned and root and git and not _uses_own_path(worker):
        # So heißt der Ordner dort immer (worker_repo_path).
        derived = f"{root.rstrip('/')}/{slug}"
        _check(derived, [root])
        if path and path != derived:
            raise RepoPathInvalid(f"Auf dem Worker „{worker.name}“ liegt dieses Repo immer unter {derived}. Bitte leer lassen.")
        return derived
    if path:
        _check(path, [root] if assigned else [configured, root])
        return path
    names = (re.sub(r"[^a-zA-Z0-9._-]+", "-", text or "").strip("-") for text in (slug, name))
    slug = next((text for text in names if text.strip(".")), "")
    base = (root if assigned else configured or root) or configured or DEFAULT_BASE_DIR
    path = f"{base.rstrip('/')}/{slug.lower() or 'project'}"
    _check(path)
    return path


def _uses_own_path(worker) -> bool:
    """Den eingetragenen Pfad nutzt nur der erste Worker, alle anderen leiten ihren aus der eigenen Repo-Wurzel ab."""
    from apps.ai_assistant.models_workers import Worker

    return Worker.objects.values_list("pk", flat=True).first() == worker.pk
