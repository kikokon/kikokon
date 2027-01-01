from django.db.models import F, Q
from ninja.errors import HttpError

from apps.ai_assistant import maintenance
from apps.cicd.services_forgejo import FINAL_TASK_STATUSES, mark_pr_merged, recalculate_release_readiness
from apps.git_server import GitServerConflict, GitServerError, git_server, server_name
from apps.projects.models import Project, ProjectApplication, ProjectRelease
from apps.tasks.models import Task
from apps.tasks.overlap import merge_check_state
from apps.tasks.plan_order import release_merge_order
from apps.tasks.pr_approval import is_current_pr_approved


def get_pr(task: Task) -> dict:
    return git_server().get_pull(task)


def get_ci_state(task: Task, sha: str) -> dict:
    return git_server().get_check_state(task, sha)


def merge_pr(task: Task, head_sha: str) -> None:
    git_server().merge_pull(task, head_sha)


def application_release_scope(application_id) -> Q:
    primary_projects = ProjectApplication.objects.filter(
        application_id=application_id,
        is_primary=True,
    ).values("project_id")
    return Q(application_id=application_id) | Q(
        application__isnull=True,
        project_id__in=primary_projects,
    )


def project_release_scope(project: Project) -> Q:
    primary = project.primary_application
    if primary:
        return application_release_scope(primary.pk)
    return Q(project_id=project.pk, application__isnull=True)


def release_scope(release: ProjectRelease) -> Q:
    if release.application_id:
        return application_release_scope(release.application_id)
    if release.project_id:
        return project_release_scope(release.project)
    return Q(pk=release.pk)


def _active_release(scope: Q):
    return (
        ProjectRelease.objects.filter(scope)
        .exclude(status="DEPLOYED_PROD")
        .order_by(F("order").asc(nulls_last=True), F("target_date").asc(nulls_last=True), "created_at", "pk")
        .first()
    )


def task_merge_release(task: Task) -> ProjectRelease | None:
    if task.ui_phase != Task.UiPhase.DUMMY:
        return task.release
    application = task.application or (task.project.primary_application if task.project_id else None)
    return _active_release(application_release_scope(application.pk)) if application else None


def ensure_task_merge_release(task: Task) -> ProjectRelease | None:
    release = task_merge_release(task)
    if release:
        ensure_active_release(release)
    elif task.ui_phase == Task.UiPhase.DUMMY:
        raise HttpError(409, "Für den Dummy-Pull-Request fehlt ein aktives Release der Anwendung.")
    return release


def ensure_active_release(release: ProjectRelease) -> None:
    if release.project and release.project.is_paused:
        raise HttpError(423, "Projekt ist pausiert (Not-Aus).")
    if release.status not in ("PLANNED", "READY"):
        raise HttpError(409, "Nur geplante oder bereite Releases können zum Merge freigegeben werden.")

    active = _active_release(release_scope(release))
    if active and active.pk != release.pk:
        raise HttpError(409, f"Nur das aktive Release {active.version} kann zum Merge freigegeben werden.")


def check_task_merge(task: Task, *, with_worktrees: bool = False, head_sha: str = "") -> dict:
    """Vorschau der Merge-Prüfung mit harter Release-Sperre und Stufe 3."""
    check = merge_check_state(task, with_worktrees=with_worktrees, head_sha=head_sha)
    check["hard_block_reason"] = None
    try:
        ensure_task_merge_release(task)
    except HttpError as exc:
        check.update(
            ok_to_merge=False,
            requires_override=False,
            allow_override=False,
            hard_block_reason=exc.message,
        )
    return check


def check_current_merge_scope(task: Task, pr: dict) -> Task:
    current = Task.objects.select_related("project", "application", "release").filter(pk=task.pk).first()
    if (
        not current or current.release_id != task.release_id
        or current.ui_phase != task.ui_phase or current.forgejo_pr_number != task.forgejo_pr_number
        or current.forgejo_pr_merged or current.status in FINAL_TASK_STATUSES
    ):
        raise HttpError(409, "Task oder Release-Zuordnung hat sich während der Merge-Prüfung geändert.")
    if current.is_paused or (current.project and current.project.is_paused):
        raise HttpError(423, "Task oder Projekt ist pausiert (Not-Aus).")
    release = ensure_task_merge_release(current)
    if release and pr["base_ref"] != (release.target_branch or "main"):
        raise HttpError(409, "Der Zielbranch des Releases hat sich während der Merge-Prüfung geändert.")
    if not is_current_pr_approved(current, pr):
        raise HttpError(409, "Der Pull-Request ist für diesen Stand nicht mehr freigegeben.")
    return current


def _merge_release_task(task: Task, release: ProjectRelease) -> tuple[str, str] | None:
    from apps.ai_assistant.sandbox_service import WorktreeMergeBlock, check_merge_worktree

    if task.is_paused or (task.project and task.project.is_paused):
        return "paused", "Task oder Projekt ist pausiert (Not-Aus)."
    if not task.forgejo_pr_number:
        return "no_pr", "Für diesen Task ist kein Pull-Request verknüpft."
    if task.ui_phase == Task.UiPhase.DUMMY:
        try:
            active_release = ensure_task_merge_release(task)
        except HttpError as exc:
            return "merge_scope_changed", exc.message
        if active_release.pk != release.pk:
            return "other_release", "Der Dummy-Pull-Request gehört zum aktiven Release der Anwendung."
    target_branch = release.target_branch or "main"

    pr = get_pr(task)
    if not pr["merged"]:
        if pr["state"] != "open":
            return "closed", "Der Pull-Request ist geschlossen. Bitte erneut „Freigeben“."
        if pr["mergeable"] is False:
            return "conflict", f"Bitte „Mit {target_branch} abgleichen“ und danach erneut „Freigeben“."
        if not is_current_pr_approved(task, pr):
            return "approval_required", "Bitte den aktuellen Pull-Request-Stand in KIKokon freigeben."
    if pr["base_ref"] != target_branch:
        return "wrong_target", f"Der Pull-Request muss auf {target_branch} zielen."
    if pr["merged"]:
        mark_pr_merged(task, pr["url"], merge_release=release, external_head=pr.get("head_sha", ""))
        return None
    if pr["mergeable"] is not True:
        return "mergeability_unknown", f"{server_name()} hat die Mergebarkeit noch nicht bestätigt."
    check = merge_check_state(task, with_worktrees=False, head_sha=pr["head_sha"])
    if not check["ok_to_merge"]:
        return "merge_check", " ".join(check["reasons"])

    ci = get_ci_state(task, pr["head_sha"])
    if ci["state"] != "success":
        return f"ci_{ci['state']}", f"CI-Status: {ci['state']}. {ci['description']}".strip()
    try:
        check_merge_worktree(task, pr["head_sha"])
        task = check_current_merge_scope(task, pr)
        merge_pr(task, pr["head_sha"])
    except WorktreeMergeBlock as exc:
        return exc.code.lower(), exc.message
    except HttpError as exc:
        return "merge_scope_changed", exc.message
    except GitServerConflict as exc:
        return "conflict", f"{exc} Bitte „Mit {target_branch} abgleichen“ und danach erneut „Freigeben“."
    mark_pr_merged(task, pr["url"], merge_release=release)
    return None


@maintenance.guarded("Merge eines Releases")
def merge_release(release: ProjectRelease) -> dict:
    ensure_active_release(release)

    merged = []
    skipped = []
    tasks = release_merge_order(
        release.tasks.filter(forgejo_pr_merged=False)
        .exclude(status__in=FINAL_TASK_STATUSES)
        .select_related("project", "application", "release", "thread")
    )
    for task in tasks:
        item = {"task_id": str(task.pk), "pr_number": task.forgejo_pr_number}
        try:
            result = _merge_release_task(task, release)
        except GitServerError as exc:
            result = "forgejo_error", str(exc)
        if result is None:
            merged.append(item)
        else:
            reason, message = result
            skipped.append({**item, "reason": reason, "message": message})
    recalculate_release_readiness(release)
    return {"release_id": str(release.pk), "merged": merged, "skipped": skipped}
