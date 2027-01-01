"""Reihenfolge aus dem Umsetzungsplan (Phase 6.2).

Welcher Task als nächster dran ist, ergibt sich aus drei Quellen: dem Planschritt, den
Task-Beziehungen „blockiert“ und den blockierenden Threads des Konzeptplans. Ein Vorgänger gilt
als erledigt, sobald sein Code in main ist – der Task also abgeschlossen oder sein Pull-Request
gemergt ist.
"""
from typing import Any, Dict, Iterable, List, Optional

from .models import Task, TaskLink

FINISHED_STATUSES = ("CLOSED", "DONE", "WONT_DO")


def is_settled(task: Task) -> bool:
    """Der Task steht keinem Nachfolger mehr im Weg: abgeschlossen oder in main gemergt."""
    return task.status in FINISHED_STATUSES or bool(task.forgejo_pr_merged)


def open_blocking_threads(thread) -> list:
    """Threads, auf die dieser Thread laut Plan wartet und in denen noch Tasks offen sind."""
    if thread is None:
        return []
    result = []
    for blocker in thread.blocked_by.all():
        if blocker.status == "COMPLETED":
            continue
        if any(not is_settled(t) for t in Task.objects.filter(thread=blocker)):
            result.append(blocker)
    return result


def waiting_for(task: Task) -> List[str]:
    """Kurzbezeichnungen dessen, worauf der Task noch wartet (Tasks und Threads)."""
    links = TaskLink.objects.filter(target_task=task, link_type="BLOCKS").select_related("source_task")
    names = [l.source_task.task_key or l.source_task.title[:30] for l in links if not is_settled(l.source_task)]
    names += [f"Thread {b.thread_key or b.title[:30]}" for b in open_blocking_threads(task.thread)]
    return names


def dependency_block_reason(task: Task) -> Optional[str]:
    """TW-339: Grund, warum der Task wegen offener Voraussetzungen nicht starten darf (None = frei).

    Zählt nur fachliche Abhängigkeiten (TaskLink „blockiert“ und blockierende Threads), unabhängig von
    der Überschneidungsanalyse. Release-Position und Planschritt sind nur Empfehlung und blockieren nicht.
    """
    names = waiting_for(task)
    if not names:
        return None
    return (
        f"Der Task wartet auf {', '.join(names)}. "
        "Er kann starten, sobald diese abgeschlossen oder in main gemergt sind."
    )


def concept_tasks(concept) -> List[Task]:
    """Tasks eines Konzepts in Umsetzungsreihenfolge: Planschritt, dann Abhängigkeiten zuerst."""
    tasks = list(
        Task.objects.filter(thread__source_concept=concept)
        .select_related("thread", "project", "application", "release")
        .order_by("thread__position", "position", "created_at")
    )
    tasks.sort(key=lambda t: (t.plan_step is None, t.plan_step or 0))
    return order_by_dependencies(tasks)


def _predecessors(tasks: List[Task]) -> Dict[Any, Dict[Any, str]]:
    """Vorgänger je Task innerhalb der Liste: {task_id: {vorgänger_id: Grund}} aus TaskLinks und blockierenden Threads."""
    by_thread: Dict[Any, List[Task]] = {}
    for t in tasks:
        by_thread.setdefault(t.thread_id, []).append(t)
    before: Dict[Any, Dict[Any, str]] = {t.id: {} for t in tasks}
    for link in TaskLink.objects.filter(target_task__in=tasks, source_task__in=tasks, link_type="BLOCKS"):
        before[link.target_task_id].setdefault(link.source_task_id, "")
    for thread_id, members in by_thread.items():
        thread = members[0].thread
        if thread is None:
            continue
        for blocker in thread.blocked_by.all():
            if blocker.id not in by_thread or blocker.id == thread_id:
                continue
            reason = f"Thread {blocker.thread_key or blocker.title[:30]}"
            for member in members:
                for t in by_thread[blocker.id]:
                    before[member.id].setdefault(t.id, reason)
    return before


def order_by_dependencies(tasks: List[Task]) -> List[Task]:
    """Stellt Vorgänger vor Nachfolger, ohne die übrige Reihenfolge zu ändern. Bei einem Kreis bleibt sie, wie sie ist."""
    by_id = {t.id: t for t in tasks}
    before = _predecessors(tasks)

    ordered: List[Task] = []
    state: Dict[Any, int] = {}

    def visit(task_id) -> bool:
        if state.get(task_id) == 2:
            return True
        if state.get(task_id) == 1:
            return False  # Kreis
        state[task_id] = 1
        for dep in before[task_id]:
            if not visit(dep):
                return False
        state[task_id] = 2
        ordered.append(by_id[task_id])
        return True

    for t in tasks:
        if not visit(t.id):
            return tasks
    return ordered


def next_ready(tasks: Iterable[Task]):
    """Erster offener Task, auf den nichts mehr wartet (None, wenn keiner)."""
    for task in tasks:
        if not is_settled(task) and not waiting_for(task):
            return task
    return None


# --- TW-336: Reihenfolge innerhalb eines Releases -------------------------------------------------
# Die Release-Position steht für sich: Sie ist unabhängig von der Thread-Position (`position`), dem
# Planschritt (`plan_step`) und den Task-Abhängigkeiten.


def next_release_position(release_id, exclude_ids: Iterable[Any] = ()) -> int:
    """Nächste freie Position am Ende des Releases."""
    from django.db.models import Max

    qs = Task.objects.filter(release_id=release_id).exclude(pk__in=list(exclude_ids))
    return (qs.aggregate(m=Max("release_position"))["m"] or 0) + 1


def release_order_key(task: Task):
    """Sortierschlüssel: Release-Position, sonst Planschritt, Thread-Position, Erstellung, ID (leer jeweils hinten)."""
    thread_position = task.thread.position if task.thread_id and task.thread else None
    return (
        task.release_position is None, task.release_position or 0,
        task.plan_step is None, task.plan_step or 0,
        thread_position is None, thread_position or 0,
        task.position is None, task.position or 0,
        task.created_at, str(task.pk),
    )


def sort_release_tasks(tasks: Iterable[Task]) -> List[Task]:
    return sorted(tasks, key=release_order_key)


def release_tasks(release) -> List[Task]:
    """Tasks eines Releases in Release-Reihenfolge."""
    qs = Task.objects.filter(release=release).select_related("thread", "project", "application", "release")
    return sort_release_tasks(qs)


def append_to_release(tasks: Iterable[Task], release) -> None:
    """Ordnet Tasks dem Release zu und hängt sie in der übergebenen Reihenfolge ans Ende an."""
    tasks = list(tasks)
    position = next_release_position(release.pk, exclude_ids=[t.pk for t in tasks])
    for offset, task in enumerate(tasks):
        Task.objects.filter(pk=task.pk).update(release=release, release_position=position + offset)
        task.release_id, task.release_position = release.pk, position + offset
        task._loaded_release_id = release.pk


def detach_from_release(queryset) -> None:
    """Löst die Release-Zuordnung und setzt die Release-Position zurück."""
    queryset.update(release=None, release_position=None)


# --- TW-337: Reihenfolge bearbeiten und Konflikte erkennen ----------------------------------------


def release_order_version(tasks: Iterable[Task]) -> str:
    """Kennung des gespeicherten Stands (Tasks und Positionen); erkennt veraltete Änderungen."""
    import hashlib

    raw = ",".join(f"{t.pk}:{t.release_position}" for t in sort_release_tasks(tasks))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def release_order_conflicts(tasks: List[Task]) -> Dict[Any, List[str]]:
    """Warnungen je Task, wenn ein offener Vorgänger (TaskLink „blockiert“ oder blockierender Thread)
    in der übergebenen Reihenfolge erst später kommt."""
    index = {t.id: i for i, t in enumerate(tasks)}
    by_id = {t.id: t for t in tasks}
    result: Dict[Any, List[str]] = {t.id: [] for t in tasks}
    for task_id, preds in _predecessors(tasks).items():
        for pred_id, reason in preds.items():
            pred = by_id[pred_id]
            if index[pred_id] <= index[task_id] or is_settled(pred):
                continue
            key = pred.task_key or pred.title[:30]
            source = f" aus dem blockierenden {reason}" if reason else ""
            result[task_id].append(
                f"Wartet auf {key}{source}, das im Release erst an Position {index[pred_id] + 1} folgt."
            )
    return result


def release_order_conflicts_by_task(tasks: Iterable[Task]) -> Dict[Any, List[str]]:
    """Konflikte für beliebige Tasks, berechnet je Release in dessen gespeicherter Reihenfolge."""
    release_ids = {t.release_id for t in tasks if t.release_id}
    if not release_ids:
        return {}
    members: Dict[Any, List[Task]] = {}
    qs = Task.objects.filter(release_id__in=release_ids).select_related("thread").prefetch_related("thread__blocked_by")
    for t in qs:
        members.setdefault(t.release_id, []).append(t)
    result: Dict[Any, List[str]] = {}
    for group in members.values():
        result.update(release_order_conflicts(sort_release_tasks(group)))
    return result


def release_merge_order(tasks: Iterable[Task]) -> List[Task]:
    """Merge-Reihenfolge: gespeicherte Release-Reihenfolge, offene Vorgänger jedoch immer zuerst."""
    return order_by_dependencies(sort_release_tasks(tasks))
