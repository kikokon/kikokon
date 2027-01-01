"""Lebenszyklus der Web-Vorschau für verknüpfte Klick-Dummy-PRs."""
import logging
from math import ceil
from datetime import timedelta

from django.db import close_old_connections
from django.db.models import Max
from django.utils import timezone

from apps.cicd.services import DeployConfigurationError, validate_deploy_url
from apps.git_server import GitServerError, git_server
from apps.git_server.shared import COMMIT_SHA
from apps.projects.models_applications import Application, task_application, task_repo
from apps.tasks.models import Task

from . import maintenance
from .automation import run_in_background
from .dummy_context import resolve_dummy_profile
from .models_preview import PreviewShare, PreviewSlot
from .sandbox_service import TaskWorktreeService

logger = logging.getLogger(__name__)
CHECK_INTERVAL = timedelta(minutes=1)
LEASE = timedelta(minutes=30)
START_TIMEOUT = 900


def _eligible():
    return Task.objects.filter(
        status="REVIEW", ui_phase=Task.UiPhase.DUMMY, forgejo_pr_number__isnull=False,
        forgejo_pr_merged=False, is_paused=False,
    ).exclude(project__is_paused=True).select_related(
        "project", "application__implementation_template",
    )


def _identity(task):
    git_url, path = task_repo(task)
    profile = resolve_dummy_profile(task)
    if not path or profile not in (Application.DummyProfile.WEB_MOCK, Application.DummyProfile.DEVICE_SIM):
        return None
    try:
        _, owner, name = git_server().parse_repo(git_url)
    except GitServerError:
        return None
    return f"{owner}/{name}".lower(), path


def _simulator_payload(task):
    profile = resolve_dummy_profile(task)
    payload = {"dummy_profile": profile}
    if profile == Application.DummyProfile.DEVICE_SIM:
        app = task_application(task)
        ha_url = (getattr(app, "simulator_ha_url", "") or "").strip() if app else ""
        if ha_url:
            payload["ha_demo_url"] = validate_deploy_url(ha_url)
    return payload


def request_cleanup(task_id, pr_number):
    slots = PreviewSlot.objects.filter(task_id=task_id, pr_number=pr_number)
    slots.update(cleanup_requested=True)
    # Eine laufende Worker-Operation behält ihre Lease bis zum Abschluss.
    slots.exclude(status="running").filter(next_check_at__lte=timezone.now() + CHECK_INTERVAL).update(
        next_check_at=timezone.now(),
    )


def tick():
    eligible = {}
    for task in _eligible().iterator():
        identity = _identity(task)
        if identity:
            repo, repo_path = identity
            eligible[task.pk] = (repo, repo_path, task.forgejo_pr_number)
            PreviewSlot.objects.get_or_create(
                repo=repo, pr_number=task.forgejo_pr_number,
                defaults={"task": task, "repo_path": repo_path},
            )

    now = timezone.now()
    due = PreviewSlot.objects.filter(next_check_at__lte=now).order_by("-cleanup_requested", "next_check_at")
    for slot in due[:20]:
        if eligible.get(slot.task_id) != (slot.repo, slot.repo_path, slot.pr_number):
            PreviewSlot.objects.filter(pk=slot.pk).update(cleanup_requested=True)
        run_in_background(run, slot.pk)


def _worker(action, payload, *, timeout=10, wake=False, task=None):
    return TaskWorktreeService(auto_wake=wake)._call_remote_worktree(action, payload, timeout=timeout, task=task) or {}


def run(slot_id):
    try:
        _run(slot_id)
    finally:
        close_old_connections()


def _protected_until(slot, proposed_expiry=None):
    latest = PreviewShare.objects.filter(
        pr_slot=slot, revoked_at__isnull=True, expires_at__gt=timezone.now(),
    ).aggregate(latest=Max("expires_at"))["latest"]
    return max((ceil(expiry.timestamp()) for expiry in (latest, proposed_expiry) if expiry), default=0)


def _run(slot_id):
    try:
        with maintenance.work("Web-Vorschau", timeout_sec=START_TIMEOUT):
            _check_slot(slot_id)
    except maintenance.MaintenanceActive:
        return  # Der Auftrag bleibt fällig und beginnt nach der Wartung.


def _check_slot(slot_id):
    now = timezone.now()
    lease = now + LEASE
    slots = PreviewSlot.objects.filter(pk=slot_id)
    if not slots.filter(next_check_at__lte=now).update(next_check_at=lease):
        return
    claimed = slots.filter(next_check_at=lease)
    slot = claimed.get()
    try:
        task = _eligible().filter(pk=slot.task_id, forgejo_pr_number=slot.pr_number).first()
        valid = task is not None and _identity(task) == (slot.repo, slot.repo_path)
        if slot.cleanup_requested or not valid:
            _stop(claimed, slot, delete=not valid)
            return
        pr = git_server().get_pull(task)
        if pr["merged"] or pr["state"] == "closed":
            if slot.status != "stopped":
                _stop(claimed, slot)
            return
        commit = pr.get("head_sha") or ""
        if pr["state"] != "open" or not COMMIT_SHA.fullmatch(commit):
            return
        if slot.commit_sha == commit and slot.status in ("ready", "failed", "expired"):
            if slot.status == "ready":
                result = _worker("preview/status", {
                    "slug": slot.slug, "commit_sha": slot.commit_sha, "protected_until": _protected_until(slot),
                }, timeout=5, task=task)
                if result.get("success") and not _matches(result, slot):
                    claimed.update(status="expired")
            return
        if not claimed.filter(cleanup_requested=False).update(status="running", commit_sha=commit, message=""):
            return
        try:
            sim_opts = _simulator_payload(task)
        except DeployConfigurationError as exc:
            claimed.update(status="failed", message=str(exc)[:500])
            return
        result = _worker(
            "preview/pr-start",
            {
                "slug": slot.slug, "repo_path": slot.repo_path, "pr_number": slot.pr_number, "commit_sha": commit,
                "start_before": int(timezone.now().timestamp()) + START_TIMEOUT,
                "limits": TaskWorktreeService._preview_limits(),
                "protected_until": _protected_until(slot),
                **sim_opts,
            },
            timeout=START_TIMEOUT, wake=True, task=task,
        )
        ready = (result.get("success") and result.get("running")
                 and result.get("slug") == slot.slug and result.get("commit_sha") == commit)
        if ready:
            claimed.update(status="ready")
        elif result.get("supported") is False or result.get("retryable"):
            message = result.get("message") or "Worker vorübergehend nicht erreichbar."
            claimed.update(status="queued", message=str(message)[:500])
        else:
            claimed.update(status="failed", message=str(result.get("message") or "")[:500])
    except GitServerError:
        pass  # Verbindungsfehler zum Git-Server beim nächsten Durchgang erneut prüfen.
    except Exception:
        logger.exception("PR-Vorschau %s konnte nicht verarbeitet werden", slot_id)
    finally:
        claimed.update(next_check_at=timezone.now() + CHECK_INTERVAL)


def _stop(claimed, slot, *, delete=False):
    # Ein unberührter Auftrag hat noch keinen Worker-Slot.
    if slot.commit_sha and slot.status != "stopped":
        result = _worker("preview/pr-stop", {"slug": slot.slug, "repo_path": slot.repo_path}, timeout=90)
        if not result.get("success"):
            claimed.update(cleanup_requested=True)
            return
    if delete:
        claimed.delete()
    else:
        claimed.update(status="stopped", cleanup_requested=False, message="")


def status(task, pr):
    if (task.status != "REVIEW" or task.ui_phase != Task.UiPhase.DUMMY or task.forgejo_pr_merged
            or task.is_paused or (task.project and task.project.is_paused)
            or pr["state"] != "open" or pr["merged"]):
        return None
    identity = _identity(task)
    if not identity:
        return None
    slot = PreviewSlot.objects.filter(
        task=task, pr_number=pr["number"], repo=identity[0], repo_path=identity[1], cleanup_requested=False,
    ).first()
    if not slot or slot.commit_sha != pr.get("head_sha") or slot.status == "stopped":
        return {"status": "queued", "message": ""}
    return {"status": slot.status, "message": slot.message}


def _matches(result, slot):
    return (result.get("success") and result.get("running")
            and result.get("slug") == slot.slug and result.get("commit_sha") == slot.commit_sha)


def live_url(task, pr, *, share_expires_at=None):
    preview = status(task, pr)
    if not preview or preview["status"] != "ready":
        return ""
    slot = PreviewSlot.objects.filter(
        task=task, pr_number=pr["number"], commit_sha=pr["head_sha"], status="ready", cleanup_requested=False,
    ).first()
    if not slot:
        return ""
    payload = {"slug": slot.slug}
    if share_expires_at:
        payload.update(commit_sha=slot.commit_sha, protected_until=_protected_until(slot, share_expires_at))
    result = _worker("preview/status", payload, timeout=5, task=task)
    if _matches(result, slot) and (not share_expires_at or result.get("feedback_enabled")):
        return validate_deploy_url(result.get("preview_url") or "")
    return ""
