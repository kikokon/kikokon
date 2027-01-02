import logging
from functools import wraps

from django.http import JsonResponse
from ninja import NinjaAPI
from config.auth import KIKokonAuth, ProxyAccessDenied, enforce_operation_roles, role_exempt
from config.profiles import active_profile, organisation_hint
from config.write_security import CsrfFailed, enforce_write_security, get_operation_multipart_policy
from apps.tasks.release_gate import ReleaseRequiredError
from apps.ai_assistant.models_workers import WorkerConfigurationError
from apps.ai_assistant.parallel_runs import ParallelAutomationRunError
from apps.ai_assistant.worker_service import WorkerRepoError
from apps.projects import secret_box
from apps.projects.repo_paths import RepoPathInvalid
from apps.tasks.router import router as tasks_router
from apps.tasks.grooming_router import router as grooming_router
from apps.ai_assistant.router import router as ai_router
from apps.ai_assistant.preview_share_router import router as preview_share_router
from apps.ai_assistant.mockup_router import router as mockup_router
from apps.ai_assistant.automation_router import router as automation_router
from apps.ai_assistant.workers_router import router as workers_router
from apps.ai_assistant.dashboard_router import router as dashboard_router
from apps.ai_assistant.brainstorm_router import router as brainstorm_router
from apps.ai_assistant.skills_router import router as skills_router
from apps.ai_assistant.metrics import router as metrics_router
from apps.ai_assistant.maintenance_router import router as maintenance_router
from apps.ai_assistant.worker_scaling import router as worker_scaling_router
from apps.pulse.router import router as pulse_router
from apps.cicd.router import router as cicd_router
from apps.projects.router import router as projects_router
from apps.collaboration.router import router as collaboration_router
from apps.collaboration.whiteboard_router import router as whiteboard_router
from apps.compliance.router import router as compliance_router
from apps.servicedesk.router import router as servicedesk_router
from apps.system_settings.router import router as settings_router
from apps.notifications.router import router as notifications_router
from apps.system_settings.auth_router import router as auth_router
from apps.projects.concept_router import router as concepts_router
from apps.projects.apex_router import router as apex_router
from apps.projects.container_router import router as container_router
from apps.projects.roadmap_router import roadmap_router
from apps.projects.short_links import router as short_links_router
from apps.doctor.health import database_ready, operations

logger = logging.getLogger("kikokon.config")


class RoleEnforcingNinjaAPI(NinjaAPI):
    """Prüft Anmeldung und Rollen vor der Eingabevalidierung."""

    def _get_bound_routers(self):
        bound_routers = super()._get_bound_routers()
        for bound_router in bound_routers:
            for path_view in bound_router.path_operations.values():
                has_head = any("HEAD" in op.methods for op in path_view.operations)
                for operation in path_view.operations:
                    if getattr(operation, "_kikokon_role_guard_installed", False):
                        continue
                    # Ninja registriert GET ohne HEAD. Beide müssen dieselbe Prüfung durchlaufen.
                    if "GET" in operation.methods and not has_head:
                        operation.methods = [*operation.methods, "HEAD"]
                    original_get_values = operation._get_values

                    def _guarded_get_values(
                        request,
                        path_params,
                        temporal_response,
                        _op=operation,
                        _orig=original_get_values,
                        _multipart=get_operation_multipart_policy(operation.view_func),
                    ):
                        enforce_write_security(request, _multipart)
                        enforce_operation_roles(request, _op)
                        return _orig(request, path_params, temporal_response)

                    operation._get_values = _guarded_get_values  # type: ignore[method-assign]
                    operation._kikokon_role_guard_installed = True  # type: ignore[attr-defined]
        return bound_routers


def require_docs_authentication(view):
    """Ninja stellt Dokumentation und Schema außerhalb der Router bereit."""

    @wraps(view)
    def protected(request, *args, **kwargs):
        try:
            identity = KIKokonAuth().authenticated_identity(request)
        except ProxyAccessDenied as exc:
            return handle_proxy_access_denied(request, exc)
        if not identity:
            return JsonResponse({"detail": "Anmeldung erforderlich."}, status=401)
        return view(request, *args, **kwargs)

    return protected


api = RoleEnforcingNinjaAPI(
    title="KIKokon Task & Feature Hub API",
    version="1.1.0",
    description="Sovereign AI-Native Feature Thread, Task & Governance Hub for Home-Lab and Enterprise.",
    urls_namespace="api",
    auth=KIKokonAuth(),
    docs_decorator=require_docs_authentication,
)


@api.exception_handler(ProxyAccessDenied)
def handle_proxy_access_denied(request, exc: ProxyAccessDenied):
    return JsonResponse({"code": exc.code, "detail": str(exc)}, status=exc.status_code)


@api.exception_handler(CsrfFailed)
def handle_csrf_failed(request, exc):
    return api.create_response(
        request, {"code": "csrf_failed", "detail": "CSRF-Token fehlt oder ist ungültig."}, status=403
    )


@api.exception_handler(ReleaseRequiredError)
def handle_release_required(request, exc: ReleaseRequiredError):
    return api.create_response(request, {"code": exc.code, "detail": str(exc)}, status=exc.status_code)


@api.exception_handler(ParallelAutomationRunError)
def handle_parallel_automation_run(request, exc: ParallelAutomationRunError):
    return api.create_response(
        request,
        {"code": exc.code, "detail": str(exc), "parallel_runs": exc.runs},
        status=exc.status_code,
    )


@api.exception_handler(WorkerConfigurationError)
def handle_worker_configuration(request, exc):
    """Der Text nennt Worker und Abhilfe, nie Adresse, Token oder Schlüssel (TW-806)."""
    logger.warning("Konfiguration unvollständig: %s", type(exc).__name__)
    return api.create_response(request, {"detail": str(exc)}, status=503)


@api.exception_handler(WorkerRepoError)
def handle_worker_repo(request, exc):
    """Fehler der Repo-Zuordnung, die ein Endpunkt nicht selbst meldet (TW-889)."""
    return api.create_response(request, {"detail": str(exc)}, status=409)


@api.exception_handler(RepoPathInvalid)
def handle_repo_path(request, exc):
    return api.create_response(request, {"code": exc.code, "detail": str(exc)}, status=422)


@api.exception_handler(secret_box.SecretsKeyMissing)
@api.exception_handler(secret_box.SecretDecryptError)
def handle_incomplete_configuration(request, exc):
    """Im Profil „organisation“ die zu prüfende Variable nennen (TW-760). Andere Profile bleiben bei HTTP 500."""
    if active_profile() != "organisation":
        raise exc
    # Nur der Typ: Der Text der Ausnahme kann Pfade enthalten.
    logger.warning("Konfiguration unvollständig: %s", type(exc).__name__)
    if isinstance(exc, secret_box.SecretsKeyEnvForbidden):
        detail = secret_box.ENV_KEY_FORBIDDEN_MESSAGE
    else:
        detail = "Gespeicherte Zugangsdaten sind nicht lesbar." + organisation_hint(secret_box.KEY_FILE_ENV)
    return api.create_response(request, {"detail": detail}, status=503)


# Register Domain Routers
api.add_router("/tasks", tasks_router, tags=["Tasks & YAML Snippets"])
api.add_router("/grooming", grooming_router, tags=["Backlog-Grooming"])
api.add_router("/ai", ai_router, tags=["Local AI Assistant & Prompts"])
api.add_router("/preview-shares", preview_share_router)
api.add_router("/design-mockups", mockup_router)
api.add_router("/automation", automation_router, tags=["Automatiklauf"])
api.add_router("/workers", workers_router, tags=["Worker"])
api.add_router("/worker-scaling", worker_scaling_router)
api.add_router("/dashboard", dashboard_router)
api.add_router("/brainstorm", brainstorm_router, tags=["Brainstorming"])
api.add_router("/skills", skills_router, tags=["KI-Skills"])
api.add_router("/metrics", metrics_router)
api.add_router("/maintenance", maintenance_router)
api.add_router("/pulse", pulse_router, tags=["Team Pulse & Friction Feedback"])
api.add_router("/cicd", cicd_router, tags=["CI/CD & Pipeline Management"])
api.add_router("/projects/", projects_router)
api.add_router("/collaboration/", collaboration_router)
api.add_router("/whiteboards", whiteboard_router)
api.add_router("/compliance/", compliance_router)
api.add_router("/servicedesk/", servicedesk_router)
api.add_router("/settings/notifications", notifications_router, tags=["Benachrichtigungen"])
api.add_router("/settings/", settings_router)
api.add_router("/auth/", auth_router)
api.add_router("/concepts/", concepts_router)
api.add_router("/apex/", apex_router)
api.add_router("/container/", container_router)
api.add_router("/roadmap", roadmap_router)
api.add_router("/short-links", short_links_router)


@api.get("/health", auth=None, tags=["System Health"])
@role_exempt("Status für Container, Worker und Monitoring vor der Anmeldung.")
def health_check(request):
    """System health check (minimal public info, no internal URLs, config values or versions leaked)."""
    import os
    from django.conf import settings
    from config.profiles import active_stage, profile_instance_mode

    gemini_key = os.getenv("GEMINI_API_KEY", "")
    return {
        "status": "ok",
        "service": "KIKokon Backend",
        "instance_mode": getattr(settings, 'INSTANCE_MODE', profile_instance_mode(settings)),
        "profile": active_profile(settings),
        "stage": active_stage(settings),
        "gemini_configured": bool(gemini_key),
        # Zeitzone der Instanz (TW-223): Tagesgrenzen in TQL und Zeitstempel im Frontend
        "time_zone": settings.TIME_ZONE,
    }


@api.get("/health/ready", auth=None, tags=["System Health"])
@role_exempt("Anonyme Bereitschaftsprüfung mit reinem Datenbankstatus.")
def readiness_check(request):
    if database_ready():
        return {"database": "ok"}
    return JsonResponse({"database": "down"}, status=503)


@api.get("/health/operations", auth=None, tags=["System Health"])
@role_exempt("Anonyme Betriebswerte für den Wächter ohne Personen- oder Auftragsdaten.")
def operations_health(request):
    return operations()
