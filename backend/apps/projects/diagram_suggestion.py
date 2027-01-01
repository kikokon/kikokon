"""
TW-111 (Zusatz): Die KI schlägt ein Prozessdiagramm für ein Release vor.

Der Vorschlag ist nur Text. Er läuft als gewöhnlicher KI-Lauf im Hintergrund (erscheint unter „KI-Läufe“ und
in der Prompt-Historie), wird hier geprüft und am Release nur vorgemerkt. Ins Diagramm kommt er erst, wenn ein
Mensch ihn in der Oberfläche übernimmt; gezeichnet wird er dort im strengen Modus mit gefiltertem SVG.
"""
import re
from datetime import timedelta
from typing import Any, Dict, List

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.ai_assistant import maintenance
from apps.ai_assistant.models import AgentExecutionRun
from apps.tasks.models import Task, TaskLink

# So viele Tasks und so viele Zeichen je Beschreibung gehen höchstens in den Prompt
MAX_TASKS = 80
DESCRIPTION_CHARS = 300
MAX_DIAGRAM_CHARS = 20000
# Wartezeit in der Warteschlange obendrauf, bevor ein Lauf ohne Lebenszeichen als abgebrochen gilt
QUEUE_GRACE = timedelta(minutes=60)

_FENCE = re.compile(r"```(?:mermaid)?[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)
_START = re.compile(r"^\s*(flowchart|graph)\s+(TB|TD|BT|LR|RL)\b", re.IGNORECASE)
# Zeilen, die im Diagramm etwas auslösen oder umkonfigurieren würden
_FORBIDDEN_LINE = re.compile(r"^\s*(click|href|callback)\b|%%\s*\{", re.IGNORECASE)


class DiagramSuggestionError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _timeout_minutes() -> int:
    from apps.system_settings.models import SystemSettings

    return int(SystemSettings.get_solo().diagram_suggestion_timeout_minutes or 10)


def _one_line(text: str, limit: int) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def release_tasks(release) -> List[Task]:
    return list(release.tasks.order_by("task_number")[:MAX_TASKS])


def build_prompt(release, tasks: List[Task]) -> str:
    ids = {t.id for t in tasks}
    links = TaskLink.objects.filter(link_type="BLOCKS", target_task_id__in=ids).select_related("source_task", "target_task")
    lines = []
    for t in tasks:
        description = _one_line(t.description, DESCRIPTION_CHARS)
        lines.append(f"- TW{t.task_number} | Status {t.status} | {_one_line(t.title, 140)}" + (f" | {description}" if description else ""))
    order = []
    for link in links:
        outside = "" if link.source_task_id in ids else " (liegt außerhalb dieses Releases)"
        order.append(f"- TW{link.source_task.task_number} muss vor TW{link.target_task.task_number} fertig sein{outside}")
    goal = _one_line(getattr(release, "goal", ""), 600)
    return "\n".join([
        "Du entwirfst ein Prozessdiagramm für ein Software-Release. Antworte auf Deutsch.",
        "",
        f"Release: {release.version or ''} {release.title or ''}".strip(),
        *( [f"Ziel: {goal}"] if goal else [] ),
        "",
        "Tasks des Releases (Knoten-ID | Status | Titel | Beschreibung):",
        *lines,
        "",
        "Bekannte Reihenfolge:",
        *(order or ["- keine hinterlegt"]),
        "",
        "Aufgabe: Zeichne den fachlichen Ablauf dieses Releases als Mermaid-Flussdiagramm.",
        "Regeln:",
        "- Beginne mit `flowchart LR`.",
        "- Verwende für jeden Task genau die Knoten-ID aus der Liste (z. B. TW12, ohne Bindestrich) und einen kurzen Text in "
        'eckigen Klammern und Anführungszeichen: TW12["Datenmodell"]. Erfinde keine Task-Nummern.',
        "- Die bekannte Reihenfolge muss als Pfeil vorkommen. Ergänze sinnvolle Schritte, Entscheidungen (Raute) und "
        "Start/Ende mit eigenen IDs aus Großbuchstaben, z. B. START, PRUEFUNG.",
        "- Keine `click`-Zeilen, keine Direktiven (`%%{...}%%`), kein HTML, keine Styles, keine Subgraphen mit Leerzeichen im Namen.",
        "- Gib genau einen Codeblock ```mermaid ... ``` aus und danach höchstens drei Sätze zur Begründung.",
    ])


def extract_diagram(text: str) -> str:
    """Holt den Diagrammtext aus der Antwort und prüft ihn. Zeichnen und Filtern macht danach die Oberfläche."""
    raw = text or ""

    def clean(block: str) -> str:
        kept = []
        for line in block.replace("\r\n", "\n").split("\n"):
            if _FORBIDDEN_LINE.search(line) or line.strip().startswith("%%"):
                continue  # Klick-Aktionen, Direktiven und Kommentare gehören nicht in einen Vorschlag
            kept.append(re.sub(r"<br\s*/?>", " ", line, flags=re.IGNORECASE).rstrip())
        return "\n".join(kept).strip()

    candidates = [clean(m.group(1)) for m in _FENCE.finditer(raw)] or [clean(raw)]
    code = next((c for c in candidates if _START.match(c)), None)
    if code is None:
        raise DiagramSuggestionError("Die Antwort der KI enthält kein Flussdiagramm (flowchart).", 502)
    if "<" in code and re.search(r"<\s*/?\s*[a-zA-Z!]", code):
        raise DiagramSuggestionError("Der Vorschlag der KI enthält HTML und wird deshalb nicht angezeigt.", 502)
    if len(code) > MAX_DIAGRAM_CHARS:
        raise DiagramSuggestionError("Der Vorschlag der KI ist zu lang für ein Diagramm.", 502)
    if len(code.split("\n")) < 2:
        raise DiagramSuggestionError("Der Vorschlag der KI ist leer.", 502)
    return code


def explanation(text: str) -> str:
    """Die Begründung der KI neben dem Diagramm (ohne den Codeblock)."""
    return _one_line(_FENCE.sub(" ", text or ""), 600)


def start(release, project=None, actor: str = "") -> Dict[str, Any]:
    """Reiht den KI-Lauf ein und merkt ihn am Release. Kehrt sofort zurück."""
    from apps.ai_assistant.worker_service import WorkerService
    from apps.ai_assistant.router import start_background_cli_run

    if getattr(project, "is_paused", False) or getattr(release.project, "is_paused", False):
        raise DiagramSuggestionError("Das Projekt ist pausiert (Not-Aus). Keine KI-Verarbeitung.", 423)
    if view(release)["status"] == "RUNNING":
        raise DiagramSuggestionError("Für dieses Release läuft bereits ein Vorschlag.", 409)
    tasks = release_tasks(release)
    if not tasks:
        raise DiagramSuggestionError("Diesem Release sind noch keine Tasks zugeordnet.", 400)
    profile, adapter, error = WorkerService().resolve_cli_profile("default", "ANALYSIS")
    if error:
        raise DiagramSuggestionError(error, 409)
    cli = str((profile or {}).get("id") or adapter)
    timeout_minutes = _timeout_minutes()
    run = start_background_cli_run(
        task=None,
        cli=cli,
        prompt=build_prompt(release, tasks),
        timeout_sec=timeout_minutes * 60,
        auto_wake=True,
        use_repo_context=False,
        use_isolated_worktree=False,
        cwd=None,
        repo_override=None,
        actor=actor or "Releaseplan",
        skill="brainstorming-design",
        title=f"Prozessdiagramm-Vorschlag: Release {release.version or release.title}"[:255],
        project_id=getattr(project, "pk", None) or release.project_id,
        read_only_refinement=True,
    )
    release.diagram_suggestion = {
        "run_id": str(run.id),
        "started_at": timezone.now().isoformat(),
        "actor": actor,
        "timeout_minutes": timeout_minutes,
        "task_count": len(tasks),
    }
    release.save(update_fields=["diagram_suggestion", "updated_at"])
    return view(release)


def _finish(release, state: Dict[str, Any], **result) -> Dict[str, Any]:
    state = {**state, **result, "finished_at": timezone.now().isoformat()}
    type(release).objects.filter(pk=release.pk, diagram_suggestion__run_id=state.get("run_id")).update(diagram_suggestion=state)
    release.diagram_suggestion = state
    return state


def view(release) -> Dict[str, Any]:
    """Stand des Vorschlags. Ein fertiger Lauf wird hier ausgewertet; ein verwaister gilt nach einer Frist als gescheitert."""
    state = dict(release.diagram_suggestion or {})
    if not state.get("run_id"):
        return {"status": "NONE", "code": "", "error": "", "explanation": ""}
    if not state.get("status"):
        run = AgentExecutionRun.objects.filter(id=state["run_id"]).first()
        started = parse_datetime(state.get("started_at") or "")
        limit = timedelta(minutes=int(state.get("timeout_minutes") or 10)) + QUEUE_GRACE
        if run is None:
            state = _finish(release, state, status="FAILED", error="Den KI-Lauf zu diesem Vorschlag gibt es nicht mehr.")
        elif run.status in ("SUCCESS", "WARNING"):
            try:
                code = extract_diagram(run.summary)
                state = _finish(
                    release, state, status="DONE", code=code, explanation=explanation(run.summary), model=run.model_name
                )
            except DiagramSuggestionError as exc:
                state = _finish(release, state, status="FAILED", error=str(exc), model=run.model_name)
        elif run.status == "FAILED":
            state = _finish(
                release, state, status="FAILED", error=_one_line(run.summary, 500) or "Der KI-Lauf ist fehlgeschlagen."
            )
        elif not started or timezone.now() - maintenance.effective_since(started) > limit:
            state = _finish(
                release, state, status="FAILED",
                error="Der KI-Lauf wurde unterbrochen (Server-Neustart?). Bitte den Vorschlag erneut anfordern.",
            )
        else:
            state = {**state, "status": "RUNNING", "phase": run.phase or ""}
    return {
        "status": state.get("status") or "RUNNING",
        "code": state.get("code") or "",
        "error": state.get("error") or "",
        "explanation": state.get("explanation") or "",
        "run_id": state.get("run_id"),
        "model": state.get("model") or "",
        "phase": state.get("phase") or "",
        "actor": state.get("actor") or "",
        "started_at": state.get("started_at"),
        "task_count": state.get("task_count") or 0,
    }


def discard(release) -> Dict[str, Any]:
    """Verwirft den Vorschlag (auch einen laufenden: sein Ergebnis wird dann nicht mehr angezeigt)."""
    release.diagram_suggestion = {}
    release.save(update_fields=["diagram_suggestion", "updated_at"])
    return view(release)
