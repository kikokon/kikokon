"""TW-483: Der Prod-Release-Stand bestimmt den Stand des gemeinsamen Workers."""
import re
from datetime import timedelta

import requests
from django.db.models import F
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.worker_selection import MissingSpecialCapability, special_worker
from apps.cicd.services import validate_deploy_url
from config.profiles import tracks_running_prod_commit

from .models import ProjectStage, ReleaseStageDeployment
from .models_applications import is_self_application
from .services_hotfix import running_prod_commit

RETRY_INTERVAL = timedelta(minutes=5)


def initial_worker_update(rel, commit: str, *, keep_reason: str = "") -> dict:
    if not is_self_application(rel.project, rel.application):
        return {}
    if keep_reason:
        status = {}
        try:
            worker = WorkerService()
            validate_deploy_url(worker.base_url)
            status = worker.get_status()
        except Exception:
            pass
        current = status.get("agent_commit") or status.get("agent_version") or "unbekanntem Stand"
        return {"state": "KEPT", "commit": status.get("agent_commit") or "",
                "message": f"Worker bleibt auf {current}{keep_reason}."}
    if not re.fullmatch(r"[0-9a-f]{40}", commit or ""):
        return {}
    return {"state": "PENDING", "commit": commit,
            "message": f"Worker-Update auf {commit} steht aus."}


def request_worker_update(deployment) -> str:
    """Bestätigt den gemeldeten Stand oder stößt die Installation an. Der Auftrag bleibt bis zur Bestätigung offen."""
    data = deployment.worker_update
    if data.get("state") != "PENDING":
        return data.get("message", "")
    commit = data["commit"]
    if ReleaseStageDeployment.objects.filter(
        stage_id=deployment.stage_id, pk__gt=deployment.pk, deployed_at=F("release__deployed_prod_at"),
    ).exists():
        return data["message"]
    now = timezone.now()
    attempted = parse_datetime(data.get("attempted_at", ""))
    if attempted and now - attempted < RETRY_INTERVAL:
        return data["message"]
    # Ein Watchdog pro Serverprozess ist möglich. Nur einer darf den Versuch übernehmen.
    claimed = {**data, "attempted_at": now.isoformat()}
    if not ReleaseStageDeployment.objects.filter(pk=deployment.pk, worker_update=data).update(worker_update=claimed):
        return data["message"]
    try:
        worker, status = special_worker("self_update", timeout=1.2, max_wait=18, validate=validate_deploy_url)
        url = validate_deploy_url(f"{worker.base_url}/worker/self-update")
        if status.get("agent_commit") == commit:
            claimed.update(state="CONFIRMED", message=f"Worker auf Release-Commit {commit} bestätigt.")
        else:
            response = requests.post(url, json={"commit": commit}, headers=worker.auth_headers(),
                                     timeout=20, allow_redirects=False)
            if response.status_code == 202 and response.json().get("success"):
                claimed["message"] = f"Worker-Update auf {commit} angestoßen; Bestätigung ausstehend."
            else:
                claimed["message"] = f"Worker-Update auf {commit} ausstehend (HTTP {response.status_code})."
    except MissingSpecialCapability as exc:
        claimed.update(state="SKIPPED", message=f"Worker-Update übersprungen. {exc}")
    except Exception:
        claimed["message"] = f"Worker-Update auf {commit} ausstehend; der Watchdog versucht es erneut."
    ReleaseStageDeployment.objects.filter(pk=deployment.pk).update(worker_update=claimed)
    deployment.worker_update = claimed
    return claimed["message"]


def tick() -> None:
    """Nach Watchtower-Neustart und bei aktiven KI-Jobs erneut versuchen, nur auf der Prod-Instanz."""
    if not tracks_running_prod_commit():
        return
    from .services_release_deploy import is_hotfix

    for stage in ProjectStage.objects.filter(role="PROD", is_active=True).select_related("project", "application"):
        if not is_self_application(stage.project, stage.application):
            continue
        deployment = stage.release_deployments.filter(
            stage_role="PROD", release__status="DEPLOYED_PROD", release__version=stage.current_release_version,
            deployed_at=F("release__deployed_prod_at"),
        ).exclude(status=ReleaseStageDeployment.Status.PENDING).order_by("-pk").first()
        if deployment is None:
            continue
        rel = deployment.release
        commit = running_prod_commit(rel.project, rel.application)
        if not commit or commit != rel.prod_commit_sha:
            continue
        if not deployment.worker_update:
            # Erster Rollout von TW-483: Das bisherige Backend kann den Auftrag noch nicht speichern.
            rollback_at = parse_datetime((rel.rollback or {}).get("at") or "")
            if rollback_at == deployment.deployed_at:
                reason = " (Rollback)"
            elif is_hotfix(rel):
                reason = ", weil Hotfix"
            elif (rel.target_branch or "main") != "main":
                continue
            else:
                reason = ""
            data = initial_worker_update(rel, commit, keep_reason=reason)
            if not ReleaseStageDeployment.objects.filter(pk=deployment.pk, worker_update={}).update(worker_update=data):
                continue
            deployment.worker_update = data
        request_worker_update(deployment)
