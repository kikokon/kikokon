"""Bounded, read-only repository context for concept-thread models.

Liefert dem Modell einen Überblick über das ganze Projekt-Repo (nicht nur das Frontend) und
die zur Frage passendsten Quelldateien. CLI-Modelle laufen zusätzlich im Repo und können selbst lesen.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Sequence

import requests

from config.legacy_names import canonical_profile_id


STOP_WORDS = {
    "aber", "auch", "bei", "bitte", "dass", "eine", "einer", "eines", "einem", "für",
    "geht", "haben", "hier", "ich", "ist", "kann", "können", "machen", "mit", "muss",
    "oder", "soll", "sollen", "sieht", "wie", "wird", "wir", "und", "von", "was", "wenn",
    "wo", "werden", "the", "and", "for", "with", "from", "that", "this", "how", "what",
    "frontend", "kikokon", "konzeptthread", "konzept", "umsetzung", "implementierung",
    "src", "apps", "backend", "index", "init", "main",
}

# Lesbare Quell- und Konfigurationsdateien; Lockfiles, Build-Ausgaben und Binärdateien bleiben draußen.
SOURCE_EXTENSIONS = (
    ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg",
    ".rs", ".sh", ".md", ".sql", ".j2", ".jinja", ".conf", ".env.example", "dockerfile",
    ".java", ".kt", ".gradle", ".xml", ".html", ".apx", ".pks", ".pkb", ".pls",
)
# Fragen nach Feldern und Tabellen: Dateien mit dem Datenmodell vorziehen, auch wenn der Pfad kein Wort der Frage enthält
STRUCTURE_WORDS = {
    "datenstruktur", "datenstrukturen", "datenmodell", "datenbank", "feld", "felder", "feldliste", "tabelle", "tabellen",
    "spalte", "spalten", "schema", "ddl", "entity", "entities", "entitaet", "entitaeten",
}
STRUCTURE_PATH = re.compile(
    r"datenmodell|schema[^/]*\.sql$|entit(y|ies|aet)|(^|/)models?(/|[^/]*\.(py|java|kt|ts)$)|(^|/)v\d+__[^/]*\.sql$|(^|/)db/[^/]+\.sql$"
)
SKIP_PARTS = ("node_modules/", "dist/", "build/", "__pycache__/", ".git/", "venv/", ".venv/", "/migrations/", "coverage/")
SKIP_FILES = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock")
SECRET_NAME = re.compile(
    r"(^|/)(\.env(\.(?!example$)[^/]*)?|id_[a-z0-9]+|[^/]*\.(pem|key|p12|pfx|kdbx|sqlite3?|db)|"
    r"[^/]*(secret|credential|passw|token)[^/]*)$",
    re.I,
)
MAX_SELECTED = 8
MAX_SOURCE_CHARS = 40000
MAX_MANIFEST = 160
HISTORY_WEIGHT = 0.05  # Wörter aus Verlauf und Konzept neben der neuen Nachricht (Gewicht 1)
COVERED_WEIGHT = 0.3  # je schon gewählter Datei zum selben Wort: Platz für die übrigen Themen der Frage
MAX_PER_FOLDER = 3  # je von Hand gewähltem Ordner; Dateien gehen alle mit
MAX_PER_SEARCH = 2  # Dateien je Suchwort, das die KI anfordert
MAX_MANIFEST_CHOSEN = 60  # kürzerer Dateibaum, damit die gewählten Dateien Platz haben
MAX_NAMED = 4  # ausdrücklich genannte Dateien und Ordner; der Rest der Plätze geht nach Passung
# Dateien heißen oft anders als der Begriff in der Frage
RELATED_WORDS = {
    "prometheus": ("metrics",), "messwerte": ("metrics",), "metriken": ("metrics",), "kennzahlen": ("metrics",),
    "einstellungen": ("settings",), "rechte": ("permissions", "auth"), "anmeldung": ("auth", "login"),
}
TEST_PATH = re.compile(r"(^|[/_.-])tests?([/_.-]|$)|\.spec\.", re.I)


def _fold(text: str) -> str:
    return text.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")


def _tokens(text: str) -> set[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text or "")
    return {
        _fold(token)
        for token in re.findall(r"[A-Za-z0-9ÄÖÜäöüß-]{3,}", text or "")
        if token.lower() not in STOP_WORDS
    }


def _is_source(path: str) -> bool:
    low = path.lower()
    if any(part in f"/{low}" for part in SKIP_PARTS) or low.rsplit("/", 1)[-1] in SKIP_FILES:
        return False
    return low.endswith(SOURCE_EXTENSIONS)


def _safe_path(path: str) -> bool:
    parts = (path or "").split("/")
    return bool(path) and not path.startswith("/") and ".." not in parts and not SECRET_NAME.search(path.lower())


def _top_level_overview(paths: List[str]) -> str:
    counts: dict[str, int] = {}
    for p in paths:
        top = p.split("/", 1)[0] if "/" in p else "(Wurzel)"
        counts[top] = counts.get(top, 0) + 1
    return ", ".join(f"{k} ({v})" for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:20])


def _path_tokens(path: str) -> set[str]:
    return _tokens(re.sub(r"[/_.-]", " ", path))


def _thread_text(thread: Any) -> str:
    return " ".join([
        str(getattr(thread, "title", "")),
        str(getattr(thread, "objective", "")),
        str(getattr(thread, "description", "")),
        str(getattr(thread, "documentation_markdown", ""))[:4000],
    ])


def query_tokens(thread: Any, query: str) -> set[str]:
    return _tokens(f"{query} {_thread_text(thread)}")


def query_weights(thread: Any, query: str, focus: str = "") -> Dict[str, float]:
    """Gewicht je Wort: Die neue Nachricht (focus) zählt voll, Verlauf und Konzept nur ergänzend."""
    def words(text: str) -> set[str]:
        tokens = _tokens(text)
        return tokens | {part for token in tokens for part in _tokens(token.replace("-", " "))}

    background = words(f"{query} {_thread_text(thread)}")
    if not focus.strip():
        return dict.fromkeys(background, 1.0)
    weights = dict.fromkeys(background, HISTORY_WEIGHT)
    for word in words(focus):
        weights[word] = 1.0
        for related in RELATED_WORDS.get(word, ()):
            weights[related] = 1.0
    return weights


def is_structure_file(path: str) -> bool:
    low = path.lower()
    return bool(STRUCTURE_PATH.search(low)) and "test" not in low


def _named_paths(file_paths: List[str], focus: str) -> List[str]:
    """In der Nachricht genannte Dateien, dann je genanntem Ordner oder Dienst eine Datei (README zuerst)."""
    mentions = [m.strip("./-").lower() for m in re.findall(r"[\w./-]+", focus)]
    named = [
        path for mention in mentions if "." in mention
        for path in sorted(file_paths, key=len) if f"/{path.lower()}".endswith(f"/{mention}")
    ]
    words = _tokens(focus)
    folders: Dict[str, List[str]] = {}
    for path in file_paths:
        parts = path.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            folders.setdefault("/".join(parts[:depth]), []).append(path)

    def entry(folder: str) -> str:
        return min(folders[folder], key=lambda p: (p.lower() != f"{folder}/readme.md".lower(), p.count("/"), len(p), p))

    named += [entry(folder) for mention in mentions if "/" in mention for folder in folders if folder.lower() == mention]
    for word in sorted(words):
        # „des Wächters“ meint den Ordner waechter
        hits = [f for f in folders if _same_word(word, _fold(f.rsplit("/", 1)[-1]))]
        with_readme = [f for f in hits if entry(f).lower().endswith("/readme.md")]
        if with_readme:
            named.append(entry(min(with_readme, key=lambda f: (f.count("/"), len(f), f))))
    return list(dict.fromkeys(named))[:MAX_NAMED]


def _same_word(word: str, name: str) -> bool:
    """Gleich bis auf eine kurze Beugungsendung (Wächters, Metrics/Metric)."""
    return word == name or (len(name) >= 5 and word.startswith(name) and len(word) - len(name) <= 2)


def _chosen_files(chosen: Sequence[str], ranked: List[str]) -> List[str]:
    """Von Hand gewählte Dateien, dann je gewähltem Ordner (endet mit „/“) README und passendste Dateien."""
    known = set(ranked)
    result = [path for path in chosen if path in known]
    for folder in (path for path in chosen if path.endswith("/")):
        inside = [path for path in ranked if path.startswith(folder)]
        inside.sort(key=lambda path: path.lower() != f"{folder}readme.md".lower())
        result += inside[:MAX_PER_FOLDER]
    return result


def _requested_files(requested: Dict[str, List[str]], file_paths: List[str]) -> tuple[List[str], List[str]]:
    """(Dateien, nicht Gefundenes) zu dem, was die KI anfordert: Pfade oder Wörter aus Datei- und Ordnernamen."""
    found: List[str] = []
    missing: List[str] = []
    for path in requested.get("paths", []):
        folder = path.rstrip("/") + "/"
        hits = [p for p in file_paths if p == path] or sorted((p for p in file_paths if p.endswith(f"/{path}")), key=len)[:1]
        hits = hits or _chosen_files([folder], sorted(file_paths, key=lambda p: (p.count("/"), p)))
        found += hits
        missing += [] if hits else [path]
    for term in requested.get("search", []):
        words = _fold(term).split()
        hits = [p for p in file_paths if words and all(word in _fold(p) for word in words)]
        hits.sort(key=lambda p: (bool(TEST_PATH.search(p)), words[-1] not in _fold(p.rsplit("/", 1)[-1]), len(p), p))
        found += hits[:MAX_PER_SEARCH]
        missing += [] if hits else [term]
    return list(dict.fromkeys(found)), missing


def _alternate(first: List[str], second: List[str]) -> List[str]:
    """Abwechselnd aus beiden Listen: Weder Mensch noch KI verdrängt den anderen aus der begrenzten Lesemenge."""
    pairs = [path for pair in zip(first, second) for path in pair]
    return pairs + first[len(second):] + second[len(first):]


def files_in_prompt(paths: List[str], full: str, kept: str) -> List[Dict[str, Any]]:
    """Welche der gelesenen Dateien nach dem Kürzen (kept) noch im Prompt stehen; cut = nur ihr Anfang."""
    lines = set(kept.splitlines())
    shown = [path for path in paths if f"--- {path} ---" in lines]
    return [{"path": path, "cut": kept != full and path == shown[-1]} for path in shown]


def rank_paths(
    file_paths: List[str], weights: Dict[str, float], limit: int = MAX_SELECTED, focus: str = "",
    chosen: Sequence[str] = (), requested: Sequence[str] = (),
) -> tuple[List[str], List[str]]:
    """Sortiert Pfade nach Passung zur Frage; liefert (alle sortiert, Auswahl zum Lesen inkl. README/CLAUDE.md).

    Seltene Namen zählen mehr als Wörter, die in vielen Pfaden stehen. Testdateien nur, wenn danach gefragt ist.
    """
    tokens_of = {path: _path_tokens(path) for path in file_paths}
    frequency: Dict[str, int] = {}
    for tokens in tokens_of.values():
        for token in tokens:
            frequency[token] = frequency.get(token, 0) + 1
    value: Dict[str, float] = {}
    for token, count in frequency.items():
        weight = max(
            (w for word in {token, *(token + end for end in ("s", "n", "en", "es"))}
             if (w := weights.get(word, 0.0)) and _same_word(word, token)),
            default=0.0,
        )
        if weight:
            value[token] = weight * math.log(1 + len(file_paths) / count)
    structure_bonus = 20 * max((weights.get(word, 0.0) for word in STRUCTURE_WORDS), default=0.0)
    wants_tests = any(word.startswith("test") for word in _tokens(focus))
    covered: Dict[str, int] = {}  # wie viele gewählte Dateien ein Wort schon abdecken

    def score(path: str) -> float:
        result = sum(value.get(t, 0.0) * COVERED_WEIGHT ** covered.get(t, 0) for t in tokens_of[path])
        low = path.lower()
        if "/pages/" in low or "models" in low or "router" in low or "service" in low:
            result *= 1.1
        if TEST_PATH.search(low) and not wants_tests:
            result *= COVERED_WEIGHT
        if structure_bonus and is_structure_file(path):
            result += structure_bonus * 0.5 ** covered.get("", 0)
        return result

    # Dateien, die nur zum Verlauf passen, füllen erst die Plätze, die die neue Nachricht frei lässt
    asked = {token for token, count in frequency.items() if value.get(token, 0.0) >= math.log(1 + len(file_paths) / count)}

    def order(path: str) -> tuple[bool, float, int, str]:
        hit = bool(asked & tokens_of[path]) or (structure_bonus >= 20 and is_structure_file(path))
        return (not hit, -score(path), len(path), path)

    def cover(path: str) -> None:
        for token in tokens_of[path] | ({""} if is_structure_file(path) else set()):  # "" = Datenmodell-Datei
            covered[token] = covered.get(token, 0) + 1

    ranked = sorted(file_paths, key=order)
    first = _alternate(list(requested), _chosen_files(chosen, ranked))
    selected = list(dict.fromkeys(first + _named_paths(file_paths, focus)))[:limit]
    candidates = [p for p in ranked if score(p) > 0 and p not in selected]
    candidates = [p for p in candidates if wants_tests or not TEST_PATH.search(p)] or candidates
    for path in selected:
        cover(path)
    while candidates and len(selected) < limit:
        best = min(candidates, key=order)
        candidates.remove(best)
        selected.append(best)
        cover(best)
    for anchor in ("README.md", "CLAUDE.md", "AGENTS.md"):
        if anchor in file_paths and anchor not in selected and len(selected) < limit:
            selected.append(anchor)
    return ranked, selected


def build_concept_repo_context(thread: Any, query: str, focus: str = "") -> str:
    """Fetches a small, read-only snapshot of the relevant tracked repo files from the Worker.

    focus ist die neue Nachricht ohne Verlauf; sie bestimmt vor allem, welche Dateien mitgehen.
    thread.concept_context_paths (von Hand gewählt) und thread.repo_requested (von der KI in dieser Runde
    angefordert, nicht gespeichert) haben Vorrang. Nicht gespeicherte Attribute für die Anzeige:
    thread.repo_files_read (gelesen), thread.repo_files_missing (gewählt, aber nicht gelesen) und
    thread.repo_unavailable (Grund, wenn das Repo auf dem Worker fehlt oder nicht lesbar ist).
    """
    chosen = list(getattr(thread, "concept_context_paths", None) or [])
    requested = getattr(thread, "repo_requested", None) or {}
    thread.repo_files_read, thread.repo_files_missing, thread.repo_unavailable = [], chosen, ""
    project = getattr(thread, "project", None)
    repo_path = str(getattr(project, "repo_path", "") or "").strip()
    if not repo_path and not getattr(project, "git_url", ""):
        return ""

    try:
        from apps.ai_assistant.models_workers import Worker, WorkerConfigurationError
        from apps.ai_assistant.worker_queue import worker_for_new_run
        from apps.ai_assistant.worker_selection import WorkerClosed, lacks_agent, required_agent
        from apps.ai_assistant.worker_service import (
            WorkerRepoError, WorkerService, missing_repo_message, validate_worker_paths, worker_repo_path,
        )

        assigned = list(project.workers.all()) if getattr(project, "pk", None) else []
        # Zuerst ein Worker, der neue Läufe annimmt. Sonst liest notfalls ein geleerter nur den Repo-Stand.
        # Auf die Runde folgt ein KI-Lauf: Ein abgelehnter Worker (TW-820) und einer ohne den Agenten (TW-819)
        # zählen wie ein geschlossener.
        provider = canonical_profile_id(getattr(thread, "ai_provider", ""))
        cli = provider.removeprefix("worker-") if provider.startswith("worker-") else ""

        def takes_round(item):
            return item.accepts_run() and not item.access_refusal and not (cli and lacks_agent(item, required_agent(cli)))

        selected = next((item for item in assigned if takes_round(item)), assigned[0] if assigned else None)
        worker = WorkerService(selected)
        if selected is None and worker.worker and not takes_round(worker.worker):
            try:
                worker = WorkerService(worker_for_new_run(ai=True, cli=cli))
            except WorkerClosed:
                pass
        if worker.worker and not worker.is_off and (problem := worker.worker.config_problem):
            thread.repo_unavailable = problem
            return f"=== REPO-KONTEXT ===\n{problem}"
        if worker.worker:
            repo_path = worker_repo_path(worker.worker, project=project)
        thread.repo_context_path = repo_path
        status = worker.get_status(timeout=1.0)
        # Eine wartende neue Runde ist kein Grund, einen geleerten Worker zu wecken.
        if not status.get("is_awake") and (worker.worker is None or worker.worker.accepts_run()):
            status = worker.wake(wait_for_online=True, max_wait_sec=18)
        # Die Runde ist nur an diesen Worker gebunden, wenn er sie nach dem aktuellen Status annimmt. Sonst wartet
        # sie auf einen aufnahmebereiten.
        current = Worker.objects.filter(pk=worker.worker_id).first() if worker.worker else None
        if current and takes_round(current):
            thread.repo_context_worker = current
        if worker.is_off is True:
            return (
                f"=== REPO-KONTEXT ===\nDer Worker {worker.worker.closed_note()}; das Repo {repo_path} wurde nicht "
                "gelesen. Aussagen zum Code als ungeprüft kennzeichnen und diesen Grund nennen."
            )
        if not status.get("is_awake"):
            return (
                "=== REPO-KONTEXT ===\nDer Worker war nicht erreichbar (schläft oder offline); das Repo "
                f"{repo_path} wurde nicht gelesen. Aussagen zum Code als ungeprüft kennzeichnen und diesen Grund nennen."
            )

        validate_worker_paths(worker.worker, repo_path, status=status)

        def read_tree() -> dict:
            response = requests.post(
                f"{worker.base_url}/repo/file-tree",
                json={"repo_path": repo_path, "max_files": 10000},
                headers=worker.auth_headers(),
                allow_redirects=False,
                timeout=35,
            )
            if response.status_code == 400:
                # So meldet der Worker einen fehlenden Ordner; der Klon wird unten nachgeholt
                return {**response.json(), "success": False}
            response.raise_for_status()
            return response.json()

        tree = read_tree()
        git_url = str(getattr(project, "git_url", "") or "").strip()
        clone_error = ""
        if not tree.get("success") and git_url:
            reason = tree.get("message") or tree.get("error")
            if worker.worker is None:
                cloned = worker.ensure_repo(git_url, repo_path, timeout=150, project=project)
                if cloned.get("success"):
                    tree = read_tree()
                else:
                    clone_error = str(cloned.get("message") or "")
            else:
                if reason == f"repo_path ungültig oder nicht erlaubt: {repo_path}":
                    reason = f"Repository unter {repo_path} noch nicht geklont."
                clone_error = missing_repo_message(worker.worker, None, repo_path, reason, project=project)
                if clone_error and worker.worker.auto_ensure_repo:
                    worker.setup_project_repo(project, status=status, auto=True)
                    tree = read_tree()
        if not tree.get("success"):
            reason = (clone_error or str(tree.get("message") or tree.get("error") or "unbekannter Grund"))[:300]
            thread.repo_unavailable = reason
            return (
                f"=== REPO-KONTEXT ===\nDas Repo {repo_path} fehlt auf dem Worker oder ist nicht lesbar ({reason}). "
                "Bitte im Projekt den „Lokalen Repo-Pfad (Worker)“ prüfen bzw. den Klon anlegen. "
                "Aussagen zum Code als ungeprüft kennzeichnen und diesen Grund nennen."
            )

        all_paths = [str(item.get("path") or "") for item in tree.get("files", []) if isinstance(item, dict)]
        file_paths = [p for p in all_paths if _is_source(p) and _safe_path(p)]
        wanted, not_found = _requested_files(requested, file_paths)
        ranked, selected = rank_paths(
            file_paths, query_weights(thread, query, focus), focus=focus, chosen=chosen, requested=wanted
        )
        manifest_paths = list(dict.fromkeys(ranked[: MAX_MANIFEST_CHOSEN if chosen or wanted else MAX_MANIFEST]))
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
        if not_found:
            block += f"\nVon dir angefordert, aber nicht gefunden oder nicht erlaubt: {', '.join(not_found)}"
        if not selected:
            return block + "\nKeine passenden Quelldateien ausgewählt; Aussagen zum Code als ungeprüft kennzeichnen."

        source_response = requests.post(
            f"{worker.base_url}/repo/read-files",
            json={"repo_path": repo_path, "commit_sha": tree.get("commit_sha", ""), "paths": selected},
            headers=worker.auth_headers(),
            allow_redirects=False,
            timeout=35,
        )
        if source_response.status_code != 200:
            return block + "\nQuelltextzugriff auf dem Worker ist noch nicht verfügbar; Aussagen zum Code als ungeprüft kennzeichnen."
        source_data = source_response.json()
        sections: List[str] = []
        remaining = MAX_SOURCE_CHARS
        for item in source_data.get("files", []):
            if not isinstance(item, dict) or not item.get("content") or remaining <= 0:
                continue
            content = str(item["content"])[: min(remaining, 12000)]
            sections.append(f"--- {item.get('path', 'Datei')} ---\n{content}")
            remaining -= len(content)
            thread.repo_files_read.append(str(item.get("path") or "Datei"))
        thread.repo_files_missing = [
            path for path in chosen
            if not any(read == path or (path.endswith("/") and read.startswith(path)) for read in thread.repo_files_read)
        ]
        if sections:
            block += "\n\nAusgewählte Quelldateien:\n" + "\n\n".join(sections)
        else:
            block += "\nQuelltext konnte nicht geladen werden; Aussagen zur Umsetzung als ungeprüft kennzeichnen."
        return block
    except (WorkerRepoError, WorkerConfigurationError) as exc:
        thread.repo_unavailable = str(exc)
        return f"=== REPO-KONTEXT ===\n{thread.repo_unavailable}"
    except Exception as exc:
        # Repo context is optional; a sleeping or temporarily unavailable worker must not block chat.
        return (
            "=== REPO-KONTEXT ===\nDer Repozugriff auf dem Worker war vorübergehend nicht verfügbar "
            f"({type(exc).__name__}); das Repo wurde nicht gelesen. Aussagen zum Code als ungeprüft kennzeichnen."
        )
