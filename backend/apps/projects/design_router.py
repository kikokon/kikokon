import json
import re
from typing import Optional
from uuid import UUID

from django.db import IntegrityError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import File, Form, Router, UploadedFile
from ninja.errors import HttpError
from config.auth import ROLES_PO_ARCH_ADMIN, allow_roles

from .design_import import (
    MAX_BUNDLE_BYTES,
    DesignImportError,
    apply_design_bundle,
    fetch_design_file_from_repo,
    parse_design_bundle,
)
from .models_applications import Application, DesignGuide, ImplementationTemplate
from .schemas_design import (
    DesignBundleImportIn,
    DesignBundleImportOut,
    DesignGuideIn,
    DesignGuideOut,
    DesignGuideUpdateIn,
    ImplementationTemplateIn,
    ImplementationTemplateOut,
    ImplementationTemplateSuggestionOut,
    ImplementationTemplateUpdateIn,
)

design_guides_router = Router(tags=["design-guides"])
implementation_templates_router = Router(tags=["implementation-templates"])

COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
MAX_TOKENS_BYTES = 5 * 1024 * 1024


def _serialize_design_guide(guide: DesignGuide) -> DesignGuideOut:
    return DesignGuideOut(
        id=guide.id,
        name=guide.name,
        description=guide.description or "",
        penpot_ref=guide.penpot_ref or "",
        tokens_version=guide.tokens_version or "",
        tokens_json=guide.tokens_json if isinstance(guide.tokens_json, dict) else {},
        tokens_filename=guide.tokens_filename or "",
        tokens_updated_at=guide.tokens_updated_at,
        created_at=guide.created_at,
        updated_at=guide.updated_at,
    )


def _serialize_template(tpl: ImplementationTemplate) -> ImplementationTemplateOut:
    guide = tpl.design_guide
    return ImplementationTemplateOut(
        id=tpl.id,
        name=tpl.name,
        description=tpl.description or "",
        design_guide_id=tpl.design_guide_id,
        design_guide_name=guide.name if guide else "",
        dummy_profile=tpl.dummy_profile,
        technology=tpl.technology or "",
        git_url=tpl.git_url or "",
        repo_path=tpl.repo_path or "",
        template_path=tpl.template_path or "",
        skill_id=tpl.skill_id or "none",
        component_library=tpl.component_library or "",
        pinned_commit=tpl.pinned_commit or "",
        status=tpl.status,
        created_at=tpl.created_at,
        updated_at=tpl.updated_at,
    )


def _clean_template_path(raw: Optional[str]) -> str:
    cleaned = (raw or "").strip().replace("\\", "/")
    if cleaned.startswith("/"):
        raise HttpError(400, "Der Pfad im Repository muss relativ sein (kein führender '/').")
    cleaned = cleaned.strip("/")
    if not cleaned:
        return ""
    if ".." in cleaned.split("/"):
        raise HttpError(400, "Der Pfad im Repository darf kein '..' enthalten.")
    return cleaned


def _clean_pinned_commit(raw: Optional[str], status: str) -> str:
    commit = (raw or "").strip().lower()
    if commit and not COMMIT_SHA_RE.fullmatch(commit):
        raise HttpError(400, "Fester Commit muss ein gültiger Git-Commit-Hash (7 bis 40 Hex-Zeichen) sein.")
    if status == ImplementationTemplate.Status.APPROVED and not commit:
        raise HttpError(400, "Für eine freigegebene Umsetzungsvorlage muss ein fester Commit hinterlegt sein.")
    return commit


def _validate_skill_id(raw: Optional[str]) -> str:
    from apps.ai_assistant.models import AgentSkill
    from apps.ai_assistant.skills_registry import SUPERPOWERS_SKILLS

    skill = (raw or "none").strip() or "none"
    if skill == "none" or skill in SUPERPOWERS_SKILLS:
        return skill
    if AgentSkill.objects.filter(skill_id=skill).exists():
        return skill
    raise HttpError(400, f"Unbekannter KI-Skill: '{skill}'.")


def _resolve_guide(guide_id: Optional[UUID]) -> Optional[DesignGuide]:
    if guide_id is None:
        return None
    guide = DesignGuide.objects.filter(id=guide_id).first()
    if guide is None:
        raise HttpError(400, "Der ausgewählte Design Guide wurde nicht gefunden.")
    return guide


def suggest_implementation_templates(
    *,
    design_guide_id: Optional[UUID] = None,
    dummy_profile: Optional[str] = None,
    technology: Optional[str] = None,
) -> list[ImplementationTemplateSuggestionOut]:
    """Schlägt freigegebene Umsetzungsvorlagen passend zu Design Guide, Profil und Technologie vor."""
    qs = ImplementationTemplate.objects.filter(
        status=ImplementationTemplate.Status.APPROVED,
    ).select_related("design_guide")

    if design_guide_id is not None:
        qs = qs.filter(Q(design_guide_id=design_guide_id) | Q(design_guide__isnull=True))

    clean_profile = (dummy_profile or "").strip().upper()
    if clean_profile and clean_profile != Application.DummyProfile.NONE:
        qs = qs.filter(Q(dummy_profile=clean_profile) | Q(dummy_profile=Application.DummyProfile.NONE))

    clean_tech = (technology or "").strip().lower()
    scored: list[tuple[int, ImplementationTemplate, list[str]]] = []
    for tpl in qs:
        score = 0
        reasons: list[str] = []
        if design_guide_id is not None and tpl.design_guide_id == design_guide_id:
            score += 4
            reasons.append("Design Guide passt")
        if clean_profile and clean_profile != Application.DummyProfile.NONE and tpl.dummy_profile == clean_profile:
            score += 2
            reasons.append("Klick-Dummy-Profil passt")
        if clean_tech and tpl.technology:
            tpl_tech = tpl.technology.strip().lower()
            if tpl_tech == clean_tech or clean_tech in tpl_tech or tpl_tech in clean_tech:
                score += 1
                reasons.append("Technologie passt")
        scored.append((score, tpl, reasons))

    scored.sort(key=lambda item: (-item[0], item[1].name.lower()))
    top_score = scored[0][0] if scored else 0
    return [
        ImplementationTemplateSuggestionOut(
            template=_serialize_template(tpl),
            score=score,
            match_reasons=reasons,
            is_recommended=bool(score > 0 and score == top_score),
        )
        for score, tpl, reasons in scored
    ]


# ---------------------------------------------------------------------------
# Design Guides
# ---------------------------------------------------------------------------


@design_guides_router.get("/", response=list[DesignGuideOut])
def list_design_guides(request):
    """Alle Design Guides abrufen."""
    return [_serialize_design_guide(g) for g in DesignGuide.objects.all().order_by("name")]


@design_guides_router.post("/", response={201: DesignGuideOut})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_design_guide(request, payload: DesignGuideIn):
    """Neuen Design Guide anlegen."""
    clean_name = payload.name.strip()
    if not clean_name:
        raise HttpError(400, "Der Name des Design Guides darf nicht leer sein.")
    if DesignGuide.objects.filter(name__iexact=clean_name).exists():
        raise HttpError(409, f"Design Guide '{clean_name}' existiert bereits.")
    has_tokens = bool(payload.tokens_json)
    guide = DesignGuide.objects.create(
        name=clean_name,
        description=(payload.description or "").strip(),
        penpot_ref=(payload.penpot_ref or "").strip(),
        tokens_version=(payload.tokens_version or "").strip(),
        tokens_json=payload.tokens_json or {},
        tokens_filename=(payload.tokens_filename or "").strip(),
        tokens_updated_at=timezone.now() if has_tokens else None,
    )
    return 201, _serialize_design_guide(guide)


@design_guides_router.post("/import", response=DesignBundleImportOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def import_design_guides_bundle(request, payload: DesignBundleImportIn):
    """Importiert Design Guides und Umsetzungsvorlagen aus YAML/JSON-Inhalt oder Forgejo-Repo-URL."""
    has_content = bool((payload.content or "").strip())
    has_repo = bool((payload.git_url or "").strip())
    if not has_content and not has_repo:
        raise HttpError(400, "Bitte entweder 'content' oder 'git_url' + 'file_path' angeben.")

    if has_repo:
        source_type = "REPO"
        source_ref = (payload.ref or "").strip()
        try:
            raw_text = fetch_design_file_from_repo(payload.git_url, payload.file_path, ref=source_ref)
        except DesignImportError as exc:
            raise HttpError(400, str(exc)) from exc
        filename = payload.file_path or payload.filename
    else:
        source_type = "FILE"
        source_ref = ""
        raw_text = payload.content
        filename = payload.filename

    try:
        parsed = parse_design_bundle(raw_text, filename=filename)
        result = apply_design_bundle(parsed, dry_run=payload.dry_run)
    except DesignImportError as exc:
        raise HttpError(400, str(exc)) from exc

    return DesignBundleImportOut(
        **result,
        source_type=source_type,
        source_ref=source_ref,
    )


@design_guides_router.post("/import-file", response=DesignBundleImportOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def import_design_guides_file(
    request,
    file: UploadedFile = File(...),
    dry_run: bool = Form(False),
):
    """Importiert Design Guides und Umsetzungsvorlagen aus einer hochgeladenen YAML- oder JSON-Datei."""
    raw = file.read()
    if not raw:
        raise HttpError(400, "Die hochgeladene Datei ist leer.")
    if len(raw) > MAX_BUNDLE_BYTES:
        raise HttpError(400, "Die Import-Datei ist größer als 5 MB.")
    try:
        raw_text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HttpError(400, f"Datei ist kein gültiges UTF-8: {exc}") from exc

    try:
        parsed = parse_design_bundle(raw_text, filename=file.name or "")
        result = apply_design_bundle(parsed, dry_run=dry_run)
    except DesignImportError as exc:
        raise HttpError(400, str(exc)) from exc

    return DesignBundleImportOut(
        **result,
        source_type="FILE",
        source_ref="",
    )


@design_guides_router.get("/{guide_id}", response=DesignGuideOut)
def get_design_guide(request, guide_id: UUID):
    """Einzelnen Design Guide abrufen."""
    return _serialize_design_guide(get_object_or_404(DesignGuide, id=guide_id))


@design_guides_router.put("/{guide_id}", response=DesignGuideOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_design_guide(request, guide_id: UUID, payload: DesignGuideUpdateIn):
    """Design Guide aktualisieren."""
    guide = get_object_or_404(DesignGuide, id=guide_id)
    updates = payload.model_dump(exclude_unset=True)
    if "name" in updates and updates["name"] is not None:
        clean_name = updates["name"].strip()
        if not clean_name:
            raise HttpError(400, "Der Name des Design Guides darf nicht leer sein.")
        if DesignGuide.objects.filter(name__iexact=clean_name).exclude(id=guide.id).exists():
            raise HttpError(409, f"Design Guide '{clean_name}' existiert bereits.")
        guide.name = clean_name
    if "description" in updates and updates["description"] is not None:
        guide.description = updates["description"].strip()
    if "penpot_ref" in updates and updates["penpot_ref"] is not None:
        guide.penpot_ref = updates["penpot_ref"].strip()
    if "tokens_version" in updates and updates["tokens_version"] is not None:
        guide.tokens_version = updates["tokens_version"].strip()
    if "tokens_filename" in updates and updates["tokens_filename"] is not None:
        guide.tokens_filename = updates["tokens_filename"].strip()
    if "tokens_json" in updates and updates["tokens_json"] is not None:
        guide.tokens_json = updates["tokens_json"]
        guide.tokens_updated_at = timezone.now()
    guide.save()
    return _serialize_design_guide(guide)


@design_guides_router.post("/{guide_id}/tokens", response=DesignGuideOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def upload_design_guide_tokens(
    request,
    guide_id: UUID,
    file: UploadedFile = File(...),
    version: str = Form(""),
):
    """Token-Export als JSON-Datei mit Versionsangabe hochladen."""
    guide = get_object_or_404(DesignGuide, id=guide_id)
    clean_version = (version or "").strip()
    if not clean_version:
        raise HttpError(400, "Bitte eine Version für den Token-Export angeben.")
    raw = file.read()
    if not raw:
        raise HttpError(400, "Die hochgeladene Token-Datei ist leer.")
    if len(raw) > MAX_TOKENS_BYTES:
        raise HttpError(400, "Der Token-Export ist größer als 5 MB.")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HttpError(400, f"Ungültiges JSON im Token-Export: {exc}") from exc
    if not isinstance(parsed, dict):
        raise HttpError(400, "Der Token-Export muss ein JSON-Objekt ({...}) sein.")

    guide.tokens_json = parsed
    guide.tokens_version = clean_version[:64]
    guide.tokens_filename = (file.name or "tokens.json").rsplit("/", 1)[-1].rsplit("\\", 1)[-1][:255]
    guide.tokens_updated_at = timezone.now()
    guide.save(update_fields=["tokens_json", "tokens_version", "tokens_filename", "tokens_updated_at", "updated_at"])
    return _serialize_design_guide(guide)


@design_guides_router.delete("/{guide_id}")
@allow_roles(ROLES_PO_ARCH_ADMIN)
def delete_design_guide(request, guide_id: UUID):
    """Design Guide löschen."""
    guide = get_object_or_404(DesignGuide, id=guide_id)
    guide.delete()
    return {"deleted": True, "id": str(guide_id)}


# ---------------------------------------------------------------------------
# Umsetzungsvorlagen (ImplementationTemplates)
# ---------------------------------------------------------------------------


@implementation_templates_router.get("/suggest", response=list[ImplementationTemplateSuggestionOut])
def suggest_templates_endpoint(
    request,
    design_guide_id: Optional[UUID] = None,
    dummy_profile: Optional[str] = None,
    technology: Optional[str] = None,
):
    """Schlägt freigegebene Umsetzungsvorlagen nach Guide, Profil und Technologie vor."""
    return suggest_implementation_templates(
        design_guide_id=design_guide_id,
        dummy_profile=dummy_profile,
        technology=technology,
    )


@implementation_templates_router.get("/", response=list[ImplementationTemplateOut])
def list_implementation_templates(
    request,
    design_guide_id: Optional[UUID] = None,
    dummy_profile: Optional[str] = None,
    status: Optional[str] = None,
):
    """Alle Umsetzungsvorlagen abrufen."""
    qs = ImplementationTemplate.objects.select_related("design_guide").all()
    if design_guide_id is not None:
        qs = qs.filter(design_guide_id=design_guide_id)
    if dummy_profile and dummy_profile != "undefined":
        qs = qs.filter(dummy_profile=dummy_profile.strip().upper())
    if status and status != "undefined":
        qs = qs.filter(status=status.strip().upper())
    return [_serialize_template(t) for t in qs.order_by("name")]


@implementation_templates_router.post("/", response={201: ImplementationTemplateOut})
@allow_roles(ROLES_PO_ARCH_ADMIN)
def create_implementation_template(request, payload: ImplementationTemplateIn):
    """Neue Umsetzungsvorlage anlegen."""
    from .router import _derive_default_repo_path

    clean_name = payload.name.strip()
    if not clean_name:
        raise HttpError(400, "Der Name der Umsetzungsvorlage darf nicht leer sein.")
    if ImplementationTemplate.objects.filter(name__iexact=clean_name).exists():
        raise HttpError(409, f"Umsetzungsvorlage '{clean_name}' existiert bereits.")

    guide = _resolve_guide(payload.design_guide_id)
    template_path = _clean_template_path(payload.template_path)
    pinned_commit = _clean_pinned_commit(payload.pinned_commit, payload.status)
    skill_id = _validate_skill_id(payload.skill_id)
    git_url = (payload.git_url or "").strip()
    repo_path = _derive_default_repo_path(clean_name, git_url, payload.repo_path) or ""

    try:
        tpl = ImplementationTemplate.objects.create(
            name=clean_name,
            description=(payload.description or "").strip(),
            design_guide=guide,
            dummy_profile=payload.dummy_profile,
            technology=(payload.technology or "").strip(),
            git_url=git_url,
            repo_path=repo_path,
            template_path=template_path,
            skill_id=skill_id,
            component_library=(payload.component_library or "").strip(),
            pinned_commit=pinned_commit,
            status=payload.status,
        )
    except IntegrityError as exc:
        raise HttpError(409, f"Umsetzungsvorlage konnte nicht angelegt werden: {exc}")
    tpl.design_guide = guide
    return 201, _serialize_template(tpl)


@implementation_templates_router.get("/{template_id}", response=ImplementationTemplateOut)
def get_implementation_template(request, template_id: UUID):
    """Einzelne Umsetzungsvorlage abrufen."""
    tpl = get_object_or_404(ImplementationTemplate.objects.select_related("design_guide"), id=template_id)
    return _serialize_template(tpl)


@implementation_templates_router.put("/{template_id}", response=ImplementationTemplateOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def update_implementation_template(request, template_id: UUID, payload: ImplementationTemplateUpdateIn):
    """Umsetzungsvorlage aktualisieren."""
    from .router import _derive_default_repo_path

    tpl = get_object_or_404(ImplementationTemplate.objects.select_related("design_guide"), id=template_id)
    updates = payload.model_dump(exclude_unset=True)

    if "name" in updates and updates["name"] is not None:
        clean_name = updates["name"].strip()
        if not clean_name:
            raise HttpError(400, "Der Name der Umsetzungsvorlage darf nicht leer sein.")
        if ImplementationTemplate.objects.filter(name__iexact=clean_name).exclude(id=tpl.id).exists():
            raise HttpError(409, f"Umsetzungsvorlage '{clean_name}' existiert bereits.")
        tpl.name = clean_name
    if "description" in updates and updates["description"] is not None:
        tpl.description = updates["description"].strip()
    if "design_guide_id" in updates:
        tpl.design_guide = _resolve_guide(updates["design_guide_id"])
    if "dummy_profile" in updates and updates["dummy_profile"] is not None:
        tpl.dummy_profile = updates["dummy_profile"]
    if "technology" in updates and updates["technology"] is not None:
        tpl.technology = updates["technology"].strip()
    if "git_url" in updates and updates["git_url"] is not None:
        tpl.git_url = updates["git_url"].strip()
    if "repo_path" in updates and updates["repo_path"] is not None:
        tpl.repo_path = updates["repo_path"].strip()
    if "template_path" in updates and updates["template_path"] is not None:
        tpl.template_path = _clean_template_path(updates["template_path"])
    if "skill_id" in updates and updates["skill_id"] is not None:
        tpl.skill_id = _validate_skill_id(updates["skill_id"])
    if "component_library" in updates and updates["component_library"] is not None:
        tpl.component_library = updates["component_library"].strip()

    target_status = updates.get("status") or tpl.status
    target_commit = updates["pinned_commit"] if "pinned_commit" in updates else tpl.pinned_commit
    tpl.pinned_commit = _clean_pinned_commit(target_commit, target_status)
    tpl.status = target_status
    tpl.repo_path = _derive_default_repo_path(tpl.name, tpl.git_url, tpl.repo_path) or ""

    tpl.save()
    return _serialize_template(tpl)


@implementation_templates_router.post("/{template_id}/approve", response=ImplementationTemplateOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def approve_implementation_template(request, template_id: UUID):
    """Umsetzungsvorlage freigeben (erfordert einen gültigen festen Commit)."""
    tpl = get_object_or_404(ImplementationTemplate.objects.select_related("design_guide"), id=template_id)
    tpl.pinned_commit = _clean_pinned_commit(tpl.pinned_commit, ImplementationTemplate.Status.APPROVED)
    tpl.status = ImplementationTemplate.Status.APPROVED
    tpl.save(update_fields=["pinned_commit", "status", "updated_at"])
    return _serialize_template(tpl)


@implementation_templates_router.post("/{template_id}/draft", response=ImplementationTemplateOut)
@allow_roles(ROLES_PO_ARCH_ADMIN)
def draft_implementation_template(request, template_id: UUID):
    """Umsetzungsvorlage zurück in den Entwurfsstatus setzen."""
    tpl = get_object_or_404(ImplementationTemplate.objects.select_related("design_guide"), id=template_id)
    tpl.status = ImplementationTemplate.Status.DRAFT
    tpl.save(update_fields=["status", "updated_at"])
    return _serialize_template(tpl)


@implementation_templates_router.delete("/{template_id}")
@allow_roles(ROLES_PO_ARCH_ADMIN)
def delete_implementation_template(request, template_id: UUID):
    """Umsetzungsvorlage löschen."""
    tpl = get_object_or_404(ImplementationTemplate, id=template_id)
    tpl.delete()
    return {"deleted": True, "id": str(template_id)}
