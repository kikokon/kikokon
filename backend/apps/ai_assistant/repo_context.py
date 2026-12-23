"""Bounded, read-only repository context for concept-thread models.

Liefert dem Modell einen Überblick über das ganze Projekt-Repo (nicht nur das Frontend) und
die zur Frage passendsten Quelldateien. CLI-Modelle laufen zusätzlich im Repo und können selbst lesen.
"""
from __future__ import annotations

import re
from typing import Any, List

import requests


STOP_WORDS = {
    "aber", "auch", "bei", "bitte", "dass", "eine", "einer", "eines", "einem", "für",
    "geht", "haben", "hier", "ich", "ist", "kann", "können", "machen", "mit", "muss",
    "oder", "soll", "sollen", "sieht", "wie", "wird", "wir", "und", "von", "was", "wenn",
    "wo", "werden", "the", "and", "for", "with", "from", "that", "this", "how", "what",
    # "threadweaver": alter Produktname in Bestandstexten (TW-491-Übergang, entfernen ab 2027-03-31)
    "frontend", "kikokon", "threadweaver", "konzeptthread", "konzept", "umsetzung", "implementierung",
    "src", "apps", "backend", "index", "init", "main",
}

# Lesbare Quell- und Konfigurationsdateien; Lockfiles, Build-Ausgaben und Binärdateien bleiben draußen.
SOURCE_EXTENSIONS = (
    ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg",
    ".sh", ".md", ".sql", ".j2", ".jinja", ".conf", ".env.example", "dockerfile",
)
SKIP_PARTS = ("node_modules/", "dist/", "build/", "__pycache__/", ".git/", "venv/", ".venv/", "/migrations/", "coverage/")
SKIP_FILES = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock")
MAX_SELECTED = 8
MAX_SOURCE_CHARS = 40000
MAX_MANIFEST = 160


def _tokens(text: str) -> set[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text or "")
    return {
        token.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
        for token in re.findall(r"[A-Za-z0-9ÄÖÜäöüß-]{3,}", text or "")
        if token.lower() not in STOP_WORDS
    }


def _is_source(path: str) -> bool:
    low = path.lower()
    if any(part in f"/{low}" for part in SKIP_PARTS) or low.rsplit("/", 1)[-1] in SKIP_FILES:
        return False
    return low.endswith(SOURCE_EXTENSIONS)


def _top_level_overview(paths: List[str]) -> str:
    counts: dict[str, int] = {}
    for p in paths:
        top = p.split("/", 1)[0] if "/" in p else "(Wurzel)"
        counts[top] = counts.get(top, 0) + 1
    return ", ".join(f"{k} ({v})" for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:20])


def query_tokens(thread: Any, query: str) -> set[str]:
    return _tokens(" ".join([
        query,
        str(getattr(thread, "title", "")),
        str(getattr(thread, "objective", "")),
        str(getattr(thread, "description", "")),
        str(getattr(thread, "documentation_markdown", ""))[:4000],
    ]))


def rank_paths(file_paths: List[str], tokens: set[str], limit: int = MAX_SELECTED) -> tuple[List[str], List[str]]:
    """Sortiert Pfade nach Passung zur Frage; liefert (alle sortiert, Auswahl zum Lesen inkl. README/CLAUDE.md)."""

    def score(path: str) -> tuple[int, int, str]:
        path_tokens = _tokens(path.replace("/", " ").replace("_", " ").replace(".", " ").replace("-", " "))
        overlap = len(tokens & path_tokens) * 3
        low = path.lower()
        if overlap and ("/pages/" in low or "models" in low or "router" in low or "service" in low):
            overlap += 1
        if overlap and re.search(r"(^|/)(test_|tests?[_/.]|.*\.test\.|.*\.spec\.)", low):
            overlap -= 1
        return (-overlap, len(path), path)

    ranked = sorted(file_paths, key=score)
    selected = [path for path in ranked if score(path)[0] < 0][:limit]
    for anchor in ("README.md", "CLAUDE.md", "AGENTS.md"):
        if anchor in file_paths and anchor not in selected and len(selected) < limit:
            selected.append(anchor)
    return ranked, list(dict.fromkeys(selected))[:limit]


def build_concept_repo_context(thread: Any, query: str) -> str:
    """Fetches a small, read-only snapshot of the relevant tracked repo files from the Worker."""
    project = getattr(thread, "project", None)
    repo_path = str(getattr(project, "repo_path", "") or "").strip()
    if not repo_path:
        return ""

    try:
        from apps.ai_assistant.worker_service import WorkerService

        worker = WorkerService()
        status = worker.get_status(timeout=1.0)
        if not status.get("is_awake"):
            status = worker.wake(wait_for_online=True, max_wait_sec=18)
        if not status.get("is_awake"):
            return (
                "=== REPO-KONTEXT ===\nDer Worker war nicht erreichbar (schläft oder offline); das Repo "
                f"{repo_path} wurde nicht gelesen. Aussagen zum Code als ungeprüft kennzeichnen und diesen Grund nennen."
            )

        def read_tree() -> dict:
            response = requests.post(
                f"{worker.base_url}/repo/file-tree",
                json={"repo_path": repo_path, "max_files": 10000},
                headers=worker.auth_headers(),
                allow_redirects=False,
                timeout=35,
            )
            response.raise_for_status()
            return response.json()

        tree = read_tree()
        git_url = str(getattr(project, "git_url", "") or "").strip()
        if not tree.get("success") and git_url:
            # Klon fehlt auf dem Worker: einmal anlegen lassen (wie beim Speichern des Projekts) und erneut lesen
            if worker.ensure_repo(git_url, repo_path, timeout=90).get("success"):
                tree = read_tree()
        if not tree.get("success"):
            reason = str(tree.get("message") or tree.get("error") or "unbekannter Grund")[:200]
            return (
                f"=== REPO-KONTEXT ===\nDas Repo {repo_path} fehlt auf dem Worker oder ist nicht lesbar ({reason}). "
                "Bitte im Projekt den „Lokalen Repo-Pfad (Worker)“ prüfen bzw. den Klon anlegen. "
                "Aussagen zum Code als ungeprüft kennzeichnen und diesen Grund nennen."
            )

        all_paths = [str(item.get("path") or "") for item in tree.get("files", []) if isinstance(item, dict)]
        file_paths = [p for p in all_paths if p and _is_source(p)]
        ranked, selected = rank_paths(file_paths, query_tokens(thread, query))
        manifest_paths = list(dict.fromkeys(ranked[:MAX_MANIFEST]))
        manifest = "\n".join(f"- {path}" for path in sorted(manifest_paths))
        block = (
            "=== REPO-KONTEXT ===\n"
            f"Quelle: Worker-Repository {repo_path}, Commit {str(tree.get('commit_sha') or '')[:12]} "
            f"(getrackte Dateien, read-only, {len(all_paths)} Dateien).\n"
            f"Verzeichnisse: {_top_level_overview([p for p in all_paths if not any(s in f'/{p.lower()}' for s in SKIP_PARTS)]) or '-'}\n"
            "Prüfe Aussagen zum bestehenden System an diesen Quellen. Belege Befunde mit Pfad und Zeilenbereich. "
            "Trenne gelesene Dateien von Annahmen.\n"
            f"Dateibaum (Auszug, passend zur Frage zuerst gewählt):\n{manifest or '- Keine Quelldateien gefunden.'}"
        )
        if not selected:
            return block + "\nKeine passenden Quelldateien ausgewählt; als CLI bitte selbst im Repo suchen."

        source_response = requests.post(
            f"{worker.base_url}/repo/read-files",
            json={"repo_path": repo_path, "commit_sha": tree.get("commit_sha", ""), "paths": selected},
            headers=worker.auth_headers(),
            allow_redirects=False,
            timeout=35,
        )
        if source_response.status_code != 200:
            return block + "\nQuelltextzugriff auf dem Worker ist noch nicht verfügbar; CLI-Modelle können die Dateien im Arbeitsverzeichnis direkt lesen."
        source_data = source_response.json()
        sections: List[str] = []
        remaining = MAX_SOURCE_CHARS
        for item in source_data.get("files", []):
            if not isinstance(item, dict) or not item.get("content") or remaining <= 0:
                continue
            content = str(item["content"])[: min(remaining, 12000)]
            sections.append(f"--- {item.get('path', 'Datei')} ---\n{content}")
            remaining -= len(content)
        if sections:
            block += "\n\nAusgewählte Quelldateien:\n" + "\n\n".join(sections)
        else:
            block += "\nQuelltext konnte nicht geladen werden; Aussagen zur Umsetzung als ungeprüft kennzeichnen."
        return block
    except Exception as exc:
        # Repo context is optional; a sleeping or temporarily unavailable worker must not block chat.
        return (
            "=== REPO-KONTEXT ===\nDer Repozugriff auf dem Worker war vorübergehend nicht verfügbar "
            f"({type(exc).__name__}); das Repo wurde nicht gelesen. Aussagen zum Code als ungeprüft kennzeichnen."
        )
