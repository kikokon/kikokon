from ninja import NinjaAPI
from config.auth import KIKokonAuth
from apps.tasks.release_gate import ReleaseRequiredError
from apps.tasks.router import router as tasks_router
from apps.tasks.grooming_router import router as grooming_router
from apps.ai_assistant.router import router as ai_router
from apps.ai_assistant.preview_share_router import router as preview_share_router
from apps.ai_assistant.mockup_router import router as mockup_router
from apps.ai_assistant.automation_router import router as automation_router
from apps.ai_assistant.dashboard_router import router as dashboard_router
from apps.ai_assistant.brainstorm_router import router as brainstorm_router
from apps.ai_assistant.skills_router import router as skills_router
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

api = NinjaAPI(
    title="KIKokon Task & Feature Hub API",
    version="1.1.0",
    description="Sovereign AI-Native Feature Thread, Task & Governance Hub for Home-Lab and Enterprise.",
    urls_namespace="api",
    auth=KIKokonAuth(),
)


@api.exception_handler(ReleaseRequiredError)
def handle_release_required(request, exc: ReleaseRequiredError):
    return api.create_response(request, {"code": exc.code, "detail": str(exc)}, status=exc.status_code)


# Register Domain Routers
api.add_router("/tasks", tasks_router, tags=["Tasks & YAML Snippets"])
api.add_router("/grooming", grooming_router, tags=["Backlog-Grooming"])
api.add_router("/ai", ai_router, tags=["Local AI Assistant & Prompts"])
api.add_router("/preview-shares", preview_share_router)
api.add_router("/design-mockups", mockup_router)
api.add_router("/automation", automation_router, tags=["Automatiklauf"])
api.add_router("/dashboard", dashboard_router)
api.add_router("/brainstorm", brainstorm_router, tags=["Brainstorming"])
api.add_router("/skills", skills_router, tags=["KI-Skills"])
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


@api.get("/health", auth=None, tags=["System Health"])
def health_check(request):
    """System health check (minimal public info, no internal URLs, config values or versions leaked)."""
    import os
    from django.conf import settings
    from config.profiles import active_profile, active_stage, profile_instance_mode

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
