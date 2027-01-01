"""TW-177: APEX-Aufträge an den Worker – immer im Hintergrund, nie im HTTP-Request.

Ablauf: `start()` legt einen `ApexJob` (RUNNING) an und startet `run_job()` in einem Daemon-Thread
(erst nach dem Commit). `run_job()` weckt bei Bedarf den Worker, holt die Zugangsdaten entschlüsselt
(nur für diesen einen Aufruf) und ruft die Worker-Route. Ergebnis: DONE/FAILED mit Meldung und Ausgabe.
Verwaiste RUNNING-Aufträge (Neustart des Backends) gelten nach `STALE_MINUTES` als fehlgeschlagen.
"""
import logging
import re
from datetime import timedelta
from typing import Any, Callable, Dict, Optional

import requests
from django.conf import settings
from django.utils import timezone

from config.outbound_http import CredentialedRequestError, credentialed_request

from . import apex, secret_box
from .dummy_stage import effective_dummy_mode, extract_active_dummy_switches, prod_dummy_block_reason
from .models import ProjectStage
from .models_apex import ApexJob
from .services_release_deploy import INACTIVE_STAGE_REASON, target_stage_ids

logger = logging.getLogger(__name__)

STALE_MINUTES = 45
OUTPUT_MAX_CHARS = 20000
ROUTES = {"PING": "/apex/ping", "VALIDATE": "/apex/validate", "IMPORT": "/apex/import", "EXPORT": "/apex/export",
          "DBSCRIPTS": "/apex/dbscripts", "PREPARE": "/apex/prepare-schema", "SMOKE": "/apex/smoke"}
WRITE_KINDS = ("IMPORT", "DBSCRIPTS", "PREPARE")
HTTP_TIMEOUT = {"PING": 240, "VALIDATE": 300, "IMPORT": 1500, "EXPORT": 1500, "DBSCRIPTS": 1500, "PREPARE": 300, "SMOKE": 900}
DB_DIR = "db"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class ApexJobError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def run_in_background(fn: Callable, *args) -> None:
    """Daemon-Thread mit eigener DB-Verbindung, erst nach dem Commit (in Tests gepatcht)."""
    import threading

    from django.db import close_old_connections, transaction

    def _wrapped():
        try:
            fn(*args)
        finally:
            close_old_connections()

    transaction.on_commit(lambda: threading.Thread(target=_wrapped, daemon=True).start())


def stale_jobs(now):
    return ApexJob.objects.filter(status="RUNNING", created_at__lt=now - timedelta(minutes=STALE_MINUTES))


def expire_stale() -> int:
    return stale_jobs(timezone.now()).update(
        status="FAILED", finished_at=timezone.now(),
        message="Abgebrochen: keine Rückmeldung (Backend neu gestartet oder Worker nicht erreichbar).",
    )


def serialize(job: Optional[ApexJob]) -> Optional[Dict[str, Any]]:
    if job is None:
        return None
    return {
        "id": job.id, "stage_id": job.stage_id, "kind": job.kind, "status": job.status,
        "commit_sha": job.commit_sha, "message": job.message, "output": job.output,
        "result": job.result or {}, "triggered_by": job.triggered_by,
        "created_at": job.created_at, "finished_at": job.finished_at,
    }


def latest_jobs(stage: ProjectStage) -> Dict[str, Any]:
    expire_stale()
    out = {}
    for kind, _ in ApexJob.KIND_CHOICES:
        out[kind.lower()] = serialize(stage.apex_jobs.filter(kind=kind).order_by("-created_at").first())
    return out


def repo_of(stage: ProjectStage):
    from .models_applications import resolve_repo

    return resolve_repo(project=stage.project, application=stage.application)


def start(stage: ProjectStage, kind: str, *, commit: str = "", actor: str = "", params: Optional[Dict[str, Any]] = None,
          release=None, deployment=None) -> ApexJob:
    """Legt einen Auftrag an und startet ihn im Hintergrund. Wirft ApexJobError mit Klartext."""
    if kind not in ROUTES:
        raise ApexJobError("Unbekannter APEX-Auftrag.", 400)
    if kind in WRITE_KINDS and not stage.is_active:
        raise ApexJobError(INACTIVE_STAGE_REASON)
    if stage.deploy_kind != "apex":
        raise ApexJobError(f"Stage „{stage.name}“ ist keine APEX-Stage.", 400)
    expire_stale()
    if stage.apex_jobs.filter(status="RUNNING").exists():
        raise ApexJobError("Für diese Stage läuft schon ein APEX-Auftrag. Bitte warten.")
    if kind != "VALIDATE":
        if not secret_box.key_configured():
            raise ApexJobError(secret_box.MISSING_KEY_MESSAGE)
        missing = [m for m in apex.missing_settings(stage) if kind not in ("PING", "DBSCRIPTS", "PREPARE") or m != "App-ID"]
        if missing:
            raise ApexJobError("An der Stage fehlt noch: " + ", ".join(missing) + ".", 400)
    if kind == "DBSCRIPTS" and not stage.apex_parsing_schema:
        raise ApexJobError("Für DB-Skripte fehlt an der Stage das Parsing-Schema.", 400)
    if kind == "SMOKE":
        if not (stage.apex_test_user and stage.apex_test_password_enc and stage.target_url):
            raise ApexJobError("Für den Smoke-Test fehlen an der Stage Ziel-URL, Testbenutzer oder Test-Passwort.", 400)
        if not secret_box.key_configured():
            raise ApexJobError(secret_box.MISSING_KEY_MESSAGE)
        job = ApexJob.objects.create(stage=stage, kind=kind, commit_sha=commit or "", triggered_by=(actor or "")[:150],
                                     release=release, deployment=deployment)
        run_in_background(run_job, job.id, params or {})
        return job
    if kind == "PREPARE" and not (stage.apex_workspace and stage.apex_parsing_schema):
        raise ApexJobError("Für „Schema vorbereiten“ fehlen an der Stage Workspace oder Parsing-Schema.", 400)
    if kind in ("VALIDATE", "IMPORT", "EXPORT", "DBSCRIPTS"):
        _, repo_path = repo_of(stage)
        if not repo_path:
            raise ApexJobError("Für die Anwendung/das Projekt ist kein Repo-Pfad (repo_path) auf dem Worker hinterlegt.", 400)
    if kind in ("VALIDATE", "IMPORT", "DBSCRIPTS") and not SHA_RE.match(commit or ""):
        raise ApexJobError("Für Prüfen/Einspielen fehlt ein gültiger Commit.", 400)
    job = ApexJob.objects.create(stage=stage, kind=kind, commit_sha=commit or "", triggered_by=(actor or "")[:150],
                                 release=release, deployment=deployment)
    run_in_background(run_job, job.id, params or {})
    return job


def _worker_post(route: str, payload: Dict[str, Any], timeout: int, worker=None, *, repo=None) -> Dict[str, Any]:
    from apps.ai_assistant.worker_selection import SpecialWorkerError, special_worker
    from apps.ai_assistant.worker_service import (
        validate_worker_paths, worker_auth_headers, worker_repo_path, worker_target_is_approved,
    )
    from apps.cicd.services import DeployConfigurationError, validate_deploy_url

    def validate(url):
        validate_deploy_url(url)
        if (payload.get("connection") or payload.get("password")) and not worker_target_is_approved(url):
            raise DeployConfigurationError("Worker-Zieladresse für Zugangsdaten nicht bestätigt.")

    try:
        worker, status = special_worker("apex", client=worker, validate=validate)
    except SpecialWorkerError as exc:
        return {"success": False, "message": str(exc)}
    if repo and getattr(worker, "worker", None) and "repo_path" in payload:
        payload["repo_path"] = worker_repo_path(worker.worker, repo=repo)
        validate_worker_paths(worker.worker, payload["repo_path"], status=status)
    auth_headers = worker.auth_headers() if hasattr(worker, "auth_headers") else worker_auth_headers(base_url=worker.base_url)
    resp = requests.post(
        f"{worker.base_url}{route}",
        json=payload,
        headers=auth_headers,
        timeout=timeout,
        allow_redirects=False,
    )
    if resp.status_code == 404:
        return {"success": False, "message": "Der Worker kennt die APEX-Routen noch nicht (Self-Update abwarten)."}
    try:
        data = resp.json()
    except ValueError:
        return {"success": False, "message": f"Worker antwortete mit HTTP {resp.status_code}."}
    if not isinstance(data, dict):
        return {"success": False, "message": "Unerwartete Antwort vom Worker."}
    return data


def build_payload(stage: ProjectStage, kind: str, commit: str, params: Dict[str, Any]) -> Dict[str, Any]:
    if kind == "SMOKE":
        return {
            "base_url": stage.target_url,
            "username": stage.apex_test_user,
            "password": secret_box.decrypt_text(stage.apex_test_password_enc),
            "forbid_dummy": effective_dummy_mode(stage) == ProjectStage.DummyMode.OFF,
        }
    payload: Dict[str, Any] = {"source_dir": stage.apex_source_dir or "apex"}
    if kind != "PING":
        _, payload["repo_path"] = repo_of(stage)
    if kind in ("VALIDATE", "IMPORT", "DBSCRIPTS"):
        payload["commit"] = commit
    if kind == "DBSCRIPTS":
        payload.update(parsing_schema=stage.apex_parsing_schema, db_dir=DB_DIR)
    if kind == "PREPARE":
        payload.update(workspace=stage.apex_workspace, parsing_schema=stage.apex_parsing_schema)
    if kind in ("IMPORT", "EXPORT"):
        payload.update(app_id=stage.apex_app_id, workspace=stage.apex_workspace, parsing_schema=stage.apex_parsing_schema)
    if kind == "IMPORT" and stage.apex_workspace:
        from .services_apex_preview import build_option_policy

        payload.update(build_option_policy(stage))
    if kind != "VALIDATE":
        payload["connection"] = apex.connection_payload(stage)
    for key in ("version", "branch", "base", "commit_message"):
        if params.get(key):
            payload[key] = params[key]
    return payload


def run_job(job_id, params: Optional[Dict[str, Any]] = None, worker=None) -> ApexJob:
    params = params or {}
    job = ApexJob.objects.select_related("stage", "stage__project", "stage__application", "release", "deployment").get(id=job_id)
    stage = job.stage
    if job.kind in WRITE_KINDS and not stage.is_active:
        on_failure(job)
        return _finish(job, "FAILED", INACTIVE_STAGE_REASON, "", {}, report_feedback=False)
    try:
        if job.kind == "IMPORT":
            if worker is None:
                from apps.ai_assistant.worker_selection import special_worker
                from apps.cicd.services import validate_deploy_url

                worker, _ = special_worker("apex", validate=validate_deploy_url)
            check = _worker_post(ROUTES["VALIDATE"], build_payload(stage, "VALIDATE", job.commit_sha, {}),
                                 HTTP_TIMEOUT["VALIDATE"], worker, repo=repo_of(stage))
            if not check.get("success"):
                on_failure(job)
                return _finish(job, "FAILED", "Vor dem Einspielen: " + str(check.get("message") or "apex validate fehlgeschlagen."),
                               str(check.get("output") or ""), {"validate": False})
            if stage.apex_parsing_schema:
                # Neue DB-Skripte (db/NN_*.sql) desselben Commits vor der App, damit Seiten ihre Tabellen vorfinden
                scripts = _worker_post(ROUTES["DBSCRIPTS"], build_payload(stage, "DBSCRIPTS", job.commit_sha, {}),
                                       HTTP_TIMEOUT["DBSCRIPTS"], worker, repo=repo_of(stage))
                if not scripts.get("success"):
                    on_failure(job)
                    return _finish(job, "FAILED", "DB-Skripte: " + str(scripts.get("message") or "fehlgeschlagen."),
                                   str(scripts.get("output") or ""), {"dbscripts": {k: scripts.get(k) for k in ("applied", "failed")}})
                params = {**params, "_dbscripts_applied": scripts.get("applied") or []}
        result = _worker_post(ROUTES[job.kind], build_payload(stage, job.kind, job.commit_sha, params),
                              HTTP_TIMEOUT[job.kind], worker, repo=repo_of(stage))
    except (secret_box.SecretDecryptError, secret_box.SecretsKeyMissing, ValueError) as exc:
        on_failure(job)
        return _finish(job, "FAILED", str(exc), "", {})
    except Exception as exc:  # Netzwerk, Timeout …
        logger.warning("APEX-Auftrag %s fehlgeschlagen: %s", job.id, type(exc).__name__)
        on_failure(job)
        return _finish(job, "FAILED", f"Worker-Aufruf fehlgeschlagen: {type(exc).__name__}", "", {})
    output = str(result.pop("output", "") or "")
    if params.get("_dbscripts_applied"):
        result["dbscripts_applied"] = params["_dbscripts_applied"]
    status = "DONE" if result.get("success") else "FAILED"
    message = str(result.get("message") or "")
    if job.kind == "SMOKE" and effective_dummy_mode(stage) == ProjectStage.DummyMode.OFF:
        switches = extract_active_dummy_switches(result)
        if switches and status == "DONE":
            status = "FAILED"
            message = f"Smoke-Test meldet aktive Klick-Dummy-Schalter ({', '.join(switches)})."
    job = _finish(job, status, message, output, result)
    if status == "DONE":
        try:
            on_success(job)
        except Exception as exc:  # Nachbearbeitung (Release-Nachweis, PR) darf den Auftrag nicht verlieren
            logger.exception("Nachbearbeitung des APEX-Auftrags %s fehlgeschlagen", job.id)
            job.message = f"{job.message} Nachbearbeitung fehlgeschlagen: {exc}"[:2000]
            job.save(update_fields=["message"])
    else:
        on_failure(job)
    return job


def _finish(
    job: ApexJob,
    status: str,
    message: str,
    output: str,
    result: Dict[str, Any],
    *,
    report_feedback: bool = True,
) -> ApexJob:
    job.status = status
    job.message = message[:2000]
    job.output = output[-OUTPUT_MAX_CHARS:]
    job.result = {k: v for k, v in (result or {}).items() if k not in ("connection",)}
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "message", "output", "result", "finished_at"])
    if report_feedback and status == "FAILED" and job.kind in FEEDBACK_KINDS:
        try:
            report_failure_to_tasks(job)
        except Exception:  # Rückmeldung darf den Auftrag nie kippen
            logger.exception("Rückmeldung des APEX-Auftrags %s an Tasks fehlgeschlagen", job.id)
    return job


def on_success(job: ApexJob) -> None:
    """Nach einem erfolgreichen Auftrag: Stage vermerken, Release-Nachweis schreiben bzw. Export-PR anlegen."""
    if job.kind == "IMPORT":
        stage = job.stage
        stage.deployed_image = f"apex:{job.commit_sha[:12]}"
        stage.save(update_fields=["deployed_image", "updated_at"])
        if job.deployment_id:
            record_release_import(job)
        start_smoke_after_import(job)
    elif job.kind == "EXPORT" and (job.result or {}).get("changed"):
        create_export_pr(job)


def on_failure(job: ApexJob) -> None:
    """Ein gescheitertes Release-Einspielen hinterlässt keinen offenen Versuch."""
    if job.kind == "IMPORT" and job.deployment_id:
        from .models import ReleaseStageDeployment

        ReleaseStageDeployment.objects.filter(pk=job.deployment_id, status=ReleaseStageDeployment.Status.PENDING).delete()


# --------------------------------------------------------------------------- Test-Deploy

def green_main_commit(stage: ProjectStage, label: str = "APEX-App") -> str:
    """Kopf von main im Repo der APEX-App – nur, wenn die CI ihn nicht als rot/laufend meldet.

    Ohne CI-Status bleibt `apex validate` vor dem Einspielen das Tor (siehe run_job).
    """
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    git_url, _ = repo_of(stage)
    token = getattr(settings, "FORGEJO_API_TOKEN", "").strip()
    if not token:
        raise ApexJobError("FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.")
    try:
        base, owner, repo = parse_forgejo_repo(git_url)
    except ForgejoSyncError as exc:
        raise ApexJobError(str(exc), 400)
    headers = {"Authorization": f"token {token}"}
    api = f"{base}/api/v1/repos/{owner}/{repo}"
    try:
        branch = credentialed_request(requests.get, f"{api}/branches/main", headers=headers, timeout=10)
        sha = ((branch.json() or {}).get("commit") or {}).get("id", "") if branch.status_code == 200 else ""
        if not SHA_RE.match(sha or ""):
            raise ApexJobError(f"main im Repo der {label} nicht gefunden.")
        status = credentialed_request(requests.get, f"{api}/commits/{sha}/status", headers=headers, timeout=10)
        data = status.json() if status.status_code == 200 else {}
    except CredentialedRequestError as exc:
        raise ApexJobError(str(exc)) from exc
    except (requests.RequestException, ValueError) as exc:
        raise ApexJobError(f"Forgejo nicht erreichbar: {type(exc).__name__}")
    statuses = (data or {}).get("statuses") or []
    state = ((data or {}).get("state") or "").lower()
    if statuses and state != "success":
        label = "rot" if state in ("failure", "error") else "noch nicht fertig"
        raise ApexJobError(f"Die CI für main ({sha[:12]}) ist {label} – erst ein grüner Stand wird eingespielt.")
    return sha


def start_test_deploy(stage: ProjectStage, actor: str = "") -> Dict[str, Any]:
    """Deploy-Knopf einer APEX-TEST-Stage: grünen main-Stand einspielen (asynchron)."""
    try:
        if not stage.is_active:
            raise ApexJobError(INACTIVE_STAGE_REASON)
        if stage.role == "PROD":
            raise ApexJobError("Prod-Stages bekommen einen Stand nur über ein Release (Releaseplan).")
        commit = green_main_commit(stage)
        job = start(stage, "IMPORT", commit=commit, actor=actor)
    except ApexJobError as exc:
        return {"success": False, "message": str(exc)}
    return {"success": True, "message": f"Einspielen von {commit[:12]} gestartet – der Stand erscheint an der Stage.", "job_id": str(job.id)}


# --------------------------------------------------------------------------- Releases (PR 3)

def _release_test_job(rel):
    """Der jüngste erfolgreiche IMPORT-Auftrag für dieses Release auf einer APEX-TEST-Stage (dummy_mode='off')."""
    return (
        ApexJob.objects.filter(
            release=rel,
            kind="IMPORT",
            status="DONE",
            stage__role="TEST",
            stage__deploy_kind="apex",
            stage__dummy_mode=ProjectStage.DummyMode.OFF,
            stage_id__in=target_stage_ids(rel),
        )
        .select_related("deployment")
        .order_by("-finished_at")
        .first()
    )


def _release_test_commit(rel) -> str:
    """Der Commit, der für dieses Release zuletzt erfolgreich auf einer APEX-TEST-Stage (dummy_mode='off') lief."""
    job = _release_test_job(rel)
    return job.commit_sha if job else ""


def release_deploy(
    rel,
    stage: ProjectStage,
    mark_tasks_done: bool = False,
    actor: str = "",
    close_tasks: bool = False,
) -> Dict[str, Any]:
    """Release auf eine APEX-Stage einspielen (asynchron). TEST: grüner main-Stand; PROD: genau der auf TEST gelaufene Commit.

    Vor dem Import setzt der Worker die App-Version auf die Release-Version und liest sie danach aus
    APEX_APPLICATIONS zurück; der Nachweis landet in ReleaseStageDeployment (siehe record_release_import).
    """
    from .models import ReleaseStageDeployment
    from .services_release_deploy import merged_task_ids_for_release

    try:
        if not stage.is_active:
            raise ApexJobError(INACTIVE_STAGE_REASON)
        covered_task_ids = None
        if stage.role == "PROD":
            if dummy_blocked := prod_dummy_block_reason(stage):
                raise ApexJobError(dummy_blocked)
            test_job = _release_test_job(rel)
            commit = test_job.commit_sha if test_job else ""
            if not commit:
                raise ApexJobError(f"Release {rel.version} lief noch auf keiner APEX-Teststage – erst dort einspielen.")
            if smoke := smoke_block_reason(rel, commit):
                raise ApexJobError(smoke)
            if test_job.deployment is not None and test_job.deployment.covered_task_ids is not None:
                covered_task_ids = list(test_job.deployment.covered_task_ids)
        else:
            commit = green_main_commit(stage)
        if covered_task_ids is None:
            covered_task_ids = merged_task_ids_for_release(rel)
        deployment = ReleaseStageDeployment.objects.create(
            release=rel, stage=stage, stage_role=stage.role, status=ReleaseStageDeployment.Status.PENDING,
            deployed_image=f"apex:{commit[:12]}", mark_tasks_done=mark_tasks_done,
            close_tasks=bool(close_tasks) and stage.role == "PROD",
            source_image_refs={"apex-commit": commit},
            covered_task_ids=covered_task_ids,
        )
        try:
            start(stage, "IMPORT", commit=commit, actor=actor, params={"version": rel.version}, release=rel, deployment=deployment)
        except ApexJobError:
            deployment.delete()
            raise
    except ApexJobError as exc:
        return {"success": False, "message": str(exc), "outcome": "FAILED"}
    return {
        "success": True,
        "outcome": "UNVERIFIED",
        "message": f"Release {rel.version} wird auf „{stage.name}“ eingespielt (Commit {commit[:12]}). "
                   "Der Nachweis (zurückgelesene App-Version) erscheint am Release, sobald der Worker fertig ist.",
    }


def record_release_import(job: ApexJob) -> None:
    """Nachweis eines Release-Einspielens: Commit + zurückgelesene App-Version; bestätigt, wenn sie passt."""
    from django.db import transaction

    from .models import ProjectRelease, ReleaseStageDeployment

    rel, stage, deployment = job.release, job.stage, job.deployment
    if rel is None or deployment is None:
        return
    readback = str((job.result or {}).get("app_version") or "").strip()
    verified = bool(readback) and readback == rel.version
    now = timezone.now()
    done_count = 0
    closed_note = ""
    with transaction.atomic():
        ReleaseStageDeployment.objects.filter(pk=deployment.pk).update(
            status=ReleaseStageDeployment.Status.CONFIRMED if verified else ReleaseStageDeployment.Status.UNVERIFIED,
            image_refs={"apex-commit": job.commit_sha, "apex-app-version": readback, "apex-app-id": str(stage.apex_app_id or "")},
            deployed_at=now,
        )
        ProjectStage.objects.filter(pk=stage.pk).update(current_release_version=rel.version)
        if stage.role == "PROD":
            ProjectRelease.objects.filter(pk=rel.pk).update(
                status="DEPLOYED_PROD", deployed_prod_at=now, updated_at=now, prod_commit_sha=job.commit_sha.lower(),
            )
            if deployment.close_tasks:
                if verified:
                    from .services_release_deploy import close_release_tasks, format_tasks_closed_note

                    closed_count, skipped = close_release_tasks(rel, now)
                    closed_note = format_tasks_closed_note(closed_count, skipped)
            else:
                from .services_release_deploy import mark_release_tasks_done

                mark_release_tasks_done(rel, now, is_prod=True)
        else:
            if rel.status in ("PLANNED", "READY"):
                ProjectRelease.objects.filter(pk=rel.pk).update(status="DEPLOYED_TEST", deployed_test_at=now, updated_at=now)
            if verified and deployment.mark_tasks_done:
                from .services_release_deploy import mark_release_tasks_done

                done_count = mark_release_tasks_done(rel, now, is_prod=False)
    if stage.role == "PROD":
        from .release_artifacts import capture_on_promote

        capture_on_promote(rel.pk)  # TW-418
    if not verified:
        note = (job.result or {}).get("version_set_error") or f"zurückgelesen: „{readback or '–'}“"
        job.message = f"{job.message} Version nicht bestätigt ({note})."[:2000]
        job.save(update_fields=["message"])
    elif closed_note:
        job.message = f"{job.message} {closed_note}"[:2000]
        job.save(update_fields=["message"])
    elif done_count:
        from .services_release_deploy import format_tasks_done_note

        job.message = f"{job.message} {format_tasks_done_note(done_count)}"[:2000]
        job.save(update_fields=["message"])


# --------------------------------------------------------------------------- Export als PR (PR 3)

def start_db_scripts(stage: ProjectStage, actor: str = "", commit: str = "") -> ApexJob:
    """Knopf „DB-Skripte einspielen“ an einer Test-Stage (Prod nur über das Release, gleicher Commit wie auf Test)."""
    if not stage.is_active:
        raise ApexJobError(INACTIVE_STAGE_REASON)
    if stage.role == "PROD":
        raise ApexJobError("Prod bekommt DB-Skripte nur über das Release (zusammen mit der App).", 400)
    return start(stage, "DBSCRIPTS", commit=commit or green_main_commit(stage), actor=actor)


def start_export(stage: ProjectStage, actor: str = "") -> ApexJob:
    if stage.role == "PROD":
        raise ApexJobError("Den Stand holt KIKokon nur aus einer Test-DB.", 400)
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", stage.name).strip("-")[:40] or "stage"
    branch = f"apex/export-{safe}-{stamp}"
    return start(stage, "EXPORT", actor=actor, params={
        "branch": branch, "base": "main",
        "commit_message": f"APEX-Export App {stage.apex_app_id} aus „{stage.name}“ ({stamp})",
    })


def create_export_pr(job: ApexJob) -> None:
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    result = dict(job.result or {})
    branch = str(result.get("branch") or "")
    token = getattr(settings, "FORGEJO_API_TOKEN", "").strip()
    git_url, _ = repo_of(job.stage)
    if not branch or not token:
        result["pr_error"] = "Kein Branch oder FORGEJO_API_TOKEN fehlt – PR bitte von Hand anlegen."
    else:
        try:
            base, owner, repo = parse_forgejo_repo(git_url)
            files = result.get("files") or []
            body = (
                f"Stand der App {job.stage.apex_app_id} aus der Test-DB „{job.stage.name}“ als APEXlang "
                f"(Ordner `{job.stage.apex_source_dir or 'apex'}`), angelegt von KIKokon.\n\n"
                f"Geänderte Dateien: {len(files)}\n\nVor dem Mergen: CI/`apex validate` grün?"
            )
            resp = credentialed_request(
                requests.post,
                f"{base}/api/v1/repos/{owner}/{repo}/pulls",
                json={"head": branch, "base": "main", "title": f"APEX-Export aus {job.stage.name}", "body": body},
                headers={"Authorization": f"token {token}"}, timeout=15,
            )
            if resp.status_code in (200, 201):
                data = resp.json()
                result.update(pr_url=data.get("html_url", ""), pr_number=data.get("number"))
            else:
                result["pr_error"] = f"Forgejo HTTP {resp.status_code}"
        except (ForgejoSyncError, requests.RequestException, ValueError) as exc:
            result["pr_error"] = str(exc)[:300]
    job.result = result
    if result.get("pr_url"):
        job.message = f"{job.message} PR: {result['pr_url']}"[:2000]
    elif result.get("pr_error"):
        job.message = f"{job.message} PR nicht angelegt: {result['pr_error']}"[:2000]
    job.save(update_fields=["result", "message"])


# --------------------------------------------------------------------------- Lebenszeichen (PR 3)

KEEPALIVE_CHECK_SECONDS = 600
_keepalive_last = {"at": 0.0}


def keepalive_days() -> int:
    try:
        from apps.system_settings.models import SystemSettings

        return max(0, min(int(SystemSettings.get_solo().apex_keepalive_days), 6))
    except Exception:
        return 6


def keepalive_tick(now_ts: Optional[float] = None) -> int:
    """Always Free stoppt eine Autonomous DB nach 7 Tagen ohne Verbindung: rechtzeitig einen Ping schicken.

    Läuft im Watchdog des Servers (höchstens alle 10 Minuten eine Prüfung). Rückgabe: gestartete Pings.
    """
    import time

    from apps.ai_assistant import maintenance

    if maintenance.is_active():
        return 0
    now_ts = time.time() if now_ts is None else now_ts
    if now_ts - _keepalive_last["at"] < KEEPALIVE_CHECK_SECONDS:
        return 0
    _keepalive_last["at"] = now_ts
    days = keepalive_days()
    if days <= 0 or not secret_box.key_configured():
        return 0
    cutoff = timezone.now() - timedelta(days=days)
    started = 0
    stages = ProjectStage.objects.filter(deploy_kind="apex", is_active=True).exclude(apex_password_enc="").exclude(apex_wallet_enc="")
    for stage in stages:
        recent = stage.apex_jobs.filter(status="DONE", kind__in=("PING", "IMPORT", "EXPORT", "DBSCRIPTS"), finished_at__gte=cutoff).exists()
        # Nach einem Fehlschlag nicht alle 10 Minuten den Worker wecken: höchstens ein Versuch je 6 Stunden
        tried = stage.apex_jobs.filter(created_at__gte=timezone.now() - timedelta(hours=6)).exists()
        if recent or tried:
            continue
        try:
            start(stage, "PING", actor="Lebenszeichen")
            started += 1
        except ApexJobError as exc:
            logger.info("Lebenszeichen für %s übersprungen: %s", stage.name, exc)
    return started



# --------------------------------------------------------------------------- Smoke-Test (TW-200)

def start_smoke_after_import(job: ApexJob) -> None:
    """Nach jedem erfolgreichen Einspielen auf eine TEST-Stage automatisch den Smoke-Test starten."""
    stage = job.stage
    if stage.role != "TEST" or not (stage.apex_test_user and stage.apex_test_password_enc and stage.target_url):
        return
    try:
        start(stage, "SMOKE", commit=job.commit_sha, actor="Smoke-Test nach Import", release=job.release)
    except ApexJobError as exc:
        logger.info("Smoke-Test nach Import nicht gestartet: %s", exc)


def smoke_block_reason(release, commit: str) -> str:
    """PROD erst nach grünem Smoke-Test auf einer APEX-Teststage mit Testbenutzer (gleicher Commit, ohne aktive Schalter)."""
    stages = ProjectStage.objects.filter(
        deploy_kind="apex", role="TEST", is_active=True, dummy_mode=ProjectStage.DummyMode.OFF, apex_test_user__gt="",
    ).exclude(apex_test_password_enc="")
    stages = stages.filter(pk__in=target_stage_ids(release, stages))
    if not stages.exists():
        return ""
    last = (ApexJob.objects.filter(kind="SMOKE", stage__in=stages, commit_sha=commit)
            .exclude(status="RUNNING").order_by("-created_at").first())
    if last is None:
        return f"Für Commit {commit[:12]} lief noch kein Smoke-Test auf der Teststage."
    if last.status != "DONE":
        return f"Smoke-Test auf der Teststage war nicht grün: {last.message[:200]}"
    switches = extract_active_dummy_switches(last.result)
    if switches:
        return f"Smoke-Test auf der Teststage meldet aktive Klick-Dummy-Schalter ({', '.join(switches)}) – Prod-Promotion gesperrt."
    return ""



# --------------------------------------------------------------------------- Rückmeldung an Tasks (TW-201)

FEEDBACK_KINDS = ("IMPORT", "DBSCRIPTS", "SMOKE")
TASK_KEY_RE = re.compile(r"\bTW-(\d+)\b")
FEEDBACK_AUTHOR = "APEX-Worker"


def tasks_for_commit(stage: ProjectStage, commit: str) -> list:
    """Tasks, deren gemergter Pull-Request genau diesen Commit erzeugt hat (Merge-Commit oder PR-Kopf)."""
    from apps.tasks.models import Task
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    token = getattr(settings, "FORGEJO_API_TOKEN", "").strip()
    git_url, _ = repo_of(stage)
    if not token or not git_url or not SHA_RE.match(commit or ""):
        return []
    try:
        base, owner, repo = parse_forgejo_repo(git_url)
    except ForgejoSyncError:
        return []
    try:
        resp = credentialed_request(requests.get, f"{base}/api/v1/repos/{owner}/{repo}/pulls",
                            params={"state": "closed", "sort": "recentupdate", "limit": 50},
                            headers={"Authorization": f"token {token}"}, timeout=15)
        prs = resp.json() if resp.status_code == 200 else []
    except (requests.RequestException, ValueError):
        return []
    numbers = set()
    for pr in prs if isinstance(prs, list) else []:
        heads = {(pr.get("merge_commit_sha") or "").lower(), ((pr.get("head") or {}).get("sha") or "").lower()}
        if pr.get("merged") and commit.lower() in heads:
            numbers.update(int(n) for n in TASK_KEY_RE.findall(pr.get("title") or ""))
    return list(Task.objects.filter(task_number__in=numbers)) if numbers else []


def _feedback_text(job: ApexJob) -> str:
    label = dict(ApexJob.KIND_CHOICES).get(job.kind, job.kind)
    lines = [f"⚠️ APEX: {label} auf Stage „{job.stage.name}“ für Commit {job.commit_sha[:12]} ist fehlgeschlagen.",
             "", job.message.strip()]
    findings = (job.result or {}).get("findings") or []
    if findings:
        lines += ["", "Befunde:"] + [f"- {f.get('page', '?')}: {f.get('detail', '')}" for f in findings[:10]]
    errors = [ln.strip() for ln in (job.output or "").splitlines() if re.search(r"ORA-\d{5}|PLS-\d{5}|Fehler", ln)]
    if errors:
        lines += ["", "Auszug aus der Ausgabe:", "```", *errors[:12], "```"]
    lines += ["", "Bitte im Repo korrigieren (APEXlang-Regeln beachten; Schema-Änderungen als neues db/NN_*.sql) "
              "und erneut als Pull-Request einreichen. KIKokon spielt danach wieder auf Test ein und prüft per Smoke-Test.",
              f"(Auftrag {job.id})"]
    return "\n".join(lines)


def report_failure_to_tasks(job: ApexJob) -> int:
    """Fehler eines Imports/DB-Skript-Laufs/Smoke-Tests als Kommentar an die zugehörigen Tasks.

    Die Kommentare stehen in den nächsten KI-Läufen dieser Tasks im Prompt, wenn der PO beim Start Kommentare
    mitgibt (task_comments, TW-513), damit die KI
    gezielt nachbessert. Je Auftrag und Task höchstens ein Kommentar.
    """
    from apps.collaboration.models import Comment

    tasks = tasks_for_commit(job.stage, job.commit_sha)
    marker = f"(Auftrag {job.id})"
    text = None
    count = 0
    for task in tasks:
        if Comment.objects.filter(task=task, content__contains=marker).exists():
            continue
        text = text or _feedback_text(job)
        Comment.objects.create(task=task, author_name=FEEDBACK_AUTHOR, is_ai_agent=True, agent_name="apex", content=text)
        count += 1
    if count:
        result = dict(job.result or {})
        result["reported_to"] = [t.task_key for t in tasks]
        ApexJob.objects.filter(pk=job.pk).update(result=result)
    return count
