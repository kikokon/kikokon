"""Idempotenter Import von Design Guides und Umsetzungsvorlagen aus Datei (YAML/JSON) oder Repo-URL (TW-429)."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any
from urllib.parse import quote

import requests
import yaml
from django.conf import settings as django_settings
from django.db import transaction
from django.utils import timezone

from config.outbound_http import download_forgejo_text

from apps.ai_assistant.design_template_context import TEMPLATE_SECRET_RE
from apps.projects.models_applications import Application, DesignGuide, ImplementationTemplate

COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
MAX_BUNDLE_BYTES = 5 * 1024 * 1024
VALID_DUMMY_PROFILES = set(Application.DummyProfile.values)
VALID_TEMPLATE_STATUSES = set(ImplementationTemplate.Status.values)


class DesignImportError(Exception):
    """Fachlicher oder Sicherheitsfehler beim Import von Design Guides / Umsetzungsvorlagen."""


@dataclass
class ParsedDesignBundle:
    design_guides: list[dict[str, Any]] = field(default_factory=list)
    implementation_templates: list[dict[str, Any]] = field(default_factory=list)


def _clean_rel_path(raw: str, *, allow_empty: bool = False) -> str:
    cleaned = (raw or "").strip().replace("\\", "/")
    if not cleaned:
        if allow_empty:
            return ""
        raise DesignImportError("Dateipfad im Repository darf nicht leer sein.")
    if cleaned.startswith("/"):
        raise DesignImportError("Der Pfad im Repository muss relativ sein (kein führender '/').")
    cleaned = cleaned.strip("/")
    if not cleaned:
        if allow_empty:
            return ""
        raise DesignImportError("Dateipfad im Repository darf nicht leer sein.")
    if ".." in cleaned.split("/"):
        raise DesignImportError("Der Pfad im Repository darf kein '..' enthalten.")
    if TEMPLATE_SECRET_RE.search(cleaned.lower()):
        raise DesignImportError(f"Pfad '{cleaned}' ist aus Sicherheitsgründen nicht erlaubt.")
    return cleaned


def _validate_skill_id(raw: Any) -> str:
    from apps.ai_assistant.models import AgentSkill
    from apps.ai_assistant.skills_registry import SUPERPOWERS_SKILLS

    skill = str(raw or "none").strip() or "none"
    if skill == "none" or skill in SUPERPOWERS_SKILLS:
        return skill
    if AgentSkill.objects.filter(skill_id=skill).exists():
        return skill
    raise DesignImportError(f"Unbekannter KI-Skill: '{skill}'.")


def fetch_design_file_from_repo(git_url: str, file_path: str, ref: str = "") -> str:
    """Lädt eine Design-Guide-/Vorlagen-Datei per Forgejo-API (SSRF-geschützt über FORGEJO_BASE_URL)."""
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    clean_path = _clean_rel_path(file_path, allow_empty=False)
    try:
        base_url, owner, repo = parse_forgejo_repo(git_url)
    except ForgejoSyncError as exc:
        raise DesignImportError(str(exc)) from exc

    token = str(getattr(django_settings, "FORGEJO_API_TOKEN", "") or "").strip()
    headers = {"Authorization": f"token {token}"} if token else {}
    params = {"ref": ref.strip()} if (ref or "").strip() else None
    url = f"{base_url}/api/v1/repos/{owner}/{repo}/raw/{quote(clean_path)}"
    try:
        return download_forgejo_text(
            requests.get, url, headers=headers, params=params, timeout=15, max_bytes=MAX_BUNDLE_BYTES,
        )
    except requests.RequestException as exc:
        raise DesignImportError(f"Abruf aus dem Repository fehlgeschlagen: {exc}") from exc


def _normalize_guide_entry(entry: Any, idx: int) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise DesignImportError(f"design_guides[{idx}] muss ein Objekt (Mapping) sein.")
    name = str(entry.get("name") or "").strip()
    if not name:
        raise DesignImportError(f"design_guides[{idx}]: 'name' darf nicht leer sein.")
    if len(name) > 150:
        raise DesignImportError(f"design_guides[{idx}]: 'name' darf maximal 150 Zeichen lang sein.")

    tokens_json = entry.get("tokens_json")
    if tokens_json is None:
        tokens_json = {}
    if not isinstance(tokens_json, dict):
        raise DesignImportError(f"Design Guide '{name}': 'tokens_json' muss ein JSON-Objekt sein.")

    return {
        "name": name,
        "description": str(entry.get("description") or "").strip(),
        "penpot_ref": str(entry.get("penpot_ref") or "").strip()[:500],
        "tokens_version": str(entry.get("tokens_version") or "").strip()[:64],
        "tokens_filename": str(entry.get("tokens_filename") or "").strip()[:255],
        "tokens_json": tokens_json,
    }


def _normalize_template_entry(entry: Any, idx: int) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise DesignImportError(f"implementation_templates[{idx}] muss ein Objekt (Mapping) sein.")
    name = str(entry.get("name") or "").strip()
    if not name:
        raise DesignImportError(f"implementation_templates[{idx}]: 'name' darf nicht leer sein.")
    if len(name) > 150:
        raise DesignImportError(f"implementation_templates[{idx}]: 'name' darf maximal 150 Zeichen lang sein.")

    dummy_profile = str(entry.get("dummy_profile") or Application.DummyProfile.WEB_MOCK).strip().upper()
    if dummy_profile not in VALID_DUMMY_PROFILES:
        raise DesignImportError(
            f"Umsetzungsvorlage '{name}': Ungültiges Klick-Dummy-Profil '{dummy_profile}'."
        )

    status = str(entry.get("status") or ImplementationTemplate.Status.DRAFT).strip().upper()
    if status not in VALID_TEMPLATE_STATUSES:
        raise DesignImportError(f"Umsetzungsvorlage '{name}': Ungültiger Status '{status}'.")

    pinned_commit = str(entry.get("pinned_commit") or "").strip().lower()
    if pinned_commit and not COMMIT_SHA_RE.fullmatch(pinned_commit):
        raise DesignImportError(
            f"Umsetzungsvorlage '{name}': 'pinned_commit' muss ein gültiger Git-Commit-Hash (7 bis 40 Hex-Zeichen) sein."
        )
    if status == ImplementationTemplate.Status.APPROVED and not pinned_commit:
        raise DesignImportError(
            f"Umsetzungsvorlage '{name}': Für Status APPROVED muss ein fester Commit hinterlegt sein."
        )

    template_path = _clean_rel_path(str(entry.get("template_path") or ""), allow_empty=True)
    skill_id = _validate_skill_id(entry.get("skill_id"))
    design_guide_name = str(entry.get("design_guide") or entry.get("design_guide_name") or "").strip()

    return {
        "name": name,
        "description": str(entry.get("description") or "").strip(),
        "design_guide_name": design_guide_name,
        "dummy_profile": dummy_profile,
        "technology": str(entry.get("technology") or "").strip()[:120],
        "git_url": str(entry.get("git_url") or "").strip()[:500],
        "repo_path": str(entry.get("repo_path") or "").strip()[:500],
        "template_path": template_path[:500],
        "skill_id": skill_id[:64],
        "component_library": str(entry.get("component_library") or "").strip()[:150],
        "pinned_commit": pinned_commit[:64],
        "status": status,
    }


def parse_design_bundle(raw_text: str, *, filename: str = "") -> ParsedDesignBundle:
    """Parst ein YAML- oder JSON-Bündel mit Design Guides und/oder Umsetzungsvorlagen."""
    text = (raw_text or "").strip()
    if not text:
        raise DesignImportError("Die Import-Datei ist leer.")
    if len(text.encode("utf-8")) > MAX_BUNDLE_BYTES:
        raise DesignImportError("Die Import-Datei ist größer als 5 MB.")

    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise DesignImportError(f"Ungültiges YAML/JSON-Format: {exc}") from exc

    if not isinstance(parsed, dict):
        raise DesignImportError("Die Import-Datei muss ein YAML-/JSON-Objekt auf oberster Ebene enthalten.")

    raw_guides: list[Any] = []
    if "design_guides" in parsed and parsed["design_guides"] is not None:
        if not isinstance(parsed["design_guides"], list):
            raise DesignImportError("'design_guides' muss eine Liste sein.")
        raw_guides.extend(parsed["design_guides"])
    if "design_guide" in parsed and parsed["design_guide"] is not None:
        raw_guides.append(parsed["design_guide"])

    raw_templates: list[Any] = []
    if "implementation_templates" in parsed and parsed["implementation_templates"] is not None:
        if not isinstance(parsed["implementation_templates"], list):
            raise DesignImportError("'implementation_templates' muss eine Liste sein.")
        raw_templates.extend(parsed["implementation_templates"])
    if "implementation_template" in parsed and parsed["implementation_template"] is not None:
        raw_templates.append(parsed["implementation_template"])

    if not raw_guides and not raw_templates:
        raise DesignImportError(
            "Keine Einträge gefunden. Erwartet werden 'design_guides' und/oder 'implementation_templates'."
        )

    guides = [_normalize_guide_entry(g, idx) for idx, g in enumerate(raw_guides)]
    templates = [_normalize_template_entry(t, idx) for idx, t in enumerate(raw_templates)]
    return ParsedDesignBundle(design_guides=guides, implementation_templates=templates)


def apply_design_bundle(parsed: ParsedDesignBundle, *, dry_run: bool = False) -> dict[str, Any]:
    """Importiert Design Guides und Umsetzungsvorlagen idempotent (Abgleich per Name)."""
    guide_names = [g["name"] for g in parsed.design_guides]
    template_names = [t["name"] for t in parsed.implementation_templates]

    if dry_run:
        existing_guides = {n.lower() for n in DesignGuide.objects.values_list("name", flat=True)}
        existing_templates = {n.lower() for n in ImplementationTemplate.objects.values_list("name", flat=True)}
        guides_created = sum(1 for g in parsed.design_guides if g["name"].lower() not in existing_guides)
        guides_updated = len(parsed.design_guides) - guides_created
        templates_created = sum(1 for t in parsed.implementation_templates if t["name"].lower() not in existing_templates)
        templates_updated = len(parsed.implementation_templates) - templates_created
        return {
            "guides_created": guides_created,
            "guides_updated": guides_updated,
            "templates_created": templates_created,
            "templates_updated": templates_updated,
            "guide_names": guide_names,
            "template_names": template_names,
            "dry_run": True,
        }

    guides_created = 0
    guides_updated = 0
    templates_created = 0
    templates_updated = 0

    with transaction.atomic():
        guides_by_lower: dict[str, DesignGuide] = {
            g.name.lower(): g for g in DesignGuide.objects.all()
        }

        for item in parsed.design_guides:
            key = item["name"].lower()
            existing = guides_by_lower.get(key)
            has_tokens = bool(item["tokens_json"])
            if existing is None:
                guide = DesignGuide.objects.create(
                    name=item["name"],
                    description=item["description"],
                    penpot_ref=item["penpot_ref"],
                    tokens_version=item["tokens_version"],
                    tokens_json=item["tokens_json"],
                    tokens_filename=item["tokens_filename"],
                    tokens_updated_at=timezone.now() if has_tokens else None,
                )
                guides_by_lower[key] = guide
                guides_created += 1
            else:
                existing.name = item["name"]
                existing.description = item["description"]
                existing.penpot_ref = item["penpot_ref"]
                existing.tokens_version = item["tokens_version"]
                if item["tokens_filename"]:
                    existing.tokens_filename = item["tokens_filename"]
                if has_tokens:
                    existing.tokens_json = item["tokens_json"]
                    existing.tokens_updated_at = timezone.now()
                existing.save()
                guides_updated += 1

        templates_by_lower: dict[str, ImplementationTemplate] = {
            t.name.lower(): t for t in ImplementationTemplate.objects.select_related("design_guide").all()
        }

        for item in parsed.implementation_templates:
            guide_ref = None
            if item["design_guide_name"]:
                guide_ref = guides_by_lower.get(item["design_guide_name"].lower())
                if guide_ref is None:
                    raise DesignImportError(
                        f"Umsetzungsvorlage '{item['name']}' verweist auf unbekannten Design Guide "
                        f"'{item['design_guide_name']}'."
                    )

            key = item["name"].lower()
            existing = templates_by_lower.get(key)
            if existing is None:
                tpl = ImplementationTemplate.objects.create(
                    name=item["name"],
                    description=item["description"],
                    design_guide=guide_ref,
                    dummy_profile=item["dummy_profile"],
                    technology=item["technology"],
                    git_url=item["git_url"],
                    repo_path=item["repo_path"],
                    template_path=item["template_path"],
                    skill_id=item["skill_id"],
                    component_library=item["component_library"],
                    pinned_commit=item["pinned_commit"],
                    status=item["status"],
                )
                templates_by_lower[key] = tpl
                templates_created += 1
            else:
                existing.name = item["name"]
                existing.description = item["description"]
                existing.design_guide = guide_ref
                existing.dummy_profile = item["dummy_profile"]
                existing.technology = item["technology"]
                existing.git_url = item["git_url"]
                existing.repo_path = item["repo_path"]
                existing.template_path = item["template_path"]
                existing.skill_id = item["skill_id"]
                existing.component_library = item["component_library"]
                existing.pinned_commit = item["pinned_commit"]
                existing.status = item["status"]
                existing.save()
                templates_updated += 1

    return {
        "guides_created": guides_created,
        "guides_updated": guides_updated,
        "templates_created": templates_created,
        "templates_updated": templates_updated,
        "guide_names": guide_names,
        "template_names": template_names,
        "dry_run": False,
    }
