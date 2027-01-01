"""Lage eines Releases vor Merge und Promote (TW-120), nur lesend.

Sagt dem Release-Planer, ob „Merge freigeben“ angeboten wird, wie es um die Pull-Requests der
Tasks steht und auf welche Stages das Release ausgerollt werden darf – jeweils mit dem Grund,
wenn etwas gesperrt ist. Entschieden wird weiterhin beim Merge bzw. Deploy selbst.
"""
from typing import Any, Dict, List

from django.db.models import F
from ninja.errors import HttpError

from apps.cicd import services as cicd
from apps.cicd.services_forgejo import FINAL_TASK_STATUSES
from apps.tasks.models import Task
from apps.tasks.services_forgejo import ForgejoSyncError, get_pr, is_current_pr_approved

from .dummy_stage import active_switches_for_release, deployment_has_active_switches, prod_dummy_block_reason
from .models import ProjectRelease, ProjectStage, ReleaseStageDeployment
from .services_release_deploy import (
    INACTIVE_STAGE_REASON,
    NO_PROOF_MARK_DONE_REASON,
    promoted_commit,
    release_stage_target_block_reason,
    transitional_main_prod_block_reason,
    uses_staging_revision_check,
    _deployment_target,
    _legacy_test_trigger,
    _prod_block_message,
    is_hotfix,
    transitional_hotfix_prod_block_reason,
    transitional_prod_block_reason,
)
from .services_release_merge import ensure_active_release, task_merge_release

PR_STATE_LABELS = {
    "none": "kein Pull-Request",
    "merged": "gemergt",
    "approved": "approbiert",
    "needs_approval": "nicht freigegeben",
    "conflict": "Konflikt",
    "closed": "geschlossen",
    "unknown": "nicht abrufbar",
}


def _link_manual_pr(task, target_branch: str, merge_release: ProjectRelease) -> bool:
    """Einen von Hand angelegten PR (Task-Schlüssel im Titel, richtiges Ziel) am Task vermerken (TW-174)."""
    from apps.tasks.services_forgejo import find_pr_for_task

    try:
        pr = find_pr_for_task(task, target_branch)
    except Exception:  # Forgejo nicht erreichbar: dann bleibt es bei „kein Pull-Request“
        return False
    if not pr:
        return False
    merged = pr["merged"] and task.ui_phase != Task.UiPhase.DUMMY
    if task.has_archived_dummy_pr(pr["number"]) or not type(task).objects.filter(
        pk=task.pk, ui_phase=task.ui_phase, forgejo_pr_number__isnull=True,
    ).update(
        forgejo_pr_number=pr["number"], forgejo_pr_url=pr["url"][:200], forgejo_pr_merged=merged,
    ):
        return False
    task.forgejo_pr_number, task.forgejo_pr_url, task.forgejo_pr_merged = pr["number"], pr["url"][:200], merged
    if pr["merged"] and task.ui_phase == Task.UiPhase.DUMMY:
        from apps.cicd.services_forgejo import mark_pr_merged

        mark_pr_merged(task, merge_release=merge_release, external_head=pr.get("head_sha", ""))
    return True


def _pr_state(task, merge_release: ProjectRelease) -> Dict[str, str]:
    target_branch = merge_release.target_branch or "main"
    if task.forgejo_pr_merged:
        return {"state": "merged", "message": ""}
    if not task.forgejo_pr_number and not _link_manual_pr(task, target_branch, merge_release):
        return {"state": "none", "message": "Erst „Freigeben“ am Task legt den Pull-Request an."}
    if task.forgejo_pr_merged:
        return {"state": "merged", "message": ""}
    try:
        pr = get_pr(task)
    except ForgejoSyncError as exc:
        return {"state": "unknown", "message": str(exc)}
    if pr["merged"]:
        if task.ui_phase == Task.UiPhase.DUMMY and pr["base_ref"] != target_branch:
            return {"state": "needs_approval", "message": f"Der Pull-Request muss auf {target_branch} zielen."}
        # Merge ohne passenden Webhook (z. B. PR von Hand verknüpft und erst danach gemergt): am Task vermerken,
        # sonst hält das Prod-Gate den Task weiter für offen, obwohl die Ansicht „gemergt“ zeigt.
        from apps.cicd.services_forgejo import mark_pr_merged

        mark_pr_merged(
            task, pr.get("url") or task.forgejo_pr_url, merge_release=merge_release, external_head=pr.get("head_sha", ""),
        )
        return {"state": "merged", "message": ""}
    if pr["state"] != "open":
        return {"state": "closed", "message": "Der Pull-Request ist geschlossen. Bitte erneut „Freigeben“."}
    if pr["mergeable"] is False:
        return {"state": "conflict", "message": f"Bitte „Mit {target_branch} abgleichen“ und danach erneut „Freigeben“."}
    if pr["base_ref"] != target_branch:
        return {"state": "needs_approval", "message": f"Der Pull-Request muss auf {target_branch} zielen."}
    if not is_current_pr_approved(task, pr):
        return {
            "state": "needs_approval",
            "message": "Bitte den aktuellen Stand in KIKokon freigeben.",
            "approval_head_sha": pr["head_sha"],
        }
    return {"state": "approved", "message": ""}


def _apex_stage_gate(release: ProjectRelease, stage: ProjectStage) -> tuple:
    """TW-177: APEX-Stages rollen über den Worker (SQLcl) aus, nicht über Image-Deploy-Ziele."""
    from . import apex, secret_box
    from .services_apex import _release_test_commit

    if not secret_box.key_configured():
        return secret_box.MISSING_KEY_MESSAGE, ""
    missing = apex.missing_settings(stage)
    if missing:
        return "An der APEX-Stage fehlt noch: " + ", ".join(missing) + ".", ""
    if stage.role == "PROD":
        if dummy_blocked := prod_dummy_block_reason(stage):
            return dummy_blocked, ""
        if blocked := _prod_block_message(release):
            return blocked, ""
        commit = _release_test_commit(release)
        if not commit:
            return f"Release {release.version} lief noch auf keiner APEX-Teststage – erst dort ausrollen.", ""
        from .services_apex import smoke_block_reason

        if smoke := smoke_block_reason(release, commit):
            return smoke, ""
        return "", (f"Spielt Commit {commit[:12]} ein (wie auf Test): DB-Skripte, dann die App; "
                    f"App-Version wird auf {release.version} gesetzt und zurückgelesen.")
    return "", (f"Spielt den grünen main-Stand ein (DB-Skripte, dann die App) und setzt die App-Version auf "
                f"{release.version}; der Nachweis erscheint am Release, sobald der Worker fertig ist.")


def _stage_gate(release: ProjectRelease, stage: ProjectStage, has_confirmed_test: bool) -> Dict[str, Any]:
    stage_data = {
        "stage_id": str(stage.pk), "name": stage.name, "role": stage.role, "stage_type": stage.stage_type,
        "current_release_version": stage.current_release_version or "",
    }
    if not stage.is_active:
        return {
            **stage_data,
            "allowed": False, "reason": INACTIVE_STAGE_REASON, "note": "",
            "can_mark_tasks_done": False, "mark_tasks_done_reason": INACTIVE_STAGE_REASON,
        }
    if blocked := release_stage_target_block_reason(release, stage):
        return {
            **stage_data,
            "allowed": False, "reason": blocked, "note": "",
            "can_mark_tasks_done": False, "mark_tasks_done_reason": blocked,
        }
    reason = ""
    note = ""
    can_mark_tasks_done = True
    mark_tasks_done_reason = ""
    if getattr(stage, "deploy_kind", "docker") in ("apex", "container"):
        if stage.deploy_kind == "apex":
            reason, note = _apex_stage_gate(release, stage)
        else:
            from .services_container import stage_gate as container_stage_gate

            reason, note = container_stage_gate(release, stage)
        return {
            **stage_data,
            "allowed": not reason, "reason": reason, "note": note,
            "can_mark_tasks_done": not reason, "mark_tasks_done_reason": reason,
        }
    try:
        target = _deployment_target(stage)
        if stage.role == "PROD":
            if dummy_blocked := prod_dummy_block_reason(stage, active_dummy_switches=active_switches_for_release(release)):
                reason = dummy_blocked
            elif blocked := _prod_block_message(release):
                reason = blocked
            elif target is None and is_hotfix(release):
                # Übergangsweg für den Hotfix: das auf der Test-Stage ausgerollte Hotfix-Image
                reason = transitional_hotfix_prod_block_reason(release, stage) or ""
                if not reason:
                    note = "Übergangsweg ohne Digest-Nachweis: Das getestete Hotfix-Image wird auf :latest und :prod gehängt."
            elif target is None:
                # TW-175: Übergangsweg am Release – :staging nach Prod, das Release wird als ausgerollt vermerkt
                reason = transitional_main_prod_block_reason(release, stage) or ""
                if not reason:
                    from .services_rollback import main_ahead_note

                    commit = promoted_commit(release)
                    note = (
                        f"Übergangsweg ohne Digest-Nachweis: :staging (Commit {commit[:7]}, läuft auf der Test-Stage). "
                        "Das Commit-Tag dieses Builds wird auf :latest und :prod gehängt; das Release wird mit diesem Commit als ausgerollt vermerkt."
                    )
                    # TW-176: Nach einem Rücksprung ist main „voraus“ – darauf hinweisen
                    if ahead := main_ahead_note(release.project, commit) if release.project else "":
                        note = f"{ahead} {note}"
            elif not has_confirmed_test:
                reason = "Das Release ist noch nicht bestätigt auf einer Test-Stage gelaufen."
            else:
                note = "Beim Promote wird der Image-Stand gegen den bestätigten Test geprüft."
        elif stage.role == "TEST":
            if target is None:
                _legacy_test_trigger(
                    stage, release.project or stage.project, release.application or stage.application, release=release
                )
                note = "Testdeploy ohne Digest-Nachweis: zählt nicht als bestätigter Test für Prod."
                if not uses_staging_revision_check(release, stage):
                    can_mark_tasks_done = False
                    mark_tasks_done_reason = NO_PROOF_MARK_DONE_REASON
        else:
            reason = "Unbekannte Stage-Rolle."
    except cicd.DeployConfigurationError as exc:
        reason = str(exc)
    allowed = not reason
    return {
        **stage_data,
        "allowed": allowed,
        "reason": reason,
        "note": note,
        "can_mark_tasks_done": allowed and can_mark_tasks_done,
        "mark_tasks_done_reason": reason if not allowed else mark_tasks_done_reason,
    }


def _run_in_background(fn, *args) -> None:
    """Startet fn nach dem Commit in einem Daemon-Thread mit eigener DB-Verbindung (in Tests gepatcht)."""
    import threading

    from django.db import close_old_connections, transaction

    def _wrapped():
        try:
            fn(*args)
        finally:
            close_old_connections()

    transaction.on_commit(lambda: threading.Thread(target=_wrapped, daemon=True).start())


def release_gate(release: ProjectRelease, stages: List[ProjectStage]) -> Dict[str, Any]:
    from .services_release_deploy import resume_hotfix_aftercare

    # Hat ein Neustart die Nachschritte eines Hotfix-Rollouts abgebrochen, hier im Hintergrund nachholen
    resume_hotfix_aftercare(release, _run_in_background)
    is_active, inactive_reason = True, ""
    try:
        ensure_active_release(release)
    except HttpError as exc:
        is_active, inactive_reason = False, exc.message

    target_branch = release.target_branch or "main"
    tasks = release.tasks.select_related("project", "application", "release").order_by(
        F("plan_step").asc(nulls_last=True), F("position").asc(nulls_last=True), "created_at", "pk"
    )
    rows = []
    mergeable = 0
    for task in tasks:
        merge_release = task_merge_release(task)
        in_merge_scope = merge_release and merge_release.pk == release.pk
        if not merge_release:
            state = {"state": "none", "message": "Der Dummy-Pull-Request wird am aktiven Release der Anwendung geprüft."}
        else:
            state = _pr_state(task, merge_release)
        is_open = not task.forgejo_pr_merged and task.status not in FINAL_TASK_STATUSES
        if in_merge_scope and is_open and state["state"] == "approved":
            mergeable += 1
        rows.append({
            "task_id": str(task.pk),
            "task_key": task.task_key,
            "title": task.title,
            "status": task.status,
            "pr_number": task.forgejo_pr_number,
            "pr_url": task.forgejo_pr_url,
            "pr_state": state["state"],
            "pr_state_label": PR_STATE_LABELS[state["state"]],
            "message": state["message"],
            "open": is_open,
            "approval_head_sha": (
                state.get("approval_head_sha") if is_active and in_merge_scope and is_open and not task.is_paused else None
            ),
        })
    merge_reason = ""
    if not is_active:
        merge_reason = inactive_reason
    elif not mergeable:
        merge_reason = "Kein approbierter, offener Pull-Request in diesem Release."

    confirmed_deps = release.stage_deployments.filter(
        stage_role="TEST", stage__role="TEST", stage__dummy_mode=ProjectStage.DummyMode.OFF,
        status=ReleaseStageDeployment.Status.CONFIRMED,
    )
    has_confirmed_test = any(
        not deployment_has_active_switches(release, dep.pk, dep.image_refs)
        for dep in confirmed_deps
    )
    return {
        "release_id": str(release.pk),
        "is_active": is_active,
        "inactive_reason": inactive_reason,
        "target_branch": target_branch,
        "merge_allowed": is_active and mergeable > 0,
        "merge_block_reason": merge_reason,
        "mergeable_count": mergeable,
        "tasks": rows,
        "stages": [_stage_gate(release, stage, has_confirmed_test) for stage in stages],
        # Rückführung eines ausgerollten Hotfix nach main (leer = keine)
        "backmerge": release.backmerge or {},
    }
