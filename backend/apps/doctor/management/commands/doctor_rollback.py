"""Lesende Prod-Historie für kikokon doctor rollback."""
import json
import os
import re

from django.core.management.base import BaseCommand
from django.db import Error

from apps.cicd.release_images import SOURCE
from apps.cicd.services import DeployConfigurationError
from apps.projects import services_rollback as rollback
from apps.projects.models import ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.models_applications import is_self_application
from apps.projects.services_release_deploy import _deployment_target, release_stage_target_block_reason
from apps.projects.services_release_merge import application_release_scope, project_release_scope

from .doctor_check_db import database_reachable


def prod_stage():
    stages = ProjectStage.objects.filter(
        role="PROD", stage_type="production", is_active=True,
    ).select_related("project", "application")
    own = [stage for stage in stages if is_self_application(stage.project, stage.application)]
    return own[0] if len(own) == 1 else None


def history(stage):
    deployments = ReleaseStageDeployment.objects.filter(
        stage=stage, stage_role="PROD",
    ).select_related("release__project", "release__application").order_by("-deployed_at", "-pk")
    if deployments.exists():
        for deployment in deployments:
            if not release_stage_target_block_reason(deployment.release, stage):
                yield deployment
        return

    # Altdaten vor der Einführung der Stage-Historie haben keinen Laufzeitnachweis.
    scope = application_release_scope(stage.application_id) if stage.application_id else project_release_scope(stage.project)
    releases = ProjectRelease.objects.filter(
        scope, status="DEPLOYED_PROD", deployed_prod_at__isnull=False,
    ).order_by("-deployed_prod_at", "-pk")
    for release in releases:
        yield ReleaseStageDeployment(release=release, stage=stage, status="UNVERIFIED")


def state(deployment):
    release = deployment.release
    commit = release.prod_commit_sha.lower()
    return {
        "status": deployment.status,
        "commit": commit if rollback.SHA_RE.fullmatch(commit) else "",
        "tag": "",
        "images": {},
    }


def digest_pair(deployment):
    refs = deployment.image_refs
    if not isinstance(refs, dict) or refs.keys() != {"backend", "frontend"}:
        return {}
    for ref in refs.values():
        if not isinstance(ref, str):
            return {}
        registry, _, source = ref.partition("/")
        if not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", registry):
            return {}
        match = SOURCE.fullmatch(source)
        if not match or not match["digest"]:
            return {}
    return refs


def check_digests(report, current, older):
    report["current"]["images"] = images = digest_pair(current)
    if not images:
        return "Vollständiges Digestpaar fehlt."
    for entry in older:
        if entry.status != "CONFIRMED":
            continue
        previous = digest_pair(entry)
        if not previous:
            return "Vollständiges Digestpaar fehlt."
        if previous != images:
            report["previous"] = state(entry)
            report["previous"]["images"] = previous
            if current.status == "CONFIRMED":
                report["result"] = "ok"
            return ""
    return "Kein abweichender Prod-Stand belegt."


def check_watchtower(report, current, older):
    report["current"]["tag"] = rollback.image_tag(current.release)
    commit = report["current"]["commit"]
    if not commit or (report["running_commit"] and report["running_commit"] != commit):
        return "Laufender Commit und Prod-Historie stimmen nicht überein."
    for entry in older:
        if entry.status == "PENDING" or entry.release.prod_commit_sha.lower() == commit:
            continue
        if entry.image_refs:
            return "Deployment-Verfahren hat gewechselt."
        check = rollback.preview(entry.release)
        if check["running_commit"] and check["running_commit"] != commit:
            return "Laufender Commit und Prod-Historie stimmen nicht überein."
        report["previous"] = state(entry)
        report["previous"]["tag"] = check["tag"]
        if not check["possible"]:
            if check["image_exists"] is False:
                report["result"] = "fehler"
                return "Image fehlt in der Registry."
            if check["tag"] and check["image_exists"] is None:
                return "Registry nicht erreichbar."
            return "Rollback-Vorprüfung nicht prüfbar."
        report["level"] = check["level"]
        report["migrations"] = [{"path": item["path"], "level": item["level"]} for item in check["migrations"]]
        report["result"] = "warnung" if check["needs_ack"] else "ok"
        return ""
    return "Kein abweichender Prod-Stand belegt."


def inspect(report):
    if not database_reachable():
        return "Datenbank nicht erreichbar."
    stage = prod_stage()
    if stage is None:
        return "Keine eindeutige aktive Prod-Stage."
    older = history(stage)
    current = next(older, None)
    if current is None:
        return "Keine Prod-Historie."
    report["current"] = state(current)
    if current.status == "PENDING":
        if current.image_refs:
            check_digests(report, current, older)
        return "Prod-Deployment ausstehend."
    if current.image_refs or _deployment_target(stage) is not None:
        if current.status != "CONFIRMED":
            return "Digest-Deployment unbestätigt."
        return check_digests(report, current, older)
    return check_watchtower(report, current, older)


class Command(BaseCommand):
    help = "Prüft die Prod-Historie und das vorige Rollback-Ziel, ohne Änderungen auszuführen."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", required=True)

    def handle(self, *args, **options):
        running = os.getenv("CI_COMMIT_SHA", "").strip().lower()
        tag = os.getenv("KIKOKON_IMAGE_TAG", "").strip()
        report = {
            "result": "nicht_pruefbar", "current": None, "previous": None,
            "configured_tag": tag if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", tag) else "",
            "running_commit": running if rollback.SHA_RE.fullmatch(running) else "",
            "level": "", "migrations": [],
        }
        try:
            report["reason"] = inspect(report)
        except Error:
            report["reason"] = "Datenbank nicht erreichbar."
        except DeployConfigurationError:
            report["reason"] = "Deployment-Konfiguration ungültig."
        self.stdout.write(json.dumps(report, ensure_ascii=False))
