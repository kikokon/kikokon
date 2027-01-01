import logging
import re
import threading
import time
from urllib.parse import urlsplit, urlunsplit

import requests
from typing import Dict, Any, Optional, Tuple
from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models import Q
from config.outbound_http import CredentialedRequestError, credentialed_request

from apps.cicd.models import BuildRun
from apps.projects.models import Application, Project, ProjectApplication
from apps.tasks.models import Task
from config.legacy_names import self_image_names

logger = logging.getLogger(__name__)
MAIN_RESTART_COOLDOWN_SECONDS = 60
_MAIN_RESTART_LOCK = threading.Lock()
_MAIN_RESTART_STATE: Dict[str, Dict[str, Any]] = {}


def _normalize_run_url(raw_url: str) -> str:
    url = str(raw_url or "").strip()
    if not url:
        return ""
    if url.startswith("/") and not url.startswith("//"):
        base = getattr(settings, "FORGEJO_BASE_URL", "").strip().rstrip("/")
        if not base:
            return ""
        url = f"{base}{url}"
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return ""
    return url[:500]


def clear_main_restart_state(repo_key: Optional[str] = None) -> None:
    """Setzt die Doppelklick-Sperre für main-Build-Neustarts zurück (z. B. nach Webhook oder in Tests)."""
    with _MAIN_RESTART_LOCK:
        if repo_key is None:
            _MAIN_RESTART_STATE.clear()
        else:
            _MAIN_RESTART_STATE.pop(repo_key, None)


def _repo_key_for_git_url(git_url: str) -> str:
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    try:
        base_url, owner, repo = parse_forgejo_repo(git_url)
    except ForgejoSyncError:
        return ""
    return f"{base_url.lower()}/{owner.lower()}/{repo.lower()}"


def get_main_restart_state(git_url: str) -> Tuple[bool, str]:
    """Liefert (restart_in_flight, last_dispatch_run_url) für dieses Repository."""
    key = _repo_key_for_git_url(git_url)
    if not key:
        return False, ""
    now = time.monotonic()
    with _MAIN_RESTART_LOCK:
        entry = _MAIN_RESTART_STATE.get(key)
        if not entry:
            return False, ""
        in_flight = (now - float(entry.get("monotonic", 0.0))) < MAIN_RESTART_COOLDOWN_SECONDS
        return in_flight, str(entry.get("run_url") or "")


def fetch_main_branch_head(git_url: str) -> Tuple[str, str]:
    """Liest den aktuellen Commit-SHA von Branch `main` aus Forgejo (SSRF-geprüft, fail-safe)."""
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    if not git_url:
        return "", ""
    token = getattr(settings, "FORGEJO_API_TOKEN", "").strip()
    if not token:
        return "", "FORGEJO_API_TOKEN nicht konfiguriert"
    try:
        base_url, owner, repo = parse_forgejo_repo(git_url)
    except ForgejoSyncError as exc:
        return "", str(exc)
    url = f"{base_url}/api/v1/repos/{owner}/{repo}/branches/main"
    try:
        resp = credentialed_request(
            requests.get,
            url,
            headers={"Authorization": f"token {token}"},
            timeout=5,
        )
    except CredentialedRequestError as exc:
        return "", str(exc)
    except requests.RequestException:
        return "", "Forgejo nicht erreichbar"
    if resp.status_code != 200:
        return "", f"Forgejo HTTP {resp.status_code}"
    try:
        sha = str((resp.json().get("commit") or {}).get("id") or "").strip().lower()
    except (ValueError, AttributeError):
        return "", "Ungültige Forgejo-Antwort"
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        return "", "Kein gültiger main-Commit"
    return sha, ""


class MainRestartConflictError(ValueError):
    """Doppelklick oder bereits laufender Neustart des main-Builds."""


def restart_main_build_for_repo(git_url: str) -> Dict[str, Any]:
    """Startet den main-CI-Build via Forgejo workflow_dispatch (ref=main) mit Doppelklick-Sperre."""
    from apps.tasks.services_forgejo import dispatch_repo_workflow, parse_forgejo_repo

    base_url, owner, repo = parse_forgejo_repo(git_url)
    repo_key = f"{base_url.lower()}/{owner.lower()}/{repo.lower()}"
    now = time.monotonic()
    with _MAIN_RESTART_LOCK:
        entry = _MAIN_RESTART_STATE.get(repo_key)
        if entry and (now - float(entry.get("monotonic", 0.0))) < MAIN_RESTART_COOLDOWN_SECONDS:
            raise MainRestartConflictError(
                "Der main-Build wurde gerade erst neu gestartet. Bitte kurz warten."
            )
        # Reservieren, damit parallele Klicks nicht doppelt dispatchen
        _MAIN_RESTART_STATE[repo_key] = {"monotonic": now, "run_url": ""}

    try:
        dispatched = dispatch_repo_workflow(git_url, "main", workflow="ci-cd.yml")
    except Exception:
        with _MAIN_RESTART_LOCK:
            _MAIN_RESTART_STATE.pop(repo_key, None)
        raise

    run_url = str(dispatched.get("run_url") or dispatched.get("actions_url") or "")
    with _MAIN_RESTART_LOCK:
        _MAIN_RESTART_STATE[repo_key] = {"monotonic": time.monotonic(), "run_url": run_url}

    return {
        "success": True,
        "message": "main-Build auf Forgejo neu gestartet. Tests und :staging-Build laufen an.",
        "run_url": run_url,
        "dispatched_at": str(dispatched.get("dispatched_at") or ""),
    }


def _task_target_scope(project, application):
    """Berücksichtigt auch ältere Tasks der Hauptprojekte ohne explizite Anwendung."""
    if application:
        primary_projects = ProjectApplication.objects.filter(
            application=application, is_primary=True,
        ).values("project_id")
        return Q(application=application) | Q(application__isnull=True, project_id__in=primary_projects)
    if project:
        return Q(application__isnull=True, project=project)
    return Q(pk__in=[])


def builds_for_target(project=None, application=None):
    """Builds der expliziten Anwendung, Hauptanwendung oder des eigenständigen Projekts."""
    application = application or (project.primary_application if project else None)
    if application:
        return BuildRun.objects.filter(application=application)
    if project:
        return BuildRun.objects.filter(application__isnull=True, project=project)
    return BuildRun.objects.none()


def promote_images() -> tuple[str, str]:
    """Eigene Images für Promotion und Prod-Erkennung (TW-491: Name über KIKOKON_IMAGE_NAME_PREFIX)."""
    return self_image_names()

PROMOTE_TARGET_TAGS = ("latest", "prod")


def _registry_prefix() -> str:
    """Liefert '<registry_host>/<namespace>' aus den Settings oder '' wenn nicht konfiguriert."""
    registry_base = (getattr(settings, "REGISTRY_BASE_URL", "") or "").strip().rstrip("/")
    registry_host = urlsplit(registry_base).netloc if registry_base else ""
    namespace = (getattr(settings, "REGISTRY_NAMESPACE", "") or "").strip().strip("/")
    if not registry_host or not namespace:
        return ""
    return f"{registry_host}/{namespace}"


def _is_self_backend_image(image_tag: str) -> bool:
    """Prüft, ob ein Image-Tag dem konfigurierten eigenen Backend-Image entspricht."""
    tag = (image_tag or "").strip()
    prefix = _registry_prefix()
    if not tag or not prefix:
        return False
    return tag.startswith(f"{prefix}/{promote_images()[0]}:")


def _build_target(payload):
    application_id = payload.get("application_id")
    project_id = payload.get("project_id")
    if application_id:
        return None, Application.objects.get(pk=application_id)
    if project_id:
        project = Project.objects.get(pk=project_id)
    elif payload.get("self_build") or (
        payload.get("workflow_name") in ("Forgejo Actions (Staging)", "Forgejo Actions (Hotfix)")
        and _is_self_backend_image(payload.get("image_tag") or "")
    ):
        # Kompatibilität zum bisherigen eigenen CI-Workflow während des Backend-Rollouts.
        projects = list(Project.objects.filter(is_self=True)[:2])
        project = projects[0] if len(projects) == 1 else None
    else:
        project = None
    application = project.primary_application if project else None
    return (None if application else project), application


def _wake_stage_worker() -> None:
    from apps.ai_assistant.worker_service import WorkerService

    try:
        worker = WorkerService()
        if worker.can_wake() and not worker.wake()["success"]:
            logger.warning("Worker für die Test-Stage nicht erreichbar.")
    except Exception:
        logger.warning("Wecken des Workers für die Test-Stage fehlgeschlagen.")
    finally:
        close_old_connections()


def process_build_event(payload: Dict[str, Any]) -> BuildRun:
    """
    Processes incoming CI/CD event from GitHub Actions or Tekton.
    Parses commit message for task references and links them.
    """
    commit_sha = payload.get('commit_sha', 'unknown')[:40]
    commit_message = payload.get('commit_message', '')
    branch = payload.get('branch', 'main')
    workflow_name = payload.get('workflow_name', 'CI/CD Pipeline')
    status = (payload.get('status') or 'SUCCESS').upper()
    deployed_to_pi = payload.get('deployed_to_pi', False)
    image_tag = payload.get('image_tag', '')
    failed_job = str(payload.get('failed_job') or '')[:255]
    run_url = _normalize_run_url(payload.get('run_url') or '')
    duration_seconds = payload.get('duration_seconds', 0)
    project, application = _build_target(payload)

    # Derselbe Commit kann für verschiedene Anwendungen und Zweige gebaut werden (TW-173, TW-373).
    identity = dict(application=application, project=project, commit_sha=commit_sha, branch=branch)
    with transaction.atomic():
        try:
            build_run, created = BuildRun.objects.select_for_update().get_or_create(
                **identity,
                defaults={
                    'commit_message': commit_message,
                    'workflow_name': workflow_name,
                    'status': status,
                    'deployed_to_pi': deployed_to_pi,
                    'image_tag': image_tag,
                    'failed_job': failed_job if status == 'FAILURE' else '',
                    'run_url': run_url,
                    'duration_seconds': duration_seconds,
                },
            )
        except BuildRun.MultipleObjectsReturned:
            # Historische Meldungen ohne zuordenbares Ziel können doppelt vorliegen.
            build_run, created = BuildRun.objects.select_for_update().filter(**identity).first(), False

        if not created:
            # Derselbe abgeschlossene Forgejo-Lauf kann nach einem verlorenen HTTP-Response erneut melden.
            if (run_url and run_url == build_run.run_url and status == build_run.status
                    and status in ("SUCCESS", "FAILURE") and payload.get("self_build")
                    and not payload.get("task_ids") and commit_message == build_run.commit_message
                    and image_tag == build_run.image_tag and deployed_to_pi == build_run.deployed_to_pi):
                return build_run
            build_run.status = status
            build_run.deployed_to_pi = deployed_to_pi
            if commit_message:
                build_run.commit_message = commit_message
            if image_tag:
                build_run.image_tag = image_tag
            if status == 'SUCCESS':
                build_run.failed_job = ''
            elif failed_job:
                build_run.failed_job = failed_job
            if run_url:
                build_run.run_url = run_url
            if duration_seconds:
                build_run.duration_seconds = duration_seconds
            build_run.save()

        if status == "SUCCESS" and branch == "main" and payload.get("self_build"):
            transaction.on_commit(
                lambda: threading.Thread(target=_wake_stage_worker, daemon=True).start(),
                robust=True,
            )

    if branch == 'main' and status in ('SUCCESS', 'FAILURE'):
        from apps.projects.models_applications import resolve_repo

        git_url, _ = resolve_repo(project=project, application=application)
        repo_key = _repo_key_for_git_url(git_url)
        if repo_key:
            clear_main_restart_state(repo_key)

    # Link tasks from commit message or explicit task_ids
    tasks = Task.objects.all()
    if application or project:
        tasks = tasks.filter(_task_target_scope(project, application))
    explicit_task_ids = payload.get('task_ids', [])
    for task_id in explicit_task_ids:
        try:
            task = tasks.get(id=task_id)
            build_run.tasks.add(task)
        except Task.DoesNotExist:
            pass

    # Extract UUID or #task-id from commit message
    matched_ids = re.findall(r'#([0-9a-fA-F-]{8,36})', commit_message)
    for tid in matched_ids:
        try:
            # Match either full UUID or prefix
            task = tasks.filter(id__istartswith=tid).first()
            if task:
                build_run.tasks.add(task)
                # Auto-promote task if build succeeded
                if status == 'SUCCESS' and task.status == 'IN_PROGRESS':
                    task.status = 'REVIEW'
                    task.save()
        except Exception:
            pass

    if status == 'SUCCESS':
        try:
            # TW-344: Release-Läufe, die auf den grünen Zielbranch-Build warten, prüfen erneut
            from apps.ai_assistant.release_automation import on_build_reported

            on_build_reported(build_run)
        except Exception:
            logger.exception("Release-Automatiklauf nach Build-Meldung nicht geweckt")

    if status == 'SUCCESS' and branch == 'main':
        try:
            from apps.projects.dummy_stage import schedule_preview_stage_refresh_for_build

            schedule_preview_stage_refresh_for_build(build_run)
        except Exception:
            pass

    return build_run


class DeployConfigurationError(ValueError):
    """Der Deploy kann mit der aktuellen Serverkonfiguration nicht ausgeführt werden."""


def validate_deploy_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise DeployConfigurationError("Ungültige Deploy-Trigger-URL.") from exc
    if (
        parts.scheme not in ("http", "https") or not host or port == 0
        or parts.username is not None or parts.fragment or any(c.isspace() for c in url)
    ):
        raise DeployConfigurationError("Ungültige Deploy-Trigger-URL.")
    if host not in settings.DEPLOY_ALLOWED_HOSTS:
        raise DeployConfigurationError(f"Host '{host}' ist nicht als Deploy-Ziel freigegeben.")
    return url


def _build_update_endpoint(base_url: str) -> str:
    """Akzeptiert 'http://watchtower:8080' ebenso wie die volle '/v1/update'-URL."""
    parts = urlsplit(base_url)
    return urlunsplit(parts._replace(path="/v1/update")) if parts.path in ("", "/") else base_url


def validate_test_deploy_url(url: str) -> str:
    endpoint = _build_update_endpoint(validate_deploy_url(url))
    if url not in settings.TEST_DEPLOY_TRIGGER_URLS:
        raise DeployConfigurationError("Der Deploy-Trigger ist nicht für reine Testdeployments konfiguriert.")
    try:
        central = urlsplit(settings.WATCHTOWER_API_URL)
    except ValueError as exc:
        raise DeployConfigurationError("Ungültige WATCHTOWER_API_URL.") from exc
    target = urlsplit(endpoint)
    if target.hostname == central.hostname:
        raise DeployConfigurationError("Der zentrale Watchtower ist für direkte Testdeployments gesperrt.")
    if not settings.WATCHTOWER_API_TOKEN:
        raise DeployConfigurationError("Kein WATCHTOWER_API_TOKEN für den Test-Deploy konfiguriert.")
    return endpoint


def trigger_deploy(trigger_url: str) -> Dict[str, Any]:
    """
    Stößt ein Image-Update über die HTTP-API von Watchtower an (POST /v1/update).

    Ersetzt den früheren Portainer-Stack-Webhook, den es nur in der Business Edition gibt.
    Nur serverseitig freigegebene Test-Trigger sind zulässig. Die URL wird auch
    bei einem Aufruf außerhalb der Stage-Router vor dem HTTP-Aufruf geprüft.
    """
    try:
        endpoint = validate_test_deploy_url(trigger_url)
    except DeployConfigurationError as exc:
        return {"success": False, "message": str(exc)}

    token = settings.WATCHTOWER_API_TOKEN
    images = getattr(settings, 'WATCHTOWER_IMAGES', [])
    params = {"image": ",".join(images)} if images else None
    outcome: Dict[str, Any] = {}

    def _call():
        try:
            resp = requests.post(
                endpoint,
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                timeout=(5, 600),
                allow_redirects=False,
            )
            outcome["status_code"] = resp.status_code
            outcome["text"] = resp.text[:300]
        except Exception as exc:  # Verbindungsfehler werden unten ausgewertet
            outcome["error"] = str(exc)

    worker = threading.Thread(target=_call, name="watchtower-deploy", daemon=True)
    worker.start()
    worker.join(timeout=getattr(settings, 'DEPLOY_TRIGGER_WAIT_SECONDS', 4))

    if worker.is_alive():
        return {
            "success": True,
            "message": (
                "Update bei Watchtower angestoßen. Neue Images werden geladen, "
                "die Container starten danach neu; die Seite kann kurz nicht erreichbar sein."
            ),
        }

    if "error" in outcome:
        return {"success": False, "message": f"Verbindungsfehler zu Watchtower: {outcome['error']}"}

    status_code = outcome["status_code"]
    if status_code in (200, 204):
        return {
            "success": True,
            "status_code": status_code,
            "message": "Watchtower hat die Images geprüft und den Stack aktualisiert.",
        }
    if status_code in (401, 403):
        return {
            "success": False,
            "status_code": status_code,
            "message": "Watchtower hat das Token abgelehnt. WATCHTOWER_API_TOKEN muss in Backend und Watchtower gleich sein.",
        }
    return {
        "success": False,
        "status_code": status_code,
        "message": f"Watchtower meldete HTTP {status_code}: {outcome.get('text', '')}",
    }


def deploy_staging_on_worker(
    worker=None,
    image_tag: str = "",
    *,
    dummy_mode: str = "",
    dummy_flags: str = "",
) -> Dict[str, Any]:
    """Aktualisiert die Test-Stage auf dem Worker (Port 3088 / 8088).

    Ohne `image_tag` wie bisher mit :staging (Stand von main); ein Hotfix-Release rollt sein eigenes Tag aus.
    """
    try:
        from apps.ai_assistant.worker_queue import hold_worker
        from apps.ai_assistant.worker_service import WorkerService, worker_auth_headers

        worker = worker or WorkerService()
        validate_deploy_url(worker.base_url)
        with hold_worker(worker, timeout_sec=90):
            if not worker.get_status(timeout=1.0).get("is_awake"):
                wake_res = worker.wake(wait_for_online=True, max_wait_sec=18)
                if not wake_res.get("is_awake"):
                    return {"success": False, "message": wake_res.get("message", "Worker schläft.")}
            registry_prefix = _registry_prefix()
            if not registry_prefix:
                return {"success": False, "message": "REGISTRY_BASE_URL und REGISTRY_NAMESPACE sind nicht konfiguriert."}
            payload: Dict[str, Any] = {
                "registry_prefix": registry_prefix,
                **({"image_tag": image_tag} if image_tag else {}),
            }
            if dummy_mode:
                payload["dummy_mode"] = dummy_mode
                payload["dummy_flags"] = dummy_flags
            auth_headers = worker.auth_headers() if hasattr(worker, "auth_headers") else worker_auth_headers(base_url=worker.base_url)
            resp = requests.post(
                f"{worker.base_url}/staging/deploy",
                json=payload,
                headers=auth_headers,
                timeout=90,
                allow_redirects=False,
            )
            if resp.status_code == 200:
                return resp.json()
            return {"success": False, "message": f"Staging-Deploy auf Worker fehlgeschlagen (HTTP {resp.status_code})."}
    except Exception as exc:
        return {"success": False, "message": f"Staging-Deploy auf Worker fehlgeschlagen: {exc}"}


def promote_staging_on_worker(worker=None, source_tag: str = "staging") -> Dict[str, Any]:
    """Übergangsweg für Prod: hängt :latest und :prod der eigenen Images auf den :staging-Stand.

    Der Worker setzt die Tags in der Registry um (kein Neubau). Watchtower auf dem Pi zieht
    die Images danach von selbst. Ohne Digest-Nachweis – nur solange für die Stage kein
    Release-Deploy-Ziel konfiguriert ist (siehe `execute_stage_deploy`).
    """
    try:
        from apps.ai_assistant.worker_queue import hold_worker
        from apps.ai_assistant.worker_service import WorkerService, worker_auth_headers

        worker = worker or WorkerService()
        validate_deploy_url(worker.base_url)
        with hold_worker(worker, timeout_sec=240):
            if not worker.get_status(timeout=1.0).get("is_awake"):
                wake_res = worker.wake(wait_for_online=True, max_wait_sec=18)
                if not wake_res.get("is_awake"):
                    return {"success": False, "message": wake_res.get("message", "Worker schläft.")}
            registry_prefix = _registry_prefix()
            if not registry_prefix:
                return {"success": False, "message": "REGISTRY_BASE_URL und REGISTRY_NAMESPACE sind nicht konfiguriert."}
            auth_headers = worker.auth_headers() if hasattr(worker, "auth_headers") else worker_auth_headers(base_url=worker.base_url)
            resp = requests.post(
                f"{worker.base_url}/registry/promote",
                json={
                    "registry_prefix": registry_prefix,
                    "images": list(promote_images()),
                    "source_tag": source_tag,
                    "target_tags": list(PROMOTE_TARGET_TAGS),
                },
                headers=auth_headers,
                timeout=240,
                allow_redirects=False,
            )
            if resp.status_code != 200:
                return {"success": False, "message": f"Promotion auf dem Worker fehlgeschlagen (HTTP {resp.status_code})."}
            data = resp.json()
            return {"success": bool(data.get("success")), "message": str(data.get("message") or "")}
    except DeployConfigurationError as exc:
        return {"success": False, "message": str(exc)}
    except Exception as exc:
        return {"success": False, "message": f"Promotion auf dem Worker fehlgeschlagen: {exc}"}
