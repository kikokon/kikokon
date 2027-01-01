"""
TW-418: Enduser-Änderungsbericht und Prozessdiagramm bleiben am Release.

- Beim Prod-Promote werden der Bericht (``release_notes_user``) und das Diagramm (``history_diagram``) gesichert:
  das von Hand gepflegte Diagramm oder sonst das automatische aus Tasks und Abhängigkeiten. Was schon da ist,
  wird nie ersetzt.
- Für ältere Releases erzeugt die KI beides nachträglich. Der Lauf geht im Hintergrund (KI-Läufe, Prompt-Historie);
  gespeichert wird nur, was fehlt, oder was ausdrücklich zum Überschreiben bestätigt wurde. Ein Bericht, der während
  des Laufs bearbeitet wurde, bleibt stehen.
"""
import hashlib
import logging
import re
from datetime import timedelta
from typing import Any, Dict, List

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.ai_assistant import maintenance
from apps.ai_assistant.models import AgentExecutionRun
from apps.tasks.models import Task, TaskLink

from .diagram_suggestion import (
    DESCRIPTION_CHARS, MAX_TASKS, QUEUE_GRACE, DiagramSuggestionError, _one_line, _timeout_minutes, extract_diagram,
)
from .models import ProjectRelease

logger = logging.getLogger(__name__)

MAX_REPORT_CHARS = 30000
_LABEL_STRIP = re.compile(r'["`<>{}\[\]|#;]')
_MARKDOWN_FENCE = re.compile(r"^```(?:markdown|md)[ \t]*\r?\n(.*?)\r?\n```[ \t]*$", re.DOTALL | re.IGNORECASE | re.MULTILINE)
_MERMAID_FENCE = re.compile(r"^```mermaid[ \t]*\r?\n(.*?)^```[ \t]*$", re.DOTALL | re.IGNORECASE | re.MULTILINE)
_ANY_FENCE = re.compile(r"```[a-zA-Z]*[ \t]*\r?\n.*?```", re.DOTALL)


class ReleaseArtifactsError(DiagramSuggestionError):
    pass


def _label(text: str) -> str:
    clean = re.sub(r"\s+", " ", _LABEL_STRIP.sub(" ", text or "")).strip()
    return clean if len(clean) <= 60 else f"{clean[:57]}…"


def _node(task: Task) -> str:
    return f"TW{task.task_number}" if task.task_number else ""


def build_release_diagram(release: ProjectRelease) -> str:
    """Wie das automatische Diagramm der Oberfläche (utils/releaseDiagram.ts): Task = Knoten, „blockiert“ = Pfeil."""
    tasks = list(release.tasks.order_by("task_number"))
    ids = {t.id for t in tasks}
    lines = ["flowchart LR"]
    outside: Dict[Any, Task] = {}
    edges = set()
    for t in tasks:
        if _node(t):
            lines.append(f'  {_node(t)}["{t.task_key or _node(t)}: {_label(t.title)}"]')
    links = TaskLink.objects.filter(Q(source_task_id__in=ids) | Q(target_task_id__in=ids), link_type="BLOCKS").select_related(
        "source_task", "target_task"
    )
    for link in links:
        src, dst = link.source_task, link.target_task
        if not _node(src) or not _node(dst):
            continue
        external = src.id not in ids or dst.id not in ids
        for other in (src, dst):
            if other.id not in ids:
                outside[other.id] = other
        edges.add(f"  {_node(src)} {'-.->' if external else '-->'} {_node(dst)}")
    for t in outside.values():
        lines.append(f'  {_node(t)}(["{t.task_key}: {_label(t.title)} (anderes Release)"])')
    lines.extend(sorted(edges))
    if len(lines) == 1:
        lines.append('  LEER["Diesem Release sind keine Tasks zugeordnet"]')
    return "\n".join(lines)


def capture_on_promote(release_pk) -> None:
    """Sichert Bericht und Diagramm beim Prod-Promote. Fehler hier dürfen den Promote nie verhindern."""
    try:
        release = ProjectRelease.objects.filter(pk=release_pk).first()
        if release is None or release.history_captured_at is not None:
            return
        from .services_release import build_user_release_notes_draft

        now = timezone.now()
        updates: Dict[str, Any] = {"history_captured_at": now}
        if not (release.history_diagram or "").strip():
            updates["history_diagram"] = (release.process_diagram or "").strip() or build_release_diagram(release)
        if not (release.release_notes_user or "").strip():
            updates["release_notes_user"] = build_user_release_notes_draft(release)
            updates["release_notes_updated_by"] = "Automatisch beim Promote"
            updates["release_notes_updated_at"] = now
        with transaction.atomic():  # eigener Savepoint: ein Fehler hier rollt den Promote nicht zurück
            ProjectRelease.objects.filter(pk=release_pk, history_captured_at__isnull=True).update(**updates)
    except Exception:  # noqa: BLE001 - der Rollout ist wichtiger als die Sicherung
        logger.exception("TW-418: Release-Artefakte für %s konnten beim Promote nicht gesichert werden", release_pk)


def _hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def build_prompt(release: ProjectRelease, tasks: List[Task]) -> str:
    ids = {t.id for t in tasks}
    links = TaskLink.objects.filter(link_type="BLOCKS", target_task_id__in=ids).select_related("source_task", "target_task")
    lines = []
    for t in tasks:
        description = _one_line(t.description, DESCRIPTION_CHARS)
        pr = f" | PR #{t.forgejo_pr_number}{' gemergt' if t.forgejo_pr_merged else ''}" if t.forgejo_pr_number else ""
        lines.append(
            f"- TW{t.task_number} | Status {t.status} | Kategorie {t.category} | {_one_line(t.title, 140)}{pr}"
            + (f" | {description}" if description else "")
        )
    order = [f"- TW{link.source_task.task_number} muss vor TW{link.target_task.task_number} fertig sein" for link in links]
    goal = _one_line(release.goal, 600)
    return "\n".join([
        "Du schreibst die Unterlagen zu einem bereits ausgelieferten Software-Release. Antworte auf Deutsch.",
        "",
        f"Release: {release.version or ''} {release.title or ''}".strip(),
        f"Anwendung/Projekt: {release.owner_name}",
        *([f"Ziel: {goal}"] if goal else []),
        "",
        "Enthaltene Tasks (Knoten-ID | Status | Kategorie | Titel | PR | Beschreibung):",
        *lines,
        "",
        "Bekannte Reihenfolge:",
        *(order or ["- keine hinterlegt"]),
        "",
        "Aufgabe 1: Ein leicht lesbarer Änderungsbericht für Endanwender (Markdown, ohne Fachjargon, ohne Task-Nummern,",
        "ohne Codeblöcke im Text). Gib ihn als genau einen Codeblock ```markdown ... ``` aus.",
        "Aufgabe 2: Der fachliche Ablauf des Releases als Mermaid-Flussdiagramm in genau einem Codeblock ```mermaid ... ```.",
        "Regeln für das Diagramm:",
        "- Beginne mit `flowchart LR`.",
        '- Verwende für jeden Task genau die Knoten-ID aus der Liste (z. B. TW12) mit kurzem Text: TW12["Datenmodell"].',
        "- Erfinde keine Task-Nummern. Start/Ende und Entscheidungen bekommen eigene IDs aus Großbuchstaben.",
        "- Keine `click`-Zeilen, keine Direktiven (`%%{...}%%`), kein HTML, keine Styles.",
        "Gib außer diesen beiden Codeblöcken höchstens zwei Sätze aus.",
    ])


def extract_report(text: str) -> str:
    raw = (text or "").replace("\r\n", "\n")
    match = _MARKDOWN_FENCE.search(raw)
    report = match.group(1) if match else _ANY_FENCE.sub("", raw)
    report = report.strip()
    if not report:
        raise ReleaseArtifactsError("Die Antwort der KI enthält keinen Änderungsbericht.", 502)
    if re.search(r"<\s*(script|iframe|object|embed)\b", report, re.IGNORECASE):
        raise ReleaseArtifactsError("Der Bericht der KI enthält HTML und wird deshalb nicht übernommen.", 502)
    return report[:MAX_REPORT_CHARS]


def has_artifacts(release: ProjectRelease) -> bool:
    return bool((release.release_notes_user or "").strip() and (release.history_diagram or "").strip())


def _status(state: Dict[str, Any]) -> str:
    if not state.get("run_id"):
        return "NONE"
    return state.get("status") or "RUNNING"


def stored_status(release: ProjectRelease) -> str:
    """Stand ohne Auswertung des Laufs (für Listen; die Detailansicht fragt `view` ab)."""
    return _status(dict(release.history_generation or {}))


def start(release: ProjectRelease, actor: str = "", overwrite: bool = False) -> Dict[str, Any]:
    """Reiht den KI-Lauf ein und kehrt sofort zurück."""
    from apps.ai_assistant.router import start_background_cli_run
    from apps.ai_assistant.worker_service import WorkerService

    if getattr(release.project, "is_paused", False):
        raise ReleaseArtifactsError("Das Projekt ist pausiert (Not-Aus). Keine KI-Verarbeitung.", 423)
    if view(release)["status"] == "RUNNING":
        raise ReleaseArtifactsError("Für dieses Release läuft bereits eine KI-Erzeugung.", 409)
    if has_artifacts(release) and not overwrite:
        raise ReleaseArtifactsError(
            "Bericht und Diagramm sind schon vorhanden. Zum Ersetzen bitte das Überschreiben ausdrücklich bestätigen.", 409,
        )
    tasks = list(release.tasks.order_by("task_number")[:MAX_TASKS])
    if not tasks:
        raise ReleaseArtifactsError("Diesem Release sind keine Tasks zugeordnet; daraus lässt sich nichts erzeugen.", 400)
    profile, adapter, error = WorkerService().resolve_cli_profile("default", "ANALYSIS")
    if error:
        raise ReleaseArtifactsError(error, 409)
    timeout_minutes = _timeout_minutes()
    run = start_background_cli_run(
        task=None,
        cli=str((profile or {}).get("id") or adapter),
        prompt=build_prompt(release, tasks),
        timeout_sec=timeout_minutes * 60,
        auto_wake=True,
        use_repo_context=False,
        use_isolated_worktree=False,
        cwd=None,
        repo_override=None,
        actor=actor or "Release-Historie",
        skill="none",
        title=f"Änderungsbericht & Prozessdiagramm: Release {release.version or release.title}"[:255],
        project_id=release.project_id,
        read_only_refinement=True,
    )
    release.history_generation = {
        "run_id": str(run.id),
        "started_at": timezone.now().isoformat(),
        "actor": actor,
        "overwrite": bool(overwrite),
        "timeout_minutes": timeout_minutes,
        "notes_hash": _hash(release.release_notes_user),
        "diagram_hash": _hash(release.history_diagram),
    }
    release.save(update_fields=["history_generation", "updated_at"])
    return view(release)


def _may_replace(current: str, start_hash: str, overwrite: bool) -> bool:
    if not (current or "").strip():
        return True
    # Nur mit Bestätigung, und nur, wenn seit dem Start niemand etwas geändert hat
    return overwrite and _hash(current) == start_hash


def _apply(release: ProjectRelease, state: Dict[str, Any], summary: str, model: str) -> Dict[str, Any]:
    try:
        mermaid = _MERMAID_FENCE.search((summary or "").replace("\r\n", "\n"))
        diagram = extract_diagram(mermaid.group(1) if mermaid else summary)
        report = extract_report(summary)
    except DiagramSuggestionError as exc:
        return _finish(release, state, status="FAILED", error=str(exc), model=model)
    with transaction.atomic():
        locked = ProjectRelease.objects.select_for_update().get(pk=release.pk)
        if (locked.history_generation or {}).get("run_id") != state.get("run_id"):
            return dict(locked.history_generation or {})
        overwrite = bool(state.get("overwrite"))
        now = timezone.now()
        kept = []
        fields = ["history_generation", "updated_at"]
        if _may_replace(locked.release_notes_user, state.get("notes_hash", ""), overwrite):
            locked.release_notes_user = report
            locked.release_notes_updated_by = f"KI ({state['actor']})" if state.get("actor") else "KI"
            locked.release_notes_updated_at = now
            fields += ["release_notes_user", "release_notes_updated_by", "release_notes_updated_at"]
        else:
            kept.append("Bericht")
        if _may_replace(locked.history_diagram, state.get("diagram_hash", ""), overwrite):
            locked.history_diagram = diagram
            fields.append("history_diagram")
        else:
            kept.append("Diagramm")
        state = {**state, "status": "DONE", "model": model, "kept": kept, "finished_at": now.isoformat()}
        locked.history_generation = state
        locked.save(update_fields=fields)
    release.refresh_from_db()
    return state


def _finish(release: ProjectRelease, state: Dict[str, Any], **result) -> Dict[str, Any]:
    state = {**state, **result, "finished_at": timezone.now().isoformat()}
    ProjectRelease.objects.filter(pk=release.pk, history_generation__run_id=state.get("run_id")).update(history_generation=state)
    release.history_generation = state
    return state


def view(release: ProjectRelease) -> Dict[str, Any]:
    """Stand der KI-Erzeugung. Ein fertiger Lauf wird hier gespeichert; ein verwaister gilt nach einer Frist als gescheitert."""
    state = dict(release.history_generation or {})
    if state.get("run_id") and not state.get("status"):
        run = AgentExecutionRun.objects.filter(id=state["run_id"]).first()
        started = parse_datetime(state.get("started_at") or "")
        limit = timedelta(minutes=int(state.get("timeout_minutes") or 10)) + QUEUE_GRACE
        if run is None:
            state = _finish(release, state, status="FAILED", error="Den KI-Lauf zu dieser Erzeugung gibt es nicht mehr.")
        elif run.status in ("SUCCESS", "WARNING"):
            state = _apply(release, state, run.summary, run.model_name)
        elif run.status == "FAILED":
            state = _finish(release, state, status="FAILED", error=_one_line(run.summary, 500) or "Der KI-Lauf ist fehlgeschlagen.")
        elif not started or timezone.now() - maintenance.effective_since(started) > limit:
            state = _finish(
                release, state, status="FAILED",
                error="Der KI-Lauf wurde unterbrochen (Server-Neustart?). Bitte erneut erzeugen.",
            )
        else:
            state = {**state, "phase": run.phase or ""}
    return {
        "status": _status(state),
        "error": state.get("error") or "",
        "run_id": state.get("run_id"),
        "model": state.get("model") or "",
        "phase": state.get("phase") or "",
        "actor": state.get("actor") or "",
        "started_at": state.get("started_at"),
        "overwrite": bool(state.get("overwrite")),
        "kept": state.get("kept") or [],
    }
