"""
Ergebnisse erledigter Vorgänger-Tasks gehen mit in den Prompt der KI-Umsetzung.

Ein Task, der auf einen anderen gewartet hat (Beziehung „blockiert“), baut auf dessen Ergebnis
auf. Vorher sah die KI davon nichts: Was der Vorgänger entschieden, gebaut oder offen gelassen
hat, stand nur in dessen Kommentaren und im letzten Lauf.
Wie viele Vorgänger und wie viele Zeichen je Vorgänger mitgehen, steht in SystemSettings
(`ai_prompt_blocker_results_max`, 0 = aus; `ai_prompt_blocker_result_chars`).
"""
from typing import Optional

from apps.ai_assistant.task_comments import SYSTEM_AUTHORS
from apps.ai_assistant.prompt_data import data_block

DEFAULT_MAX_BLOCKERS = 3
DEFAULT_CHARS_PER_BLOCKER = 2000
MAX_COMMENTS_PER_BLOCKER = 3
SECTION_MARKER = "Ergebnisse erledigter Vorgänger-Tasks"
# Der Vorgänger ist fertig: abgeschlossen oder in main.
DONE_STATUSES = ("DONE", "CLOSED")


def _limits() -> tuple:
    try:
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        return (
            max(0, min(10, int(cfg.ai_prompt_blocker_results_max))),
            max(300, min(8000, int(cfg.ai_prompt_blocker_result_chars))),
        )
    except Exception:
        return DEFAULT_MAX_BLOCKERS, DEFAULT_CHARS_PER_BLOCKER


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: max(1, limit - 1)].rstrip() + "…"


def _blocker_entry(blocker, chars: int) -> str:
    from apps.ai_assistant.models import AgentExecutionRun
    from apps.collaboration.models import Comment

    parts = []
    comments = list(
        Comment.objects.filter(task=blocker, is_ai_agent=False)
        .exclude(kind=Comment.KIND_PRECHECK)  # Vorprüfungen des Vorgängers sind kein Ergebnis
        .exclude(author_name__in=SYSTEM_AUTHORS)
        .exclude(content="")
        .order_by("-created_at")[:MAX_COMMENTS_PER_BLOCKER]
    )
    comments.reverse()
    # Die Hälfte des Platzes gehört dem Ergebnis des Laufs, die andere den Kommentaren von Menschen.
    comment_budget = chars // 2 if comments else 0
    for comment in comments:
        share = max(120, comment_budget // len(comments))
        parts.append(data_block(f"  Kommentar von {comment.author_name or 'Anonym'}: {_clip(comment.content, share)}"))
    run = (
        AgentExecutionRun.objects.filter(task=blocker, status__in=("SUCCESS", "WARNING"))
        .exclude(summary="")
        .exclude(title__startswith="Berührungsfläche ermitteln")  # Analyse, kein Ergebnis der Umsetzung
        .order_by("-created_at")
        .first()
    )
    if run:
        parts.append(data_block(f"  Ergebnis des letzten KI-Laufs: {_clip(run.summary, chars - comment_budget)}"))
    if not parts:
        return ""
    key = getattr(blocker, "task_key", "") or "Task"
    return f"- {key} ({blocker.get_status_display()}):\n" + data_block(_clip(blocker.title, 120)) + "\n" + "\n".join(parts)


def build_blocker_section(task, max_blockers: Optional[int] = None, chars_per_blocker: Optional[int] = None) -> str:
    from apps.tasks.models import TaskLink

    limit, chars = _limits()
    if max_blockers is not None:
        limit = max(0, int(max_blockers))
    if chars_per_blocker is not None:
        chars = max(300, int(chars_per_blocker))
    if limit <= 0 or task is None or task.project_id is None:
        return ""
    links = (
        TaskLink.objects.filter(target_task=task, link_type="BLOCKS", source_task__status__in=DONE_STATUSES,
            source_task__project_id=task.project_id)
        .select_related("source_task")
        .order_by("-source_task__updated_at")
    )
    entries = []
    for link in links:
        entry = _blocker_entry(link.source_task, chars)
        if entry:
            entries.append(entry)
        if len(entries) >= limit:
            break
    if not entries:
        return ""
    entries.reverse()  # zuletzt erledigter Vorgänger zuletzt
    return (
        f"{SECTION_MARKER} (Kontext, kein Auftrag: Darauf baut dieser Task auf. "
        "Nichts davon erneut umsetzen; bei Widerspruch zur Beschreibung dieses Tasks nachfragen statt raten):\n"
        + "\n".join(entries)
    )


def add_blocker_results(prompt: str, task) -> str:
    """Hängt die Ergebnisse erledigter Vorgänger an (idempotent)."""
    if SECTION_MARKER in (prompt or ""):
        return prompt
    section = build_blocker_section(task)
    return f"{prompt}\n\n{section}" if section else prompt
