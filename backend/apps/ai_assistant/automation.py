"""Automatiklauf für einen Task (Phase 6.1): serverseitige Pipeline mit gespeichertem Zustand.

Release prüfen → Überschneidung → „In Bearbeitung“ → Umsetzung → Ergebnis prüfen →
Abgleich mit dem Zielbranch → Freigeben (Push und Pull-Request) → CI abwarten → Halt vor „PR mergen“.

Der Lauf hält nur bei Fehlern, Konflikten und Entscheidungen an. Jeder Halt nennt den Grund und
die passenden Aktionen. Ein Merge braucht eine ausdrückliche Aktion des PO. Test-Bereitstellung
und Prod-Promotion sind separate PO-Schritte. Ein CI-Ergebnis löst nie einen Push aus.

Der Zustand liegt in `AutomationRun`. Ein Hintergrund-Thread treibt die Schritte; nach einem
Backend-Neustart nimmt `resume_orphaned_automation_runs` offene Läufe wieder auf.
"""
import logging
import threading
import time
import uuid
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional

from django.db import IntegrityError, close_old_connections, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from ninja.errors import HttpError

from apps.ai_assistant.models import AgentExecutionRun, AutomationRun
from apps.ai_assistant.run_outcome import is_failed_test_evidence
from apps.notifications import service as notifications
from apps.tasks.models import Task
from apps.tasks.services_forgejo import serialize_pr_operations

logger = logging.getLogger(__name__)

NEXT, WAIT, STOP = "next", "wait", "stop"
POLL_SECONDS = 10
# Ohne Lebenszeichen in dieser Zeit gilt ein aktiver Lauf als verwaist (Backend-Neustart).
RESUME_AFTER_SECONDS = 90
# So lange nach dem Push darf Forgejo brauchen, bis die erste CI-Prüfung gemeldet ist.
CI_REPORT_GRACE_SECONDS = 90
# Halt-Codes im Schritt CI_WAIT, bei deren Fortsetzen („resume“) erst der Worktree geprüft wird (TW-401).
CI_RESUME_WORKTREE_HALT_CODES = ("CI_FAILED", "CI_TIMEOUT", "CONFLICT")
START_STATUSES = ("TODO", "IN_PROGRESS")
HISTORY_MAX = 80

STEP_LABELS = dict(AutomationRun.STEP_CHOICES)
STEP_ORDER = [step for step, _ in AutomationRun.STEP_CHOICES]

ACTION_LABELS = {
    "resume": "Erneut prüfen und fortsetzen",
    "restart_ci": "CI neu starten",
    "retry_run": "Umsetzung erneut starten",
    "accept_result": "Ergebnis übernehmen und fortsetzen",
    "continue_without_tests": "Ohne Testnachweis fortsetzen",
    "sync": "Mit dem Zielbranch abgleichen",
    "retry_sync": "Abgleich erneut starten",
    "approve_current_head": "Aktuellen Stand freigeben",
    "merge": "PR mergen",
    "acknowledge_incident": "Zwischenfall gesehen – fortsetzen",
    "squash_history": "Commits des Tasks zusammenfassen und neu pushen",
    "merge_remote_branch": "Forgejo-Stand des Task-Zweigs einarbeiten",
    "cancel": "Automatiklauf abbrechen",
}
RUN_ACTIONS = tuple(ACTION_LABELS)
# Halts mit Fehlerauszug: „Umsetzung erneut starten“ bessert mit dem Auszug im Prompt nach (TW-514).
REWORK_HALT_CODES = ("CI_FAILED", "TESTS_FAILED", "VERIFY_FAILED", "SECRET_FOUND", "SECRET_HISTORY")
SECRET_HALT_CODES = ("SECRET_FOUND", "SECRET_HISTORY")


class AutomationError(ValueError):
    """Der Automatiklauf kann so nicht gestartet oder fortgesetzt werden."""


def run_in_background(fn: Callable, *args) -> None:
    """Startet fn als Daemon-Thread (in Tests gepatcht) – innerhalb einer Transaktion erst nach deren Commit."""
    from django.db import transaction

    transaction.on_commit(lambda: threading.Thread(target=fn, args=args, daemon=True).start())


def _settings():
    from apps.system_settings.models import SystemSettings

    return SystemSettings.get_solo()


def _repo(task: Task) -> str:
    from apps.projects.models_applications import task_repo

    return (task_repo(task)[1] or "").strip()


def _paused(task: Task) -> bool:
    return bool(task.is_paused or (task.project is not None and getattr(task.project, "is_paused", False)))


def _is_check(task: Task) -> bool:
    from apps.ai_assistant.check_tasks import is_check_task

    return is_check_task(task)


# ---------------------------------------------------------------------------
# Zustand speichern
# ---------------------------------------------------------------------------

def _log(run: AutomationRun, note: str, kind: str = "INFO") -> None:
    history = list(run.history or [])
    history.append({"at": timezone.now().isoformat(), "step": run.step, "kind": kind, "note": note[:600]})
    run.history = history[-HISTORY_MAX:]


def _commit(run: AutomationRun, *fields: str) -> bool:
    """Speichert die genannten Felder, solange der Lauf noch aktiv ist. False = inzwischen beendet."""
    names = sorted(set(fields) | {"history", "context"})
    values = {name: getattr(run, name) for name in names}
    values["updated_at"] = timezone.now()
    return bool(AutomationRun.objects.filter(pk=run.pk, state="ACTIVE").update(**values))


def _goto(run: AutomationRun, step: str, note: str = "") -> str:
    run.step = step
    _log(run, note or STEP_LABELS[step], "STEP")
    return NEXT if _commit(run, "step") else STOP


def _halt(run: AutomationRun, code: str, reason: str, actions: List[str]) -> str:
    """Hält den Lauf an. Abbrechen geht bei jedem Halt."""
    run.state = "HALTED"
    run.halt_code = code
    run.halt_reason = (reason or "").strip()
    if code != "OVERLAP_DECISION":
        run.halt_reason = run.halt_reason[:2000]
    run.halt_actions = [a for a in actions if a != "cancel"] + ["cancel"]
    _log(run, f"Halt: {run.halt_reason}", "HALT")
    halted = AutomationRun.objects.filter(pk=run.pk, state="ACTIVE").update(
        state="HALTED", step=run.step, halt_code=run.halt_code, halt_reason=run.halt_reason,
        halt_actions=run.halt_actions, history=run.history, context=run.context, updated_at=timezone.now(),
    )
    if halted:
        notifications.emit("halt", run, code=code, text=run.halt_reason, aktionen=run.halt_actions)
    return STOP


def _finish(run: AutomationRun, note: str) -> str:
    run.state = "DONE"
    _log(run, note, "DONE")
    done = AutomationRun.objects.filter(pk=run.pk, state__in=AutomationRun.OPEN_STATES).update(
        state="DONE", halt_code="", halt_reason="", halt_actions=[], history=run.history,
        finished_at=timezone.now(), updated_at=timezone.now(),
    )
    if done:
        notifications.halt_ended(run, "erledigt")
    return STOP


# ---------------------------------------------------------------------------
# Auftrag
# ---------------------------------------------------------------------------

DEFAULT_INSTRUCTION = 'Setze den Task "{title}" technisch sauber um und liefere den konkreten Code bzw. Fix.'
REPORT_TESTS = (
    "Qualitäts-Checks: Relevante Tests und Lint-Checks ausführen bzw. benötigte Testfälle ergänzen. "
    "Nenne am Ende das Ergebnis der Testläufe wörtlich (z. B. die Zeile „Ran 12 tests in 3.4s OK“ "
    "oder „Tests 12 passed“) und schließe deine Antwort mit einer eigenen Zeile "
    "„TW_TESTS: <Ergebnis>“ ab (z. B. „TW_TESTS: 12 passed“ oder „TW_TESTS: Ran 12 tests in 3.4s OK“). "
    "Bei einer netzlosen Sandbox: Prüfe jeden ImportError/ModuleNotFoundError anhand des Tracebacks, "
    "des requirements.txt-Diffs zur Task-Basis (inklusive gestagter und ungestagter Änderungen) "
    "und der installierten Distributionen im verwendeten Python (z. B. python -m pip show PAKET). "
    "Nur wenn die fehlende Distribution im selben Task neu in requirements.txt eingetragen ist, "
    "das fehlende Importmodul nachweislich zu ihr gehört und sie offline nicht installierbar ist, "
    "zählt der betroffene Test als env-limited. Falsche Modul- oder Symbolimporte, "
    "fehlende bisherige Abhängigkeiten und alle übrigen Fehler zählen weiterhin als Fehler. "
    "Führe die verfügbaren Tests weiter aus und nenne Ursache, Paket und Originalergebnis im Bericht. "
    "In TW_TESTS die tatsächlich bestandenen, übersprungenen und echt fehlgeschlagenen Tests sowie "
    "echte Fehler und die Anzahl der umgebungsbedingt blockierten Tests getrennt nennen, "
    "z. B. „TW_TESTS: 120 passed, 9 skipped, 0 failed, 0 errors, env-limited=12 (neues-paket)“. "
    "Falls derselbe belegte Paketmangel schon den Systemcheck oder die Test-Discovery blockiert, "
    "nenne env-limited=unknown mit Paket und blockiertem Prüfschritt, ohne eine Testanzahl zu erfinden. "
    "Bei gemischten Ergebnissen echte Fehler immer ausweisen (z. B. 1 failed oder 1 error). "
    "Der vollständige Prüflauf auf dem Worker bzw. in der CI bleibt maßgeblich. "
    "Ohne diesen Nachweis hält der Automatiklauf vor dem Freigeben an."
)


def build_implementation_prompt(task: Task, instruction: str = "") -> str:
    """Auftrag für die Umsetzung, wie ihn sonst der Dialog „KI-Umsetzung“ zusammenstellt."""
    project = task.project
    thread = task.thread
    thread_line = ""
    if thread is not None:
        name = " · ".join(p for p in (getattr(thread, "thread_key", ""), thread.title) if p)
        status = f" ({thread.status})" if getattr(thread, "status", "") else ""
        thread_line = f"Feature-Thread: {name}{status}"
    from apps.ai_assistant.verify_runs import application_repo, commands_for
    from apps.projects.models_applications import task_application

    own_repo = application_repo(task)
    commands = [] if own_repo else commands_for(task)
    application = task_application(task) if own_repo else None
    parts = [
        f"Projekt: {project.name}" if project else "",
        (f"Zielanwendung: {application.name}\nRepository (Worker): {_repo(task)}\n"
         "Der technische Prüfkontext folgt nach der Worktree-Vorbereitung.") if application else "",
        thread_line,
        f"Projekt-Zielbild:\n{project.target_objective}" if project and project.target_objective else "",
        (
            f"Verbindliche Guardrails & Architekturregeln:\n{project.architectural_rules}"
            if project and project.architectural_rules
            else ""
        ),
        f"Task: {f'[{task.task_key}] ' if task.task_key else ''}{task.title}",
        f"Task-Beschreibung / Fehlerdetails:\n{task.description}" if task.description else "",
        f"Zielsystem / Kontext: {task.device_target}" if task.device_target else "",
        "Arbeitsmodus: Direkt im Repository umsetzen (Dateien gezielt anpassen, keine unnötigen Umbauten).",
        REPORT_TESTS,
        ("Prüfbefehle des Projekts:\n" + "\n".join(f"`{c}`" for c in commands)) if commands else "",
        f"Anweisung:\n{(instruction or '').strip() or DEFAULT_INSTRUCTION.format(title=task.title)}",
    ]
    from apps.ai_assistant.prompt_data import protect_external_task_prompt

    return protect_external_task_prompt(task, "\n\n".join(p for p in parts if p))


def validate_profile(profile_id: str = "", purpose: str = "IMPLEMENTATION") -> tuple[str, str, str]:
    """Prüft ein gewähltes CLI-Workerprofil ("" = Standard-Route). Liefert (gespeicherte_id, aufgelöste_id, name)."""
    from apps.ai_assistant.worker_service import WorkerService

    try:
        return WorkerService().validate_cli_profile(profile_id, purpose)
    except ValueError as exc:
        raise AutomationError(str(exc)) from exc


def profile_name(profile_id: str = "", purpose: str = "IMPLEMENTATION") -> str:
    from apps.ai_assistant.worker_service import WorkerService

    return WorkerService().describe_cli_profile(profile_id, purpose)


def profile_switch_entry(
    *,
    previous_profile_id: str,
    previous_only_profile: bool,
    new_profile_id: str,
    new_only_profile: bool,
    actor: str = "",
    step: str = "",
) -> Dict[str, Any]:
    """Protokolleintrag für einen Profilwechsel mit Zeitpunkt, altem/neuem Profil und Akteur."""
    actor_label = (actor or "").strip() or "unbekannt"
    old_label = profile_name(previous_profile_id)
    new_label = profile_name(new_profile_id)
    old_suffix = " (nur dieses Profil)" if previous_only_profile and previous_profile_id else ""
    new_suffix = " (nur dieses Profil)" if new_only_profile and new_profile_id else ""
    entry: Dict[str, Any] = {
        "at": timezone.now().isoformat(),
        "kind": "PROFILE",
        "note": f"Worker-Profil gewechselt: {old_label}{old_suffix} → {new_label}{new_suffix} ({actor_label})."[:600],
        "actor": actor_label,
        "previous_profile_id": previous_profile_id,
        "previous_profile": old_label,
        "previous_only_profile": bool(previous_only_profile and previous_profile_id),
        "new_profile_id": new_profile_id,
        "new_profile": new_label,
        "new_only_profile": bool(new_only_profile and new_profile_id),
    }
    if step:
        entry["step"] = step
    return entry


def _implementation_profile(run: AutomationRun) -> tuple[str, Optional[str]]:
    """(Profil-ID für die Umsetzung, Fehlertext)."""
    from apps.ai_assistant.worker_service import WorkerService

    profile, adapter, error = WorkerService().resolve_cli_profile(run.profile_id or "default", "IMPLEMENTATION")
    if error:
        return "", error
    if profile:
        return str(profile.get("id") or adapter), None
    return adapter, None


# ---------------------------------------------------------------------------
# Schritte
# ---------------------------------------------------------------------------

def _step_release_check(run: AutomationRun, task: Task) -> str:
    from apps.tasks.release_gate import ReleaseRequiredError, ensure_implementation_release

    if task.is_for_developer:
        return _halt(run, "RESERVED", "Der Task ist für Entwickler reserviert (Human Challenge).", ["resume"])
    if task.forgejo_pr_merged:
        return _finish(run, "Der Pull-Request des Tasks ist bereits gemergt.")
    if task.status not in START_STATUSES:
        label = dict(Task.STATUS_CHOICES).get(task.status, task.status)
        return _halt(
            run, "STATUS",
            f"Der Automatiklauf startet aus „To Do“ oder „In Bearbeitung“ (aktuell: {label}).", ["resume"],
        )
    try:
        ensure_implementation_release(task.release_id)
    except ReleaseRequiredError as exc:
        return _halt(run, "RELEASE_REQUIRED", str(exc), ["resume"])
    if not _repo(task):
        return _halt(
            run, "NO_REPO",
            "Weder an der Anwendung noch am Projekt ist ein „Lokaler Repo-Pfad (Worker)“ eingetragen.",
            ["resume"],
        )
    profile_id, error = _implementation_profile(run)
    if error:
        return _halt(run, "PROFILE", error, ["resume"])
    run.context = {**(run.context or {}), "implementation_profile": profile_id}
    return _goto(run, "OVERLAP")


def _step_overlap(run: AutomationRun, task: Task) -> str:
    from apps.tasks.overlap import (
        AnalysisProfileError, overlap_state, resolve_analysis_profile, start_analysis, unresolved_overlap_reason,
    )

    from apps.tasks.plan_order import dependency_block_reason

    if task.status == "IN_PROGRESS":
        return _goto(run, "IMPLEMENT", "Task ist schon in Bearbeitung.")
    # TW-339: Task- und Thread-Abhängigkeiten gelten auch ohne Überschneidungsanalyse.
    dependency_reason = dependency_block_reason(task)
    if dependency_reason:
        return _halt(run, "BLOCKED", dependency_reason, ["resume"])
    state = overlap_state(task)
    if state["blockers"]:
        keys = ", ".join(b["task_key"] or b["title"] for b in state["blockers"])
        return _halt(
            run, "BLOCKED",
            f"Der Task wartet auf {keys} (nacheinander umsetzen). Er kann starten, sobald diese in main sind.",
            ["resume"],
        )
    if not state["enabled"] or state["rework"]["eligible"]:
        return _goto(run, "START")
    surface = state["surface"]
    if surface["status"] == "RUNNING":
        return WAIT
    ctx = dict(run.context or {})
    if state["needs_analysis"]:
        if ctx.get("analysis_run_id") and surface["status"] == "FAILED":
            ctx.pop("analysis_run_id", None)
            run.context = ctx
            if surface["quota_pause"]:
                return _halt(
                    run, "QUOTA",
                    surface["error"] or "Kontingentpause bei der Überschneidungsprüfung.", ["resume"],
                )
            return _halt(
                run, "ANALYSIS_FAILED",
                f"Die Überschneidungsprüfung ist fehlgeschlagen: {surface['error'] or 'ohne Ergebnis'}", ["resume"],
            )
        if AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
            return _halt(run, "RUN_ACTIVE", "Für diesen Task läuft bereits ein KI-Lauf.", ["resume"])
        try:
            profile = None
            if run.profile_id:
                try:
                    profile = resolve_analysis_profile(run.profile_id)
                except AnalysisProfileError:
                    if run.only_profile:
                        raise
            analysis = start_analysis(
                task, actor=run.triggered_by, profile=profile, fixed_profile=bool(run.only_profile and profile)
            )
        except AnalysisProfileError as exc:
            return _halt(run, "PROFILE", str(exc), ["resume"])
        ctx["analysis_run_id"] = str(analysis.id)
        run.context = ctx
        _log(run, "Überschneidungsprüfung gestartet.")
        return WAIT if _commit(run) else STOP
    if state["unresolved_task_ids"]:
        return _halt(run, "OVERLAP_DECISION", unresolved_overlap_reason(state), ["resume"])
    return _goto(run, "START")


def _step_start(run: AutomationRun, task: Task) -> str:
    from apps.tasks.auto_start import NOTE_KEY, finish_pending_start

    if task.status != "IN_PROGRESS":
        who = f"{run.triggered_by or 'unbekannt'} (Automatiklauf)"
        if not finish_pending_start(task, {"from_status": task.status, "requested_by": who}, True):
            task.refresh_from_db()
            reason = (task.touch_surface or {}).get(NOTE_KEY) or "Der Task konnte nicht nach „In Bearbeitung“ wechseln."
            return _halt(run, "START_BLOCKED", reason, ["resume"])
    return _goto(run, "IMPLEMENT")


def _skill_label(skill_id: str) -> str:
    from apps.ai_assistant.skills_registry import SUPERPOWERS_SKILLS

    if skill_id == "test-driven-development":
        return "TDD"
    meta = SUPERPOWERS_SKILLS.get(skill_id) or {}
    return str(meta.get("name") or skill_id)


def _start_implementation(
    run: AutomationRun, task: Task, extra_instruction: str = "", *, timeout_completion: bool = False,
    profile_id: Optional[str] = None,
) -> AgentExecutionRun:
    from apps.ai_assistant.router import enrich_task_prompt, start_background_cli_run
    from apps.ai_assistant.skills_registry import (
        get_default_implementation_skill_id, is_automation_default_skill, is_refinement_skill,
    )

    check = _is_check(task)
    skill = (task.required_skill or "").strip() or "none"
    previous = getattr(run, "execution_run", None) if timeout_completion else None
    if previous is not None and not check:
        # Der Abschlusslauf setzt den vorigen Lauf fort und nutzt denselben Skill (TW-511)
        skill = previous.skill_used or skill
    elif is_refinement_skill(skill) and not check:
        skill = get_default_implementation_skill_id()
    elif getattr(task, "ui_phase", None) == Task.UiPhase.UMSETZUNG and skill in ("dummy-web", "dummy-apex", "dummy-device-sim") and not check:
        skill = get_default_implementation_skill_id()
    elif skill == "none" and not check:
        # TW-511: Ohne Skill am Task gilt der eingestellte Standard; der Task selbst bleibt unverändert.
        default = (_settings().automation_default_skill or "").strip() or "none"
        if not is_automation_default_skill(default):
            default = get_default_implementation_skill_id()
        if default != "none":
            skill = default
            _log(run, f"Skill: {_skill_label(skill)} (Standard für Automatikläufe, am Task war kein Skill gesetzt)")
    instruction = "\n\n".join(p for p in ((run.instruction or "").strip(), extra_instruction.strip()) if p)
    repo = _repo(task)
    prompt = enrich_task_prompt(task, build_implementation_prompt(task, instruction), skill, in_worktree=not check)
    if not profile_id:
        profile_id, error = _implementation_profile(run)
        if error:
            raise AutomationError(error)
    return start_background_cli_run(
        task=task,
        cli=profile_id,
        prompt=prompt,
        timeout_sec=max(5, int(_settings().automation_run_timeout_minutes or 20)) * 60,
        auto_wake=True,
        use_repo_context=True,
        use_isolated_worktree=not check,
        cwd=repo,
        repo_override=repo,
        actor=run.triggered_by,
        skill=skill,
        title=f"{'Abschlusslauf' if timeout_completion else 'Automatiklauf'} ({profile_id}): {task.title[:90]}",
        require_existing_worktree=timeout_completion,
    )


def _step_implement(run: AutomationRun, task: Task) -> str:
    from apps.ai_assistant.router import reconcile_stale_pending_runs

    reconcile_stale_pending_runs()
    if AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
        return _halt(run, "RUN_ACTIVE", "Für diesen Task läuft bereits ein KI-Lauf.", ["resume"])
    profile_id, error = _implementation_profile(run)
    if error:
        return _halt(run, "PROFILE", error, ["resume"])
    ctx = dict(run.context or {})
    ctx["implementation_profile"] = profile_id
    execution = _start_implementation(run, task, ctx.get("extra_instruction", ""), profile_id=profile_id)
    # Jeder neue Umsetzungs- bzw. Nachbesserungslauf bekommt wieder genau einen Abschlusslauf (TW-514)
    for key in ("accept_result", "accept_no_tests", "synced", "sync_run_id", "timeout_completion_started"):
        ctx.pop(key, None)
    run.context = ctx
    run.execution_run = execution
    run.step = "EVALUATE"
    _log(run, "Umsetzung gestartet.", "STEP")
    return WAIT if _commit(run, "execution_run", "step") else STOP


def _first_line(text: str) -> str:
    return next((line.strip() for line in (text or "").splitlines() if line.strip()), "")[:400]


def _start_timeout_completion(run: AutomationRun, task: Task, extra_instruction: str) -> str:
    profile_id, error = _implementation_profile(run)
    if error:
        return _halt(run, "PROFILE", error, ["resume"])
    ctx = dict(run.context or {})
    ctx["implementation_profile"] = profile_id
    instruction = "\n\n".join(filter(None, (
        extra_instruction,
        "Abschlusslauf nach Zeitüberschreitung: Prüfe die vorhandenen Änderungen im Task-Worktree, "
        "vervollständige die Umsetzung und führe die relevanten Prüfungen aus.",
    )))
    for key in ("accept_result", "accept_no_tests", "synced", "sync_run_id"):
        ctx.pop(key, None)
    ctx["timeout_completion_started"] = True
    with transaction.atomic():
        # Nur die Auswertung dieses KI-Laufs darf den Folgeauftrag anlegen. Der Worker startet nach Commit.
        claimed = AutomationRun.objects.filter(
            pk=run.pk, state="ACTIVE", step="EVALUATE", execution_run_id=run.execution_run_id,
            driver_token=run.driver_token,
        ).update(context=ctx, updated_at=timezone.now())
        if not claimed:
            return STOP
        if AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
            return _halt(run, "RUN_ACTIVE", "Für diesen Task läuft bereits ein KI-Lauf.", ["resume"])
        run.execution_run = _start_implementation(
            run, task, instruction, timeout_completion=True, profile_id=profile_id,
        )
        run.context = ctx
        _log(run, "Zeitlimit mit Änderungen im Worktree: automatischen Abschlusslauf gestartet.", "STEP")
        return WAIT if _commit(run, "execution_run") else STOP


def _halt_quota(
    run: AutomationRun,
    ctx: Dict[str, Any],
    cli_run: AgentExecutionRun,
    *,
    subject: str,
    fallback: str,
    action: str,
) -> str:
    """Hält den Lauf bei erschöpftem Kontingent an und merkt den Reset-Zeitpunkt für den Watchdog."""
    summary = _first_line(cli_run.summary)
    reset_at = parse_datetime((cli_run.resume_context or {}).get("quota_reset_at") or "")
    if reset_at:
        ctx["quota_reset_at"] = reset_at.isoformat()
        local_reset = timezone.localtime(reset_at).strftime("%d.%m.%Y um %H:%M:%S %Z")
        summary = f"{summary} {subject} wird ab {local_reset} automatisch fortgesetzt.".strip()
    run.context = ctx
    return _halt(run, "QUOTA", summary or fallback, [action])


def _step_evaluate(run: AutomationRun, task: Task) -> str:
    from apps.ai_assistant.router import reconcile_stale_pending_runs

    execution = run.execution_run
    if execution is None:
        return _halt(run, "RUN_MISSING", "Der Umsetzungslauf ist nicht mehr vorhanden.", ["retry_run"])
    if execution.status == "PENDING":
        reconcile_stale_pending_runs()
        return WAIT
    from apps.ai_assistant.incidents import has_open_incidents, incident_lines

    if has_open_incidents(execution):  # TW-507: vor jeder weiteren Bewertung bestätigen lassen
        listing = "\n".join(f"- {line}" for line in incident_lines(execution.incidents))
        return _halt(
            run, "INCIDENT",
            f"Der KI-Lauf meldet einen Zwischenfall:\n{listing}\n"
            "Bitte prüfen, bei Bedarf einen Folgetask anlegen und den Zwischenfall als gesehen bestätigen.",
            ["acknowledge_incident"],
        )
    ctx = dict(run.context or {})
    run.context = ctx
    summary = _first_line(execution.summary)
    if execution.cli_outcome == "KONTINGENT":
        return _halt_quota(
            run, ctx, execution,
            subject="Die Umsetzung", fallback="Kontingentpause bei der Umsetzung.", action="retry_run",
        )
    extra_instruction = ctx.pop("extra_instruction", "")
    if execution.status == "FAILED":
        return _halt(run, "RUN_FAILED", f"Die Umsetzung ist fehlgeschlagen: {summary or 'ohne Meldung'}", ["retry_run"])
    from apps.ai_assistant.questions import open_question_for_run

    question = open_question_for_run(execution)
    if question is not None:
        finding = f"{question.finding}\n\n" if question.finding else ""
        return _halt(
            run, "QUESTION",
            f"Die KI braucht eine Entscheidung. {finding}Frage: {question.question}\n"
            "Antworten Sie hier oder im Posteingang; danach läuft die Umsetzung auf demselben Stand weiter.",
            [],
        )
    if (
        execution.status == "WARNING"
        and execution.cli_outcome == "ZEITLIMIT"
        and execution.worktree_has_changes
        and task.status == "IN_PROGRESS"
        and not task.forgejo_pr_merged
        and not _is_check(task)
        and not ctx.get("accept_result")
        and not ctx.get("timeout_completion_started")
        and (execution.resume_context or {}).get("repo_override") in (None, _repo(task))
        and _settings().automation_timeout_completion_enabled
    ):
        return _start_timeout_completion(run, task, extra_instruction)
    if execution.status == "WARNING" and not ctx.get("accept_result"):
        actions = ["retry_run"]
        if execution.worktree_has_changes and task.status == "IN_PROGRESS":
            actions.append("accept_result")
        reason = f"Die Umsetzung endete mit einer Warnung: {summary or 'ohne Meldung'}"
        if execution.worktree_has_changes:
            reason += "\nIm Worktree liegen ungesicherte Änderungen (nicht gepusht)."
            if "accept_result" in actions:
                reason += " „Ergebnis übernehmen“ gibt sie frei, „Umsetzung erneut starten“ setzt darauf auf."
        return _halt(run, "RUN_WARNING", reason, actions)
    if _is_check(task):
        return _finish(run, "Prüfaufgabe ausgeführt. Der Bericht steht als Kommentar am Task.")
    if task.status != "IN_PROGRESS":
        label = dict(Task.STATUS_CHOICES).get(task.status, task.status)
        return _halt(
            run, "STATUS_CHANGED",
            f"Der Task steht nicht mehr auf „In Bearbeitung“ (aktuell: {label}).", ["resume"],
        )
    verify_context = (execution.resume_context or {}).get("verification_context") or {}
    if verify_context.get("application_repo") and verify_context.get("warning"):
        return _halt(run, "VERIFY_PROFILE", verify_context["warning"], ["retry_run"])
    if verify_context:
        ctx["verification_context"] = verify_context
    evidence = execution.test_evidence or ""
    if evidence and is_failed_test_evidence(evidence) and not ctx.get("accept_no_tests"):
        return _halt(
            run, "TESTS_FAILED", f"Die KI meldet fehlgeschlagene Tests: {evidence}",
            ["retry_run", "continue_without_tests"],
        )
    if not evidence and _settings().automation_require_test_evidence and not ctx.get("accept_no_tests"):
        return _halt(
            run, "NO_TEST_EVIDENCE",
            "Die KI hat kein Testergebnis gemeldet. Bitte den Diff prüfen oder die Umsetzung mit Tests wiederholen.",
            ["retry_run", "continue_without_tests"],
        )
    return _goto(run, "SYNC")


def _step_sync(run: AutomationRun, task: Task) -> str:
    from apps.ai_assistant.router import reconcile_stale_pending_runs, start_sync_run
    from apps.ai_assistant.sandbox_service import TaskWorktreeService

    ctx = dict(run.context or {})
    sync_id = ctx.get("sync_run_id")
    if sync_id:
        sync = AgentExecutionRun.objects.filter(id=sync_id).first()
        if sync is not None and sync.status == "PENDING":
            reconcile_stale_pending_runs()
            return WAIT
        ctx.pop("sync_run_id", None)
        if sync is not None and sync.cli_outcome == "KONTINGENT":
            ctx.pop("synced", None)
            return _halt_quota(
                run, ctx, sync,
                subject="Der Abgleich", fallback="Kontingentpause beim Abgleich mit dem Zielbranch.", action="retry_sync",
            )
        ctx["synced"] = True
        run.context = ctx
        if sync is None or sync.status != "SUCCESS":
            detail = _first_line(sync.summary) if sync else "Lauf nicht mehr vorhanden"
            return _halt(
                run, "CONFLICT",
                f"Der Abgleich mit dem Zielbranch ist nicht sauber durchgelaufen: {detail}", ["sync", "resume"],
            )
        _log(run, "Abgleich mit dem Zielbranch abgeschlossen.")
    repo = _repo(task)
    status = TaskWorktreeService(auto_wake=True).get_worktree_status(task, repo_path_override=repo)
    if status.get("supported") is False:
        return _halt(run, "WORKER", status.get("message") or "Der Worktree ist nicht erreichbar.", ["resume"])
    if not status.get("exists") or not status.get("has_changes"):
        return _halt(run, "NO_CHANGES", "Im Worktree des Tasks liegen keine Änderungen.", ["retry_run"])
    run.worktree_path = str(status.get("worktree_path") or "")[:500]
    run.branch = str(status.get("branch") or "")[:200]
    run.base_branch = str(status.get("base_branch") or "")[:200]
    behind = int(status.get("behind") or 0)
    wanted = ctx.pop("force_sync", False) or (behind and _settings().automation_auto_sync_enabled and not ctx.get("synced"))
    if wanted:
        if AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
            return _halt(run, "RUN_ACTIVE", "Für diesen Task läuft bereits ein KI-Lauf.", ["resume"])
        profile_id, error = _implementation_profile(run)
        if error:
            return _halt(run, "PROFILE", error, ["resume"])
        ctx["implementation_profile"] = profile_id
        base = run.base_branch or "main"
        sync, _cli = start_sync_run(
            task, repo, base, cli=profile_id or None, actor=run.triggered_by,
            reason="Automatiklauf",
        )
        ctx["sync_run_id"] = str(sync.id)
        run.context = ctx
        _log(run, f"Zweig liegt {behind} Commit(s) hinter {base}: Abgleich gestartet (lokal, ohne Push).")
        return WAIT if _commit(run, "worktree_path", "branch", "base_branch") else STOP
    run.context = ctx
    run.step = "PUBLISH"
    _log(run, STEP_LABELS["PUBLISH"], "STEP")
    return NEXT if _commit(run, "worktree_path", "branch", "base_branch", "step") else STOP


def _secret_scan_text(scan: Dict[str, Any]) -> str:
    from apps.cicd.ci_log import format_excerpt

    return format_excerpt({
        "secret_findings": scan.get("findings") or [], "history_only": scan.get("state") == "history",
    })


def _squash_before_publish(run: AutomationRun, task: Task, ctx: Dict[str, Any]) -> Optional[str]:
    """Führt „Commits des Tasks zusammenfassen und neu pushen“ aus (TW-514). None = weiter mit Freigeben."""
    from apps.ai_assistant.sandbox_service import TaskWorktreeService

    request = ctx.pop("squash_request", None)
    if not isinstance(request, dict):
        return None
    result = TaskWorktreeService(auto_wake=True).squash_branch(task, expected_head=str(request.get("expected_head") or ""))
    if not result.get("success"):
        run.context = ctx
        return _halt(
            run, "SQUASH_FAILED",
            f"Zusammenfassen der Commits nicht möglich: {result.get('message') or 'ohne Meldung'}",
            ["resume", "retry_run"],
        )
    old_head = str(result.get("old_head") or "")[:12]
    new_head = str(result.get("head_sha") or "")[:12]
    _log(
        run,
        f"Commits zusammengefasst von {request.get('requested_by') or 'unbekannt'}: {result.get('squashed_commits')} "
        f"Commit(s), {old_head} → {new_head}, Inhalt unverändert, Push mit --force-with-lease"
        f"{'' if result.get('worktree_updated', True) else ', Worktree NICHT umgestellt'}.",
        "ACTION",
    )
    for key in ("secret_scan", "secret_fix_started", "ci_failure", "no_new_stand_sha", "ci_halt_head_sha"):
        ctx.pop(key, None)
    run.context = ctx
    if result.get("head_sha"):
        run.context["squashed_head_sha"] = str(result["head_sha"])
    return None if _commit(run) else STOP


def _secret_scan_halt(run: AutomationRun, task: Task, ctx: Dict[str, Any], scan: Dict[str, Any]) -> str:
    """Fund des Vorab-Secret-Scans (kein Push): einmal selbst nachbessern, sonst anhalten (TW-514)."""
    state = scan.get("state")
    ctx["secret_scan"] = {"state": state, "findings": list(scan.get("findings") or [])[:50]}
    text = _secret_scan_text(ctx["secret_scan"])
    if state == "history":
        run.context = ctx
        return _halt(
            run, "SECRET_HISTORY",
            "Vorab-Secret-Scan vor dem Push: Der aktuelle Stand ist sauber, ein früherer Commit des Tasks enthält "
            f"aber noch mögliche Zugangsdaten. Nichts gepusht.\n{text}",
            ["squash_history", "retry_run"],
        )
    if not ctx.get("secret_fix_started") and not _is_check(task):
        problem = _rework_if_published(run, task)
        if not problem:
            ctx["secret_fix_started"] = True
            ctx["extra_instruction"] = (
                "Nachbesserung nach dem Vorab-Secret-Scan (gitleaks, gleiche Konfiguration wie die CI): Der Stand im "
                f"Worktree enthält mögliche Zugangsdaten. Nichts wurde gepusht.\n{text}\n"
                "Entferne die Werte aus dem Worktree (auch aus Tests und Fixtures) und setze Testwerte zur Laufzeit "
                "zusammen. Nicht committen und nicht pushen; das übernimmt der Automatiklauf."
            )
            run.context = ctx
            return _goto(run, "IMPLEMENT", "Vorab-Secret-Scan: Fund im aktuellen Stand – Nachbesserung gestartet (kein Push).")
    run.context = ctx
    return _halt(
        run, "SECRET_FOUND",
        f"Vorab-Secret-Scan vor dem Push: mögliche Zugangsdaten im aktuellen Stand. Nichts gepusht.\n{text}",
        ["retry_run", "resume"],
    )


def _step_publish(run: AutomationRun, task: Task) -> str:
    from apps.ai_assistant.router import publish_task_worktree

    ctx = dict(run.context or {})
    squashed = _squash_before_publish(run, task, ctx)
    if squashed is not None:
        return squashed
    ctx = dict(run.context or {})
    pending = ctx.pop("build_check", "")
    merge_remote = bool(ctx.pop("merge_remote_branch", False))  # TW-515: nur einmal, auf Wunsch des Menschen
    try:
        result = publish_task_worktree(task, build_check=pending, merge_remote=merge_remote)
    except HttpError as exc:
        return _halt(run, "PUBLISH_FAILED", str(exc), ["resume"])
    if result.get("build_check"):
        ctx["build_check"] = result["build_check"]
        run.context = ctx
        if not pending:
            _log(run, result["message"])
        return WAIT if _commit(run) else STOP
    run.context = ctx
    if not result.get("success"):
        scan = result.get("secret_scan")
        if isinstance(scan, dict) and scan.get("state") in ("current", "history"):
            return _secret_scan_halt(run, task, ctx, scan)
        if result.get("branch_diverged"):
            # TW-515: Forgejo-Branch hat Commits, die im Worktree fehlen – nichts überschreiben
            return _halt(
                run, "BRANCH_DIVERGED",
                f"{result.get('message') or 'Task-Zweig auf Forgejo und Worktree sind auseinandergelaufen.'}\n"
                "Auflösen: „Forgejo-Stand des Task-Zweigs einarbeiten“ (Merge im Worktree, nichts geht verloren) "
                "oder den Zweig von Hand bereinigen und „Erneut prüfen und fortsetzen“.",
                ["merge_remote_branch", "resume"],
            )
        return _halt(run, "PUBLISH_FAILED", result.get("message") or "Freigeben ist fehlgeschlagen.", ["resume"])
    for key in ("secret_scan", "secret_fix_started"):
        ctx.pop(key, None)
    ctx["ci_wait_started_at"] = timezone.now().isoformat()
    ctx["pr_number"] = result.get("pr_number")
    ctx["pr_url"] = result.get("pr_url") or ""
    run.context = ctx
    return _goto(run, "CI_WAIT", result.get("message") or "Pull-Request angelegt.")


def _ci_wait_elapsed(run: AutomationRun) -> float:
    started = parse_datetime(str((run.context or {}).get("ci_wait_started_at") or "")) or run.updated_at
    return max(0.0, (timezone.now() - started).total_seconds())


def _format_ci_timestamp(iso_value: str) -> str:
    dt = parse_datetime(str(iso_value or "").strip())
    if dt is None:
        return ""
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return timezone.localtime(dt).strftime("%d.%m.%Y %H:%M")


def _ci_stand_comparison(head_sha: str, previous_sha: str) -> tuple[Optional[bool], str]:
    prev = str(previous_sha or "").strip()
    if not prev or not head_sha:
        return None, ""
    same = head_sha.lower() == prev.lower()
    return same, ("gleicher Stand wie beim letzten Fehler" if same else "neuer Stand")


def build_ci_failure_details(pr: Dict[str, Any], ci: Dict[str, Any], previous_failed_sha: str = "") -> Dict[str, Any]:
    """Strukturierte Angaben zum fehlgeschlagenen CI-Stand für Haltmeldung, Historie und UI (TW-403)."""
    head_sha = str(pr.get("head_sha") or ci.get("sha") or "").strip()
    sha7 = str(ci.get("sha7") or (head_sha[:7] if head_sha else "")).strip()
    checked_at = str(ci.get("checked_at") or pr.get("updated_at") or timezone.now().isoformat()).strip()
    failed_jobs = [str(j).strip() for j in (ci.get("failed_jobs") or []) if str(j).strip()]
    failed_job = str(ci.get("failed_job") or (failed_jobs[0] if failed_jobs else "")).strip()
    if failed_job and not failed_jobs:
        failed_jobs = [failed_job]
    run_url = str(ci.get("run_url") or "").strip()
    prev = str(previous_failed_sha or "").strip()
    same, stand_label = _ci_stand_comparison(head_sha, prev)
    return {
        "sha": head_sha,
        "sha7": sha7,
        "checked_at": checked_at,
        "failed_job": failed_job,
        "failed_jobs": failed_jobs,
        "run_url": run_url,
        "previous_sha": prev,
        "previous_sha7": prev[:7] if prev else "",
        "same_as_last_failure": same,
        "stand_label": stand_label,
    }


def ci_log_excerpt(task: Task, details: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Auszug aus dem Log des fehlgeschlagenen Jobs (TW-514). Fehler beim Abruf werden vermerkt, nie geworfen.

    Bei Funden des Secret-Scans prüft der Worker den aktuellen PR-Stand: Ist er sauber, steckt der Fund nur
    noch in einem früheren Commit (history_only=True).
    """
    from apps.cicd.ci_log import extract_ci_log_excerpt, unavailable_excerpt
    from apps.tasks.services_forgejo import fetch_ci_job_log

    run_url = str(details.get("run_url") or "").strip()
    job = str(details.get("failed_job") or "").strip()
    if not run_url:
        return None
    try:
        text = fetch_ci_job_log(task, run_url, job)
    except Exception as exc:  # Abruf ist Zusatzinformation; der Halt kommt trotzdem
        logger.info("CI-Log für Task %s nicht abrufbar: %s", task.pk, exc)
        return unavailable_excerpt(str(exc) or "Job-Log nicht abrufbar.", job=job)
    excerpt = extract_ci_log_excerpt(text, job=job)
    if excerpt["secret_findings"]:
        excerpt["history_only"] = _secret_findings_history_only(task, str(details.get("sha") or ""))
    return excerpt


def _secret_findings_history_only(task: Task, head_sha: str) -> Optional[bool]:
    """True = aktueller PR-Stand ohne Fund; None = nicht feststellbar (Worker, anderer Stand)."""
    from apps.ai_assistant.sandbox_service import TaskWorktreeService

    try:
        scan = TaskWorktreeService(auto_wake=True).secret_scan_head(task)
    except Exception as exc:
        logger.info("Secret-Scan am Worker für Task %s nicht möglich: %s", task.pk, exc)
        return None
    if not scan.get("supported") or not head_sha:
        return None
    if str(scan.get("head_sha") or "").strip().lower() != head_sha.strip().lower():
        return None
    state = (scan.get("current") or {}).get("state")
    if state == "clean":
        return True
    if state == "findings":
        return False
    return None


def _no_new_stand_note(head_sha: str) -> str:
    sha7 = str(head_sha or "").strip()[:7]
    if sha7:
        return f"Kein neuer Stand – die CI-Prüfung bezieht sich weiter auf Commit {sha7}."
    return "Kein neuer Stand – die CI-Prüfung bezieht sich weiter auf denselben Commit."


def _worktree_has_unpushed_changes(status: Dict[str, Any], pr_head_sha: str) -> bool:
    """True, wenn der Worktree uncommittete Änderungen hat oder sein lokaler HEAD vom PR-Head abweicht."""
    if not status.get("exists"):
        return False
    uncommitted = [f for f in (status.get("uncommitted_files") or []) if str(f).strip()]
    if uncommitted:
        return True
    local_head = str(status.get("head_sha") or "").strip().lower()
    pr_head = str(pr_head_sha or "").strip().lower()
    return bool(local_head and pr_head and local_head != pr_head)


def format_ci_failure_reason(
    number: Any,
    ci: Dict[str, Any],
    details: Dict[str, Any],
    *,
    no_new_stand: bool = False,
) -> str:
    """Kompakte Haltmeldung für CI_FAILED (inkl. sha7, Zeitpunkt, Vergleich, Job und Link)."""
    failed_jobs = details.get("failed_jobs") or []
    if failed_jobs:
        label = "Job" if len(failed_jobs) == 1 else "Jobs"
        job_part = f"{label}: {', '.join(failed_jobs)}"
    else:
        job_part = str(ci.get("description") or "").strip() or "CI fehlgeschlagen"
    headline = f"Die CI-Prüfung von PR #{number} ist fehlgeschlagen ({job_part})."
    if no_new_stand:
        headline = f"{_no_new_stand_note(details.get('sha') or details.get('sha7') or '')} {headline}"
    lines = [headline]

    sha7 = details.get("sha7") or ""
    stamp = _format_ci_timestamp(details.get("checked_at") or "")
    stand_parts = []
    if sha7:
        stand_parts.append(f"{sha7} ({stamp})" if stamp else sha7)
    elif stamp:
        stand_parts.append(stamp)
    stand_label = details.get("stand_label") or ""
    if stand_label:
        prev7 = details.get("previous_sha7") or ""
        if details.get("same_as_last_failure") is False and prev7:
            stand_parts.append(f"{stand_label}, zuvor {prev7}")
        else:
            stand_parts.append(stand_label)
    if stand_parts:
        lines.append(f"Stand: {' – '.join(stand_parts)}")

    run_url = details.get("run_url") or ""
    if run_url:
        lines.append(f"Lauf: {run_url}")
    return "\n".join(lines)


def build_pr_ci_details(
    ci: Dict[str, Any], pr: Dict[str, Any], latest_run: Optional[AutomationRun]
) -> Dict[str, Any]:
    """CI-Stand-Details für die PR-Ansicht des Tasks, verglichen mit der zuletzt gescheiterten SHA."""
    head_sha = str(pr.get("head_sha") or ci.get("sha") or "").strip()
    sha7 = str(ci.get("sha7") or (head_sha[:7] if head_sha else "")).strip()
    checked_at = str(ci.get("checked_at") or pr.get("updated_at") or "").strip()
    failed_jobs = [str(j).strip() for j in (ci.get("failed_jobs") or []) if str(j).strip()]
    failed_job = str(ci.get("failed_job") or (failed_jobs[0] if failed_jobs else "")).strip()
    if failed_job and not failed_jobs:
        failed_jobs = [failed_job]
    run_url = str(ci.get("run_url") or "").strip()

    ctx = (latest_run.context or {}) if latest_run is not None else {}
    last_failed = str(ctx.get("last_failed_ci_sha") or "").strip()
    recorded = ctx.get("ci_failure") if isinstance(ctx.get("ci_failure"), dict) else None
    same: Optional[bool] = None
    stand_label = ""
    previous_sha = ""
    log_excerpt = None
    if recorded and head_sha and str(recorded.get("sha") or "").strip().lower() == head_sha.lower():
        log_excerpt = recorded.get("log_excerpt") if isinstance(recorded.get("log_excerpt"), dict) else None
    if last_failed and head_sha:
        if recorded and str(recorded.get("sha") or "").strip().lower() == head_sha.lower():
            same = recorded.get("same_as_last_failure")
            stand_label = str(recorded.get("stand_label") or "")
            previous_sha = str(recorded.get("previous_sha") or "")
        else:
            same, stand_label = _ci_stand_comparison(head_sha, last_failed)
            previous_sha = last_failed
    return {
        "sha": head_sha,
        "sha7": sha7,
        "checked_at": checked_at,
        "failed_job": failed_job,
        "failed_jobs": failed_jobs,
        "run_url": run_url,
        "previous_sha": previous_sha,
        "previous_sha7": previous_sha[:7] if previous_sha else "",
        "same_as_last_failure": same,
        "stand_label": stand_label,
        "log_excerpt": log_excerpt if ci.get("state") == "failure" else None,
    }


def _step_ci_wait(run: AutomationRun, task: Task) -> str:
    from apps.tasks.services_forgejo import (
        ForgejoSyncError,
        get_ci_state,
        get_pr,
        get_pr_settled,
        trigger_workflow_dispatch,
    )

    if task.forgejo_pr_merged:
        return _finish(run, "Der Pull-Request ist gemergt.")
    elapsed = _ci_wait_elapsed(run)
    limit = max(1, int(_settings().automation_ci_wait_minutes or 30)) * 60
    try:
        pr = get_pr(task)
    except ForgejoSyncError as exc:
        if elapsed < limit:
            return WAIT
        return _halt(run, "FORGEJO", f"Der Pull-Request ist nicht abrufbar: {exc}", ["resume"])
    number = pr.get("number")
    if pr.get("merged"):
        return _finish(run, f"PR #{number} ist gemergt.")
    if pr.get("state") != "open":
        return _halt(run, "PR_CLOSED", f"PR #{number} ist geschlossen, aber nicht gemergt.", ["resume"])
    head_sha = str(pr.get("head_sha") or "").strip()
    ctx = dict(run.context or {})
    resumed_from = str(ctx.pop("check_worktree_before_ci", "") or "").strip()
    no_new_stand = False
    if resumed_from:
        from apps.ai_assistant.sandbox_service import TaskWorktreeService

        status = TaskWorktreeService(auto_wake=True).get_worktree_status(task, repo_path_override=_repo(task))
        if status.get("supported") is False:
            ctx["check_worktree_before_ci"] = resumed_from
            run.context = ctx
            return _halt(
                run, "WORKER", status.get("message") or "Der Worktree ist nicht erreichbar.", ["resume"],
            )
        if _worktree_has_unpushed_changes(status, head_sha):
            for key in ("ci_dispatch", "ci_failure", "build_check", "no_new_stand_sha", "ci_halt_head_sha"):
                ctx.pop(key, None)
            run.context = ctx
            if status.get("worktree_path"):
                run.worktree_path = str(status["worktree_path"])[:500]
            if status.get("branch"):
                run.branch = str(status["branch"])[:200]
            if status.get("base_branch"):
                run.base_branch = str(status["base_branch"])[:200]
            uncommitted = [f for f in (status.get("uncommitted_files") or []) if str(f).strip()]
            note = (
                "Uncommittete Änderungen im Worktree erkannt – Stand wird erneut freigegeben."
                if uncommitted
                else "Neuer lokaler Stand im Worktree erkannt – Stand wird erneut freigegeben."
            )
            run.step = "PUBLISH"
            _log(run, note, "STEP")
            return NEXT if _commit(run, "worktree_path", "branch", "base_branch", "step") else STOP
        previous_halt_sha = str(ctx.get("ci_halt_head_sha") or ctx.get("last_failed_ci_sha") or "").strip()
        same_commit = (not previous_halt_sha) or (bool(head_sha) and head_sha.lower() == previous_halt_sha.lower())
        if same_commit:
            no_new_stand = True
            if head_sha:
                ctx["no_new_stand_sha"] = head_sha
        else:
            ctx.pop("no_new_stand_sha", None)
        run.context = ctx
        if not _commit(run):
            return STOP
    else:
        recorded_no_new = str(ctx.get("no_new_stand_sha") or "").strip()
        if recorded_no_new:
            if head_sha and recorded_no_new.lower() == head_sha.lower():
                no_new_stand = True
            else:
                ctx.pop("no_new_stand_sha", None)
                run.context = ctx
                if not _commit(run):
                    return STOP

    if pr.get("mergeable") is False:
        try:
            pr = get_pr_settled(task)  # direkt nach dem Push rechnet Forgejo noch
        except ForgejoSyncError as exc:
            if elapsed < limit:
                return WAIT
            return _halt(run, "FORGEJO", f"Der Pull-Request ist nicht abrufbar: {exc}", ["resume"])
        number = pr.get("number")
        if pr.get("merged"):
            return _finish(run, f"PR #{number} ist gemergt.")
        if pr.get("state") != "open":
            return _halt(run, "PR_CLOSED", f"PR #{number} ist geschlossen, aber nicht gemergt.", ["resume"])
        head_sha = str(pr.get("head_sha") or "").strip()
        if pr.get("mergeable") is False:
            ctx.pop("no_new_stand_sha", None)
            if head_sha:
                ctx["ci_halt_head_sha"] = head_sha
            run.context = ctx
            reason = f"PR #{number} hat einen Konflikt mit dem Zielbranch. Nach dem Abgleich gibt der Lauf erneut frei."
            if no_new_stand:
                reason = f"{_no_new_stand_note(head_sha)} {reason}"
            return _halt(run, "CONFLICT", reason, ["sync", "resume"])
    raw_dispatch = ctx.get("ci_dispatch") if isinstance(ctx.get("ci_dispatch"), dict) else None
    if raw_dispatch and raw_dispatch.get("pending_dispatch"):
        branch = str(pr.get("head_ref") or run.branch or "").strip()
        if not branch:
            ctx.pop("ci_dispatch", None)
            run.context = ctx
            return _halt(
                run, "CI_FAILED",
                f"CI-Neustart für PR #{number} nicht möglich: PR-Branch konnte nicht ermittelt werden.",
                ["restart_ci", "retry_run", "resume"],
            )
        try:
            dispatched = trigger_workflow_dispatch(task, branch, head_sha=head_sha)
        except ForgejoSyncError as exc:
            ctx.pop("ci_dispatch", None)
            run.context = ctx
            return _halt(
                run, "CI_FAILED",
                f"CI-Neustart für PR #{number} fehlgeschlagen: {exc}",
                ["restart_ci", "retry_run", "resume"],
            )
        ctx["ci_dispatch"] = {
            **dispatched,
            "pending_dispatch": False,
            "requested_by": raw_dispatch.get("requested_by") or "",
        }
        ctx["ci_wait_started_at"] = timezone.now().isoformat()
        run.context = ctx
        sha_hint = f" ({head_sha[:7]})" if head_sha else ""
        _log(run, f"CI-Lauf für Branch {branch}{sha_hint} neu gestartet.", "INFO")
        return WAIT if _commit(run) else STOP

    active_dispatch = None
    if raw_dispatch:
        if head_sha and str(raw_dispatch.get("sha") or "").strip().lower() == head_sha.lower():
            active_dispatch = raw_dispatch
        else:
            # Neuer Commit auf dem PR-Branch: alter Dispatch gilt nicht mehr
            ctx.pop("ci_dispatch", None)
            run.context = ctx
            if not _commit(run):
                return STOP

    ci = (
        get_ci_state(task, head_sha, include_run_fallback=True, dispatch=active_dispatch)
        if active_dispatch
        else get_ci_state(task, head_sha, include_run_fallback=True)
    )
    if active_dispatch:
        updated_dispatch = dict(active_dispatch)
        changed_dispatch = False
        new_run_id = ci.get("run_id")
        if isinstance(new_run_id, int) and not isinstance(new_run_id, bool) and new_run_id != updated_dispatch.get("run_id"):
            updated_dispatch["run_id"] = new_run_id
            changed_dispatch = True
        new_run_url = str(ci.get("run_url") or "").strip()
        if new_run_url and new_run_url != updated_dispatch.get("run_url"):
            updated_dispatch["run_url"] = new_run_url
            changed_dispatch = True
        if changed_dispatch:
            ctx["ci_dispatch"] = updated_dispatch
            run.context = ctx
            if not _commit(run):
                return STOP

    state = ci["state"]
    if state == "failure":
        previous_failed_sha = str(ctx.get("last_failed_ci_sha") or "").strip()
        details = build_ci_failure_details(pr, ci, previous_failed_sha)
        if details["sha"]:
            ctx["last_failed_ci_sha"] = details["sha"]
            ctx["ci_halt_head_sha"] = details["sha"]
        excerpt = ci_log_excerpt(task, details)
        if excerpt is not None:
            details["log_excerpt"] = excerpt
        ctx["ci_failure"] = details
        ctx.pop("no_new_stand_sha", None)
        run.context = ctx
        actions = ["restart_ci", "retry_run", "resume"]
        if excerpt and excerpt.get("history_only") is True:
            actions.insert(0, "squash_history")
        reason = format_ci_failure_reason(number, ci, details, no_new_stand=no_new_stand)
        if excerpt:
            from apps.cicd.ci_log import format_excerpt

            summary = format_excerpt(excerpt, limit=1200)
            if summary:
                reason = f"{reason}\n{summary}"
        return _halt(run, "CI_FAILED", reason, actions)
    if state == "success":
        changed_ctx = False
        for key in ("ci_failure", "no_new_stand_sha", "ci_halt_head_sha"):
            if key in ctx:
                ctx.pop(key, None)
                changed_ctx = True
        if changed_ctx:
            run.context = ctx
        return _merge_halt(run, task, number, "Die CI-Prüfung ist grün.", pr=pr, ci_green=True)
    if state == "none" and elapsed >= CI_REPORT_GRACE_SECONDS:
        return _verify_without_ci(run, task, number, head_sha, pr=pr)
    if elapsed >= limit:
        ctx.pop("no_new_stand_sha", None)
        if head_sha:
            ctx["ci_halt_head_sha"] = head_sha
        run.context = ctx
        reason = f"Die CI-Prüfung von PR #{number} ist nach {limit // 60} Min. noch nicht fertig."
        if no_new_stand:
            reason = f"{_no_new_stand_note(head_sha)} {reason}"
        return _halt(run, "CI_TIMEOUT", reason, ["resume"])
    return WAIT


def _verify_without_ci(
    run: AutomationRun, task: Task, number: Any, head_sha: str, *, pr: Optional[Dict[str, Any]] = None
) -> str:
    """Repo ohne CI-Status (7.3): der Prüflauf im Worktree ist der Nachweis. Der Lauf startet ihn selbst."""
    from apps.ai_assistant import verify_runs

    evidence = verify_runs.evidence_state(task, head_sha, "none")
    state = evidence["state"]
    if state == "passed":
        return _merge_halt(
            run, task, number, "Keine CI-Prüfung gemeldet; der Prüflauf im Worktree ist grün.", pr=pr, ci_green=False,
        )
    if state == "running":
        return WAIT
    if state == "failed":
        return _halt(
            run, "VERIFY_FAILED",
            f"Der Prüflauf für PR #{number} ist fehlgeschlagen ({evidence['run']['error']}).",
            ["retry_run", "resume"],
        )
    if state == "missing" and evidence["required"]:
        try:
            verify_runs.start(task, head_sha, actor="Automatiklauf")
        except verify_runs.VerifyError as exc:
            return _halt(run, "VERIFY_FAILED", f"Der Prüflauf für PR #{number} konnte nicht starten: {exc}", ["resume"])
        return WAIT
    note = "Für diesen Stand ist keine CI-Prüfung gemeldet."
    if state == "no_commands":
        note = evidence["message"]
    if task.release_id:
        note += " Ein Release-Task lässt sich erst mit erfolgreicher CI-Prüfung oder bestandenem Prüflauf mergen."
    elif evidence["required"]:
        note += " Der Merge braucht Ihre bewusste Entscheidung mit Begründung."
    return _merge_halt(run, task, number, note, pr=pr, ci_green=False)


def _merge_halt(
    run: AutomationRun,
    task: Task,
    number: Any,
    note: str,
    *,
    pr: Optional[Dict[str, Any]] = None,
    ci_green: Optional[bool] = None,
) -> str:
    from apps.projects.services_release_merge import check_task_merge
    from apps.tasks.services_forgejo import ForgejoSyncError, get_ci_state, get_pr, is_current_pr_approved

    run.step = "MERGE"
    if pr is None:
        try:
            pr = get_pr(task)
        except ForgejoSyncError as exc:
            return _halt(run, "FORGEJO", f"Der Pull-Request ist nicht abrufbar: {exc}", ["resume"])
    try:
        approved = is_current_pr_approved(task, pr)
    except ForgejoSyncError as exc:
        return _halt(run, "FORGEJO", f"Die PR-Freigabe konnte nicht geprüft werden: {exc}", ["resume"])
    ctx = dict(run.context or {})
    if not approved:
        approved_sha = str((task.forgejo_pr_approval or {}).get("head_sha") or "").strip()
        head_sha = str(pr.get("head_sha") or "").strip()
        approved_sha7 = approved_sha[:7]
        head_sha7 = head_sha[:7]
        if approved_sha7 and head_sha7:
            stale_detail = f"Freigabe gilt für {approved_sha7}, aktueller PR-Stand ist {head_sha7}."
        elif head_sha7:
            stale_detail = f"Keine Freigabe vorhanden, aktueller PR-Stand ist {head_sha7}."
        else:
            stale_detail = "Die PR-Freigabe passt nicht zum aktuellen PR-Stand."
        if ci_green is None:
            ci_is_green = (
                bool(head_sha)
                and get_ci_state(task, head_sha, include_run_fallback=True).get("state") == "success"
            )
        else:
            ci_is_green = bool(ci_green)
        actions = ["resume"]
        if ci_is_green and head_sha:
            ctx["stale_approval_sha"] = head_sha
            actions = ["approve_current_head", "resume"]
        else:
            ctx.pop("stale_approval_sha", None)
        ctx.pop("pending_reapprove", None)
        run.context = ctx
        reason = f"PR #{number}: {stale_detail} {note}".strip()
        return _halt(run, "APPROVAL_STALE", reason, actions)

    if "stale_approval_sha" in ctx or "pending_reapprove" in ctx:
        ctx.pop("stale_approval_sha", None)
        ctx.pop("pending_reapprove", None)
        run.context = ctx
    if task.release_id:
        check = check_task_merge(task)
        hard_block = check["hard_block_reason"]
        if hard_block or check["earlier_open_releases"]:
            details = [
                hard_block,
                "Prüfe im Releaseplan die Reihenfolge und den Status der Releases.",
                *check["reasons"],
            ]
            reason = "\n".join(detail for detail in details if detail)
            return _halt(
                run, "MERGE_READY",
                f"PR #{number} ist freigegeben. {note} Merge gesperrt.\n{reason}",
                ["resume"],
            )
    return _halt(
        run, "MERGE_READY",
        f"PR #{number} ist freigegeben. {note} Jetzt entscheidet der PO: „PR mergen“. "
        "Test-Bereitstellung und Prod-Promotion bleiben eigene Schritte.",
        ["merge", "resume"],
    )


@serialize_pr_operations
def _approve_pr_head_locked(task: Task, branch: str, base: str, head_sha: str) -> dict:
    from apps.projects.services_release_merge import task_merge_release
    from apps.tasks.services_forgejo import ForgejoSyncError, create_or_update_pr

    task.refresh_from_db()
    if task.is_paused or (task.project and getattr(task.project, "is_paused", False)):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    if task.forgejo_pr_merged:
        raise HttpError(409, "Der Pull-Request des Tasks wurde bereits gemergt.")
    release = task_merge_release(task)
    if release and base != (release.target_branch or "main"):
        raise ForgejoSyncError("Der Pull-Request zielt nicht auf den Zielbranch des Releases.")
    pr = create_or_update_pr(task, branch, base, head_sha)
    Task.objects.filter(pk=task.pk, forgejo_pr_merged=False).exclude(
        status__in=("APPROVED", "DONE", "CLOSED", "WONT_DO"),
    ).update(status="REVIEW" if task.ui_phase == Task.UiPhase.DUMMY else "APPROVED", updated_at=timezone.now())
    return pr


def _reapprove_current_pr_head(run: AutomationRun, task: Task, ctx: Dict[str, Any], pending: Dict[str, Any]) -> str:
    from apps.tasks.services_forgejo import ForgejoSyncError, get_ci_state, get_pr

    ctx.pop("pending_reapprove", None)
    run.context = ctx
    if task.forgejo_pr_merged:
        return _finish(run, "Der Pull-Request ist gemergt.")
    try:
        pr = get_pr(task)
    except ForgejoSyncError as exc:
        return _halt(run, "FORGEJO", f"Der Pull-Request ist nicht abrufbar: {exc}", ["resume"])
    number = pr.get("number")
    if pr.get("merged"):
        return _finish(run, f"PR #{number} ist gemergt.")
    if pr.get("state") != "open":
        return _halt(run, "PR_CLOSED", f"PR #{number} ist geschlossen, aber nicht gemergt.", ["resume"])
    head_sha = str(pr.get("head_sha") or "").strip()
    branch = str(pr.get("head_ref") or "").strip()
    base = str(pr.get("base_ref") or "").strip()
    expected_sha = str(pending.get("expected_sha") or "").strip()
    if expected_sha and head_sha.lower() != expected_sha.lower():
        ctx.pop("stale_approval_sha", None)
        ctx["ci_wait_started_at"] = timezone.now().isoformat()
        run.context = ctx
        _log(
            run,
            f"PR-Stand hat sich inzwischen auf {head_sha[:7] or 'unbekannt'} geändert – prüfe Stand erneut.",
            "INFO",
        )
        if not _commit(run):
            return STOP
        return _step_ci_wait(run, task)
    ci = get_ci_state(task, head_sha, include_run_fallback=True)
    if ci.get("state") != "success":
        ctx.pop("stale_approval_sha", None)
        ctx["ci_wait_started_at"] = timezone.now().isoformat()
        run.context = ctx
        return _goto(run, "CI_WAIT", "CI-Prüfung für den aktuellen Stand ist nicht grün – prüfe CI-Status erneut.")
    if not branch or not base or not head_sha:
        return _halt(run, "PUBLISH_FAILED", "PR-Branch, Zielbranch oder Head-SHA konnte nicht ermittelt werden.", ["resume"])
    try:
        approved_pr = _approve_pr_head_locked(task, branch, base, head_sha)
    except (ForgejoSyncError, HttpError) as exc:
        detail = exc.message if isinstance(exc, HttpError) else str(exc)
        return _halt(run, "PUBLISH_FAILED", f"Aktuellen Stand nicht freigegeben: {detail}", ["resume"])
    task.refresh_from_db(
        fields=["forgejo_pr_number", "forgejo_pr_url", "forgejo_pr_approval", "forgejo_pr_merged", "status"]
    )
    ctx.pop("stale_approval_sha", None)
    ctx["pr_number"] = approved_pr.get("number") or number
    ctx["pr_url"] = approved_pr.get("url") or pr.get("url") or task.forgejo_pr_url
    run.context = ctx
    _log(run, f"Aktuellen PR-Stand {head_sha[:7]} für PR #{number} freigegeben.", "INFO")
    return _merge_halt(run, task, number, "Die CI-Prüfung ist grün.", pr=pr, ci_green=True)


def _step_merge(run: AutomationRun, task: Task) -> str:
    ctx = dict(run.context or {})
    pending = ctx.get("pending_reapprove")
    if isinstance(pending, dict):
        return _reapprove_current_pr_head(run, task, ctx, pending)
    return _step_ci_wait(run, task)


STEP_FUNCTIONS: Dict[str, Callable[[AutomationRun, Task], str]] = {
    "RELEASE_CHECK": _step_release_check,
    "OVERLAP": _step_overlap,
    "START": _step_start,
    "IMPLEMENT": _step_implement,
    "EVALUATE": _step_evaluate,
    "SYNC": _step_sync,
    "PUBLISH": _step_publish,
    "CI_WAIT": _step_ci_wait,
    "MERGE": _step_merge,
}


def _load(run_id) -> Optional[AutomationRun]:
    return (
        AutomationRun.objects.select_related(
            "task__project", "task__application", "task__release", "task__thread", "execution_run"
        )
        .filter(id=run_id)
        .first()
    )


def step(run: AutomationRun) -> str:
    """Führt genau einen Schritt aus. Rückgabe: next (gleich weiter), wait (später erneut), stop."""
    if run.state != "ACTIVE":
        return STOP
    task = run.task
    if task.status == "WONT_DO" and run.step in ("OVERLAP", "START"):
        return _finish(run, "Der Task wurde verworfen.")
    if _paused(task):
        return _halt(run, "PAUSED", "Task oder Projekt ist pausiert (Not-Aus).", ["resume"])
    try:
        return STEP_FUNCTIONS[run.step](run, task)
    except Exception as exc:  # ein Fehler hält den Lauf an, statt ihn still zu beenden
        logger.exception("[Automatiklauf %s] Schritt %s fehlgeschlagen", run.id, run.step)
        return _halt(run, "ERROR", f"Unerwarteter Fehler im Schritt „{STEP_LABELS.get(run.step, run.step)}“: {exc}", ["resume"])


def advance(run_id, max_steps: int = 30) -> str:
    """Treibt den Lauf, bis er warten muss oder anhält (ohne zu schlafen)."""
    outcome = STOP
    for _ in range(max_steps):
        run = _load(run_id)
        if run is None:
            return STOP
        outcome = step(run)
        if outcome != NEXT:
            break
    return outcome


def _drive(run_id, token: str) -> None:
    close_old_connections()
    try:
        while True:
            claimed = AutomationRun.objects.filter(id=run_id, state="ACTIVE", driver_token=token).update(
                heartbeat_at=timezone.now()
            )
            if not claimed:
                return
            if advance(run_id) != WAIT:
                return
            time.sleep(POLL_SECONDS)
    except Exception:
        logger.exception("[Automatiklauf %s] Treiber beendet", run_id)
    finally:
        close_old_connections()


def _spawn(run: AutomationRun) -> None:
    token = uuid.uuid4().hex
    AutomationRun.objects.filter(pk=run.pk).update(driver_token=token, heartbeat_at=timezone.now())
    run.driver_token = token
    run_in_background(_drive, run.id, token)


def resume_orphaned_automation_runs() -> int:
    """Nimmt verwaiste aktive Läufe und fällige Kontingentpausen wieder auf."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=RESUME_AFTER_SECONDS)
    candidates = (
        AutomationRun.objects.filter(state="ACTIVE")
        .filter(Q(heartbeat_at__isnull=True) | Q(heartbeat_at__lt=cutoff))
        .values_list("id", "heartbeat_at")
    )
    resumed = 0
    for run_id, heartbeat in list(candidates):
        token = uuid.uuid4().hex
        # Nur ein Prozess übernimmt: gesetzt wird nur, wenn das Lebenszeichen noch das alte ist.
        claimed = AutomationRun.objects.filter(id=run_id, state="ACTIVE", heartbeat_at=heartbeat).update(
            heartbeat_at=now, driver_token=token
        )
        if claimed:
            run_in_background(_drive, run_id, token)
            resumed += 1
    resumed += _resume_quota_pauses(now)
    try:
        from apps.ai_assistant import concept_automation

        resumed += concept_automation.resume_orphaned_runs()
    except Exception:  # die Konzept-Läufe dürfen die Wiederaufnahme der Task-Läufe nie verhindern
        logger.exception("Wiederaufnahme der Konzept-Automatikläufe fehlgeschlagen")
    try:
        from apps.ai_assistant import release_automation

        resumed += release_automation.resume_orphaned_runs()
    except Exception:  # ebenso die Release-Läufe (TW-343)
        logger.exception("Wiederaufnahme der Release-Automatikläufe fehlgeschlagen")
    return resumed


def _resume_quota_pauses(now) -> int:
    candidates = AutomationRun.objects.filter(
        state="HALTED", step__in=("EVALUATE", "SYNC"), halt_code="QUOTA", context__has_key="quota_reset_at",
        task__status="IN_PROGRESS", task__is_for_developer=False, task__forgejo_pr_merged=False,
    ).select_related("task__project")
    resumed = 0
    for run in candidates:
        reset_at = parse_datetime(run.context["quota_reset_at"])
        if reset_at is None or timezone.is_naive(reset_at) or reset_at > now or _paused(run.task):
            continue
        token = uuid.uuid4().hex
        old_step = run.step
        ctx = dict(run.context or {})
        ctx.pop("quota_reset_at", None)
        if old_step == "SYNC":
            ctx.pop("synced", None)
            ctx["force_sync"] = True
            run.step = "SYNC"
            note = "Kontingent-Reset erreicht. Abgleich wird automatisch erneut gestartet."
        else:
            run.step = "IMPLEMENT"
            if (
                not ctx.get("extra_instruction")
                and not _is_check(run.task)
                and run.execution_run_id
                and AgentExecutionRun.objects.filter(pk=run.execution_run_id, worktree_has_changes=True).exists()
            ):
                ctx["extra_instruction"] = (
                    "Fortsetzung nach Unterbrechung: Prüfe die vorhandenen Änderungen im Task-Worktree "
                    "und führe die Umsetzung darauf weiter."
                )
            note = "Kontingent-Reset erreicht. Umsetzung wird automatisch erneut gestartet."
        run.context = ctx
        _log(run, note, "ACTION")
        claimed = AutomationRun.objects.filter(
            pk=run.pk, state="HALTED", step=old_step, halt_code="QUOTA", updated_at=run.updated_at,
        ).update(
            state="ACTIVE", step=run.step, halt_code="", halt_reason="", halt_actions=[], context=run.context,
            history=run.history, updated_at=now, heartbeat_at=now, driver_token=token,
        )
        if claimed:
            notifications.halt_ended(run, "fortgesetzt")
            run_in_background(_drive, run.id, token)
            resumed += 1
    return resumed


def _wake_concept_runs(task_id) -> None:
    """Sagt einem Konzept- oder Release-Lauf, der an diesem Task hält, dass es weitergeht."""
    try:
        from apps.ai_assistant import concept_automation

        concept_automation.wake_waiting_runs(task_id)
    except Exception:
        logger.exception("Konzept-Automatiklauf nicht geweckt")
    try:
        from apps.ai_assistant import release_automation

        release_automation.wake_waiting_runs(task_id)
    except Exception:
        logger.exception("Release-Automatiklauf nicht geweckt")


def on_task_merged(task: Task) -> None:
    """Der Pull-Request des Tasks ist gemergt: Der Lauf vor „PR mergen“ ist damit fertig."""
    run = open_run_for(task)
    if run is not None and run.step in ("CI_WAIT", "MERGE"):
        _finish(run, "Der Pull-Request ist gemergt.")
    _wake_concept_runs(task.id)


WATCHDOG_SECONDS = 60
_watchdog_started = threading.Lock()


def _watchdog_loop() -> None:
    while True:
        time.sleep(WATCHDOG_SECONDS)
        try:
            resume_orphaned_automation_runs()
        except Exception:  # z. B. Datenbank kurz gesperrt: beim nächsten Durchgang erneut
            logger.exception("Wiederaufnahme der Automatikläufe fehlgeschlagen")
        try:
            from apps.projects.services_apex import keepalive_tick

            keepalive_tick()  # TW-177: Lebenszeichen an APEX-Stages (Always Free)
        except Exception:
            logger.exception("APEX-Lebenszeichen fehlgeschlagen")
        try:
            from apps.projects.services_apex_preview import tick

            tick()
        except Exception:
            logger.exception("APEX-Vorschau-Aufträge konnten nicht fortgesetzt werden")
        try:
            from .pr_previews import tick

            tick()
        except Exception:
            logger.exception("Web-Vorschau-Aufträge konnten nicht fortgesetzt werden")
        try:
            from apps.projects.services_worker_release import tick

            tick()
        except Exception:
            logger.exception("Worker-Release-Update konnte nicht fortgesetzt werden")
        try:
            notifications.tick()  # TW-412: liegengebliebene Benachrichtigungen (auch nach Neustart)
        except Exception:
            logger.exception("Benachrichtigungen konnten nicht versendet werden")
        finally:
            close_old_connections()


def start_watchdog() -> bool:
    """Startet einmal je Serverprozess die Wiederaufnahme offener Läufe (auch ohne geöffneten Browser)."""
    if not _watchdog_started.acquire(blocking=False):
        return False
    threading.Thread(target=_watchdog_loop, name="automation-watchdog", daemon=True).start()
    return True


# ---------------------------------------------------------------------------
# Start, Aktionen, Abschluss
# ---------------------------------------------------------------------------

def open_run_for(task: Task) -> Optional[AutomationRun]:
    return AutomationRun.objects.filter(task=task, state__in=AutomationRun.OPEN_STATES).first()


def start_block_reason(task: Task) -> Optional[str]:
    """Grund, warum für diesen Task kein Automatiklauf starten kann (None = möglich)."""
    if open_run_for(task) is not None:
        return "Für diesen Task gibt es bereits einen Automatiklauf."
    if _paused(task):
        return "Task oder Projekt ist pausiert (Not-Aus)."
    if task.is_for_developer:
        return "Der Task ist für Entwickler reserviert (Human Challenge)."
    if task.forgejo_pr_merged:
        return "Der Pull-Request des Tasks ist bereits gemergt."
    if task.status not in START_STATUSES:
        return "Der Automatiklauf startet aus „To Do“ oder „In Bearbeitung“."
    if not _repo(task):
        return "Weder an der Anwendung noch am Projekt ist ein „Lokaler Repo-Pfad (Worker)“ eingetragen."
    return None


def start_run(
    task: Task, *, actor: str = "", profile_id: str = "", only_profile: bool = False, instruction: str = ""
) -> AutomationRun:
    reason = start_block_reason(task)
    if reason:
        raise AutomationError(reason)
    stored_profile_id, resolved_id, _ = validate_profile(profile_id, "IMPLEMENTATION")
    try:
        run = AutomationRun.objects.create(
            task=task,
            profile_id=stored_profile_id,
            only_profile=bool(only_profile and stored_profile_id),
            instruction=(instruction or "").strip()[:8000],
            context={"implementation_profile": resolved_id},
            triggered_by=actor,
            history=[{
                "at": timezone.now().isoformat(), "step": "RELEASE_CHECK", "kind": "STEP",
                "note": f"Automatiklauf gestartet von {actor or 'unbekannt'}.",
            }],
        )
    except IntegrityError:
        raise AutomationError("Für diesen Task gibt es bereits einen Automatiklauf.")
    _spawn(run)
    return run


def _resolve_profile_change(
    current_profile_id: str,
    current_only_profile: bool,
    profile_id: Optional[str],
    only_profile: Optional[bool],
) -> Optional[tuple[str, bool, str]]:
    """Berechnet einen Profilwechsel (gespeicherte_id, only_profile, aufgelöste_id) oder None ohne Wechsel."""
    if profile_id is None and only_profile is None:
        return None
    target_id = current_profile_id if profile_id is None else profile_id
    stored_id, resolved_id, _ = validate_profile(target_id, "IMPLEMENTATION")
    target_only = current_only_profile if only_profile is None else bool(only_profile)
    new_only = bool(target_only and stored_id)
    return stored_id, new_only, resolved_id


def update_profile(
    run: AutomationRun,
    *,
    profile_id: Optional[str] = None,
    only_profile: Optional[bool] = None,
    actor: str = "",
) -> AutomationRun:
    """Wechselt das CLI-Profil eines offenen Task-Laufs für den nächsten KI-Schritt, ohne laufende Läufe zu stören."""
    if run.state not in AutomationRun.OPEN_STATES:
        raise AutomationError("Der Automatiklauf ist bereits beendet.")
    resolved = _resolve_profile_change(run.profile_id, run.only_profile, profile_id, only_profile)
    if resolved is None:
        return run
    new_id, new_only, resolved_id = resolved
    if (new_id, new_only) == (run.profile_id, run.only_profile):
        return run
    ctx = dict(run.context or {})
    ctx["implementation_profile"] = resolved_id
    ctx["profile_switched"] = True
    history = list(run.history or [])
    history.append(
        profile_switch_entry(
            previous_profile_id=run.profile_id,
            previous_only_profile=run.only_profile,
            new_profile_id=new_id,
            new_only_profile=new_only,
            actor=actor,
            step=run.step,
        )
    )
    history = history[-HISTORY_MAX:]
    AutomationRun.objects.filter(pk=run.pk, state__in=AutomationRun.OPEN_STATES).update(
        profile_id=new_id, only_profile=new_only, context=ctx, history=history, updated_at=timezone.now(),
    )
    run.refresh_from_db()
    return run


def _rework_if_published(run: AutomationRun, task: Task) -> Optional[str]:
    """Nach dem Freigeben steht der Task auf Review/Freigegeben: für eine neue Runde zurück nach „In Bearbeitung“."""
    from apps.tasks.rework import REWORK_FROM_STATUSES, begin_rework

    if task.status == "IN_PROGRESS":
        return None
    if task.status not in REWORK_FROM_STATUSES or task.forgejo_pr_merged:
        label = dict(Task.STATUS_CHOICES).get(task.status, task.status)
        return f"Eine neue Umsetzung geht nur aus „In Bearbeitung“, Review oder Freigegeben (aktuell: {label})."
    begin_rework(task, run.triggered_by)
    task.status = "IN_PROGRESS"
    task.completed_at = None
    task.save(update_fields=["status", "completed_at", "updated_at"])
    return None


@serialize_pr_operations
def _merge_at_halt(run: AutomationRun, actor: str) -> None:
    from apps.ai_assistant.router import merge_approved_pull_request
    from apps.ai_assistant.schemas import WorktreeMergeIn

    run.refresh_from_db()
    if run.state != "HALTED" or run.step != "MERGE" or "merge" not in (run.halt_actions or []):
        raise AutomationError("Diese Aktion passt nicht zum aktuellen Halt.")
    if refresh(run).state == "HALTED":
        merge_approved_pull_request(run.task, WorktreeMergeIn(), actor=actor)


def _apply_merge_action(run: AutomationRun, actor: str) -> AutomationRun:
    try:
        _merge_at_halt(run, actor)
    except HttpError as exc:
        reason = f"Merge gesperrt: {exc.message}"[:2000]
        _log(run, f"Halt: {reason}", "HALT")
        AutomationRun.objects.filter(
            pk=run.pk, state="HALTED", step="MERGE", updated_at=run.updated_at,
        ).update(halt_code="MERGE_BLOCKED", halt_reason=reason, history=run.history, updated_at=timezone.now())
    run.refresh_from_db()
    return refresh(run)


def _rework_instruction(run: AutomationRun, ctx: Dict[str, Any]) -> str:
    """Prompt der Nachbesserung: Haltmeldung plus Auszug aus dem CI-Log bzw. Vorab-Scan (ohne Werte, TW-514)."""
    from apps.cicd.ci_log import format_excerpt, redact

    reason = redact(run.halt_reason or "")
    failure = ctx.get("ci_failure") if isinstance(ctx.get("ci_failure"), dict) else {}
    excerpt = failure.get("log_excerpt") if run.halt_code == "CI_FAILED" else None
    detail = ""
    if isinstance(excerpt, dict):
        detail = format_excerpt(excerpt)
        reason = reason.split("\n", 1)[0]  # der Auszug folgt vollständig
    elif run.halt_code in SECRET_HALT_CODES and isinstance(ctx.get("secret_scan"), dict):
        detail = _secret_scan_text(ctx["secret_scan"])
        reason = reason.split("\n", 1)[0]
    parts = [f"Nachbesserung: {reason}"]
    if detail:
        parts.append(detail)
    parts.append("Behebe die Ursache auf dem bestehenden Stand im Worktree.")
    return "\n".join(parts)


def apply_action(
    run: AutomationRun,
    action: str,
    actor: str = "",
    *,
    profile_id: Optional[str] = None,
    only_profile: Optional[bool] = None,
) -> AutomationRun:
    """Führt die Entscheidung des Menschen zu einem Halt aus und setzt den Lauf fort."""
    action = (action or "").strip()
    if action not in RUN_ACTIONS:
        raise AutomationError("Unbekannte Aktion.")
    if run.state not in AutomationRun.OPEN_STATES:
        raise AutomationError("Der Automatiklauf ist bereits beendet.")
    if action == "cancel":
        _log(run, f"Abgebrochen von {actor or 'unbekannt'}.", "CANCEL")
        AutomationRun.objects.filter(pk=run.pk, state__in=AutomationRun.OPEN_STATES).update(
            state="CANCELLED", halt_actions=[], history=run.history, finished_at=timezone.now(),
            updated_at=timezone.now(),
        )
        run.refresh_from_db()
        notifications.halt_ended(run, "abgebrochen")
        _wake_concept_runs(run.task_id)
        return run
    if run.state != "HALTED" or action not in (run.halt_actions or []):
        raise AutomationError("Diese Aktion passt nicht zum aktuellen Halt.")
    resolved_profile = _resolve_profile_change(run.profile_id, run.only_profile, profile_id, only_profile)
    if action == "merge":
        if resolved_profile is not None:
            run = update_profile(run, profile_id=resolved_profile[0], only_profile=resolved_profile[1], actor=actor)
        return _apply_merge_action(run, actor)

    task = Task.objects.select_related("project").get(pk=run.task_id)
    ctx = dict(run.context or {})
    ctx.pop("quota_reset_at", None)
    profile_updates: Dict[str, Any] = {}
    if resolved_profile is not None:
        new_id, new_only, resolved_id = resolved_profile
        ctx["implementation_profile"] = resolved_id
        if (new_id, new_only) != (run.profile_id, run.only_profile):
            ctx["profile_switched"] = True
            history = list(run.history or [])
            history.append(
                profile_switch_entry(
                    previous_profile_id=run.profile_id,
                    previous_only_profile=run.only_profile,
                    new_profile_id=new_id,
                    new_only_profile=new_only,
                    actor=actor,
                    step=run.step,
                )
            )
            run.history = history[-HISTORY_MAX:]
            profile_updates.update(profile_id=new_id, only_profile=new_only)
    step_now = run.step
    if action == "restart_ci":
        now_iso = timezone.now().isoformat()
        ctx["ci_dispatch"] = {
            "pending_dispatch": True,
            "requested_at": now_iso,
            "requested_by": actor or "unbekannt",
        }
        for key in ("ci_failure", "check_worktree_before_ci", "no_new_stand_sha", "pending_reapprove", "stale_approval_sha"):
            ctx.pop(key, None)
        ctx["ci_wait_started_at"] = now_iso
        step_now = "CI_WAIT"
    elif action == "retry_run":
        if task.status != "IN_PROGRESS" and AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
            raise AutomationError("Für diesen Task läuft bereits ein KI-Lauf.")
        problem = _rework_if_published(run, task)
        if problem:
            raise AutomationError(problem)
        for key in ("ci_dispatch", "check_worktree_before_ci", "no_new_stand_sha", "pending_reapprove", "stale_approval_sha"):
            ctx.pop(key, None)
        if run.halt_code in REWORK_HALT_CODES:
            ctx["extra_instruction"] = _rework_instruction(run, ctx)
        elif run.halt_code in ("QUOTA", "RUN_FAILED", "RUN_WARNING") and not _is_check(task) and (
            run.worktree_path
            or (
                run.execution_run_id
                and AgentExecutionRun.objects.filter(pk=run.execution_run_id, worktree_has_changes=True).exists()
            )
        ):
            ctx["extra_instruction"] = (
                "Fortsetzung nach Unterbrechung: Prüfe die vorhandenen Änderungen im Task-Worktree "
                "und führe die Umsetzung darauf weiter."
            )
        step_now = "IMPLEMENT"
    elif action == "squash_history":
        # Nur über den Worker: Feature-Branch, Tree-Vergleich, Secret-Scan, --force-with-lease (TW-514)
        if task.forgejo_pr_merged:
            raise AutomationError("Der Pull-Request ist bereits gemergt.")
        ctx["squash_request"] = {
            "expected_head": str(ctx.get("ci_halt_head_sha") or "") if run.halt_code == "CI_FAILED" else "",
            "requested_by": actor or "unbekannt",
            "requested_at": timezone.now().isoformat(),
        }
        for key in ("ci_dispatch", "check_worktree_before_ci", "build_check"):
            ctx.pop(key, None)
        step_now = "PUBLISH"
    elif action == "merge_remote_branch":
        ctx["merge_remote_branch"] = True
        ctx.pop("build_check", None)
        step_now = "PUBLISH"
    elif action == "accept_result":
        ctx["accept_result"] = True
        step_now = "EVALUATE"
    elif action == "acknowledge_incident":
        from apps.ai_assistant.incidents import acknowledge

        if run.execution_run_id:
            acknowledge(AgentExecutionRun(pk=run.execution_run_id), actor)
        step_now = "EVALUATE"
    elif action == "continue_without_tests":
        ctx["accept_no_tests"] = True
        step_now = "EVALUATE"
    elif action in ("sync", "retry_sync"):
        if task.status != "IN_PROGRESS" and AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
            raise AutomationError("Für diesen Task läuft bereits ein KI-Lauf.")
        problem = _rework_if_published(run, task)
        if problem:
            raise AutomationError(problem)
        for key in ("ci_dispatch", "check_worktree_before_ci", "no_new_stand_sha", "pending_reapprove", "stale_approval_sha"):
            ctx.pop(key, None)
        ctx["force_sync"] = True
        ctx.pop("synced", None)
        step_now = "SYNC"
    elif action == "approve_current_head":
        for key in ("check_worktree_before_ci", "no_new_stand_sha"):
            ctx.pop(key, None)
        ctx["pending_reapprove"] = {
            "expected_sha": str(ctx.get("stale_approval_sha") or "").strip(),
            "requested_by": actor or "unbekannt",
            "requested_at": timezone.now().isoformat(),
        }
        step_now = "MERGE"
    elif step_now == "MERGE":
        for key in ("check_worktree_before_ci", "no_new_stand_sha", "pending_reapprove", "stale_approval_sha"):
            ctx.pop(key, None)
        step_now = "CI_WAIT"  # „Erneut prüfen“ vor dem Merge: Stand des PR und der CI neu lesen
        ctx["ci_wait_started_at"] = timezone.now().isoformat()
    elif step_now == "CI_WAIT":
        if run.halt_code == "CI_FAILED":
            ctx.pop("ci_dispatch", None)
        if run.halt_code in CI_RESUME_WORKTREE_HALT_CODES:
            ctx["check_worktree_before_ci"] = run.halt_code
        ctx["ci_wait_started_at"] = timezone.now().isoformat()

    run.context = ctx
    run.step = step_now
    _log(run, f"{ACTION_LABELS[action]} ({actor or 'unbekannt'}).", "ACTION")
    # Eine Antwort gilt für genau einen Halt: nur der erste Aufruf setzt den Lauf fort.
    changed = AutomationRun.objects.filter(
        pk=run.pk, state="HALTED", halt_code=run.halt_code, updated_at=run.updated_at,
    ).update(
        state="ACTIVE", step=step_now, halt_code="", halt_reason="", halt_actions=[], context=ctx,
        history=run.history, updated_at=timezone.now(), **profile_updates,
    )
    if not changed:
        raise AutomationError("Der Halt wurde inzwischen schon beantwortet.")
    run.refresh_from_db()
    notifications.halt_ended(run, "fortgesetzt")
    _spawn(run)
    _wake_concept_runs(run.task_id)
    return run


def continue_after_answer(task: Task, followup: AgentExecutionRun, actor: str = "") -> bool:
    """Die Rückfrage ist beantwortet: Der Lauf wartet jetzt auf den Folgelauf. True = Lauf fortgesetzt."""
    run = AutomationRun.objects.filter(task=task, state="HALTED", halt_code="QUESTION").first()
    if run is None:
        return False
    _log(run, f"Rückfrage beantwortet von {actor or 'unbekannt'}: Folgelauf gestartet.", "ACTION")
    ctx = dict(run.context or {})
    for key in ("accept_result", "accept_no_tests", "synced", "sync_run_id"):
        ctx.pop(key, None)
    changed = AutomationRun.objects.filter(pk=run.pk, state="HALTED", halt_code="QUESTION").update(
        state="ACTIVE", step="EVALUATE", execution_run=followup, halt_code="", halt_reason="", halt_actions=[],
        context=ctx, history=run.history, updated_at=timezone.now(),
    )
    if not changed:
        return False
    run.refresh_from_db()
    notifications.halt_ended(run, "fortgesetzt")
    _spawn(run)
    _wake_concept_runs(run.task_id)
    return True


def refresh(run: AutomationRun) -> AutomationRun:
    """Hält der Lauf vor „PR mergen“ und der PR ist inzwischen gemergt, ist der Lauf fertig."""
    if run.state == "HALTED" and run.step == "MERGE":
        if Task.objects.filter(pk=run.task_id, forgejo_pr_merged=True).exists():
            _finish(run, "Der Pull-Request ist gemergt.")
            run.refresh_from_db()
            _wake_concept_runs(run.task_id)
    return run


def serialize(run: AutomationRun) -> Dict[str, Any]:
    task = run.task
    position = STEP_ORDER.index(run.step) if run.step in STEP_ORDER else 0
    finished = run.state == "DONE"
    steps = []
    for index, name in enumerate(STEP_ORDER):
        if finished or index < position:
            status = "done"
        elif index == position:
            status = "halted" if run.state == "HALTED" else ("cancelled" if run.state == "CANCELLED" else "current")
        else:
            status = "open"
        steps.append({"id": name, "label": STEP_LABELS[name], "status": status})
    ctx = run.context or {}
    return {
        "id": run.id,
        "task_id": run.task_id,
        "task_key": task.task_key,
        "task_title": task.title,
        "task_status": task.status,
        "state": run.state,
        "step": run.step,
        "step_label": STEP_LABELS.get(run.step, run.step),
        "steps": steps,
        "halt_code": run.halt_code,
        "halt_reason": run.halt_reason,
        "halt_actions": [{"id": a, "label": _action_label(run, a)} for a in (run.halt_actions or [])],
        "profile_id": run.profile_id or ctx.get("implementation_profile") or "",
        "only_profile": run.only_profile,
        "instruction": run.instruction,
        "execution_run_id": run.execution_run_id,
        "worktree_path": run.worktree_path,
        "branch": run.branch,
        "base_branch": run.base_branch,
        "pr_number": task.forgejo_pr_number or ctx.get("pr_number"),
        "pr_url": task.forgejo_pr_url or ctx.get("pr_url") or "",
        "ci_failure": (
            ctx.get("ci_failure")
            if run.state == "HALTED" and run.halt_code == "CI_FAILED" and isinstance(ctx.get("ci_failure"), dict)
            else None
        ),
        "secret_scan": (
            ctx.get("secret_scan")
            if run.state == "HALTED" and run.halt_code in SECRET_HALT_CODES and isinstance(ctx.get("secret_scan"), dict)
            else None
        ),
        "question": _open_question(run),
        # Merge, Test und Prod getrennt (aus Nachweisen): Der Halt vor „PR mergen“ ist nicht das Ende der Auslieferung
        "delivery": _delivery(task),
        "history": list(run.history or []),
        "triggered_by": run.triggered_by,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "finished_at": run.finished_at,
    }


def _action_label(run: AutomationRun, action: str) -> str:
    if action == "retry_run" and run.halt_code in REWORK_HALT_CODES:
        return "Erneut prüfen und nachbessern"
    return ACTION_LABELS.get(action, action)


def _delivery(task: Task) -> Dict[str, Any]:
    from apps.tasks.delivery import delivery_state

    return delivery_state(task)


def _open_question(run: AutomationRun) -> Optional[Dict[str, Any]]:
    """Offene Rückfrage, an der der Lauf gerade hält (für die Antwort direkt am Task)."""
    if run.state != "HALTED" or run.halt_code != "QUESTION" or not run.execution_run_id:
        return None
    from apps.ai_assistant.questions import open_question_for_run, serialize as serialize_question

    question = open_question_for_run(run.execution_run)
    return serialize_question(question) if question else None
