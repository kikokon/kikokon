"""
TW-479: Öffentliche Roadmap (ROADMAP.md) aus freigegebenen Tasks und Releases.

Regeln:
- Nur Anwendungen mit `Application.public_roadmap` zählen. Tasks und Releases anderer Anwendungen sind
  ausgeschlossen, auch wenn sie als öffentlich markiert wären.
- Ein Eintrag erscheint nur mit `is_public` und einer freigegebenen Kurzbeschreibung (`public_summary`).
- Je Eintrag nur öffentlicher Titel und Kurztext: keine Task-Nummern, keine Links, keine Story Points.
- Vor dem Schreiben prüft ein Filter jede Zeile auf private IPs, interne Hostnamen und Sperrwörter.
  Ein Treffer bricht ab und nennt die Stelle.
"""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

from django.conf import settings as django_settings
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.ai_assistant import maintenance
from apps.projects.models import Application, ProjectApplication, ProjectRelease, ProjectStage
from apps.tasks.models import Task

MAX_TITLE_CHARS = 200
MAX_SUMMARY_CHARS = 600
DESCRIPTION_CHARS = 2000
QUEUE_GRACE = timedelta(minutes=60)
HIDDEN_TASK_STATUSES = {"WONT_DO"}
STARTED_TASK_STATUSES = {"IN_PROGRESS", "REVIEW", "APPROVED", "DONE", "CLOSED"}

# Endungen, die nur in Heim- oder Firmennetzen vorkommen
INTERNAL_SUFFIXES = (
    "local", "lan", "home", "internal", "intranet", "intra", "corp", "localdomain", "home.arpa", "fritz.box",
)
# Interne Namen, die auch ohne weitere Labels vorkommen
INTERNAL_NAMES = ("localhost", "fritz.box")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
_INTERNAL_HOST = re.compile(
    r"(?<![\w.-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:"
    + "|".join(re.escape(s) for s in INTERNAL_SUFFIXES)
    + r")(?![\w-])",
    re.IGNORECASE,
)
_LOCALHOST = re.compile(
    r"(?<![\w.-])(?:" + "|".join(re.escape(n) for n in INTERNAL_NAMES) + r")(?![\w-])", re.IGNORECASE
)


class RoadmapError(Exception):
    def __init__(self, message: str, status: int = 400, findings: Optional[List["Finding"]] = None):
        super().__init__(message)
        self.status = status
        self.findings = findings or []


@dataclass
class Finding:
    line: int
    column: int
    match: str
    reason: str
    source: str = ""
    text: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def describe(self) -> str:
        where = f"Zeile {self.line}, Spalte {self.column}" if self.line else f"Spalte {self.column}"
        origin = f" ({self.source})" if self.source else ""
        return f"{where}{origin}: {self.reason} „{self.match}“"


# --- Filter ---------------------------------------------------------------------------------------------


def _host_of(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"//{raw}"
    try:
        return (urlsplit(raw).hostname or "").lower()
    except ValueError:
        return ""


def _own_github_hosts() -> List[str]:
    """Adressen einer eigenen GitHub-Instanz. Die öffentliche darf in der Roadmap stehen."""
    host = _host_of(getattr(django_settings, "GITHUB_API_BASE_URL", "") or "")
    return [] if host in ("", "api.github.com") else [host, host.removeprefix("api.")]


def _parse_words(raw: str) -> List[str]:
    words = []
    for line in (raw or "").replace(",", "\n").splitlines():
        word = line.strip()
        if word and not word.startswith("#"):
            words.append(word)
    return words


@dataclass
class FilterRules:
    hosts: List[str] = field(default_factory=list)
    words: List[str] = field(default_factory=list)

    @classmethod
    def load(cls) -> "FilterRules":
        """Interne Hostnamen aus der Konfiguration und Sperrwörter aus den Einstellungen und Anwendungen."""
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        hosts = {
            _host_of(getattr(django_settings, "FORGEJO_BASE_URL", "") or ""),
            *_own_github_hosts(),
            _host_of(getattr(django_settings, "REGISTRY_BASE_URL", "") or ""),
            _host_of(cfg.worker_host or ""),
            _host_of(cfg.litellm_base_url or ""),
        }
        hosts.update(_host_of(h) for h in getattr(django_settings, "DEPLOY_ALLOWED_HOSTS", []) or [])
        for target_url, webhook_url in ProjectStage.objects.values_list("target_url", "portainer_webhook_url"):
            hosts.update({_host_of(target_url), _host_of(webhook_url)})
        words = _parse_words(cfg.public_roadmap_blocklist)
        # Namen nicht freigegebener Anwendungen (z. B. Kundenanwendungen) sind immer gesperrt
        words += list(Application.objects.filter(public_roadmap=False).values_list("name", flat=True))
        clean_hosts = sorted({h for h in hosts if h and not _is_ip(h)}, key=len, reverse=True)
        clean_words = sorted({w for w in words if w.strip()}, key=len, reverse=True)
        return cls(hosts=clean_hosts, words=clean_words)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip("[]"))
        return True
    except ValueError:
        return False


def _is_internal_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified


def _word_pattern(word: str) -> re.Pattern:
    return re.compile(r"(?<![\w])" + re.escape(word) + r"(?![\w])", re.IGNORECASE)


def scan_line(text: str, rules: FilterRules) -> List[Tuple[int, str, str]]:
    """Treffer einer Zeile als (Spalte ab 1, Fundstelle, Grund)."""
    hits: List[Tuple[int, str, str]] = []
    for m in _IPV4.finditer(text):
        if _is_internal_ip(m.group(0)):
            hits.append((m.start() + 1, m.group(0), "Private IP-Adresse"))
    for m in _IPV6.finditer(text):
        if m.group(0).count(":") >= 2 and _is_internal_ip(m.group(0)):
            hits.append((m.start() + 1, m.group(0), "Private IP-Adresse"))
    for m in _INTERNAL_HOST.finditer(text):
        hits.append((m.start() + 1, m.group(0), "Interner Hostname"))
    for m in _LOCALHOST.finditer(text):
        hits.append((m.start() + 1, m.group(0), "Interner Hostname"))
    lowered = text.lower()
    for host in rules.hosts:
        for m in _word_pattern(host).finditer(lowered):
            hits.append((m.start() + 1, text[m.start():m.end()], "Interner Hostname"))
    for word in rules.words:
        for m in _word_pattern(word).finditer(text):
            hits.append((m.start() + 1, m.group(0), "Sperrwort"))
    unique = {(col, match.lower()): (col, match, reason) for col, match, reason in hits}
    return sorted(unique.values())


def scan_text(text: str, rules: Optional[FilterRules] = None, source: str = "") -> List[Finding]:
    rules = rules or FilterRules.load()
    findings = []
    for number, line in enumerate((text or "").splitlines() or [""], start=1):
        for column, match, reason in scan_line(line, rules):
            findings.append(Finding(line=number, column=column, match=match, reason=reason, source=source, text=line))
    return findings


# --- Zuordnung zur Anwendung ----------------------------------------------------------------------------


def target_application(obj) -> Optional[Application]:
    """Anwendung eines Tasks oder Releases (eigene, sonst Release-, sonst Hauptanwendung des Projekts)."""
    if isinstance(obj, Task):
        if obj.application_id:
            return obj.application
        if obj.release_id and obj.release and obj.release.application_id:
            return obj.release.application
    elif obj.application_id:
        return obj.application
    return obj.project.primary_application if obj.project_id and obj.project else None


def is_roadmap_enabled(obj) -> bool:
    app = target_application(obj)
    return bool(app and app.public_roadmap)


def _scope(public_app_ids: List[Any]) -> Q:
    primary_projects = ProjectApplication.objects.filter(
        application_id__in=public_app_ids, is_primary=True
    ).values("project_id")
    return Q(application_id__in=public_app_ids) | Q(application__isnull=True, project_id__in=primary_projects)


def _approved(obj) -> bool:
    return bool(obj.is_public and (obj.public_summary or "").strip())


# --- Erzeugung ------------------------------------------------------------------------------------------


def _one_line(text: str, limit: int = 0) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    if limit and len(clean) > limit:
        clean = f"{clean[: limit - 1]}…"
    return clean


def _md(text: str, limit: int = 0) -> str:
    """Einzeilig und ohne HTML, Links oder Überschriften-Zeichen am Anfang."""
    clean = _one_line(text, limit).replace("<", "&lt;").replace(">", "&gt;")
    return clean.lstrip("#").strip()


def release_sort_key(rel: ProjectRelease) -> tuple:
    from apps.tasks.overlap import release_sort_key as key

    return key(rel)


def release_status(rel: ProjectRelease, tasks: Iterable[Task]) -> str:
    if rel.status == "DEPLOYED_PROD":
        when = rel.deployed_prod_at
        return f"Ausgeliefert am {timezone.localtime(when):%d.%m.%Y}" if when else "Ausgeliefert"
    if rel.status in ("READY", "DEPLOYED_TEST"):
        return "In Arbeit"
    if any(t.status in STARTED_TASK_STATUSES or t.forgejo_pr_merged for t in tasks):
        return "In Arbeit"
    return "Geplant"


def task_status(task: Task) -> str:
    if task.status in ("DONE", "CLOSED"):
        return "Ausgeliefert" if task.release_id and task.release.status == "DEPLOYED_PROD" else "Fertig"
    if task.status in STARTED_TASK_STATUSES or task.forgejo_pr_merged:
        return "In Arbeit"
    return "Geplant"


def _entry(task: Task, with_status: bool = False) -> str:
    title = _md(task.public_title or task.title, MAX_TITLE_CHARS)
    summary = _md(task.public_summary, MAX_SUMMARY_CHARS)
    status = f" _({task_status(task)})_" if with_status else ""
    return f"- **{title}**{status}: {summary}"


@dataclass
class RoadmapResult:
    markdown: str
    findings: List[Finding]
    release_count: int
    task_count: int

    @property
    def ok(self) -> bool:
        return not self.findings

    def as_dict(self) -> Dict[str, Any]:
        return {
            "markdown": self.markdown,
            "ok": self.ok,
            "findings": [f.as_dict() for f in self.findings],
            "release_count": self.release_count,
            "task_count": self.task_count,
        }


def build_roadmap(rules: Optional[FilterRules] = None) -> RoadmapResult:
    """Erzeugt ROADMAP.md und prüft jede Zeile. Schreibt nichts."""
    from apps.system_settings.models import SystemSettings
    from apps.tasks.plan_order import sort_release_tasks

    rules = rules or FilterRules.load()
    apps = list(Application.objects.filter(public_roadmap=True).order_by("name"))
    lines: List[Tuple[str, str]] = [("# Roadmap", ""), ("", "")]
    intro = (SystemSettings.get_solo().public_roadmap_intro or "").strip()
    if intro:
        lines += [(row, "Einleitung (Einstellungen)") for row in intro.splitlines()] + [("", "")]
    release_count = task_count = 0

    for app in apps:
        releases = sorted(ProjectRelease.objects.filter(_scope([app.pk])), key=release_sort_key)
        tasks = [
            t for t in Task.objects.filter(_scope([app.pk]), is_public=True)
            .exclude(status__in=HIDDEN_TASK_STATUSES)
            .select_related("release", "application", "project", "thread")
            if _approved(t) and (target_application(t) or app).pk == app.pk
        ]
        by_release: Dict[Any, List[Task]] = {}
        for t in tasks:
            by_release.setdefault(t.release_id, []).append(t)
        level = "##"
        if len(apps) > 1:
            lines += [(f"## {_md(app.name)}", f"Anwendung {app.name}"), ("", "")]
            level = "###"
        shown_releases = set()
        for rel in releases:
            if not _approved(rel):
                continue
            shown_releases.add(rel.pk)
            release_count += 1
            source = f"Release {rel.version}"
            heading = _md(rel.public_title, MAX_TITLE_CHARS)
            heading = f"{_md(rel.version)} – {heading}" if heading else _md(rel.version)
            all_tasks = list(rel.tasks.all())
            lines += [
                (f"{level} {heading}", source),
                ("", ""),
                (f"_Status: {release_status(rel, all_tasks)}_", source),
                ("", ""),
                (_md(rel.public_summary, MAX_SUMMARY_CHARS), source),
            ]
            entries = sort_release_tasks(by_release.get(rel.pk, []))
            if entries:
                lines.append(("", ""))
                for t in entries:
                    lines.append((_entry(t), f"Task {t.task_key}"))
                    task_count += 1
            lines.append(("", ""))
        rest = sorted(
            (t for t in tasks if t.release_id not in shown_releases),
            key=lambda t: (t.created_at, str(t.pk)),
        )
        if rest:
            lines += [(f"{level} Weitere Vorhaben", ""), ("", "")]
            for t in rest:
                lines.append((_entry(t, with_status=True), f"Task {t.task_key}"))
                task_count += 1
            lines.append(("", ""))

    if not release_count and not task_count:
        lines.append(("Derzeit sind keine Vorhaben veröffentlicht.", ""))
    while lines and not lines[-1][0]:
        lines.pop()

    findings: List[Finding] = []
    for number, (text, source) in enumerate(lines, start=1):
        for column, match, reason in scan_line(text, rules):
            findings.append(Finding(line=number, column=column, match=match, reason=reason, source=source, text=text))
    markdown = "\n".join(text for text, _ in lines) + "\n"
    return RoadmapResult(markdown=markdown, findings=findings, release_count=release_count, task_count=task_count)


def render_roadmap() -> str:
    """ROADMAP.md für den Export; bricht bei einem Filter-Treffer ab."""
    result = build_roadmap()
    if not result.ok:
        details = "; ".join(f.describe() for f in result.findings[:10])
        raise RoadmapError(f"ROADMAP.md enthält interne Angaben – {details}", 409, result.findings)
    return result.markdown


# --- Pflege der öffentlichen Felder ---------------------------------------------------------------------


def public_state(obj) -> Dict[str, Any]:
    app = target_application(obj)
    return {
        "enabled": bool(app and app.public_roadmap),
        "application_name": app.name if app else "",
        "is_public": bool(obj.is_public),
        "public_title": obj.public_title or "",
        "public_summary": obj.public_summary or "",
        "suggestion": suggestion_view(obj),
    }


def save_public_fields(obj, is_public: bool, public_title: str, public_summary: str) -> Dict[str, Any]:
    title = _one_line(public_title, 0)
    summary = (public_summary or "").strip()
    if not is_roadmap_enabled(obj) and (is_public or title or summary):
        raise RoadmapError("Die Anwendung ist nicht für die öffentliche Roadmap freigegeben.", 400)
    if len(title) > MAX_TITLE_CHARS:
        raise RoadmapError(f"Der öffentliche Titel darf höchstens {MAX_TITLE_CHARS} Zeichen haben.", 400)
    if len(summary) > MAX_SUMMARY_CHARS:
        raise RoadmapError(f"Die Kurzbeschreibung darf höchstens {MAX_SUMMARY_CHARS} Zeichen haben (1–3 Sätze).", 400)
    if is_public and not summary:
        raise RoadmapError("Ohne öffentliche Kurzbeschreibung kann der Eintrag nicht freigegeben werden.", 400)
    if is_public:
        rules = FilterRules.load()
        findings = scan_text(title, rules, "Öffentlicher Titel") + scan_text(summary, rules, "Kurzbeschreibung")
        if findings:
            details = "; ".join(f.describe() for f in findings[:5])
            raise RoadmapError(f"Der Text enthält interne Angaben – {details}", 400, findings)
    obj.is_public, obj.public_title, obj.public_summary = bool(is_public), title, summary
    type(obj).objects.filter(pk=obj.pk).update(
        is_public=obj.is_public, public_title=title, public_summary=summary, updated_at=timezone.now()
    )
    return public_state(obj)


# --- KI-Vorschlag (asynchron) ---------------------------------------------------------------------------


def _timeout_minutes() -> int:
    from apps.system_settings.models import SystemSettings

    return int(SystemSettings.get_solo().public_text_timeout_minutes or 10)


def _label(obj) -> str:
    if isinstance(obj, Task):
        return f"Task {obj.task_key}".strip()
    return f"Release {obj.version or obj.title}"


def build_prompt(obj) -> str:
    kind = "Aufgabe" if isinstance(obj, Task) else "Release"
    description = obj.description if isinstance(obj, Task) else "\n".join(
        x for x in (obj.goal, obj.release_notes_user) if x
    )
    return "\n".join([
        "Du schreibst einen Eintrag für die öffentliche Roadmap eines Open-Source-Projekts. Antworte auf Deutsch.",
        "",
        f"Art: {kind}",
        f"Interner Titel: {_one_line(obj.title, 255)}",
        "Interne Beschreibung:",
        (description or "")[:DESCRIPTION_CHARS] or "(keine)",
        "",
        "Aufgabe: Formuliere einen neutralen, öffentlichen Titel (höchstens 80 Zeichen) und eine Kurzbeschreibung "
        "mit 1 bis 3 Sätzen, die für Außenstehende verständlich sagt, was sich für Nutzer ändert.",
        "Regeln:",
        "- Keine IP-Adressen, Hostnamen, URLs, Pfade, Ports, Konten oder Zugangsdaten.",
        "- Keine Personen-, Firmen-, Kunden- oder Landesbezüge und keine Namen anderer Anwendungen.",
        "- Keine Task-Nummern, Ticket-Verweise, Story Points oder Termine.",
        "- Keine Interna zur Infrastruktur (Server, Geräte, Netzwerk).",
        'Gib genau ein JSON-Objekt aus: {"title": "…", "summary": "…"}',
    ])


def extract_suggestion(text: str) -> Tuple[str, str]:
    raw = text or ""
    for m in re.finditer(r"\{.*?\}", raw, re.DOTALL):
        try:
            data = json.loads(m.group(0))
        except ValueError:
            continue
        if isinstance(data, dict) and str(data.get("summary") or "").strip():
            return _one_line(str(data.get("title") or ""), MAX_TITLE_CHARS), _one_line(
                str(data["summary"]), MAX_SUMMARY_CHARS
            )
    raise RoadmapError("Die Antwort der KI enthält keinen verwertbaren Vorschlag.", 502)


def start_suggestion(obj, actor: str = "") -> Dict[str, Any]:
    from apps.ai_assistant.router import start_background_cli_run
    from apps.ai_assistant.worker_service import WorkerService

    if not is_roadmap_enabled(obj):
        raise RoadmapError("Die Anwendung ist nicht für die öffentliche Roadmap freigegeben.", 400)
    if getattr(obj, "is_paused", False) or getattr(obj.project, "is_paused", False):
        raise RoadmapError("Task oder Projekt ist pausiert (Not-Aus). Keine KI-Verarbeitung.", 423)
    if suggestion_view(obj)["status"] == "RUNNING":
        raise RoadmapError("Für diesen Eintrag läuft bereits ein Vorschlag.", 409)
    profile, adapter, error = WorkerService().resolve_cli_profile("default", "ANALYSIS")
    if error:
        raise RoadmapError(error, 409)
    timeout_minutes = _timeout_minutes()
    run = start_background_cli_run(
        task=None,
        cli=str((profile or {}).get("id") or adapter),
        prompt=build_prompt(obj),
        timeout_sec=timeout_minutes * 60,
        auto_wake=True,
        use_repo_context=False,
        use_isolated_worktree=False,
        cwd=None,
        repo_override=None,
        actor=actor or "Roadmap",
        skill="none",
        title=f"Öffentlicher Text: {_label(obj)}"[:255],
        project_id=obj.project_id,
        read_only_refinement=True,
    )
    obj.public_suggestion = {
        "run_id": str(run.id),
        "started_at": timezone.now().isoformat(),
        "actor": actor,
        "timeout_minutes": timeout_minutes,
    }
    type(obj).objects.filter(pk=obj.pk).update(public_suggestion=obj.public_suggestion)
    return suggestion_view(obj)


def _finish(obj, state: Dict[str, Any], **result) -> Dict[str, Any]:
    state = {**state, **result, "finished_at": timezone.now().isoformat()}
    type(obj).objects.filter(pk=obj.pk, public_suggestion__run_id=state.get("run_id")).update(public_suggestion=state)
    obj.public_suggestion = state
    return state


def suggestion_view(obj) -> Dict[str, Any]:
    """Stand des Vorschlags; ein fertiger Lauf wird ausgewertet, ein verwaister gilt nach einer Frist als gescheitert."""
    from apps.ai_assistant.models import AgentExecutionRun

    state = dict(obj.public_suggestion or {})
    if not state.get("run_id"):
        return {"status": "NONE", "title": "", "summary": "", "error": "", "findings": []}
    if not state.get("status"):
        run = AgentExecutionRun.objects.filter(id=state["run_id"]).first()
        started = parse_datetime(state.get("started_at") or "")
        limit = timedelta(minutes=int(state.get("timeout_minutes") or 10)) + QUEUE_GRACE
        if run is None:
            state = _finish(obj, state, status="FAILED", error="Den KI-Lauf zu diesem Vorschlag gibt es nicht mehr.")
        elif run.status in ("SUCCESS", "WARNING"):
            try:
                title, summary = extract_suggestion(run.summary)
                state = _finish(obj, state, status="DONE", title=title, summary=summary, model=run.model_name)
            except RoadmapError as exc:
                state = _finish(obj, state, status="FAILED", error=str(exc), model=run.model_name)
        elif run.status == "FAILED":
            state = _finish(obj, state, status="FAILED", error=_one_line(run.summary, 500) or "Der KI-Lauf ist fehlgeschlagen.")
        elif not started or timezone.now() - maintenance.effective_since(started) > limit:
            state = _finish(
                obj, state, status="FAILED",
                error="Der KI-Lauf wurde unterbrochen (Server-Neustart?). Bitte den Vorschlag erneut anfordern.",
            )
        else:
            state = {**state, "status": "RUNNING", "phase": run.phase or ""}
    findings: List[Dict[str, Any]] = []
    if state.get("status") == "DONE":
        rules = FilterRules.load()
        findings = [
            f.as_dict()
            for f in scan_text(state.get("title") or "", rules, "Öffentlicher Titel")
            + scan_text(state.get("summary") or "", rules, "Kurzbeschreibung")
        ]
    return {
        "status": state.get("status") or "RUNNING",
        "title": state.get("title") or "",
        "summary": state.get("summary") or "",
        "error": state.get("error") or "",
        "findings": findings,
        "run_id": state.get("run_id"),
        "model": state.get("model") or "",
        "phase": state.get("phase") or "",
        "actor": state.get("actor") or "",
        "started_at": state.get("started_at"),
    }


def discard_suggestion(obj) -> Dict[str, Any]:
    obj.public_suggestion = {}
    type(obj).objects.filter(pk=obj.pk).update(public_suggestion={})
    return suggestion_view(obj)
