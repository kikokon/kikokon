"""Abgleich nach dem ersten Merge vorbereiten (Phase 5.5).

Zwei Tasks, die „bewusst parallel“ an derselben Stelle arbeiten, treffen sich spätestens beim
Merge. Wird der erste nach main übernommen, startet beim anderen von selbst „Mit main abgleichen“:
ein KI-Lauf im Worktree des Tasks, der main hineinmergt und Konflikte löst. Das passiert nur lokal
im Worktree. Gepusht wird weiterhin erst mit „Freigeben“.

Geht der Abgleich gerade nicht (Lauf aktiv, Worker nicht erreichbar, Task pausiert), steht der
Grund als Kommentar am Task, damit der PO ihn von Hand starten kann.
"""
import logging
from typing import List

from django.db import close_old_connections

from .models import Task

logger = logging.getLogger(__name__)

GUARD_NAME = "KIKokon Guard"


def partner_sync_enabled() -> bool:
    from apps.system_settings.models import SystemSettings

    cfg = SystemSettings.get_solo()
    return bool(cfg.overlap_check_enabled and getattr(cfg, "overlap_partner_sync_enabled", True))


def partners_of(task: Task) -> List[Task]:
    """Laufende Tasks, die mit diesem „bewusst parallel“ entschieden wurden (egal, wer die Entscheidung trägt)."""
    from .overlap import ACTIVE_STATUSES, _overlap_candidates, _parallel_ids

    me = str(task.id)
    mine = _parallel_ids(task)
    others = (
        _overlap_candidates(task).filter(status__in=ACTIVE_STATUSES, forgejo_pr_merged=False)
        .select_related("project", "application")
    )
    return [o for o in others if str(o.id) in mine or me in _parallel_ids(o)]


def _spawn(fn, *args) -> None:
    from apps.ai_assistant.router import run_in_background

    run_in_background(fn, *args)


def sync_partners_after_merge(task: Task) -> int:
    """Stößt den Abgleich für die Partner des gerade gemergten Tasks an. Liefert die Zahl der Partner."""
    if not partner_sync_enabled():
        return 0
    partners = partners_of(task)
    if partners:
        # Worktree-Abfragen am Worker können dauern: nicht im Merge-Request oder Webhook warten
        _spawn(_sync_partners, task.id)
    return len(partners)


def _comment(task: Task, text: str) -> None:
    from apps.collaboration.models import Comment

    Comment.objects.create(
        task=task, author=None, author_name=GUARD_NAME, is_ai_agent=True, agent_name=GUARD_NAME, content=text
    )


def _sync_partners(merged_task_id) -> None:
    close_old_connections()
    try:
        merged = Task.objects.filter(id=merged_task_id).first()
        if merged is None:
            return
        for partner in partners_of(merged):
            try:
                sync_partner(partner, merged)
            except Exception:
                logger.exception("[%s] Abgleich nach Merge von %s fehlgeschlagen", partner.task_key, merged.task_key)
    finally:
        close_old_connections()


def sync_partner(partner: Task, merged: Task) -> bool:
    """Startet „Mit main abgleichen“ für einen Partner. True = Lauf eingereiht."""
    from apps.ai_assistant.models import AgentExecutionRun
    from apps.ai_assistant.router import reconcile_stale_pending_runs, start_sync_run
    from apps.ai_assistant.sandbox_service import TaskWorktreeService
    from apps.git_server.config import git_server_config
    from .overlap import repo_path_of

    label = merged.task_key or merged.title
    intro = f"🔄 **{label} ist in main** (bewusst parallel zu diesem Task)."
    manual = "Bitte „Mit main abgleichen“ von Hand starten, bevor der Task freigegeben wird."

    repo = (repo_path_of(partner) or "").strip()
    if not repo:
        return False
    if partner.is_paused or (partner.project is not None and getattr(partner.project, "is_paused", False)):
        _comment(partner, f"{intro} Der Abgleich wurde nicht gestartet: Task oder Projekt ist pausiert. {manual}")
        return False
    if error := git_server_config().blocking_error:
        _comment(partner, f"{intro} Der Abgleich wurde nicht gestartet: {error} {manual}")
        return False
    try:
        status = TaskWorktreeService(auto_wake=True).get_worktree_status(partner, repo_path_override=repo)
    except Exception as exc:
        _comment(partner, f"{intro} Der Abgleich wurde nicht gestartet: Worker nicht erreichbar ({exc}). {manual}")
        return False
    if status.get("supported") is False:
        reason = status.get("message") or "Der Worker kennt keine Worktrees."
        _comment(partner, f"{intro} Der Abgleich wurde nicht gestartet: {reason} {manual}")
        return False
    if not status.get("exists"):
        return False  # noch nichts umgesetzt: Der Worktree entsteht später ohnehin vom aktuellen Stand
    reconcile_stale_pending_runs()
    if AgentExecutionRun.objects.filter(task=partner, status="PENDING").exists():
        _comment(partner, f"{intro} Der Abgleich wurde nicht gestartet: Für diesen Task läuft gerade ein KI-Lauf. {manual}")
        return False

    base = status.get("base_branch") or "main"
    run, _ = start_sync_run(partner, repo, base, actor=GUARD_NAME, reason=f"nach Merge von {label}")
    _comment(
        partner,
        f"{intro} „Mit {base} abgleichen“ wurde von selbst gestartet – lokal im Worktree. "
        f"Gepusht wird erst mit „Freigeben“.",
    )
    logger.info("[%s] Abgleich nach Merge von %s gestartet (Lauf %s)", partner.task_key, label, run.id)
    return True
