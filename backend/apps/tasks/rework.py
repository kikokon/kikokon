"""Nachbesserung ohne neue Startkette (Phase 5.4).

Ein Task, der schon in Arbeit war (Review oder freigegeben) und für eine Nachbesserung zurück nach
„In Bearbeitung“ geht, arbeitet auf seinem bestehenden Worktree weiter. Seine Berührungsfläche ist
bekannt und war beim ersten Start geprüft. Deshalb verlangt der Wechsel keine neue
Überschneidungsprüfung und keine neue Entscheidung. Blocker (nacheinander umsetzen) gelten weiter.

Beim Start merkt sich der Task den Stand seiner Berührungsfläche (`touch_surface["rework"]`). Nach
jedem schreibenden KI-Lauf wird verglichen: Hat der Lauf Dateien angefasst, die vorher nicht dazu
gehörten, kommen sie zur Berührungsfläche, und nur für diese neuen Dateien wird nachgeprüft. Eine
Überschneidung steht dann als Kommentar am Task und im Prüfdialog; entschieden wird wie sonst auch.
"""
import logging
from typing import Any, Dict, List, Optional

from django.utils import timezone

from .models import Task

logger = logging.getLogger(__name__)

KEY = "rework"
REWORK_FROM_STATUSES = ("REVIEW", "APPROVED")
GUARD_NAME = "KIKokon Guard"
MAX_LISTED = 20


def rework_enabled() -> bool:
    from apps.system_settings.models import SystemSettings

    return bool(getattr(SystemSettings.get_solo(), "overlap_rework_skip_enabled", True))


def _norm(paths: Any) -> List[str]:
    out: List[str] = []
    for p in paths or []:
        if not isinstance(p, str):
            continue
        p = p.strip().lstrip("./").replace("\\", "/")
        if p and p not in out:
            out.append(p[:300])
    return out


def _actual_files(task: Task) -> Optional[List[str]]:
    """Geänderte Dateien im Worktree; None, wenn der Worker nicht antwortet oder es keinen Worktree gibt."""
    from apps.ai_assistant.sandbox_service import TaskWorktreeService
    from apps.tasks.overlap import repo_path_of

    try:
        status = TaskWorktreeService().get_worktree_status(task, repo_path_override=repo_path_of(task))
    except Exception as exc:  # Worker schläft o. Ä.
        logger.info("Worktree-Status für %s nicht abrufbar: %s", task.task_key, exc)
        return None
    if not status.get("exists"):
        return None
    return _norm(status.get("changed_files"))


def _has_work(task: Task) -> bool:
    """Gibt es einen Stand, an dem nachgebessert wird? (PR, Lauf mit Änderungen oder geänderter Worktree)"""
    from apps.ai_assistant.models import AgentExecutionRun

    if task.forgejo_pr_number:
        return True
    if AgentExecutionRun.objects.filter(task=task, worktree_has_changes=True).exists():
        return True
    return bool(_actual_files(task))


def is_rework(task: Task) -> bool:
    """Wäre ein Wechsel nach „In Bearbeitung“ jetzt eine Nachbesserung auf dem bestehenden Stand?"""
    if task.status not in REWORK_FROM_STATUSES or getattr(task, "task_kind", "UMSETZUNG") == "PRUEFUNG":
        return False
    if not rework_enabled():
        return False
    surface = task.touch_surface or {}
    skipped = (task.overlap_decision or {}).get("action") == "SKIP"
    if surface.get("status") != "DONE" and not skipped:
        return False  # nie geprüft: Dann gilt die normale Startkette
    return _has_work(task)


def begin_rework(task: Task, actor: str = "") -> None:
    """Merkt den Stand der Berührungsfläche beim Start der Nachbesserung. Speichert nicht selbst."""
    surface = dict(task.touch_surface or {})
    baseline = _norm([*(surface.get("files") or []), *(_actual_files(task) or [])])
    surface[KEY] = {
        "started_at": timezone.now().isoformat(),
        "by": actor,
        "from_status": task.status,
        "baseline_files": baseline,
    }
    surface.pop("start_note", None)
    task.touch_surface = surface


def public_state(task: Task, eligible: bool) -> Dict[str, Any]:
    """Was der Prüfdialog über die Nachbesserung wissen muss (ohne die lange Dateiliste des Ausgangsstands)."""
    info = (task.touch_surface or {}).get(KEY) or {}
    return {
        "eligible": bool(eligible),
        "active": bool(info) and task.status == "IN_PROGRESS",
        "started_at": info.get("started_at"),
        "checked_at": info.get("checked_at"),
        "added_files": info.get("added_files") or [],
        "note": info.get("note") or "",
    }


def _comment(task: Task, text: str) -> None:
    from apps.collaboration.models import Comment

    Comment.objects.create(
        task=task, author=None, author_name=GUARD_NAME, is_ai_agent=True, agent_name=GUARD_NAME, content=text
    )


def _listed(values: List[str]) -> str:
    shown = ", ".join(f"`{v}`" for v in values[:MAX_LISTED])
    return shown + (f" und {len(values) - MAX_LISTED} weitere" if len(values) > MAX_LISTED else "")


def recheck_after_run(task: Task) -> Optional[Dict[str, Any]]:
    """Nach einem schreibenden Lauf: Ist die Berührungsfläche gewachsen, die neuen Dateien nachprüfen.

    Liefert den gespeicherten Stand der Nachbesserung oder None, wenn es keine gibt oder der
    Worktree gerade nicht lesbar ist (dann prüft der nächste Lauf).
    """
    plan = plan_recheck(task)
    if plan is None:
        return None
    save_recheck(task, plan)
    return plan["info"]


def save_recheck(task: Task, plan: Dict[str, Any]) -> None:
    task.touch_surface = plan["surface"]
    task.save(update_fields=["touch_surface", "updated_at"])
    if plan["comment"]:
        _comment(task, plan["comment"])


def plan_recheck(task: Task) -> Optional[Dict[str, Any]]:
    """Fragt die Worker und wertet aus, ohne zu speichern."""
    from apps.tasks.overlap import (
        _decided_ids,
        check_applies,
        doc_file_patterns,
        find_overlaps,
        is_doc_file,
        open_blockers,
    )

    task.refresh_from_db(fields=["touch_surface", "overlap_decision", "status"])
    surface = dict(task.touch_surface or {})
    info = dict(surface.get(KEY) or {})
    if not info:
        return None
    actual = _actual_files(task)
    if actual is None:
        return None

    baseline = _norm(info.get("baseline_files"))
    added = sorted(set(actual) - set(baseline))
    info.update(checked_at=timezone.now().isoformat(), added_files=added, note="")
    if added:
        info["baseline_files"] = _norm([*baseline, *added])
        if surface.get("status") == "DONE":
            surface["files"] = _norm([*(surface.get("files") or []), *added])
    surface[KEY] = info
    task.touch_surface = surface
    plan = {"info": info, "surface": surface, "comment": ""}

    if not added or surface.get("status") != "DONE" or not check_applies(task):
        return plan

    patterns = doc_file_patterns()
    new_code = {f for f in added if not is_doc_file(f, patterns)}
    decided = _decided_ids(task) | {str(b.id) for b in open_blockers(task)}
    hits = [
        o
        for o in find_overlaps(task)
        if not o["hint_only"] and o["task_id"] not in decided and new_code & set(o["files"])
    ]
    if not hits:
        return plan

    parts = [
        f"{o['task_key'] or o['title']} ({_listed(sorted(new_code & set(o['files'])))})" for o in hits
    ]
    info["note"] = (
        f"Die Nachbesserung hat {len(added)} weitere Datei(en) geändert. Dabei gibt es eine Überschneidung mit "
        f"{'; '.join(parts)}. Bitte entscheiden: nacheinander oder bewusst parallel."
    )[:900]
    info["overlap_task_ids"] = [o["task_id"] for o in hits]
    plan["comment"] = (
        f"🔎 **Nachprüfung nach der Nachbesserung:** Der Lauf hat die Berührungsfläche vergrößert "
        f"({_listed(added)}). Überschneidung mit {'; '.join(parts)}. "
        f"Bitte im Prüfdialog entscheiden (nacheinander oder bewusst parallel)."
    )
    return plan
