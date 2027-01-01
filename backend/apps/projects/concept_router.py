"""API für Konzept-Threads: Brainstorming mit Gedächtnis und festem Modell, Plan-Ableitung und -Übernahme."""

import logging
import threading
from datetime import timedelta
from typing import Callable, Optional
from uuid import UUID

from django.db import close_old_connections, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from ninja import Router
from ninja.errors import HttpError

from apps.ai_assistant import concept_service as svc
from config.auth import ROLES_ALL_WRITE, ROLES_PO_ADMIN, ROLES_PO_ARCH_ADMIN, allow_roles
from .models import Project, ProjectThread
from .schemas_concepts import (
    ConceptTargetStructureIn,
    ConceptApplyOut,
    ConceptContextPathsIn,
    ConceptFileSearchOut,
    ConceptArchiveIn,
    ConceptCreateIn,
    ConceptDeriveIn,
    ConceptDocumentIn,
    ConceptMessageIn,
    ConceptOut,
    ConceptPlanDraftIn,
    ConceptRelatedIn,
    ConceptSituationIn,
    ConceptSituationPreviewOut,
    ConceptActionIn,
    ConceptActionOut,
    ConceptSummaryOut,
    ConceptSwitchModelIn,
)
from config.actor import actor_name, actor_role
from config.legacy_names import canonical_profile_id, request_header

router = Router(tags=["Konzept-Threads (Brainstorming)"])

AI_TOKEN_HEADER_NAME = "AI-Token"  # Header X-KIKokon-AI-Token

# Eine KI-Runde läuft im Hintergrund, damit weder Gunicorn-Timeout (120 s) noch ein geschlossener
# Browser sie abbrechen. Gilt eine Runde nach dieser Zeit noch als laufend, war der Prozess weg
# (z. B. Neustart) und eine neue Runde darf starten. Länger als das Worker-CLI-Timeout (600 s).
JOB_STALE_AFTER = timedelta(minutes=15)

logger = logging.getLogger(__name__)


# Standard-Rollen für KI-Aktionsvorschläge im Lage-Thread (konfigurierbar in SystemSettings; ADMIN darf immer)
ACTION_EXECUTOR_ROLES = {"PRODUCT_OWNER", "ARCHITECT", "LEAD_ARCHITECT", "ADMIN"}


def _allowed_action_roles() -> list[str]:
    """Liest die erlaubten Rollen aus SystemSettings; ADMIN ist immer enthalten (kein Aussperren)."""
    from apps.system_settings.models import SystemSettings, default_situation_action_roles

    try:
        raw = SystemSettings.get_solo().situation_action_roles
    except Exception:
        raw = None
    roles = raw if isinstance(raw, list) else default_situation_action_roles()
    cleaned: list[str] = []
    for r in roles:
        key = str(r or "").strip().upper()
        if key and key not in cleaned:
            cleaned.append(key)
    if "ADMIN" not in cleaned:
        cleaned.append("ADMIN")
    return cleaned


def _user_token(request) -> Optional[str]:
    token = (request_header(request, AI_TOKEN_HEADER_NAME) or "").strip()
    return token or None


def _get_concept(thread_id: UUID) -> ProjectThread:
    return get_object_or_404(
        ProjectThread.objects.select_related("project"), id=thread_id, thread_kind="CONCEPT"
    )


def _summary(th: ProjectThread) -> dict:
    return {
        "id": th.id,
        "thread_key": th.thread_key,
        "project_id": th.project_id,
        "project_name": th.project.name if th.project else "",
        "title": th.title,
        "status": th.status,
        "ai_provider": th.ai_provider or "",
        "ai_model": th.ai_model or "",
        "ai_model_resolved": th.ai_model_resolved or "",
        "message_count": th.conversation.count(),
        "plan_applied": bool((th.plan_draft or {}).get("applied")),
        "archived": th.status == "ARCHIVED",
        "updated_at": th.updated_at,
    }


def _concept_out(th: ProjectThread) -> dict:
    data = _summary(th)
    data.update(
        {
            "objective": th.objective,
            "description": th.description,
            "documentation_markdown": th.documentation_markdown,
            "conversation_summary": th.conversation_summary,
            "is_paused": th.is_paused,
            "project_has_repo": bool(th.project and th.project.repo_path),
            "messages": [_message_out(m, th.situation_enabled) for m in th.conversation.all().order_by("created_at")],
            "plan_draft": th.plan_draft or {},
            "plan_tasks": svc.plan_tasks(th) if (th.plan_draft or {}).get("applied") else [],
            "use_repo_context": th.concept_use_repo_context,
            "related_application_ids": [str(i) for i in (th.concept_related_application_ids or [])],
            "context_paths": list(th.concept_context_paths or []),
            "open_check_points": svc.open_check_points(th),
            "job": _job_view(th),
            "situation_enabled": th.situation_enabled,
            "target_structure": th.target_structure,
        }
    )
    return data


def _message_out(m, situation_enabled: bool) -> dict:
    from apps.ai_assistant.situation_service import parse_actions

    return {
        "id": m.id,
        "role": m.role,
        "author_name": m.author_name,
        "content": m.content,
        "model_name": m.model_name,
        "duration_ms": m.duration_ms,
        "summarized": m.summarized,
        "created_at": m.created_at,
        "actions": parse_actions(m.content) if situation_enabled and m.role == "ASSISTANT" else [],
        "executed_actions": list(m.executed_actions or []),
    }


def _job_view(th: ProjectThread) -> dict:
    job = dict(th.concept_job or {})
    if job.get("status") == "RUNNING" and not _job_running(th):
        job.update({"status": "FAILED", "error": "Die KI-Runde wurde unterbrochen (Server-Neustart?). Bitte erneut senden.", "error_code": 504})
    return job


def _job_running(th: ProjectThread) -> bool:
    job = th.concept_job or {}
    if job.get("status") != "RUNNING":
        return False
    started = parse_datetime(job.get("started_at") or "")
    return bool(started and timezone.now() - started < JOB_STALE_AFTER)


def run_in_background(fn: Callable, *args) -> None:
    """Startet fn in einem Daemon-Thread mit eigener DB-Verbindung (in Tests synchron gepatcht)."""

    def _wrapped():
        try:
            fn(*args)
        finally:
            close_old_connections()

    threading.Thread(target=_wrapped, daemon=True).start()


def _run_job(thread_id: UUID, kind: str, work: Callable[[ProjectThread], None]) -> None:
    th = ProjectThread.objects.select_related("project").get(id=thread_id)
    job = dict(th.concept_job or {})
    try:
        work(th)
        result = {"status": "DONE", "kind": kind, "finished_at": timezone.now().isoformat()}
        if getattr(th, "related_repos_used", None):
            result["related_repos"] = th.related_repos_used
        for field, attribute in (
            ("repo_files", "repo_files_used"),
            ("repo_missing", "repo_files_missing"),
            ("repo_requested", "repo_files_requested"),
            ("repo_unavailable", "repo_unavailable"),
        ):
            if getattr(th, attribute, None):
                result[field] = getattr(th, attribute)
    except svc.ConceptError as exc:
        result = {**job, "status": "FAILED", "error": exc.message, "error_code": exc.status_code}
    except Exception as exc:  # noqa: BLE001 - jeder Fehler muss im Status landen, sonst hängt die Oberfläche
        logger.exception("[Konzept %s] Hintergrund-Runde %s fehlgeschlagen", thread_id, kind)
        result = {**job, "status": "FAILED", "error": f"Unerwarteter Fehler: {exc}", "error_code": 500}
    result["finished_at"] = timezone.now().isoformat()
    ProjectThread.objects.filter(id=thread_id).update(concept_job=result)


def _start_job(thread_id: UUID, kind: str, input_text: str, actor: str, work: Callable[[ProjectThread], None]) -> ProjectThread:
    with transaction.atomic():
        th = ProjectThread.objects.select_for_update().select_related("project").get(id=thread_id, thread_kind="CONCEPT")
        try:
            svc.check_not_paused(th)
        except svc.ConceptError as exc:
            _raise(exc)
        if _job_running(th):
            raise HttpError(409, "Es läuft bereits eine KI-Runde für dieses Konzept. Bitte warten, bis sie fertig ist.")
        th.concept_job = {
            "status": "RUNNING",
            "kind": kind,
            "input": input_text,
            "actor": actor,
            "started_at": timezone.now().isoformat(),
        }
        th.save(update_fields=["concept_job"])
    run_in_background(_run_job, th.id, kind, work)
    return th


def _raise(exc: svc.ConceptError):
    raise HttpError(exc.status_code, exc.message)


@router.get("/", response=list[ConceptSummaryOut])
def list_concepts(request, project_id: Optional[UUID] = None, include_archived: bool = False):
    qs = ProjectThread.objects.select_related("project").filter(thread_kind="CONCEPT").order_by("-updated_at")
    if project_id:
        qs = qs.filter(project_id=project_id)
    if not include_archived:
        qs = qs.exclude(status="ARCHIVED")
    return [_summary(th) for th in qs]


@router.post("/", response={201: ConceptOut})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_concept(request, payload: ConceptCreateIn):
    project = get_object_or_404(Project, id=payload.project_id)
    model = payload.ai_model.strip()
    if payload.ai_provider == "litellm":
        from apps.ai_assistant.litellm_service import LiteLLMService

        gateway = LiteLLMService(user_token=_user_token(request))
        if not gateway.is_configured():
            raise HttpError(400, "LiteLLM-Gateway ist nicht konfiguriert (Basis-URL oder Token fehlt).")
        model = model or gateway.default_model
    th = ProjectThread.objects.create(
        project=project,
        title=payload.title.strip(),
        objective=payload.objective,
        description=payload.description,
        thread_kind="CONCEPT",
        status="ACTIVE",
        phase="SPECIFICATION",
        tags=["konzept"],
        ai_provider=canonical_profile_id(payload.ai_provider),
        ai_model=model,
    )
    return 201, _concept_out(th)


@router.get("/{thread_id}", response=ConceptOut)
def get_concept(request, thread_id: UUID):
    return _concept_out(_get_concept(thread_id))


@router.post("/{thread_id}/messages", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def post_message(request, thread_id: UUID, payload: ConceptMessageIn):
    th = _get_concept(thread_id)
    text = payload.text.strip()
    if not text:
        raise HttpError(400, "Die Nachricht ist leer.")
    actor = actor_name(request)
    token = _user_token(request)
    if payload.use_repo_context is not None and payload.use_repo_context != th.concept_use_repo_context:
        th.concept_use_repo_context = payload.use_repo_context
        th.save(update_fields=["concept_use_repo_context"])
    use_repo = th.concept_use_repo_context
    _start_job(
        thread_id,
        "message",
        text,
        actor,
        lambda th: svc.run_turn(th, text, actor=actor, user_token=token, use_repo_context=use_repo),
    )
    return _concept_out(_get_concept(thread_id))


@router.post("/{thread_id}/retry", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def retry_with_more_context(request, thread_id: UUID):
    """Letzte Frage mit Repo-Kontext und der aktuellen Dateiauswahl erneut stellen; ersetzt die alte Antwort."""
    th = _get_concept(thread_id)
    if not (th.project and th.project.repo_path):
        raise HttpError(400, "Am Projekt ist kein „Lokaler Repo-Pfad (Worker)“ eingetragen; es gibt keinen Kontext zum Ergänzen.")
    try:
        question, _ = svc.last_exchange(th)
    except svc.ConceptError as exc:
        _raise(exc)
    token = _user_token(request)
    _start_job(thread_id, "retry", question.content, actor_name(request), lambda t: svc.retry_turn(t, user_token=token))
    return _concept_out(_get_concept(thread_id))


@router.post("/{thread_id}/archive", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def archive_concept(request, thread_id: UUID, payload: ConceptArchiveIn):
    """Konzept archivieren (aus der Liste ausblenden) oder wiederherstellen. Nichts geht verloren."""
    th = _get_concept(thread_id)
    if payload.archived and _job_running(th):
        raise HttpError(409, "Es läuft gerade eine KI-Runde. Bitte warten, bis sie fertig ist.")
    th.status = "ARCHIVED" if payload.archived else "ACTIVE"
    th.save(update_fields=["status", "updated_at"])
    return _concept_out(th)


@router.delete("/{thread_id}")
@allow_roles(ROLES_PO_ADMIN, message="Konzepte dürfen nur PRODUCT_OWNER oder ADMIN löschen.")
def delete_concept(request, thread_id: UUID):
    """Konzept mit Verlauf endgültig löschen. Daraus übernommene Threads und Tasks bleiben erhalten."""
    th = _get_concept(thread_id)
    if _job_running(th):
        raise HttpError(409, "Es läuft gerade eine KI-Runde. Bitte warten, bis sie fertig ist.")
    derived = th.derived_threads.count()
    logger.info("[Konzept %s] gelöscht von %s (%s abgeleitete Threads bleiben)", th.thread_key, actor_name(request) or "?", derived)
    th.delete()
    return {"success": True, "derived_threads_kept": derived}


@router.put("/{thread_id}/document", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_document(request, thread_id: UUID, payload: ConceptDocumentIn):
    th = _get_concept(thread_id)
    th.documentation_markdown = payload.documentation_markdown
    th.save(update_fields=["documentation_markdown", "updated_at"])
    return _concept_out(th)


@router.put("/{thread_id}/target-structure", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_target_structure(request, thread_id: UUID, payload: ConceptTargetStructureIn):
    """Ziel-Struktur nachträglich ändern. Gilt sofort für alle künftigen Läufe der Tasks des Konzepts."""
    from apps.ai_assistant.target_structure import clean_target_structure

    th = _get_concept(thread_id)
    th.target_structure = clean_target_structure(payload.target_structure)
    th.save(update_fields=["target_structure", "updated_at"])
    return _concept_out(th)


@router.post("/{thread_id}/switch-model", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def switch_model(request, thread_id: UUID, payload: ConceptSwitchModelIn):
    th = _get_concept(thread_id)
    try:
        svc.switch_model(th, payload.ai_provider, payload.ai_model, payload.reason, actor=actor_name(request))
    except svc.ConceptError as exc:
        _raise(exc)
    return _concept_out(_get_concept(thread_id))


@router.post("/{thread_id}/derive-plan", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def derive_plan(request, thread_id: UUID, payload: ConceptDeriveIn):
    _get_concept(thread_id)
    actor = actor_name(request)
    token = _user_token(request)
    instructions = payload.instructions
    _start_job(
        thread_id,
        "derive",
        instructions,
        actor,
        lambda th: svc.derive_plan(th, instructions, actor=actor, user_token=token),
    )
    return _concept_out(_get_concept(thread_id))


@router.put("/{thread_id}/plan-draft", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_plan_draft(request, thread_id: UUID, payload: ConceptPlanDraftIn):
    th = _get_concept(thread_id)
    try:
        svc.save_plan_draft(th, payload.draft, actor=actor_name(request))
    except svc.ConceptError as exc:
        _raise(exc)
    return _concept_out(th)


@router.post("/{thread_id}/check-plan", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def check_plan(request, thread_id: UUID):
    """Prüft die Dateipfade des Entwurfs gegen die Repos des Projekts (Hintergrund, Ergebnis im Entwurf)."""
    th = _get_concept(thread_id)
    if not (th.plan_draft or {}).get("draft"):
        raise HttpError(400, "Es gibt noch keinen Plan-Entwurf.")
    if (th.plan_draft or {}).get("applied"):
        raise HttpError(409, "Der Umsetzungsplan wurde bereits übernommen.")
    _start_job(thread_id, "check", "", actor_name(request), lambda t: svc.check_plan_paths(t))
    return _concept_out(_get_concept(thread_id))


@router.post("/{thread_id}/apply-plan", response=ConceptApplyOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def apply_plan(request, thread_id: UUID):
    th = _get_concept(thread_id)
    try:
        created = svc.apply_plan(th, actor=actor_name(request))
    except svc.ConceptError as exc:
        _raise(exc)
    return {"created_threads": created, "concept": _concept_out(_get_concept(thread_id))}


@router.put("/{thread_id}/situation", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def set_situation(request, thread_id: UUID, payload: ConceptSituationIn):
    """Lagebild (Lage-Thread) für dieses Konzept ein- oder ausschalten."""
    th = _get_concept(thread_id)
    th.situation_enabled = payload.enabled
    th.save(update_fields=["situation_enabled", "updated_at"])
    return _concept_out(_get_concept(thread_id))


@router.put("/{thread_id}/related", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def set_related_applications(request, thread_id: UUID, payload: ConceptRelatedIn):
    """Verwandte Anwendungen (max. 3), deren Repos die KI im Konzept lesend einbezieht."""
    from .models_applications import Application

    th = _get_concept(thread_id)
    ids = list(dict.fromkeys(str(i) for i in payload.related_application_ids))
    known = {str(a) for a in Application.objects.filter(id__in=ids).values_list("id", flat=True)}
    missing = [i for i in ids if i not in known]
    if missing:
        raise HttpError(400, f"Unbekannte Anwendung: {', '.join(missing)}")
    th.concept_related_application_ids = ids
    th.save(update_fields=["concept_related_application_ids", "updated_at"])
    return _concept_out(_get_concept(thread_id))


@router.get("/{thread_id}/repo-files", response=ConceptFileSearchOut)
def search_repo_files(request, thread_id: UUID, q: str = ""):
    """Dateien und Ordner im Projekt-Repo suchen, um sie der KI von Hand mitzugeben."""
    from apps.ai_assistant.concept_files import search_files

    items, message = search_files(_get_concept(thread_id).project, q[:200])
    return {"items": items, "message": message}


@router.put("/{thread_id}/context-paths", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def set_context_paths(request, thread_id: UUID, payload: ConceptContextPathsIn):
    """Dateien und Ordner (max. 8), die in jeder KI-Runde mit Vorrang mitgehen."""
    from apps.ai_assistant.concept_files import clean_context_paths

    th = _get_concept(thread_id)
    try:
        th.concept_context_paths = clean_context_paths(payload.paths)
    except ValueError as exc:
        raise HttpError(400, f"Dieser Pfad ist nicht erlaubt: {exc}")
    th.save(update_fields=["concept_context_paths", "updated_at"])
    return _concept_out(_get_concept(thread_id))


@router.post("/{thread_id}/verify-open-points", response=ConceptOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def verify_open_points(request, thread_id: UUID):
    """Prüfauftrag: offene „nicht geprüft“-Punkte der letzten KI-Antwort gezielt nachprüfen (Hintergrund-Runde)."""
    th = _get_concept(thread_id)
    points = svc.open_check_points(th)
    if not points:
        raise HttpError(400, "Die letzte KI-Antwort enthält keine offenen Prüfpunkte.")
    actor = actor_name(request)
    token = _user_token(request)
    text = svc.verify_prompt(points)
    _start_job(
        thread_id,
        "verify",
        text,
        actor,
        lambda t: svc.run_turn(t, text, actor=actor, user_token=token, use_repo_context=True),
    )
    return _concept_out(_get_concept(thread_id))


@router.get("/{thread_id}/situation", response=ConceptSituationPreviewOut)
def preview_situation(request, thread_id: UUID):
    """Zeigt das Lagebild, das die KI bei der nächsten Runde bekommt (ohne KI-Aufruf)."""
    from apps.ai_assistant.situation_service import build_situation

    th = _get_concept(thread_id)
    return {"text": build_situation(th.project)}


@router.post("/{thread_id}/actions", response=ConceptActionOut)
@allow_roles(ROLES_ALL_WRITE)
def execute_concept_action(request, thread_id: UUID, payload: ConceptActionIn):
    """Führt einen Aktionsvorschlag der KI aus – nur per Klick, jede Aktion höchstens einmal."""
    from apps.ai_assistant.situation_service import ActionError, execute_action

    role = actor_role(request)
    allowed = _allowed_action_roles()
    if role not in allowed:
        raise HttpError(
            403,
            f"Aktionsvorschläge im Lage-Thread dürfen nur freigegebene Rollen ausführen "
            f"({', '.join(allowed)}; aktuell: {role or 'unbekannt'}).",
        )
    th = _get_concept(thread_id)
    try:
        entry = execute_action(th, payload.message_id, payload.index, actor=actor_name(request))
    except ActionError as exc:
        raise HttpError(exc.status_code, exc.message)
    return {**entry, "concept": _concept_out(_get_concept(thread_id))}
