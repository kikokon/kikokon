from apps.system_settings.fallback_user import fallback_display_name
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone as datetime_timezone
import logging
import os
import threading
import time
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID
from django.db import close_old_connections
from django.db.models import Q
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router, File, UploadedFile
from ninja.errors import HttpError

from config.upload_validation import DOCX_TYPE, PDF_TYPE, validate_upload

from apps.tasks.models import Task
from apps.tasks.release_gate import ReleaseRequiredError, ensure_implementation_release
from apps.ai_assistant.attachments import data_url_attachment
from apps.ai_assistant.freshness import (
    add_freshness_check,
    apply_stop_outcome,
    extract_stop_outcome,
    has_freshness_check,
)
from apps.ai_assistant.followups import (
    add_followup_instruction,
    create_followups,
    followup_step,
    parse_followups,
)
from apps.ai_assistant.models import PromptLog, AgentExecutionRun
from apps.ai_assistant.schemas import (
    OllamaStatusOut,
    PromptExecuteIn,
    PromptExecuteOut,
    GenerateYamlIn,
    GenerateYamlOut,
    PromptLogOut,
    PromptLogSummaryOut,
    PromptLogPagedOut,
    PromptCleanupOut,
    ClaudeAuditIn,
    ClaudeAuditOut,
    AgentExecutionRunOut,
    AgentRunResolveIn,
    IncidentFollowupIn,
    WorkerStatusOut,
    WorkerModelsOut,
    WorkerProfileTestOut,
    WorkerActionOut,
    WorkerExecuteIn,
    WorkerExecuteOut,
    ProjectAiUsageOut,
    ProjectAiPersonUsageOut,
    ProjectAiModelUsageOut,
    ProjectAiPurposeUsageOut,
    WorktreeStatusOut,
    WorktreeApproveIn,
    WorktreeMergeIn,
    WorktreeActionOut,
    WorktreePrOut,
    WorktreePreviewOut,
    HelpChatIn,
    HelpChatOut,
)
from apps.ai_assistant.services import OllamaService
from apps.ai_assistant.claude_service import ClaudeAuditService
from apps.ai_assistant.worker_service import WorkerService, cli_model_name, complete_prompt_log
from apps.ai_assistant.run_outcome import classify_run, extract_test_evidence
from apps.ai_assistant.sandbox_service import TaskWorktreeService, is_task_worktree
from apps.tasks.services_forgejo import serialize_pr_operations
from apps.ai_assistant.skills_registry import (
    SUPERPOWERS_SKILLS,
    get_default_implementation_skill_id,
    is_refinement_skill,
)
from config.legacy_names import canonical_profile_id, request_header

router = Router()


# ---------------------------------------------------------------------------
# KI-Umsetzung im Hintergrund mit Warteschlange
# ---------------------------------------------------------------------------
# Mehrere Umsetzungen gleichzeitig bremsen sich auf dem Worker gegenseitig aus (Timeouts nach 20 Min.)
# und legen parallel Worktrees im selben Repo an. Deshalb läuft immer nur eine Umsetzung, die anderen
# warten. Die Sperre ist eine Datei-Sperre, damit sie über alle Gunicorn-Worker-Prozesse gilt.
CLI_QUEUE_LOCK_NAME = ".worker-cli-queue.lock"
# Wie lange ein Lauf höchstens in der Warteschlange stehen darf, bevor er als verwaist gilt.
CLI_QUEUE_MAX_WAIT_MINUTES = 180


def _queue_lock_path():
    from django.conf import settings as dj_settings

    base = getattr(dj_settings, "DATA_DIR", None) or getattr(dj_settings, "BASE_DIR", ".")
    return os.path.join(str(base), CLI_QUEUE_LOCK_NAME)


@contextmanager
def cli_queue_slot():
    """Exklusiver Platz für eine KI-Umsetzung (blockiert, bis der vorherige Lauf fertig ist)."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - nur Windows-Entwicklung ohne fcntl
        yield
        return
    path = _queue_lock_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a+") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _append_step(run_id, step_type: str, title: str, detail: str = "", *, code: Optional[str] = None, **fields) -> None:
    run = AgentExecutionRun.objects.filter(id=run_id).first()
    if not run:
        return
    steps = list(run.steps or [])
    steps.append(
        {
            "step_index": len(steps) + 1,
            "type": step_type,
            "title": title,
            "detail": detail[:500],
            "timestamp": timezone.now().isoformat(),
        }
    )
    if code:
        steps[-1]["code"] = code
    run.steps = steps
    for key, value in fields.items():
        setattr(run, key, value)
    run.save(update_fields=["steps", *fields.keys()])


PROGRESS_STEP_SECONDS = 60
HEARTBEAT_SECONDS = 15
# Ohne Abfrage in dieser Zeit gilt ein Lauf mit Worker-Job als verwaist und wird wieder aufgenommen.
RESUME_AFTER_SECONDS = 60


def _progress_reporter(run_id):
    """Meldet Zwischenstände eines Worker-Jobs am Lauf: Lebenszeichen und höchstens ein Schritt pro Minute."""
    last = {"heartbeat": 0.0, "step": time.monotonic(), "files": None}

    def report(view: Dict[str, Any]) -> None:
        now = time.monotonic()
        if now - last["heartbeat"] >= HEARTBEAT_SECONDS:
            last["heartbeat"] = now
            AgentExecutionRun.objects.filter(id=run_id, status="PENDING").update(poll_heartbeat_at=timezone.now())
        files = view.get("changed_files_count")
        files_changed = files is not None and files != last["files"] and (files or last["files"] is not None)
        if now - last["step"] < PROGRESS_STEP_SECONDS and not (files_changed and now - last["step"] >= 20):
            return
        last["step"], last["files"] = now, files
        minutes = max(1, int((view.get("elapsed_sec") or 0) / 60))
        parts = [f"läuft seit {minutes} Min."]
        if files:
            parts.append(f"{files} Datei(en) geändert")
        idle = int(view.get("idle_sec") or 0)
        if idle >= 30:
            parts.append(f"seit {idle} s keine Aktivität")
        tail = [line.strip() for line in str(view.get("output_tail") or "").splitlines() if line.strip()]
        _append_step(run_id, "PROGRESS", "Zwischenstand: " + ", ".join(parts), tail[-1] if tail else "")

    return report


def _finish_worker_run(run_id, res: Dict[str, Any], ctx: Dict[str, Any]) -> None:
    """Bewertet das Ergebnis eines CLI-Laufs und schließt den Lauf ab (auch nach einer Wiederaufnahme)."""
    task_id_val = ctx.get("task_id")
    cli_val = ctx.get("cli") or ""
    post_process_val = ctx.get("post_process")
    actor_val = ctx.get("actor") or ""
    write_run = bool(ctx.get("write_run"))
    bg_task = (
        Task.objects.select_related("project", "application").filter(id=task_id_val).first() if task_id_val else None
    )
    if actor_val and ctx.get("prompt_log_id"):
        PromptLog.objects.filter(id=ctx["prompt_log_id"], triggered_by="").update(triggered_by=actor_val)
    elif actor_val and bg_task is not None:
        latest_log = PromptLog.objects.filter(task=bg_task, triggered_by="").order_by("-created_at").first()
        if latest_log:
            latest_log.triggered_by = actor_val
            latest_log.save(update_fields=["triggered_by"])

    output = res.get("output") or ""
    has_changes = None
    if write_run and bg_task is not None:
        try:
            wt_status = TaskWorktreeService().get_worktree_status(bg_task, repo_path_override=ctx.get("repo_override"))
            if wt_status.get("exists"):
                has_changes = bool(wt_status.get("has_changes"))
        except Exception as exc:  # Worker nicht erreichbar: dann zählt nur der Ausgang der CLI
            logging.getLogger(__name__).info("Worktree-Status nach Lauf %s nicht abrufbar: %s", run_id, exc)
    finished_at = timezone.now()
    if isinstance(res.get("finished_at"), (int, float)):
        try:
            finished_at = datetime.fromtimestamp(res["finished_at"], tz=datetime_timezone.utc)
        except (ValueError, OverflowError, OSError):
            pass
    verdict = classify_run(
        ok=bool(res.get("success")),
        cli_outcome=res.get("cli_outcome") or "",
        output=output,
        write_run=write_run,
        has_changes=has_changes,
        error_text=res.get("error") or "",
        stderr=res.get("stderr") or "",
        observed_at=timezone.localtime(finished_at, timezone.get_default_timezone()),
    )
    usable = verdict["usable"]
    if usable and not res.get("success"):
        res = {**res, "success": True}  # CLI hing nach getaner Arbeit: Ergebnis gilt
    if verdict["cli_outcome"] == "KONTINGENT":
        logging.getLogger(__name__).warning("[CLI %s] Kontingentpause bei Lauf %s", cli_val, run_id)
    if verdict["status"] == "FAILED":
        task_ref = (
            f"TW-{bg_task.task_number}" if bg_task and getattr(bg_task, "task_number", None) else str(task_id_val or "-")
        )
        logging.getLogger(__name__).error(
            "[CLI %s] Task=%s Fehler: %s", cli_val, task_ref,
            res.get("error") or output or "Unbekannter CLI-Fehler",
        )

    bg_run = AgentExecutionRun.objects.filter(id=run_id).first()
    if bg_run:
        steps = list(bg_run.steps or [])

        def add_step(step_type: str, title: str, detail: str) -> None:
            steps.append({
                "step_index": len(steps) + 1, "type": step_type, "title": title, "detail": detail[:500],
                "timestamp": timezone.now().isoformat(),
            })

        add_step(
            "COMPLETED" if usable else "ERROR",
            "CLI-Ausführung abgeschlossen" if usable else "CLI-Fehler",
            output or res.get("error") or "",
        )
        if verdict["title"]:
            add_step("WARNING" if verdict["status"] != "SUCCESS" else "INFO", verdict["title"], verdict["detail"])
        from apps.ai_assistant.incidents import collect_incidents, incident_steps as reported_incident_steps
        from apps.ai_assistant.worker_service import incident_steps

        for incident_step in incident_steps(res.get("incidents") or []):  # TW-506: gesperrte Befehle
            steps.append({**incident_step, "step_index": len(steps) + 1, "timestamp": timezone.now().isoformat()})
        # TW-507: Abschnitt „Zwischenfälle“ und Sperrtreffer strukturiert am Lauf (ohne komplette Ausgaben)
        try:
            run_incidents = collect_incidents(output, res.get("incidents") or [])
        except Exception as exc:  # die Erkennung darf den Abschluss des Laufs nie verhindern
            logging.getLogger(__name__).warning("[CLI %s] Zwischenfälle nicht ausgewertet: %s", cli_val, exc)
            run_incidents = []
        for incident_step in reported_incident_steps(run_incidents):
            steps.append({**incident_step, "step_index": len(steps) + 1, "timestamp": timezone.now().isoformat()})
        if run_incidents:
            bg_run.incidents = run_incidents
            bg_run.incidents_acknowledged_at = None
            bg_run.incidents_acknowledged_by = ""
        is_implementation = usable and not post_process_val and bool(ctx.get("implementation"))
        stop_outcome = extract_stop_outcome(output) if is_implementation else None
        if is_implementation and not stop_outcome and bg_task is not None:
            # Folgetasks VOR dem Abschluss anlegen, damit der Dialog sie beim Status SUCCESS schon sieht
            try:
                created = create_followups(bg_task, parse_followups(output))
                if created:
                    steps.append(followup_step(created, len(steps) + 1))
            except Exception as exc:  # Folgetasks dürfen den Lauf nie scheitern lassen
                logging.getLogger(__name__).warning("[CLI %s] Folgetasks nicht angelegt: %s", cli_val, exc)
        bg_run.model_name = res.get("model") or bg_run.model_name
        bg_run.summary = output or res.get("error") or ""
        if verdict["title"] and verdict["status"] != "SUCCESS":
            bg_run.summary = f"{verdict['title']}. {verdict['detail']}\n\n{bg_run.summary}".strip()
        bg_run.total_duration_ms = int(res.get("duration_ms") or 0)
        bg_run.steps = steps
        bg_run.phase = ""
        bg_run.cli_outcome = verdict["cli_outcome"]
        if verdict.get("quota_reset_at"):
            bg_run.resume_context = {**(bg_run.resume_context or {}), "quota_reset_at": verdict["quota_reset_at"].isoformat()}
        bg_run.cli_exit_code = res.get("exit_code")
        bg_run.worktree_has_changes = has_changes
        bg_run.changed_files_count = res.get("changed_files_count")
        bg_run.test_evidence = extract_test_evidence(output)
        if usable and not post_process_val and bg_task is not None:
            from apps.ai_assistant.check_tasks import save_check_result

            if save_check_result(bg_task, bg_run, output):
                add_step("INFO", "Ergebnis am Task gespeichert", "Der Bericht der Prüfaufgabe steht als Kommentar am Task.")
                bg_run.steps = steps
        if write_run and usable and bg_task is not None:
            # Nachbesserung: Hat der Lauf die Berührungsfläche vergrößert, die neuen Dateien nachprüfen
            try:
                from apps.tasks.rework import recheck_after_run

                rework = recheck_after_run(bg_task)
                if rework and rework.get("note"):
                    add_step("WARNING", "Überschneidung nach der Nachbesserung", rework["note"])
                    bg_run.steps = steps
            except Exception as exc:  # die Nachprüfung darf den Lauf nie scheitern lassen
                logging.getLogger(__name__).warning("[CLI %s] Nachprüfung der Nachbesserung fehlgeschlagen: %s", cli_val, exc)
        if stop_outcome:
            # NEEDS_REDESIGN → zurück in die Schärfung, ALREADY_DONE → zur Prüfung (Duplikat?).
            # Setzt Status WARNING und speichert in einem Schritt (kein kurzes SUCCESS dazwischen).
            apply_stop_outcome(bg_task, bg_run, stop_outcome[0], stop_outcome[1], output)
        else:
            bg_run.status = verdict["status"]
            if is_implementation and bg_task is not None:
                # Braucht die KI eine Entscheidung, steht der Lauf auf „Wartet auf Antwort“ (Karte im Posteingang)
                from apps.ai_assistant.questions import record_question

                try:
                    record_question(bg_task, bg_run, output, cli_val)
                except Exception as exc:  # die Rückfrage darf den Abschluss des Laufs nie verhindern
                    logging.getLogger(__name__).warning("[CLI %s] Rückfrage nicht angelegt: %s", cli_val, exc)
            bg_run.save()
    if post_process_val and bg_task is not None:
        POST_PROCESSORS[post_process_val](bg_task, res)
    elif post_process_val and bg_run is not None and post_process_val in RUN_POST_PROCESSORS:
        RUN_POST_PROCESSORS[post_process_val](bg_run, res)


def _fail_run(run_id, cli_val, exc: Exception) -> None:
    logging.getLogger(__name__).error("[CLI %s] Hintergrund-Job %s fehlgeschlagen: %s", cli_val, run_id, exc)
    bg_run = AgentExecutionRun.objects.filter(id=run_id).first()
    if bg_run:
        bg_run.status = "FAILED"
        bg_run.phase = ""
        bg_run.summary = str(exc)
        bg_run.save()
        post_process_val = (bg_run.resume_context or {}).get("post_process")
        if post_process_val in RUN_POST_PROCESSORS:
            RUN_POST_PROCESSORS[post_process_val](bg_run, {"success": False, "error": str(exc)})
        else:
            from apps.ai_assistant.preview_feedback_ai import apply_feedback_suggestion_result

            apply_feedback_suggestion_result(bg_run, {"success": False, "error": str(exc)})


def _run_worker_async(
    run_id,
    task_id_val,
    cli_val,
    prompt_val,
    timeout_val,
    auto_wake_val,
    use_repo_val,
    use_wt_val,
    cwd_val,
    repo_override_val,
    actor_val,
    post_process_val=None,
    read_only_refinement=False,
    require_existing_worktree=False,
    project_id=None,
):
    close_old_connections()
    try:
        with cli_queue_slot():
            run = AgentExecutionRun.objects.filter(id=run_id).first()
            if not run or run.status != "PENDING":
                return  # inzwischen abgebrochen oder als verwaist markiert
            bg_task = (
                Task.objects.select_related("project", "application").filter(id=task_id_val).first()
                if task_id_val
                else None
            )
            if task_id_val and post_process_val != "touch_surface" and not read_only_refinement:
                try:
                    if bg_task is None:
                        raise HttpError(404, "Der Task wurde inzwischen gelöscht.")
                    _ensure_task_ready_for_ai_implementation(bg_task)
                except HttpError as exc:
                    _append_step(
                        run_id, "ERROR", "KI-Umsetzung nicht gestartet", str(exc),
                        code=exc.code if isinstance(exc, ReleaseRequiredError) else None,
                        status="FAILED", summary=str(exc), phase="",
                    )
                    return
            _append_step(
                run_id, "STARTED", "Umsetzung gestartet", "Platz in der Warteschlange erhalten.",
                started_at=timezone.now(), phase="LAEUFT", poll_heartbeat_at=timezone.now(),
            )
            if bg_task and use_repo_val and use_wt_val:
                from apps.projects.models_applications import task_repo

                current_repo = task_repo(bg_task)[1]
                if current_repo and repo_override_val and current_repo != repo_override_val:
                    detail = "Das Ziel-Repository wurde seit dem Einreihen des KI-Laufs geändert. Bitte erneut starten."
                    _append_step(run_id, "ERROR", "KI-Umsetzung nicht gestartet", detail,
                                 status="FAILED", summary=detail, phase="")
                    return
            eff_cwd = cwd_val
            in_worktree = False
            worktree_info = {}
            verify_context = None
            if require_existing_worktree:
                status = (
                    TaskWorktreeService(auto_wake=bool(auto_wake_val)).get_worktree_status(
                        bg_task, repo_path_override=repo_override_val
                    )
                    if bg_task and repo_override_val else {}
                )
                if not (
                    status.get("supported") and status.get("exists")
                    and status.get("has_changes") and status.get("worktree_path")
                ):
                    detail = (
                        status.get("message")
                        if status.get("supported") is False and status.get("message")
                        else "Der bestehende Task-Worktree mit Änderungen ist nicht verfügbar."
                    )
                    _append_step(
                        run_id, "ERROR", "Abschlusslauf nicht gestartet", detail,
                        status="FAILED", summary=detail, phase="",
                    )
                    return
                eff_cwd = status["worktree_path"]
                worktree_info = status
                in_worktree = True
            elif use_repo_val and use_wt_val and bg_task and repo_override_val:
                prepared = TaskWorktreeService(auto_wake=bool(auto_wake_val)).prepare_worktree(
                    bg_task, repo_path_override=repo_override_val
                )
                if prepared.get("supported") and prepared.get("worktree_path"):
                    eff_cwd = prepared["worktree_path"]
                    worktree_info = prepared
                    in_worktree = True

            if bg_task and use_repo_val and use_wt_val:
                from apps.ai_assistant.verify_runs import (
                    application_repo, add_verification_context, verification_context, describe_context,
                )

                if application_repo(bg_task) and not in_worktree:
                    detail = "Der Worktree der Zielanwendung ist nicht verfügbar. Bitte den Repo-Pfad prüfen."
                    _append_step(run_id, "ERROR", "KI-Umsetzung nicht gestartet", detail,
                                 status="FAILED", summary=detail, phase="")
                    return
                if in_worktree:
                    verify_context = verification_context(bg_task, worktree_info)
                    prompt_val = add_verification_context(prompt_val, verify_context)
                    _append_step(run_id, "INFO", "Effektiver Prüfkontext", describe_context(verify_context))

            ctx = {
                "task_id": str(task_id_val) if task_id_val else None,
                "cli": cli_val,
                "timeout_sec": int(timeout_val or 0),
                "post_process": post_process_val,
                "actor": actor_val or "",
                "repo_override": repo_override_val,
                "implementation": has_freshness_check(prompt_val),
                # Umsetzung im Worktree: Der Lauf soll Dateien ändern.
                "write_run": bool(in_worktree and not read_only_refinement and not post_process_val),
            }

            if verify_context is not None:
                ctx["verification_context"] = verify_context
                AgentExecutionRun.objects.filter(id=run_id).update(resume_context=ctx)

            def job_started(job_id: str, prompt_log_id) -> None:
                ctx["prompt_log_id"] = str(prompt_log_id) if prompt_log_id else None
                AgentExecutionRun.objects.filter(id=run_id).update(
                    worker_job_id=job_id, resume_context=ctx, poll_heartbeat_at=timezone.now()
                )

            project_context = {}
            if project_id and bg_task is None:
                from apps.projects.models import Project

                project_context["project"] = Project.objects.get(id=project_id)
            res = WorkerService().execute_cli(
                cli=cli_val,
                prompt=prompt_val,
                timeout_sec=timeout_val,
                auto_wake=auto_wake_val,
                task=bg_task,
                cwd=eff_cwd,
                job_id=run_id.hex if hasattr(run_id, "hex") else str(run_id).replace("-", ""),
                on_job_started=job_started,
                on_progress=_progress_reporter(run_id),
                **project_context,
            )
        _finish_worker_run(run_id, res, ctx)
    except Exception as exc:
        _fail_run(run_id, cli_val, exc)
    finally:
        close_old_connections()


def _resume_run_async(run_id) -> None:
    """Nimmt einen Lauf wieder auf, dessen Abfrage ein Backend-Neustart unterbrochen hat."""
    close_old_connections()
    cli_val = ""
    stop_ticker = threading.Event()

    def keep_claim() -> None:
        # Solange die Wiederaufnahme auf den Platz in der Warteschlange wartet, fragt niemand den Job ab.
        # Ohne Lebenszeichen würde der Lauf sonst jede Minute ein weiteres Mal aufgenommen.
        try:
            while not stop_ticker.wait(HEARTBEAT_SECONDS):
                AgentExecutionRun.objects.filter(id=run_id, status="PENDING").update(poll_heartbeat_at=timezone.now())
        finally:
            close_old_connections()

    threading.Thread(target=keep_claim, daemon=True).start()
    try:
        with cli_queue_slot():
            run = AgentExecutionRun.objects.filter(id=run_id).first()
            if not run or run.status != "PENDING" or not run.worker_job_id:
                return
            ctx = dict(run.resume_context or {})
            cli_val = ctx.get("cli") or ""
            _append_step(
                run_id, "RESUMED", "Lauf wieder aufgenommen",
                "Das Backend wurde neu gestartet; der Lauf auf dem Worker lief weiter.",
                poll_heartbeat_at=timezone.now(), phase="LAEUFT",
            )
            worker = WorkerService()
            started = run.started_at or run.created_at
            remaining = int(ctx.get("timeout_sec") or 0) - int((timezone.now() - started).total_seconds())
            data = worker.wait_for_job(run.worker_job_id, max(0, remaining), on_progress=_progress_reporter(run_id))
            res = worker.job_result(data, cli_val)
            try:
                complete_prompt_log(ctx.get("prompt_log_id"), res)
            except Exception:
                pass
        _finish_worker_run(run_id, res, ctx)
    except Exception as exc:
        _fail_run(run_id, cli_val, exc)
    finally:
        stop_ticker.set()
        close_old_connections()


def resume_orphaned_job_runs() -> int:
    """Startet die Abfrage für laufende Worker-Jobs neu, die niemand mehr abfragt (nach Backend-Neustart)."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=RESUME_AFTER_SECONDS)
    candidates = (
        AgentExecutionRun.objects.filter(status="PENDING", started_at__isnull=False)
        .exclude(worker_job_id="")
        .filter(Q(poll_heartbeat_at__isnull=True) | Q(poll_heartbeat_at__lt=cutoff))
        .values_list("id", "poll_heartbeat_at")
    )
    resumed = 0
    for run_id, heartbeat in list(candidates):
        # Nur ein Prozess übernimmt: Das Lebenszeichen wird nur gesetzt, wenn es noch das alte ist.
        claimed = AgentExecutionRun.objects.filter(id=run_id, status="PENDING", poll_heartbeat_at=heartbeat).update(
            poll_heartbeat_at=now
        )
        if claimed:
            run_in_background(_resume_run_async, run_id)
            resumed += 1
    return resumed


def _post_touch_surface(task, res) -> None:
    from apps.tasks.overlap import store_analysis_result

    store_analysis_result(task, res)


def _post_servicedesk_ticket(task, res) -> None:
    from apps.servicedesk.router import apply_ticket_analysis_result

    apply_ticket_analysis_result(task, res)


def _post_preview_feedback_suggestion(run, res) -> None:
    from apps.ai_assistant.preview_feedback_ai import apply_feedback_suggestion_result

    apply_feedback_suggestion_result(run, res)


def _post_dummy_approval_summary(run, res) -> None:
    from apps.ai_assistant.dummy_summary import apply_approval_summary_result

    apply_approval_summary_result(run, res)


def _post_design_mockup_generate(run, res) -> None:
    from apps.ai_assistant.design_mockups import apply_mockup_generation_result

    apply_mockup_generation_result(run, res)


# Nachbearbeitung abgeschlossener Läufe (Name -> Funktion(task, cli_result))
POST_PROCESSORS = {"touch_surface": _post_touch_surface, "servicedesk_ticket": _post_servicedesk_ticket}
# Nachbearbeitung für Läufe ohne Task (Name -> Funktion(run, cli_result))
RUN_POST_PROCESSORS = {
    "preview_feedback_suggestion": _post_preview_feedback_suggestion,
    "dummy_approval_summary": _post_dummy_approval_summary,
    "design_mockup_generate": _post_design_mockup_generate,
}


def run_in_background(fn, *args, **kwargs) -> None:
    """Startet fn als Daemon-Thread (in Tests gepatcht) – innerhalb einer Transaktion erst nach deren Commit.

    Sonst liest der Thread den gerade angelegten Lauf nicht (oder scheitert an der SQLite-Sperre),
    weil die Transaktion des Aufrufers noch offen ist. Wird sie zurückgerollt, startet nichts.
    """
    from django.db import transaction

    transaction.on_commit(lambda: threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True).start())


def start_background_cli_run(
    *,
    task,
    cli: str,
    prompt: str,
    timeout_sec: int,
    auto_wake: bool,
    use_repo_context: bool,
    use_isolated_worktree: bool,
    cwd,
    repo_override,
    actor: str,
    skill: str = "none",
    title: Optional[str] = None,
    post_process: Optional[str] = None,
    read_only_refinement: bool = False,
    require_existing_worktree: bool = False,
    project_id=None,
    include_comments: bool = False,
) -> AgentExecutionRun:
    """Legt einen PENDING-Lauf an und reiht ihn in die Warteschlange der KI-Umsetzungen ein."""
    from apps.ai_assistant.worker_service import CLI_WORKER_DISABLED_MESSAGE, is_cli_worker_enabled
    from apps.ai_assistant.prompt_data import protect_external_task_prompt

    prompt = protect_external_task_prompt(task, prompt)
    if not is_cli_worker_enabled():
        raise HttpError(403, CLI_WORKER_DISABLED_MESSAGE)
    waiting = AgentExecutionRun.objects.filter(status="PENDING").count()
    run_title = title or (f"Worker-CLI ({cli}): {task.title[:100]}" if task else f"Worker-CLI ({cli})")
    run = AgentExecutionRun.objects.create(
        task=task,
        ui_phase=(getattr(task, "ui_phase", "") or "") if task else "",
        title=run_title,
        model_name=cli_model_name(cli),
        skill_used=skill or "none",
        status="PENDING",
        phase="WARTET",
        triggered_by=actor,
        include_comments=include_comments,
        summary=(
            "Wartet in der Warteschlange, bis die laufende Umsetzung fertig ist…"
            if waiting
            else "Wird im Hintergrund auf dem Worker ausgeführt…"
        ),
        steps=[
            {
                "step_index": 1,
                "type": "QUEUED",
                "title": "In Warteschlange" if waiting else "Worker gestartet",
                "detail": f"CLI: {cli}, Worktree: {'ja' if use_isolated_worktree else 'nein'}, "
                f"Kommentare: {'ja' if include_comments else 'nein'}"
                + (f", vor diesem Lauf warten {waiting}" if waiting else ""),
                "timestamp": timezone.now().isoformat(),
            }
        ],
    )
    run_in_background(
        _run_worker_async,
        run.id,
        task.id if task else None,
        cli,
        prompt,
        timeout_sec,
        auto_wake,
        use_repo_context,
        use_isolated_worktree,
        cwd,
        repo_override,
        actor,
        post_process,
        read_only_refinement,
        require_existing_worktree=require_existing_worktree,
        **({"project_id": project_id} if project_id else {}),
    )
    return run


@router.get("/worker/status", response=WorkerStatusOut)
def get_worker_status(request):
    """Prüft den Wach-/Schlafstatus (ACPI S3), Temperatur und CLI-Login des Workers."""
    worker = WorkerService()
    return worker.get_status()


@router.get("/worker/models", response=WorkerModelsOut)
def get_worker_models(request, cli: str, refresh: bool = False):
    """Modelle, die eine CLI auf dem Worker anbietet (für die Modellwahl je Worker-Profil)."""
    return WorkerService().list_models(cli, refresh=refresh)


PROFILE_TEST_PROMPT = "Antworte nur mit dem Wort ok."


@router.post("/worker/profiles/{profile_id}/test", response=WorkerProfileTestOut)
def test_worker_profile(request, profile_id: str):
    """Startet einen Mini-Lauf mit dem gespeicherten Profil. Der Lauf zeigt das tatsächlich verwendete Modell."""
    from apps.ai_assistant.worker_service import CLI_WORKER_DISABLED_MESSAGE, is_cli_worker_enabled

    if not is_cli_worker_enabled():
        raise HttpError(403, CLI_WORKER_DISABLED_MESSAGE)
    worker = WorkerService()
    profile, adapter, error = worker.resolve_cli_profile(profile_id, "CUSTOM")
    if error or not profile or str(profile.get("id")) != profile_id:
        return {"success": False, "error": error or "Profil nicht gefunden. Bitte die Einstellungen zuerst speichern."}
    run = start_background_cli_run(
        task=None,
        cli=profile_id,
        prompt=PROFILE_TEST_PROMPT,
        timeout_sec=180,
        auto_wake=True,
        use_repo_context=False,
        use_isolated_worktree=False,
        cwd=None,
        repo_override=None,
        actor=(request_header(request, "User") or "").strip(),
        title=f"Profil testen: {profile.get('name') or profile_id}"[:255],
    )
    return {"success": True, "run_id": run.id}


@router.post("/worker/wake", response=WorkerActionOut)
def wake_worker(request, wait_for_online: bool = True):
    """Weckt den Worker per Wake-on-LAN (Magic Packet) auf – ideal vom Smartphone aus."""
    from apps.ai_assistant.worker_service import WOL_DISABLED_MESSAGE, is_wol_enabled

    if not is_wol_enabled():
        raise HttpError(403, WOL_DISABLED_MESSAGE)
    worker = WorkerService()
    return worker.wake(wait_for_online=wait_for_online)


@router.post("/worker/sleep", response=WorkerActionOut)
def sleep_worker(request):
    """Versetzt den Worker sofort in den ACPI S3 Deep Sleep."""
    from apps.ai_assistant.worker_service import CLI_WORKER_DISABLED_MESSAGE, is_cli_worker_enabled

    if not is_cli_worker_enabled():
        raise HttpError(403, CLI_WORKER_DISABLED_MESSAGE)
    worker = WorkerService()
    return worker.sleep()


def _ensure_task_ready_for_ai_implementation(task: Task, *, read_only_refinement: bool = False) -> None:
    """Prüft die Freigabe zur schreibenden KI-Umsetzung."""
    if read_only_refinement:
        return
    ensure_implementation_release(task.release_id)
    if task.status == "IN_PROGRESS":
        return
    label = dict(Task.STATUS_CHOICES).get(task.status, task.status)
    raise HttpError(
        409,
        f"KI-Umsetzung erst im Status „In Bearbeitung“ möglich (aktuell: {label}). "
        "Bitte den Task auf „In Bearbeitung“ setzen.",
    )


def enrich_task_prompt(
    task: Optional[Task], prompt: str, skill: str, *, in_worktree: bool, include_comments: bool = False,
) -> str:
    """Ergänzt einen Auftrag um alles, was jeder KI-Lauf zu einem Task braucht.

    Skill-Anweisung, Kommentare (nur mit `include_comments`, TW-513), Ergebnisse der Vorgänger und Ziel-Struktur; für Läufe im Worktree
    zusätzlich die Prüfung auf veraltete Beschreibungen und die Regel für Folgetasks.
    """
    from apps.ai_assistant.check_tasks import add_check_instruction, is_check_task

    from apps.ai_assistant.prompt_data import protect_external_task_prompt

    effective_prompt = protect_external_task_prompt(task, prompt)
    effective_skill = skill
    if (
        task is not None
        and getattr(task, "ui_phase", None) == Task.UiPhase.UMSETZUNG
        and effective_skill in ("dummy-web", "dummy-apex", "dummy-device-sim")
    ):
        from apps.ai_assistant.skills_registry import get_default_implementation_skill_id

        effective_skill = get_default_implementation_skill_id()
    if effective_skill and effective_skill in SUPERPOWERS_SKILLS:
        skill_meta = SUPERPOWERS_SKILLS[effective_skill]
        if skill_meta["instruction"] not in effective_prompt:
            effective_prompt = f"{skill_meta['instruction']}\n\n{effective_prompt}"
    if task is not None and include_comments:
        # TW-513: Kommentare nur, wenn der PO sie beim Start ausdrücklich mitgibt (als Fremddaten)
        from apps.ai_assistant.task_comments import add_task_comments

        effective_prompt = add_task_comments(effective_prompt, task)
    if task is not None:
        # Worauf der Task aufbaut: Ergebnisse der erledigten Tasks, auf die er gewartet hat
        from apps.ai_assistant.blocker_context import add_blocker_results

        effective_prompt = add_blocker_results(effective_prompt, task)
        # Wo der Code hingehört: Ziel-Struktur des Konzepts, aus dem der Task stammt
        from apps.ai_assistant.target_structure import add_target_structure

        effective_prompt = add_target_structure(effective_prompt, task)
        # Design Guide & freigegebene Umsetzungsvorlage am festen Commit (nur lesend)
        from apps.ai_assistant.design_template_context import add_design_template_context

        effective_prompt = add_design_template_context(effective_prompt, task)
        # Klick-Dummy-Phase (DUMMY-Regeln & -Skill oder UMSETZUNG mit Dummy-PR, AK und Bereinigung)
        from apps.ai_assistant.dummy_context import add_dummy_phase_context

        effective_prompt = add_dummy_phase_context(effective_prompt, task)
        if is_check_task(task):
            effective_prompt = add_check_instruction(effective_prompt)
            # Prüfaufgaben bekommen den Stand vom Pi als Tatsachen dazu (lesende Diagnose, falls eingerichtet)
            from apps.ai_assistant.pi_diagnose import add_pi_diagnostics

            effective_prompt = add_pi_diagnostics(effective_prompt)
    if task is not None and in_worktree:
        # Beschreibung kann älter sein als der Code auf main → Widersprüche melden statt raten
        effective_prompt = add_freshness_check(effective_prompt)
        # Erkenntnisse außerhalb des Auftrags → Folgetasks statt stiller Zusatzänderungen
        effective_prompt = add_followup_instruction(effective_prompt, task=task)
        # Entscheidungen, die der Mensch treffen muss → Rückfrage im Posteingang statt Raten
        from apps.ai_assistant.questions import add_question_instruction

        effective_prompt = add_question_instruction(effective_prompt)
    return effective_prompt


@router.post("/worker/execute", response=WorkerExecuteOut)
def execute_worker_cli(request, payload: WorkerExecuteIn):
    """Führt Google Antigravity CLI oder Claude Code CLI auf dem Worker aus (inkl. Auto-Wake & isoliertem Worktree)."""
    from apps.ai_assistant.worker_service import CLI_WORKER_DISABLED_MESSAGE, is_cli_worker_enabled
    from apps.projects.models import Project

    if not is_cli_worker_enabled():
        raise HttpError(403, CLI_WORKER_DISABLED_MESSAGE)

    task = None
    if payload.task_id:
        task = get_object_or_404(Task.objects.select_related("project"), id=payload.task_id)

    project = task.project if task is not None else (
        get_object_or_404(Project, id=payload.project_id) if payload.project_id else None
    )
    cwd = None
    allowed_repo = ""
    if payload.use_repo_context:
        if task is not None:
            from apps.ai_assistant.verify_runs import application_repo
            from apps.projects.models_applications import task_repo

            allowed_repo = task_repo(task)[1]
            if payload.use_isolated_worktree or application_repo(task) or not payload.cwd:
                cwd = allowed_repo or None
            else:
                cwd = payload.cwd.strip()
        else:
            allowed_repo = (project.repo_path or "").strip() if project else ""
            cwd = payload.cwd.strip() if payload.cwd else allowed_repo or None
    repo_override = cwd

    effective_skill = (payload.agent_skill or "").strip() if payload.agent_skill is not None else ""
    read_only_refinement = False
    from apps.ai_assistant.check_tasks import is_check_task

    check_run = is_check_task(task)
    if check_run:
        # Prüfaufgabe: immer lesend, nie im Worktree – egal, was der Aufrufer schickt
        payload.use_isolated_worktree = False
    if task is not None:
        if payload.agent_skill is None:
            effective_skill = task.required_skill or "none"
        read_only_refinement = (
            payload.allow_refinement_skill
            and is_refinement_skill(effective_skill)
            and not payload.use_isolated_worktree
            and not is_task_worktree(cwd or "")
        )
        _ensure_task_ready_for_ai_implementation(task, read_only_refinement=read_only_refinement)
        if payload.agent_skill is not None:
            valid_skills = set(SUPERPOWERS_SKILLS.keys()) | {"none"}
            if effective_skill in valid_skills and task.required_skill != effective_skill:
                task.required_skill = effective_skill
                task.save(update_fields=["required_skill", "updated_at"])
        if is_refinement_skill(effective_skill) and not payload.allow_refinement_skill and not check_run:
            skill_name = SUPERPOWERS_SKILLS.get(effective_skill, {}).get("name", effective_skill)
            default_skill = get_default_implementation_skill_id()
            default_name = SUPERPOWERS_SKILLS.get(default_skill, {}).get("name", default_skill)
            return {
                "success": False,
                "cli": payload.cli,
                "model": cli_model_name(payload.cli),
                "output": "",
                "duration_ms": 0,
                "effective_skill": effective_skill,
                "skill_guard_warning": (
                    f"Skill-Schutz: '{skill_name}' ist ein Schärfungs-/Planungs-Skill. "
                    f"Bitte für die Umsetzung auf '{default_name}' wechseln oder explizit bestätigen."
                ),
                "error": (
                    f"Skill-Schutz: '{skill_name}' ist ein Schärfungs-/Planungs-Skill "
                    f"und erfordert für die Umsetzung entweder einen Umsetzungs-Skill (z. B. '{default_name}') "
                    f"oder allow_refinement_skill=true."
                ),
            }

    if cwd and cwd != allowed_repo:
        raise HttpError(403, "Arbeitsverzeichnis gehört nicht zum erlaubten Repository.")

    effective_prompt = enrich_task_prompt(
        task,
        payload.prompt,
        effective_skill,
        in_worktree=bool(payload.use_repo_context and payload.use_isolated_worktree),
        include_comments=payload.include_comments,
    )

    actor = (request_header(request, "User") or "").strip()

    reconcile_stale_pending_runs()

    if task is not None and AgentExecutionRun.objects.filter(
        task=task,
        status="PENDING",
    ).exists():
        return {
            "success": False,
            "cli": payload.cli,
            "model": cli_model_name(payload.cli),
            "output": "",
            "duration_ms": 0,
            "error": "Für diesen Task läuft bereits eine KI-Umsetzung im Hintergrund.",
            "effective_skill": effective_skill or None,
        }

    if payload.async_mode:
        run = start_background_cli_run(
            task=task,
            cli=payload.cli,
            prompt=effective_prompt,
            timeout_sec=payload.timeout_sec,
            auto_wake=payload.auto_wake,
            use_repo_context=payload.use_repo_context,
            use_isolated_worktree=payload.use_isolated_worktree,
            cwd=cwd,
            repo_override=repo_override,
            actor=actor,
            skill=effective_skill or "none",
            read_only_refinement=read_only_refinement,
            include_comments=payload.include_comments,
            **({"project_id": project.pk} if project is not None and task is None else {}),
        )
        return {
            "success": True,
            "cli": payload.cli,
            "model": cli_model_name(payload.cli),
            "output": "",
            "duration_ms": 0,
            "run_id": run.id,
            "status": "PENDING",
            "effective_skill": effective_skill or None,
        }

    wt_service = TaskWorktreeService()
    worktree_info = None
    if payload.use_repo_context and payload.use_isolated_worktree and task and repo_override:
        prepared = wt_service.prepare_worktree(task, repo_path_override=repo_override)
        if prepared.get("supported") and prepared.get("worktree_path"):
            cwd = prepared["worktree_path"]
        worktree_info = prepared

    if task is not None and payload.use_repo_context and payload.use_isolated_worktree:
        from apps.ai_assistant.verify_runs import application_repo, add_verification_context, verification_context

        if application_repo(task) and not (worktree_info and worktree_info.get("supported") and worktree_info.get("worktree_path")):
            raise HttpError(409, "Der Worktree der Zielanwendung ist nicht verfügbar. Bitte den Repo-Pfad prüfen.")
        effective_prompt = add_verification_context(effective_prompt, verification_context(task, worktree_info))

    worker = WorkerService()
    result = worker.execute_cli(
        cli=payload.cli,
        prompt=effective_prompt,
        timeout_sec=payload.timeout_sec,
        auto_wake=payload.auto_wake,
        task=task,
        cwd=cwd,
        **({"project": project} if project is not None and task is None else {}),
    )
    actor = (request_header(request, "User") or "").strip()
    if actor and task is not None:
        latest_log = PromptLog.objects.filter(task=task, triggered_by="").order_by("-created_at").first()
        if latest_log:
            latest_log.triggered_by = actor
            latest_log.save(update_fields=["triggered_by"])
    if not result.get("success"):
        task_ref = (
            f"TW-{task.task_number}"
            if task and getattr(task, "task_number", None)
            else str(payload.task_id or "-")
        )
        logging.getLogger(__name__).error(
            "[CLI %s] Task=%s Fehler: %s",
            payload.cli,
            task_ref,
            result.get("error") or result.get("output") or "Unbekannter CLI-Fehler",
        )
    result["effective_skill"] = effective_skill or None

    if payload.use_repo_context and payload.use_isolated_worktree and task and repo_override:
        worktree_info = wt_service.get_worktree_status(task, repo_path_override=repo_override)
    if worktree_info is not None:
        result["worktree"] = worktree_info
    return result


@router.get("/worker/worktree/{task_id}", response=WorktreeStatusOut)
def get_task_worktree_status(request, task_id: UUID):
    """Liefert Status und Diff des geschützten Git-Worktrees für diesen Task."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    return TaskWorktreeService().get_worktree_status(task)


@router.post("/worker/worktree/{task_id}/approve", response=WorktreeActionOut)
def approve_task_worktree(request, task_id: UUID, payload: Optional[WorktreeApproveIn] = None):
    """Freigeben: Task-Zweig pushen und Pull-Request auf Forgejo anlegen (kein Direkt-Merge nach main).

    Erfolg nur, wenn Push UND Pull-Request geklappt haben (fail-closed).
    """
    task = get_object_or_404(Task.objects.select_related("project", "release"), id=task_id)
    if payload is None:
        payload = WorktreeApproveIn()
    return publish_task_worktree(task, payload.commit_message, payload.build_check)


@serialize_pr_operations
def publish_task_worktree(
    task: Task, commit_message: Optional[str] = None, build_check: str = "", merge_remote: bool = False,
) -> Dict[str, Any]:
    """Pusht den Task-Zweig und legt den Pull-Request an (auch für den Automatiklauf)."""
    from apps.tasks.services_forgejo import ForgejoSyncError, create_or_update_pr
    from apps.projects.services_release_merge import task_merge_release

    phase_and_round = task.ui_phase, task.dummy_round_started_at
    task.refresh_from_db()
    if phase_and_round != (task.ui_phase, task.dummy_round_started_at):
        raise HttpError(409, "Die Klick-Dummy-Phase oder Runde des Tasks hat sich inzwischen geändert.")
    if task.is_paused or (task.project and getattr(task.project, "is_paused", False)):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    if task.forgejo_pr_merged:
        raise HttpError(409, "Der Pull-Request des Tasks wurde bereits gemergt.")
    service = TaskWorktreeService(auto_wake=True)
    pub = service.publish_branch(task, commit_message=commit_message, build_check=build_check, merge_remote=merge_remote)
    if pub.get("build_check"):
        return {"success": False, "pushed": False, "build_check": pub["build_check"], "message": pub["message"]}
    if not pub.get("success"):
        failed = {"success": False, "pushed": False, "message": pub.get("message") or "Push des Task-Zweigs fehlgeschlagen."}
        if isinstance(pub.get("secret_scan"), dict):  # TW-514: Fund des Vorab-Secret-Scans (Werte maskiert)
            failed["secret_scan"] = pub["secret_scan"]
        if pub.get("branch_diverged"):  # TW-515: Forgejo-Branch hat Commits, die im Worktree fehlen
            failed["branch_diverged"] = True
            failed["remote_only_commits"] = list(pub.get("remote_only_commits") or [])[:20]
        return failed
    branch = pub.get("branch") or service._branch_name(task)
    base = pub.get("base_branch") or "main"
    try:
        release = task_merge_release(task)
        if release and base != (release.target_branch or "main"):
            raise ForgejoSyncError("Der Worker hat den Zielbranch des Releases nicht bestätigt.")
        pr = create_or_update_pr(task, branch, base, pub.get("head_sha") or "")
    except ForgejoSyncError as exc:
        return {
            "success": False,
            "pushed": True,
            "branch": branch,
            "base_branch": base,
            "message": f"Zweig {branch} ist gepusht, aber der Pull-Request ging nicht: {exc}",
        }
    behind = int(pub.get("behind") or 0)
    surface = dict(task.touch_surface or {})
    pub_files = [str(f).strip() for f in (pub.get("changed_files") or []) if str(f).strip()]
    surface_changed = False
    if pub_files:
        existing_files = [str(f).strip() for f in (surface.get("files") or []) if str(f).strip()]
        merged_files = sorted(set(existing_files) | set(pub_files))
        if merged_files != existing_files:
            surface["files"] = merged_files
            if not surface.get("status"):
                surface["status"] = "DONE"
            surface_changed = True
    if behind == 0:
        surface["synced_main_at"] = timezone.now().isoformat()
        surface_changed = True
    update_fields = ["updated_at"]
    if surface_changed:
        task.touch_surface = surface
        update_fields.append("touch_surface")
    if len(update_fields) > 1:
        task.save(update_fields=update_fields)
    Task.objects.filter(pk=task.pk, forgejo_pr_merged=False).exclude(
        status__in=("APPROVED", "DONE", "CLOSED", "WONT_DO"),
    ).update(status="REVIEW" if task.ui_phase == Task.UiPhase.DUMMY else "APPROVED", updated_at=timezone.now())
    verb = "angelegt" if pr.get("created") else "aktualisiert"
    hint = f" Achtung: der Zweig ist {behind} Commit(s) hinter {base}." if behind else ""
    return {
        "success": True,
        "pushed": True,
        "branch": branch,
        "base_branch": base,
        "pr_number": pr.get("number"),
        "pr_url": pr.get("url"),
        "message": f"Pull-Request #{pr.get('number')} {verb}. Noch nicht in {base} – zum Übernehmen „PR mergen“.{hint}",
    }


@router.get("/worker/worktree/{task_id}/pr", response=WorktreePrOut)
def get_task_pull_request(request, task_id: UUID):
    """Stand des Pull-Requests eines Tasks inkl. Mergebarkeit und CI-Status."""
    from apps.tasks.services_forgejo import ForgejoSyncError, get_ci_state, get_pr
    from apps.projects.services_release_merge import task_merge_release
    from apps.projects import services_apex_preview
    from . import automation, pr_previews
    from .models import AutomationRun

    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    if not task.forgejo_pr_number:
        return {"exists": False, "message": "Noch kein Pull-Request (erst „Freigeben“)."}
    try:
        pr = get_pr(task)
    except ForgejoSyncError as exc:
        return {"exists": True, "number": task.forgejo_pr_number, "url": task.forgejo_pr_url, "message": str(exc)}
    head_sha = pr.get("head_sha", "")
    ci = (
        get_ci_state(task, head_sha, include_run_fallback=True)
        if pr.get("state") == "open"
        else {"state": "none", "description": ""}
    )
    ci_details = None
    if pr.get("state") == "open" and head_sha:
        latest_run = automation.open_run_for(task) or AutomationRun.objects.filter(task=task).first()
        ci_details = automation.build_pr_ci_details(ci, pr, latest_run)
    release = task_merge_release(task)
    correct_target = (
        pr["base_ref"] == (release.target_branch or "main") if release
        else task.ui_phase != Task.UiPhase.DUMMY
    )
    if pr["merged"] and correct_target and not task.forgejo_pr_merged:
        _record_pr_merge(task, pr["url"], merge_release=release)
    verify = None
    if pr.get("state") == "open" and not pr.get("merged"):
        from apps.ai_assistant import verify_runs

        verify = verify_runs.evidence_state(task, head_sha, ci["state"])
    preview_available = pr["state"] == "open" and not pr["merged"] and services_apex_preview.preview_stage(task) is not None
    return {
        "verify": verify,
        "preview": pr_previews.status(task, pr),
        "apex_preview_available": preview_available,
        "apex_preview": services_apex_preview.preview_status(task, pr) if preview_available else None,
        "exists": True,
        "number": pr.get("number"),
        "url": pr.get("url", ""),
        "state": pr.get("state", ""),
        "merged": pr.get("merged", False),
        "mergeable": pr.get("mergeable"),
        "ci_state": ci["state"],
        "ci_description": ci["description"],
        "ci_details": ci_details,
        "message": "",
    }


@router.get("/worker/worktree/{task_id}/pr/preview")
def open_pr_preview(request, task_id: UUID):
    from apps.cicd.services import DeployConfigurationError
    from apps.tasks.services_forgejo import ForgejoSyncError, get_pr
    from . import pr_previews

    task = get_object_or_404(Task.objects.select_related("project", "application"), id=task_id)
    try:
        url = pr_previews.live_url(task, get_pr(task))
    except (ForgejoSyncError, DeployConfigurationError):
        url = ""
    if not url:
        raise HttpError(404, "Für diesen PR-Stand ist keine aktive Web-Vorschau verfügbar.")
    response = HttpResponseRedirect(url)
    response["Cache-Control"] = "no-store"
    return response


@router.post("/worker/worktree/{task_id}/pr/apex-preview", response={202: Dict[str, Any]})
def start_apex_pr_preview(request, task_id: UUID):
    from apps.projects import services_apex, services_apex_preview
    from apps.tasks.services_forgejo import ForgejoSyncError, get_pr

    task = get_object_or_404(Task, id=task_id)
    if not task.forgejo_pr_number:
        raise HttpError(409, "Für diesen Task gibt es keinen Pull-Request.")
    try:
        return 202, services_apex_preview.start(task, get_pr(task))
    except services_apex.ApexJobError as exc:
        raise HttpError(exc.status, str(exc)) from exc
    except ForgejoSyncError as exc:
        raise HttpError(502, str(exc)) from exc


def _record_pr_merge(task, pr_url: str, *, auto_wake: bool = False, merge_release=None) -> None:
    from apps.cicd.services_forgejo import mark_pr_merged

    if not mark_pr_merged(task, pr_url, merge_release=merge_release):
        return
    try:
        TaskWorktreeService(auto_wake=auto_wake).discard_worktree(task)
    except Exception as exc:  # Aufräumen ist unabhängig von der Merge-Erfassung.
        logging.getLogger(__name__).warning("Worktree für %s nicht aufgeräumt: %s", task.task_key, exc)


@router.get("/worker/worktree/{task_id}/pr/merge-check", response=Dict[str, Any])
def get_task_pull_request_merge_check(request, task_id: UUID):
    """Prüft die aktive Release-Freigabe und Stufe 3 vor „PR mergen“."""
    from apps.projects.services_release_merge import check_task_merge

    task = get_object_or_404(Task.objects.select_related("project", "release"), id=task_id)
    return check_task_merge(task, with_worktrees=True)


@router.post("/worker/worktree/{task_id}/pr/merge", response=WorktreeActionOut)
@serialize_pr_operations
def merge_task_pull_request(request, task_id: UUID, allow_pending_ci: bool = False):
    """Mergt den freigegebenen Pull-Request des Tasks auf Forgejo."""
    import json

    body_opts = WorktreeMergeIn(allow_pending_ci=allow_pending_ci)
    content_type = (getattr(request, "content_type", "") or "").lower()
    raw_body = (request.body or b"").strip()
    if "application/json" in content_type and raw_body and raw_body not in (b"{}",):
        try:
            parsed_json = json.loads(raw_body.decode("utf-8"))
            if isinstance(parsed_json, dict):
                body_opts = WorktreeMergeIn(**parsed_json)
                if allow_pending_ci:
                    body_opts.allow_pending_ci = True
        except (ValueError, TypeError) as exc:
            raise HttpError(400, f"Ungültige Merge-Optionen: {exc}")

    task = get_object_or_404(Task.objects.select_related("project", "release"), id=task_id)
    return merge_approved_pull_request(task, body_opts, actor=(request_header(request, "User") or "").strip())


def merge_approved_pull_request(task: Task, body_opts: WorktreeMergeIn, *, actor: str = "") -> dict:
    """Prüft und mergt den PR. Aufrufer halten die gemeinsame PR-Sperre."""
    from apps.projects.services_release_merge import check_current_merge_scope, ensure_task_merge_release
    from apps.tasks.overlap import merge_check_state, record_merge_override
    from apps.tasks.services_forgejo import ForgejoSyncError, get_ci_state, get_pr_settled, is_current_pr_approved, merge_pr

    if task.is_paused or (task.project and getattr(task.project, "is_paused", False)):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    release = ensure_task_merge_release(task)
    try:
        pr = get_pr_settled(task)
    except ForgejoSyncError as exc:
        raise HttpError(400, str(exc))
    if release and pr["base_ref"] != (release.target_branch or "main"):
        raise HttpError(409, "Der Pull-Request zielt nicht auf den Zielbranch des Releases.")
    if pr.get("merged"):
        _record_pr_merge(task, pr["url"], auto_wake=True, merge_release=release)
        return {"success": True, "message": f"PR #{pr['number']} war schon gemergt.", "pr_number": pr["number"], "pr_url": pr["url"]}
    if pr.get("state") != "open":
        raise HttpError(409, f"PR #{pr['number']} ist geschlossen, aber nicht gemergt. Bitte erneut „Freigeben“.")
    if pr.get("mergeable") is False:
        raise HttpError(
            409,
            f"PR #{pr['number']} hat einen Konflikt mit main. Bitte „Mit main abgleichen“ und danach erneut „Freigeben“.",
        )
    if pr["mergeable"] is not True:
        raise HttpError(409, "Forgejo hat die Mergebarkeit noch nicht bestätigt.")
    if not is_current_pr_approved(task, pr):
        raise HttpError(409, "Bitte den aktuellen Pull-Request-Stand in KIKokon freigeben.")

    stage3 = merge_check_state(task, with_worktrees=False)
    if not stage3["ok_to_merge"]:
        if not body_opts.override_stage3:
            raise HttpError(409, " ".join(stage3["reasons"]))
        if not stage3["allow_override"]:
            raise HttpError(409, "Vorzeitige Übernahme (PO-Freigabe) ist in den Einstellungen abgeschaltet.")
        if len(body_opts.override_reason.strip()) < 10:
            raise HttpError(
                400,
                "Bitte Begründung für die bewusste Übernahme nach main angeben (mind. 10 Zeichen).",
            )

    ci = get_ci_state(task, pr.get("head_sha", ""))
    if ci["state"] == "failure":
        raise HttpError(409, f"Die CI-Prüfung des PR ist fehlgeschlagen ({ci['description']}). Erst beheben, dann mergen.")
    if ci["state"] == "pending" and (release or not body_opts.allow_pending_ci):
        wait_hint = "Bitte warten." if release else "Bitte warten oder bewusst trotzdem mergen."
        raise HttpError(409, f"Die CI-Prüfung läuft noch. {wait_hint}")
    if ci["state"] not in ("success", "none", "pending"):
        raise HttpError(409, "Der CI-Status des Pull-Requests konnte nicht bestätigt werden.")
    # Repo ohne CI-Status: der Prüflauf im Worktree ist der Nachweis (7.3). Ohne Nachweis hält der Merge an.
    no_evidence_override = False
    if ci["state"] == "none":
        from apps.ai_assistant import verify_runs

        evidence = verify_runs.evidence_state(task, pr.get("head_sha", ""), "none")
        if evidence["state"] != "passed":
            if release:
                raise HttpError(
                    409,
                    "Für den aktuellen Stand des Release-Pull-Requests fehlt eine erfolgreiche CI-Prüfung "
                    f"oder ein bestandener Prüflauf. {evidence['message']}",
                )
            if evidence["required"]:
                if not body_opts.accept_no_evidence:
                    raise HttpError(409, f"Ohne Prüfnachweis wird nicht gemergt. {evidence['message']}")
                if len(body_opts.no_evidence_reason.strip()) < 10:
                    raise HttpError(400, "Bitte Begründung für den Merge ohne Prüfnachweis angeben (mind. 10 Zeichen).")
                no_evidence_override = True
    try:
        task = check_current_merge_scope(task, pr)
        merge_pr(task, pr["head_sha"])
    except ForgejoSyncError as exc:
        raise HttpError(409, str(exc))
    if not stage3["ok_to_merge"] and body_opts.override_stage3:
        record_merge_override(task, body_opts.override_reason, stage3, actor=actor)
    if no_evidence_override:
        verify_runs.record_override(task, body_opts.no_evidence_reason, pr.get("head_sha", ""), actor=actor)
    _record_pr_merge(task, pr["url"], auto_wake=True, merge_release=release)
    return {
        "success": True,
        "pr_number": pr["number"],
        "pr_url": pr["url"],
        "message": f"PR #{pr['number']} gemergt.",
    }


def _verify_context(task_id: UUID):
    """Task, Stand des Pull-Requests und CI-Status für den Prüflauf."""
    from apps.tasks.services_forgejo import ForgejoSyncError, get_ci_state, get_pr

    task = get_object_or_404(Task.objects.select_related("project", "release"), id=task_id)
    if not task.forgejo_pr_number:
        raise HttpError(409, "Noch kein Pull-Request (erst „Freigeben“).")
    try:
        pr = get_pr(task)
    except ForgejoSyncError as exc:
        raise HttpError(502, str(exc))
    if pr.get("merged") or pr.get("state") != "open":
        raise HttpError(409, "Der Pull-Request ist nicht mehr offen.")
    sha = pr.get("head_sha", "")
    return task, sha, get_ci_state(task, sha)


@router.get("/worker/worktree/{task_id}/verify", response=Dict[str, Any])
def get_task_verify_state(request, task_id: UUID):
    """Nachweis vor dem Merge bei Repos ohne CI: Stand des Prüflaufs für den aktuellen Pull-Request."""
    from apps.ai_assistant import verify_runs

    task, sha, ci = _verify_context(task_id)
    return verify_runs.evidence_state(task, sha, ci["state"])


@router.post("/worker/worktree/{task_id}/verify", response={202: Dict[str, Any]})
def start_task_verify_run(request, task_id: UUID):
    """Startet den Prüflauf (Prüfbefehle des Projekts im Worktree). Läuft auf dem Worker, das Ergebnis kommt per Abfrage."""
    from apps.ai_assistant import verify_runs

    task, sha, ci = _verify_context(task_id)
    actor = (request_header(request, "User") or "").strip()
    try:
        verify_runs.start(task, sha, actor=actor)
    except verify_runs.VerifyError as exc:
        raise HttpError(exc.status, str(exc))
    return 202, verify_runs.evidence_state(task, sha, ci["state"])


@router.get("/pi-diagnose", response=Dict[str, Any])
def get_pi_diagnose(request, check: Optional[str] = None, file: Optional[str] = None):
    """Lesende Diagnose vom Pi: Übersicht, ein einzelner Check oder eine freigegebene Datei. Führt keine freien Befehle aus."""
    import re

    from apps.ai_assistant import pi_diagnose

    if not pi_diagnose.is_configured():
        return {"configured": False, "ok": False, "error": "Die Pi-Diagnose ist nicht eingerichtet.", "data": None}
    path = "/snapshot"
    for prefix, value in (("/check/", check), ("/file/", file)):
        if value:
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,40}", value):
                raise HttpError(400, "Ungültiger Name.")
            path = f"{prefix}{value}"
            break
    result = pi_diagnose.fetch(path)
    return {"configured": True, "ok": result["ok"], "error": result.get("error", ""), "data": result.get("data")}


@router.get("/worker/repo-health", response=Dict[str, Any])
def get_repo_health(request, project_id: UUID):
    """Zustand des Worker-Klons (lokales main vs. Forgejo, Worktrees, Migrations-Kollisionen)."""
    from apps.projects.models import Project

    project = get_object_or_404(Project, id=project_id)
    repo = (project.repo_path or "").strip()
    if not repo:
        return {"supported": False, "message": "Am Projekt ist kein Repo-Pfad (Worker) eingetragen."}
    from apps.ai_assistant.verify_runs import project_build_profile_check

    return project_build_profile_check(project, TaskWorktreeService().repo_health(repo))


SYNC_MAIN_PROMPT = """Aufgabe: Diesen Task-Zweig mit dem aktuellen Stand von {base} abgleichen, damit er konfliktfrei übernommen werden kann.

1. `git status` prüfen; offene Änderungen zuerst committen.
2. `git fetch origin` und dann `git merge origin/{base}` in diesem Worktree ausführen (immer gegen den Forgejo-Stand, nie gegen ein lokales {base}).
3. Konflikte so lösen, dass BEIDE Änderungen erhalten bleiben (die schon übernommenen aus {base} und die dieses Tasks).
   Kollidieren fortlaufend nummerierte Dateien (z. B. Datenbank-Migrationen mit gleicher Nummer oder mehreren Enden), nummeriere die Datei dieses Tasks um und passe ihre Abhängigkeit an.
4. {verify_step}
5. Ergebnis committen (Merge-Commit). Nicht pushen und nichts in {base} übernehmen – der Mensch klickt danach „Freigeben“ (aktualisiert den Pull-Request) und „PR mergen“.

Fasse am Ende kurz zusammen, welche Konflikte es gab und wie du sie gelöst hast.
Task: {task_title}
"""


def build_sync_prompt(task, base: str) -> str:
    """Abgleich-Prompt ohne feste Annahmen über den Stack; Prüfbefehle kommen aus dem Projekt."""
    from apps.ai_assistant.verify_runs import application_repo, commands_for

    commands = [] if application_repo(task) else commands_for(task)
    if application_repo(task):
        return SYNC_MAIN_PROMPT.format(
            base=base, task_title=task.title,
            verify_step="Danach die Prüfungen des effektiven Build-Profils im Task-Worktree ausführen.",
        )
    if commands:
        verify_step = "Danach mit den Prüfbefehlen des Projekts prüfen:\n" + "\n".join(f"   `{c}`" for c in commands)
    else:
        verify_step = (
            "Für dieses Projekt sind keine automatischen Prüfbefehle hinterlegt. Führe die Prüfungen aus, "
            "die das Repository selbst vorsieht (README, CI-Konfiguration, Skripte), und nenne im Ergebnis, "
            "was du geprüft hast – oder dass es nichts zu prüfen gab."
        )
    return SYNC_MAIN_PROMPT.format(base=base, task_title=task.title, verify_step=verify_step)


def start_sync_run(task, repo: str, base: str, cli: Optional[str] = None, actor: str = "", reason: str = ""):
    """Reiht „Mit main abgleichen“ für den Worktree des Tasks ein (lokal, ohne Push). Liefert (Lauf, CLI)."""
    last = AgentExecutionRun.objects.filter(task=task).exclude(model_name="").order_by("-created_at").first()
    cli_val = (cli or "").strip() or ("claude" if last and "claude" in last.model_name else "agy")
    if cli_val not in ("agy", "claude"):
        # Ein Worker-Profil aus den Einstellungen (z. B. „Claude Opus“) geht ebenfalls
        profile, _adapter, error = WorkerService().resolve_cli_profile(cli_val, "IMPLEMENTATION")
        if error or not profile or str(profile.get("id")) != cli_val:
            raise HttpError(400, "cli muss agy, claude oder ein aktiviertes Worker-Profil sein.")
    run = start_background_cli_run(
        task=task,
        cli=cli_val,
        prompt=build_sync_prompt(task, base),
        timeout_sec=1200,
        auto_wake=True,
        use_repo_context=True,
        use_isolated_worktree=True,
        cwd=repo,
        repo_override=repo,
        actor=actor,
        skill="systematic-debugging",
        title=f"Mit {base} abgleichen ({cli_val}{', ' + reason if reason else ''}): {task.title[:80]}",
    )
    return run, cli_val


@router.post("/worker/worktree/{task_id}/sync", response=WorkerExecuteOut)
def sync_task_worktree_with_main(request, task_id: UUID, cli: Optional[str] = None):
    """Startet eine KI-Runde im Worktree des Tasks, die main hineinmergt und Konflikte löst (Warteschlange)."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    if task.is_paused or (task.project and getattr(task.project, "is_paused", False)):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    _ensure_task_ready_for_ai_implementation(task)
    from apps.projects.models_applications import task_repo

    repo = (task_repo(task)[1] or "").strip()
    if not repo:
        raise HttpError(400, "Weder an der Anwendung noch am Projekt ist ein „Lokaler Repo-Pfad (Worker)“ eingetragen.")
    reconcile_stale_pending_runs()
    if AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
        raise HttpError(409, "Für diesen Task läuft bereits eine KI-Umsetzung.")
    status = TaskWorktreeService(auto_wake=True).get_worktree_status(task, repo_path_override=repo)
    if status.get("supported") is False:
        raise HttpError(502, status.get("message") or "Der Worker ist nicht erreichbar.")
    if status.get("exists") is False:
        raise HttpError(400, "Für diesen Task gibt es keinen Worktree zum Abgleichen.")
    base = status.get("base_branch") or "main"
    actor = (request_header(request, "User") or "").strip()
    run, cli_val = start_sync_run(task, repo, base, cli=cli, actor=actor)
    return {
        "success": True,
        "cli": cli_val,
        "model": cli_model_name(cli_val),
        "output": "",
        "duration_ms": 0,
        "run_id": run.id,
        "status": "PENDING",
        "effective_skill": "systematic-debugging",
    }


@router.post("/worker/worktree/{task_id}/discard", response=WorktreeActionOut)
def discard_task_worktree(request, task_id: UUID):
    """Verwirft den geschützten Task-Worktree und Branch ohne Änderungen am Haupt-Branch."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    return TaskWorktreeService().discard_worktree(task)


@router.get("/worker/worktree/{task_id}/preview", response=WorktreePreviewOut)
def get_task_worktree_preview(request, task_id: UUID):
    """Prüft, ob für diesen Task (bzw. allgemein) eine isolierte Test-Preview auf dem Worker läuft."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    return TaskWorktreeService().get_preview_status(task)


@router.post("/worker/worktree/{task_id}/preview", response=WorktreePreviewOut)
def start_task_worktree_preview(request, task_id: UUID, mode: Optional[Literal["auto", "static", "backend", "device_sim"]] = None):
    """Startet/aktualisiert den geschützten Task-Worktree auf den Worker-Vorschau-Plätzen."""
    import json

    effective_mode = mode
    if effective_mode is None:
        raw_body = (getattr(request, "body", b"") or b"").strip()
        if raw_body and raw_body != b"{}":
            try:
                parsed = json.loads(raw_body.decode("utf-8"))
                if isinstance(parsed, dict) and parsed.get("mode") in ("auto", "static", "backend", "device_sim"):
                    effective_mode = parsed["mode"]
            except (ValueError, UnicodeDecodeError):
                pass
    task = get_object_or_404(Task.objects.select_related("project", "application"), id=task_id)
    return TaskWorktreeService().start_preview(task, mode=effective_mode)


@router.post("/worker/worktree/{task_id}/preview/stop", response=WorktreePreviewOut)
def stop_task_worktree_preview(request, task_id: UUID):
    """Stoppt die laufende Worktree-Preview auf dem Worker."""
    task = get_object_or_404(Task.objects.select_related("project"), id=task_id)
    return TaskWorktreeService().stop_preview(task)


@router.post("/help-chat", response=HelpChatOut)
def help_chat(request, payload: HelpChatIn):
    """
    Interaktiver KIKokon-Hilfe-Chat mit KIKokon-Projektkontext,
    speziellem Hilfe-Skill und optionalem aktuellem Seitenkontext.
    """
    import time
    from apps.projects.models import Project
    from apps.ai_assistant.litellm_service import LiteLLMService
    from apps.ai_assistant.skills_registry import build_augmented_system_prompt

    started = time.time()
    username = (payload.username or "").strip() or fallback_display_name()
    tw_project = (
        Project.objects.filter(is_self=True).first()
        or Project.objects.filter(name__icontains="KIKokon").first()
    )
    project_name = tw_project.name if tw_project else "KIKokon"

    system_prompt = build_augmented_system_prompt(
        base_prompt="Du bist der hilfsbereite KIKokon-Produktexperte.",
        project=tw_project,
        skill_id="kikokon-help",
    )

    page_ctx = ""
    if payload.current_route or payload.current_page_title or payload.current_dialog:
        dialog_part = f" | Geöffnetes Dialogfenster: {payload.current_dialog}" if payload.current_dialog else ""
        page_ctx = (
            f"\nAktuelle Benutzer-Ansicht: {payload.current_page_title or 'KIKokon'} "
            f"(Route: {payload.current_route or '/'})"
            f"{dialog_part}"
        )

    recent_history = (payload.history or [])[-8:]
    history_block = ""
    if recent_history:
        formatted = "\n".join(
            f"- {'Benutzer' if m.role == 'user' else 'Assistent'}: {m.text[:600]}"
            for m in recent_history
            if (m.text or "").strip()
        )
        if formatted:
            history_block = f"\n\nBisheriger Chatverlauf ({username}):\n{formatted}"

    validated_images = [
        (img.name, att)
        for i, img in enumerate(payload.images[:4], start=1)
        if (att := data_url_attachment(img.data_url, f"chat-bild-{i}"))
    ]
    images_note = ""
    if validated_images:
        names = ", ".join(name for name, _ in validated_images)
        images_note = f"\n[Benutzer hat {len(validated_images)} Screenshot(s)/Bild(er) angehängt: {names}]"

    full_prompt = (
        f"{system_prompt}"
        f"{page_ctx}"
        f"{images_note}"
        f"{history_block}\n\n"
        f"Aktuelle Frage von {username}:\n{payload.message.strip()}"
    )

    target = (payload.model_target or "agy").lower()
    reply_text = ""
    used_model = target

    if target == "litellm":
        litellm = LiteLLMService()
        user_content: list | str
        if validated_images:
            user_content = [
                {"type": "text", "text": f"{page_ctx}{history_block}\n\nFrage: {payload.message.strip()}"},
                *[
                    {"type": "image_url", "image_url": {"url": f"data:{att['content_type']};base64,{att['data_b64']}"}}
                    for _, att in validated_images
                ],
            ]
        else:
            user_content = f"{page_ctx}{history_block}\n\nFrage: {payload.message.strip()}"
        used_model = "LiteLLM Gateway"
        try:
            res = litellm.chat_completion_meta(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                user_id=username,
                metadata={"purpose": "HELP_CHAT"},
                timeout_sec=60,
            )
            reply_text = res.get("text") or "Keine Antwort von LiteLLM erhalten."
            used_model = res.get("model") or res.get("requested_model") or used_model
        except RuntimeError:
            if not litellm.destination_approved:
                reply_text = "LiteLLM-Zieladresse ist nicht freigegeben oder bestätigt."
            else:
                reply_text = "LiteLLM-Gateway ist nicht erreichbar oder konnte die Anfrage nicht verarbeiten."
    elif target in ("agy", "claude", "codex"):
        worker = WorkerService()
        res = worker.execute_cli(
            cli=target,
            prompt=full_prompt,
            timeout_sec=120,
            auto_wake=True,
            cwd=tw_project.repo_path.strip() if (tw_project and tw_project.repo_path) else None,
            purpose="HELP_CHAT",
            project=tw_project,
            extra_attachments=[att for _, att in validated_images],
        )
        if res.get("success") and res.get("output"):
            reply_text = res["output"]
            used_model = ("Codex CLI (Worker, ChatGPT-Abo)" if target == "codex" else "Claude Code (Worker, Pro-Abo)" if target == "claude" else "Google Antigravity CLI (Worker)")
        else:
            ollama = OllamaService()
            o_res = ollama.execute_prompt(user_prompt=full_prompt, purpose="HELP_CHAT")
            reply_text = o_res.get("response", "Worker nicht erreichbar und Ollama lieferte keine Antwort.")
            used_model = f"Ollama Fallback ({o_res.get('model', 'lokal')})"
    else:
        ollama = OllamaService()
        o_res = ollama.execute_prompt(user_prompt=full_prompt, purpose="HELP_CHAT")
        reply_text = o_res.get("response", "Keine Antwort von Ollama erhalten.")
        used_model = o_res.get("model", "Ollama (lokal)")

    duration_ms = max(1, int((time.time() - started) * 1000))
    return HelpChatOut(
        reply=reply_text,
        model=used_model,
        duration_ms=duration_ms,
        project_name=project_name,
    )


@router.post("/extract-document")
def extract_document_text(request, file: UploadedFile = File(...)):
    """Extrahiert Text aus hochgeladenen Dokumenten (PDF, DOCX, TXT, MD, YAML, JSON, CSV) für Brainstorming."""
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    from pathlib import Path

    max_bytes = 15 * 1024 * 1024
    raw = file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HttpError(400, "Dokument ist größer als 15 MB.")

    fname = Path(file.name or "dokument.txt").name
    ext = Path(fname).suffix.lower()
    extracted = ""
    max_chars = 60_000
    truncated = False

    if ext == ".pdf":
        try:
            from pypdf import PdfReader

            validate_upload(raw, {PDF_TYPE})
            reader = PdfReader(io.BytesIO(raw))
            for index, page in enumerate(reader.pages):
                text = (page.extract_text() or "").strip()
                if not text:
                    continue
                remaining = max_chars - len(extracted)
                separator = "\n\n" if extracted else ""
                extracted += separator[:remaining] + text[:max(0, remaining - len(separator))]
                if len(extracted) >= max_chars:
                    truncated = len(separator) + len(text) > remaining or index + 1 < len(reader.pages)
                    break
        except Exception as exc:
            raise HttpError(400, f"PDF konnte nicht gelesen werden: {exc}")
    elif ext == ".docx":
        try:
            validate_upload(raw, {DOCX_TYPE})
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                info = zf.getinfo("word/document.xml")
                with zf.open(info) as document:
                    xml_bytes = document.read(info.file_size + 1)
            root = ET.fromstring(xml_bytes)
            paragraphs = []
            for p_el in root.iter():
                if p_el.tag.endswith("}p"):
                    texts = [t_el.text for t_el in p_el.iter() if t_el.tag.endswith("}t") and t_el.text]
                    if texts:
                        paragraphs.append("".join(texts))
            extracted = "\n".join(paragraphs)
        except Exception as exc:
            raise HttpError(400, f"DOCX konnte nicht gelesen werden: {exc}")
    else:
        for encoding in ("utf-8", "utf-8-sig", "latin-1"):
            try:
                extracted = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue

    if not truncated:
        extracted = extracted.strip()
    if not extracted:
        raise HttpError(400, "Im Dokument konnte kein lesbarer Text gefunden werden.")

    if len(extracted) > max_chars:
        extracted = extracted[:max_chars]
        truncated = True
    if truncated:
        extracted += "\n\n[... Dokument nach 60.000 Zeichen gekürzt ...]"

    return {
        "filename": fname,
        "content": extracted,
        "chars": len(extracted),
        "truncated": truncated,
    }


@router.get("/skills")
def list_superpowers_skills(request):
    """Retrieve available token-optimized Superpowers skills."""
    return [
        {
            "id": s["id"],
            "name": s["name"],
            "phase": s.get("phase", "ANY"),
            "is_implementation_default": bool(s.get("is_implementation_default", False)),
            "token_weight": s["token_weight"],
            "instruction": s["instruction"],
            "builtin": bool(s.get("builtin", True)),
            "customized": bool(s.get("customized", False)),
            "source": s.get("source", ""),
        }
        for s in SUPERPOWERS_SKILLS.values()
    ]


@router.get("/status", response=OllamaStatusOut)
def get_ollama_status(request):
    """Check connectivity to the local Ollama LLM server."""
    service = OllamaService()
    return service.check_connection()


@router.post("/execute", response=PromptExecuteOut)
def execute_prompt(request, payload: PromptExecuteIn):
    """Execute raw prompt on Ollama and save history log."""
    task = None
    if payload.task_id:
        task = get_object_or_404(Task, id=payload.task_id)

    service = OllamaService()
    from apps.ai_assistant.prompt_data import protect_external_task_prompt

    return service.execute_prompt(
        user_prompt=protect_external_task_prompt(task, payload.user_prompt),
        system_prompt=protect_external_task_prompt(task, payload.system_prompt or ""),
        model=payload.model,
        task=task,
        purpose=payload.purpose,
    )


@router.post("/generate-yaml", response=GenerateYamlOut)
def generate_yaml(request, payload: GenerateYamlIn):
    """Generate specialized YAML for Home Assistant or ESPHome with local LLM."""
    task = None
    device_context = payload.device_context or ""
    project = None
    if payload.task_id:
        task = get_object_or_404(Task.objects.select_related('project'), id=payload.task_id)
        project = task.project
        if not device_context and task.device_target:
            device_context = f"{task.device_target} ({task.title})"

    service = OllamaService()
    result = service.generate_yaml_snippet(
        prompt_instruction=payload.instruction,
        snippet_type=payload.snippet_type,
        device_context=device_context,
        task=task,
        model=payload.model,
    )

    # Detailliertes Execution Run Protokoll erzeugen
    skill_used = getattr(task, 'required_skill', 'none') if task else 'none'
    steps = [
        {
            "index": 1,
            "step_type": "CONTEXT_LOAD",
            "title": "Projekt-Ziele & Skill-Kontext geladen",
            "detail": (
                f"Projekt: '{project.name if project else 'Global'}'. "
                f"Ziel-Vorgabe: '{project.target_objective if project and project.target_objective else 'Keine'}' | "
                f"Aktiver Skill: '{skill_used}'"
            ),
            "status": "SUCCESS",
        },
        {
            "index": 2,
            "step_type": "CODE_GEN",
            "title": f"Inferenz über Modell '{result['model']}'",
            "detail": f"Dauer: {result['duration_ms']}ms | Zielformat: {payload.snippet_type}",
            "code_snippet": result.get('extracted_yaml', ''),
            "status": "SUCCESS",
        },
        {
            "index": 3,
            "step_type": "VALIDATION",
            "title": "YAML-Syntax & Safe-Load Prüfung",
            "detail": (
                "Validierung bestanden. Geparste Keys: " + ", ".join(result.get('parsed_keys', []))
                if result.get('is_valid_yaml')
                else "Syntaxfehler gefunden: " + "; ".join(result.get('validation_errors', []))
            ),
            "status": "SUCCESS" if result.get('is_valid_yaml') else "WARNING",
        },
    ]

    AgentExecutionRun.objects.create(
        task=task,
        title=f"YAML-Generierung: {payload.snippet_type}",
        model_name=result["model"],
        skill_used=skill_used,
        status="SUCCESS" if result.get('is_valid_yaml') else "WARNING",
        summary=f"Code-Generierung für {task.title if task else 'Ad-hoc Anfrage'} abgeschlossen.",
        steps=steps,
        total_tokens=0,
        total_duration_ms=result["duration_ms"],
    )

    return result


def reconcile_stale_pending_runs(max_age_minutes: int = 25) -> int:
    """Bereinigt verwaiste PENDING-Runs (z. B. nach Container-Rollout oder Timeout).

    Laufende Umsetzungen zählen ab ihrem Start (started_at). Ein wartender Lauf
    (noch ohne started_at) gilt nur dann als verwaist, wenn gerade keine andere
    Umsetzung läuft – sonst steht er legitim in der Warteschlange – oder er länger
    als CLI_QUEUE_MAX_WAIT_MINUTES wartet.
    """
    try:
        resume_orphaned_job_runs()
    except Exception as exc:  # Die Wiederaufnahme darf die Bereinigung nie verhindern
        logging.getLogger(__name__).warning("Wiederaufnahme laufender Worker-Jobs fehlgeschlagen: %s", exc)
    try:
        from apps.ai_assistant.automation import resume_orphaned_automation_runs

        resume_orphaned_automation_runs()
    except Exception as exc:  # ebenso die Wiederaufnahme der Automatikläufe
        logging.getLogger(__name__).warning("Wiederaufnahme der Automatikläufe fehlgeschlagen: %s", exc)
    now = timezone.now()
    cutoff = now - timedelta(minutes=max_age_minutes)
    # Ein Lauf, dessen Worker-Job gerade abgefragt wird, ist nicht verwaist – egal wie lange er läuft.
    polled = Q(poll_heartbeat_at__gte=now - timedelta(seconds=2 * RESUME_AFTER_SECONDS))
    queue_cutoff = now - timedelta(minutes=CLI_QUEUE_MAX_WAIT_MINUTES)
    something_running = (
        AgentExecutionRun.objects.filter(status="PENDING", started_at__isnull=False)
        .filter(Q(started_at__gte=cutoff) | polled)
        .exists()
    )
    waiting_stale = Q(started_at__isnull=True, created_at__lt=queue_cutoff)
    if not something_running:
        waiting_stale |= Q(started_at__isnull=True, created_at__lt=cutoff)
    stale_runs = list(
        AgentExecutionRun.objects.filter(status="PENDING")
        .filter(Q(started_at__lt=cutoff) | waiting_stale)
        .exclude(polled)
    )
    for run in stale_runs:
        elapsed_ms = max(1, int((now - run.created_at).total_seconds() * 1000))
        steps = list(run.steps or [])
        steps.append({
            "step_index": len(steps) + 1,
            "type": "INTERRUPTED",
            "title": "Hintergrund-Lauf unterbrochen / abgelaufen",
            "detail": f"Kein Abschluss nach {max_age_minutes} Min. (z. B. Container-Neustart). Bitte Worktree-Diff prüfen.",
            "timestamp": now.isoformat(),
        })
        run.status = "WARNING"
        run.phase = ""
        run.cli_outcome = run.cli_outcome or "UNTERBROCHEN"
        run.total_duration_ms = run.total_duration_ms or elapsed_ms
        run.steps = steps
        run.summary = (
            "Hintergrund-Lauf wurde unterbrochen (z. B. Container-Rollout) – "
            "bitte Worktree-Diff prüfen."
        )
        run.save(update_fields=["status", "phase", "cli_outcome", "total_duration_ms", "steps", "summary"])
    return len(stale_runs)


@router.get("/runs", response=List[AgentExecutionRunOut])
def list_execution_runs(
    request, task_id: Optional[UUID] = None, project_id: Optional[UUID] = None, open_incidents: bool = False,
):
    """List detailed step-by-step agent execution runs and audit trails."""
    reconcile_stale_pending_runs()
    qs = AgentExecutionRun.objects.select_related("task", "incident_followup_task")
    if task_id:
        qs = qs.filter(task_id=task_id)
    if project_id:
        qs = qs.filter(task__project_id=project_id)
    if open_incidents:  # TW-507: nur Läufe mit unbestätigten Zwischenfällen
        qs = qs.filter(incidents_acknowledged_at__isnull=True).exclude(incidents=[])
    return list(qs[:50])


def _request_actor(request) -> str:
    return (getattr(request, "tw_username", "") or request_header(request, "User") or "").strip()


@router.post("/runs/{run_id}/incidents/acknowledge", response=AgentExecutionRunOut)
def acknowledge_run_incidents(request, run_id: UUID):
    """Bestätigt die Zwischenfälle eines Laufs als gesehen; ein daran haltender Automatiklauf geht weiter (TW-507)."""
    from apps.ai_assistant import automation
    from apps.ai_assistant.incidents import acknowledge
    from apps.ai_assistant.models import AutomationRun

    run = get_object_or_404(AgentExecutionRun, id=run_id)
    actor = _request_actor(request)
    if not run.incidents:
        raise HttpError(400, "Dieser Lauf hat keine Zwischenfälle.")
    acknowledge(run, actor)
    halted = AutomationRun.objects.filter(execution_run=run, state="HALTED", halt_code="INCIDENT").first()
    if halted is not None:
        try:
            automation.apply_action(halted, "acknowledge_incident", actor)
        except automation.AutomationError:
            pass  # der Halt wurde inzwischen anders beantwortet; die Bestätigung bleibt
    return AgentExecutionRun.objects.select_related("task", "incident_followup_task").get(id=run_id)


@router.post("/runs/{run_id}/incidents/followup")
def create_incident_followup(request, run_id: UUID, payload: IncidentFollowupIn):
    """Legt auf ausdrücklichen Klick einen Folgetask zum Zwischenfall an (To Do, nicht gestartet)."""
    from apps.ai_assistant.incidents import create_followup

    run = get_object_or_404(AgentExecutionRun.objects.select_related("task"), id=run_id)
    if not run.incidents:
        raise HttpError(400, "Dieser Lauf hat keine Zwischenfälle.")
    if run.incident_followup_task_id:
        raise HttpError(409, "Zu diesem Zwischenfall gibt es schon einen Folgetask.")
    task = create_followup(run, payload.title, payload.description)
    if task is None:
        raise HttpError(409, "Zu diesem Zwischenfall gibt es schon einen Folgetask.")
    return {"task_id": str(task.id), "task_key": task.task_key or "", "title": task.title}


@router.get("/runs/{run_id}", response=AgentExecutionRunOut)
def get_execution_run(request, run_id: UUID):
    """Get single execution run with all detailed steps."""
    reconcile_stale_pending_runs()
    return get_object_or_404(AgentExecutionRun, id=run_id)


@router.post("/runs/{run_id}/resolve", response=AgentExecutionRunOut)
def resolve_execution_run(request, run_id: UUID, payload: AgentRunResolveIn):
    """Setzt einen hängengebliebenen PENDING-Lauf manuell auf abgeschlossen."""
    run = get_object_or_404(AgentExecutionRun, id=run_id)
    new_status = (payload.status or "SUCCESS").strip().upper()
    if new_status not in ("SUCCESS", "WARNING", "FAILED"):
        raise HttpError(400, "Ungültiger Status (erlaubt: SUCCESS, WARNING, FAILED).")
    now = timezone.now()
    elapsed_ms = max(1, int((now - run.created_at).total_seconds() * 1000))
    steps = list(run.steps or [])
    summary_text = (payload.summary or "").strip() or "Lauf manuell abgeschlossen."
    steps.append({
        "step_index": len(steps) + 1,
        "type": "RESOLVED",
        "title": f"Lauf abgeschlossen ({new_status})",
        "detail": summary_text,
        "timestamp": now.isoformat(),
    })
    run.status = new_status
    if not run.total_duration_ms:
        run.total_duration_ms = elapsed_ms
    run.steps = steps
    run.summary = summary_text
    run.save(update_fields=["status", "total_duration_ms", "steps", "summary"])
    return run


@router.get("/prompts", response=List[PromptLogOut])
def list_prompt_logs(request, task_id: Optional[UUID] = None, project_id: Optional[UUID] = None):
    """List recorded prompt logs and LLM metrics."""
    qs = PromptLog.objects.select_related("thread")
    if task_id:
        qs = qs.filter(task_id=task_id)
    if project_id:
        qs = qs.filter(_prompt_project_q(project_id))
    return list(qs[:100])


def _prompt_project_q(project_id):
    """Prompt gehört zum Projekt über seinen Task oder (ohne Task) über seinen Thread, z. B. Konzept-Threads."""
    return Q(task__project_id=project_id) | Q(task__isnull=True, thread__project_id=project_id)


@router.get("/prompts/search", response=PromptLogPagedOut)
def search_prompt_logs(
    request,
    q: Optional[str] = None,
    purpose: Optional[str] = None,
    model_name: Optional[str] = None,
    project_id: Optional[UUID] = None,
    sort_by: Optional[str] = None,
    sort_order: Optional[str] = None,
    limit: int = 15,
    offset: int = 0,
):
    """Serverseitig paginierte & filterbare Prompt-Historie ohne Volltext-Payloads."""
    from django.db.models import Q

    safe_limit = max(1, min(limit, 100))
    safe_offset = max(0, offset)

    qs = PromptLog.objects.all()
    if project_id:
        qs = qs.filter(_prompt_project_q(project_id))
    allowed_sort = {"prompt_purpose", "model_name", "duration_ms", "created_at"}
    if sort_by in allowed_sort:
        prefix = "" if sort_order == "asc" else "-"
        qs = qs.order_by(f"{prefix}{sort_by}")
    if q and q.strip():
        term = q.strip()
        qs = qs.filter(
            Q(user_prompt__icontains=term)
            | Q(model_name__icontains=term)
            | Q(prompt_purpose__icontains=term)
        )
    if purpose and purpose.strip():
        qs = qs.filter(prompt_purpose=purpose.strip())
    if model_name and model_name.strip():
        qs = qs.filter(model_name=model_name.strip())

    total = qs.count()
    page_rows = list(
        qs.values("id", "task_id", "thread_id", "thread__title", "model_name", "prompt_purpose", "user_prompt", "tokens_used", "duration_ms", "created_at")[
            safe_offset : safe_offset + safe_limit
        ]
    )
    items = [
        PromptLogSummaryOut(
            id=r["id"],
            task_id=r["task_id"],
            thread_id=r["thread_id"],
            thread_title=r["thread__title"] or "",
            model_name=r["model_name"],
            prompt_purpose=r["prompt_purpose"],
            prompt_preview=(r["user_prompt"] or "")[:220],
            tokens_used=r["tokens_used"],
            duration_ms=r["duration_ms"],
            created_at=r["created_at"],
        )
        for r in page_rows
    ]
    models_list = list(PromptLog.objects.values_list("model_name", flat=True).distinct().order_by("model_name"))
    purposes_list = list(PromptLog.objects.values_list("prompt_purpose", flat=True).distinct().order_by("prompt_purpose"))

    return PromptLogPagedOut(
        total=total,
        limit=safe_limit,
        offset=safe_offset,
        items=items,
        available_models=[m for m in models_list if m],
        available_purposes=[p for p in purposes_list if p],
    )


def _estimate_tokens_cost_eur(model_name: str, tokens: int) -> float:
    """Schätzt Token-Kosten in EUR anhand des Modells (lokale Modelle = 0 EUR)."""
    if not tokens or tokens <= 0:
        return 0.0
    m = (model_name or "").lower()
    if any(local_kw in m for local_kw in ("ollama", "llama", "qwen", "mistral", "codellama")):
        return 0.0
    if "gemini" in m:
        rate_per_1k = 0.0015
    elif "claude" in m or "sonnet" in m or "opus" in m or "gpt" in m:
        rate_per_1k = 0.006
    else:
        rate_per_1k = 0.003
    return round((tokens / 1000.0) * rate_per_1k, 4)


@router.get("/projects/{project_id}/usage", response=ProjectAiUsageOut)
def get_project_ai_usage(request, project_id: UUID):
    """Aggregiert projektbezogene KI-Nutzung (Kosten, Zeit, Personen, Modelle, Zwecke)."""
    from apps.projects.models import Project

    project = get_object_or_404(Project, id=project_id)
    prompt_qs = PromptLog.objects.filter(Q(task__project_id=project_id) | Q(task__isnull=True, thread__project_id=project_id))
    run_qs = AgentExecutionRun.objects.filter(task__project_id=project_id)

    prompts = list(
        prompt_qs.values("task_id", "model_name", "prompt_purpose", "tokens_used", "duration_ms", "triggered_by", "created_at")
    )
    runs = list(
        run_qs.values("task_id", "model_name", "skill_used", "total_tokens", "total_duration_ms", "triggered_by", "created_at")
    )

    person_map: dict[str, dict] = {}
    model_map: dict[str, dict] = {}
    purpose_map: dict[str, dict] = {}
    task_ids = set()
    total_tokens = 0
    total_duration_ms = 0
    total_cost = 0.0
    last_activity = None

    def _touch_person(name: str):
        key = (name or "").strip() or "Unbekannt / System"
        if key not in person_map:
            person_map[key] = {
                "person": key,
                "prompts_count": 0,
                "runs_count": 0,
                "total_count": 0,
                "tokens": 0,
                "duration_ms": 0,
                "estimated_cost_eur": 0.0,
            }
        return person_map[key]

    def _touch_model(name: str):
        key = (name or "").strip() or "Unbekannt"
        if key not in model_map:
            model_map[key] = {
                "model_name": key,
                "count": 0,
                "tokens": 0,
                "duration_ms": 0,
                "estimated_cost_eur": 0.0,
            }
        return model_map[key]

    def _touch_purpose(name: str):
        key = (name or "").strip() or "CUSTOM"
        if key not in purpose_map:
            purpose_map[key] = {
                "purpose": key,
                "count": 0,
                "tokens": 0,
                "duration_ms": 0,
            }
        return purpose_map[key]

    for p in prompts:
        if p["task_id"]:
            task_ids.add(p["task_id"])
        tok = p["tokens_used"] or 0
        dur = p["duration_ms"] or 0
        cost = _estimate_tokens_cost_eur(p["model_name"], tok)
        total_tokens += tok
        total_duration_ms += dur
        total_cost += cost
        if p["created_at"] and (last_activity is None or p["created_at"] > last_activity):
            last_activity = p["created_at"]

        pe = _touch_person(p["triggered_by"])
        pe["prompts_count"] += 1
        pe["total_count"] += 1
        pe["tokens"] += tok
        pe["duration_ms"] += dur
        pe["estimated_cost_eur"] = round(pe["estimated_cost_eur"] + cost, 4)

        mo = _touch_model(p["model_name"])
        mo["count"] += 1
        mo["tokens"] += tok
        mo["duration_ms"] += dur
        mo["estimated_cost_eur"] = round(mo["estimated_cost_eur"] + cost, 4)

        pu = _touch_purpose(p["prompt_purpose"])
        pu["count"] += 1
        pu["tokens"] += tok
        pu["duration_ms"] += dur

    for r in runs:
        if r["task_id"]:
            task_ids.add(r["task_id"])
        tok = r["total_tokens"] or 0
        dur = r["total_duration_ms"] or 0
        cost = _estimate_tokens_cost_eur(r["model_name"], tok)
        total_tokens += tok
        total_duration_ms += dur
        total_cost += cost
        if r["created_at"] and (last_activity is None or r["created_at"] > last_activity):
            last_activity = r["created_at"]

        pe = _touch_person(r["triggered_by"])
        pe["runs_count"] += 1
        pe["total_count"] += 1
        pe["tokens"] += tok
        pe["duration_ms"] += dur
        pe["estimated_cost_eur"] = round(pe["estimated_cost_eur"] + cost, 4)

        mo = _touch_model(r["model_name"])
        mo["count"] += 1
        mo["tokens"] += tok
        mo["duration_ms"] += dur
        mo["estimated_cost_eur"] = round(mo["estimated_cost_eur"] + cost, 4)

        pu = _touch_purpose(f"RUN:{r['skill_used'] or 'none'}")
        pu["count"] += 1
        pu["tokens"] += tok
        pu["duration_ms"] += dur

    total_events = len(prompts) + len(runs)
    avg_duration_ms = int(total_duration_ms / total_events) if total_events > 0 else 0

    return ProjectAiUsageOut(
        project_id=project.id,
        project_name=project.name,
        total_prompts=len(prompts),
        total_runs=len(runs),
        total_tasks_with_ai=len(task_ids),
        total_tokens=total_tokens,
        total_duration_ms=total_duration_ms,
        avg_duration_ms=avg_duration_ms,
        estimated_cost_eur=round(total_cost, 4),
        last_activity_at=last_activity,
        by_person=[
            ProjectAiPersonUsageOut(**v)
            for v in sorted(person_map.values(), key=lambda x: (-x["total_count"], -x["tokens"]))
        ],
        by_model=[
            ProjectAiModelUsageOut(**v)
            for v in sorted(model_map.values(), key=lambda x: (-x["count"], -x["tokens"]))
        ],
        by_purpose=[
            ProjectAiPurposeUsageOut(**v)
            for v in sorted(purpose_map.values(), key=lambda x: (-x["count"], -x["tokens"]))
        ],
    )


# Statische Route muss vor /prompts/{prompt_id} stehen, sonst verschattet der untypisierte Pfadparameter POST /prompts/cleanup (HTTP 405).
@router.post("/prompts/cleanup", response=PromptCleanupOut)
def cleanup_old_prompt_logs(request):
    """Bereinigt PromptLogs älter als prompt_retention_days aus den Admin-Einstellungen."""
    from datetime import timedelta
    from django.utils import timezone
    from apps.system_settings.models import SystemSettings

    retention_days = SystemSettings.get_solo().prompt_retention_days
    if retention_days <= 0:
        return PromptCleanupOut(deleted_count=0, retention_days=0)

    cutoff = timezone.now() - timedelta(days=retention_days)
    deleted_count, _ = PromptLog.objects.filter(created_at__lt=cutoff).delete()
    return PromptCleanupOut(deleted_count=deleted_count, retention_days=retention_days)


@router.get("/prompts/{prompt_id}", response=PromptLogOut)
def get_prompt_log_detail(request, prompt_id: UUID):
    """Lädt einen einzelnen PromptLog inkl. Volltext (Lazy-Loading beim Öffnen)."""
    return get_object_or_404(PromptLog, id=prompt_id)


@router.post("/claude-audit", response=ClaudeAuditOut)
def run_claude_audit(request, payload: ClaudeAuditIn):
    """
    Triggers an independent verification check (Vier-Augen-Prinzip).
    Evaluates self-destruction risks, ARM64 safety, and schema integrity.
    Supports LiteLLM Corporate Gateway, Google Gemini API, and Claude Code API.
    """
    import os
    from apps.ai_assistant.gemini_service import GeminiAuditService
    from apps.ai_assistant.litellm_service import LiteLLMService
    from apps.system_settings.models import SystemSettings

    task = None
    if payload.task_id:
        task = get_object_or_404(Task, id=payload.task_id)

    ai_provider = os.getenv("AI_PROVIDER", "auto").lower()
    litellm = LiteLLMService()
    gemini = GeminiAuditService()
    claude = ClaudeAuditService()

    worker = WorkerService()
    configured_cli_ids = {
        canonical_profile_id(profile.get("id"))
        for profile in getattr(SystemSettings.get_solo(), "ai_worker_profiles", [])
        if profile.get("kind") == "CLI"
    }
    # TW-493: AI_PROVIDER und Profil-IDs gelten mit altem (imac-*) und neuem Namen (worker-*).
    ai_provider = canonical_profile_id(ai_provider)
    if payload.preferred_cli in ("agy", "antigravity", "claude", "gemini") or canonical_profile_id(payload.preferred_cli) in configured_cli_ids or ai_provider in ("worker-agy", "worker-claude", "worker-gemini", "worker-codex"):
        cli_choice = payload.preferred_cli or (
            "codex" if "codex" in ai_provider else "agy" if "agy" in ai_provider else "gemini" if "gemini" in ai_provider else "claude"
        )
        result = worker.audit_changes_via_cli(
            cli=cli_choice,
            target_name=payload.target_name,
            code_content=payload.code_content,
            context_description=payload.context_description or "",
            task=task,
        )
    elif (ai_provider == "litellm" or litellm.is_configured()) and ai_provider not in ("gemini", "claude", "ollama"):
        raw_res = litellm.audit_patch(
            diff_or_code=payload.code_content,
            task_title=payload.target_name,
            user_id=getattr(request, "tw_username", "system-auditor"),
        )
        verdict = raw_res.get("verdict", "WARNING")
        if verdict not in ("APPROVED", "WARNING", "BLOCKED"):
            verdict = "WARNING"
        result = {
            "configured": True,
            "auditor": f"LiteLLM Enterprise Gateway ({raw_res.get('provider', litellm.default_model)})",
            "model": raw_res.get("provider", litellm.default_model),
            "verdict": verdict,
            "risk_score": 1 if verdict == "APPROVED" else 3 if verdict == "WARNING" else 5,
            "summary": raw_res.get("reasoning", "")[:300],
            "findings": raw_res.get("security_concerns", []) + raw_res.get("recommendations", []),
            "raw_response": str(raw_res),
        }
    elif gemini.is_configured() and ai_provider != "claude":
        result = gemini.audit_changes(
            target_name=payload.target_name,
            code_content=payload.code_content,
            context_description=payload.context_description or "",
            task=task,
        )
    elif claude.is_configured():
        result = claude.audit_changes(
            target_name=payload.target_name,
            code_content=payload.code_content,
            context_description=payload.context_description or "",
            task=task,
        )
    else:
        # Kein Cloud-API-Key gesetzt -> Worker-CLI Worker bei Bedarf wecken und Vier-Augen-Audit ausführen
        worker = WorkerService()
        w_status = worker.get_status(timeout=0.8)
        if not w_status.get("is_awake"):
            wake_res = worker.wake(wait_for_online=True, max_wait_sec=18)
            if wake_res.get("is_awake"):
                w_status = wake_res.get("status", {})

        if w_status.get("claude_authenticated") or w_status.get("agy_installed") or w_status.get("gemini_authenticated"):
            cli_choice = (
                "claude"
                if w_status.get("claude_authenticated")
                else "agy"
                if w_status.get("agy_installed")
                else "gemini"
            )
            result = worker.audit_changes_via_cli(
                cli=cli_choice,
                target_name=payload.target_name,
                code_content=payload.code_content,
                context_description=payload.context_description or "",
                task=task,
            )
        else:
            result = claude.audit_changes(
                target_name=payload.target_name,
                code_content=payload.code_content,
                context_description=payload.context_description or "",
                task=task,
            )

    actual_auditor = result.get("auditor", "AI Auditor")
    actual_model = result.get("model", actual_auditor)

    # Protokolliere Audit als AgentExecutionRun mit tatsächlichem Prüfer
    audit_steps = [
        {
            "index": 1,
            "step_type": "AUDIT",
            "title": f"{actual_auditor} Audit für '{payload.target_name}'",
            "detail": f"Urteil: {result.get('verdict')} | Risiko-Score: {result.get('risk_score')}/5",
            "status": "SUCCESS" if result.get('verdict') == 'APPROVED' else "WARNING" if result.get('verdict') == 'WARNING' else "FAILED",
        },
        {
            "index": 2,
            "step_type": "FINDINGS",
            "title": "Ergebnisse & Befunde",
            "detail": "; ".join(result.get('findings', [])) if result.get('findings') else "Keine Sicherheitsmängel identifiziert.",
            "code_snippet": result.get('raw_response', ''),
            "status": "SUCCESS" if result.get('verdict') == 'APPROVED' else "WARNING",
        },
    ]

    AgentExecutionRun.objects.create(
        task=task,
        title=f"Sicherheits-Audit: {payload.target_name}",
        model_name=str(actual_model)[:100],
        skill_used="verification-audit",
        status="SUCCESS" if result.get('verdict') == 'APPROVED' else "WARNING" if result.get('verdict') == 'WARNING' else "FAILED",
        summary=result.get('summary', 'Audit abgeschlossen'),
        steps=audit_steps,
        total_tokens=0,
        total_duration_ms=int(result.get('duration_ms', 0) or 0),
    )

    return result
