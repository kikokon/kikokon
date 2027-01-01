"""Asynchroner KI-Zuordnungsvorschlag für mehrdeutiges Vorschau-Feedback (nutzt touch_surface)."""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from django.db import models

from apps.projects.models_applications import ProjectApplication
from apps.tasks.models import Task
from apps.tasks.overlap import AnalysisProfileError, resolve_analysis_profile

from .models import AgentExecutionRun
from .models_preview import PreviewFeedback

MAX_SUGGESTION_CANDIDATES = 30
JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
JSON_INLINE_RE = re.compile(r"(\{[^{}]*\"task_key\"[^{}]*\})", re.DOTALL)


def _share_stories(share):
    from .preview_feedback_assignment import share_stories

    return share_stories(share)


def _is_scope_paused(share) -> bool:
    if share.pr_task_id and share.pr_task and share.pr_task.is_paused:
        return True
    if share.pr_task_id and share.pr_task and share.pr_task.project_id and share.pr_task.project.is_paused:
        return True
    if share.stage_id and share.stage and share.stage.project_id and share.stage.project.is_paused:
        return True
    if share.application_id:
        return ProjectApplication.objects.filter(
            application_id=share.application_id, is_primary=True, project__is_paused=True,
        ).exists()
    return False


def suggestion_candidates(feedback: PreviewFeedback, limit: int = MAX_SUGGESTION_CANDIDATES) -> list[Task]:
    """Liefert offene Dummy-PRs und aktive Storys der Vorschau-Anwendung, priorisiert für die KI-Auswahl."""
    open_dummy_pr = models.Case(
        models.When(
            ui_phase=Task.UiPhase.DUMMY,
            forgejo_pr_number__isnull=False,
            forgejo_pr_merged=False,
            then=0,
        ),
        models.When(ui_phase=Task.UiPhase.DUMMY, then=1),
        models.When(ui_phase=Task.UiPhase.UMSETZUNG, then=2),
        default=3,
        output_field=models.IntegerField(),
    )
    return list(
        _share_stories(feedback.share)
        .exclude(status__in=("WONT_DO", "CLOSED", "DONE"))
        .annotate(_rank=open_dummy_pr)
        .order_by("_rank", "-task_number", "-created_at")
        .only(
            "id", "project_id", "task_number", "title", "description", "ui_phase", "status",
            "forgejo_pr_number", "forgejo_pr_merged", "touch_surface",
        )[:limit]
    )


def _format_candidate_line(task: Task) -> str:
    surface = task.touch_surface if isinstance(task.touch_surface, dict) else {}
    files = [str(f) for f in (surface.get("files") or [])[:15] if isinstance(f, str) and f.strip()]
    symbols = [str(s) for s in (surface.get("symbols") or [])[:10] if isinstance(s, str) and s.strip()]
    note = str(surface.get("note") or "").strip()[:160]
    pr_info = f"PR #{task.forgejo_pr_number} ({'gemergt' if task.forgejo_pr_merged else 'offen'})" if task.forgejo_pr_number else "kein PR"
    parts = [
        f"- {task.task_key} | Phase: {task.ui_phase or 'STANDARD'} | {pr_info} | Status: {task.status}",
        f"  Titel: {task.title}",
        f"  touch_surface files: {', '.join(files) if files else '-'}",
    ]
    if symbols:
        parts.append(f"  touch_surface symbols: {', '.join(symbols)}")
    if note:
        parts.append(f"  touch_surface note: {note}")
    desc = re.sub(r"\s+", " ", task.description or "").strip()
    if desc:
        parts.append(f"  Beschreibung: {desc[:220]}")
    return "\n".join(parts)


def build_suggestion_prompt(feedback: PreviewFeedback, candidates: list[Task]) -> str:
    from .prompt_data import data_block

    ctx = feedback.context if isinstance(feedback.context, dict) else {}
    markers = [m for m in (ctx.get("markers") or []) if isinstance(m, str) and m.strip()]
    candidate_block = "\n".join(_format_candidate_line(t) for t in candidates)
    return "\n".join([
        "Du analysierst nur – ändere KEINE Dateien, führe keine Befehle aus, committe nichts.",
        "",
        "Aufgabe: Ordne die folgende Kunden-Rückmeldung aus einer Klick-Dummy-Vorschau anhand von Seite, Text, "
        "Klickziel und der Berührungsfläche (`touch_surface`) der offenen Dummy-PRs der passendsten Story zu.",
        "Wenn die Rückmeldung erkennbar übergreifend ist (z. B. globales Design/Navigation/Begriffe) oder zu "
        "keiner Story passt, gib `null` für `task_key` an.",
        "",
        "Kunden-Rückmeldung:",
        data_block("\n".join([
            f"- Text: {(feedback.message or '').strip()[:1500]}",
            f"- Seite: {ctx.get('page') or '-'}",
            f"- Klickziel: {ctx.get('target') or '-'}",
            f"- Erkannte Markierungen: {', '.join(markers) if markers else '-'}",
        ])),
        "",
        "Kandidaten-Storys (offene Dummy-PRs zuerst):",
        data_block(candidate_block),
        "",
        "Antworte am Ende mit genau einem JSON-Block auf Deutsch in diesem Format:",
        "```json",
        '{"task_key": "TW-12", "reason": "Kurze Begründung mit Bezug auf Seite, Text und touch_surface."}',
        "```",
    ])


def parse_feedback_suggestion(
    output: str, allowed_by_key: dict[str, Task],
) -> tuple[bool, Optional[Task], str]:
    """Parst (gültig, vorgeschlagene Story oder None, Begründung) aus einer KI-Antwort."""
    candidates = JSON_FENCE_RE.findall(output or "") or JSON_INLINE_RE.findall(output or "")
    for raw in reversed(candidates):
        try:
            data: Any = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict) or "task_key" not in data:
            continue
        raw_key = data.get("task_key")
        reason = str(data.get("reason") or "").strip()[:600]
        if raw_key is None or (isinstance(raw_key, str) and not raw_key.strip()):
            return True, None, reason or "Keine vorhandene Story passt eindeutig (ggf. neuen Task anlegen)."
        if isinstance(raw_key, str):
            norm_key = raw_key.strip().upper()
            task = allowed_by_key.get(norm_key)
            if task is not None:
                return True, task, reason or f"Vorgeschlagen anhand von Seite, Text und touch_surface ({norm_key})."
            return False, None, f"Der KI-Vorschlag ({norm_key}) gehört zu keiner gültigen Story dieser Vorschau."
    return False, None, "Die KI-Antwort enthielt keinen auswertbaren Zuordnungsvorschlag."


def start_feedback_ai_suggestion(feedback: PreviewFeedback, *, force: bool = False) -> Optional[AgentExecutionRun]:
    """Reiht für mehrdeutiges Vorschau-Feedback einen asynchronen Worker-Job für den KI-Vorschlag ein."""
    from .router import start_background_cli_run

    if feedback.status != PreviewFeedback.Status.AMBIGUOUS:
        return None
    if not force and feedback.ai_suggestion_status != PreviewFeedback.AiSuggestionStatus.NONE:
        return None
    if _is_scope_paused(feedback.share):
        return None

    candidates = suggestion_candidates(feedback)
    if not candidates:
        return None

    try:
        profile = resolve_analysis_profile()
    except AnalysisProfileError as exc:
        PreviewFeedback.objects.filter(pk=feedback.pk).update(
            ai_suggestion_status=PreviewFeedback.AiSuggestionStatus.FAILED,
            ai_suggestion_reason=str(exc)[:400],
            ai_suggested_task=None,
        )
        feedback.refresh_from_db(fields=["ai_suggestion_status", "ai_suggestion_reason", "ai_suggested_task"])
        return None

    profile_id = str(profile.get("id") or profile.get("adapter"))
    run = start_background_cli_run(
        task=None,
        cli=profile_id,
        prompt=build_suggestion_prompt(feedback, candidates),
        timeout_sec=180,
        auto_wake=True,
        use_repo_context=False,
        use_isolated_worktree=False,
        cwd=None,
        repo_override=None,
        actor="Vorschau-Feedback",
        skill="none",
        title=f"KI-Vorschlag Vorschau-Feedback #{feedback.pk}",
        project_id=candidates[0].project_id,
        post_process="preview_feedback_suggestion",
        read_only_refinement=True,
    )
    PreviewFeedback.objects.filter(pk=feedback.pk).update(
        ai_run=run,
        ai_suggestion_status=PreviewFeedback.AiSuggestionStatus.RUNNING,
        ai_suggested_task=None,
        ai_suggestion_reason="",
    )
    feedback.ai_run = run
    feedback.ai_suggestion_status = PreviewFeedback.AiSuggestionStatus.RUNNING
    feedback.ai_suggested_task = None
    feedback.ai_suggestion_reason = ""
    return run


def apply_feedback_suggestion_result(run: AgentExecutionRun, res: dict[str, Any]) -> None:
    """Speichert das Ergebnis eines abgeschlossenen KI-Vorschlags am zugehörigen PreviewFeedback."""
    fb = (
        PreviewFeedback.objects.select_related("share__application", "share__pr_task")
        .filter(ai_run=run)
        .first()
    )
    if fb is None:
        return
    if fb.status in (
        PreviewFeedback.Status.ASSIGNED,
        PreviewFeedback.Status.TASK_CREATED,
        PreviewFeedback.Status.DISMISSED,
    ):
        return

    output = (res.get("output") or "").strip()
    if res.get("success") and output:
        allowed = {
            t.task_key.upper(): t
            for t in _share_stories(fb.share).exclude(status="WONT_DO")
            if t.task_key
        }
        valid, task, reason = parse_feedback_suggestion(output, allowed)
        fb.ai_suggested_task = task if valid else None
        fb.ai_suggestion_reason = reason
        fb.ai_suggestion_status = (
            PreviewFeedback.AiSuggestionStatus.DONE if valid else PreviewFeedback.AiSuggestionStatus.FAILED
        )
    else:
        err = (res.get("error") or output or "KI-Vorschlag fehlgeschlagen.").strip()
        fb.ai_suggested_task = None
        fb.ai_suggestion_reason = err[:400]
        fb.ai_suggestion_status = PreviewFeedback.AiSuggestionStatus.FAILED
    fb.save(update_fields=["ai_suggested_task", "ai_suggestion_reason", "ai_suggestion_status"])


def refresh_running_feedback_suggestions() -> None:
    """Gleicht laufende KI-Vorschläge mit bereits beendeten Worker-Läufen ab."""
    running = (
        PreviewFeedback.objects.select_related("ai_run", "share__application", "share__pr_task")
        .filter(
            status=PreviewFeedback.Status.AMBIGUOUS,
            ai_suggestion_status=PreviewFeedback.AiSuggestionStatus.RUNNING,
        )
    )
    for fb in running:
        run = fb.ai_run
        if run is None:
            PreviewFeedback.objects.filter(pk=fb.pk).update(
                ai_suggestion_status=PreviewFeedback.AiSuggestionStatus.FAILED,
                ai_suggestion_reason="KI-Vorschlags-Lauf nicht mehr vorhanden.",
            )
            continue
        if run.status in ("SUCCESS", "WARNING"):
            apply_feedback_suggestion_result(run, {"success": True, "output": run.summary})
        elif run.status == "FAILED":
            apply_feedback_suggestion_result(run, {"success": False, "error": run.summary})
