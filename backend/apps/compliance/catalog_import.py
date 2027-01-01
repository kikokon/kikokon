"""Idempotenter Import eines Prüfkatalogs aus Markdown/YAML/JSON oder Repo-URL (TW-429)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote

import requests
import yaml
from django.conf import settings as django_settings
from django.db import transaction
from django.utils.text import slugify

from config.outbound_http import download_forgejo_text

from apps.ai_assistant.design_template_context import TEMPLATE_SECRET_RE
from apps.compliance.models import CheckCatalog

MAX_CATALOG_BYTES = 5 * 1024 * 1024

_H1_RE = re.compile(r"^#\s+(.+?)\s*$")
_SECTION_HEADING_RE = re.compile(r"^###\s+(.+?)\s*$")
_SECTION_CODE_RE = re.compile(r"\(`([A-ZÄÖÜ0-9_-]+)`\)")
_ITEM_LINE_RE = re.compile(
    r"^\s*-\s+(?:→\s*(?:bei\s+(?:JA|NEIN)\s+)?)?\*\*([A-ZÄÖÜ0-9]+-(?:\d+[a-z]?|GU))\*\*\s*(.+?)\s*$"
)
_ANSWER_TYPE_RE = re.compile(r"`(JA/NEIN|TEXT|AUSWAHL(?::[^`]+)?)`")
_RULE_ROW_RE = re.compile(r"^\|\s*([A-Z]+-\d+)\s*\|\s*(.+?)\s*\|$")
_VERSION_QUELLE_RE = re.compile(r"\bVersion\s+([0-9]+(?:\.[0-9]+)*)\b", re.IGNORECASE)
_VERSION_YAML_RE = re.compile(r'version_checkliste:\s*["\']?([^"\'\s]+)["\']?', re.IGNORECASE)
_META_LINE_RE = re.compile(r"^\*\*(Quelle|Zweck[^*]*):\*\*\s*(.+?)\s*$")


class CatalogImportError(Exception):
    """Fachlicher oder Sicherheitsfehler beim Prüfkatalog-Import."""


@dataclass
class ParsedCheckCatalog:
    slug: str
    name: str
    version: str = ""
    description: str = ""
    sections: list[dict[str, Any]] = field(default_factory=list)
    mandatory_rules: list[dict[str, str]] = field(default_factory=list)
    markdown_content: str = ""

    @property
    def item_count(self) -> int:
        return sum(len(s.get("items") or []) for s in self.sections)


def _clean_repo_path(raw: str) -> str:
    cleaned = (raw or "").strip().replace("\\", "/")
    if not cleaned:
        raise CatalogImportError("Dateipfad im Repository darf nicht leer sein.")
    if cleaned.startswith("/"):
        raise CatalogImportError("Der Pfad im Repository muss relativ sein (kein führender '/').")
    cleaned = cleaned.strip("/")
    if not cleaned or ".." in cleaned.split("/"):
        raise CatalogImportError("Ungültiger Dateipfad im Repository.")
    if TEMPLATE_SECRET_RE.search(cleaned.lower()):
        raise CatalogImportError(f"Pfad '{cleaned}' ist aus Sicherheitsgründen nicht erlaubt.")
    return cleaned


def fetch_catalog_from_repo(git_url: str, file_path: str, ref: str = "") -> str:
    """Lädt eine Prüfkatalog-Datei per Forgejo-API (SSRF-geschützt über FORGEJO_BASE_URL)."""
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    clean_path = _clean_repo_path(file_path)
    try:
        base_url, owner, repo = parse_forgejo_repo(git_url)
    except ForgejoSyncError as exc:
        raise CatalogImportError(str(exc)) from exc

    token = str(getattr(django_settings, "FORGEJO_API_TOKEN", "") or "").strip()
    headers = {"Authorization": f"token {token}"} if token else {}
    params = {"ref": ref.strip()} if (ref or "").strip() else None
    url = f"{base_url}/api/v1/repos/{owner}/{repo}/raw/{quote(clean_path)}"
    try:
        return download_forgejo_text(
            requests.get, url, headers=headers, params=params, timeout=15, max_bytes=MAX_CATALOG_BYTES,
        )
    except requests.RequestException as exc:
        raise CatalogImportError(f"Abruf aus dem Repository fehlgeschlagen: {exc}") from exc


def _derive_slug(explicit_slug: str, name: str, filename: str) -> str:
    candidate = slugify((explicit_slug or "").strip())
    if not candidate:
        candidate = slugify(Path(filename).stem if filename else "") or slugify(name)
    if not candidate:
        candidate = "pruefkatalog"
    return candidate[:120]


def _parse_structured_catalog(
    data: dict[str, Any],
    *,
    raw_text: str,
    filename: str = "",
    slug: str = "",
    name: str = "",
    version: str = "",
) -> ParsedCheckCatalog:
    cat_name = (name or str(data.get("name") or "")).strip()
    if not cat_name:
        raise CatalogImportError("Prüfkatalog (YAML/JSON) benötigt das Feld 'name'.")
    cat_version = (version or str(data.get("version") or "")).strip()[:64]
    cat_description = str(data.get("description") or "").strip()
    cat_slug = _derive_slug(slug or str(data.get("slug") or ""), cat_name, filename)

    raw_sections = data.get("sections") or []
    if not isinstance(raw_sections, list):
        raise CatalogImportError("'sections' muss eine Liste sein.")
    sections: list[dict[str, Any]] = []
    for idx, sec in enumerate(raw_sections):
        if not isinstance(sec, dict):
            raise CatalogImportError(f"sections[{idx}] muss ein Objekt sein.")
        sec_title = str(sec.get("title") or "").strip()
        if not sec_title:
            raise CatalogImportError(f"sections[{idx}] benötigt das Feld 'title'.")
        sec_code = str(sec.get("code") or "").strip()
        raw_items = sec.get("items") or []
        if not isinstance(raw_items, list):
            raise CatalogImportError(f"sections[{idx}].items muss eine Liste sein.")
        items: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "").strip()
            question = str(item.get("question") or "").strip()
            if not item_id or not question:
                continue
            items.append(
                {
                    "id": item_id,
                    "question": question,
                    "answer_type": str(item.get("answer_type") or "TEXT").strip(),
                    "conditional": bool(item.get("conditional", False)),
                }
            )
        sections.append({"code": sec_code, "title": sec_title, "items": items})

    raw_rules = data.get("mandatory_rules") or []
    if not isinstance(raw_rules, list):
        raise CatalogImportError("'mandatory_rules' muss eine Liste sein.")
    mandatory_rules: list[dict[str, str]] = []
    for rule in raw_rules:
        if isinstance(rule, dict):
            rule_id = str(rule.get("id") or "").strip()
            rule_text = str(rule.get("rule") or rule.get("text") or "").strip()
            if rule_id and rule_text:
                mandatory_rules.append({"id": rule_id, "rule": rule_text})

    total_items = sum(len(s["items"]) for s in sections)
    if total_items == 0 and not mandatory_rules:
        raise CatalogImportError("Prüfkatalog enthält weder Prüfpunkte noch MUSS-Regeln.")

    return ParsedCheckCatalog(
        slug=cat_slug,
        name=cat_name[:200],
        version=cat_version,
        description=cat_description,
        sections=sections,
        mandatory_rules=mandatory_rules,
        markdown_content=raw_text,
    )


def _parse_markdown_catalog(
    raw_text: str,
    *,
    filename: str = "",
    slug: str = "",
    name: str = "",
    version: str = "",
) -> ParsedCheckCatalog:
    lines = raw_text.splitlines()
    title = ""
    meta_parts: list[str] = []
    detected_version = ""
    sections: list[dict[str, Any]] = []
    mandatory_rules: list[dict[str, str]] = []

    current_section: dict[str, Any] | None = None
    in_code_fence = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            continue

        if in_code_fence:
            if not detected_version:
                m_ver_yaml = _VERSION_YAML_RE.search(stripped)
                if m_ver_yaml:
                    detected_version = m_ver_yaml.group(1).strip()
            continue

        if not title:
            m_h1 = _H1_RE.match(stripped)
            if m_h1:
                title = m_h1.group(1).strip()
                continue

        m_meta = _META_LINE_RE.match(stripped)
        if m_meta:
            meta_parts.append(f"{m_meta.group(1)}: {m_meta.group(2).strip()}")
            if not detected_version:
                m_ver = _VERSION_QUELLE_RE.search(m_meta.group(2))
                if m_ver:
                    detected_version = m_ver.group(1).strip()
            continue

        m_sec = _SECTION_HEADING_RE.match(stripped)
        if m_sec:
            raw_sec_title = m_sec.group(1).strip()
            m_code = _SECTION_CODE_RE.search(raw_sec_title)
            sec_code = m_code.group(1) if m_code else ""
            clean_title = re.sub(r"\s*\[[^\]]+\]\s*$", "", raw_sec_title).strip()
            clean_title = _SECTION_CODE_RE.sub("", clean_title).strip()
            clean_title = re.sub(r"\s{2,}", " ", clean_title).strip(" -")
            current_section = {"code": sec_code, "title": clean_title or raw_sec_title, "items": []}
            sections.append(current_section)
            continue

        m_item = _ITEM_LINE_RE.match(line)
        if m_item:
            if current_section is None:
                current_section = {"code": "ALLG", "title": "Allgemein", "items": []}
                sections.append(current_section)
            item_id = m_item.group(1).strip()
            rest = m_item.group(2).strip()
            m_ans = _ANSWER_TYPE_RE.search(rest)
            answer_type = m_ans.group(1).strip() if m_ans else "TEXT"
            question = _ANSWER_TYPE_RE.sub("", rest).strip().rstrip("·").strip()
            conditional = "→" in line
            current_section["items"].append(
                {
                    "id": item_id,
                    "question": question,
                    "answer_type": answer_type,
                    "conditional": conditional,
                }
            )
            continue

        m_rule = _RULE_ROW_RE.match(stripped)
        if m_rule:
            mandatory_rules.append({"id": m_rule.group(1).strip(), "rule": m_rule.group(2).strip()})

    populated_sections = [s for s in sections if s["items"]]
    total_items = sum(len(s["items"]) for s in populated_sections)
    if total_items == 0 and not mandatory_rules:
        raise CatalogImportError(
            "Im Prüfkatalog wurden weder Prüfpunkte (z. B. '- **AUTH-01** ...') noch MUSS-Regeln gefunden."
        )

    final_name = (name or title or (Path(filename).stem if filename else "") or "Prüfkatalog").strip()[:200]
    final_version = (version or detected_version or "1.0").strip()[:64]
    final_slug = _derive_slug(slug, final_name, filename)
    description = "\n".join(meta_parts[:2])

    return ParsedCheckCatalog(
        slug=final_slug,
        name=final_name,
        version=final_version,
        description=description,
        sections=populated_sections,
        mandatory_rules=mandatory_rules,
        markdown_content=raw_text,
    )


def parse_check_catalog(
    raw_text: str,
    *,
    filename: str = "",
    slug: str = "",
    name: str = "",
    version: str = "",
) -> ParsedCheckCatalog:
    """Parst einen Prüfkatalog aus Markdown (.md) oder strukturiertem YAML/JSON."""
    text = (raw_text or "").strip()
    if not text:
        raise CatalogImportError("Die Prüfkatalog-Datei ist leer.")
    if len(text.encode("utf-8")) > MAX_CATALOG_BYTES:
        raise CatalogImportError("Die Prüfkatalog-Datei ist größer als 5 MB.")

    suffix = Path(filename).suffix.lower() if filename else ""
    looks_like_structured = suffix in (".yaml", ".yml", ".json") or text.startswith("{")
    if looks_like_structured:
        try:
            loaded = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise CatalogImportError(f"Ungültiges YAML/JSON im Prüfkatalog: {exc}") from exc
        if isinstance(loaded, dict) and ("sections" in loaded or "mandatory_rules" in loaded):
            return _parse_structured_catalog(
                loaded,
                raw_text=raw_text,
                filename=filename,
                slug=slug,
                name=name,
                version=version,
            )

    return _parse_markdown_catalog(
        raw_text,
        filename=filename,
        slug=slug,
        name=name,
        version=version,
    )


def apply_check_catalog(
    parsed: ParsedCheckCatalog,
    *,
    source_type: str = "FILE",
    source_url: str = "",
    source_path: str = "",
    source_ref: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Speichert einen geparsten Prüfkatalog idempotent per Slug."""
    existing = CheckCatalog.objects.filter(slug=parsed.slug).first()
    if dry_run:
        return {
            "created": existing is None,
            "updated": existing is not None,
            "dry_run": True,
            "catalog_id": existing.id if existing else None,
            "slug": parsed.slug,
            "name": parsed.name,
            "version": parsed.version,
            "section_count": len(parsed.sections),
            "item_count": parsed.item_count,
            "mandatory_rule_count": len(parsed.mandatory_rules),
        }

    with transaction.atomic():
        catalog, created = CheckCatalog.objects.update_or_create(
            slug=parsed.slug,
            defaults={
                "name": parsed.name,
                "version": parsed.version,
                "description": parsed.description,
                "source_type": source_type,
                "source_url": (source_url or "").strip()[:500],
                "source_path": (source_path or "").strip()[:500],
                "source_ref": (source_ref or "").strip()[:120],
                "markdown_content": parsed.markdown_content,
                "sections": parsed.sections,
                "mandatory_rules": parsed.mandatory_rules,
                "is_active": True,
            },
        )

    return {
        "created": created,
        "updated": not created,
        "dry_run": False,
        "catalog_id": catalog.id,
        "slug": catalog.slug,
        "name": catalog.name,
        "version": catalog.version,
        "section_count": len(catalog.sections or []),
        "item_count": parsed.item_count,
        "mandatory_rule_count": len(catalog.mandatory_rules or []),
    }
