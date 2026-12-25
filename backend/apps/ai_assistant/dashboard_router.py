"""Dashboard-Statuskarten (TW-411): eine Antwort für Automatik, KI-Läufe, Warteschlange und Releases."""
from typing import Optional
from uuid import UUID

from ninja import Router

router = Router(tags=["Dashboard"])


@router.get("/overview")
def dashboard_overview(request, project_id: Optional[UUID] = None):
    """Daten der vier Statuskarten; ohne `project_id` gelten alle Projekte."""
    from apps.ai_assistant import dashboard_overview as service

    return service.overview(project_id=project_id)
