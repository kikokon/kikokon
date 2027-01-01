import json
from datetime import timedelta
from functools import partial
from urllib.parse import urlsplit, urlunsplit

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.cicd import services as cicd
from apps.cicd.release_images import DIGEST, resolve_release_images
from apps.tasks.models import Task

from .dummy_stage import (
    active_switches_for_release,
    deployment_has_active_switches,
    effective_dummy_flags,
    effective_dummy_mode,
    prod_dummy_block_reason,
)
from .models import ProjectRelease, ProjectStage, ReleaseStageDeployment
from .models_applications import is_self_application
from .release_artifacts import capture_on_promote
from .schemas import ReleaseDeployOut, StageDeployOut
from .services_release_staging import staging_build_check, staging_build_status
from .services_worker_release import initial_worker_update, request_worker_update


def merged_task_ids_for_release(rel: ProjectRelease) -> list[str]:
    """Deterministische Liste der zum Deploy-Zeitpunkt gemergten Task-IDs eines Releases (TW-409)."""
    return sorted(
        str(task_id)
        for task_id in rel.tasks.filter(forgejo_pr_merged=True).values_list("pk", flat=True)
    )


RELEASE_READY_STATUSES = ("APPROVED", "DONE", "CLOSED")
OPEN_PR = Q(forgejo_pr_merged=False) & (Q(forgejo_pr_number__isnull=False) | ~Q(forgejo_pr_url=""))
# TW-498: Ein im Status REVIEW gemergter Task (automatischer Merge im Release-Lauf oder übernommener
# externer Merge) gilt als freigegeben – ausgenommen Tasks in der Klick-Dummy-Phase.
MERGED_REVIEW = Q(status="REVIEW", forgejo_pr_merged=True) & ~Q(ui_phase=Task.UiPhase.DUMMY)
RELEASE_READY = Q(status__in=RELEASE_READY_STATUSES) | MERGED_REVIEW


def is_merged_review(task: Task) -> bool:
    return task.status == "REVIEW" and bool(task.forgejo_pr_merged) and task.ui_phase != Task.UiPhase.DUMMY


INACTIVE_STAGE_REASON = "Die Stage ist inaktiv. Bitte zuerst aktivieren."
NO_PROOF_MARK_DONE_REASON = "Auf dieser Stage ohne Nachweis nicht möglich."


def release_stage_target_block_reason(rel: ProjectRelease, stage: ProjectStage) -> str | None:
    """Prüft die Zielanwendung beider Objekte, mit Projekt-Fallback für Altdaten."""
    release_app = rel.application or (rel.project.primary_application if rel.project_id else None)
    stage_app = stage.application or (stage.project.primary_application if stage.project_id else None)
    if release_app is not None or stage_app is not None:
        if release_app == stage_app:
            return None
    elif rel.project_id is not None and rel.project_id == stage.project_id:
        return None
    return "Release und Stage gehören nicht zur selben Ziel-Anwendung bzw. zum selben eigenständigen Projekt."


def target_stage_ids(rel: ProjectRelease, stages=None) -> list:
    """IDs der Stages, deren Nachweise für dieses Release zählen (gleiche Zielanwendung, TW-380).

    Historische Testnachweise einer Stage einer anderen Anwendung desselben Projekts qualifizieren
    die Prod-Freigabe nicht. Gleiche Regel wie ``release_stage_target_block_reason``.
    """
    if stages is None:
        stages = ProjectStage.objects.all()
    candidates = stages.filter(Q(project_id=rel.project_id) | Q(application_id=rel.application_id)) if rel.application_id else (
        stages.filter(project_id=rel.project_id)
    )
    candidates = candidates.select_related("project", "application").prefetch_related("project__application_links__application")
    return [stage.pk for stage in candidates if release_stage_target_block_reason(rel, stage) is None]


def mark_release_tasks_done(rel, now, *, is_prod: bool) -> int:
    tasks = rel.tasks.filter(Q(status="APPROVED") | MERGED_REVIEW).exclude(OPEN_PR)
    if is_prod:
        tasks = tasks.filter(ui_phase__in=(Task.UiPhase.NONE, Task.UiPhase.UMSETZUNG))
    task_ids = list(tasks.values_list("pk", flat=True))
    if not task_ids:
        return 0
    updated = Task.objects.filter(pk__in=task_ids).update(status="DONE", completed_at=now)
    if updated:
        from apps.ai_assistant.automation import finish_halted_runs_for_tasks

        finish_halted_runs_for_tasks(task_ids)
    return updated


def format_tasks_done_note(count: int) -> str:
    if count <= 0:
        return ""
    return f"{count} {'Task' if count == 1 else 'Tasks'} auf DONE gesetzt."


def _task_label(task: Task) -> str:
    return task.task_key or (task.title[:30] if task.title else str(task.pk)[:8])


def _has_open_pr(task: Task) -> bool:
    return not task.forgejo_pr_merged and (
        task.forgejo_pr_number is not None or bool((task.forgejo_pr_url or "").strip())
    )


def close_release_tasks(rel, now) -> tuple[int, list[tuple[str, str]]]:
    """Setzt nach einem Prod-Deploy berechtigte Tasks des Releases auf CLOSED (TW-408).

    Geschlossen werden Tasks im Status APPROVED/DONE mit gemergtem PR oder ohne PR-Pflicht
    (Prüfaufgaben) sowie REVIEW-Tasks mit gemergtem PR (TW-498). Nicht angefasst und gemeldet werden
    Tasks mit offenem PR, Dummy-Phase, WONT_DO, anderem Status oder fehlendem Merge-Nachweis.
    """
    from apps.tasks.services_forgejo import ISSUE_CLOSING_STATUSES, close_task_issue_after_commit

    closed_count = 0
    skipped: list[tuple[str, str]] = []
    for task in rel.tasks.all().order_by("task_number", "created_at", "pk"):
        if task.status == "CLOSED":
            continue
        label = _task_label(task)
        if task.status == "WONT_DO":
            skipped.append((label, "WONT_DO"))
            continue
        if task.ui_phase == Task.UiPhase.DUMMY:
            skipped.append((label, "Dummy-Phase"))
            continue
        if _has_open_pr(task):
            reason = f"offener PR #{task.forgejo_pr_number}" if task.forgejo_pr_number else "offener PR"
            skipped.append((label, reason))
            continue
        if task.status not in ("APPROVED", "DONE") and not is_merged_review(task):
            skipped.append((label, f"Status {task.status}"))
            continue
        no_pr_required = getattr(task, "task_kind", "UMSETZUNG") == "PRUEFUNG"
        if not task.forgejo_pr_merged and not no_pr_required:
            skipped.append((label, "kein Merge-Nachweis"))
            continue
        previous_status = task.status
        task.status = "CLOSED"
        update_fields = ["status", "updated_at"]
        if not task.completed_at:
            task.completed_at = now
            update_fields.append("completed_at")
        task.save(update_fields=update_fields)
        if previous_status in ISSUE_CLOSING_STATUSES and task.forgejo_issue_number:
            try:
                close_task_issue_after_commit(task.pk)
            except Exception:
                pass
        closed_count += 1
    return closed_count, skipped


def format_tasks_closed_note(closed_count: int, skipped: list[tuple[str, str]]) -> str:
    skipped_text = ""
    if skipped:
        details = "; ".join(f"{label}, {reason}" for label, reason in skipped)
        skipped_text = f"nicht geschlossen: {details}"
    if closed_count > 0 and skipped_text:
        return f"{closed_count} {'Task' if closed_count == 1 else 'Tasks'} auf Geschlossen gesetzt ({skipped_text})."
    if closed_count > 0:
        return f"{closed_count} {'Task' if closed_count == 1 else 'Tasks'} auf Geschlossen gesetzt."
    if skipped_text:
        return f"{skipped_text}."
    return ""


def uses_staging_revision_check(rel, stage, project=None, application=None) -> bool:
    """Gemeinsame Test-Stage von main ohne Deploy-Ziel: Worker-Revisionen belegen den Stand."""
    project = project or rel.project or stage.project
    application = application or rel.application or stage.application
    return (
        stage.role == "TEST"
        and not is_hotfix(rel)
        and (rel.target_branch or "main") == "main"
        and _is_shared_test_stage(stage, project, application)
    )


def is_hotfix(rel) -> bool:
    return bool(rel) and (rel.release_kind == "HOTFIX" or (rel.target_branch or "").startswith("hotfix/"))


def hotfix_image_tag(rel) -> str:
    """Tag des zuletzt grün gebauten Images des Hotfix-Zweigs (die CI meldet es mit dem Build)."""
    build = _latest_hotfix_build(rel)
    tag = (build.image_tag.rsplit(":", 1)[-1] if build else "").strip()
    if not tag or "/" in tag:
        raise cicd.DeployConfigurationError(
            f"Für den Hotfix-Zweig {rel.target_branch} gibt es noch kein grün gebautes Image."
        )
    return tag


def _is_shared_test_stage(stage, project, application) -> bool:
    """Die normale Test-Stage am Worker (kein eigenes Deploy-Ziel): Ein Hotfix leiht sie sich nur aus."""
    return (
        stage.role == "TEST" and stage.stage_type == "staging" and not stage.portainer_webhook_url.strip()
        and is_self_application(project, application)
    )


def _legacy_test_trigger(stage, project, application, release=None):
    if stage.role != "TEST":
        raise cicd.DeployConfigurationError("Produktivdeployments sind nur über ein Release möglich.")
    url = stage.portainer_webhook_url.strip()
    if url:
        cicd.validate_test_deploy_url(url)
        return partial(cicd.trigger_deploy, url)
    if stage.stage_type == "staging" and is_self_application(project, application):
        from apps.ai_assistant.worker_service import WorkerService

        worker = WorkerService()
        cicd.validate_deploy_url(f"{worker.base_url}/staging/deploy")
        mode = effective_dummy_mode(stage)
        dummy_kwargs = {"dummy_mode": mode, "dummy_flags": effective_dummy_flags(stage)} if mode != ProjectStage.DummyMode.OFF else {}
        if is_hotfix(release):
            # Die Test-Stage kennt sonst nur :staging (main): der Hotfix rollt sein eigenes Image aus
            return partial(cicd.deploy_staging_on_worker, worker=worker, image_tag=hotfix_image_tag(release), **dummy_kwargs)
        return partial(cicd.deploy_staging_on_worker, worker=worker, **dummy_kwargs)
    raise cicd.DeployConfigurationError("Kein Deploy-Trigger für diese Test-Stage konfiguriert.")


TRANSITIONAL_PROD_NOTE = (
    "Übergangsweg ohne Digest-Nachweis, weil für diese Stage noch kein Release-Deploy-Ziel eingerichtet ist. "
    "Watchtower zieht die neuen Images von selbst; die Seite ist dabei kurz nicht erreichbar."
)


def transitional_prod_block_reason(stage, branch: str = "main"):
    """Grund, warum der Übergangsweg für diese Prod-Stage nicht gilt (None = erlaubt).

    Erlaubt ist er nur für die Produktiv-Stage des eigenen KIKokon-Projekts und nur, solange
    für die Stage kein Release-Deploy-Ziel (RELEASE_DEPLOY_TARGETS) konfiguriert ist. Sobald der
    Digest-Deploy eingerichtet ist, geht Prod wieder ausschließlich über ein Release.
    """
    if stage.stage_type != "production" or not is_self_application(stage.project, stage.application):
        return "Produktivdeployments sind nur über ein Release möglich."
    if _deployment_target(stage) is not None:
        return "Produktivdeployments sind nur über ein Release möglich."
    if branch == "main":
        from .services_backmerge import project_block_message

        blocked = project_block_message(stage.project_id, stage.application_id)
        if blocked:
            return blocked
    latest = cicd.builds_for_target(stage.project, stage.application).filter(branch=branch).first()
    if latest is not None and latest.status != "SUCCESS":
        return f"Der letzte Build auf {branch} ({latest.commit_sha[:7]}) ist nicht oder noch nicht grün. Es wird nichts promotet."
    return None


def transitional_hotfix_prod_block_reason(rel, stage):
    """Übergangsweg für einen Hotfix auf Prod (None = erlaubt), solange kein Release-Deploy-Ziel eingerichtet ist.

    Zusätzlich zu den Regeln des Übergangswegs gilt „Test vor Prod“: Genau das Image, das auf Prod soll,
    muss vorher auf einer Test-Stage ausgerollt worden sein.
    """
    if not is_hotfix(rel):
        return "Für Prod fehlt ein konfigurierter Deploy mit Bestätigung des Image-Stands."
    if not is_self_application(rel.project, rel.application):
        return "Produktivdeployments sind nur über ein Release möglich."
    reason = transitional_prod_block_reason(stage, branch=rel.target_branch)
    if reason:
        return reason
    if dummy_blocked := prod_dummy_block_reason(stage, active_dummy_switches=active_switches_for_release(rel)):
        return dummy_blocked
    tag = hotfix_image_tag(rel)
    from .services_hotfix import running_prod_commit

    running = running_prod_commit(rel.project, rel.application)
    base_sha = ((rel.base_release.prod_commit_sha if rel.base_release_id else "") or "").strip().lower()
    hotfix_sha = (_latest_hotfix_build_commit(rel) or "").lower()
    if running and base_sha and running not in (base_sha, hotfix_sha):
        return (
            f"Auf Prod läuft inzwischen {running[:7]}; der Hotfix ist von {base_sha[:7]} abgezweigt. "
            "Ausrollen würde den neueren Stand überschreiben. Bitte die Änderung als neuen Hotfix vom laufenden Stand anlegen."
        )
    if not rel.stage_deployments.filter(stage_role="TEST", deployed_image=tag, stage_id__in=target_stage_ids(rel)).exists():
        return (
            f"Das Hotfix-Image {tag} ist noch nicht auf einer Test-Stage ausgerollt. "
            "Bitte den Hotfix zuerst auf die Test-Stage ausrollen (Test vor Prod)."
        )
    return None


def _latest_hotfix_build(rel):
    return cicd.builds_for_target(rel.project, rel.application).filter(
        branch=rel.target_branch, status="SUCCESS",
    ).exclude(image_tag="").first()


def _latest_hotfix_build_commit(rel) -> str:
    build = _latest_hotfix_build(rel)
    return build.commit_sha if build else ""


# Nachschritte nach dem Prod-Rollout eines Hotfix (Test-Stage zurücksetzen, Rückführung anlegen).
# Watchtower startet das Backend mitten im Promote neu; der Stand wird deshalb am Release vermerkt
# und beim nächsten Laden des Release-Gates im Hintergrund fortgesetzt (TW-172).
AFTERCARE_KEY = "aftercare"
AFTERCARE_RETRY = timedelta(minutes=15)


def _mark_aftercare(rel, state: str, message: str = "") -> None:
    data = {**(rel.backmerge or {}), AFTERCARE_KEY: {"state": state, "at": timezone.now().isoformat(), "message": message[:500]}}
    ProjectRelease.objects.filter(pk=rel.pk).update(backmerge=data)
    rel.backmerge = data


def run_hotfix_aftercare(rel) -> str:
    """Setzt die Test-Stage zurück und legt die Rückführung an; beides lässt sich gefahrlos wiederholen."""
    rel.refresh_from_db()
    message = " ".join(p for p in (reset_test_stage_after_hotfix(rel), _start_backmerge(rel)) if p)
    rel.refresh_from_db()
    _mark_aftercare(rel, "DONE", message)
    return message


def resume_hotfix_aftercare(rel, run_in_background) -> bool:
    """Ist ein Prod-Rollout mittendrin abgebrochen (Neustart), die Nachschritte im Hintergrund nachholen."""
    if not is_hotfix(rel) or rel.status != "DEPLOYED_PROD":
        return False
    care = (rel.backmerge or {}).get(AFTERCARE_KEY) or {}
    if care.get("state") != "RUNNING":
        return False  # fertig oder aus der Zeit vor TW-172 (dann nichts nachholen)
    started = parse_datetime(care.get("at") or "")
    if started and timezone.now() - started < AFTERCARE_RETRY:
        return False  # läuft vermutlich noch
    _mark_aftercare(rel, "RUNNING", "Nachschritte werden fortgesetzt.")
    run_in_background(run_hotfix_aftercare, rel)
    return True


def hotfix_test_evidence_missing(worker_result, tag: str) -> str:
    """Grund, warum ein Hotfix-Test nicht verbucht wird ("" = Nachweis vorhanden).

    Der Worker nennt nach dem Ausrollen die Images der laufenden Container. Beide müssen genau das Hotfix-Tag
    tragen. Ältere Worker-Routen liefern diese Angabe nicht: Dann gilt der Test als nicht erfolgt.
    """
    images = worker_result.get("deployed_images")
    if not isinstance(images, dict) or not images:
        return (
            "Der Worker hat nicht gemeldet, welches Image auf der Test-Stage läuft. Der Test wird nicht verbucht, "
            "Prod bleibt gesperrt. Bitte die Worker-Routen aktualisieren (scripts/install-worker-preview-routes.sh)."
        )
    wrong = {role: ref for role, ref in images.items() if not str(ref or "").endswith(f":{tag}")}
    if wrong:
        found = ", ".join(f"{role}: {ref or 'kein Container'}" for role, ref in sorted(wrong.items()))
        return (
            f"Auf der Test-Stage läuft nicht das Hotfix-Image {tag} ({found}). "
            "Der Test wird nicht verbucht, Prod bleibt gesperrt."
        )
    return ""


def _transitional_hotfix_prod(rel, stage, *, close_tasks: bool = False):
    """Hängt :latest und :prod auf das getestete Hotfix-Image und vermerkt den Stand am Release (ohne Digest-Nachweis)."""
    tag = hotfix_image_tag(rel)
    outcome = cicd.promote_staging_on_worker(source_tag=tag)
    if not outcome.get("success"):
        return False, outcome.get("message") or "Promotion fehlgeschlagen."
    closed_note = _record_transitional_prod(
        rel, stage, tag, _latest_hotfix_build_commit(rel), close_tasks=close_tasks,
    )
    return True, " ".join(p for p in (outcome.get("message", ""), TRANSITIONAL_PROD_NOTE, closed_note) if p).strip()


PROD_VIA_RELEASE = (
    "Prod geht über ein Release: Releaseplan öffnen, das Release wählen und dort „Nach {stage} promoten“. "
    "So vermerkt KIKokon, welches Release mit welchem Commit auf Prod läuft – darauf baut der Hotfix-Weg auf."
)


def _transitional_prod_promote(stage):
    """TW-175: Der Stage-Knopf promotet nicht mehr selbst; er verweist aufs Release."""
    reason = transitional_prod_block_reason(stage)
    if reason:
        raise cicd.DeployConfigurationError(reason)
    raise cicd.DeployConfigurationError(PROD_VIA_RELEASE.format(stage=stage.name))


def transitional_main_prod_block_reason(rel, stage):
    """Übergangsweg für ein Release von main nach Prod (None = erlaubt), solange kein Deploy-Ziel eingerichtet ist.

    Gehoben wird das Commit-Tag des letzten grünen Builds von main. Dieser Stand läuft auch auf der
    Test-Stage, weil die CI sie nach jedem grünen Build auf main selbst aktualisiert.
    """
    missing_target = "Für Prod fehlt ein konfigurierter Deploy mit Bestätigung des Image-Stands."
    if is_hotfix(rel) or (rel.target_branch or "main") != "main":
        return missing_target
    if stage.stage_type != "production" or not is_self_application(stage.project, stage.application):
        return missing_target  # Übergangsweg nur für die eigene Prod-Stage von KIKokon
    if not is_self_application(rel.project, rel.application):
        return missing_target
    reason = transitional_prod_block_reason(stage, branch="main")
    if reason:
        return reason
    if dummy_blocked := prod_dummy_block_reason(stage, active_dummy_switches=active_switches_for_release(rel)):
        return dummy_blocked
    if not promoted_commit(rel):
        return "Es gibt noch keinen grünen Build auf main, der nach Prod gehen könnte."
    return None


def _record_transitional_prod(rel, stage, image: str, commit: str, *, close_tasks: bool = False) -> str:
    """Vermerkt einen Prod-Rollout über den Übergangsweg: Release, Commit und Zeitpunkt (ohne Digest-Nachweis)."""
    now = timezone.now()
    closed_note = ""
    worker_update = initial_worker_update(rel, commit, keep_reason=", weil Hotfix" if is_hotfix(rel) else "")
    with transaction.atomic():
        deployment = ReleaseStageDeployment.objects.create(
            release=rel, stage=stage, stage_role="PROD", status=ReleaseStageDeployment.Status.UNVERIFIED,
            deployed_image=image[:255], deployed_at=now, close_tasks=close_tasks,
            covered_task_ids=merged_task_ids_for_release(rel), worker_update=worker_update,
        )
        ProjectStage.objects.filter(pk=stage.pk).update(current_release_version=rel.version, deployed_image=image[:255])
        ProjectRelease.objects.filter(pk=rel.pk).update(
            status="DEPLOYED_PROD", deployed_prod_at=now, updated_at=now, prod_commit_sha=(commit or "").lower(),
        )
        if close_tasks:
            closed_count, skipped = close_release_tasks(rel, now)
            closed_note = format_tasks_closed_note(closed_count, skipped)
        else:
            mark_release_tasks_done(rel, now, is_prod=True)
    rel.refresh_from_db(fields=["status", "deployed_prod_at", "prod_commit_sha"])
    capture_on_promote(rel.pk)
    worker_note = request_worker_update(deployment)
    return " ".join(p for p in (closed_note, worker_note) if p)


def _transitional_main_prod(rel, stage, *, close_tasks: bool = False):
    """Promotet das Commit-Tag des grünen main-Builds nach :latest und :prod."""
    commit = promoted_commit(rel)
    if not commit:
        return False, "Es gibt keinen grünen Build auf main für diesen Promote."
    outcome = cicd.promote_staging_on_worker(source_tag=commit)
    if not outcome.get("success"):
        return False, outcome.get("message") or "Promotion fehlgeschlagen."
    # Sofort vermerken: Watchtower startet das Backend kurz danach neu
    closed_note = _record_transitional_prod(rel, stage, f"staging@{commit[:12]}", commit, close_tasks=close_tasks)
    return True, " ".join(p for p in (outcome.get("message", ""), TRANSITIONAL_PROD_NOTE, closed_note) if p).strip()


def execute_stage_deploy(stage):
    """Direkte Deploys nur auf freigegebene Testziele – und übergangsweise auf die eigene Prod-Stage ohne Deploy-Ziel."""
    try:
        if not stage.is_active:
            raise cicd.DeployConfigurationError(INACTIVE_STAGE_REASON)
        if getattr(stage, "deploy_kind", "docker") == "apex":
            # TW-177: APEX-Stages spielen asynchron über den Worker ein (grüner main-Stand)
            from .services_apex import start_test_deploy

            result = start_test_deploy(stage)
        elif getattr(stage, "deploy_kind", "docker") == "container":
            # TW-205: Container-Stages rollen per Digest über SSH aus (Docker/Rootless Podman)
            from .services_container import start_test_deploy as start_container_test_deploy

            result = start_container_test_deploy(stage)
        elif stage.role == "PROD":
            result = _transitional_prod_promote(stage)
            note_self_promote(stage.project, stage.application, bool(result.get("success")))
        else:
            trigger = _legacy_test_trigger(stage, stage.project, stage.application)
            result = trigger()
    except cicd.DeployConfigurationError as exc:
        result = {"success": False, "message": str(exc)}
    return StageDeployOut(
        success=bool(result.get("success")),
        message=f"Stage '{stage.name}': {result.get('message', '')}",
        stage_name=stage.name,
        project_name=stage.owner_name,
    )


def _deployment_target(stage):
    try:
        targets = json.loads(settings.RELEASE_DEPLOY_TARGETS)
    except (TypeError, ValueError) as exc:
        raise cicd.DeployConfigurationError("Ungültige RELEASE_DEPLOY_TARGETS.") from exc
    if not isinstance(targets, dict):
        raise cicd.DeployConfigurationError("Ungültige RELEASE_DEPLOY_TARGETS.")
    target = targets.get(str(stage.pk))
    if target is None:
        return None
    if (
        not isinstance(target, dict) or target.get("role") != stage.role
        or not isinstance(target.get("url"), str) or not isinstance(target.get("images"), dict)
        or not target["images"] or not isinstance(target.get("platform", ""), str)
    ):
        raise cicd.DeployConfigurationError("Ungültige oder unvollständige Release-Deploy-Konfiguration der Stage.")
    cicd.validate_deploy_url(target["url"])
    if not settings.RELEASE_DEPLOY_TOKEN:
        raise cicd.DeployConfigurationError("Kein RELEASE_DEPLOY_TOKEN für den Release-Deploy konfiguriert.")
    return target


def _assignment(deployment):
    return {
        "deployment_id": str(deployment.pk),
        "release_id": str(deployment.release_id),
        "stage_id": str(deployment.stage_id),
        "role": deployment.stage_role,
    }


def _deploy_auth():
    return {"Authorization": f"Bearer {settings.RELEASE_DEPLOY_TOKEN}"}


def _matches_evidence(result, deployment, image_field):
    refs = deployment.image_refs
    return (
        isinstance(result, dict)
        and all(result.get(field) == value for field, value in _assignment(deployment).items())
        and isinstance(refs, dict) and bool(refs)
        and all(
            isinstance(ref, str) and ref.count("@") == 1 and ref.split("@")[0]
            and DIGEST.fullmatch(ref.split("@")[1])
            for ref in refs.values()
        )
        and result.get(image_field) == refs
    )


def _trigger_and_confirm(url, deployment):
    """Return None while the deployment outcome is pending or unknown."""
    try:
        response = requests.post(
            url,
            json={**_assignment(deployment), "images": deployment.image_refs},
            headers=_deploy_auth(),
            timeout=(5, 45),
            allow_redirects=False,
        )
        if response.status_code == 409 or response.status_code >= 500:
            return None
        if response.status_code != 200:
            return False
        result = response.json()
    except (requests.RequestException, ValueError):
        return None

    if _matches_evidence(result, deployment, "images") and result.get("status") == "PENDING":
        return None
    return _matches_evidence(result, deployment, "deployed_images") and result.get("status") == "SUCCEEDED"


def _lock_stage(stage):
    # A write lock serializes attempts and confirmations on SQLite as well as PostgreSQL.
    return ProjectStage.objects.filter(pk=stage.pk, role=stage.role).update(
        current_release_version=F("current_release_version"),
    )


def _get_or_create_attempt(rel, stage, **fields):
    with transaction.atomic():
        if not _lock_stage(stage):
            raise cicd.DeployConfigurationError("Die Stage oder ihre Rolle hat sich geändert.")
        attempts = ReleaseStageDeployment.objects.filter(stage=stage)
        if stage.role == "PROD":
            latest = attempts.order_by("-pk").first()
            if latest and latest.stage_role == "PROD" and latest.status == ReleaseStageDeployment.Status.PENDING:
                if latest.release_id == rel.pk and all(
                    getattr(latest, name) == value for name, value in fields.items() if name != "worker_update"
                ):
                    if not latest.worker_update and fields.get("worker_update"):
                        latest.worker_update = fields["worker_update"]
                        latest.save(update_fields=["worker_update"])
                    return latest, False
                raise cicd.DeployConfigurationError(
                    f"Auf dieser Stage wartet bereits Prod-Deploy-Versuch {latest.pk} auf einen Digest-Nachweis."
                )
        return attempts.create(release=rel, stage=stage, stage_role=stage.role, **fields), True


def _superseded(deployment):
    return ReleaseStageDeployment.objects.filter(stage_id=deployment.stage_id, pk__gt=deployment.pk).exists()


def _record_confirmation(rel, stage, deployment, *, notes=None):
    now = timezone.now()
    is_prod = stage.role == "PROD"
    # The display field supports older clients with one Image. The full component map is authoritative.
    image_refs = deployment.image_refs
    image = next(iter(image_refs.values())) if len(image_refs) == 1 else ""
    if len(image) > 255:
        image = ""
    worker_update = deployment.worker_update or {}
    commit = (worker_update.get("commit") or promoted_commit(rel)) if is_prod else ""
    if is_prod and not worker_update.get("state") and (is_hotfix(rel) or (rel.target_branch or "main") == "main"):
        worker_update = initial_worker_update(rel, commit, keep_reason=", weil Hotfix" if is_hotfix(rel) else "")
    with transaction.atomic():
        if not _lock_stage(stage) or _superseded(deployment):
            return False
        attempt = ReleaseStageDeployment.objects.filter(
            pk=deployment.pk, release=rel, stage=stage, stage_role=stage.role,
            image_refs=deployment.image_refs, deploy_url=deployment.deploy_url,
            mark_tasks_done=deployment.mark_tasks_done,
            close_tasks=deployment.close_tasks,
        )
        if not attempt.filter(status=ReleaseStageDeployment.Status.PENDING).update(
            status=ReleaseStageDeployment.Status.CONFIRMED, deployed_image=image, deployed_at=now, worker_update=worker_update,
        ):
            return attempt.filter(status=ReleaseStageDeployment.Status.CONFIRMED).exists()
        stage.current_release_version = rel.version
        stage.deployed_image = image
        stage.save(update_fields=["current_release_version", "deployed_image", "updated_at"])
        release = ProjectRelease.objects.filter(pk=rel.pk)
        if is_prod:
            release.update(status="DEPLOYED_PROD", deployed_prod_at=now, updated_at=now)
            if commit:
                release.update(prod_commit_sha=commit)
        else:
            release.update(deployed_test_at=now, updated_at=now)
            release.exclude(status="DEPLOYED_PROD").update(status="DEPLOYED_TEST")

        if is_prod and deployment.close_tasks:
            closed_count, skipped = close_release_tasks(rel, now)
            if notes is not None:
                note = format_tasks_closed_note(closed_count, skipped)
                if note:
                    notes.append(note)
        elif deployment.mark_tasks_done or is_prod:
            mark_release_tasks_done(rel, now, is_prod=is_prod)
        rel.refresh_from_db(fields=["status", "deployed_prod_at", "deployed_test_at", "prod_commit_sha"])
    if is_prod:
        capture_on_promote(rel.pk)
        note_self_promote(rel.project, rel.application, True, commit)
    deployment.worker_update = worker_update
    worker_note = request_worker_update(deployment)
    if notes is not None and worker_note:
        notes.append(worker_note)
    return True


def note_self_promote(project, application, ok: bool, commit: str = "") -> None:
    """Promote von KIKokon selbst: Nur nach einem Erfolg schlägt die Wartung ihr Ende vor (TW-826)."""
    if not is_self_application(project, application):
        return
    from apps.ai_assistant import maintenance

    promote = maintenance.Maintenance.Promote
    maintenance.note_promote(promote.STARTED if ok else promote.FAILED, commit)


def _start_backmerge(rel) -> str:
    from .services_backmerge import after_hotfix_prod

    rel.refresh_from_db()
    return after_hotfix_prod(rel)


def reset_test_stage_after_hotfix(rel) -> str:
    """Hat ein Hotfix die normale Test-Stage benutzt, bekommt sie nach dem Prod-Deploy wieder den Stand von main.

    Eine eigene Hotfix-Stage bleibt, wie sie ist. Rückgabe: Hinweis für die Meldung ("" = nichts zu tun).
    """
    if not is_hotfix(rel):
        return ""
    used = (
        rel.stage_deployments.filter(stage_role="TEST", stage__is_active=True)
        .exclude(deployed_image="")
        .select_related("stage__project", "stage__application")
    )
    stages = {d.stage_id: d.stage for d in used if _is_shared_test_stage(d.stage, d.stage.project, d.stage.application)}
    if not stages:
        return ""
    notes = []
    for stage in stages.values():
        try:
            outcome = cicd.deploy_staging_on_worker()
        except Exception as exc:  # der Prod-Deploy ist durch; das Zurücksetzen darf ihn nicht kippen
            outcome = {"success": False, "message": str(exc)}
        if outcome.get("success"):
            ProjectStage.objects.filter(pk=stage.pk).update(current_release_version="", deployed_image="")
            notes.append(f"Test-Stage '{stage.name}' wieder auf dem Stand von main.")
        else:
            notes.append(
                f"Test-Stage '{stage.name}' ließ sich nicht auf main zurücksetzen ({outcome.get('message', '')}). "
                "Bitte dort erneut „Deploy“ ausführen."
            )
    return " ".join(notes)


def promoted_commit(rel) -> str:
    """Commit, der mit diesem Promote auf Prod geht: der letzte grüne Build des Zielbranchs (leer = unbekannt)."""
    build = cicd.builds_for_target(rel.project, rel.application).filter(
        branch=rel.target_branch or "main", status="SUCCESS",
    ).first()
    return (build.commit_sha or "").lower() if build else ""


def reconcile_release_deployment(deployment, *, notes=None):
    status = ReleaseStageDeployment.Status
    if deployment.status == status.CONFIRMED:
        return status.CONFIRMED
    if deployment.status != status.PENDING or _superseded(deployment):
        raise cicd.DeployConfigurationError("Der Deploy-Versuch ist nicht ausstehend oder wurde überholt.")

    stage = deployment.stage
    if blocked := release_stage_target_block_reason(deployment.release, stage):
        raise cicd.DeployConfigurationError(blocked)
    target = _deployment_target(stage)
    if (
        target is None or deployment.stage_role != stage.role
        or not deployment.deploy_url or target["url"] != deployment.deploy_url
    ):
        raise cicd.DeployConfigurationError("Das gespeicherte Deploy-Ziel stimmt nicht mit der Stage-Konfiguration überein.")

    url = urlsplit(deployment.deploy_url)
    status_url = cicd.validate_deploy_url(urlunsplit(url._replace(path=f"{url.path.rstrip('/')}/{deployment.pk}")))
    try:
        response = requests.get(status_url, headers=_deploy_auth(), timeout=(5, 45), allow_redirects=False)
    except requests.RequestException as exc:
        raise cicd.DeployConfigurationError("Der Deploy-Status konnte nicht gelesen werden.") from exc
    if response.status_code != 200:
        raise cicd.DeployConfigurationError(f"Der Deploy-Dienst meldet HTTP {response.status_code}.")
    try:
        result = response.json()
    except ValueError as exc:
        raise cicd.DeployConfigurationError("Der Deploy-Dienst lieferte keinen lesbaren Status.") from exc

    if isinstance(result, dict) and result.get("status") == "PENDING" and _matches_evidence(result, deployment, "images"):
        return status.PENDING
    if _matches_evidence(result, deployment, "deployed_images") and result.get("status") == "SUCCEEDED":
        if _record_confirmation(deployment.release, stage, deployment, notes=notes):
            return status.CONFIRMED
        raise cicd.DeployConfigurationError("Der Deploy-Versuch wurde überholt oder geändert.")
    raise cicd.DeployConfigurationError("Der Deploy-Status enthält keinen passenden vollständigen Digest-Nachweis.")


def _prod_block_message(rel):
    blocked = list(rel.tasks.filter(~RELEASE_READY | OPEN_PR)[:3])
    if not blocked:
        # Offene Rückführung eines Hotfix: main darf erst wieder auf Prod, wenn die Korrektur dort angekommen ist
        from .services_backmerge import prod_block_message

        return prod_block_message(rel)
    preview = ", ".join(
        f"{('TW-' + str(task.task_number)) if task.task_number else task.title[:30]} [{task.status}]"
        for task in blocked
    )
    return f"Prod-Release-Gate blockiert: Tasks sind noch nicht gemergt oder freigegeben ({preview})."


def _has_confirmed_test(rel, source_refs):
    candidates = rel.stage_deployments.filter(
        stage_role="TEST", stage__role="TEST", stage__dummy_mode=ProjectStage.DummyMode.OFF,
        status=ReleaseStageDeployment.Status.CONFIRMED, stage_id__in=target_stage_ids(rel),
    )
    for dep_id, previous_sources, image_refs in candidates.values_list("pk", "source_image_refs", "image_refs").iterator():
        if previous_sources != source_refs or not isinstance(image_refs, dict) or image_refs.keys() != source_refs.keys():
            continue
        if deployment_has_active_switches(rel, dep_id, image_refs):
            continue
        for component, source in source_refs.items():
            ref = image_refs[component]
            if not isinstance(ref, str):
                break
            repository, _, digest = ref.partition("@")
            if repository != source.split("@", 1)[0] or not DIGEST.fullmatch(digest):
                break
        else:
            return True
    return False


def deploy_release(rel, stage, mark_tasks_done=False, close_tasks=False):
    """Rollt ein Release aus und übernimmt ausschließlich bestätigte Deployments in den Status."""
    is_prod = stage.role == "PROD"
    should_close = bool(close_tasks) and is_prod

    def result(success, message, outcome=None):
        return ReleaseDeployOut(
            success=success, message=message, release_version=rel.version, release_status=rel.status, stage_name=stage.name,
            outcome=outcome or ("CONFIRMED" if success else "FAILED"),
        )

    if not stage.is_active:
        return result(False, INACTIVE_STAGE_REASON)
    if blocked := release_stage_target_block_reason(rel, stage):
        return result(False, blocked)
    if stage.role not in ("TEST", "PROD"):
        return result(False, "Unbekannte Stage-Rolle.")
    if is_prod and (dummy_blocked := prod_dummy_block_reason(stage)):
        return result(False, dummy_blocked)
    if is_prod and (blocked := _prod_block_message(rel)):
        return result(False, blocked)
    if getattr(stage, "deploy_kind", "docker") == "apex":
        # TW-177: APEX-Release asynchron über den Worker; Nachweis per zurückgelesener App-Version
        from .services_apex import release_deploy

        outcome = release_deploy(rel, stage, mark_tasks_done, close_tasks=should_close)
        return result(outcome["success"], outcome["message"], outcome=outcome["outcome"])
    if getattr(stage, "deploy_kind", "docker") == "container":
        # TW-205: Prod nur mit exakt dem auf Test grün geprüften Digest (Health + Smoke-Test)
        from .services_container import release_deploy as container_release_deploy

        outcome = container_release_deploy(rel, stage, mark_tasks_done, close_tasks=should_close)
        return result(outcome["success"], outcome["message"], outcome=outcome["outcome"])

    try:
        target = _deployment_target(stage)
        if target is None:
            if is_prod and not is_hotfix(rel):
                # Übergangsweg für ein Release von main (TW-175): :staging nach Prod, Release vermerken
                blocked = transitional_main_prod_block_reason(rel, stage)
                if blocked:
                    return result(False, blocked)
                done, message = _transitional_main_prod(rel, stage, close_tasks=should_close)
                if not done:
                    return result(False, message)
                return result(
                    True,
                    f"Release {rel.version} auf Stage '{stage.name}' (Commit {rel.prod_commit_sha[:7]}): {message}",
                    outcome="UNVERIFIED",
                )
            if is_prod:
                # Übergangsweg: ein getestetes Hotfix-Image, solange kein Deploy-Ziel eingerichtet ist
                blocked = transitional_hotfix_prod_block_reason(rel, stage)
                if blocked:
                    return result(False, blocked)
                done, message = _transitional_hotfix_prod(rel, stage, close_tasks=should_close)
                if not done:
                    return result(False, message)
                message = f"Hotfix {rel.version} auf Stage '{stage.name}': {message}"
                _mark_aftercare(rel, "RUNNING")
                return result(True, " ".join(p for p in (message, run_hotfix_aftercare(rel)) if p))
            project, application = rel.project or stage.project, rel.application or stage.application
            trigger = _legacy_test_trigger(stage, project, application, release=rel)
            check_staging = uses_staging_revision_check(rel, stage, project, application)
            attempt = None
            done_count = 0
            if not check_staging:
                attempt, _ = _get_or_create_attempt(
                    rel, stage, status=ReleaseStageDeployment.Status.UNVERIFIED,
                    covered_task_ids=merged_task_ids_for_release(rel),
                )
            legacy_result = trigger()
            if check_staging:
                if not legacy_result.get("success"):
                    return result(False, f"{legacy_result.get('message', '')} Testdeploy fehlgeschlagen.".strip())
                feedback, covered_task_ids = staging_build_check(rel, legacy_result.get("deployed_revisions"))
                if feedback:
                    outcome, message = feedback
                    return result(False, message, outcome=outcome)
                with transaction.atomic():
                    attempt, _ = _get_or_create_attempt(
                        rel, stage, status=ReleaseStageDeployment.Status.UNVERIFIED,
                        mark_tasks_done=mark_tasks_done, covered_task_ids=covered_task_ids,
                    )
                    if mark_tasks_done:
                        done_count = mark_release_tasks_done(rel, timezone.now(), is_prod=False)
            if is_hotfix(rel) and legacy_result.get("success"):
                tag = trigger.keywords.get("image_tag", "")
                missing = hotfix_test_evidence_missing(legacy_result, tag)
                if missing:
                    # Nicht verbuchen: Sonst gäbe „Test vor Prod“ ein Image frei, das nie auf der Test-Stage lief
                    return result(False, f"{legacy_result.get('message', '')} {missing}".strip())
                # Merken, welches Hotfix-Image auf der Test-Stage lief (vom Worker an den Containern belegt)
                ReleaseStageDeployment.objects.filter(pk=attempt.pk).update(
                    deployed_image=tag[:255], deployed_at=timezone.now()
                )
            if not legacy_result.get("success"):
                return result(False, f"{legacy_result.get('message', '')} Testdeploy {attempt.pk} fehlgeschlagen.".strip())
            # Ausgerollt, aber ohne Digest-Nachweis: kein Fehler, nur kein bestätigter Stand (TW-174: ⚠ statt ❌)
            done_note = format_tasks_done_note(done_count)
            message = (
                f"{legacy_result.get('message', '')} "
                f"Ausgerollt ohne Digest-Nachweis: kein bestätigter Image-Stand für Testdeploy {attempt.pk}."
            ).strip()
            if done_note:
                message = f"{message} {done_note}"
            return result(False, message, outcome="UNVERIFIED")
        sources = target["images"]
        worker_update = {}
        if is_self_application(rel.project, rel.application) and not is_hotfix(rel) and (rel.target_branch or "main") == "main":
            commit = promoted_commit(rel)
            if commit:
                # Die eigene CI veröffentlicht dieselben Images auch mit unveränderlichem Commit-Tag.
                sources = {component: f"{source.rsplit(':', 1)[0]}:{commit}" if isinstance(source, str) and source.endswith(":staging") else source
                           for component, source in sources.items()}
                if is_prod:
                    worker_update = {"commit": commit}
        source_refs, image_refs = resolve_release_images(sources, target.get("platform", ""))
    except cicd.DeployConfigurationError as exc:
        return result(False, str(exc))

    if is_prod:
        if not _has_confirmed_test(rel, source_refs):
            return result(False, "Für dieses Release fehlt ein bestätigtes Test-Deployment mit identischen Image-Quellen.")
        if blocked := _prod_block_message(rel):
            return result(False, blocked)

    try:
        deployment, created = _get_or_create_attempt(
            rel, stage, source_image_refs=source_refs, image_refs=image_refs, deploy_url=target["url"],
            mark_tasks_done=mark_tasks_done, close_tasks=should_close, status=ReleaseStageDeployment.Status.PENDING,
            covered_task_ids=merged_task_ids_for_release(rel), worker_update=worker_update,
        )
        if not created:
            reconcile_notes = []
            status = reconcile_release_deployment(deployment, notes=reconcile_notes)
            if status == ReleaseStageDeployment.Status.PENDING:
                return result(False, f"Deploy-Versuch {deployment.pk} wartet auf einen Digest-Nachweis.")
            rel.refresh_from_db(fields=["status"])
            msg = f"Release {rel.version} auf Stage '{stage.name}' ausgerollt und bestätigt."
            if reconcile_notes:
                msg = " ".join([msg, *reconcile_notes])
            return result(True, msg)
    except cicd.DeployConfigurationError as exc:
        return result(False, str(exc))
    confirmed = _trigger_and_confirm(target["url"], deployment)
    if confirmed is None:
        return result(False, f"Deploy-Versuch {deployment.pk} wartet auf einen Digest-Nachweis.")
    if not confirmed:
        ReleaseStageDeployment.objects.filter(pk=deployment.pk, status=ReleaseStageDeployment.Status.PENDING).update(
            status=ReleaseStageDeployment.Status.UNVERIFIED,
        )
        return result(False, "Der Deploy-Dienst hat den erfolgreichen Rollout der vorgesehenen Image-Digests nicht bestätigt.")

    close_notes = []
    if not _record_confirmation(rel, stage, deployment, notes=close_notes):
        return result(False, f"Deploy-Versuch {deployment.pk} wurde überholt oder geändert.")
    message = f"Release {rel.version} auf Stage '{stage.name}' ausgerollt und bestätigt."
    if is_prod:
        if is_hotfix(rel):
            _mark_aftercare(rel, "RUNNING")
            message = " ".join(p for p in (message, *close_notes, run_hotfix_aftercare(rel)) if p)
        else:
            message = " ".join(p for p in (message, *close_notes, reset_test_stage_after_hotfix(rel), _start_backmerge(rel)) if p)
    return result(True, message)
