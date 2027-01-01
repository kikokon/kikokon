"""KI-Dialog der Planungssitzung (TW-122): Rückfragen und ein strukturierter, geprüfter Release-Vorschlag.

Die KI schlägt nur vor. Sie legt weder Releases an noch ordnet sie Tasks zu; das geschieht erst,
wenn der PO den Vorschlag bestätigt (TW-123). Ihre Ausgabe wird als JSON gelesen, gegen ein Schema
und gegen die Sitzung geprüft (bekannte Tasks, jede Begründung vorhanden, Abhängigkeiten in der
Reihenfolge eingehalten). Eine ungültige Ausgabe ändert den gespeicherten Vorschlag nicht.
"""
import json
import logging
import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from pydantic import BaseModel, Field, ValidationError, field_validator

from apps.tasks.models import Task, TaskLink

from .models import ProjectRelease, ProjectStage
from .models_planning import ReleasePlanningSession
from .services_planning import PlanningError, build_context, context_text

logger = logging.getLogger(__name__)

MAX_RELEASES = 20
MAX_HISTORY_MESSAGES = 16
JOB_STALE_AFTER = timedelta(minutes=15)
TIMEOUT_SECONDS = 600

SYSTEM_PROMPT = """Du führst einen Product Owner durch eine Releaseplanung in KIKokon.
Du schlägst vor, der Mensch entscheidet. Du legst nichts an und änderst nichts; führe keine Befehle aus.

So gehst du vor:
1. Erkenne Zusammenhänge: verbundene Tasks, gemeinsame Anwendung, Abhängigkeiten („wartet auf“).
2. Fehlen dir äußere Ziele oder Rahmenbedingungen (Anlass, Zieltermin und ob er fix oder weich ist, harte
   Abhängigkeiten, Risiken), dann frage gezielt nach. Stelle höchstens drei Fragen pro Antwort und hänge sie so an:
```questions
[{"question": "Deine Frage", "options": ["Option A", "Option B"]}]
```
3. Weißt du genug, liefere den Vorschlag als genau einen Block:
```vorschlag
{"releases": [{"version": "1.5.0", "title": "Kurzer Titel", "order": 1, "target_stage": "Name einer Stage",
  "goal": "Ziel in einem Satz", "target_date": "2027-01-31", "target_date_kind": "SOFT",
  "constraints": "Rahmenbedingungen", "task_keys": ["TW-1", "TW-2"], "rationale": "Warum diese Tasks zusammen und in dieser Reihenfolge"}],
 "unassigned": [{"task_key": "TW-9", "reason": "Warum der Task in keinen Release kommt"}],
 "notes": "Hinweise für den PO"}
```

Regeln für den Vorschlag:
- Nimm nur Tasks aus der Auswahl und jeden höchstens einmal. Verwende die Task-Schlüssel (TW-…).
- Jeder Release braucht eine Begründung (`rationale`).
- `order` beginnt bei 1; kleinere Zahl = früher. Ein Task, der auf einen anderen wartet, kommt in denselben
  oder einen späteren Release als sein Vorgänger.
- `target_date_kind` ist FIXED (fix) oder SOFT (weich); `target_date` im Format JJJJ-MM-TT oder null.
- `target_stage` ist der Name einer vorhandenen Stage oder leer.
- Passt ein Task in einen bestehenden geplanten Release, verwende dessen Version.
- Erfinde keine Fakten. Was du nicht weißt, frage.
Antworte auf Deutsch, knapp und in Markdown; der Block steht am Ende."""

_BLOCK_RE = re.compile(r"```vorschlag\s*(.*?)```", re.S | re.I)


class _ReleaseIn(BaseModel):
    version: str = Field("", max_length=50)
    title: str = Field(..., min_length=1, max_length=200)
    order: int = Field(..., ge=1, le=10000)
    target_stage: str = Field("", max_length=100)
    goal: str = Field("", max_length=500)
    target_date: Optional[date] = None
    target_date_kind: str = "SOFT"
    constraints: str = Field("", max_length=4000)
    task_keys: List[str] = Field(default_factory=list, max_length=200)
    rationale: str = Field(..., min_length=1, max_length=4000)

    @field_validator("version", "title", "target_stage", "goal", "constraints", "rationale", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else ("" if value is None else value)

    @field_validator("target_date_kind", mode="before")
    @classmethod
    def _kind(cls, value: Any) -> str:
        kind = str(value or "SOFT").strip().upper()
        if kind not in ("FIXED", "SOFT"):
            raise ValueError("muss FIXED oder SOFT sein")
        return kind

    @field_validator("target_date", mode="before")
    @classmethod
    def _empty_date(cls, value: Any) -> Any:
        return None if value in ("", None) else value

    @field_validator("task_keys", mode="before")
    @classmethod
    def _keys(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        return [str(v).strip().upper() for v in value if str(v).strip()]


class _UnassignedIn(BaseModel):
    task_key: str = Field(..., min_length=1, max_length=30)
    reason: str = Field("", max_length=1000)


class _ProposalIn(BaseModel):
    releases: List[_ReleaseIn] = Field(..., min_length=1, max_length=MAX_RELEASES)
    unassigned: List[_UnassignedIn] = Field(default_factory=list, max_length=200)
    notes: str = Field("", max_length=4000)


def _schema_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors()[:5]:
        where = ".".join(str(p) for p in err["loc"])
        parts.append(f"{where}: {err['msg']}")
    return "Der Vorschlag passt nicht zum Schema (" + "; ".join(parts) + ")."


def parse_proposal_block(text: str) -> Optional[Dict[str, Any]]:
    """Liest den letzten ```vorschlag-Block als JSON. None, wenn die Antwort keinen Block enthält."""
    matches = _BLOCK_RE.findall(text or "")
    if not matches:
        return None
    try:
        data = json.loads(matches[-1])
    except json.JSONDecodeError as exc:
        raise PlanningError(f"Der Vorschlag der KI ist kein gültiges JSON: {exc.msg} (Zeile {exc.lineno}).", 422)
    if not isinstance(data, dict):
        raise PlanningError("Der Vorschlag der KI muss ein JSON-Objekt sein.", 422)
    return data


def validate_proposal(session: ReleasePlanningSession, raw: Any) -> Dict[str, Any]:
    """Prüft einen Vorschlag gegen Schema und Sitzung und liefert die bereinigte Fassung."""
    try:
        parsed = _ProposalIn.model_validate(raw)
    except ValidationError as exc:
        raise PlanningError(_schema_error(exc), 422)

    project = session.project
    tasks = {t.task_key: t for t in Task.objects.filter(project=project, id__in=session.task_ids or [])}
    stages = {s.name for s in ProjectStage.objects.filter(project=project)}
    existing = {r.version: r for r in ProjectRelease.objects.filter(project=project)}

    problems: List[str] = []
    seen_tasks: Dict[str, str] = {}
    seen_versions: set = set()
    seen_orders: set = set()
    order_of: Dict[Any, int] = {}
    releases: List[Dict[str, Any]] = []
    for rel in sorted(parsed.releases, key=lambda r: r.order):
        label = rel.version or rel.title
        if rel.order in seen_orders:
            problems.append(f"Die Reihenfolge {rel.order} ist doppelt vergeben.")
        seen_orders.add(rel.order)
        if rel.version:
            if rel.version in seen_versions:
                problems.append(f"Die Version {rel.version} kommt im Vorschlag doppelt vor.")
            seen_versions.add(rel.version)
        current = existing.get(rel.version) if rel.version else None
        if current is not None and current.status not in ("PLANNED", "READY"):
            problems.append(f"Release {rel.version} ist bereits ausgerollt und nimmt keine Tasks mehr auf.")
        if rel.target_stage and rel.target_stage not in stages:
            problems.append(f"{label}: Die Stage „{rel.target_stage}“ gibt es im Projekt nicht.")
        if not rel.task_keys:
            problems.append(f"{label}: Dem Release ist kein Task zugeordnet.")
        for key in rel.task_keys:
            if key not in tasks:
                problems.append(f"{label}: {key} gehört nicht zur Auswahl dieser Sitzung.")
            elif key in seen_tasks:
                problems.append(f"{key} ist zwei Releases zugeordnet ({seen_tasks[key]} und {label}).")
            else:
                seen_tasks[key] = label
                order_of[tasks[key].id] = rel.order
        releases.append({
            **rel.model_dump(),
            "target_date": rel.target_date.isoformat() if rel.target_date else None,
            "existing_release_id": str(current.id) if current is not None else None,
        })

    # Abhängigkeiten: Wer auf einen anderen wartet, kommt nicht vor ihm
    by_id = {t.id: t for t in tasks.values()}
    for link in TaskLink.objects.filter(link_type="BLOCKS", source_task_id__in=by_id, target_task_id__in=by_id):
        blocker, waiting = by_id[link.source_task_id], by_id[link.target_task_id]
        if waiting.id not in order_of:
            continue
        if blocker.id not in order_of:
            problems.append(
                f"{waiting.task_key} wartet auf {blocker.task_key}, das keinem Release zugeordnet ist."
            )
        elif order_of[blocker.id] > order_of[waiting.id]:
            problems.append(
                f"{waiting.task_key} wartet auf {blocker.task_key}, steht aber in einem früheren Release."
            )

    unassigned = []
    for item in parsed.unassigned:
        key = item.task_key.strip().upper()
        if key in tasks and key not in seen_tasks:
            unassigned.append({"task_key": key, "reason": item.reason.strip()})
    if problems:
        raise PlanningError("Der Vorschlag ist nicht stimmig: " + " ".join(dict.fromkeys(problems)), 422)
    listed = {u["task_key"] for u in unassigned}
    for key in tasks:
        if key not in seen_tasks and key not in listed:
            unassigned.append({"task_key": key, "reason": ""})
    return {"releases": releases, "unassigned": unassigned, "notes": parsed.notes.strip()}


# ---------------------------------------------------------------------------
# Runde mit der KI
# ---------------------------------------------------------------------------

def _message(role: str, content: str, author: str = "", **extra) -> Dict[str, Any]:
    return {"role": role, "content": content, "author": author, "at": timezone.now().isoformat(), **extra}


def build_prompt(session: ReleasePlanningSession) -> str:
    history = [m for m in (session.messages or []) if m.get("role") in ("USER", "ASSISTANT")][-MAX_HISTORY_MESSAGES:]
    from apps.ai_assistant.prompt_data import data_block

    lines = [data_block(context_text(build_context(session))), "", "Bisheriges Gespräch:"]
    if not history:
        lines.append("(noch keines)")
    for m in history:
        who = "PO" if m["role"] == "USER" else "KI"
        lines.append(f"{who}: {m.get('content', '')}")
    if session.proposal:
        lines += ["", "Aktueller Vorschlag (vom PO evtl. geändert):", json.dumps(session.proposal, ensure_ascii=False)]
    lines += ["", f"Heute ist der {timezone.localdate().isoformat()}."]
    return "\n".join(lines)


def call_model(prompt: str, actor: str = "", project=None) -> Dict[str, Any]:
    """Ruft das Worker-Profil der Route „Analyse“ lesend auf (ohne Repository, ohne Worktree)."""
    from apps.ai_assistant.worker_service import WorkerService

    worker = WorkerService()
    profile, adapter, error = worker.resolve_cli_profile("default", "ANALYSIS")
    if error:
        raise PlanningError(error, 409)
    cli = str((profile or {}).get("id") or adapter)
    res = worker.execute_cli(
        cli=cli, prompt=f"{SYSTEM_PROMPT}\n\n{prompt}", timeout_sec=TIMEOUT_SECONDS, auto_wake=True,
        task=None, purpose="ANALYSIS", project=project,
    )
    if not res.get("success"):
        raise PlanningError(res.get("error") or res.get("output") or "Die KI hat nicht geantwortet.", 502)
    text = (res.get("output") or "").strip()
    if not text:
        raise PlanningError("Die KI hat eine leere Antwort geliefert.", 502)
    return {"text": text, "model": res.get("model") or cli}


def run_turn(session: ReleasePlanningSession, actor: str = "") -> ReleasePlanningSession:
    """Eine Runde: Antwort der KI speichern; enthält sie einen Vorschlag, wird er geprüft und übernommen."""
    answer = call_model(build_prompt(session), actor, session.project)
    text = answer["text"]
    session.refresh_from_db()
    messages = list(session.messages or [])
    messages.append(_message("ASSISTANT", text, author=answer["model"]))
    fields = ["messages", "updated_at"]
    error: Optional[PlanningError] = None
    try:
        raw = parse_proposal_block(text)
        if raw is not None:
            session.proposal = {**validate_proposal(session, raw), "source": "KI", "model": answer["model"]}
            fields.append("proposal")
    except PlanningError as exc:
        error = exc
        messages.append(_message(
            "SYSTEM", f"Der Vorschlag der KI wurde nicht übernommen. {exc} Bitte die KI um eine Korrektur bitten."
        ))
    session.messages = messages
    session.save(update_fields=fields)
    if error is not None:
        raise error
    return session


def job_view(session: ReleasePlanningSession) -> Dict[str, Any]:
    job = dict(session.job or {})
    if job.get("status") == "RUNNING":
        started = parse_datetime(job.get("started_at") or "")
        if not started or timezone.now() - started >= JOB_STALE_AFTER:
            job.update(status="FAILED", error="Die KI-Runde wurde unterbrochen (Server-Neustart?). Bitte erneut senden.")
    return job


def start_turn(session: ReleasePlanningSession, content: str, actor: str = "") -> ReleasePlanningSession:
    """Nimmt die Nachricht des PO an und merkt die laufende KI-Runde. Der Aufrufer startet `run_job` im Hintergrund."""
    content = (content or "").strip()
    if session.status != "OPEN":
        raise PlanningError("Die Sitzung ist bereits abgeschlossen.", 409)
    if job_view(session).get("status") == "RUNNING":
        raise PlanningError("Es läuft bereits eine KI-Runde für diese Sitzung.", 409)
    messages = list(session.messages or [])
    if content:
        messages.append(_message("USER", content[:8000], author=actor))
    elif any(m.get("role") == "USER" for m in messages):
        raise PlanningError("Bitte eine Nachricht eingeben.", 400)
    job = {"status": "RUNNING", "started_at": timezone.now().isoformat(), "actor": actor}
    changed = ReleasePlanningSession.objects.filter(pk=session.pk, status="OPEN", job=session.job or {}).update(
        messages=messages, job=job, updated_at=timezone.now()
    )
    if not changed:
        raise PlanningError("Die Sitzung wurde gerade geändert. Bitte erneut senden.", 409)
    session.refresh_from_db()
    return session


def run_job(session_id, actor: str = "") -> None:
    """Hintergrund-Runde: Jeder Ausgang landet im Job-Status, damit die Oberfläche nie hängt."""
    session = ReleasePlanningSession.objects.select_related("project").filter(pk=session_id).first()
    if session is None:
        return
    job = dict(session.job or {})
    try:
        run_turn(session, actor)
        result = {**job, "status": "DONE", "error": ""}
    except PlanningError as exc:
        result = {**job, "status": "FAILED", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("[Planungssitzung %s] KI-Runde fehlgeschlagen", session_id)
        result = {**job, "status": "FAILED", "error": f"Unerwarteter Fehler: {exc}"}
    result["finished_at"] = timezone.now().isoformat()
    ReleasePlanningSession.objects.filter(pk=session_id).update(job=result, updated_at=timezone.now())


# ---------------------------------------------------------------------------
# Vorschlag ändern und bestätigen (TW-123)
# ---------------------------------------------------------------------------

def save_proposal(session: ReleasePlanningSession, raw: Any, actor: str = "") -> ReleasePlanningSession:
    """Speichert die vom PO geänderte Fassung des Vorschlags (geprüft wie die der KI). Angelegt wird nichts."""
    if session.status != "OPEN":
        raise PlanningError("Die Sitzung ist bereits abgeschlossen.", 409)
    proposal = {**validate_proposal(session, raw), "source": "PO", "edited_by": actor}
    changed = ReleasePlanningSession.objects.filter(pk=session.pk, status="OPEN").update(
        proposal=proposal, updated_at=timezone.now()
    )
    if not changed:
        raise PlanningError("Die Sitzung ist bereits abgeschlossen.", 409)
    session.refresh_from_db()
    return session


def confirm_session(session: ReleasePlanningSession, actor: str = "") -> Dict[str, Any]:
    """Legt alle Releases des Vorschlags an und ordnet die Tasks zu – ganz oder gar nicht."""
    from django.db import transaction

    from apps.cicd.services_forgejo import FINAL_TASK_STATUSES

    from .router import _next_draft_version

    with transaction.atomic():
        locked = ReleasePlanningSession.objects.select_for_update().select_related("project").get(pk=session.pk)
        if locked.status != "OPEN":
            raise PlanningError("Die Sitzung ist bereits abgeschlossen.", 409)
        if job_view(locked).get("status") == "RUNNING":
            raise PlanningError("Es läuft noch eine KI-Runde. Bitte warten, bis sie fertig ist.", 409)
        if not (locked.proposal or {}).get("releases"):
            raise PlanningError("Es gibt noch keinen Vorschlag zum Bestätigen.", 409)
        # Seit dem Vorschlag kann sich etwas geändert haben: mit dem heutigen Stand erneut prüfen
        proposal = validate_proposal(locked, locked.proposal)
        project = locked.project
        tasks = {t.task_key: t for t in Task.objects.select_for_update().filter(project=project, id__in=locked.task_ids)}
        result = []
        for item in proposal["releases"]:
            if item["existing_release_id"]:
                release = ProjectRelease.objects.select_for_update().get(pk=item["existing_release_id"])
                created = False
            else:
                release = ProjectRelease.objects.create(
                    project=project,
                    application=project.primary_application,
                    version=item["version"] or _next_draft_version(project),
                    title=item["title"],
                    order=item["order"],
                    goal=item["goal"],
                    target_date=item["target_date"],
                    target_date_kind=item["target_date_kind"],
                    constraints=item["constraints"],
                    target_branch="main",
                )
                created = True
            for key in item["task_keys"]:
                task = tasks[key]
                if task.forgejo_pr_merged or task.status in FINAL_TASK_STATUSES:
                    raise PlanningError(
                        f"{key} ist inzwischen abgeschlossen oder gemergt und kann nicht mehr eingeplant werden.", 409
                    )
                task.release = release
                task.save(update_fields=["release", "updated_at"])
            result.append({
                "release_id": str(release.id), "version": release.version, "created": created,
                "task_keys": list(item["task_keys"]),
            })
        created_count = sum(1 for r in result if r["created"])
        assigned = sum(len(r["task_keys"]) for r in result)
        locked.status = "CONFIRMED"
        locked.closed_at = timezone.now()
        locked.proposal = {**proposal, "source": (locked.proposal or {}).get("source", ""), "result": result}
        locked.messages = list(locked.messages or []) + [_message(
            "SYSTEM",
            f"Bestätigt von {actor or 'unbekannt'}: {created_count} Release(s) angelegt, {assigned} Task(s) zugeordnet.",
            author=actor,
        )]
        locked.save(update_fields=["status", "closed_at", "proposal", "messages", "updated_at"])
    return {"session": locked, "releases": result}
