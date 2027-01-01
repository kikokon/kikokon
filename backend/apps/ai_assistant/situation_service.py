"""Lage-Thread: Lagebild des Projekts für Konzept-Threads und Aktionsvorschläge als Knöpfe.

Die KI bekommt bei jeder Runde ein frisches Lagebild (Tasks, offene PRs, Worker-Klon, Stages,
fehlgeschlagene Läufe). Sie darf Aktionen nur *vorschlagen* (```aktionen-Block). Ausgeführt wird
jede Aktion ausschließlich per Klick eines Menschen; der Server liest die Aktion dabei erneut aus
der gespeicherten KI-Antwort, der Browser kann also keine eigenen Aktionen einschleusen.
Bewusst NICHT erlaubt: PR mergen, Worktree verwerfen, Promote/Deploy, Status „In Arbeit“/„Freigegeben“
(dafür gibt es eigene Abläufe mit Prüfungen).
"""
import json
import logging
import re
from datetime import timedelta
from time import monotonic
from typing import Any, Dict, List, Optional

from django.utils import timezone
from pydantic import ValidationError

from apps.tasks.schemas import TaskKindIn

logger = logging.getLogger(__name__)

DEFAULT_SITUATION_MAX_CHARS = 12000
PR_SECONDS = 30  # Der Aufruf steckt in einem Request, der nach 120 s abbricht.
MAX_ACTIONS = 10
ACTION_TYPES = ("set_status", "sync", "publish", "create_task")
# Ziele für set_status: „In Arbeit“ (Überschneidungsprüfung) und „Freigegeben“ (PR-Ablauf) bleiben ausgenommen
SETTABLE_STATUSES = ("TODO", "REFINEMENT", "REVIEW", "BLOCKED", "DONE", "CLOSED", "WONT_DO")
FINISHED = ("CLOSED", "WONT_DO")

ACTIONS_PROMPT = """=== LAGE-THREAD: AKTIONEN VORSCHLAGEN ===
Oben steht das aktuelle Lagebild des Projekts. Nutze es für deine Diagnose. Wenn konkrete Schritte in KIKokon
helfen, schlage sie am Ende deiner Antwort in genau einem Block vor (höchstens 10). Der Mensch führt jede Aktion
einzeln per Knopf aus – du führst nichts selbst aus und behauptest nie, etwas sei bereits erledigt.

```aktionen
[
  {"type": "set_status", "task": "TW-12", "status": "CLOSED", "reason": "Code ist laut Lagebild in main"},
  {"type": "sync", "task": "TW-13", "reason": "Zweig liegt 40 Commits hinter main"},
  {"type": "publish", "task": "TW-14", "reason": "Umsetzung fertig, Pull-Request anlegen"},
  {"type": "create_task", "title": "Kurzer Titel", "task_kind": "UMSETZUNG", "description": "Was zu tun ist", "reason": "Warum"}
]
```
Erlaubte type-Werte: set_status (status: TODO, REFINEMENT, REVIEW, BLOCKED, DONE, CLOSED, WONT_DO), sync („Mit main
abgleichen“), publish („Freigeben“ = Pull-Request), create_task. Nicht möglich: PR mergen, Worktree verwerfen,
Deploy/Promote, Status IN_PROGRESS oder APPROVED – dafür nennst du dem Menschen den Knopf in der Oberfläche.
Für reine Leseaufgaben mit Bericht verwende task_kind PRUEFUNG.
Lass den Block weg, wenn keine Aktion nötig ist."""

_BLOCK_RE = re.compile(r"```aktionen\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


class ActionError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _settings():
    from apps.system_settings.models import SystemSettings

    return SystemSettings.get_solo()


def _short(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------------------
# Lagebild
# ---------------------------------------------------------------------------

def _task_lines(project) -> List[str]:
    from apps.ai_assistant.models import AgentExecutionRun
    from apps.tasks.models import Task

    recent = timezone.now() - timedelta(days=3)
    tasks = list(
        Task.objects.filter(project=project)
        .exclude(status__in=FINISHED, updated_at__lt=recent)
        .order_by("status", "task_number")[:200]
    )
    ids = [t.id for t in tasks]
    pending = set(
        AgentExecutionRun.objects.filter(task_id__in=ids, status="PENDING").values_list("task_id", flat=True)
    )
    finished = set(
        AgentExecutionRun.objects.filter(task_id__in=ids, status__in=("SUCCESS", "WARNING")).values_list("task_id", flat=True)
    )
    lines = []
    for t in tasks:
        flags = []
        if t.id in pending:
            flags.append("KI-Lauf aktiv")
        elif t.id in finished:
            flags.append("KI-Code vorhanden")
        if t.forgejo_pr_number:
            flags.append(f"PR #{t.forgejo_pr_number}{' gemergt' if t.forgejo_pr_merged else ''}")
        if t.is_paused:
            flags.append("pausiert")
        decision = (t.overlap_decision or {}).get("action") if isinstance(t.overlap_decision, dict) else None
        if decision:
            flags.append(f"Überschneidung: {decision}")
        key = t.task_key or str(t.id)[:8]
        lines.append(f"- {key} [{t.status}] {_short(t.title, 90)}" + (f" ({', '.join(flags)})" if flags else ""))
    return lines


def _pr_lines(project) -> List[str]:
    """Offene PRs der Tasks mit CI-Stand (nur Tasks mit PR-Nummer, die noch nicht gemergt sind)."""
    from apps.git_server import check_state, git_server
    from apps.tasks.models import Task

    lines, started = [], monotonic()
    open_pr_tasks = Task.objects.filter(project=project, forgejo_pr_number__isnull=False, forgejo_pr_merged=False)[:10]
    for t in open_pr_tasks:
        if monotonic() - started > PR_SECONDS:
            lines.append("- Der Git-Server antwortet langsam, weitere Pull-Requests nicht abgefragt.")
            break
        try:
            pr = git_server().get_pull(t)
            ci = check_state(t, pr.get("head_sha") or "").get("state", "unknown")
            lines.append(
                f"- PR #{t.forgejo_pr_number} ({t.task_key}): {pr.get('state', '?')}, CI {ci}"
                + (", mergebar" if pr.get("mergeable") else ", NICHT mergebar (Konflikt?)")
            )
        except Exception as exc:  # Lagebild darf am Git-Server nicht scheitern
            lines.append(f"- PR #{t.forgejo_pr_number} ({t.task_key}): Stand nicht abrufbar ({_short(str(exc), 80)})")
    return lines


def _worker_lines(project) -> List[str]:
    repo = (project.repo_path or "").strip()
    if not repo:
        return ["- Projekt hat keinen Repo-Pfad (kein Worker-Klon)."]
    from apps.ai_assistant.sandbox_service import TaskWorktreeService

    health = TaskWorktreeService().repo_health(repo)
    if not health.get("supported"):
        return [f"- Worker-Klon nicht prüfbar: {_short(health.get('message') or 'unbekannt', 160)}"]
    lines = [
        f"- Lokales {health.get('base_branch') or 'main'}: {health.get('local_ahead', 0)} vor / "
        f"{health.get('local_behind', 0)} hinter Forgejo; Zustand {'ok' if health.get('ok') else 'AUFFÄLLIG'}"
    ]
    for c in (health.get("unpushed_commits") or [])[:5]:
        lines.append(f"  - nicht auf Forgejo: {_short(c, 100)}")
    for wt in (health.get("worktrees") or [])[:15]:
        mig = f", neue Migrationen: {', '.join(wt.get('new_migrations') or [])}" if wt.get("new_migrations") else ""
        lines.append(
            f"- Worktree {wt.get('branch')}: {wt.get('ahead', 0)} vor / {wt.get('behind', 0)} hinter, "
            f"{wt.get('files', 0)} Dateien geändert, {wt.get('uncommitted', 0)} uncommittet{mig}"
        )
    for w in (health.get("warnings") or [])[:10]:
        lines.append(f"- WARNUNG: {_short(w, 200)}")
    return lines


def _stage_lines(project) -> List[str]:
    """Letzte Builds der effektiven Zielanwendung des Projekts (wie /cicd/status)."""
    import os

    from apps.cicd.services import builds_for_target
    from apps.projects.models_applications import is_self_application

    lines = []
    running = (os.getenv("CI_COMMIT_SHA") or "").strip()[:7]
    # Der laufende Commit betrifft nur die eigene KIKokon-Instanz, nicht fremde Anwendungen.
    if running and is_self_application(project=project):
        lines.append(f"- Diese KIKokon-Instanz läuft auf Commit {running}.")
    for b in builds_for_target(project=project)[:3]:
        lines.append(
            f"- Build {b.commit_sha[:7]} ({b.branch}): {b.status}"
            + (", auf Prod ausgerollt" if b.deployed_to_pi else ", nur Staging")
            + f" – {_short(b.commit_message, 70)}"
        )
    return lines or ["- Keine Build-Daten."]


def _failed_run_lines(project) -> List[str]:
    from apps.ai_assistant.models import AgentExecutionRun

    since = timezone.now() - timedelta(hours=48)
    runs = AgentExecutionRun.objects.filter(task__project=project, status="FAILED", created_at__gte=since).select_related("task")[:8]
    return [
        f"- {r.task.task_key if r.task else '-'}: {_short(r.title, 60)} – {_short(r.summary, 140)}" for r in runs
    ]


def build_situation(project) -> str:
    """Kompaktes Lagebild als Text; jede Quelle darf einzeln ausfallen."""
    if project is None:
        return ""
    sections = [
        ("TASKS (ohne seit >3 Tagen geschlossene)", _task_lines),
        ("OFFENE PULL-REQUESTS", _pr_lines),
        ("WORKER-KLON AUF DEM KI-WORKER", _worker_lines),
        ("BUILDS & STAGES", _stage_lines),
        ("FEHLGESCHLAGENE KI-LÄUFE (48 h)", _failed_run_lines),
    ]
    parts = [f"=== LAGEBILD Projekt „{project.name}“, Stand {timezone.localtime():%d.%m.%Y %H:%M} ==="]
    for title, fn in sections:
        try:
            lines = fn(project)
        except Exception as exc:  # noqa: BLE001 - eine kaputte Quelle darf das Lagebild nicht verhindern
            logger.warning("Lagebild-Quelle %s fehlgeschlagen: %s", title, exc)
            lines = [f"- nicht verfügbar ({_short(str(exc), 100)})"]
        parts.append(f"--- {title} ---\n" + ("\n".join(lines) if lines else "- keine"))
    text = "\n".join(parts)
    limit = int(getattr(_settings(), "situation_max_chars", 0) or DEFAULT_SITUATION_MAX_CHARS)
    if len(text) > limit:
        text = text[:limit] + f"\n[… Lagebild nach {limit} Zeichen gekürzt, Grenze unter /settings einstellbar]"
    return text


# ---------------------------------------------------------------------------
# Aktionen
# ---------------------------------------------------------------------------

def parse_actions(text: str) -> List[Dict[str, Any]]:
    """Liest den letzten ```aktionen-Block und behält nur gültige, erlaubte Aktionen."""
    blocks = _BLOCK_RE.findall(text or "")
    if not blocks:
        return []
    try:
        raw = json.loads(blocks[-1])
    except (ValueError, TypeError):
        return []
    if not isinstance(raw, list):
        return []
    actions: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        typ = str(item.get("type") or "").strip()
        if typ not in ACTION_TYPES:
            continue
        action: Dict[str, Any] = {"type": typ, "reason": _short(str(item.get("reason") or ""), 300)}
        if typ == "create_task":
            title = _short(str(item.get("title") or ""), 200)
            if not title:
                continue
            action.update({"title": title, "description": str(item.get("description") or "")[:5000]})
            if "task_kind" in item:
                action["task_kind"] = item["task_kind"]
        else:
            task = str(item.get("task") or "").strip().upper()
            if not re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", task):
                continue
            action["task"] = task
            if typ == "set_status":
                status = str(item.get("status") or "").strip().upper()
                if status not in SETTABLE_STATUSES:
                    continue
                action["status"] = status
        actions.append(action)
        if len(actions) >= MAX_ACTIONS:
            break
    return actions


def _find_task(project, key: str):
    from apps.tasks.models import Task

    m = re.fullmatch(r"[A-Z][A-Z0-9]*-(\d+)", key or "")
    if not m:
        raise ActionError(f"Ungültiger Task-Schlüssel „{key}“.")
    task = Task.objects.select_related("project").filter(project=project, task_number=int(m.group(1))).first()
    if task is None:
        raise ActionError(f"Task {key} gibt es in diesem Projekt nicht.", 404)
    return task


class _Req:
    """Minimale Request-Hülle, um bestehende Endpunkte samt ihrer Prüfungen wiederzuverwenden."""

    def __init__(self, actor: str):
        self.tw_username = actor


def _run(action: Dict[str, Any], project, actor: str) -> str:
    from ninja.errors import HttpError

    from apps.tasks.models import Task
    from apps.tasks.release_gate import ReleaseRequiredError

    typ = action["type"]
    try:
        if typ == "create_task":
            task = Task.objects.create(
                task_kind=action["task_kind"],
                project=project,
                title=action["title"],
                description=action.get("description") or "",
                status="TODO",
            )
            return f"Task {task.task_key or task.id} „{task.title}“ angelegt."
        task = _find_task(project, action["task"])
        if task.is_paused:
            raise ActionError(f"{task.task_key} ist pausiert (Not-Aus).", 423)
        if typ == "set_status":
            old = task.status
            task.status = action["status"]
            fields = ["status", "updated_at"]
            if task.status in ("DONE", "CLOSED") and not task.completed_at:
                task.completed_at = timezone.now()
                fields.append("completed_at")
            task.save(update_fields=fields)
            return f"{task.task_key}: Status {old} → {task.status}."
        from apps.ai_assistant import router as ai_router

        if typ == "sync":
            ai_router.sync_task_worktree_with_main(_Req(actor), task.id)
            return f"{task.task_key}: „Mit main abgleichen“ gestartet (läuft im Hintergrund, siehe KI-Läufe)."
        if typ == "publish":
            res = ai_router.approve_task_worktree(_Req(actor), task.id, None)
            if not res.get("success"):
                raise ActionError(res.get("message") or "Freigeben fehlgeschlagen.", 409)
            return f"{task.task_key}: {res.get('message')}"
    except ReleaseRequiredError:
        raise
    except HttpError as exc:
        raise ActionError(str(exc), getattr(exc, "status_code", 400)) from exc
    raise ActionError(f"Unbekannte Aktion {typ}.")


def execute_action(thread, message_id, index: int, actor: str = "") -> Dict[str, Any]:
    """Führt Aktion Nr. index einer gespeicherten KI-Antwort aus (einmalig) und protokolliert das Ergebnis."""
    from django.db import transaction

    from apps.projects.models import ThreadConversationMessage
    from apps.tasks.release_gate import ReleaseRequiredError

    if not thread.situation_enabled:
        raise ActionError("Für diesen Thread ist das Lagebild ausgeschaltet.", 409)
    if thread.is_paused:
        raise ActionError("Der Thread ist pausiert (Not-Aus).", 423)
    release_error = None
    with transaction.atomic():
        msg = (
            ThreadConversationMessage.objects.select_for_update()
            .filter(id=message_id, thread=thread, role="ASSISTANT")
            .first()
        )
        if msg is None:
            raise ActionError("Diese KI-Antwort gibt es in diesem Thread nicht.", 404)
        actions = parse_actions(msg.content)
        if index < 0 or index >= len(actions):
            raise ActionError("Diese Aktion gibt es in der Antwort nicht.", 404)
        done = list(msg.executed_actions or [])
        if any(d.get("index") == index and d.get("ok") for d in done):
            raise ActionError("Diese Aktion wurde bereits ausgeführt.", 409)
        action = actions[index]
        if action["type"] == "create_task":
            try:
                action["task_kind"] = TaskKindIn.model_validate(action).task_kind
            except ValidationError as exc:
                raise ActionError("Die Task-Art muss UMSETZUNG oder PRUEFUNG sein.", 422) from exc
        try:
            result_msg, ok = _run(action, thread.project, actor), True
        except ReleaseRequiredError as exc:
            release_error = exc
            result_msg, ok = str(exc), False
        except ActionError as exc:
            result_msg, ok = exc.message, False
        entry = {"index": index, "ok": ok, "message": result_msg, "actor": actor, "at": timezone.now().isoformat()}
        done = [d for d in done if d.get("index") != index] + [entry]
        msg.executed_actions = done
        msg.save(update_fields=["executed_actions"])
        ThreadConversationMessage.objects.create(
            thread=thread,
            role="SYSTEM",
            author_name=actor or "",
            content=f"Aktion {'ausgeführt' if ok else 'fehlgeschlagen'} ({actor or 'Mensch'}): {result_msg}",
        )
    if release_error is not None:
        raise release_error
    return entry
