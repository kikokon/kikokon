"""KI-Skills pflegen (TW-11): eingebaute im Text anpassen, eigene anlegen, ändern, löschen und aus SKILL.md importieren.

Die eingebauten Skills bleiben immer vorhanden. Automatiklauf, Ableitung und Status-Wechsel verlassen
sich auf ihre Kennungen und Phasen; deshalb lässt sich bei ihnen nur Name und Text ändern.
Eine Anweisung geht in jeden Prompt, der den Skill nutzt. Ihre Länge ist begrenzt (Einstellungen).
"""
from typing import Any, Dict, List, Optional

from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.ai_assistant.models import AgentSkill
from apps.ai_assistant.skills_registry import (
    BUILTIN_SKILLS,
    SKILL_ID_RE,
    SKILL_PHASES,
    SUPERPOWERS_SKILLS,
    parse_skill_markdown,
)
from config.auth import ROLES_PO_ARCH_ADMIN, allow_roles
from config.actor import actor_name

router = Router()
MIN_INSTRUCTION_CHARS = 20


class SkillIn(Schema):
    id: str = Field(..., max_length=40)
    name: str = Field(..., min_length=2, max_length=120)
    phase: str = "ANY"
    instruction: str


class SkillUpdateIn(Schema):
    name: Optional[str] = Field(None, max_length=120)
    phase: Optional[str] = None
    instruction: Optional[str] = None
    is_enabled: Optional[bool] = None


class SkillImportIn(Schema):
    markdown: str = Field(..., max_length=400000)
    filename: str = Field("", max_length=160)
    phase: str = "ANY"
    # Gleichnamigen eigenen Skill überschreiben statt abzulehnen
    overwrite: bool = False


def max_instruction_chars() -> int:
    try:
        from apps.system_settings.models import SystemSettings

        return max(200, int(SystemSettings.get_solo().skill_instruction_max_chars or 6000))
    except Exception:
        return 6000


def _check_instruction(text: str) -> str:
    text = (text or "").strip()
    if len(text) < MIN_INSTRUCTION_CHARS:
        raise HttpError(400, f"Die Anweisung ist zu kurz (mindestens {MIN_INSTRUCTION_CHARS} Zeichen).")
    limit = max_instruction_chars()
    if len(text) > limit:
        raise HttpError(
            400,
            f"Die Anweisung hat {len(text)} Zeichen, erlaubt sind {limit}. Sie geht in jeden Prompt, der den Skill "
            "nutzt. Bitte kürzen oder die Grenze in den Einstellungen anheben.",
        )
    return text


def _check_phase(phase: str) -> str:
    phase = (phase or "ANY").strip().upper()
    if phase not in SKILL_PHASES:
        raise HttpError(400, "Unbekannte Phase. Erlaubt: Schärfung, Umsetzung, Prüfung, jede Phase.")
    return phase


def _row_out(row: AgentSkill) -> Dict[str, Any]:
    return {
        "id": row.skill_id, "name": row.name or row.skill_id, "phase": row.phase, "is_implementation_default": False,
        "token_weight": f"~{max(1, round(len(row.instruction) / 4))} tokens", "instruction": row.instruction,
        "builtin": False, "customized": False, "source": row.source, "is_enabled": row.is_enabled,
        "updated_by": row.updated_by, "updated_at": row.updated_at.isoformat(),
    }


def _out(skill_id: str) -> Dict[str, Any]:
    meta = dict(SUPERPOWERS_SKILLS[skill_id])
    row = AgentSkill.objects.filter(skill_id=skill_id).first()
    return {
        **meta, "is_enabled": True,
        "updated_by": row.updated_by if row else "", "updated_at": row.updated_at.isoformat() if row else None,
    }


@router.get("", response=List[Dict[str, Any]])
def list_skills(request):
    """Alle Skills für die Verwaltung: eingebaute (mit Kennzeichen „angepasst“) und eigene, auch abgeschaltete."""
    rows = {r.skill_id: r for r in AgentSkill.objects.all()}
    result = [_out(skill_id) for skill_id in BUILTIN_SKILLS]
    result += [_row_out(r) for sid, r in rows.items() if sid not in BUILTIN_SKILLS]
    return result


@router.get("/limits", response=Dict[str, Any])
def get_limits(request):
    return {"max_instruction_chars": max_instruction_chars(), "min_instruction_chars": MIN_INSTRUCTION_CHARS}


@router.post("", response={201: Dict[str, Any]})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_skill(request, payload: SkillIn):
    """Legt einen eigenen Skill an."""
    skill_id = payload.id.strip().lower()
    if not SKILL_ID_RE.fullmatch(skill_id) or skill_id == "none":
        raise HttpError(400, "Die Kennung braucht 3 bis 40 Zeichen: Kleinbuchstaben, Ziffern und Bindestriche, beginnend mit einem Buchstaben.")
    if skill_id in BUILTIN_SKILLS or AgentSkill.objects.filter(skill_id=skill_id).exists():
        raise HttpError(409, f"Einen Skill mit der Kennung „{skill_id}“ gibt es schon.")
    row = AgentSkill.objects.create(
        skill_id=skill_id, name=payload.name.strip(), phase=_check_phase(payload.phase),
        instruction=_check_instruction(payload.instruction), source="Manuell angelegt", updated_by=actor_name(request),
    )
    return 201, _row_out(row)


# Feste Pfade stehen vor den Pfaden mit Kennung, sonst fängt „/{skill_id}“ sie ab.
@router.post("/import", response={201: Dict[str, Any]})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def import_skill(request, payload: SkillImportIn):
    """Importiert eine SKILL.md (Kopfdaten optional) als eigenen Skill. Der Text wird nie ausgeführt, nur gespeichert."""
    try:
        skill_id, name, instruction = parse_skill_markdown(payload.markdown)
    except ValueError as exc:
        raise HttpError(400, str(exc))
    if skill_id in BUILTIN_SKILLS or skill_id == "none":
        raise HttpError(
            409, f"„{skill_id}“ ist ein eingebauter Skill. Dessen Text lässt sich in der Liste direkt anpassen."
        )
    instruction = _check_instruction(instruction)
    existing = AgentSkill.objects.filter(skill_id=skill_id).first()
    if existing is not None and not payload.overwrite:
        raise HttpError(409, f"Einen Skill mit der Kennung „{skill_id}“ gibt es schon. Zum Ersetzen „überschreiben“ wählen.")
    source = f"Import: {payload.filename.strip() or 'SKILL.md'}"[:200]
    row = existing or AgentSkill(skill_id=skill_id)
    row.name, row.instruction, row.phase = name, instruction, _check_phase(payload.phase)
    row.source, row.updated_by, row.is_enabled = source, actor_name(request), True
    row.save()
    return 201, _row_out(row)


@router.put("/{skill_id}", response=Dict[str, Any])
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_skill(request, skill_id: str, payload: SkillUpdateIn):
    """Ändert einen Skill. Bei eingebauten Skills nur Name und Text; Phase und Rolle bleiben fest."""
    data = payload.dict(exclude_unset=True)
    if skill_id in BUILTIN_SKILLS:
        if data.get("phase") not in (None, BUILTIN_SKILLS[skill_id].get("phase", "ANY")):
            raise HttpError(400, "Die Phase eines eingebauten Skills ist fest. Automatiklauf und Ableitung verlassen sich darauf.")
        if data.get("is_enabled") is False:
            raise HttpError(400, "Eingebaute Skills lassen sich nicht abschalten.")
        row, _ = AgentSkill.objects.get_or_create(
            skill_id=skill_id, defaults={"phase": BUILTIN_SKILLS[skill_id].get("phase", "ANY")}
        )
        if data.get("name") is not None:
            row.name = data["name"].strip()
        if data.get("instruction") is not None:
            row.instruction = _check_instruction(data["instruction"])
        row.updated_by = actor_name(request)
        row.save()
        return _out(skill_id)
    row = get_object_or_404(AgentSkill, skill_id=skill_id)
    if data.get("name") is not None:
        if len(data["name"].strip()) < 2:
            raise HttpError(400, "Bitte einen Namen angeben.")
        row.name = data["name"].strip()
    if data.get("phase") is not None:
        row.phase = _check_phase(data["phase"])
    if data.get("instruction") is not None:
        row.instruction = _check_instruction(data["instruction"])
    if data.get("is_enabled") is not None:
        row.is_enabled = data["is_enabled"]
    row.updated_by = actor_name(request)
    row.save()
    return _row_out(row)


@router.post("/{skill_id}/reset", response=Dict[str, Any])
@allow_roles(ROLES_PO_ARCH_ADMIN)
def reset_skill(request, skill_id: str):
    """Setzt einen eingebauten Skill auf den ausgelieferten Text zurück."""
    if skill_id not in BUILTIN_SKILLS:
        raise HttpError(400, "Zurücksetzen geht nur bei eingebauten Skills.")
    AgentSkill.objects.filter(skill_id=skill_id).delete()
    return _out(skill_id)


@router.delete("/{skill_id}", response=Dict[str, Any])
@allow_roles(ROLES_PO_ARCH_ADMIN)
def delete_skill(request, skill_id: str):
    """Löscht einen eigenen Skill. Tasks, die ihn nutzen, fallen auf „kein spezifischer Skill“ zurück."""
    from apps.tasks.models import Task

    if skill_id in BUILTIN_SKILLS:
        raise HttpError(400, "Eingebaute Skills lassen sich nicht löschen, nur im Text anpassen oder zurücksetzen.")
    row = get_object_or_404(AgentSkill, skill_id=skill_id)
    affected = Task.objects.filter(required_skill=skill_id).update(required_skill="none")
    row.delete()
    return {"success": True, "tasks_reset": affected}
