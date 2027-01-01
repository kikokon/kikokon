"""Freigabe eines Pull-Request-Stands am Task. Gilt für jeden Git-Server (TW-669)."""
from django.db import transaction
from django.utils import timezone
from ninja.errors import HttpError

from apps.git_server import git_server
from apps.tasks.models import Task


def mark_task_approved(task: Task) -> None:
    Task.objects.filter(pk=task.pk, forgejo_pr_merged=False).exclude(
        status__in=("APPROVED", "DONE", "CLOSED", "WONT_DO"),
    ).update(status="REVIEW" if task.ui_phase == Task.UiPhase.DUMMY else "APPROVED", updated_at=timezone.now())


def approval_for(repo: str, pr: dict) -> dict:
    return {"repo": repo, "number": pr["number"], "head_sha": pr["head_sha"], "base": pr["base_ref"]}


def sync_approval_ready(task: Task, sha: str, ci: str) -> bool:
    if ci != "none":
        return ci == "success"
    from apps.ai_assistant import verify_runs

    evidence = verify_runs.evidence_state(task, sha, "none")
    return evidence["state"] == "passed" or not evidence["required"]


def awaiting_sync_evidence(task: Task, pr: dict) -> bool:
    if not task.sync_ci_required or not (task.forgejo_pr_approval or {}).get("pending"):
        return False
    repo = git_server().repo_id(task)
    return task.forgejo_pr_approval["pending"] == approval_for(repo, pr)


@transaction.atomic
def record_linked_pr_approval(task: Task, pr: dict, actor: str, *, evidence_checked: bool = False) -> None:
    """Protokolliert die Freigabe eines verknüpften PRs am Task."""
    from apps.cicd.services_forgejo import FINAL_TASK_STATUSES
    from apps.collaboration.models import Comment

    repo = git_server().repo_id(task)
    if task.sync_ci_required and not evidence_checked:
        ci = git_server().get_check_state(task, pr["head_sha"])["state"]
        if not sync_approval_ready(task, pr["head_sha"], ci):
            raise HttpError(409, "Nach dem Abgleich fehlt die grüne CI oder der Prüfnachweis für diesen Stand.")
    approval = approval_for(repo, pr)
    if task.sync_ci_required or (task.forgejo_pr_approval or {}).get("after_sync"):
        approval["after_sync"] = True
    if task.forgejo_pr_approval == approval:
        return
    if not Task.objects.filter(
        pk=task.pk, forgejo_pr_number=pr["number"], forgejo_pr_merged=False,
        release_id=task.release_id, is_paused=False, sync_ci_required=task.sync_ci_required,
        forgejo_pr_approval=task.forgejo_pr_approval,
    ).exclude(status__in=FINAL_TASK_STATUSES).update(
        forgejo_pr_approval=approval, sync_ci_required=False, updated_at=timezone.now(),
    ):
        raise HttpError(409, "Task, Release-Zuordnung oder Pull-Request hat sich inzwischen geändert.")
    Comment.objects.create(
        task=task,
        author_name=actor[:150],
        content=(
            f"**PR-Stand freigegeben (PR #{pr['number']})**\n\n"
            f"Commit `{pr['head_sha']}`, Zielbranch `{pr['base_ref']}`."
        ),
    )


def is_current_pr_approved(task: Task, pr: dict) -> bool:
    repo = git_server().repo_id(task)
    approval = dict(task.forgejo_pr_approval or {})
    approval.pop("after_sync", None)
    return (
        task.forgejo_pr_number == pr["number"]
        and bool(pr["head_sha"])
        and approval == approval_for(repo, pr)
    )
