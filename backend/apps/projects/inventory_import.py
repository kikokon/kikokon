"""
Idempotenter Import eines Hof-/Infrastruktur-Inventars aus Markdown (`INVENTAR.md`)
in den KIKokon-Anwendungskatalog.

Sicherheitsregel: Abschnitte mit „Zugangsdaten“ in der Überschrift werden vollständig übersprungen.
"""
from dataclasses import dataclass, field
import re
from typing import Dict, List, Optional, Tuple
from django.db import transaction

from .models_applications import Application, ApplicationDependency

IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")


@dataclass
class ParsedInventory:
    applications: List[Dict[str, str]] = field(default_factory=list)
    dependencies: List[Tuple[str, str, str]] = field(default_factory=list)


def _strip_md(text: str) -> str:
    val = MD_LINK_RE.sub(r"\1", text or "")
    val = val.replace("**", "").replace("__", "").replace("`", "").replace("*", "")
    return re.sub(r"\s+", " ", val).strip()


def _clean_entity_name(raw: str) -> str:
    cleaned = _strip_md(raw)
    if not cleaned:
        return ""
    cleaned = re.split(r"\s+\(|;", cleaned, maxsplit=1)[0].strip()
    if cleaned in ("", "-", "–", "—"):
        return ""
    return cleaned[:150]


def _classify_device_type(name: str, full_row_text: str = "") -> str:
    probe = f"{name} {full_row_text}".lower()
    # Erkennung von Gerätenamen aus fremden Inventarlisten (Hardwarebezeichnungen, kein Produktname)
    if "raspberry" in probe or "imac" in probe or re.search(r"\bpc\b", probe):
        return "SERVER"
    if "fritz" in probe or "unifi" in probe or "ddns" in probe:
        return "NETWORK"
    return "DEVICE"


def _split_table_row(line: str) -> List[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_separator_row(cells: List[str]) -> bool:
    if not cells:
        return False
    return all(bool(re.fullmatch(r":?-{2,}:?", c.strip())) for c in cells if c.strip() != "") and any(
        c.strip() for c in cells
    )


def _build_description(headers: List[str], cells: List[str], skip_idx: int) -> str:
    parts: List[str] = []
    for idx, val in enumerate(cells):
        if idx == skip_idx or idx >= len(headers):
            continue
        clean_val = _strip_md(val)
        if not clean_val or clean_val in ("-", "–", "—"):
            continue
        col_title = _strip_md(headers[idx])
        parts.append(f"{col_title}: {clean_val}" if col_title else clean_val)
    return " · ".join(parts)


def parse_inventory_markdown(text: str) -> ParsedInventory:
    """
    Liest Geräte-, Dienst-, Platinen- und Web-App-Tabellen aus `INVENTAR.md` aus
    und ignoriert jeden Abschnitt mit „Zugangsdaten“ in der Überschrift.
    """
    lines = (text or "").splitlines()
    apps_by_name: Dict[str, Dict[str, str]] = {}
    deps_seen: List[Tuple[str, str, str]] = []
    ip_to_device: Dict[str, str] = {}
    server_names: List[str] = []

    current_heading = ""
    skip_section = False
    i = 0
    n = len(lines)

    def _upsert_parsed_app(name: str, service_type: str, desc: str) -> None:
        existing = apps_by_name.get(name)
        if existing is None:
            apps_by_name[name] = {
                "name": name,
                "service_type": service_type,
                "description": desc,
            }
        else:
            if desc and desc not in existing["description"]:
                existing["description"] = (
                    f"{existing['description']} | {desc}" if existing["description"] else desc
                )

    def _resolve_host_for_heading(heading: str) -> Optional[str]:
        for ip in IPV4_RE.findall(heading):
            if ip in ip_to_device:
                return ip_to_device[ip]
        lower_h = heading.lower()
        for srv in server_names:
            if srv.lower() in lower_h:
                return srv
        if "pi 5" in lower_h:
            for srv in server_names:
                if "pi 5" in srv.lower() or "raspberry" in srv.lower():
                    return srv
        return None

    while i < n:
        raw_line = lines[i]
        stripped = raw_line.strip()

        if stripped.startswith("#"):
            current_heading = _strip_md(stripped.lstrip("#"))
            skip_section = "zugangsdaten" in current_heading.lower()
            i += 1
            continue

        if skip_section:
            i += 1
            continue

        if "|" in stripped and i + 1 < n and "|" in lines[i + 1]:
            headers = [_strip_md(h) for h in _split_table_row(stripped)]
            sep_cells = _split_table_row(lines[i + 1])
            if headers and _is_separator_row(sep_cells):
                i += 2
                rows: List[List[str]] = []
                while i < n and "|" in lines[i].strip() and not lines[i].strip().startswith("#"):
                    row_cells = _split_table_row(lines[i])
                    if not _is_separator_row(row_cells):
                        rows.append(row_cells)
                    i += 1

                first_col = headers[0].lower() if headers else ""
                lower_headers = [h.lower() for h in headers]

                # 1) Geräte-Tabelle (Spalte 1 = Gerät)
                if first_col == "gerät":
                    for r in rows:
                        if not r:
                            continue
                        name = _clean_entity_name(r[0])
                        if not name:
                            continue
                        stype = _classify_device_type(name, _strip_md(r[0]))
                        desc = _build_description(headers, r, skip_idx=0)
                        _upsert_parsed_app(name, stype, desc)
                        if stype == "SERVER" and name not in server_names:
                            server_names.append(name)
                        row_joined = " ".join(r[1:])
                        for ip in IPV4_RE.findall(row_joined):
                            ip_to_device.setdefault(ip, name)

                # 2) Dienste-Tabelle (Spalte 1 = Dienst)
                elif first_col == "dienst":
                    host_name = _resolve_host_for_heading(current_heading)
                    for r in rows:
                        if not r:
                            continue
                        name = _clean_entity_name(r[0])
                        if not name:
                            continue
                        desc = _build_description(headers, r, skip_idx=0)
                        _upsert_parsed_app(name, "APPLICATION", desc)
                        if host_name and host_name != name:
                            dep_tuple = (name, host_name, "RUNS_ON")
                            if dep_tuple not in deps_seen:
                                deps_seen.append(dep_tuple)

                # 3) Platinen-Tabelle (Spalte 1 = IP und eine Spalte „Ort (MQTT)“)
                elif first_col == "ip" and any("ort (mqtt)" in h for h in lower_headers):
                    name_idx = next(idx for idx, h in enumerate(lower_headers) if "ort (mqtt)" in h)
                    for r in rows:
                        if len(r) <= name_idx:
                            continue
                        name = _clean_entity_name(r[name_idx])
                        if not name:
                            continue
                        desc = _build_description(headers, r, skip_idx=name_idx)
                        _upsert_parsed_app(name, "DEVICE", desc)

                # 4) Web-Apps-Tabelle (Spalte 1 = Pfad und Spalte „App“ vorhanden)
                elif first_col == "pfad" and "app" in lower_headers:
                    app_idx = lower_headers.index("app")
                    for r in rows:
                        if len(r) <= app_idx:
                            continue
                        name = _clean_entity_name(r[app_idx])
                        if not name:
                            continue
                        desc = _build_description(headers, r, skip_idx=app_idx)
                        _upsert_parsed_app(name, "APPLICATION", desc)

                continue

        i += 1

    return ParsedInventory(
        applications=list(apps_by_name.values()),
        dependencies=deps_seen,
    )


def apply_inventory(parsed: ParsedInventory) -> Dict[str, int]:
    """
    Schreibt ein geparstes Inventar idempotent in die Datenbank.
    Bestehende Owner-, Lifecycle-, Kritikalitäts- und Herkunftsfelder werden NIE überschrieben.
    """
    created_count = 0
    updated_count = 0
    dep_count = 0

    with transaction.atomic():
        by_name: Dict[str, Application] = {}
        for item in parsed.applications:
            name = item["name"]
            service_type = item["service_type"]
            description = item.get("description", "")

            existing = Application.objects.filter(name=name).first()
            if existing is None:
                app = Application.objects.create(
                    name=name,
                    description=description,
                    service_type=service_type,
                    lifecycle_status="IN_OPERATION",
                    origin="IMPORT",
                )
                created_count += 1
                by_name[name] = app
            else:
                changed_fields: List[str] = []
                if existing.description != description:
                    existing.description = description
                    changed_fields.append("description")
                if existing.service_type != service_type:
                    existing.service_type = service_type
                    changed_fields.append("service_type")
                if changed_fields:
                    changed_fields.append("updated_at")
                    existing.save(update_fields=changed_fields)
                updated_count += 1
                by_name[name] = existing

        for src_name, tgt_name, kind in parsed.dependencies:
            src = by_name.get(src_name) or Application.objects.filter(name=src_name).first()
            tgt = by_name.get(tgt_name) or Application.objects.filter(name=tgt_name).first()
            if src is None or tgt is None or src.id == tgt.id:
                continue
            _, dep_created = ApplicationDependency.objects.get_or_create(
                source=src,
                target=tgt,
                kind=kind,
                defaults={
                    "origin": "IMPORT",
                    "status": "CONFIRMED",
                },
            )
            if dep_created:
                dep_count += 1

    return {
        "created": created_count,
        "updated": updated_count,
        "dependencies": dep_count,
    }
