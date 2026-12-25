"""
TW-510: Entwurf für die Themen-Roadmap `docs/ROADMAP.md` (englisch) und `docs/ROADMAP.de.md` (deutsch).

Quellen: offene Releases (Jetzt), Backlog-Themen (Als Nächstes / Später) und offene Konzept-Threads
(Ideen und Konzepte) eines Projekts.

Regeln:
- Verwendet werden nur Titel (bzw. der öffentliche Titel eines Tasks oder Releases) und das Feld
  „Öffentliche Kurzbeschreibung“. Beschreibungen, Ziele, Änderungsberichte, Task-Schlüssel und
  Versionsnummern gehen nie in den Entwurf.
- Jede Zeile läuft durch denselben Filter wie die öffentliche Roadmap aus TW-479. Ein Treffer
  verhindert Schreiben und Pull-Request.
- Der Entwurf wird nur vorgeschlagen (Datei, Vorschau oder Pull-Request auf einem eigenen Zweig).
  Prüfen, übersetzen und mergen bleibt Sache eines Menschen; gemergt wird hier nie.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import requests
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from config.outbound_http import credentialed_request

from .models import Project, ProjectRelease, ProjectThread
from .models_applications import ProjectApplication, resolve_repo
from .roadmap import MAX_SUMMARY_CHARS, MAX_TITLE_CHARS, FilterRules, Finding, RoadmapError, _md, release_sort_key, scan_line

EN_PATH = "docs/ROADMAP.md"
DE_PATH = "docs/ROADMAP.de.md"
BASE_BRANCH = "main"
CLOSED_TASK_STATUSES = {"DONE", "CLOSED", "WONT_DO"}
CLOSED_THREAD_STATUSES = {"COMPLETED", "ARCHIVED"}
URGENT = {"HIGH", "CRITICAL"}
PRIORITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}

SECTIONS = ("now", "next", "later", "ideas")
TEXT = {
    "en": {
        "header": [
            "# Roadmap",
            "",
            "**Last updated:** {date}",
            "",
            "> This roadmap describes intentions, not commitments. Topics, order and scope may change at any time.",
            "",
            "Deutsche Fassung: [ROADMAP.de.md](ROADMAP.de.md)",
        ],
        "now": ("Now", "Releases currently in progress."),
        "next": ("Next", "Topics planned after the current releases."),
        "later": ("Later", "Topics in the backlog without a fixed slot yet."),
        "ideas": ("Ideas / Concepts", "Concepts being explored; whether and how they are built is still open."),
        "empty": "_Nothing planned at the moment._",
    },
    "de": {
        "header": [
            "# Roadmap",
            "",
            "**Stand:** {date}",
            "",
            "> Diese Roadmap beschreibt Absichten, keine Zusagen. Themen, Reihenfolge und Umfang können sich jederzeit ändern.",
            "",
            "English version: [ROADMAP.md](ROADMAP.md)",
        ],
        "now": ("Jetzt", "Releases, an denen gerade gearbeitet wird."),
        "next": ("Als Nächstes", "Themen, die nach den laufenden Releases geplant sind."),
        "later": ("Später", "Themen im Backlog, noch ohne festen Platz."),
        "ideas": ("Ideen und Konzepte", "Konzepte in Ausarbeitung; ob und wie sie umgesetzt werden, ist offen."),
        "empty": "_Derzeit nichts geplant._",
    },
}


@dataclass
class Item:
    title: str
    summary: str
    source: str

    def line(self) -> str:
        title = _md(self.title, MAX_TITLE_CHARS)
        summary = _md(self.summary, MAX_SUMMARY_CHARS)
        return f"- **{title}**: {summary}" if summary else f"- **{title}**"


@dataclass
class Draft:
    files: Dict[str, str]
    findings: List[Finding] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.findings

    def as_dict(self) -> Dict[str, Any]:
        return {
            "files": self.files,
            "ok": self.ok,
            "findings": [f.as_dict() for f in self.findings],
            "counts": self.counts,
        }


def _thread_sort_key(th: ProjectThread) -> Tuple:
    position = th.position if th.position is not None else 10**9
    return (PRIORITY_ORDER.get(th.priority, 9), position, th.title.lower())


def _release_scope(project: Project) -> Q:
    app_ids = ProjectApplication.objects.filter(project=project).values("application_id")
    return Q(project=project) | Q(project__isnull=True, application_id__in=app_ids)


def collect_items(project: Project) -> Dict[str, List[Item]]:
    """Ordnet offene Releases, Backlog-Themen und Konzepte den vier Abschnitten zu."""
    sections: Dict[str, List[Item]] = {key: [] for key in SECTIONS}

    releases = [
        rel for rel in ProjectRelease.objects.filter(_release_scope(project)).exclude(status="DEPLOYED_PROD")
        if rel.tasks.exists()
    ]
    for rel in sorted(releases, key=release_sort_key):
        sections["now"].append(Item(rel.public_title or rel.title, rel.public_summary, f"Release {rel.version}"))

    tasks = list(
        project.tasks.exclude(status__in=CLOSED_TASK_STATUSES)
        .filter(Q(release__isnull=True) | Q(release__status="DEPLOYED_PROD"))
        .select_related("thread")
    )
    threads = list(project.threads.exclude(status__in=CLOSED_THREAD_STATUSES))
    has_tasks = set(project.tasks.exclude(thread__isnull=True).values_list("thread_id", flat=True).distinct())
    backlog_by_thread: Dict[Any, List[Any]] = {}
    for task in tasks:
        backlog_by_thread.setdefault(task.thread_id, []).append(task)

    topics: List[Tuple[Tuple, str, Item]] = []
    feature_ids = set()
    for th in threads:
        if th.thread_kind == "CONCEPT":
            continue
        # Thema, solange Backlog-Arbeit offen ist oder noch keine Tasks abgeleitet sind
        if th.id in backlog_by_thread or th.id not in has_tasks:
            feature_ids.add(th.id)
            target = "next" if th.priority in URGENT else "later"
            topics.append((_thread_sort_key(th), target, Item(th.title, th.public_summary, f"Thread {th.thread_key}")))
    for task in tasks:
        if task.thread_id in feature_ids:
            continue
        target = "next" if task.priority in URGENT else "later"
        key = (PRIORITY_ORDER.get(task.priority, 9), 10**9, (task.public_title or task.title).lower())
        topics.append((key, target, Item(task.public_title or task.title, task.public_summary, f"Task {task.task_key}")))
    for _key, target, item in sorted(topics, key=lambda row: row[0]):
        sections[target].append(item)

    concepts = sorted(
        (th for th in threads if th.thread_kind == "CONCEPT"),
        key=lambda th: (th.position if th.position is not None else 10**9, th.created_at),
    )
    for th in concepts:
        sections["ideas"].append(Item(th.title, th.public_summary, f"Konzept {th.thread_key}"))
    return sections


def _render(lang: str, sections: Dict[str, List[Item]], today: date) -> List[Tuple[str, str]]:
    text = TEXT[lang]
    lines: List[Tuple[str, str]] = [(row.format(date=today.isoformat()), "") for row in text["header"]]
    for key in SECTIONS:
        heading, intro = text[key]
        lines += [("", ""), (f"## {heading}", ""), ("", ""), (intro, ""), ("", "")]
        items = sections[key]
        if not items:
            lines.append((text["empty"], ""))
        for item in items:
            lines.append((item.line(), item.source))
    return lines


def build_draft(project: Project, today: Optional[date] = None, rules: Optional[FilterRules] = None) -> Draft:
    """Erzeugt beide Sprachfassungen und prüft jede Zeile. Schreibt nichts."""
    today = today or timezone.localdate()
    rules = rules or FilterRules.load()
    sections = collect_items(project)
    files: Dict[str, str] = {}
    findings: List[Finding] = []
    for lang, path in (("en", EN_PATH), ("de", DE_PATH)):
        lines = _render(lang, sections, today)
        files[path] = "\n".join(row for row, _ in lines) + "\n"
        if lang == "en":  # Einträge sind in beiden Fassungen gleich; Treffer nur einmal melden
            for number, (row, source) in enumerate(lines, start=1):
                for column, match, reason in scan_line(row, rules):
                    findings.append(Finding(line=number, column=column, match=match, reason=reason, source=source, text=row))
    counts = {key: len(items) for key, items in sections.items()}
    return Draft(files=files, findings=findings, counts=counts)


def require_clean(draft: Draft) -> None:
    if not draft.ok:
        details = "; ".join(f.describe() for f in draft.findings[:10])
        raise RoadmapError(f"Der Roadmap-Entwurf enthält interne Angaben – {details}", 409, draft.findings)


# --- Vorschlag als Pull-Request ----------------------------------------------------------------------------


def _api(project: Project) -> Tuple[str, Dict[str, str]]:
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    token = (getattr(settings, "FORGEJO_API_TOKEN", "") or "").strip()
    if not token:
        raise RoadmapError("FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.", 409)
    git_url, _ = resolve_repo(project=project)
    try:
        base_url, owner, repo = parse_forgejo_repo(git_url)
    except ForgejoSyncError as exc:
        raise RoadmapError(str(exc), 409) from exc
    return f"{base_url}/api/v1/repos/{owner}/{repo}", {"Authorization": f"token {token}", "Content-Type": "application/json"}


def _call(method, url: str, headers: Dict[str, str], **kwargs) -> requests.Response:
    try:
        return credentialed_request(method, url, headers=headers, timeout=20, **kwargs)
    except (requests.RequestException, ValueError) as exc:
        raise RoadmapError(f"Forgejo ist nicht erreichbar: {exc}", 502) from exc


def _existing_sha(api: str, headers: Dict[str, str], path: str) -> str:
    resp = _call(requests.get, f"{api}/contents/{quote(path)}", headers, params={"ref": BASE_BRANCH})
    if resp.status_code == 404:
        return ""
    if resp.status_code != 200:
        raise RoadmapError(f"Forgejo-API Fehler ({resp.status_code}) beim Lesen von {path}.", 502)
    try:
        return str(resp.json().get("sha") or "")
    except (ValueError, AttributeError) as exc:
        raise RoadmapError("Forgejo lieferte keine lesbare Antwort zur Datei.", 502) from exc


def propose_pull_request(project: Project, today: Optional[date] = None, actor: str = "") -> Dict[str, Any]:
    """Legt einen eigenen Zweig mit dem Entwurf an und öffnet einen Pull-Request nach main. Mergt nie."""
    draft = build_draft(project, today=today)
    require_clean(draft)
    api, headers = _api(project)
    stamp = timezone.localtime()
    branch = f"roadmap-entwurf-{stamp:%Y%m%d-%H%M%S}"
    files = []
    for path, content in draft.files.items():
        sha = _existing_sha(api, headers, path)
        entry = {
            "operation": "update" if sha else "create",
            "path": path,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        }
        if sha:
            entry["sha"] = sha
        files.append(entry)
    message = "docs: Roadmap-Entwurf aus KIKokon"
    resp = _call(requests.post, f"{api}/contents", headers, json={
        "branch": BASE_BRANCH, "new_branch": branch, "message": message, "files": files,
    })
    if resp.status_code not in (200, 201):
        raise RoadmapError(f"Der Entwurf konnte nicht committet werden ({resp.status_code}): {resp.text[:200]}", 502)
    by = f" von {actor}" if actor else ""
    body = (
        f"Entwurf der Roadmap, erzeugt{by} aus offenen Releases, Backlog-Themen und Konzept-Threads.\n\n"
        "Verwendet wurden nur Titel und öffentliche Kurzbeschreibungen. Bitte vor dem Mergen prüfen, "
        "Themen zusammenfassen, die englische Fassung übersetzen und Nutzen-Sätze ergänzen.\n\n"
        f"Einträge: {draft.counts}"
    )
    resp = _call(requests.post, f"{api}/pulls", headers, json={
        "head": branch, "base": BASE_BRANCH, "title": f"Roadmap-Entwurf {stamp:%Y-%m-%d}", "body": body,
    })
    if resp.status_code not in (200, 201):
        raise RoadmapError(f"Der Pull-Request konnte nicht angelegt werden ({resp.status_code}): {resp.text[:200]}", 502)
    try:
        data = resp.json()
    except ValueError:
        data = {}
    return {"branch": branch, "number": data.get("number"), "url": data.get("html_url") or "", "counts": draft.counts}
