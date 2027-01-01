"""
KI-Folgetasks: Erkenntnisse aus einer KI-Umsetzung als neue Tasks festhalten.

Während der Umsetzung stößt die KI oft auf Dinge, die nicht zum Auftrag gehören (Fehler in
Nachbarcode, fehlende Tests, technische Schulden, offene Fragen). Statt sie still mitzuändern
oder zu vergessen, listet sie diese in einem ```folgetasks-Block. Das Backend legt daraus
neue Tasks im Status TODO („To Do“) an – verknüpft mit dem Ursprungs-Task, im selben offenen
Release (sofern zur Ziel-Anwendung passend) und markiert mit dem Tag „ki-folgetask“. Die
Obergrenze pro Lauf kommt aus SystemSettings (`followup_tasks_max_per_run`, 0 = aus).
Gestartet wird nichts automatisch (Human-in-the-Loop).

Damit die Umsetzung konvergiert (Hotfix 1.0.3; vorher wuchsen aus 3 Plan-Tasks über 30 Folgetasks):
- Ein Folgetask erzeugt selbst keine Folgetasks mehr (keine Ketten). Meldet die KI trotzdem etwas,
  steht es nur als Hinweis im Kommentar am Task.
- Einträge mit Priorität LOW werden kein Task, sondern ein Hinweis im Kommentar.
- Folgetasks hängen an keinem Plan-Thread. So zählen sie nicht zum Konzept und blockieren weder
  dessen Automatiklauf noch die nachfolgenden Plan-Threads.
- Ein Titel, den es im Projekt schon gibt (auch erledigt oder verworfen), wird nicht erneut angelegt.

Release-Automatiklauf (TW-348): Läuft für das Release des Ursprungs-Tasks ein Release-Automatiklauf, wird
ein Folgetask mit Beschreibung für die reguläre Umsetzung vorbereitet (To Do, Schärfungsstand = aktueller
main-Commit) und vom Lauf am Ende der Release-Reihenfolge mit abgearbeitet. Ohne Beschreibung landet er in
„Schärfung“; der Lauf hält dann, sobald er an der Reihe ist. Passt die Ziel-Anwendung nicht zum Release,
bekommt der Folgetask kein Release und der Lauf hält zur PO-Entscheidung (`release_automation`).
"""
from __future__ import annotations

import json
import re
from functools import partial
from typing import Any, Dict, List, Optional

from django.db import transaction
from pydantic import ValidationError

from apps.tasks.schemas import TaskKindIn

FOLLOWUP_TAG = "ki-folgetask"
DEFAULT_MAX_FOLLOWUPS = 3
MAX_FOLLOWUPS = DEFAULT_MAX_FOLLOWUPS  # Rückwärtskompatible Konstante für Importe

_BLOCK_RE = re.compile(r"```folgetasks\s*\n(.*?)```", re.DOTALL)
_VALID_PRIORITIES = {"LOW", "MEDIUM", "HIGH", "CRITICAL"}


def get_max_followups() -> int:
    """Liest die konfigurierte Obergrenze (0..10) aus SystemSettings; 0 schaltet Folgetasks aus."""
    try:
        from apps.system_settings.models import SystemSettings

        raw = SystemSettings.get_solo().followup_tasks_max_per_run
        return max(0, min(10, int(raw)))
    except Exception:
        return DEFAULT_MAX_FOLLOWUPS


def is_followup(task) -> bool:
    """Der Task ist selbst aus einer KI-Umsetzung entstanden."""
    return task is not None and FOLLOWUP_TAG in (getattr(task, "tags", None) or [])


def _inventory_repo_hint() -> str:
    """Beispiel für ein anderes Repository: das eingestellte Inventar-Repo, sonst eine neutrale Umschreibung."""
    try:
        from apps.system_settings.models import SystemSettings

        url = (SystemSettings.get_solo().concept_inventory_git_url or "").strip()
    except Exception:
        url = ""
    match = re.search(r"/([\w.-]+?)(?:\.git)?/?$", url)
    return f"wie `{match.group(1)}`" if match else "(z. B. einem Inventar)"


def _build_instruction(limit: int) -> str:
    return (
        "Folgetasks (nach der Umsetzung, nur im Ausnahmefall):\n"
        "Melde nur echte Fehler oder Risiken außerhalb dieses Tasks, die du bei der Umsetzung gefunden hast und "
        "die ohne eigenen Task zu falschem Verhalten, Datenverlust oder einer Sicherheitslücke führen würden, "
        f"oder Pflege in einem anderen Repository {_inventory_repo_hint()}, die dieser Task nötig macht. "
        "Keine Verbesserungsideen, keine Randfälle ohne konkrete Auswirkung, keine fehlenden Tests, keine "
        "Aufräumarbeiten und nichts, was du im Rahmen des Auftrags selbst erledigen kannst. Ändere solche Dinge "
        "NICHT mit, sondern hänge am Ende genau einen Block an:\n"
        "```folgetasks\n"
        '[{"title": "kurzer, eindeutiger Titel", "description": "was und warum, betroffene Dateien", '
        '"priority": "MEDIUM|HIGH", "task_kind": "UMSETZUNG|PRUEFUNG", '
        '"application": "optionaler Anwendungs-/Repo-Name falls abweichend"}]\n'
        "```\n"
        f"Höchstens {limit} Einträge. Im Normalfall gibt es keine: Dann lass den Block weg."
    )


def add_followup_instruction(prompt: str, max_followups: Optional[int] = None, task=None) -> str:
    """Hängt die Folgetask-Anweisung an (idempotent). Bei Limit 0 oder für einen Folgetask bleibt der Prompt unverändert."""
    limit = get_max_followups() if max_followups is None else max(0, min(10, int(max_followups)))
    if limit <= 0 or is_followup(task) or "```folgetasks" in (prompt or ""):
        return prompt
    return f"{prompt}\n\n{_build_instruction(limit)}"


def parse_followups(output: str, max_items: Optional[int] = None) -> List[Dict[str, Any]]:
    """Liest den letzten ```folgetasks-Block; ungültige Einträge werden verworfen."""
    limit = get_max_followups() if max_items is None else max(0, min(10, int(max_items)))
    if limit <= 0:
        return []
    blocks = _BLOCK_RE.findall(output or "")
    if not blocks:
        return []
    try:
        raw = json.loads(blocks[-1])
    except (ValueError, TypeError):
        return []
    if not isinstance(raw, list):
        return []
    items: List[Dict[str, Any]] = []
    seen = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        title = " ".join(str(entry.get("title") or "").split())[:200]
        if not title or title.lower() in seen:
            continue
        try:
            task_kind = TaskKindIn.model_validate(entry).task_kind
        except ValidationError:
            continue
        seen.add(title.lower())
        priority = str(entry.get("priority") or "MEDIUM").strip().upper()
        app_hint = str(entry.get("application") or entry.get("repo") or "").strip()[:150]
        parsed_item: Dict[str, Any] = {
            "title": title,
            "task_kind": task_kind,
            "description": str(entry.get("description") or "").strip()[:5000],
            "priority": priority if priority in _VALID_PRIORITIES else "MEDIUM",
        }
        if app_hint:
            parsed_item["application"] = app_hint
        items.append(parsed_item)
        if len(items) >= limit:
            break
    return items


def _resolve_followup_application(app_hint: str, default_app):
    """Sucht eine Ziel-Anwendung anhand von Name, external_id oder Git-Repo-Slug; sonst `default_app`."""
    cleaned = (app_hint or "").strip()
    if not cleaned:
        return default_app
    try:
        from apps.projects.models_applications import Application

        exact = Application.objects.filter(name__iexact=cleaned).first()
        if exact:
            return exact
        by_ext = Application.objects.filter(external_id__iexact=cleaned).first()
        if by_ext:
            return by_ext
        slug_lower = cleaned.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").lower()
        for cand in Application.objects.exclude(git_url=""):
            cand_slug = (cand.git_url or "").rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").lower()
            if cand_slug and cand_slug == slug_lower:
                return cand
    except Exception:
        pass
    return default_app


def _resolve_followup_release(source_task, target_app):
    """Übernimmt das Release des auslösenden Tasks, sofern es offen ist und zum Zielkontext passt."""
    if not source_task.release_id:
        return None
    from ninja.errors import HttpError
    from apps.tasks.release_gate import validate_release_assignment

    try:
        validate_release_assignment(
            source_task.release_id,
            source_task.project_id,
            target_app.id if target_app else None,
        )
    except HttpError:
        return None
    return source_task.release


def _active_release_run(source_task):
    """Offener Release-Automatiklauf für das Release des Ursprungs-Tasks (oder None)."""
    if not source_task.release_id:
        return None
    from apps.ai_assistant.models import AutomationRun, ReleaseAutomationRun

    return ReleaseAutomationRun.objects.select_related("release").filter(
        release_id=source_task.release_id, state__in=AutomationRun.OPEN_STATES,
    ).first()


def _prepare_for_implementation(task) -> None:
    """Schärfungsstand setzen wie beim Anlegen eines beschriebenen Tasks (best effort, blockiert nie)."""
    try:
        from apps.tasks.overlap import resolve_current_main_commit

        sha = resolve_current_main_commit(task)
    except Exception:
        sha = ""
    if sha:
        task.refined_at_commit = sha
        task.save(update_fields=["refined_at_commit"])


def create_followups(source_task, items: List[Dict[str, Any]]) -> List[Any]:
    """Legt Folgetasks im Status TODO („To Do“) und im kompatiblen offenen Release an, ohne Plan-Thread.

    Titel, die es im Projekt schon gibt, werden übersprungen. LOW-Einträge und alles aus einem Folgetask
    werden kein Task, sondern ein Hinweis im Kommentar am Ursprungs-Task.
    """
    from apps.collaboration.models import Comment
    from apps.tasks.models import Task, TaskLink

    limit = get_max_followups()
    if source_task is None or not items or limit <= 0:
        return []
    scope_qs = (
        Task.objects.filter(project=source_task.project)
        if source_task.project_id
        else Task.objects.filter(project__isnull=True, application=source_task.application)
    )
    # Auch erledigte und verworfene Tasks zählen: Sonst entsteht dasselbe Thema nach dem Merge erneut
    known_titles = {t.lower() for t in scope_qs.values_list("title", flat=True)}
    no_tasks = is_followup(source_task)
    release_run = _active_release_run(source_task)
    created = []
    notes = []
    queued, refine, foreign = [], [], []
    for item in items[:limit]:
        if item["title"].lower() in known_titles:
            continue
        known_titles.add(item["title"].lower())
        if no_tasks or item["priority"] == "LOW":
            notes.append(item)
            continue
        target_app = _resolve_followup_application(item.get("application", ""), source_task.application)
        target_release = _resolve_followup_release(source_task, target_app)
        origin = f"Folgetask aus der KI-Umsetzung von {source_task.task_key or source_task.title}."
        in_run = release_run is not None and target_release is not None and target_release.id == release_run.release_id
        needs_refinement = in_run and not item["description"].strip()
        task = Task.objects.create(
            task_kind=TaskKindIn.model_validate(item).task_kind,
            project=source_task.project,
            application=target_app,
            # Bewusst ohne Thread: Ein Folgetask gehört nicht zum Umsetzungsplan des Konzepts
            thread=None,
            release=target_release,
            title=item["title"],
            description=f"{item['description']}\n\n---\n{origin}".strip(),
            priority=item["priority"],
            status="REFINEMENT" if needs_refinement else "TODO",
            tags=[FOLLOWUP_TAG],
        )
        TaskLink.objects.get_or_create(source_task=source_task, target_task=task, link_type="RELATES_TO")
        created.append(task)
        if needs_refinement:
            refine.append(task)
        elif in_run:
            # Fragt den Worker, deshalb erst nach dem Speichern und ohne offene Transaktion
            transaction.on_commit(partial(_prepare_for_implementation, task), robust=True)
            queued.append(task)
        elif release_run is not None:
            foreign.append(task)

    parts = []
    if release_run is not None and created:
        version = release_run.release.version or release_run.release.title
        groups = (
            (queued, f"📌 Bei der Umsetzung sind Folgetasks entstanden. Sie stehen am Ende des laufenden "
                     f"Release-Automatiklaufs (Release {version}) und werden mit abgearbeitet:"),
            (refine, "✏️ Folgetasks ohne ausreichende Beschreibung (Status „Schärfung“). Der Release-Automatiklauf "
                     "hält zur PO-Entscheidung, sobald sie an der Reihe sind:"),
            (foreign, f"⚠️ Folgetasks, deren Anwendung nicht zum Release {version} passt (ohne Release angelegt). "
                      "Der Release-Automatiklauf hält zur PO-Entscheidung:"),
        )
        for tasks, heading in groups:
            if tasks:
                parts.append(heading + "\n" + "\n".join(f"- {t.task_key}: {t.title}" for t in tasks))
    elif created:
        listing = "\n".join(f"- {t.task_key}: {t.title}" for t in created)
        parts.append(f"📌 Bei der Umsetzung sind Folgetasks entstanden (Status „To Do“, nicht gestartet):\n{listing}")
    if notes:
        listing = "\n".join(
            f"- {n['title']}" + (f": {n['description'][:300]}" if n["description"] else "") for n in notes
        )
        reason = "der Task ist selbst ein Folgetask" if no_tasks else "geringe Priorität"
        parts.append(f"💡 Hinweise der KI ohne eigenen Task ({reason}, bei Bedarf selbst anlegen):\n{listing}")
    if parts:
        Comment.objects.create(
            task=source_task,
            author_name="KI-Umsetzung",
            is_ai_agent=True,
            agent_name="KI-Umsetzung",
            content="\n\n".join(parts),
        )
    return created


def followup_step(created: List[Any], step_index: int) -> Dict[str, Any]:
    """Schritt für das Ausführungsprotokoll des Laufs."""
    from django.utils import timezone

    listing = "\n".join(f"- {t.task_key}: {t.title}" for t in created)
    return {
        "step_index": step_index,
        "type": "FOLLOWUPS",
        "title": f"{len(created)} Folgetask(s) angelegt",
        "detail": listing[:500],
        "timestamp": timezone.now().isoformat(),
    }
