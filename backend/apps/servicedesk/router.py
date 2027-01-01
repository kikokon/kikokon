from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple
from uuid import UUID

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Body, Router
from ninja.errors import HttpError
from pydantic import ValidationError

from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.prompt_data import data_block
from apps.projects.models import Project
from apps.tasks.models import Task
from apps.tasks.schemas import TaskKindIn, TaskKindType
from config.auth import ROLE_ADMIN, ROLES_ALL_WRITE, allow_roles, role_exempt
from .adapters import (
    IncomingTicketData,
    InvalidTicketPayloadError,
    TicketSystemAdapter,
    UnknownTicketAdapterError,
    get_ticket_adapter,
    list_ticket_adapters,
)
from .models import ServiceDeskTicket
from .schemas import (
    AssistantHelpRequest,
    AssistantHelpResponse,
    BackfillMissingTasksItem,
    BackfillMissingTasksOut,
    CreateTaskForTicketOut,
    ServiceDeskTicketOut,
    TicketAdapterInfoOut,
    TicketArchiveOut,
)
from config.actor import actor_name

router = Router(tags=["servicedesk"])


def _severity_to_task_priority(severity: str) -> str:
    if '1_CRITICAL' in (severity or ''):
        return 'CRITICAL'
    if '2_HIGH' in (severity or ''):
        return 'HIGH'
    return 'MEDIUM'


def _serialize_ticket(t: ServiceDeskTicket) -> ServiceDeskTicketOut:
    task = t.created_task
    return ServiceDeskTicketOut(
        id=t.id,
        external_ticket_id=t.external_ticket_id,
        helix_ticket_id=t.external_ticket_id,
        title=t.title,
        description=t.description,
        submitter_email=t.submitter_email,
        ticket_type=t.ticket_type,
        severity=t.severity,
        status=t.status,
        project_id=t.project_id,
        project_name=t.project.name if t.project else None,
        created_task_id=t.created_task_id,
        created_task_key=(task.task_key or None) if task else None,
        created_task_title=task.title if task else None,
        created_task_status=task.status if task else None,
        is_archived=t.is_archived,
        archived_at=t.archived_at,
        ai_reproduction_analysis=t.ai_reproduction_analysis,
        faq_solution_proposal=t.faq_solution_proposal,
        deep_link_target_route=t.deep_link_target_route,
        deep_link_prefilled_state=t.deep_link_prefilled_state or {},
        created_at=t.created_at,
        updated_at=t.updated_at,
    )


def _format_ticket_task_description(
    external_ticket_id: str,
    submitter_email: str,
    problem_description: str,
    analysis_text: str,
    target_route: str,
    source_reference: Optional[str] = None,
) -> str:
    """Einheitliches Format für die Task-Beschreibung aus Service-Desk-Tickets."""
    origin = source_reference or f"Service-Desk-Ticket `{external_ticket_id}`"
    return (
        f"Übernommen aus {origin} ({submitter_email})\n\n"
        f"### Problembeschreibung:\n{problem_description}\n\n"
        f"### KI-Support-Analyse & Reproduktionsschritte:\n{analysis_text}\n\n"
        f"### Deep-Link zur Maske:\n{target_route}"
    )


def _create_task_for_ticket(ticket: ServiceDeskTicket, task_kind: TaskKindType = "UMSETZUNG") -> Task:
    """Erzeugt den zugehörigen Entwicklungs-Task für ein bestehendes Ticket und übernimmt Anhänge."""
    project = ticket.project or Project.objects.filter(is_self=True).first()
    task = Task.objects.create(
        task_kind=task_kind,
        title=f"🎫 {ticket.external_ticket_id}: {ticket.title}",
        description=_format_ticket_task_description(
            ticket.external_ticket_id,
            ticket.submitter_email,
            ticket.description,
            ticket.ai_reproduction_analysis or "",
            ticket.deep_link_target_route or "/tasks",
        ),
        priority=_severity_to_task_priority(ticket.severity),
        category='GENERAL',
        required_skill='systematic-debugging',
        project=project,
        tags=['service-desk', ticket.ticket_type.lower(), ticket.external_ticket_id.lower()],
    )
    update_fields = ["created_task", "updated_at"]
    ticket.created_task = task
    if ticket.project_id is None and project is not None:
        ticket.project = project
        update_fields.append("project")
    if ticket.status in ("NEW", "IN_ANALYSIS"):
        ticket.status = "TASK_CREATED"
        update_fields.append("status")
    ticket.save(update_fields=update_fields)
    ticket.attachments.filter(task__isnull=True).update(task=task)
    return task


# ==============================================================================
# F-16 & F-17 & F-18: Allgemeine Ticketsystem-Schnittstelle & Service-Desk-API
# ==============================================================================

@router.get("/adapters", response=List[TicketAdapterInfoOut])
def list_adapters(request):
    """Alle registrierten Ticketsystem-Adapter abrufen."""
    return [TicketAdapterInfoOut(**adapter.describe()) for adapter in list_ticket_adapters()]


@router.get("/tickets", response=List[ServiceDeskTicketOut])
@allow_roles(ROLE_ADMIN)
def list_tickets(
    request,
    project_id: Optional[UUID] = None,
    status: Optional[str] = None,
    include_archived: bool = False,
):
    """Alle übernommenen Service-Desk-Tickets abrufen (standardmäßig ohne archivierte Tickets)."""
    reconcile_orphaned_analyses()
    qs = ServiceDeskTicket.objects.select_related('project', 'created_task').all()
    if not include_archived:
        qs = qs.filter(is_archived=False)
    if project_id:
        qs = qs.filter(project_id=project_id)
    if status:
        qs = qs.filter(status=status)

    return [_serialize_ticket(t) for t in qs]


@router.post("/tickets/backfill-missing-tasks", response=BackfillMissingTasksOut)
@allow_roles(ROLES_ALL_WRITE)
def backfill_missing_tasks(
    request,
    dry_run: bool = True,
    project_id: Optional[UUID] = None,
):
    """
    Idempotenter Bulk-Backfill für aktive (nicht archivierte) Tickets ohne verknüpften Task.
    Standardmäßig im sicheren Dry-Run-Modus (`dry_run=True`) als Vorschau für Human-in-the-Loop.
    """
    missing_qs = ServiceDeskTicket.objects.filter(
        created_task__isnull=True,
        is_archived=False,
    )
    if project_id:
        missing_qs = missing_qs.filter(project_id=project_id)

    missing_tickets = list(missing_qs.order_by("created_at"))
    affected_ids = [t.id for t in missing_tickets]

    if dry_run:
        return BackfillMissingTasksOut(
            dry_run=True,
            missing_count=len(affected_ids),
            created_count=0,
            ticket_ids=affected_ids,
            items=[
                BackfillMissingTasksItem(
                    ticket_id=t.id,
                    external_ticket_id=t.external_ticket_id,
                    helix_ticket_id=t.external_ticket_id,
                    title=t.title,
                    status=t.status,
                )
                for t in missing_tickets
            ],
        )

    created_items: List[BackfillMissingTasksItem] = []
    for tid in affected_ids:
        with transaction.atomic():
            ticket = ServiceDeskTicket.objects.select_for_update().filter(id=tid).first()
            if not ticket or ticket.created_task_id or ticket.is_archived:
                continue
            task = _create_task_for_ticket(ticket)
            created_items.append(
                BackfillMissingTasksItem(
                    ticket_id=ticket.id,
                    external_ticket_id=ticket.external_ticket_id,
                    helix_ticket_id=ticket.external_ticket_id,
                    title=ticket.title,
                    status=ticket.status,
                    task_id=task.id,
                    task_key=task.task_key or None,
                )
            )

    return BackfillMissingTasksOut(
        dry_run=False,
        missing_count=len(affected_ids),
        created_count=len(created_items),
        ticket_ids=[item.ticket_id for item in created_items],
        items=created_items,
    )


@router.post("/tickets/{ticket_id}/archive", response=TicketArchiveOut)
@allow_roles(ROLES_ALL_WRITE)
def toggle_archive_ticket(request, ticket_id: UUID, archived: bool = True):
    """Ein Service-Desk-Ticket archivieren oder wiederherstellen (orthogonal zum Ticket-Status)."""
    ticket = get_object_or_404(ServiceDeskTicket, id=ticket_id)
    ticket.is_archived = archived
    ticket.archived_at = timezone.now() if archived else None
    ticket.save(update_fields=["is_archived", "archived_at", "updated_at"])
    return TicketArchiveOut(
        id=ticket.id,
        is_archived=ticket.is_archived,
        archived_at=ticket.archived_at,
    )


@router.post("/tickets/{ticket_id}/create-task", response=CreateTaskForTicketOut)
@allow_roles(ROLES_ALL_WRITE)
def create_task_for_ticket(request, ticket_id: UUID, task_kind: TaskKindType = "UMSETZUNG"):
    """
    Erstellt idempotent den fehlenden Entwicklungs-Task für ein bestehendes Ticket.
    Existiert bereits ein verknüpfter Task, wird kein Duplikat angelegt (`created=False`).
    """
    with transaction.atomic():
        ticket = get_object_or_404(ServiceDeskTicket.objects.select_for_update(), id=ticket_id)
        if ticket.created_task_id:
            task = ticket.created_task
            return CreateTaskForTicketOut(
                ticket_id=ticket.id,
                task_id=task.id,
                task_key=task.task_key or None,
                task_title=task.title,
                created=False,
                ticket=_serialize_ticket(ticket),
            )

        task = _create_task_for_ticket(ticket, task_kind)
        return CreateTaskForTicketOut(
            ticket_id=ticket.id,
            task_id=task.id,
            task_key=task.task_key or None,
            task_title=task.title,
            created=True,
            ticket=_serialize_ticket(ticket),
        )


def _is_notaus_active(task_id: Optional[UUID]) -> bool:
    """Prüft frisch aus der DB, ob Task, Thread oder Projekt per Not-Aus (is_paused) gestoppt wurde."""
    if not task_id:
        return False
    t = Task.objects.select_related("project", "thread").filter(id=task_id).first()
    if not t:
        return False
    return bool(
        t.is_paused
        or (t.thread and t.thread.is_paused)
        or (t.project and t.project.is_paused)
    )


ANALYSIS_RUNNING_PREFIX = "⏳"
# So lange darf ein Ticket „läuft“ melden, ohne dass ein KI-Lauf dazu offen ist; danach gilt die Analyse als verwaist
ANALYSIS_ORPHAN_MINUTES = 3
# Bisheriges Verhalten ohne Auswahl und ohne Route: Google Antigravity CLI, bei Fehlschlag Claude
LEGACY_ANALYSIS_CLIS = [("agy", 300), ("claude", 180)]
LEGACY_ANALYSIS_LABEL = "Google Antigravity CLI (bei Fehlschlag Claude Code CLI)"
# Teilstring des alten und des neuen Labels: laufende Analysen aus der Zeit vor TW-492 behalten den Fallback
LEGACY_ANALYSIS_MARKER = "Antigravity CLI (bei Fehlschlag Claude Code CLI)"


def resolve_ticket_analysis(profile_id: str) -> Tuple[List[Tuple[str, int]], str, str]:
    """Welche CLI die Ticket-Analyse fährt: (Liste aus (CLI oder Profil, Zeitlimit), Anzeigename, Fehler).

    Reihenfolge: Auswahl am Ticket, sonst Route „SERVICEDESK“ aus den Einstellungen, sonst das alte Verhalten.
    Eine ungültige Auswahl ist ein Fehler; eine ungültige Route fällt still auf das alte Verhalten zurück.
    """
    requested = (profile_id or "").strip()
    chosen, from_route = requested, False
    if not chosen:
        try:
            from apps.system_settings.models import SystemSettings

            chosen = str((SystemSettings.get_solo().ai_worker_routes or {}).get("SERVICEDESK") or "").strip()
            from_route = bool(chosen)
        except Exception:
            chosen = ""
    if chosen:
        profile, _adapter, error = WorkerService().resolve_cli_profile(chosen, "TROUBLESHOOT")
        if not error and profile and str(profile.get("id")) == chosen:
            return [(chosen, 300)], str(profile.get("name") or chosen), ""
        if not from_route:
            return [], "", error or "Unbekanntes Worker-Profil für die KI-Analyse."
    return list(LEGACY_ANALYSIS_CLIS), LEGACY_ANALYSIS_LABEL, ""


def reconcile_orphaned_analyses() -> int:
    """Meldet ein Ticket „läuft“, obwohl kein KI-Lauf dazu mehr offen ist (Neustart, abgebrochener Lauf), gilt die Analyse als nicht abgeschlossen."""
    from datetime import timedelta

    from apps.ai_assistant.models import AgentExecutionRun

    cutoff = timezone.now() - timedelta(minutes=ANALYSIS_ORPHAN_MINUTES)
    open_runs = AgentExecutionRun.objects.filter(status="PENDING").values("task_id")
    return ServiceDeskTicket.objects.filter(
        ai_reproduction_analysis__startswith=ANALYSIS_RUNNING_PREFIX, updated_at__lt=cutoff
    ).exclude(created_task_id__in=open_runs).update(
        ai_reproduction_analysis=(
            "KI-Analyse wurde nicht abgeschlossen (Neustart des Backends oder abgebrochener Lauf). "
            "Das Ticket und der Task sind angelegt; die Analyse lässt sich am Task mit der KI nachholen."
        ),
        faq_solution_proposal="Keine KI-Analyse vorhanden.",
    )


def build_ticket_analysis_prompt(project_name: str, title: str, description: str, target_route: str) -> str:
    ticket_data = data_block(f"Titel: {title}\nBeschreibung: {description}\nZielkomponente / Route: {target_route}")
    return (
        f"Du agierst als Senior-Software-Engineer & KI-Support-Analyst im Projekt '{project_name or 'KIKokon'}'.\n"
        f"Ein Störungsticket ist eingegangen:\n"
        f"{ticket_data}\n\n"
        f"Aufgabe (suche gezielt per grep/rg in maximal 3–4 Schritten nach der betroffenen Route/Komponente, ohne das ganze Repo zu scannen, und antworte kompakt auf Deutsch):\n"
        f"1. **Root-Cause-Analyse im Code:** Nenne konkrete Dateipfade, Funktionen und die technische Ursache.\n"
        f"2. **Konkreter Lösungsvorschlag / Code-Fix:** Zeige den gezielten Fix (Code-Snippet oder Diff).\n"
        f"3. **Verifikation & 1st-Level-FAQ:** Kurz, wie der Fix geprüft wird und was der Support vorab prüfen/antworten kann."
    )


def start_ticket_analysis_run(
    ticket: ServiceDeskTicket,
    task: Task,
    prompt: str,
    repo_cwd: Optional[str],
    cli: str,
    timeout_sec: int,
    actor: str = "",
    second_try: bool = False,
):
    """Reiht die Ticket-Analyse als KI-Lauf ein. Sie erscheint unter „KI-Läufe“ und in der Prompt-Historie."""
    from apps.ai_assistant.router import start_background_cli_run

    title = (
        f"Service-Desk-Analyse {ticket.external_ticket_id}"
        f"{' (zweiter Versuch)' if second_try else ''}: {ticket.title}"
    )
    return start_background_cli_run(
        task=task,
        cli=cli,
        prompt=prompt,
        timeout_sec=timeout_sec,
        auto_wake=True,
        use_repo_context=bool(repo_cwd),
        use_isolated_worktree=False,
        cwd=repo_cwd,
        repo_override=repo_cwd,
        actor=actor or "Service Desk",
        skill="systematic-debugging",
        title=title[:255],
        post_process="servicedesk_ticket",
        read_only_refinement=True,  # lesende Analyse: kein Worktree, keine Statusprüfung des Tasks
    )


def apply_ticket_analysis_result(task: Task, res: dict) -> None:
    """Nachbearbeitung des KI-Laufs: schreibt das Ergebnis ans Ticket und in die Task-Beschreibung."""
    ticket = ServiceDeskTicket.objects.select_related("project").filter(created_task=task).first()
    if ticket is None:
        return
    if _is_notaus_active(task.id):
        ServiceDeskTicket.objects.filter(id=ticket.id).update(
            ai_reproduction_analysis="🛑 Not-Aus während der Hintergrundanalyse aktiviert – Vorgang gestoppt."
        )
        return
    output = (res.get("output") or "").strip()
    if res.get("success") and output:
        analysis_text = f"_Analyse mit {res.get('model') or res.get('cli') or 'KI'}_\n\n{output}"
        faq = "Analyse abgeschlossen – siehe Root-Cause & Fix in der Ticket-Beschreibung."
    else:
        project = ticket.project
        repo_cwd = (project.repo_path or "").strip() if project and project.repo_path else None
        second_cli, second_timeout = LEGACY_ANALYSIS_CLIS[1]
        # Der Wartetext nennt die alte Reihenfolge nur, wenn weder am Ticket noch per Route ein Modell gewählt wurde
        if LEGACY_ANALYSIS_MARKER in (ticket.ai_reproduction_analysis or "") and repo_cwd:
            # Altes Verhalten ohne Auswahl: nach einem Fehlschlag der Google Antigravity CLI einmal Claude im Repo versuchen
            prompt = build_ticket_analysis_prompt(
                project.name if project else "", ticket.title, ticket.description, ticket.deep_link_target_route
            )
            start_ticket_analysis_run(ticket, task, prompt, repo_cwd, second_cli, second_timeout, second_try=True)
            ServiceDeskTicket.objects.filter(id=ticket.id).update(
                ai_reproduction_analysis=f"{ANALYSIS_RUNNING_PREFIX} Erster Versuch fehlgeschlagen, zweiter Versuch mit Claude Code CLI läuft..."
            )
            return
        analysis_text = f"KI-Analyse konnte nicht abgeschlossen werden ({res.get('error') or 'Worker nicht erreichbar'})."
        faq = "Keine KI-Analyse vorhanden."
    ServiceDeskTicket.objects.filter(id=ticket.id).update(
        ai_reproduction_analysis=analysis_text, faq_solution_proposal=faq
    )
    Task.objects.filter(id=task.id).update(
        description=_format_ticket_task_description(
            ticket.external_ticket_id,
            ticket.submitter_email,
            ticket.description,
            analysis_text,
            ticket.deep_link_target_route,
        )
    )


def _resolve_ticket_project(project_id: Optional[UUID]) -> Optional[Project]:
    if project_id:
        return get_object_or_404(Project, id=project_id)
    return Project.objects.filter(is_self=True).first()


def _prepare_ticket_ai_analysis(
    project: Optional[Project],
    existing_ticket: Optional[ServiceDeskTicket],
    incoming: IncomingTicketData,
) -> Tuple[str, str, Optional[str], List[Tuple[str, int]]]:
    ai_reproduction = existing_ticket.ai_reproduction_analysis if existing_ticket else ""
    faq_proposal = existing_ticket.faq_solution_proposal if existing_ticket else ""
    async_prompt: Optional[str] = None
    analysis_clis: List[Tuple[str, int]] = []

    if not (incoming.auto_reproduce_with_ai and not ai_reproduction):
        return ai_reproduction, faq_proposal, async_prompt, analysis_clis

    analysis_clis, analysis_label, analysis_error = resolve_ticket_analysis(incoming.ai_profile_id)
    if analysis_error:
        raise HttpError(400, analysis_error)

    is_paused = bool(
        (project and project.is_paused)
        or (existing_ticket and existing_ticket.created_task and existing_ticket.created_task.is_paused)
    )
    if is_paused:
        return (
            "🛑 Not-Aus aktiv: KI-Hintergrundanalyse wurde für dieses Projekt/Ticket gestoppt.",
            "KI-Analyse deaktiviert, solange der Not-Aus aktiv ist.",
            None,
            [],
        )

    async_prompt = build_ticket_analysis_prompt(
        project.name if project else "",
        incoming.title,
        incoming.description,
        incoming.target_route,
    )
    ai_reproduction = (
        f"{ANALYSIS_RUNNING_PREFIX} KI-Code-Analyse läuft als KI-Lauf im Hintergrund "
        f"(Worker, {analysis_label}). Stand unter „KI-Läufe“."
    )
    faq_proposal = "Wird nach Abschluss der Hintergrundanalyse ergänzt."
    return ai_reproduction, faq_proposal, async_prompt, analysis_clis


def _get_or_create_task_for_incoming(
    adapter: TicketSystemAdapter,
    incoming: IncomingTicketData,
    project: Optional[Project],
    existing_ticket: Optional[ServiceDeskTicket],
    ai_reproduction: str,
    task_kind: TaskKindType,
) -> Task:
    if existing_ticket and existing_ticket.created_task:
        return existing_ticket.created_task

    return Task.objects.create(
        task_kind=task_kind,
        title=adapter.format_task_title(incoming),
        description=_format_ticket_task_description(
            incoming.external_ticket_id,
            incoming.submitter_email,
            incoming.description,
            ai_reproduction,
            incoming.target_route,
            source_reference=adapter.format_source_reference(incoming),
        ),
        priority=_severity_to_task_priority(incoming.severity),
        category='GENERAL',
        required_skill='systematic-debugging',
        project=project,
        tags=adapter.format_task_tags(incoming),
    )


def ingest_ticket_from_adapter(
    request,
    adapter: TicketSystemAdapter,
    raw_payload: Mapping[str, Any],
) -> ServiceDeskTicket:
    """Normalisiert eingehende Webhook-Daten per Adapter und legt Ticket + Task idempotent an."""
    try:
        task_kind = TaskKindIn.model_validate(raw_payload).task_kind
        incoming = adapter.parse_webhook(raw_payload, headers=dict(request.headers))
    except ValidationError as exc:
        raise HttpError(422, "Die Task-Art muss UMSETZUNG oder PRUEFUNG sein.") from exc
    except InvalidTicketPayloadError as exc:
        raise HttpError(422, str(exc)) from exc

    project = _resolve_ticket_project(incoming.project_id)
    existing_ticket = ServiceDeskTicket.objects.select_related('created_task').filter(
        external_ticket_id=incoming.external_ticket_id
    ).first()

    ai_reproduction, faq_proposal, async_prompt, analysis_clis = _prepare_ticket_ai_analysis(
        project=project,
        existing_ticket=existing_ticket,
        incoming=incoming,
    )
    task = _get_or_create_task_for_incoming(
        adapter=adapter,
        incoming=incoming,
        project=project,
        existing_ticket=existing_ticket,
        ai_reproduction=ai_reproduction,
        task_kind=task_kind,
    )

    ticket, _ = ServiceDeskTicket.objects.update_or_create(
        external_ticket_id=incoming.external_ticket_id,
        defaults={
            "title": incoming.title,
            "description": incoming.description,
            "submitter_email": incoming.submitter_email,
            "ticket_type": incoming.ticket_type,
            "severity": incoming.severity,
            "status": "TASK_CREATED",
            "project": project,
            "created_task": task,
            "ai_reproduction_analysis": ai_reproduction,
            "faq_solution_proposal": faq_proposal,
            "deep_link_target_route": incoming.target_route,
            "deep_link_prefilled_state": incoming.prefilled_state,
        },
    )

    if async_prompt and analysis_clis:
        repo_cwd = project.repo_path.strip() if (project and project.repo_path) else None
        cli, timeout_sec = analysis_clis[0]
        start_ticket_analysis_run(
            ticket,
            task,
            async_prompt,
            repo_cwd,
            cli,
            timeout_sec,
            actor=actor_name(request),
        )

    return ticket


@router.post("/webhook/{adapter_id}", auth=None, response={201: ServiceDeskTicketOut})
@role_exempt("Eingehender Service-Desk-Webhook; geschützt durch verify_webhook_secret (X-Webhook-Secret).")
def receive_ticket_webhook(request, adapter_id: str, payload: Dict[str, Any] = Body(...)):
    """
    Allgemeiner, idempotenter Webhook-Endpunkt, über den jedes Ticketsystem mit KIKokon spricht
    (TW-508). Standard ist der generische JSON-Adapter ``generic``; optionale Adapter aus
    ``adapters.optional`` sind unter ihrer Kennung bzw. ihren Aliasen erreichbar.
    - Prüft zuerst X-Webhook-Secret über verify_webhook_secret
    - Löst anschließend den gewählten Adapter auf und übernimmt das Ticket normalisiert
    """
    from config.auth import verify_webhook_secret

    verify_webhook_secret(request)
    try:
        adapter = get_ticket_adapter(adapter_id)
    except UnknownTicketAdapterError as exc:
        raise HttpError(404, str(exc)) from exc

    ticket = ingest_ticket_from_adapter(request, adapter, payload)
    return 201, _serialize_ticket(ticket)


# ==============================================================================
# F-19: In-App KI-Bedienungs-Assistent (Hilfe zur Anwendung)
# ==============================================================================

@router.post("/assistant/help", response=AssistantHelpResponse)
@allow_roles(ROLES_ALL_WRITE)
def get_user_assistant_help(request, payload: AssistantHelpRequest):
    """
    Kontextbezogener In-App KI-Chatbot für Fragen zur Bedienung von KIKokon.
    """
    q = payload.user_query.lower()

    # Intelligente Kurzantworten für häufige Workflows
    if "thread" in q or "epic" in q:
        return AssistantHelpResponse(
            answer="Feature-Threads sind thematische Streams (wie moderne Epics), die zusammenhängende Tasks bündeln. Du kannst unter 'Projekte & Threads' mit Klick auf 'Neuer Thread' einen Stream eröffnen und dort das KI-Ziel vorgeben.",
            quick_tips=["Threads erben Ziele an Tasks", "Mit Klick auf 'Abnahme' kannst du das Sign-Off Protokoll erzeugen"],
            deep_link_route="/projects",
        )
    if "not-aus" in q or "pause" in q:
        return AssistantHelpResponse(
            answer="Der Not-Aus Schalter befindet sich sowohl im Header jedes Projekts ('Not-Aus (Pause)') als auch bei jedem Thread und jedem einzelnen Task. Wenn aktiv, stoppt die KI sofort jegliche Ausführung.",
            quick_tips=["Not-Aus auf Projektebene friert alle Agenten des Projekts ein", "Tasks werden durchgestrichen dargestellt"],
            deep_link_route="/tasks",
        )
    if "cve" in q or "dsgvo" in q or "sicherheit" in q:
        return AssistantHelpResponse(
            answer="Unter dem Menüpunkt 'DSGVO & CVE' findest du das Verarbeitungsverzeichnis (Art. 30 DSGVO) sowie alle gemeldeten Schwachstellen. Für kritische CVEs wird automatisch ein Behebungs-Task angelegt.",
            quick_tips=["Verarbeitungsverzeichnis führt alle Datenflüsse", "Dependabot kann Alerts per Webhook senden"],
            deep_link_route="/compliance",
        )
    return AssistantHelpResponse(
        answer=f"Zu deiner Frage '{payload.user_query}': KIKokon unterstützt dich im gesamten Lebenszyklus von Vorhaben (PRM) über die KI-Entwicklung mit Not-Aus-Schaltern bis hin zu Abnahmeprotokollen und Service-Desk-Tickets.",
        quick_tips=["Nutze @antigravity oder @claude in Task-Kommentaren", "Schau ins 'Agile Backlog & Burndown Status' Widget"],
        deep_link_route="/",
    )
