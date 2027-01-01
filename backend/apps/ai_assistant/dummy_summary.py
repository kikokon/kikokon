"""TW-311: Asynchrone KI-Zusammenfassung der Kundenkommentare bei „Dummy freigeben“."""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Any, Optional

from django.db import models, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.ai_assistant import maintenance
from apps.ai_assistant.models import AgentExecutionRun
from apps.ai_assistant.models_preview import PreviewFeedback
from apps.ai_assistant.task_comments import SYSTEM_AUTHORS
from apps.collaboration.models import Comment
from apps.tasks.models import Task
from apps.tasks.overlap import AnalysisProfileError, resolve_analysis_profile

SUMMARY_TIMEOUT_SEC = 180
QUEUE_GRACE = timedelta(minutes=60)
MAX_COMMENTS = 50
MAX_COMMENT_CHARS = 1500
MAX_PROMPT_COMMENT_CHARS = 12000
MAX_PROPOSAL_CHARS = 15000

_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?[ \t]*\r?\n(.*?)\r?\n```\s*$", re.DOTALL | re.IGNORECASE)
_HEADING_RE = re.compile(
    r"^\s*(?:#{1,4}\s*)?Am\s+Dummy\s+abgestimmt(?:\s*\(\s*Runde\s*\d+\s*\))?\s*:?\s*$",
    re.IGNORECASE,
)
_ATTACHMENT_MD_RE = re.compile(r"!\[[^\]]*\]\(/api/v1/tasks/attachments/[^)]+\)")


class DummySummaryError(ValueError):
    """Wird geworfen, wenn eine Dummy-Zusammenfassung nicht gestartet, geparst oder übernommen werden kann."""

    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def _clean_comment_text(content: str) -> str:
    cleaned = _ATTACHMENT_MD_RE.sub("[Screenshot angehängt]", content or "")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) <= MAX_COMMENT_CHARS:
        return cleaned
    return cleaned[: MAX_COMMENT_CHARS - 1].rstrip() + "…"


def collect_story_comments(task: Task, limit: int = MAX_COMMENTS) -> list[dict[str, str]]:
    """Sammelt alle menschlichen Kunden-/Abstimmungskommentare der Story chronologisch."""
    comments = list(
        Comment.objects.filter(task=task, is_ai_agent=False)
        .exclude(kind=Comment.KIND_PRECHECK)
        .exclude(author_name__in=SYSTEM_AUTHORS)
        .exclude(content="")
        .order_by("created_at", "id")[:limit]
    )
    entries: list[dict[str, str]] = []
    for comment in comments:
        cleaned = _clean_comment_text(comment.content)
        if not cleaned:
            continue
        stamp = comment.created_at.strftime("%d.%m.%Y %H:%M") if comment.created_at else ""
        entries.append({
            "author": (comment.author_name or "Kunde").strip(),
            "stamp": stamp,
            "kind": comment.kind or Comment.KIND_HINT,
            "content": cleaned,
        })

    # Defensiver Fallback: zugeordnete Vorschau-Rückmeldungen ohne Kommentar-Verknüpfung
    orphan_feedback = (
        PreviewFeedback.objects.select_related("share")
        .filter(models.Q(assigned_task=task) | models.Q(assigned_tasks=task))
        .filter(assigned_comment__isnull=True)
        .exclude(status=PreviewFeedback.Status.DISMISSED)
        .order_by("created_at", "id")
        .distinct()
    )
    for fb in orphan_feedback:
        if len(entries) >= limit:
            break
        msg = _clean_comment_text(fb.message)
        if not msg:
            continue
        label = (fb.share.customer_label if fb.share_id and fb.share else "Vorschau").strip()
        stamp = fb.created_at.strftime("%d.%m.%Y %H:%M") if fb.created_at else ""
        entries.append({
            "author": f"{label} (Vorschau)",
            "stamp": stamp,
            "kind": Comment.KIND_HINT,
            "content": msg,
        })
    return entries


def build_summary_prompt(task: Task, round_number: int, comments: list[dict[str, str]]) -> str:
    """Erstellt den lesenden Prompt für den asynchronen Zusammenfassungs-Lauf."""
    from .prompt_data import data_block

    story_key = task.task_key or f"TASK-{str(task.pk)[:8]}"
    formatted_comments: list[str] = []
    total_chars = 0
    for idx, entry in enumerate(comments, start=1):
        stamp = f" ({entry['stamp']})" if entry["stamp"] else ""
        block = data_block(f"### Kommentar {idx}: {entry['author']}{stamp}\n{entry['content']}")
        if formatted_comments and total_chars + len(block) > MAX_PROMPT_COMMENT_CHARS:
            break
        formatted_comments.append(block)
        total_chars += len(block)

    existing_desc = (task.description or "").strip()
    if len(existing_desc) > 3000:
        existing_desc = existing_desc[:2999].rstrip() + "…"

    return "\n".join([
        "Du analysierst nur – ändere KEINE Dateien, führe keine Befehle aus, committe nichts.",
        "",
        f"Aufgabe: Fasse alle Kundenkommentare zur Klick-Dummy-Abstimmung (Runde {round_number}) der folgenden Story "
        "als ergänzenden Akzeptanzkriterien-Abschnitt für die anschließende Umsetzungsphase zusammen.",
        "",
        f"Story: {story_key} · {data_block(task.title)}",
        *(["", "Bisherige Story-Beschreibung:", data_block(existing_desc)] if existing_desc else []),
        "",
        "Kundenkommentare zur Story (chronologisch):",
        "\n\n".join(formatted_comments),
        "",
        "Regeln für deine Antwort:",
        f"- Beginne exakt mit der Markdown-Überschrift: `## Am Dummy abgestimmt (Runde {round_number})`",
        "- Fasse die konkreten Kundenwünsche, Entscheidungen, Bestätigungen („Passt so“) und genannten Seiten/Elemente "
        "prägnant als Stichpunkte (`- ...`) auf Deutsch zusammen.",
        "- Wiederhole keine Screenshot-Links oder technischen Metadaten ohne fachlichen Wert.",
        "- Gib ausschließlich diesen Markdown-Abschnitt aus (keine Einleitung, keine Abschlussfloskel).",
    ])


def extract_summary_markdown(output: str, round_number: int) -> str:
    """Normalisiert die KI-Antwort auf den Abschnitt `## Am Dummy abgestimmt (Runde n)`."""
    raw = (output or "").replace("\r\n", "\n").strip()
    if not raw:
        raise DummySummaryError("Die KI-Antwort enthielt keine Zusammenfassung.", status_code=502)

    fenced = _FENCE_RE.match(raw)
    if fenced:
        raw = fenced.group(1).strip()
    else:
        fence_match = re.search(r"```(?:markdown|md)?[ \t]*\n(.*?)\n```", raw, re.DOTALL | re.IGNORECASE)
        if fence_match and "Am Dummy abgestimmt" in fence_match.group(1):
            raw = fence_match.group(1).strip()

    lines = raw.split("\n")
    heading = f"## Am Dummy abgestimmt (Runde {round_number})"
    heading_idx = next((i for i, line in enumerate(lines) if _HEADING_RE.match(line)), None)
    if heading_idx is not None:
        body_lines = lines[heading_idx + 1 :]
    else:
        body_lines = lines

    body = "\n".join(body_lines).strip()
    if not body:
        raise DummySummaryError("Die KI-Antwort enthielt keine inhaltlichen Stichpunkte.", status_code=502)

    normalized = f"{heading}\n\n{body}"
    if len(normalized) > MAX_PROPOSAL_CHARS:
        normalized = normalized[: MAX_PROPOSAL_CHARS - 1].rstrip() + "…"
    return normalized


def _round_number(task: Task) -> int:
    state = task.dummy_state if isinstance(task.dummy_state, dict) else {}
    raw = state.get("round")
    return raw if type(raw) is int and raw >= 1 else 1


def _update_summary_state(task: Task, summary_state: Optional[dict[str, Any]]) -> None:
    state = dict(task.dummy_state or {})
    if summary_state is None:
        state.pop("approval_summary", None)
    else:
        state["approval_summary"] = summary_state
    task.dummy_state = state
    task.save(update_fields=["dummy_state", "updated_at"])


def start_approval_summary(
    task: Task,
    *,
    actor: str = "",
    require_comments: bool = False,
    raise_on_profile_error: bool = False,
) -> bool:
    """Reiht einen asynchronen Worker-Lauf zur Zusammenfassung aller Kundenkommentare ein."""
    from apps.ai_assistant.router import start_background_cli_run

    comments = collect_story_comments(task)
    if not comments:
        if require_comments:
            raise DummySummaryError("Keine Kundenkommentare der Story zum Zusammenfassen vorhanden.", status_code=400)
        return False

    round_number = _round_number(task)
    now = timezone.now()
    try:
        profile = resolve_analysis_profile()
    except AnalysisProfileError as exc:
        if raise_on_profile_error:
            raise DummySummaryError(str(exc), status_code=409) from exc
        _update_summary_state(
            task,
            {
                "status": "FAILED",
                "round": round_number,
                "error": str(exc)[:400],
                "comment_count": len(comments),
                "actor": actor,
                "finished_at": now.isoformat(),
            },
        )
        return False

    profile_id = str(profile.get("id") or profile.get("adapter"))
    story_key = task.task_key or f"TASK-{str(task.pk)[:8]}"
    run = start_background_cli_run(
        task=None,
        cli=profile_id,
        prompt=build_summary_prompt(task, round_number, comments),
        timeout_sec=SUMMARY_TIMEOUT_SEC,
        auto_wake=True,
        use_repo_context=False,
        use_isolated_worktree=False,
        cwd=None,
        repo_override=None,
        actor=actor or "Dummy-Freigabe",
        skill="none",
        title=f"Abstimmung am Dummy zusammenfassen: {story_key} · {task.title[:80]} (Runde {round_number})"[:255],
        project_id=task.project_id,
        post_process="dummy_approval_summary",
        read_only_refinement=True,
    )
    _update_summary_state(
        task,
        {
            "status": "RUNNING",
            "round": round_number,
            "run_id": str(run.id),
            "comment_count": len(comments),
            "actor": actor,
            "started_at": now.isoformat(),
        },
    )
    return True


def _write_terminal_summary(task_id, run_id: str, **updates: Any) -> None:
    with transaction.atomic():
        locked = Task.objects.select_for_update().filter(pk=task_id).first()
        if locked is None:
            return
        state = dict(locked.dummy_state or {})
        summary = dict(state.get("approval_summary") or {})
        if summary.get("run_id") != run_id or summary.get("status") != "RUNNING":
            return
        summary.update(updates)
        summary["finished_at"] = timezone.now().isoformat()
        state["approval_summary"] = summary
        Task.objects.filter(pk=locked.pk).update(dummy_state=state, updated_at=timezone.now())


def apply_approval_summary_result(run: AgentExecutionRun, res: dict[str, Any]) -> None:
    """Speichert das Ergebnis eines abgeschlossenen Zusammenfassungs-Laufs in `task.dummy_state`."""
    run_id = str(run.id)
    task = Task.objects.filter(dummy_state__approval_summary__run_id=run_id).first()
    if task is None:
        return

    summary_state = (task.dummy_state or {}).get("approval_summary") or {}
    round_number = summary_state.get("round")
    if type(round_number) is not int or round_number < 1:
        round_number = _round_number(task)

    output = (res.get("output") or "").strip()
    model_name = str(res.get("model") or run.model_name or "")
    if res.get("success") and output:
        try:
            proposal = extract_summary_markdown(output, round_number)
        except DummySummaryError as exc:
            _write_terminal_summary(task.pk, run_id, status="FAILED", error=str(exc)[:400], model=model_name)
            return
        _write_terminal_summary(task.pk, run_id, status="DONE", proposal=proposal, model=model_name, error="")
    else:
        err = (res.get("error") or output or "Zusammenfassung fehlgeschlagen.").strip()
        _write_terminal_summary(task.pk, run_id, status="FAILED", error=err[:400], model=model_name)


def reconcile_approval_summary(task: Task) -> None:
    """Gleicht eine noch als RUNNING markierte Zusammenfassung mit dem Worker-Lauf ab."""
    state = task.dummy_state if isinstance(getattr(task, "dummy_state", None), dict) else {}
    summary = state.get("approval_summary")
    if not isinstance(summary, dict) or summary.get("status") != "RUNNING":
        return

    run_id = str(summary.get("run_id") or "").strip()
    if not run_id:
        _write_terminal_summary(task.pk, run_id, status="FAILED", error="KI-Lauf zur Zusammenfassung fehlt.")
        task.refresh_from_db(fields=["dummy_state"])
        return

    run = AgentExecutionRun.objects.filter(id=run_id).first()
    if run is None:
        _write_terminal_summary(task.pk, run_id, status="FAILED", error="Der KI-Lauf zur Zusammenfassung existiert nicht mehr.")
        task.refresh_from_db(fields=["dummy_state"])
        return

    if run.status in ("SUCCESS", "WARNING"):
        apply_approval_summary_result(run, {"success": True, "output": run.summary, "model": run.model_name})
        task.refresh_from_db(fields=["dummy_state"])
        return
    if run.status == "FAILED":
        apply_approval_summary_result(run, {"success": False, "error": run.summary, "model": run.model_name})
        task.refresh_from_db(fields=["dummy_state"])
        return

    started = parse_datetime(summary.get("started_at") or "")
    limit = timedelta(seconds=SUMMARY_TIMEOUT_SEC) + QUEUE_GRACE
    if not started or timezone.now() - maintenance.effective_since(started) > limit:
        _write_terminal_summary(
            task.pk,
            run_id,
            status="FAILED",
            error="Der KI-Lauf wurde unterbrochen (Zeitüberschreitung). Bitte erneut zusammenfassen.",
        )
        task.refresh_from_db(fields=["dummy_state"])


def merge_summary_into_description(description: str, summary_text: str) -> str:
    """Hängt die geprüfte Abstimmungs-Zusammenfassung sauber an die Task-Beschreibung an."""
    clean_summary = (summary_text or "").strip()
    if not clean_summary:
        raise DummySummaryError("Die Zusammenfassung darf nicht leer sein.", status_code=422)
    clean_desc = (description or "").rstrip()
    if not clean_desc:
        return clean_summary
    return f"{clean_desc}\n\n{clean_summary}"


@transaction.atomic
def apply_summary_to_task(task: Task, text: str, *, base_description: Optional[str] = None) -> Task:
    """Übernimmt die (ggf. angepasste) Zusammenfassung in `Task.description` und räumt den Vorschlag auf."""
    locked = Task.objects.select_for_update().get(pk=task.pk)
    source_desc = locked.description if base_description is None else base_description
    locked.description = merge_summary_into_description(source_desc, text)
    state = dict(locked.dummy_state or {})
    state.pop("approval_summary", None)
    locked.dummy_state = state
    locked.save(update_fields=["description", "dummy_state", "updated_at"])
    return locked


@transaction.atomic
def discard_summary_for_task(task: Task) -> Task:
    """Verwirft einen offenen oder fehlgeschlagenen Zusammenfassungs-Vorschlag ohne Änderung an der Beschreibung."""
    locked = Task.objects.select_for_update().get(pk=task.pk)
    state = dict(locked.dummy_state or {})
    state.pop("approval_summary", None)
    locked.dummy_state = state
    locked.save(update_fields=["dummy_state", "updated_at"])
    return locked
