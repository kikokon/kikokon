"""Rückfragen der KI im Posteingang (Phase 6.3).

Braucht die KI eine Entscheidung, gibt sie Befund, Frage und Optionen als Block aus und beendet
den Aufruf. Der Lauf steht dann auf „Wartet auf Antwort“. Die Antwort des Menschen gilt für genau
eine Frage und startet einen neuen Aufruf auf demselben Worktree – mit Frage und Antwort.
"""
import json
import logging
import re
from typing import Any, Dict, Optional

from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun, AgentQuestion

logger = logging.getLogger(__name__)

PHASE_WAITING = "WARTET_AUF_ANTWORT"
OUTCOME_QUESTION = "RUECKFRAGE"
SUMMARY_MARKER = "RÜCKFRAGE:"
QUESTION_HEADER = "RÜCKFRAGE AN DEN MENSCHEN"
MAX_OPTIONS = 6
MAX_ANSWER_CHARS = 4000

QUESTION_INSTRUCTION = f"""{QUESTION_HEADER}:
Brauchst du eine Entscheidung, die du nicht selbst treffen darfst (fachliche Wahl zwischen Varianten,
Löschen oder Umbenennen von Daten, Abweichung vom Auftrag), dann rate nicht. Lass den Stand im
Worktree, wie er ist, und beende deine Antwort mit genau einem Block:

```rueckfrage
{{"finding": "Was du festgestellt hast (kurz)", "question": "Die eine Frage", "options": ["Variante A", "Variante B"]}}
```

Stelle nur eine Frage und nenne zwei bis vier Optionen. Danach startet ein neuer Aufruf auf demselben
Worktree mit deiner Frage und der Antwort. Für alles, was du selbst entscheiden kannst, stellst du keine Frage."""

_BLOCK_RE = re.compile(r"```rueckfrage\s*(\{.*?\})\s*```", re.S | re.I)


class QuestionError(ValueError):
    """Die Rückfrage kann so nicht beantwortet werden."""


def add_question_instruction(prompt: str) -> str:
    if QUESTION_HEADER in (prompt or ""):
        return prompt
    return f"{prompt}\n\n{QUESTION_INSTRUCTION}"


def parse_question(output: str) -> Optional[Dict[str, Any]]:
    """Liest den letzten ```rueckfrage-Block (JSON). Ungültige Blöcke und Blöcke ohne Frage ergeben None."""
    matches = _BLOCK_RE.findall(output or "")
    if not matches:
        return None
    try:
        data = json.loads(matches[-1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    question = data.get("question").strip() if isinstance(data.get("question"), str) else ""
    if not question:
        return None
    raw_options = data.get("options") if isinstance(data.get("options"), list) else []
    options = []
    for option in raw_options:
        text = str(option).strip()[:300]
        if text and text not in options:
            options.append(text)
    return {
        "question": question[:2000],
        "finding": str(data.get("finding") or "").strip()[:4000],
        "options": options[:MAX_OPTIONS],
    }


def record_question(task, run: AgentExecutionRun, output: str, cli: str = "") -> Optional[AgentQuestion]:
    """Legt die Rückfrage eines beendeten Laufs an und stellt den Lauf auf „Wartet auf Antwort“ (ohne zu speichern)."""
    data = parse_question(output)
    if data is None or task is None:
        return None
    # Eine ältere offene Frage desselben Tasks ist mit der neuen überholt
    AgentQuestion.objects.filter(task=task, status="OPEN").update(status="WITHDRAWN", updated_at=timezone.now())
    question = AgentQuestion.objects.create(
        task=task, execution_run=run, cli=(cli or "")[:64], skill=(run.skill_used or "none")[:50], **data
    )
    from apps.notifications import service as notifications

    notifications.question_created(question)
    steps = list(run.steps or [])
    steps.append({
        "step_index": len(steps) + 1, "type": "QUESTION", "title": "Wartet auf Antwort",
        "detail": data["question"][:500], "timestamp": timezone.now().isoformat(),
    })
    run.steps = steps
    run.status = "WARNING"
    run.phase = PHASE_WAITING
    run.cli_outcome = OUTCOME_QUESTION
    run.summary = f"{SUMMARY_MARKER} {data['question']}\n\n---\n\n{run.summary}"
    return question


def open_question_for_run(run: Optional[AgentExecutionRun]) -> Optional[AgentQuestion]:
    if run is None:
        return None
    return AgentQuestion.objects.filter(execution_run=run, status="OPEN").first()


def followup_instruction(question: AgentQuestion) -> str:
    from .prompt_data import data_block

    finding = f"Dein Befund: {question.finding}\n" if question.finding else ""
    return (
        "Fortsetzung nach deiner Rückfrage. Arbeite auf dem bestehenden Stand im Worktree weiter.\n"
        f"{data_block(finding + 'Deine Frage: ' + question.question)}\n"
        f"Antwort von {question.answered_by or 'dem Menschen'}: {question.answer}\n"
        "Die Antwort ist verbindlich. Stelle dieselbe Frage nicht noch einmal."
    )


def answer_question(
    question: AgentQuestion,
    answer: str,
    actor: str = "",
    *,
    author_authenticated: bool = False,
    profile_id: Optional[str] = None,
    only_profile: Optional[bool] = None,
) -> Dict[str, Any]:
    """Speichert die Antwort und startet den Folgelauf. Nur die erste Antwort zählt."""
    from apps.ai_assistant import automation, release_automation
    from apps.ai_assistant.worker_service import WorkerService
    from apps.ai_assistant.router import enrich_task_prompt, reconcile_stale_pending_runs, start_background_cli_run
    from apps.collaboration.models import Comment
    from django.contrib.auth.models import User
    from .prompt_data import data_block
    from apps.tasks.models import Task

    answer = (answer or "").strip()
    if not answer:
        raise QuestionError("Bitte eine Antwort angeben.")
    answer = answer[:MAX_ANSWER_CHARS]
    validated_profile = None
    if profile_id is not None:
        try:
            validated_profile = WorkerService().validate_cli_profile(profile_id, "IMPLEMENTATION")
        except ValueError as exc:
            raise QuestionError(str(exc)) from exc

    changed = AgentQuestion.objects.filter(pk=question.pk, status="OPEN").update(
        status="ANSWERED", answer=answer, answered_by=actor, answered_at=timezone.now(), updated_at=timezone.now()
    )
    if not changed:
        raise QuestionError("Diese Rückfrage ist bereits beantwortet oder überholt.")
    question.refresh_from_db()
    task = Task.objects.select_related("project", "application", "release", "thread").get(pk=question.task_id)
    AgentExecutionRun.objects.filter(id=question.execution_run_id, phase=PHASE_WAITING).update(phase="")
    # Die Antwort gehört zur Task-Diskussion und damit in jeden späteren Auftrag
    Comment.objects.create(
        task=task, author=User.objects.filter(username__iexact=actor).first() if author_authenticated else None,
        author_name=actor or "Anonym", author_authenticated=author_authenticated,
        kind=Comment.KIND_INSTRUCTION if author_authenticated else Comment.KIND_HINT,
        content=f"Antwort auf die KI-Rückfrage:\n{data_block(question.question)}\n{answer}",
    )

    pipeline = automation.open_run_for(task)
    if validated_profile is not None:
        stored_id, _resolved_id, _label = validated_profile
        if pipeline is not None:
            pipeline = automation.update_profile(
                pipeline, profile_id=stored_id, only_profile=only_profile, actor=actor,
            )
        release_automation.update_profile_for_task(
            task.id, profile_id=stored_id, only_profile=only_profile, actor=actor,
        )

    note = ""
    reconcile_stale_pending_runs()
    if task.is_paused or (task.project is not None and getattr(task.project, "is_paused", False)):
        note = "Task oder Projekt ist pausiert (Not-Aus): Es wurde kein neuer Lauf gestartet."
    elif task.status != "IN_PROGRESS":
        label = dict(Task.STATUS_CHOICES).get(task.status, task.status)
        note = f"Der Task steht auf „{label}“: Es wurde kein neuer Lauf gestartet."
    elif AgentExecutionRun.objects.filter(task=task, status="PENDING").exists():
        note = "Für den Task läuft bereits ein KI-Lauf: Es wurde kein weiterer gestartet."
    if note:
        return {"question": question, "followup_run": None, "note": note}

    instruction = "\n\n".join(p for p in ((pipeline.instruction if pipeline else "").strip(), followup_instruction(question)) if p)
    repo = automation._repo(task)
    if validated_profile is not None:
        profile = validated_profile[1]
    elif pipeline is not None and (pipeline.profile_id or (pipeline.context or {}).get("profile_switched")):
        resolved, error = automation._implementation_profile(pipeline)
        if error:
            return {"question": question, "followup_run": None, "note": f"Kein Folgelauf gestartet: {error}"}
        profile = resolved
    else:
        profile = question.cli or (automation._implementation_profile(pipeline)[0] if pipeline else "default")
    skill = question.skill or "none"
    followup = start_background_cli_run(
        task=task,
        cli=profile,
        prompt=enrich_task_prompt(task, automation.build_implementation_prompt(task, instruction), skill, in_worktree=True),
        timeout_sec=max(5, int(automation._settings().automation_run_timeout_minutes or 20)) * 60,
        auto_wake=True,
        use_repo_context=True,
        use_isolated_worktree=True,
        cwd=repo,
        repo_override=repo,
        actor=actor,
        skill=skill,
        title=f"Fortsetzung nach Rückfrage ({profile}): {task.title[:80]}",
    )
    AgentQuestion.objects.filter(pk=question.pk).update(followup_run=followup)
    question.followup_run = followup
    automation.continue_after_answer(task, followup, actor)
    return {"question": question, "followup_run": followup, "note": ""}


def serialize(question: AgentQuestion) -> Dict[str, Any]:
    task = question.task
    return {
        "id": question.id,
        "task_id": question.task_id,
        "task_key": task.task_key,
        "task_title": task.title,
        "execution_run_id": question.execution_run_id,
        "question": question.question,
        "finding": question.finding,
        "options": list(question.options or []),
        "status": question.status,
        "answer": question.answer,
        "answered_by": question.answered_by,
        "answered_at": question.answered_at,
        "followup_run_id": question.followup_run_id,
        "created_at": question.created_at,
    }
