"""Lesender Prompt-Kontext für Design Guide und freigegebene Umsetzungsvorlage mit festem Commit (A5 / TW-302)."""
from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import quote

import requests
from django.conf import settings as django_settings

from config.outbound_http import CredentialedRequestError, credentialed_request, download_forgejo_text

from apps.ai_assistant.skills_registry import get_skill_instruction

logger = logging.getLogger(__name__)

# Design-Token-Dateien (*tokens*.css/.json) sind gewünschte Referenzen; echte Secrets bleiben ausgeschlossen.
TEMPLATE_SECRET_RE = re.compile(
    r"(^|/)(\.env(\.(?!example$)[^/]*)?|id_[a-z0-9]+|[^/]*\.(pem|key|p12|pfx|kdbx|sqlite3?|db)|"
    r"[^/]*(secret|credential|passw)[^/]*)$",
    re.I,
)

SECTION_MARKER = "=== VERBINDLICHE UMSETZUNGSVORLAGE & DESIGN GUIDE (NUR LESEND) ==="
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
TEMPLATE_SUFFIXES = (
    ".md", ".txt", ".css", ".scss", ".sass", ".json", ".ts", ".tsx", ".js", ".jsx", ".html", ".yml", ".yaml",
)
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_FILES = 8
MAX_FILE_CHARS = 5000
MAX_TOTAL_CHARS = 12000
MAX_TOKENS_JSON_CHARS = 4000


def _clean_rel_dir(raw: str) -> Optional[str]:
    cleaned = (raw or "").strip().replace("\\", "/")
    if cleaned.startswith("/"):
        return None
    cleaned = cleaned.strip("/")
    if cleaned and ".." in cleaned.split("/"):
        return None
    return cleaned


def _is_readable_template_file(path: str) -> bool:
    norm = (path or "").replace("\\", "/").strip("/")
    if not norm or norm.startswith("/"):
        return False
    parts = norm.split("/")
    if ".." in parts or "node_modules" in parts or ".git" in parts:
        return False
    low = norm.lower()
    if TEMPLATE_SECRET_RE.search(low):
        return False
    return low.endswith(TEMPLATE_SUFFIXES)


def _rank_template_paths(paths: List[str]) -> List[str]:
    def key(path: str) -> tuple[int, str]:
        low = path.lower()
        name = low.rsplit("/", 1)[-1]
        if name == "readme.md":
            return (0, low)
        if "token" in name:
            return (1, low)
        if name.endswith((".css", ".scss")):
            return (2, low)
        if name.endswith(".md"):
            return (3, low)
        return (4, low)

    return sorted(paths, key=key)


def _filter_under_dir(paths: List[str], rel_dir: str) -> List[str]:
    prefix = f"{rel_dir}/" if rel_dir else ""
    matched = [
        p for p in paths
        if (not rel_dir or p == rel_dir or p.startswith(prefix)) and _is_readable_template_file(p)
    ]
    return _rank_template_paths(matched)[:MAX_FILES]


def _read_local_git_files(repo_path: str, rel_dir: str, commit_sha: str) -> Optional[Tuple[List[Tuple[str, str, bool]], str]]:
    root = Path(repo_path)
    if not repo_path or not root.is_dir():
        return None
    try:
        probe = subprocess.run(
            ["git", "-C", str(root), "cat-file", "-e", f"{commit_sha}^{{commit}}"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        if probe.returncode != 0:
            return None
        args = ["git", "-C", str(root), "ls-tree", "-r", "--name-only", commit_sha]
        if rel_dir:
            args.extend(["--", rel_dir])
        tree = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False)
        if tree.returncode != 0:
            return None
    except (OSError, subprocess.TimeoutExpired):
        return None

    candidates = _filter_under_dir([line.strip() for line in tree.stdout.splitlines() if line.strip()], rel_dir)
    if not candidates:
        return [], "Unter dem angegebenen Pfad und Commit wurden keine lesbaren Textdateien gefunden."

    files: List[Tuple[str, str, bool]] = []
    remaining = MAX_TOTAL_CHARS
    for path in candidates:
        if remaining <= 0:
            break
        try:
            res = subprocess.run(
                ["git", "-C", str(root), "show", f"{commit_sha}:{path}"],
                capture_output=True, timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if res.returncode != 0 or b"\x00" in res.stdout:
            continue
        text = res.stdout.decode("utf-8", errors="replace")
        limit = min(MAX_FILE_CHARS, remaining)
        truncated = len(text) > limit
        snippet = text[:limit]
        files.append((path, snippet, truncated))
        remaining -= len(snippet)
    return files, ""


def _read_forgejo_files(git_url: str, rel_dir: str, commit_sha: str) -> Tuple[List[Tuple[str, str, bool]], str]:
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    try:
        base_url, owner, repo = parse_forgejo_repo(git_url)
    except ForgejoSyncError as exc:
        return [], str(exc)

    token = str(getattr(django_settings, "FORGEJO_API_TOKEN", "") or "").strip()
    headers = {"Authorization": f"token {token}"} if token else {}
    api = f"{base_url}/api/v1/repos/{owner}/{repo}"
    try:
        tree_resp = credentialed_request(
            requests.get,
            f"{api}/git/trees/{quote(commit_sha)}",
            headers=headers,
            params={"recursive": "1", "per_page": "5000"},
            timeout=15,
        )
    except Exception as exc:
        return [], f"Forgejo-Abfrage fehlgeschlagen ({exc})."

    if tree_resp.status_code != 200:
        return [], f"Vorlagen-Commit {commit_sha[:12]} über Forgejo nicht lesbar (HTTP {tree_resp.status_code})."

    entries = (tree_resp.json() or {}).get("tree") or []
    blob_paths = [
        str(e.get("path") or "").strip().lstrip("./")
        for e in entries
        if isinstance(e, dict) and e.get("type") == "blob" and e.get("path")
    ]
    candidates = _filter_under_dir(blob_paths, rel_dir)
    if not candidates:
        return [], "Unter dem angegebenen Pfad und Commit wurden keine lesbaren Textdateien gefunden."

    files: List[Tuple[str, str, bool]] = []
    remaining = MAX_TOTAL_CHARS
    for path in candidates:
        if remaining <= 0:
            break
        try:
            text = download_forgejo_text(
                requests.get, f"{api}/raw/{quote(path)}", headers=headers,
                params={"ref": commit_sha}, timeout=15, max_bytes=MAX_FILE_BYTES,
            )
        except CredentialedRequestError as exc:
            return [], str(exc)
        except requests.RequestException:
            continue
        if "\x00" in text:
            continue
        limit = min(MAX_FILE_CHARS, remaining)
        truncated = len(text) > limit
        snippet = text[:limit]
        files.append((path, snippet, truncated))
        remaining -= len(snippet)
    return files, ""


def _read_template_files(template) -> Tuple[List[Tuple[str, str, bool]], str]:
    commit_sha = (getattr(template, "pinned_commit", "") or "").strip().lower()
    if not COMMIT_SHA_RE.fullmatch(commit_sha):
        return [], "Kein gültiger fester Commit hinterlegt."

    rel_dir = _clean_rel_dir(getattr(template, "template_path", "") or "")
    if rel_dir is None:
        return [], "Ungültiger Vorlagenpfad im Repository."

    repo_path = (getattr(template, "repo_path", "") or "").strip()
    if repo_path:
        local = _read_local_git_files(repo_path, rel_dir, commit_sha)
        if local is not None:
            return local

    git_url = (getattr(template, "git_url", "") or "").strip()
    if git_url:
        return _read_forgejo_files(git_url, rel_dir, commit_sha)

    return [], "Weder ein erreichbarer lokaler Repo-Pfad noch eine Forgejo-Git-URL sind für diese Vorlage verfügbar."


def build_design_template_section(task, *, existing_prompt: str = "") -> str:
    """Erstellt den lesenden Prompt-Abschnitt für Design Guide und freigegebene Umsetzungsvorlage."""
    from apps.projects.models_applications import ImplementationTemplate, task_application

    app = task_application(task)
    if app is None:
        return ""

    tpl = getattr(app, "implementation_template", None)
    approved_tpl = tpl if (tpl is not None and tpl.status == ImplementationTemplate.Status.APPROVED) else None
    guide = getattr(app, "design_guide", None) or (getattr(approved_tpl, "design_guide", None) if approved_tpl else None)
    if guide is None and approved_tpl is None:
        return ""

    lines = [
        SECTION_MARKER,
        f"Anwendung: {app.name} (Klick-Dummy-Profil: {app.dummy_profile})",
        "Hinweis: Design Guide und Umsetzungsvorlage sind NUR LESEND zu verwenden. "
        "Dateien im Vorlagen-Repository oder den festen Commit niemals verändern.",
    ]

    if guide is not None:
        lines.append(f"Design Guide: {guide.name}")
        if guide.penpot_ref:
            lines.append(f"Penpot-Verweis: {guide.penpot_ref}")
        if guide.tokens_version:
            lines.append(f"Token-Version: {guide.tokens_version}")
        if isinstance(guide.tokens_json, dict) and guide.tokens_json:
            serialized = json.dumps(guide.tokens_json, ensure_ascii=False, indent=2)
            truncated = len(serialized) > MAX_TOKENS_JSON_CHARS
            lines.append(
                "Design-Tokens (JSON-Export"
                + (f", gekürzt auf {MAX_TOKENS_JSON_CHARS} Zeichen" if truncated else "")
                + f"):\n```json\n{serialized[:MAX_TOKENS_JSON_CHARS]}\n```"
            )

    if approved_tpl is not None:
        lines.append(f"Umsetzungsvorlage (freigegeben): {approved_tpl.name}")
        if approved_tpl.technology:
            lines.append(f"Technologie / Profil: {approved_tpl.technology} ({approved_tpl.dummy_profile})")
        if approved_tpl.component_library:
            lines.append(f"Komponentenbibliothek: {approved_tpl.component_library}")
        if approved_tpl.git_url or approved_tpl.repo_path:
            lines.append(f"Vorlagen-Repository: {approved_tpl.git_url or approved_tpl.repo_path}")
        if approved_tpl.template_path:
            lines.append(f"Vorlagen-Ordner: {approved_tpl.template_path}")
        if approved_tpl.pinned_commit:
            lines.append(f"Fester Commit (nur lesend): {approved_tpl.pinned_commit}")

        tpl_skill_id = (approved_tpl.skill_id or "").strip()
        if tpl_skill_id and tpl_skill_id != "none":
            lines.append(f"Vorlagen-Skill: {tpl_skill_id}")
            skill_text = get_skill_instruction(tpl_skill_id)
            if skill_text and skill_text not in (existing_prompt or ""):
                lines.append(f"Skill-Anweisung ({tpl_skill_id}):\n{skill_text}")

        files, note = _read_template_files(approved_tpl)
        if files:
            lines.append(f"Vorlagen-Dateien am festen Commit {approved_tpl.pinned_commit} (nur lesend):")
            for path, content, truncated in files:
                suffix = " [gekürzt]" if truncated else ""
                lines.append(f"--- {path}{suffix} ---\n```\n{content}\n```")
        elif note:
            lines.append(f"Hinweis zu Vorlagen-Dateien: {note}")

    return "\n\n".join(lines)


def add_design_template_context(prompt: str, task) -> str:
    """Hängt Design Guide und freigegebene Umsetzungsvorlage am festen Commit lesend an (idempotent)."""
    if SECTION_MARKER in (prompt or ""):
        return prompt
    section = build_design_template_section(task, existing_prompt=prompt or "")
    return f"{prompt}\n\n{section}" if section else prompt
