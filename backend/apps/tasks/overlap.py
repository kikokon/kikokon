"""Überschneidungsprüfung paralleler Tasks.

Früher haben Entwickler den PO gewarnt, wenn zwei Stories gleichzeitig dieselbe Stelle im Code
ändern sollten. Diese Rolle übernimmt hier eine Prüfung vor dem Start („In Arbeit“):

* Berührungsfläche: Eine KI-Analyse (read-only, im Task-Worktree auf dem Worker) schätzt,
  welche Dateien und Methoden der Task ändern wird.
* Tatsächlich geänderte Dateien laufender Tasks kommen aus deren Worktree.
* Bei Überschneidung entscheidet der PO: nacheinander (Blockiert-Verknüpfung), zusammenlegen
  oder bewusst parallel (mit Begründung, abschaltbar in den Einstellungen).
"""

import fnmatch
import json
import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional

from django.core.cache import cache
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from config.cli_adapters import CLI_ADAPTER_IDS
from config.legacy_names import canonical_profile_id, same_profile_id
from apps.ai_assistant.run_outcome import is_quota_error, quota_reset_hint

from .models import Task, TaskLink

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ("IN_PROGRESS", "REVIEW", "APPROVED")  # APPROVED = PR offen, noch nicht in main
FINISHED_STATUSES = ("CLOSED", "DONE", "WONT_DO")
MAX_ITEMS = 60
CONTAINED_CACHE_SECONDS = 24 * 3600
CONTAINED_BUDGET_SECONDS = 15  # danach gelten die restlichen Tasks als nicht prüfbar (Gunicorn bricht nach 120 s ab)

ANALYSIS_PROMPT = """Du analysierst nur – ändere KEINE Dateien, führe keine Befehle aus, die etwas verändern, committe nichts.

Aufgabe: Schätze für den folgenden Task, welche Dateien und welche Funktionen/Methoden/Klassen
bei der Umsetzung voraussichtlich geändert oder neu angelegt werden. Sieh dir dazu den Code im
aktuellen Verzeichnis an (z. B. mit grep / Dateien lesen).

Antworte am Ende mit genau einem JSON-Block in diesem Format (Pfade relativ zum Repo-Wurzelverzeichnis):

```json
{{"files": ["backend/apps/tasks/router.py"], "symbols": ["backend/apps/tasks/router.py::update_task"], "note": "kurze Begründung"}}
```

Task: {key} {title}
Beschreibung:
{description}
"""


def _settings():
    from apps.system_settings.models import SystemSettings

    return SystemSettings.get_solo()


def repo_path_of(task: Task) -> str:
    from apps.projects.models_applications import task_repo

    _, repo_path = task_repo(task)
    return repo_path


def check_applies(task: Task) -> bool:
    """Geprüft wird nur, wenn eingeschaltet und das Projekt ein Code-Repo hat."""
    return bool(_settings().overlap_check_enabled and repo_path_of(task))


# ---------------------------------------------------------------------------
# Berührungsfläche
# ---------------------------------------------------------------------------

def _clean_list(values: Any) -> List[str]:
    out: List[str] = []
    for v in values or []:
        if not isinstance(v, str):
            continue
        v = v.strip().lstrip("./").replace("\\", "/")
        if v and v not in out:
            out.append(v[:300])
        if len(out) >= MAX_ITEMS:
            break
    return out


def parse_surface(text: str) -> Optional[Dict[str, Any]]:
    """Liest den letzten JSON-Block mit "files" aus der KI-Antwort."""
    candidates = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text or "", flags=re.S)
    if not candidates:
        candidates = re.findall(r"(\{[^{}]*\"files\"[^{}]*\})", text or "", flags=re.S)
    for raw in reversed(candidates):
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and "files" in data:
            return {
                "files": _clean_list(data.get("files")),
                "symbols": _clean_list(data.get("symbols")),
                "note": str(data.get("note") or "")[:500],
            }
    return None


# ---------------------------------------------------------------------------
# Modellwahl (KI-Worker-Profile) & Fehlermeldungen
# ---------------------------------------------------------------------------

ANALYSIS_PURPOSE = "ANALYSIS"
DEFAULT_ANALYSIS_PROFILE = "worker-claude"
CLI_ADAPTERS = CLI_ADAPTER_IDS  # TW-571: zentrale Liste
NO_RESULT_ERROR = "Die KI-Antwort enthielt keine auswertbare Liste von Dateien."


class AnalysisProfileError(ValueError):
    pass


def cli_profiles() -> List[Dict[str, Any]]:
    """Aktivierte CLI-Profile, die der Worker ausführen kann (Reihenfolge wie in den Einstellungen)."""
    from apps.system_settings.models import default_ai_worker_profiles

    profiles = _settings().ai_worker_profiles or default_ai_worker_profiles()
    return [
        p
        for p in profiles
        if p.get("kind") == "CLI" and p.get("enabled") and str(p.get("adapter", "")).lower() in CLI_ADAPTERS
    ]


def analysis_route_id() -> str:
    return (_settings().ai_worker_routes or {}).get(ANALYSIS_PURPOSE) or DEFAULT_ANALYSIS_PROFILE


def resolve_analysis_profile(requested: str = "") -> Dict[str, Any]:
    """Profil-ID oder Adapter (agy/claude/…) → aktiviertes CLI-Profil; leer = Route „Überschneidungsanalyse“."""
    profiles = cli_profiles()
    if not profiles:
        raise AnalysisProfileError("Kein aktiviertes CLI-Worker-Profil in den Einstellungen.")
    wanted = (requested or "").strip().lower()
    if not wanted:
        route = analysis_route_id()
        return next((p for p in profiles if same_profile_id(p.get("id"), route)), profiles[0])
    profile = next((p for p in profiles if same_profile_id(p.get("id"), wanted)), None) or next(
        (p for p in profiles if str(p.get("adapter", "")).lower() == wanted), None
    )
    if profile is None:
        raise AnalysisProfileError(f"Worker-Profil „{requested}“ ist unbekannt, deaktiviert oder kein CLI-Profil.")
    return profile


def _profile_name(profile_id: str) -> str:
    from apps.system_settings.models import default_ai_worker_profiles

    for p in _settings().ai_worker_profiles or default_ai_worker_profiles():
        if same_profile_id(p.get("id"), profile_id):
            return str(p.get("name") or profile_id)
    return profile_id or "der KI"


def describe_failure(res: Dict[str, Any], profile_name: str, fixed_profile: bool = False) -> str:
    """Echte Fehlerursache eines Laufs in einem Satz (Kontingent verständlich, sonst Fehlertext/Ausgabe-Auszug)."""
    raw = "\n".join(str(x) for x in (res.get("error"), res.get("output")) if x).strip()
    if is_quota_error(raw):
        reset = quota_reset_hint(raw)
        when = f" ({reset})" if reset else ""
        advice = (
            "Kontingentpause: Das Profil ist für diese Prüfung festgelegt, bitte später erneut versuchen."
            if fixed_profile
            else "bitte ein anderes Modell wählen."
        )
        return f"Kontingent von {profile_name} erschöpft{when} – {advice}"
    if not raw:
        return f"{profile_name}: Lauf ohne Fehlertext abgebrochen."
    return f"{profile_name}: {raw[:400]}"


def _fallback_profile(failed_id: str, tried: List[str]) -> Optional[Dict[str, Any]]:
    tried_ids = {canonical_profile_id(item) for item in [*tried, failed_id]}
    candidates = [p for p in cli_profiles() if canonical_profile_id(p.get("id")) not in tried_ids]
    if not candidates:
        return None
    route = analysis_route_id()
    return next((p for p in candidates if same_profile_id(p.get("id"), route)), candidates[0])


RETRY_CLAIM_TTL_SECONDS = 60
ORPHANED_PENDING_START_NOTE = "Die Überschneidungsprüfung endete ohne Ergebnis. Der gemerkte Start wurde verworfen."
CANCELLED_PENDING_START_NOTE = "Die Überschneidungsprüfung wurde abgebrochen. Der gemerkte Start wurde verworfen."


def _retry_claim_active(surface: Dict[str, Any]) -> bool:
    if not surface.get("retrying_from_run_id"):
        return False
    started = _parse_iso_dt(surface.get("retry_started_at"))
    if started is None:
        return False
    return (timezone.now() - started).total_seconds() < RETRY_CLAIM_TTL_SECONDS


def _trigger_pending_start(task: Task, pending: Optional[Dict[str, Any]], *, analysis_ok: bool) -> None:
    if not pending:
        return
    from apps.tasks.auto_start import finish_pending_start

    try:
        finish_pending_start(task, pending, analysis_ok=analysis_ok)
    except Exception:  # das Analyse-Ergebnis ist gespeichert; ein Fehler hier darf den Lauf nicht kippen
        logger.exception("[%s] Gemerkter Start nach der Analyse fehlgeschlagen", task.task_key)


def _commit_locked_outcome(
    locked: Task,
    surface: Dict[str, Any],
    *,
    res: Dict[str, Any],
    parsed: Optional[Dict[str, Any]],
    current_run_id: str,
    drop_pending_on_failure: bool = False,
    failure_note: str = "",
    force_quota: bool = False,
):
    """Schreibt das Ergebnis atomar auf den gesperrten Task. Keine Netzaufrufe und keine KI-Starts."""
    profile_id = surface.get("profile_id") or ""
    profile_name = _profile_name(profile_id)
    pending = surface.get("pending_start")
    if parsed is not None:
        surface.update(parsed, status="DONE", error="", info="", analyzed_at=timezone.now().isoformat())
        surface.pop("retrying_from_run_id", None)
        surface.pop("retry_started_at", None)
        surface.pop("pending_start", None)
        locked.touch_surface = surface
        locked.save(update_fields=["touch_surface", "updated_at"])
        return surface, pending, None, True

    fixed = bool(surface.get("fixed_profile"))
    error = NO_RESULT_ERROR if res.get("success") else describe_failure(res, profile_name, fixed_profile=fixed)
    quota = not res.get("success") and (
        force_quota or is_quota_error(f"{res.get('error') or ''}\n{res.get('output') or ''}")
    )
    tried = list(surface.get("tried_profiles") or []) + ([profile_id] if profile_id else [])
    # Festes Profil: Die Ausweichregel gilt für diese Prüfung nicht.
    if quota and not fixed and not surface.get("retry_of") and _settings().overlap_quota_fallback_enabled:
        nxt = _fallback_profile(profile_id, tried)
        if nxt is not None:
            claim_run_id = current_run_id or "pending"
            retry_info = f"{error.split(' – ')[0]} – neuer Versuch mit {nxt.get('name') or nxt.get('id')}."
            retry_extra = {
                "retry_of": profile_id,
                "tried_profiles": tried,
                **({"pending_start": pending} if pending else {}),
                "info": retry_info,
            }
            surface.update(
                retrying_from_run_id=claim_run_id,
                retry_started_at=timezone.now().isoformat(),
                retry_of=profile_id,
                tried_profiles=tried,
                info=retry_info,
            )
            locked.touch_surface = surface
            locked.save(update_fields=["touch_surface", "updated_at"])
            retry_spec = {
                "actor": surface.get("requested_by") or "",
                "profile": nxt,
                "extra": retry_extra,
                "claim_run_id": claim_run_id,
                "fallback_error": error,
                "tried": tried,
            }
            return surface, None, retry_spec, False

    surface.update(status="FAILED", error=error[:500], info="", tried_profiles=tried, quota_pause=bool(quota and fixed))
    surface.pop("retrying_from_run_id", None)
    surface.pop("retry_started_at", None)
    popped_pending = surface.pop("pending_start", None)
    if drop_pending_on_failure:
        if popped_pending:
            surface["start_note"] = failure_note or ORPHANED_PENDING_START_NOTE
        locked.touch_surface = surface
        locked.save(update_fields=["touch_surface", "updated_at"])
        return surface, None, None, False

    locked.touch_surface = surface
    locked.save(update_fields=["touch_surface", "updated_at"])
    return surface, popped_pending, None, False


def _run_quota_fallback(task: Task, retry_spec: Dict[str, Any]) -> None:
    """Startet den Ausweich-Lauf außerhalb der Sperre; scheitert der Start, wird sauber FAILED gespeichert."""
    try:
        start_analysis(
            task,
            actor=retry_spec["actor"],
            profile=retry_spec["profile"],
            extra=retry_spec["extra"],
        )
        return
    except Exception:
        logger.exception("[%s] Ausweich-Analyse fehlgeschlagen", task.task_key)
    pending = None
    with transaction.atomic():
        try:
            locked = _lock_task(task.pk)
        except Task.DoesNotExist:
            return
        surface = dict(locked.touch_surface or {})
        if surface.get("retrying_from_run_id") != retry_spec["claim_run_id"]:
            task.touch_surface = surface
            return
        pending = surface.pop("pending_start", None)
        surface.pop("retrying_from_run_id", None)
        surface.pop("retry_started_at", None)
        surface.update(
            status="FAILED",
            error=retry_spec["fallback_error"][:500],
            info="",
            tried_profiles=retry_spec["tried"],
            quota_pause=False,
        )
        locked.touch_surface = surface
        locked.save(update_fields=["touch_surface", "updated_at"])
    task.touch_surface = surface
    _trigger_pending_start(task, pending, analysis_ok=False)


def store_analysis_result(task: Task, res: Dict[str, Any], *, run_id: Optional[str] = None) -> None:
    expected_run_id = str(run_id or res.get("run_id") or "").strip()
    if not expected_run_id:
        in_memory = task.touch_surface if isinstance(task.touch_surface, dict) else {}
        if in_memory.get("status") == "RUNNING" and in_memory.get("run_id"):
            expected_run_id = str(in_memory["run_id"]).strip()

    parsed = parse_surface(res.get("output") or "") if res.get("success") else None
    pending = None
    retry_spec = None
    analysis_ok = False
    with transaction.atomic():
        try:
            locked = _lock_task(task.pk)
        except Task.DoesNotExist:
            return
        surface = dict(locked.touch_surface or {})
        current_run_id = str(surface.get("run_id") or "").strip()
        if (
            surface.get("status") != "RUNNING"
            or (expected_run_id and current_run_id != expected_run_id)
            or _retry_claim_active(surface)
        ):
            task.touch_surface = surface
            return
        surface, pending, retry_spec, analysis_ok = _commit_locked_outcome(
            locked,
            surface,
            res=res,
            parsed=parsed,
            current_run_id=current_run_id,
        )
    task.touch_surface = surface
    if retry_spec is not None:
        _run_quota_fallback(task, retry_spec)
        return
    _trigger_pending_start(task, pending, analysis_ok=analysis_ok)


def refresh_running_state(task: Task) -> Dict[str, Any]:
    """Gleicht eine als RUNNING markierte Analyse unter Sperre mit dem frischen Task- und Laufstand ab."""
    from apps.ai_assistant.models import AgentExecutionRun

    initial_surface = dict(task.touch_surface or {})
    if initial_surface.get("status") != "RUNNING":
        return initial_surface
    observed_run_id = str(initial_surface.get("run_id") or "").strip()
    if observed_run_id:
        pre_run = AgentExecutionRun.objects.filter(id=observed_run_id).first()
        if pre_run is not None and pre_run.status == "PENDING":
            fresh = Task.objects.filter(pk=task.pk).values_list("touch_surface", flat=True).first()
            if isinstance(fresh, dict):
                task.touch_surface = dict(fresh)
                return dict(fresh)
            return initial_surface

    pending = None
    retry_spec = None
    analysis_ok = False
    with transaction.atomic():
        try:
            locked = _lock_task(task.pk)
        except Task.DoesNotExist:
            return initial_surface
        surface = dict(locked.touch_surface or {})
        current_run_id = str(surface.get("run_id") or "").strip()
        if (
            surface.get("status") != "RUNNING"
            or current_run_id != observed_run_id
            or _retry_claim_active(surface)
        ):
            task.touch_surface = surface
            return surface
        run = AgentExecutionRun.objects.filter(id=current_run_id).first() if current_run_id else None
        if run is not None and run.status == "PENDING":
            task.touch_surface = surface
            return surface

        if run is None:
            surface.update(status="FAILED", error="Analyse-Lauf nicht gefunden.", info="", quota_pause=False)
            surface.pop("retrying_from_run_id", None)
            surface.pop("retry_started_at", None)
            if surface.pop("pending_start", None):
                surface["start_note"] = ORPHANED_PENDING_START_NOTE
            locked.touch_surface = surface
            locked.save(update_fields=["touch_surface", "updated_at"])
        elif run.status == "SUCCESS":
            run_res = {"success": True, "output": run.summary or ""}
            parsed = parse_surface(run_res["output"])
            surface, pending, retry_spec, analysis_ok = _commit_locked_outcome(
                locked,
                surface,
                res=run_res,
                parsed=parsed,
                current_run_id=current_run_id,
            )
        elif run.status == "CANCELLED" or run.cli_outcome == "ABGEBROCHEN":
            reason_text = (run.summary or "").strip() or "Analyse-Lauf wurde abgebrochen."
            error = describe_failure(
                {"error": reason_text},
                _profile_name(surface.get("profile_id") or ""),
                fixed_profile=bool(surface.get("fixed_profile")),
            )
            surface.update(status="FAILED", error=error[:500], info="", quota_pause=False)
            surface.pop("retrying_from_run_id", None)
            surface.pop("retry_started_at", None)
            if surface.pop("pending_start", None):
                surface["start_note"] = CANCELLED_PENDING_START_NOTE
            locked.touch_surface = surface
            locked.save(update_fields=["touch_surface", "updated_at"])
        else:
            surface, pending, retry_spec, analysis_ok = _commit_locked_outcome(
                locked,
                surface,
                res={"success": False, "error": run.summary or ""},
                parsed=None,
                current_run_id=current_run_id,
                drop_pending_on_failure=True,
                failure_note=ORPHANED_PENDING_START_NOTE,
                force_quota=(run.cli_outcome == "KONTINGENT"),
            )

    task.touch_surface = surface
    if retry_spec is not None:
        _run_quota_fallback(task, retry_spec)
        return dict(task.touch_surface or {})
    if pending:
        _trigger_pending_start(task, pending, analysis_ok=analysis_ok)
        task.refresh_from_db(fields=["touch_surface"])
        return dict(task.touch_surface or {})
    return surface


def start_analysis(
    task: Task,
    actor: str = "",
    profile: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
    fixed_profile: bool = False,
):
    """Startet die Analyse. `fixed_profile`: bei erschöpftem Kontingent nicht auf ein anderes Profil ausweichen."""
    from apps.ai_assistant.router import start_background_cli_run
    from apps.ai_assistant.prompt_data import data_block, is_external_task
    from apps.ai_assistant.sandbox_service import worker_for_worktree
    from apps.ai_assistant.worker_selection import read_only_refusal

    if reason := read_only_refusal(task.project_id, worker_for_worktree(task)):
        raise AnalysisProfileError(reason)
    profile = profile or resolve_analysis_profile()
    profile_id = str(profile.get("id") or profile.get("adapter"))
    repo = repo_path_of(task)
    title, description = task.title, (task.description or "-")[:6000]
    if is_external_task(task):
        title, description = data_block(title), data_block(description)
    run = start_background_cli_run(
        task=task,
        cli=profile_id,
        prompt=ANALYSIS_PROMPT.format(
            key=task.task_key, title=title, description=description
        ),
        timeout_sec=600,
        auto_wake=True,
        use_repo_context=True,
        # im Task-Worktree, damit auch eine fehlgeleitete KI nichts am Haupt-Repo ändert
        use_isolated_worktree=True,
        cwd=repo,
        repo_override=repo,
        actor=actor,
        skill="none",
        title=f"Berührungsfläche ermitteln ({profile.get('name') or profile_id}): {task.title[:80]}",
        post_process="touch_surface",
        read_only=True,
    )
    task.touch_surface = {
        "status": "RUNNING",
        "run_id": str(run.id),
        "requested_at": timezone.now().isoformat(),
        "requested_by": actor,
        "profile_id": profile_id,
        "fixed_profile": bool(fixed_profile),
        "files": [],
        "symbols": [],
        **(extra or {}),
    }
    task.save(update_fields=["touch_surface", "updated_at"])
    return run


# ---------------------------------------------------------------------------
# Überschneidungen
# ---------------------------------------------------------------------------

def _worktree_files(task: Task) -> List[str]:
    from apps.ai_assistant.sandbox_service import TaskWorktreeService

    try:
        status = TaskWorktreeService().get_worktree_status(task, repo_path_override=repo_path_of(task))
    except Exception as exc:  # Worker schläft o. Ä. – dann nur die geschätzte Fläche nutzen
        logger.info("Worktree-Status für %s nicht abrufbar: %s", task.task_key, exc)
        return []
    if not status.get("exists"):
        return []
    return _clean_list(status.get("changed_files"))


DEFAULT_DOC_FILE_PATTERNS = "*.md"


def doc_file_patterns() -> List[str]:
    """Dateimuster, die bei der Überschneidungsprüfung nur als Hinweis zählen (z. B. gemeinsame README)."""
    raw = getattr(_settings(), "overlap_doc_file_patterns", DEFAULT_DOC_FILE_PATTERNS) or ""
    return [p.strip().lower() for p in re.split(r"[,\s]+", raw) if p.strip()]


def is_doc_file(path: str, patterns: List[str]) -> bool:
    """Muster ohne Schrägstrich gelten für den Dateinamen, mit Schrägstrich für den ganzen Pfad."""
    norm = (path or "").replace("\\", "/").lower()
    name = norm.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(norm if "/" in pattern else name, pattern) for pattern in patterns)


def _norm_symbol(sym: str) -> str:
    return sym.split("(")[0].strip().lower()


def open_blockers(task: Task) -> List[Task]:
    """Vorgänger („blockiert“), deren Code noch nicht in main ist. Ein gemergter Pull-Request genügt."""
    from .plan_order import is_settled

    links = TaskLink.objects.filter(target_task=task, link_type="BLOCKS").select_related("source_task")
    return [l.source_task for l in links if not is_settled(l.source_task)]


def _parallel_ids(task: Task) -> set:
    decision = task.overlap_decision or {}
    entries = decision.get("history") or []
    return set(decision.get("parallel_task_ids") or []) | {
        str(t) for e in entries if e.get("action") == "PARALLEL" for t in e.get("task_ids", [])
    }


def _overlap_candidates(task: Task):
    """Tasks derselben effektiven Ziel-Anwendung oder desselben Legacy-Projekts."""
    from apps.projects.models_applications import ProjectApplication, task_application

    candidates = Task.objects.exclude(id=task.id)
    application = task_application(task)
    if application is not None:
        primary_projects = ProjectApplication.objects.filter(
            application=application, is_primary=True,
        ).values("project_id")
        return candidates.filter(
            Q(application=application) | Q(application__isnull=True, project_id__in=primary_projects)
        )
    if task.project_id:
        return candidates.filter(project_id=task.project_id, application__isnull=True)
    return candidates.none()


def _decided_ids(task: Task) -> set:
    """„Bewusst parallel“ gilt in beide Richtungen: auch, wenn der andere Task die Entscheidung trägt."""
    decided = _parallel_ids(task)
    me = str(task.id)
    others = _overlap_candidates(task).filter(status__in=ACTIVE_STATUSES).only("id", "overlap_decision")
    decided |= {str(o.id) for o in others if me in _parallel_ids(o)}
    return decided


def find_overlaps(task: Task, with_worktrees: bool = True) -> List[Dict[str, Any]]:
    """Ungemergte laufende Tasks mit gemeinsamen Dateien. `hint_only`: nur gemeinsame Doku-Dateien."""
    patterns = doc_file_patterns()
    surface = task.touch_surface or {}
    my_files = set(surface.get("files") or [])
    my_symbols = {_norm_symbol(s) for s in surface.get("symbols") or []}
    if not my_files:
        return []
    others = (
        _overlap_candidates(task).filter(status__in=ACTIVE_STATUSES, forgejo_pr_merged=False)
        .select_related("project", "application", "release")
    )
    result: List[Dict[str, Any]] = []
    for other in others:
        o_surface = other.touch_surface or {}
        planned = set(o_surface.get("files") or [])
        actual = set(_worktree_files(other)) if with_worktrees else set()
        files = sorted(my_files & (planned | actual))
        if not files:
            continue
        o_symbols = {_norm_symbol(s) for s in o_surface.get("symbols") or []}
        doc_files = [f for f in files if is_doc_file(f, patterns)]
        result.append(
            {
                "task_id": str(other.id),
                "task_key": other.task_key,
                "title": other.title,
                "status": other.status,
                "release_version": other.release.version if other.release_id else None,
                "files": files,
                "doc_files": doc_files,
                "hint_only": len(doc_files) == len(files),
                "symbols": sorted(my_symbols & o_symbols),
                "source": "Worktree" if set(files) & actual else "Analyse",
            }
        )
    return result


def overlap_state(task: Task, with_worktrees: bool = True) -> Dict[str, Any]:
    cfg = _settings()
    # Eine Prüfaufgabe ändert nichts im Repository: keine Berührungsfläche, keine Überschneidung.
    # Die Reihenfolge (Blocker) gilt für sie wie für jede andere Aufgabe.
    is_check = getattr(task, "task_kind", "UMSETZUNG") == "PRUEFUNG"
    applies = bool(cfg.overlap_check_enabled and repo_path_of(task)) and not is_check
    surface = refresh_running_state(task) if applies else dict(task.touch_surface or {})
    blockers = open_blockers(task) if applies or (is_check and cfg.overlap_check_enabled) else []
    found = find_overlaps(task, with_worktrees) if applies and surface.get("status") == "DONE" else []
    overlaps = [o for o in found if not o["hint_only"]]
    doc_hints = [o for o in found if o["hint_only"]]
    merged_overlaps = (
        find_merged_overlaps(task, with_worktrees=with_worktrees)
        if applies and (surface.get("status") == "DONE" or with_worktrees)
        else []
    )
    # „Nacheinander“ ist eine Entscheidung: diese Tasks sind Blocker, nicht mehr offen zu entscheiden
    decided = _decided_ids(task) | {str(b.id) for b in blockers}
    unresolved = [o for o in overlaps if o["task_id"] not in decided]
    decision = task.overlap_decision or {}
    skipped = decision.get("action") == "SKIP"
    needs_analysis = applies and surface.get("status") != "DONE" and not skipped
    # Nachbesserung auf dem bestehenden Stand: keine neue Prüfung, keine neue Entscheidung (Blocker gelten weiter)
    from .rework import is_rework, public_state

    rework_start = applies and is_rework(task)
    return {
        "enabled": applies,
        "is_check_task": is_check,
        "allow_parallel": bool(cfg.overlap_allow_parallel),
        "surface": {
            "status": surface.get("status") or "NONE",
            "files": surface.get("files") or [],
            "symbols": surface.get("symbols") or [],
            "note": surface.get("note") or "",
            "error": surface.get("error") or "",
            "info": surface.get("info") or "",
            "profile_id": surface.get("profile_id") or "",
            "fixed_profile": bool(surface.get("fixed_profile")),
            "quota_pause": bool(surface.get("quota_pause")),
            "analyzed_at": surface.get("analyzed_at"),
            "synced_main_at": surface.get("synced_main_at"),
            "run_id": surface.get("run_id"),
            "pending_start": bool(surface.get("pending_start")) and surface.get("status") == "RUNNING",
            "start_note": surface.get("start_note") or "",
        },
        "blockers": [
            {"task_id": str(b.id), "task_key": b.task_key, "title": b.title, "status": b.status} for b in blockers
        ],
        "overlaps": overlaps,
        "doc_hints": doc_hints,
        "merged_overlaps": merged_overlaps,
        "unresolved_task_ids": [o["task_id"] for o in unresolved],
        "decision": decision,
        "needs_analysis": needs_analysis,
        "auto_start": bool(cfg.overlap_auto_start_enabled),
        "rework": public_state(task, rework_start),
        "can_start": (
            not blockers
            if is_check or rework_start
            else (applies is False or (not blockers and not unresolved and not needs_analysis))
        ),
    }


def unresolved_overlap_reason(state: Dict[str, Any]) -> str:
    ids = state["unresolved_task_ids"]
    overlaps = {overlap["task_id"]: overlap for overlap in state["overlaps"]}
    keys = {task_id: overlaps.get(task_id, {}).get("task_key") for task_id in ids}
    missing_keys = [task_id for task_id, key in keys.items() if not key]
    if missing_keys:
        for task in Task.objects.filter(pk__in=missing_keys).only("id", "task_number", "title"):
            keys[str(task.pk)] = task.task_key or task.title
    labels = ", ".join(keys[task_id] or overlaps.get(task_id, {}).get("title") or task_id for task_id in ids)
    return f"Überschneidung mit {labels} ist noch nicht entschieden (nacheinander, zusammenlegen oder bewusst parallel)."


def start_block_reason(task: Task) -> Optional[str]:
    """Grund, warum der Task (noch) nicht nach „In Arbeit“ darf – None, wenn alles klar ist."""
    state = overlap_state(task)
    if not state["enabled"] and not (state.get("is_check_task") and state["blockers"]):
        return None
    if state["blockers"]:
        keys = ", ".join(b["task_key"] or b["title"] for b in state["blockers"])
        return f"Der Task wartet auf {keys} (nacheinander umsetzen). Er kann starten, sobald diese in main (geschlossen) sind."
    if state["rework"]["eligible"]:
        return None
    if state["needs_analysis"]:
        return "Bitte zuerst die Überschneidungsprüfung durchführen (Berührungsfläche ermitteln)."
    if state["unresolved_task_ids"]:
        return unresolved_overlap_reason(state)
    return None


# ---------------------------------------------------------------------------
# Entscheidung des PO
# ---------------------------------------------------------------------------

class OverlapDecisionError(ValueError):
    pass


def _ids(values: Iterable) -> List[str]:
    return [str(v) for v in values]


def _lock_task(task_id) -> Task:
    """
    Sperrt die Task-Zeile für die laufende Transaktion und liefert den frischen DB-Stand.

    Das No-op-UPDATE holt vor dem Lesen die Schreibsperre – auf PostgreSQL die Zeilensperre,
    auf SQLite (dort ignoriert ``select_for_update``) die Datenbank-Schreibsperre. So liest eine
    zweite gleichzeitige Entscheidung erst, wenn die erste festgeschrieben ist.
    """
    Task.objects.filter(pk=task_id).update(overlap_decision=F("overlap_decision"))
    return Task.objects.select_for_update(of=("self",)).select_related("project").get(pk=task_id)


def decide(task: Task, action: str, task_ids: List[str], reason: str, actor: str = "") -> Dict[str, Any]:
    """
    Speichert die PO-Entscheidung atomar: Verknüpfungen, Statuswechsel und Historie gemeinsam
    in einer Transaktion auf dem gesperrten, frisch gelesenen Task (TW-256). Gleichzeitige
    Entscheidungen für denselben Task laufen nacheinander und hängen beide an die Historie an.
    """
    with transaction.atomic():
        locked = _lock_task(task.pk)
        _decide_locked(locked, action, task_ids, reason, actor)
    # Aufrufer-Instanz auf den gespeicherten Stand bringen (kein veraltetes overlap_decision).
    task.overlap_decision = locked.overlap_decision
    task.status = locked.status
    task.completed_at = locked.completed_at
    return overlap_state(locked, with_worktrees=action in ("SEQUENTIAL", "PARALLEL"))


def _decide_locked(task: Task, action: str, task_ids: List[str], reason: str, actor: str) -> None:
    cfg = _settings()
    reason = (reason or "").strip()
    ids = _ids(task_ids)
    others = list(_overlap_candidates(task).filter(id__in=ids))
    now = timezone.now().isoformat()

    if action == "SEQUENTIAL":
        if not others:
            raise OverlapDecisionError("Bitte mindestens einen Task auswählen, auf den gewartet werden soll.")
        for other in others:
            TaskLink.objects.get_or_create(source_task=other, target_task=task, link_type="BLOCKS")
    elif action == "COMBINE":
        if len(others) != 1:
            raise OverlapDecisionError("Zusammenlegen geht nur mit genau einem anderen Task.")
        target = Task.objects.select_for_update().get(pk=others[0].pk)
        others = [target]
        addition = (
            f"\n\n---\nZusammengelegt aus {task.task_key or task.title} ({now[:10]}{', ' + actor if actor else ''}):\n"
            f"{task.title}\n{task.description or ''}"
        )
        target.description = (target.description or "") + addition
        target.save(update_fields=["description", "updated_at"])
        TaskLink.objects.get_or_create(source_task=task, target_task=target, link_type="DUPLICATES")
        task.status = "WONT_DO"
        task.completed_at = None
    elif action == "PARALLEL":
        if not cfg.overlap_allow_parallel:
            raise OverlapDecisionError("„Bewusst parallel“ ist in den Einstellungen abgeschaltet.")
        if len(reason) < 10:
            raise OverlapDecisionError("Bitte kurz begründen, warum parallel gearbeitet werden kann (mind. 10 Zeichen).")
        if not others:
            raise OverlapDecisionError("Bitte die Tasks auswählen, mit denen parallel gearbeitet wird.")
        for other in others:
            TaskLink.objects.get_or_create(source_task=task, target_task=other, link_type="RELATES_TO")
    elif action == "SKIP":
        if not cfg.overlap_allow_parallel:
            raise OverlapDecisionError("Starten ohne Prüfung ist in den Einstellungen abgeschaltet.")
        if len(reason) < 10:
            raise OverlapDecisionError("Bitte begründen, warum ohne Prüfung gestartet wird (mind. 10 Zeichen).")
    else:
        raise OverlapDecisionError("Unbekannte Entscheidung.")

    decision = task.overlap_decision or {}
    history = list(decision.get("history") or [])
    entry = {"action": action, "task_ids": [str(o.id) for o in others], "reason": reason, "by": actor, "at": now}
    parallel_ids = _parallel_ids(task)
    if action == "PARALLEL":
        parallel_ids.update(entry["task_ids"])
    history.append(entry)
    task.overlap_decision = {**decision, **entry, "history": history[-20:], "parallel_task_ids": sorted(parallel_ids)}
    task.save()



# ---------------------------------------------------------------------------
# Vorab-Prüfung „Beschreibung evtl. veraltet“ vor dem KI-Start
# ---------------------------------------------------------------------------

_DESC_FILE_RE = re.compile(
    r"(?<![A-Za-z0-9_/-])((?:backend|frontend|scripts|docker|docs|openshift|\.forgejo)/[A-Za-z0-9_./-]+\.[A-Za-z0-9]+)"
)


def task_surface_files(task: Task, with_worktrees: bool = True) -> List[str]:
    """
    Liefert dieselbe Dateiliste („Berührungsfläche“), die die Überschneidungsprüfung Stufe 1+2
    verwendet (geplante Dateien aus touch_surface + tatsächliche Worktree-Dateien), ergänzt um
    explizit in der Beschreibung genannte Repo-Dateipfade als Fallback.
    """
    surface = task.touch_surface or {}
    planned = _clean_list(surface.get("files"))
    actual = _worktree_files(task) if with_worktrees else []
    combined = _clean_list([*planned, *actual])
    if combined:
        return combined
    mentioned = _DESC_FILE_RE.findall(task.description or "")
    return _clean_list(mentioned)


def _call_worker_changes_since(
    repo_path: str, since_commit: str = "", timeout: float = 6.0, *, task=None
) -> Dict[str, Any]:
    """Fragt die Git-Route ``/repo/changes-since`` des Workers ab (weckt ihn NIE auf)."""
    import requests
    from apps.ai_assistant.models_workers import WorkerConfigurationError
    from apps.ai_assistant.sandbox_service import worker_for_worktree
    from apps.ai_assistant.worker_service import WorkerRepoError, WorkerService, worker_repo_path

    bound = worker_for_worktree(task)
    try:
        worker = WorkerService(bound)
        problem = worker.worker.config_problem if worker.worker and not worker.is_off else ""
    except WorkerConfigurationError as exc:
        problem = str(exc)
    if problem:
        return {
            "supported": True, "success": False, "worker_sleeping": False,
            "message": f"{problem} Vorab-Prüfung übersprungen.",
        }
    if bound:
        try:
            repo_path = worker_repo_path(bound, task)
        except WorkerRepoError as exc:
            return {"supported": False, "success": False, "message": str(exc)}
    status = worker.display_status(timeout=0.8)
    if not status.get("is_awake"):
        if status.get("always_on") or worker.is_off is True:
            return {
                "supported": True, "success": False, "worker_sleeping": False,
                "message": f"{status['status_detail']} Vorab-Prüfung übersprungen.",
            }
        return {
            "supported": True,
            "success": False,
            "worker_sleeping": True,
            "message": "Worker schläft – Vorab-Prüfung übersprungen.",
        }
    try:
        resp = requests.post(
            f"{worker.base_url}/repo/changes-since",
            json={"repo_path": repo_path, "since_commit": since_commit},
            headers=worker.auth_headers(),
            allow_redirects=False,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return {
                "supported": False,
                "success": False,
                "message": f"Worker-Route /repo/changes-since nicht verfügbar (HTTP {resp.status_code}).",
            }
        return resp.json()
    except Exception as exc:
        return {
            "supported": True,
            "success": False,
            "message": f"Worker nicht erreichbar ({type(exc).__name__}).",
        }


def resolve_current_main_commit(task: Task) -> str:
    """
    Ermittelt best-effort den aktuellen origin/main-SHA über den Worker (ohne Aufwecken,
    blockiert nie das Speichern des Tasks).
    """
    repo = repo_path_of(task)
    if not repo:
        return ""
    res = _call_worker_changes_since(repo, since_commit="", timeout=3.0, task=task)
    if res.get("success") and res.get("main_commit"):
        return str(res["main_commit"]).strip()[:64]
    return ""


def check_task_description_freshness(task: Task) -> Dict[str, Any]:
    """
    Prüft vor dem KI-Start, ob seit ``task.refined_at_commit`` Dateien aus der Berührungsfläche
    des Tasks auf ``origin/main`` geändert wurden. Niemals blockierend: fehlt der Commit oder
    schläft der Worker, wird ``stale=False`` mit Hinweistext geliefert.
    """
    since = (task.refined_at_commit or "").strip()
    repo = repo_path_of(task)
    if not repo:
        return {
            "stale": False,
            "changed_files": [],
            "since_commit": since,
            "main_commit": "",
            "message": "Am Projekt ist kein Repository-Pfad hinterlegt.",
        }
    if not since:
        return {
            "stale": False,
            "changed_files": [],
            "since_commit": "",
            "main_commit": "",
            "message": "Kein Schärfungs-Commit am Task gespeichert – Aktualität vorab nicht prüfbar.",
        }

    res = _call_worker_changes_since(repo, since_commit=since, timeout=6.0, task=task)
    if res.get("worker_sleeping") or not res.get("success"):
        return {
            "stale": False,
            "changed_files": [],
            "since_commit": since,
            "main_commit": str(res.get("main_commit") or ""),
            "message": str(res.get("message") or "Worker schläft – Vorab-Prüfung übersprungen."),
        }

    main_commit = str(res.get("main_commit") or "")
    if not res.get("commit_found", True):
        return {
            "stale": False,
            "changed_files": [],
            "since_commit": since,
            "main_commit": main_commit,
            "message": str(res.get("message") or "Schärfungs-Commit im Repository nicht gefunden."),
        }

    surface_files = set(task_surface_files(task, with_worktrees=True))
    if not surface_files:
        return {
            "stale": False,
            "changed_files": [],
            "since_commit": since,
            "main_commit": main_commit,
            "message": "Noch keine Berührungsfläche für diesen Task hinterlegt.",
        }

    repo_changed = set(_clean_list(res.get("changed_files") or []))
    affected = sorted(surface_files & repo_changed)
    if not affected:
        return {
            "stale": False,
            "changed_files": [],
            "since_commit": since,
            "main_commit": main_commit,
            "message": "Seit dem Schärfen wurden keine betroffenen Dateien auf main geändert.",
        }

    return {
        "stale": True,
        "changed_files": affected,
        "since_commit": since,
        "main_commit": main_commit,
        "message": (
            f"Beschreibung evtl. veraltet – seit dem Schärfen wurden {len(affected)} "
            f"betroffene Datei(en) auf main geändert."
        ),
    }


# ---------------------------------------------------------------------------
# Überschneidungsprüfung Stufe 3: Release-Reihenfolge & bereits gemergte Tasks
# ---------------------------------------------------------------------------

def _parse_iso_dt(val: Any):
    if not val:
        return None
    from django.utils.dateparse import parse_datetime

    try:
        dt = parse_datetime(str(val))
    except Exception:
        return None
    if dt is not None and timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _task_merge_baseline(task: Task):
    """Zeitpunkt, ab dem nach main gemergte Nachbar-Tasks für diesen Task neu sind."""
    surface = task.touch_surface or {}
    candidates = [
        _parse_iso_dt(surface.get("synced_main_at")),
        _parse_iso_dt(surface.get("analyzed_at")),
        task.created_at,
    ]
    valid = [c for c in candidates if c is not None]
    return max(valid) if valid else None


def find_merged_overlaps(task: Task, with_worktrees: bool = False) -> List[Dict[str, Any]]:
    """
    Findet Tasks derselben Ziel-Anwendung bzw. desselben Legacy-Projekts, die NACH der Analyse bzw. dem letzten main-Abgleich
    dieses Tasks bereits nach main übernommen/geschlossen wurden und dieselben Dateien berühren.
    """
    if not (task.project_id or task.application_id):
        return []
    my_files = set(task_surface_files(task, with_worktrees=with_worktrees))
    if not my_files:
        return []
    my_symbols = {_norm_symbol(s) for s in (task.touch_surface or {}).get("symbols") or []}
    baseline = _task_merge_baseline(task)
    patterns = doc_file_patterns()

    merged_qs = (
        _overlap_candidates(task)
        # Erledigt ohne je einen PR (Spike, reine Klärung) bringt keinen Code nach main → kein Fehlalarm
        .filter(Q(forgejo_pr_merged=True) | Q(status__in=("CLOSED", "DONE"), forgejo_pr_number__isnull=False))
        .select_related("release")
        .order_by("-completed_at", "-updated_at")
    )
    result: List[Dict[str, Any]] = []
    for other in merged_qs:
        merged_at = other.completed_at or other.updated_at
        if baseline and merged_at and merged_at <= baseline:
            continue
        o_surface = other.touch_surface or {}
        o_files = set(_clean_list(o_surface.get("files")))
        if not o_files:
            o_files = set(_clean_list(_DESC_FILE_RE.findall(other.description or "")))
        files = sorted(my_files & o_files)
        # Nur gemeinsame Doku-Dateien (z. B. README) sind kein Grund, den Merge anzuhalten.
        if not files or all(is_doc_file(f, patterns) for f in files):
            continue
        o_symbols = {_norm_symbol(s) for s in o_surface.get("symbols") or []}
        result.append(
            {
                "task_id": str(other.id),
                "task_key": other.task_key,
                "title": other.title,
                "status": other.status,
                "release_version": other.release.version if other.release_id else None,
                "files": files,
                "symbols": sorted(my_symbols & o_symbols),
                "merged_at": merged_at.isoformat() if merged_at else None,
            }
        )
    return result


def _merge_commit_of(task: Task, repo: str, next_timeout) -> str:
    """Merge-Commit des anderen Tasks. KIKokon speichert ihn nicht, er steht nur am Pull-Request auf dem Git-Server."""
    from apps.git_server import GitServerError, git_server, server_name
    from apps.git_server.shared import COMMIT_SHA

    if not task.forgejo_pr_number:
        raise GitServerError("Am Task ist kein Pull-Request gespeichert.")
    if git_server().repo_id(task) != repo:
        raise GitServerError("Der Task nutzt ein anderes Repository.")
    key = f"overlap:merge-commit:{repo}:{task.forgejo_pr_number}"
    commit = cache.get(key)
    if commit is None:
        pr = git_server().get_pull(task, timeout=next_timeout())
        if not pr["merged"]:
            raise GitServerError(f"PR #{pr['number']} ist laut {server_name()} nicht gemergt.")
        commit = str(pr["merge_commit_sha"]).lower()
        if not COMMIT_SHA.fullmatch(commit):
            raise GitServerError(f"{server_name()} nennt für PR #{pr['number']} keinen Merge-Commit.")
        cache.set(key, commit, CONTAINED_CACHE_SECONDS)
    return commit


def drop_contained_overlaps(
    task: Task, overlaps: List[Dict[str, Any]], head_sha: str = "",
) -> List[Dict[str, Any]]:
    """
    TW-822: Entfernt Tasks, deren Merge-Commit nachweislich Vorfahre des aktuellen PR-Kopfs ist. Ohne Nachweis bleibt
    der Eintrag stehen und nennt in ``check_error`` den Grund. Fragt den Git-Server ab, daher nie in einer
    Datenbank-Transaktion aufrufen. Abstammung ändert sich nie, das Ergebnis gilt deshalb je PR-Kopf.
    """
    from requests.exceptions import RequestException

    from apps.git_server import GitServerError, git_server

    if not overlaps:
        return []
    remaining: List[Dict[str, Any]] = []
    others = Task.objects.select_related("project", "application").in_bulk([o["task_id"] for o in overlaps])
    others = {str(pk): other for pk, other in others.items()}
    deadline = time.monotonic() + CONTAINED_BUDGET_SECONDS
    stop_reason = ""

    def next_timeout() -> tuple[float, float]:
        """Zeitlimit (Verbinden, Lesen) des nächsten Aufrufs. Nach einem Ausfall oder abgelaufener Zeit keiner mehr."""
        nonlocal stop_reason
        left = deadline - time.monotonic()
        if not stop_reason and left < 0.5:
            stop_reason = "Die Abfrage beim Git-Server dauert zu lange."
        if stop_reason:
            raise GitServerError(stop_reason)
        connect = min(3, left / 2)
        return connect, min(10, left - connect)

    for overlap in overlaps:
        error = ""
        contained = False
        try:
            server = git_server()
            repo = server.repo_id(task)
            head_sha = (head_sha or server.get_pull(task, timeout=next_timeout())["head_sha"]).lower()
            commit = _merge_commit_of(others[overlap["task_id"]], repo, next_timeout)
            key = f"overlap:contained:{repo}:{head_sha}:{commit}"
            contained = cache.get(key)
            if contained is None:
                contained = server.is_ancestor(task, commit, head_sha, next_timeout=next_timeout)
                cache.set(key, contained, CONTAINED_CACHE_SECONDS)
        except GitServerError as exc:
            contained = False
            error = " ".join(str(exc).split())[:200]
            if isinstance(exc.__cause__, RequestException) or not head_sha:
                stop_reason = error  # Der Server oder der eigene PR fehlt: keine weiteren Aufrufe, Nachweise gelten weiter
        except Exception:  # Eine Merge-Sperre darf an einer unerwarteten Antwort nicht verloren gehen
            contained = False
            logger.exception("[%s] Merge-Commit eines überlappenden Tasks nicht prüfbar", task.task_key)
            error = "Unerwarteter Fehler bei der Abfrage des Git-Servers."
        if not contained:
            remaining.append({**overlap, "check_error": error})
    return remaining


def release_sort_key(rel) -> tuple:
    """Deterministische Reihenfolge für ProjectRelease: explizites order -> target_date -> created_at."""
    return (
        rel.order is None,
        int(rel.order) if rel.order is not None else 0,
        rel.target_date is None,
        rel.target_date.isoformat() if rel.target_date else "",
        rel.created_at.isoformat() if rel.created_at else "",
    )


def find_earlier_open_releases(task: Task) -> List[Dict[str, Any]]:
    """
    Liefert alle noch nicht auf Prod ausgelieferten Releases derselben Release-Reihenfolge
    (Ziel-Anwendung bzw. Projekt ohne Hauptanwendung), die laut Reihenfolge
    (order / target_date / created_at) VOR dem Merge-Release dieses Tasks liegen.
    Tasks ohne Release oder Tasks im frühesten offenen Release liefern [].
    """
    from apps.projects.models import ProjectRelease
    from apps.projects.services_release_merge import release_scope, task_merge_release

    my_rel = task_merge_release(task)
    if my_rel is None or my_rel.status == "DEPLOYED_PROD":
        return []

    my_key = release_sort_key(my_rel)
    # Haben beide weder order noch target_date, entscheidet created_at; bei gleichem order+target_date nicht künstlich sperren
    open_rels = (
        ProjectRelease.objects.filter(release_scope(my_rel))
        .exclude(status="DEPLOYED_PROD")
        .exclude(id=my_rel.id)
        .prefetch_related("tasks")
    )
    earlier: List[tuple] = []
    for rel in open_rels:
        r_key = release_sort_key(rel)
        # Strikt früher in order oder target_date, oder (wenn beide weder order noch target_date haben) früher angelegt
        strictly_earlier = False
        if (r_key[0], r_key[1]) < (my_key[0], my_key[1]):
            strictly_earlier = True
        elif (r_key[0], r_key[1]) == (my_key[0], my_key[1]):
            if (r_key[2], r_key[3]) < (my_key[2], my_key[3]):
                strictly_earlier = True
            elif r_key[0] is True and r_key[2] is True and my_key[0] is True and my_key[2] is True:
                strictly_earlier = r_key[4] < my_key[4]
        if strictly_earlier:
            rel_tasks = list(rel.tasks.all())
            open_count = sum(1 for t in rel_tasks if t.status not in FINISHED_STATUSES)
            earlier.append(
                (
                    r_key,
                    {
                        "id": str(rel.id),
                        "version": rel.version,
                        "title": rel.title,
                        "status": rel.status,
                        "order": rel.order,
                        "target_date": rel.target_date.isoformat() if rel.target_date else None,
                        "tasks_total": len(rel_tasks),
                        "tasks_open": open_count,
                    },
                )
            )
    earlier.sort(key=lambda item: item[0])
    return [item[1] for item in earlier]


def merge_check_state(task: Task, with_worktrees: bool = False, head_sha: str = "") -> Dict[str, Any]:
    """
    Überschneidungsprüfung Stufe 3 vor „PR mergen“:
    Prüft (1) offene Blocker-Tasks, (2) frühere noch nicht ausgelieferte Releases im Projekt
    und (3) inzwischen nach main gemergte Tasks mit gleicher Berührungsfläche, die im PR-Stand fehlen.
    head_sha: schon abgerufener PR-Kopf; leer = wird bei Bedarf vom Git-Server geholt.
    """
    cfg = _settings()
    enabled = bool(getattr(cfg, "release_order_check_enabled", True))
    allow_override = bool(getattr(cfg, "release_order_allow_override", True))

    if not enabled:
        return {
            "enabled": False,
            "ok_to_merge": True,
            "requires_override": False,
            "allow_override": allow_override,
            "task_release": (
                {
                    "id": str(task.release.id),
                    "version": task.release.version,
                    "title": task.release.title,
                    "order": task.release.order,
                    "target_date": task.release.target_date.isoformat() if task.release.target_date else None,
                }
                if task.release_id and task.release
                else None
            ),
            "blockers": [],
            "earlier_open_releases": [],
            "merged_overlaps": [],
            "reasons": [],
        }

    # Eine Prüfaufgabe bringt keinen Code nach main. Sie hält die Übernahme eines Nachfolgers nicht auf.
    blockers_objs = [
        blocker for blocker in open_blockers(task)
        if not blocker.forgejo_pr_merged and getattr(blocker, "task_kind", "UMSETZUNG") != "PRUEFUNG"
    ]
    blockers = [
        {"task_id": str(b.id), "task_key": b.task_key, "title": b.title, "status": b.status}
        for b in blockers_objs
    ]
    earlier_releases = find_earlier_open_releases(task)
    merged_overlaps = (
        drop_contained_overlaps(task, find_merged_overlaps(task, with_worktrees=with_worktrees), head_sha)
        if repo_path_of(task)
        else []
    )

    reasons: List[str] = []
    if blockers:
        keys = ", ".join(b["task_key"] or b["title"] for b in blockers)
        reasons.append(f"Wartet laut Reihenfolge noch auf {keys} (noch nicht in main).")
    if earlier_releases:
        rel_labels = ", ".join(f"{r['version']} ({r['title']})" for r in earlier_releases)
        my_ver = task.release.version if task.release_id and task.release else "späterem Release"
        reasons.append(
            f"Task gehört zu Release {my_ver}, aber frühere Releases sind noch nicht auf Prod ausgeliefert: {rel_labels}."
        )
    if merged_overlaps:
        ov_labels = ", ".join(
            f"{o['task_key'] or o['title']} ({', '.join(o['files'][:3])})" for o in merged_overlaps
        )
        reasons.append(
            f"Seit der Analyse wurden überlappende Tasks nach main gemergt: {ov_labels}. "
            f"Empfehlung: zuerst „Mit main abgleichen“ und den PR aktualisieren."
        )
        unchecked: Dict[str, List[str]] = {}
        for o in merged_overlaps:
            if o["check_error"]:
                unchecked.setdefault(o["check_error"], []).append(o["task_key"] or o["title"])
        reasons += [
            f"Ob der PR sie schon enthält, war nicht prüfbar: {', '.join(keys)}. Grund: {error}"
            for error, keys in unchecked.items()
        ]

    ok_to_merge = len(reasons) == 0
    return {
        "enabled": True,
        "ok_to_merge": ok_to_merge,
        "requires_override": not ok_to_merge,
        "allow_override": allow_override,
        "task_release": (
            {
                "id": str(task.release.id),
                "version": task.release.version,
                "title": task.release.title,
                "order": task.release.order,
                "target_date": task.release.target_date.isoformat() if task.release.target_date else None,
            }
            if task.release_id and task.release
            else None
        ),
        "blockers": blockers,
        "earlier_open_releases": earlier_releases,
        "merged_overlaps": merged_overlaps,
        "reasons": reasons,
    }


def record_merge_override(task: Task, reason: str, check: Dict[str, Any], actor: str = "") -> None:
    """Protokolliert die bewusste PO-Freigabe beim PR-Merge am Task und als Kommentar."""
    from apps.collaboration.models import Comment

    clean_reason = (reason or "").strip()
    now = timezone.now().isoformat()
    history = list((task.overlap_decision or {}).get("history", []))
    entry = {
        "action": "MERGE_OVERRIDE",
        "task_ids": [o["task_id"] for o in check.get("merged_overlaps", [])],
        "earlier_releases": [r["version"] for r in check.get("earlier_open_releases", [])],
        "reason": clean_reason,
        "by": actor or "PO",
        "at": now,
    }
    history.append(entry)
    task.overlap_decision = {**(task.overlap_decision or {}), "last_merge_override": entry, "history": history[-20:]}
    task.save(update_fields=["overlap_decision", "updated_at"])

    summary_parts = list(check.get("reasons") or [])
    Comment.objects.create(
        task=task,
        author_name=actor or "PO",
        content=(
            f"**Bewusste PO-Freigabe für Übernahme nach `main` (Stufe 3)**\n\n"
            + ("\n".join(f"- {r}" for r in summary_parts) + "\n\n" if summary_parts else "")
            + f"**Begründung:** {clean_reason}"
        ),
    )

