"""TW-579: Prüfung auf parallele Automatikläufe in derselben Anwendung bzw. demselben Projekt.

Vergleicht offene Läufe (ACTIVE/HALTED) über Release-, Konzept- und Task-Automatik hinweg.
Maßgeblich ist die effektive Anwendung (explizite Anwendung oder Hauptanwendung des Projekts);
nur Projekte ohne Hauptanwendung vergleichen über das Projekt. Läufe in anderen Anwendungen
oder Projekten sowie abgeschlossene/abgebrochene Läufe lösen keine Warnung aus.
"""
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from apps.ai_assistant.automation import AutomationError
from apps.ai_assistant.models import AutomationRun, ConceptAutomationRun, ReleaseAutomationRun
from apps.tasks.plan_order import FINISHED_STATUSES, concept_tasks, is_settled

OPEN_STATES = AutomationRun.OPEN_STATES
STATE_LABELS = {"ACTIVE": "läuft", "HALTED": "hält an"}

Scope = Tuple[str, Any]


class ParallelAutomationRunError(AutomationError):
    """Ein anderer Automatiklauf in derselben Anwendung ist noch aktiv oder angehalten (HTTP 409)."""

    code = "PARALLEL_AUTOMATION_RUN"
    status_code = 409

    def __init__(self, runs: List[Dict[str, Any]]):
        self.runs = runs
        labels = ", ".join(r["label"] for r in runs[:3])
        if len(runs) > 3:
            labels += f" (+{len(runs) - 3} weitere)"
        super().__init__(
            f"In derselben Anwendung ist bereits ein anderer Automatiklauf aktiv oder angehalten ({labels})."
        )


def _effective_app_for_release(release):
    if release is None:
        return None
    if release.application_id:
        return release.application
    if release.project_id:
        return release.project.primary_application
    return None


def _effective_app_for_task(task):
    if task is None:
        return None
    if task.application_id:
        return task.application
    if task.release_id and task.release.application_id:
        return task.release.application
    if task.project_id:
        return task.project.primary_application
    return None


def release_scopes(release) -> Set[Scope]:
    if release is None:
        return set()
    app = _effective_app_for_release(release)
    if app is not None:
        return {("APP", app.pk)}
    if release.project_id:
        return {("PROJECT", release.project_id)}
    return set()


def task_scopes(task) -> Set[Scope]:
    if task is None:
        return set()
    app = _effective_app_for_task(task)
    if app is not None:
        return {("APP", app.pk)}
    if task.project_id:
        return {("PROJECT", task.project_id)}
    if task.release_id:
        return release_scopes(task.release)
    return set()


def concept_scopes(thread, *, current_task=None) -> Set[Scope]:
    if thread is None:
        return set()
    tasks = concept_tasks(thread)
    relevant = [t for t in tasks if not is_settled(t)] or tasks
    scopes: Set[Scope] = set()
    for task in relevant:
        scopes |= task_scopes(task)
    if current_task is not None:
        scopes |= task_scopes(current_task)
    if scopes:
        return scopes
    if thread.project_id:
        primary = thread.project.primary_application
        return {("APP", primary.pk)} if primary is not None else {("PROJECT", thread.project_id)}
    return set()


def _release_route(release) -> str:
    if release.project_id:
        return f"/projects?project={release.project_id}&release={release.id}"
    if release.application_id:
        return f"/applications?application={release.application_id}&release={release.id}"
    return "/applications"


def _serialize_release_run(run: ReleaseAutomationRun) -> Dict[str, Any]:
    release = run.release
    task = run.current_task
    app = _effective_app_for_release(release)
    project = release.project
    label = f"Release {release.version}" + (f" – {release.title}" if release.title else "")
    return {
        "kind": "RELEASE",
        "kind_label": "Release",
        "id": str(run.id),
        "state": run.state,
        "state_label": STATE_LABELS.get(run.state, run.state),
        "label": label,
        "release_id": str(release.id),
        "release_version": release.version or "",
        "release_title": release.title or "",
        "current_task_id": str(task.id) if task else None,
        "current_task_key": task.task_key if task else "",
        "current_task_title": task.title if task else "",
        "project_id": str(project.id) if project else None,
        "project_name": project.name if project else "",
        "application_id": str(app.id) if app else None,
        "application_name": app.name if app else "",
        "route": _release_route(release),
    }


def _serialize_concept_run(run: ConceptAutomationRun) -> Dict[str, Any]:
    thread = run.thread
    task = run.current_task
    project = thread.project
    app = _effective_app_for_task(task) or (project.primary_application if project else None)
    release = task.release if task and task.release_id else None
    key = getattr(thread, "thread_key", "") if getattr(thread, "thread_number", None) else ""
    name = f"{key} {thread.title}".strip()
    return {
        "kind": "CONCEPT",
        "kind_label": "Konzept",
        "id": str(run.id),
        "state": run.state,
        "state_label": STATE_LABELS.get(run.state, run.state),
        "label": f"Konzept {name}".strip(),
        "release_id": str(release.id) if release else None,
        "release_version": release.version if release else "",
        "release_title": release.title if release else "",
        "current_task_id": str(task.id) if task else None,
        "current_task_key": task.task_key if task else "",
        "current_task_title": task.title if task else "",
        "project_id": str(project.id) if project else None,
        "project_name": project.name if project else "",
        "application_id": str(app.id) if app else None,
        "application_name": app.name if app else "",
        "route": f"/projects?project={thread.project_id}&thread={thread.id}",
    }


def _serialize_task_run(run: AutomationRun) -> Dict[str, Any]:
    task = run.task
    project = task.project
    app = _effective_app_for_task(task)
    release = task.release if task.release_id else None
    task_name = f"{task.task_key} – {task.title}" if task.task_key else task.title
    return {
        "kind": "TASK",
        "kind_label": "Task",
        "id": str(run.id),
        "state": run.state,
        "state_label": STATE_LABELS.get(run.state, run.state),
        "label": f"Task {task_name}".strip(),
        "release_id": str(release.id) if release else None,
        "release_version": release.version if release else "",
        "release_title": release.title if release else "",
        "current_task_id": str(task.id),
        "current_task_key": task.task_key or "",
        "current_task_title": task.title or "",
        "project_id": str(project.id) if project else None,
        "project_name": project.name if project else "",
        "application_id": str(app.id) if app else None,
        "application_name": app.name if app else "",
        "route": f"/tasks?task={task.id}",
    }


def _find_other_runs(
    target_scopes: Set[Scope],
    *,
    exclude_release_id=None,
    exclude_thread_id=None,
    exclude_task_ids: Iterable[Any] = (),
    exclude_parent_for_task_id=None,
    exclude_parent_for_run_id=None,
) -> List[Dict[str, Any]]:
    if not target_scopes:
        return []
    excluded_tasks = set(exclude_task_ids)
    open_releases = list(
        ReleaseAutomationRun.objects.filter(state__in=OPEN_STATES).select_related(
            "release__project", "release__application",
            "current_task__release", "current_task__project", "current_task__application",
        )
    )
    open_concepts = list(
        ConceptAutomationRun.objects.filter(state__in=OPEN_STATES).select_related(
            "thread__project",
            "current_task__release", "current_task__project", "current_task__application",
        )
    )
    controlled_run_ids = {
        r.current_run_id for r in open_releases if r.current_run_id
    } | {
        c.current_run_id for c in open_concepts if c.current_run_id
    }

    results: List[Dict[str, Any]] = []
    for run in open_releases:
        if exclude_release_id and run.release_id == exclude_release_id:
            continue
        if exclude_parent_for_task_id and run.current_task_id == exclude_parent_for_task_id:
            continue
        if exclude_parent_for_run_id and run.current_run_id == exclude_parent_for_run_id:
            continue
        if release_scopes(run.release) & target_scopes:
            results.append(_serialize_release_run(run))

    for run in open_concepts:
        if exclude_thread_id and run.thread_id == exclude_thread_id:
            continue
        if exclude_parent_for_task_id and run.current_task_id == exclude_parent_for_task_id:
            continue
        if exclude_parent_for_run_id and run.current_run_id == exclude_parent_for_run_id:
            continue
        if concept_scopes(run.thread, current_task=run.current_task) & target_scopes:
            results.append(_serialize_concept_run(run))

    open_tasks = (
        AutomationRun.objects.filter(state__in=OPEN_STATES)
        .exclude(state="HALTED", task__status__in=FINISHED_STATUSES)
        .select_related(
            "task__project", "task__application", "task__release__project", "task__release__application",
        )
    )
    for run in open_tasks:
        if run.id in controlled_run_ids:
            continue
        if run.task_id in excluded_tasks:
            continue
        if exclude_release_id and run.task.release_id == exclude_release_id:
            continue
        if task_scopes(run.task) & target_scopes:
            results.append(_serialize_task_run(run))

    return results


def other_runs_for_release(release) -> List[Dict[str, Any]]:
    return _find_other_runs(release_scopes(release), exclude_release_id=release.id)


def other_runs_for_concept(thread) -> List[Dict[str, Any]]:
    own_task_ids = [t.id for t in concept_tasks(thread)]
    return _find_other_runs(
        concept_scopes(thread), exclude_thread_id=thread.id, exclude_task_ids=own_task_ids,
    )


def other_runs_for_task(task, *, own_run: Optional[AutomationRun] = None) -> List[Dict[str, Any]]:
    return _find_other_runs(
        task_scopes(task),
        exclude_task_ids=(task.id,),
        exclude_parent_for_task_id=task.id,
        exclude_parent_for_run_id=own_run.id if own_run is not None else None,
    )
