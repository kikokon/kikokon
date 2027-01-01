from apps.system_settings.fallback_user import fallback_display_name, fallback_username
from typing import List, Optional
from uuid import UUID
from ninja import Router
from django.shortcuts import get_object_or_404
from django.contrib.auth.models import User
from django.db import transaction
from ninja.errors import HttpError


from apps.tasks.models import Task
from apps.projects.models import ProjectThread
from .models import Comment, Notification, UserProfile
from .schemas import CommentIn, CommentOut, CommentUpdateIn, NotificationOut, UserSummaryOut
from .services import is_authenticated_human, post_comment, require_instruction_author, retry_ai_for_comment
from config.actor import actor_identity, actor_name, person_name
from config.auth import ROLES_ALL_WRITE, ROLES_PO_ARCH_ADMIN, allow_roles

router = Router(tags=["collaboration"])


@router.get("/users", response=List[UserSummaryOut])
def list_team_users(request):
    """Gibt alle Team-Mitglieder für @-Autocomplete zurück."""
    users = User.objects.all().select_related('profile')
    result = []
    for u in users:
        profile = getattr(u, 'profile', None)
        result.append(UserSummaryOut(
            id=u.id,
            username=u.username,
            display_name=profile.display_name if profile and profile.display_name else u.username,
            role=(profile.role if profile else "") or "DEVELOPER",
            avatar_color=profile.avatar_color if profile else "#0d9488",
        ))
    return result


@router.get("/mention-agents")
def list_available_mention_agents(request):
    """Gibt nur tatsächlich konfigurierte / erreichbare KI-Agenten für @mentions zurück."""
    agents = []
    try:
        from apps.ai_assistant.litellm_service import LiteLLMService
        if LiteLLMService().is_configured():
            agents.append({"handle": "litellm", "label": "LiteLLM Gateway", "icon": "pi pi-server"})
    except Exception:
        pass

    try:
        from apps.ai_assistant.gemini_service import GeminiAuditService
        if GeminiAuditService().is_configured():
            agents.append({"handle": "gemini", "label": "Gemini API", "icon": "pi pi-sparkles"})
    except Exception:
        pass

    try:
        from apps.ai_assistant.models import Worker
        from apps.ai_assistant.worker_queue import worker_for_new_run
        from apps.ai_assistant.worker_selection import WorkerClosed
        from apps.ai_assistant.worker_service import WorkerService
        from apps.collaboration.services import configured_cli_mention_profiles
        from config.cli_adapters import get_adapter, installed_key as installed_key_for
        try:
            worker = WorkerService(worker_for_new_run())
            closed = False
        except WorkerClosed:
            worker, closed = WorkerService(), True
        others = list(Worker.objects.exclude(pk=worker.worker_id)) if worker.worker_id else []
        try:
            w_status = worker.display_status(timeout=0.5) or {}
        except Exception:
            w_status = {}
        is_awake = bool(w_status.get("is_awake"))
        suffix = "Worker" if is_awake else "Auto-Wake"
        if w_status.get("always_on") and not is_awake:
            suffix = "noch nicht geprüft" if w_status.get("not_checked") else "nicht erreichbar"
        if closed:
            suffix = "nimmt nichts Neues an"
        for profile in configured_cli_mention_profiles():
            handle = profile["mention_handle"]
            adapter = profile["adapter"]
            installed_key = installed_key_for(adapter)
            # TW-571: Adapter wie OpenCode nur anbieten, wenn ein wacher Worker die Fähigkeit meldet
            required = getattr(get_adapter(adapter), "required_capability", "")
            elsewhere = any(other.agents.get(adapter) for other in others)  # TW-819
            if is_awake and not elsewhere and required and required not in (w_status.get("capabilities") or []):
                continue
            if is_awake and not elsewhere and installed_key and not w_status.get(installed_key, True):
                continue
            if not any(agent["handle"] == handle for agent in agents):
                agents.append({"handle": handle, "label": f"{profile.get('name') or adapter} ({suffix})", "icon": getattr(get_adapter(adapter), "icon", "pi pi-microchip-ai")})
    except Exception:
        pass

    try:
        from apps.ai_assistant.services import OllamaService
        if OllamaService().check_connection().get("is_online"):
            agents.append({"handle": "ollama", "label": "Ollama (Lokal)", "icon": "pi pi-desktop"})
    except Exception:
        pass

    return agents


@router.get("/comments", response=List[CommentOut])
def list_comments(request, task_id: Optional[UUID] = None, thread_id: Optional[UUID] = None):
    """Gibt alle Kommentare für einen Task oder Feature-Thread zurück."""
    qs = Comment.objects.all()
    if task_id:
        qs = qs.filter(task_id=task_id)
    if thread_id:
        qs = qs.filter(thread_id=thread_id)
    return list(qs)


def _comment_kind(raw: Optional[str]) -> Optional[str]:
    """Geprüfte Art eines Kommentars; '' = automatisch, None = unbekannter Wert."""
    value = (raw or "").strip().upper()
    if not value:
        return ""
    return value if value in dict(Comment.KIND_CHOICES) else None


@router.post("/comments", response={200: CommentOut, 400: dict})
@allow_roles(ROLES_ALL_WRITE)
def create_comment(request, payload: CommentIn):
    """
    Erstellt einen Kommentar.
    Erkennt automatisch @benutzername und erzeugt Benachrichtigungen.
    Antwortet automatisch mit KI, wenn @claude oder @ollama erwähnt wird.
    """
    kind = _comment_kind(payload.kind)
    if kind is None:
        return 400, {"detail": "Unbekannte Art. Erlaubt: HINWEIS, ANWEISUNG, VORPRUEFUNG."}
    task = get_object_or_404(Task, id=payload.task_id) if payload.task_id else None
    thread = get_object_or_404(ProjectThread, id=payload.thread_id) if payload.thread_id else None

    authenticated = getattr(request, "tw_authenticated", "")
    human = is_authenticated_human(request)
    if kind == Comment.KIND_INSTRUCTION:
        require_instruction_author(request)
    author_name = actor_name(request) if authenticated else "Anonym"
    author = User.objects.filter(username__iexact=author_name).first() if human else None

    comment, _ = post_comment(
        content=payload.content,
        task=task,
        thread=thread,
        author=author,
        author_name=author_name,
        kind=kind,
        author_authenticated=human,
    )
    return 200, comment


@router.patch("/comments/{comment_id}", response={200: CommentOut, 400: dict})
@allow_roles(ROLES_ALL_WRITE)
@transaction.atomic
def update_comment(request, comment_id: UUID, payload: CommentUpdateIn):
    """Aktualisiert den Text eines bestehenden Kommentars (ohne erneuten KI-Trigger)."""
    import re

    comment = get_object_or_404(Comment.objects.select_for_update(), id=comment_id)
    authenticated = getattr(request, "tw_authenticated", "")
    human = is_authenticated_human(request)
    identity = actor_identity(request) if authenticated else "Anonym"
    owner = human and comment.author_authenticated and comment.author_name == identity
    # Kommentare über einen Token darf auch dessen Ersteller ändern.
    same_author = identity in (comment.author_name, person_name(comment.author_name))
    if comment.is_ai_agent or not same_author or (comment.author_authenticated and not owner):
        raise HttpError(403, "Nur der Autor darf diesen Kommentar ändern.")
    cleaned = (payload.content or "").strip()
    if not cleaned:
        return 400, {"detail": "Kommentar darf nicht leer sein."}

    fields = ["content", "mentioned_usernames"]
    if payload.kind is not None and payload.kind.strip():
        kind = _comment_kind(payload.kind)
        if not kind:
            return 400, {"detail": "Unbekannte Art. Erlaubt: HINWEIS, ANWEISUNG, VORPRUEFUNG."}
        if kind == Comment.KIND_INSTRUCTION:
            require_instruction_author(request)
            if not owner:
                raise HttpError(403, "Nur eigene authentifizierte Kommentare können Anweisungen werden.")
        comment.kind = kind
        fields.append("kind")
    if comment.kind == Comment.KIND_INSTRUCTION and comment.author_authenticated:
        require_instruction_author(request)
    comment.content = cleaned
    comment.mentioned_usernames = list(dict.fromkeys(re.findall(r'@([a-zA-Z0-9_.-]+)', cleaned)))
    comment.save(update_fields=fields)
    return 200, comment


@router.post("/comments/{comment_id}/retry-ai", response={200: dict, 400: dict})
@allow_roles(ROLES_ALL_WRITE)
def retry_comment_ai_response(request, comment_id: UUID):
    """Stößt die KI-Antwort für einen Kommentar (oder eine fehlgeschlagene KI-Antwort) erneut an."""
    comment = get_object_or_404(Comment, id=comment_id)
    try:
        source_comment, matched_mentions = retry_ai_for_comment(comment)
    except ValueError as exc:
        return 400, {"detail": str(exc)}
    return 200, {
        "success": True,
        "source_comment_id": str(source_comment.id),
        "mentions": matched_mentions,
    }


@router.get("/notifications", response=List[NotificationOut])
def list_notifications(request, username: Optional[str] = None):
    """Gibt ungelesene Benachrichtigungen für den Benutzer zurück."""
    username = username or fallback_username()
    user = User.objects.filter(username__iexact=username).first()
    if not user:
        return []
    return list(Notification.objects.filter(recipient=user)[:30])


@router.post("/notifications/{notification_id}/read")
@allow_roles(ROLES_ALL_WRITE)
def mark_notification_read(request, notification_id: UUID):
    """Markiert eine Benachrichtigung als gelesen."""
    noti = get_object_or_404(Notification, id=notification_id)
    noti.is_read = True
    noti.save()
    return {"success": True}


@router.post("/notifications/read-all")
@allow_roles(ROLES_ALL_WRITE)
def mark_all_notifications_read(request, username: Optional[str] = None):
    """Markiert alle Benachrichtigungen des Benutzers als gelesen."""
    username = username or fallback_username()
    user = User.objects.filter(username__iexact=username).first()
    if user:
        Notification.objects.filter(recipient=user, is_read=False).update(is_read=True)
    return {"success": True}


from .models import CollaborationWidget, RoleDocPool, SharedInterfaceMockup
from .schemas import (
    CollaborationWidgetIn, CollaborationWidgetOut,
    RoleDocPoolIn, RoleDocPoolOut,
    SharedInterfaceMockupIn, SharedInterfaceMockupOut,
)


# ==============================================================================
# F-08: Interaktive Kollaborations-Widgets (Todo, Entscheidungsbaum, Flow)
# ==============================================================================

@router.get("/widgets", response=List[CollaborationWidgetOut])
def list_widgets(request, thread_id: Optional[UUID] = None, task_id: Optional[UUID] = None):
    """Gibt alle Widgets für einen Thread oder Task zurück."""
    qs = CollaborationWidget.objects.all()
    if thread_id:
        qs = qs.filter(thread_id=thread_id)
    if task_id:
        qs = qs.filter(task_id=task_id)
    return list(qs)


@router.post("/widgets", response={201: CollaborationWidgetOut})
@allow_roles(ROLES_ALL_WRITE)
def create_or_update_widget(request, payload: CollaborationWidgetIn):
    """Erstellt oder aktualisiert ein Kollaborations-Widget."""
    widget = CollaborationWidget.objects.create(
        thread_id=payload.thread_id,
        task_id=payload.task_id,
        widget_type=payload.widget_type,
        title=payload.title,
        content_data=payload.content_data,
        author_name=payload.author_name or fallback_display_name(),
    )
    return 201, widget


@router.put("/widgets/{widget_id}", response=CollaborationWidgetOut)
@allow_roles(ROLES_ALL_WRITE)
def update_widget_content(request, widget_id: UUID, payload: CollaborationWidgetIn):
    """Aktualisiert z. B. den Check-Status von Todo-Items oder Stimmen im Entscheidungsbaum."""
    widget = get_object_or_404(CollaborationWidget, id=widget_id)
    widget.title = payload.title
    widget.content_data = payload.content_data
    widget.save()
    return widget


# ==============================================================================
# F-10: Rollenspezifischer Dokumentations-Pool
# ==============================================================================

@router.get("/role-docs", response=List[RoleDocPoolOut])
def list_role_docs(request, role_type: Optional[str] = None):
    """Ruft zentrale Rollen-Vorgaben ab."""
    qs = RoleDocPool.objects.all()
    if role_type:
        qs = qs.filter(role_type=role_type)
    return list(qs)


@router.post("/role-docs", response={201: RoleDocPoolOut})
@allow_roles(ROLES_PO_ARCH_ADMIN, message="Rollendokumente dürfen nur ADMIN, ARCHITECT oder PRODUCT_OWNER anlegen.")
def create_role_doc(request, payload: RoleDocPoolIn):
    """Erstellt eine neue rollenspezifische Vorgabe."""
    doc = RoleDocPool.objects.create(
        role_type=payload.role_type,
        title=payload.title,
        guidelines_markdown=payload.guidelines_markdown,
        is_global_default=payload.is_global_default,
        version=payload.version,
    )
    return 201, doc


# ==============================================================================
# F-09: Zentrale Schnittstellen-Mockups & Simulation
# ==============================================================================

@router.get("/mockups", response=List[SharedInterfaceMockupOut])
def list_mockups(request):
    """Ruft alle zentralen Schnittstellen-Mockups ab."""
    return list(SharedInterfaceMockup.objects.all())


@router.post("/mockups", response={201: SharedInterfaceMockupOut})
@allow_roles(ROLES_ALL_WRITE)
def create_mockup(request, payload: SharedInterfaceMockupIn):
    """Erstellt ein neues gemeinsam nutzbares Schnittstellen-Mockup."""
    mockup = SharedInterfaceMockup.objects.create(
        name=payload.name,
        endpoint_path=payload.endpoint_path,
        http_method=payload.http_method,
        description=payload.description,
        request_schema_sample=payload.request_schema_sample,
        mock_response_data=payload.mock_response_data,
        response_status_code=payload.response_status_code,
        is_active=payload.is_active,
    )
    return 201, mockup


@router.get("/mockups/simulate/{path:endpoint_path}", response={200: dict, 404: dict})
def simulate_mock_call(request, endpoint_path: str):
    """
    Simuliert den Aufruf einer Mock-Schnittstelle und liefert die hinterlegten JSON-Daten.
    """
    clean_path = "/" + endpoint_path.lstrip("/")
    mockup = SharedInterfaceMockup.objects.filter(endpoint_path=clean_path, is_active=True).first()
    if not mockup:
        return 404, {"error": f"Kein aktives Mockup für Endpunkt '{clean_path}' gefunden."}
    return 200, mockup.mock_response_data


# ==============================================================================
# TW-66: Team-Posteingang (/inbox) Kanban & serverseitige Triage-Transitions
# ==============================================================================

from .schemas import InboxListOut, InboxRevisionOut, InboxTransitionIn, InboxTransitionOut
from .inbox_service import get_inbox_list, get_inbox_revision, transition_inbox_item


@router.get("/inbox", response=InboxListOut)
def list_inbox_items(
    request,
    project_id: Optional[UUID] = None,
    include_completed: bool = False,
):
    """Gibt die teamweite Posteingangs-Liste inkl. Triage-Spalten, Berechtigungen und Revision zurück."""
    return get_inbox_list(
        request,
        project_id=project_id,
        include_completed=include_completed,
    )


@router.get("/inbox/revision", response=InboxRevisionOut)
def inbox_revision(request, project_id: Optional[UUID] = None):
    """Leichtgewichtiger Endpunkt zur Erkennung veralteter Stände im Posteingang."""
    return get_inbox_revision(request, project_id=project_id)


@router.post("/inbox/transition", response=InboxTransitionOut)
@allow_roles(ROLES_ALL_WRITE)
def inbox_transition(request, payload: InboxTransitionIn):
    """
    Führt einen serverseitig validierten Statuswechsel oder eine Freigabe im Posteingang aus.
    Prüft Benutzerrolle/Zuständigkeit (HTTP 403) sowie Optimistic-Locking-Version (HTTP 409).
    """
    return transition_inbox_item(request, payload)
