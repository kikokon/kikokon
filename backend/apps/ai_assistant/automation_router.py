"""API des Automatiklaufs (Phase 6.1). Alle Aufrufe laufen über die Anmeldung der API (Token oder Sitzung)."""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.ai_assistant.schemas import CiDetailsOut
from apps.tasks.models import Task
from config.legacy_names import request_header

router = Router()


class AutomationRunOut(Schema):
    id: UUID
    task_id: UUID
    task_key: str = ""
    task_title: str = ""
    task_status: str = ""
    state: str
    step: str
    step_label: str = ""
    steps: List[Dict[str, Any]] = []
    halt_code: str = ""
    halt_reason: str = ""
    halt_actions: List[Dict[str, str]] = []
    profile_id: str = ""
    only_profile: bool = False
    instruction: str = ""
    execution_run_id: Optional[UUID] = None
    worktree_path: str = ""
    branch: str = ""
    base_branch: str = ""
    pr_number: Optional[int] = None
    pr_url: str = ""
    # Angaben zum fehlgeschlagenen CI-Stand bei Halt CI_FAILED (TW-403)
    ci_failure: Optional[CiDetailsOut] = None
    # Offene Rückfrage der KI, an der der Lauf hält (Antwort direkt am Task möglich)
    question: Optional[Dict[str, Any]] = None
    delivery: Dict[str, Any] = {}
    history: List[Dict[str, Any]] = []
    triggered_by: str = ""
    created_at: datetime
    updated_at: datetime
    finished_at: Optional[datetime] = None


class AutomationTaskStateOut(Schema):
    can_start: bool
    block_reason: str = ""
    run: Optional[AutomationRunOut] = None


class AutomationStartIn(Schema):
    profile_id: str = Field("", max_length=64)
    only_profile: bool = False
    instruction: str = Field("", max_length=8000)


class AutomationActionIn(Schema):
    action: str = Field(..., max_length=40)
    # None = Profil bleibt; "" = Route „Umsetzung“; sonst Wechsel auf dieses Worker-Profil
    profile_id: Optional[str] = Field(None, max_length=64)
    only_profile: Optional[bool] = None


def _actor(request) -> str:
    return (getattr(request, "tw_username", "") or request_header(request, "User") or "").strip()


def _runs():
    return AutomationRun.objects.select_related("task")


def _out(run: AutomationRun) -> Dict[str, Any]:
    return automation.serialize(automation.refresh(run))


def _resume_orphans() -> None:
    try:
        automation.resume_orphaned_automation_runs()
    except Exception:  # die Anzeige darf an der Wiederaufnahme nie scheitern
        automation.logger.exception("Wiederaufnahme der Automatikläufe fehlgeschlagen")


@router.get("/runs", response=List[AutomationRunOut])
def list_automation_runs(request, task_id: Optional[UUID] = None, project_id: Optional[UUID] = None, open_only: bool = False):
    """Automatikläufe, neueste zuerst."""
    _resume_orphans()
    qs = _runs()
    if task_id:
        qs = qs.filter(task_id=task_id)
    if project_id:
        qs = qs.filter(task__project_id=project_id)
    if open_only:
        qs = qs.filter(state__in=AutomationRun.OPEN_STATES)
    return [_out(run) for run in qs[:50]]


@router.get("/tasks/{task_id}", response=AutomationTaskStateOut)
def get_task_automation(request, task_id: UUID):
    """Offener (sonst letzter) Automatiklauf des Tasks und ob ein neuer starten kann."""
    _resume_orphans()
    task = get_object_or_404(Task.objects.select_related("project", "application"), id=task_id)
    run = automation.open_run_for(task) or _runs().filter(task=task).first()
    data = _out(run) if run else None
    reason = automation.start_block_reason(task)
    return {"can_start": reason is None, "block_reason": reason or "", "run": data}


@router.post("/tasks/{task_id}/start", response=AutomationRunOut)
def start_task_automation(request, task_id: UUID, payload: Optional[AutomationStartIn] = None):
    """Startet den Automatiklauf: bis zum Pull-Request, Halt vor „PR mergen“."""
    task = get_object_or_404(Task.objects.select_related("project", "application"), id=task_id)
    payload = payload or AutomationStartIn()
    try:
        run = automation.start_run(
            task,
            actor=_actor(request),
            profile_id=payload.profile_id,
            only_profile=payload.only_profile,
            instruction=payload.instruction,
        )
    except automation.AutomationError as exc:
        raise HttpError(409, str(exc))
    return _out(_runs().get(pk=run.pk))


@router.get("/runs/{run_id}", response=AutomationRunOut)
def get_automation_run(request, run_id: UUID):
    _resume_orphans()
    return _out(get_object_or_404(_runs(), id=run_id))


@router.post("/runs/{run_id}/action", response=AutomationRunOut)
def act_on_automation_run(request, run_id: UUID, payload: AutomationActionIn):
    """Beantwortet einen Halt (fortsetzen, wiederholen, abgleichen …) oder bricht den Lauf ab."""
    run = get_object_or_404(_runs(), id=run_id)
    try:
        automation.apply_action(
            run, payload.action, actor=_actor(request),
            profile_id=payload.profile_id, only_profile=payload.only_profile,
        )
    except automation.AutomationError as exc:
        raise HttpError(409, str(exc))
    return _out(_runs().get(pk=run.pk))


# ---------------------------------------------------------------------------
# Automatiklauf für ein Konzept (Phase 6.2)
# ---------------------------------------------------------------------------

class ConceptAutomationRunOut(Schema):
    id: UUID
    thread_id: UUID
    state: str
    profile_id: str = ""
    profile_name: str = ""
    only_profile: bool = False
    current_task_id: Optional[UUID] = None
    current_task_key: str = ""
    current_task_title: str = ""
    current_step_label: str = ""
    halt_code: str = ""
    halt_reason: str = ""
    halt_actions: List[Dict[str, str]] = []
    skipped_task_ids: List[str] = []
    history: List[Dict[str, Any]] = []
    triggered_by: str = ""
    created_at: datetime
    updated_at: datetime
    finished_at: Optional[datetime] = None


class ConceptAutomationPreviewOut(Schema):
    thread_id: UUID
    thread_key: str = ""
    title: str = ""
    can_start: bool
    block_reason: str = ""
    default_profile: Dict[str, str] = {}
    releases: List[Dict[str, Any]] = []
    tasks: List[Dict[str, Any]] = []
    open_count: int = 0
    checkpoints: List[str] = []
    warnings: List[str] = []
    run: Optional[ConceptAutomationRunOut] = None


class ConceptAutomationStartIn(Schema):
    profile_id: str = Field("", max_length=64)
    only_profile: bool = False


class ConceptAutomationActionIn(Schema):
    action: str = Field(..., max_length=40)
    # None = Profil bleibt; "" = Route „Umsetzung“; sonst Wechsel auf dieses Worker-Profil
    profile_id: Optional[str] = Field(None, max_length=64)
    only_profile: bool = False


def _concept(thread_id: UUID):
    from apps.projects.models import ProjectThread

    return get_object_or_404(
        ProjectThread.objects.select_related("project").prefetch_related("blocked_by"), id=thread_id
    )


@router.get("/concepts/{thread_id}", response=ConceptAutomationPreviewOut)
def prepare_concept_automation(request, thread_id: UUID):
    """„Automatiklauf vorbereiten“: Reihenfolge, Ziel-Release, Worker-Profil, Freigabepunkte und laufender Lauf."""
    from apps.ai_assistant import concept_automation

    _resume_orphans()
    return concept_automation.preview(_concept(thread_id))


@router.post("/concepts/{thread_id}/start", response=ConceptAutomationPreviewOut)
def start_concept_automation(request, thread_id: UUID, payload: Optional[ConceptAutomationStartIn] = None):
    """Startet den Automatiklauf fürs Konzept: Task für Task, jeweils mit Halt vor „PR mergen“."""
    from apps.ai_assistant import concept_automation

    thread = _concept(thread_id)
    payload = payload or ConceptAutomationStartIn()
    try:
        concept_automation.start_run(
            thread, actor=_actor(request), profile_id=payload.profile_id, only_profile=payload.only_profile
        )
    except automation.AutomationError as exc:
        raise HttpError(409, str(exc))
    return concept_automation.preview(thread)


@router.post("/concept-runs/{run_id}/action", response=ConceptAutomationPreviewOut)
def act_on_concept_automation(request, run_id: UUID, payload: ConceptAutomationActionIn):
    """Beantwortet einen Halt des Konzept-Laufs (fortsetzen, Task überspringen, auch mit Profilwechsel) oder bricht ihn ab."""
    from apps.ai_assistant import concept_automation
    from apps.ai_assistant.models import ConceptAutomationRun

    run = get_object_or_404(
        ConceptAutomationRun.objects.select_related("thread__project", "current_task", "current_run"), id=run_id
    )
    try:
        concept_automation.apply_action(
            run, payload.action, actor=_actor(request),
            profile_id=payload.profile_id, only_profile=payload.only_profile,
        )
    except automation.AutomationError as exc:
        raise HttpError(409, str(exc))
    return concept_automation.preview(_concept(run.thread_id))


# ---------------------------------------------------------------------------
# Automatiklauf für ein Release – Projekt- und Anwendungs-Releases (TW-346)
# ---------------------------------------------------------------------------

RELEASE_RUN_ROLES = ("PRODUCT_OWNER", "ADMIN")


class ReleaseAutomationRunOut(Schema):
    id: UUID
    release_id: UUID
    state: str
    profile_id: str = ""
    profile_name: str = ""
    only_profile: bool = False
    merge_rule: str = "MANUAL"
    target_task_id: Optional[UUID] = None
    target_task_key: str = ""
    target_task_title: str = ""
    # Gespeicherte Laufgrenze gilt nicht mehr (Zieltask gelöscht oder in ein anderes Release verschoben)
    target_problem: str = ""
    pause_requested: bool = False
    current_task_id: Optional[UUID] = None
    current_task_key: str = ""
    current_task_title: str = ""
    current_run_id: Optional[UUID] = None
    current_step_label: str = ""
    halt_code: str = ""
    halt_reason: str = ""
    halt_actions: List[Dict[str, str]] = []
    progress: Dict[str, Any] = {}
    skipped_task_ids: List[str] = []
    build_gate: Optional[Dict[str, Any]] = None
    history: List[Dict[str, Any]] = []
    triggered_by: str = ""
    created_at: datetime
    updated_at: datetime
    finished_at: Optional[datetime] = None


class ReleaseAutomationStatusOut(Schema):
    release_id: UUID
    version: str = ""
    project_id: Optional[UUID] = None
    application_id: Optional[UUID] = None
    can_start: bool
    block_reason: str = ""
    auto_merge_enabled: bool = True
    available_merge_rules: List[str] = Field(default_factory=lambda: ["MANUAL", "AUTO_AFTER_CI"])
    default_profile: Dict[str, str] = {}
    available_profiles: List[Dict[str, Any]] = []
    tasks: List[Dict[str, Any]] = []
    checkpoints: List[str] = []
    run: Optional[ReleaseAutomationRunOut] = None


class ReleaseAutomationStartIn(Schema):
    profile_id: str = Field("", max_length=64)
    only_profile: bool = False
    # Bis einschließlich zu diesem Task (leer = ganzes Release)
    target_task_id: Optional[UUID] = None
    merge_rule: str = Field("MANUAL", max_length=16)


class ReleaseAutomationActionIn(Schema):
    action: str = Field(..., max_length=40)
    profile_id: Optional[str] = Field(None, max_length=64)
    only_profile: Optional[bool] = None
    # None = Laufgrenze bleibt; "" = ganzes Release; sonst neuer Zieltask (nur bei „Fortsetzen“)
    target_task_id: Optional[str] = Field(None, max_length=64)


def _require_release_po(request) -> None:
    role = str(getattr(request, "tw_role", "") or "").strip().upper()
    if role not in RELEASE_RUN_ROLES:
        raise HttpError(403, "Die Steuerung des Release-Automatiklaufs erfordert die Rolle PRODUCT_OWNER oder ADMIN.")


def _release(release_id: UUID):
    from apps.projects.models import ProjectRelease

    return get_object_or_404(ProjectRelease.objects.select_related("project", "application"), id=release_id)


def _release_status(release) -> Dict[str, Any]:
    from apps.ai_assistant import release_automation

    data = release_automation.status(release)
    data["project_id"] = release.project_id
    data["application_id"] = release.application_id
    return data


def _release_run(run_id: UUID):
    from apps.ai_assistant.models import ReleaseAutomationRun

    return get_object_or_404(
        ReleaseAutomationRun.objects.select_related(
            "release__project", "release__application", "current_task", "current_run", "target_task",
        ),
        id=run_id,
    )


@router.get("/releases/{release_id}", response=ReleaseAutomationStatusOut)
def get_release_automation(request, release_id: UUID):
    """Reihenfolge, Zustand je Task und aktueller Lauf des Releases – nur lesen, startet nichts."""
    _resume_orphans()
    return _release_status(_release(release_id))


@router.post("/releases/{release_id}/start", response=ReleaseAutomationStatusOut)
def start_release_automation(request, release_id: UUID, payload: Optional[ReleaseAutomationStartIn] = None):
    """Startet den Release-Automatiklauf, optional bis einschließlich eines Zieltasks."""
    from apps.ai_assistant import release_automation

    _require_release_po(request)
    release = _release(release_id)
    payload = payload or ReleaseAutomationStartIn()
    target = None
    if payload.target_task_id:
        target = Task.objects.filter(id=payload.target_task_id).first()
        if target is None:
            raise HttpError(409, "Der Zieltask existiert nicht.")
    try:
        release_automation.start_run(
            release, actor=_actor(request), profile_id=payload.profile_id, only_profile=payload.only_profile,
            target_task=target, merge_rule=payload.merge_rule,
        )
    except automation.AutomationError as exc:
        raise HttpError(409, str(exc))
    return _release_status(release)


@router.post("/release-runs/{run_id}/pause", response=ReleaseAutomationStatusOut)
def pause_release_automation(request, run_id: UUID):
    """Anhalten wünschen: Der laufende Task läuft zu Ende, der nächste beginnt nicht."""
    from apps.ai_assistant import release_automation

    _require_release_po(request)
    run = _release_run(run_id)
    try:
        release_automation.request_pause(run, actor=_actor(request))
    except automation.AutomationError as exc:
        raise HttpError(409, str(exc))
    return _release_status(run.release)


@router.post("/release-runs/{run_id}/action", response=ReleaseAutomationStatusOut)
def act_on_release_automation(request, run_id: UUID, payload: ReleaseAutomationActionIn):
    """Beantwortet einen Halt (fortsetzen – auch mit neuer Laufgrenze oder Profil –, überspringen) oder bricht ab."""
    from apps.ai_assistant import release_automation

    _require_release_po(request)
    run = _release_run(run_id)
    try:
        release_automation.apply_action(
            run, payload.action, actor=_actor(request), profile_id=payload.profile_id,
            only_profile=payload.only_profile, target_task_id=payload.target_task_id,
        )
    except automation.AutomationError as exc:
        raise HttpError(409, str(exc))
    return _release_status(run.release)


# ---------------------------------------------------------------------------
# Rückfragen der KI (Phase 6.3)
# ---------------------------------------------------------------------------

class AgentQuestionOut(Schema):
    id: UUID
    task_id: UUID
    task_key: str = ""
    task_title: str = ""
    execution_run_id: Optional[UUID] = None
    question: str
    finding: str = ""
    options: List[str] = []
    status: str
    answer: str = ""
    answered_by: str = ""
    answered_at: Optional[datetime] = None
    followup_run_id: Optional[UUID] = None
    created_at: datetime


class AgentQuestionAnswerIn(Schema):
    answer: str = Field(..., min_length=1, max_length=4000)
    profile_id: Optional[str] = Field(None, max_length=64)
    only_profile: Optional[bool] = None


class AgentQuestionAnswerOut(Schema):
    question: AgentQuestionOut
    followup_run_id: Optional[UUID] = None
    note: str = ""


@router.get("/questions", response=List[AgentQuestionOut])
def list_agent_questions(request, task_id: Optional[UUID] = None, status: str = "OPEN"):
    """Rückfragen der KI, neueste zuerst (Standard: nur offene)."""
    from apps.ai_assistant import questions
    from apps.ai_assistant.models import AgentQuestion

    qs = AgentQuestion.objects.select_related("task")
    if task_id:
        qs = qs.filter(task_id=task_id)
    if status and status.upper() != "ALL":
        qs = qs.filter(status=status.upper())
    return [questions.serialize(q) for q in qs[:50]]


@router.post("/questions/{question_id}/answer", response=AgentQuestionAnswerOut)
def answer_agent_question(request, question_id: UUID, payload: AgentQuestionAnswerIn):
    """Beantwortet eine Rückfrage. Nur die erste Antwort zählt; sie startet höchstens einen neuen Lauf."""
    from apps.ai_assistant import questions
    from apps.ai_assistant.models import AgentQuestion

    from apps.collaboration.services import QUESTION_ANSWER_ROLES, require_instruction_author

    require_instruction_author(request, allowed_roles=QUESTION_ANSWER_ROLES)
    question = get_object_or_404(AgentQuestion.objects.select_related("task"), id=question_id)
    try:
        result = questions.answer_question(
            question, payload.answer, actor=_actor(request), author_authenticated=True,
            profile_id=payload.profile_id, only_profile=payload.only_profile,
        )
    except questions.QuestionError as exc:
        raise HttpError(409, str(exc))
    followup = result["followup_run"]
    return {
        "question": questions.serialize(result["question"]),
        "followup_run_id": followup.id if followup else None,
        "note": result["note"],
    }
