"""TW-470: SBOM-Komponentenliste normalisieren, aus CycloneDX lesen, Kennzahlen berechnen, Datei erzeugen."""
from __future__ import annotations

import json
from typing import Any, Iterable

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
MAX_COMPONENTS = 20000
MAX_VULNS_PER_COMPONENT = 200
DEFAULT_MAX_UPLOAD_KB = 10240

_LIMITS = {"name": 300, "version": 120, "type": 40, "license": 300, "purl": 1000}


class SbomInputError(ValueError):
    """Ungültige oder zu große SBOM."""


def max_upload_bytes() -> int:
    """Größenlimit aus den Admin-Einstellungen (KB), Fallback 10 MB."""
    try:
        from apps.system_settings.models import SystemSettings

        kb = int(SystemSettings.get_solo().sbom_max_upload_kb or DEFAULT_MAX_UPLOAD_KB)
    except Exception:  # noqa: BLE001 - Einstellungen nicht lesbar: sicherer Standard
        kb = DEFAULT_MAX_UPLOAD_KB
    return max(1, kb) * 1024


def normalize_severity(raw: Any) -> str:
    sev = str(raw or "").strip().upper()
    if sev == "MODERATE":
        return "MEDIUM"
    return sev if sev in SEVERITIES else "UNKNOWN"


def _text(value: Any, key: str) -> str:
    return str(value or "").strip()[: _LIMITS[key]]


def normalize_component(raw: dict) -> dict:
    vulns: list[dict] = []
    seen: set[str] = set()
    for vuln in (raw.get("vulnerabilities") or [])[:MAX_VULNS_PER_COMPONENT]:
        if not isinstance(vuln, dict):
            continue
        vid = str(vuln.get("id") or "").strip()[:80]
        if not vid or vid.upper() in seen:
            continue
        seen.add(vid.upper())
        vulns.append({"id": vid, "severity": normalize_severity(vuln.get("severity"))})
    issue = raw.get("license_issue")
    return {
        "name": _text(raw.get("name"), "name"),
        "version": _text(raw.get("version"), "version"),
        "type": _text(raw.get("type") or "library", "type"),
        "license": _text(raw.get("license"), "license"),
        "purl": _text(raw.get("purl"), "purl"),
        "license_issue": issue if isinstance(issue, bool) else None,
        "vulnerabilities": vulns,
    }


def normalize_components(items: Iterable[dict]) -> list[dict]:
    result = [normalize_component(c) for c in items if isinstance(c, dict)]
    result = [c for c in result if c["name"]]
    if len(result) > MAX_COMPONENTS:
        raise SbomInputError(f"Zu viele Komponenten (höchstens {MAX_COMPONENTS}).")
    return result


def compute_metrics(components: list[dict]) -> dict:
    """Kennzahlen aus der Liste. license_issues nur, wenn die Liste Lizenzbewertungen enthält."""
    counts = {sev: 0 for sev in SEVERITIES}
    for comp in components:
        for vuln in comp.get("vulnerabilities") or []:
            sev = vuln.get("severity")
            if sev in counts:
                counts[sev] += 1
    flags = [c.get("license_issue") for c in components if isinstance(c.get("license_issue"), bool)]
    return {
        "sbom_components_total": len(components),
        "sbom_vuln_critical": counts["CRITICAL"],
        "sbom_vuln_high": counts["HIGH"],
        "sbom_vuln_medium": counts["MEDIUM"],
        "sbom_vuln_low": counts["LOW"],
        "sbom_license_issues": sum(1 for f in flags if f) if flags else None,
    }


def _cyclonedx_license(component: dict) -> str:
    parts: list[str] = []
    for entry in component.get("licenses") or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("expression"):
            parts.append(str(entry["expression"]))
            continue
        lic = entry.get("license") or {}
        if isinstance(lic, dict):
            value = lic.get("id") or lic.get("name")
            if value:
                parts.append(str(value))
    if len(parts) > 1:
        return " AND ".join(f"({p})" if " " in p else p for p in parts)
    return parts[0] if parts else ""


def _highest_severity(ratings: Any) -> str:
    found = {normalize_severity(r.get("severity")) for r in ratings or [] if isinstance(r, dict)}
    for sev in SEVERITIES:
        if sev in found:
            return sev
    return "UNKNOWN"


def parse_cyclonedx(doc: Any) -> tuple[list[dict], str]:
    """Liest Komponenten und Schwachstellen aus einem CycloneDX-JSON. Gibt (Komponenten, Format) zurück."""
    if not isinstance(doc, dict) or str(doc.get("bomFormat") or "") != "CycloneDX":
        raise SbomInputError("Keine CycloneDX-JSON-Datei (bomFormat fehlt).")
    raw_components = doc.get("components") or []
    if not isinstance(raw_components, list):
        raise SbomInputError("components muss eine Liste sein.")

    flat: list[dict] = []
    stack = list(raw_components)
    while stack:  # verschachtelte Komponenten (components[].components) mitnehmen
        comp = stack.pop(0)
        if not isinstance(comp, dict):
            continue
        flat.append(comp)
        stack.extend(c for c in comp.get("components") or [] if isinstance(c, dict))
        if len(flat) > MAX_COMPONENTS:
            raise SbomInputError(f"Zu viele Komponenten (höchstens {MAX_COMPONENTS}).")

    vulns_by_ref: dict[str, list[dict]] = {}
    for vuln in doc.get("vulnerabilities") or []:
        if not isinstance(vuln, dict) or not vuln.get("id"):
            continue
        entry = {"id": str(vuln["id"]), "severity": _highest_severity(vuln.get("ratings"))}
        for affect in vuln.get("affects") or []:
            ref = affect.get("ref") if isinstance(affect, dict) else None
            if ref:
                vulns_by_ref.setdefault(str(ref), []).append(entry)

    components = []
    for comp in flat:
        name = str(comp.get("name") or "")
        group = str(comp.get("group") or "")
        ref = str(comp.get("bom-ref") or "")
        components.append({
            "name": f"{group}/{name}" if group and name else name,
            "version": comp.get("version"),
            "type": comp.get("type"),
            "license": _cyclonedx_license(comp),
            "purl": comp.get("purl"),
            "vulnerabilities": vulns_by_ref.get(ref, []) if ref else [],
        })
    spec = str(doc.get("specVersion") or "").strip()
    return normalize_components(components), (f"CycloneDX {spec}" if spec else "CycloneDX")[:40]


def build_cyclonedx(components: list[dict], *, commit_sha: str = "", name: str = "") -> dict:
    """Erzeugt ein CycloneDX-1.5-Dokument aus der gespeicherten Liste (wenn keine Datei hochgeladen wurde)."""
    bom_components = []
    vulnerabilities: dict[str, dict] = {}
    for idx, comp in enumerate(components):
        ref = comp.get("purl") or f"component-{idx}"
        item: dict[str, Any] = {"bom-ref": ref, "type": comp.get("type") or "library", "name": comp.get("name", "")}
        if comp.get("version"):
            item["version"] = comp["version"]
        if comp.get("purl"):
            item["purl"] = comp["purl"]
        if comp.get("license"):
            item["licenses"] = [{"expression": comp["license"]}]
        bom_components.append(item)
        for vuln in comp.get("vulnerabilities") or []:
            entry = vulnerabilities.setdefault(vuln["id"], {
                "id": vuln["id"],
                "ratings": [{"severity": str(vuln.get("severity") or "unknown").lower()}],
                "affects": [],
            })
            entry["affects"].append({"ref": ref})
    metadata: dict[str, Any] = {"tools": [{"name": "KIKokon"}]}
    if name or commit_sha:
        metadata["component"] = {"type": "application", "name": name or "unbekannt"}
        if commit_sha:
            metadata["component"]["version"] = commit_sha
    doc: dict[str, Any] = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": metadata,
        "components": bom_components,
    }
    if vulnerabilities:
        doc["vulnerabilities"] = list(vulnerabilities.values())
    return doc


def snapshot_document(snapshot, owner_name: str) -> str:
    """Originaldatei, sonst aus der Liste erzeugtes CycloneDX-JSON."""
    if snapshot.document:
        return snapshot.document
    return json.dumps(
        build_cyclonedx(snapshot.components or [], commit_sha=snapshot.commit_sha, name=owner_name),
        ensure_ascii=False,
        indent=2,
    )


def _snapshot_for(owner, kind: str):
    from ninja.errors import HttpError

    from .models import SbomSnapshot

    lookup = {"project": owner} if kind == "project" else {"application": owner}
    snapshot = SbomSnapshot.objects.filter(**lookup).first()
    if snapshot is None:
        raise HttpError(404, "Für diesen Eintrag ist keine SBOM-Komponentenliste gespeichert.")
    return snapshot


def serialize_snapshot(owner, kind: str) -> dict:
    snapshot = _snapshot_for(owner, kind)
    return {
        "owner_kind": kind,
        "owner_id": owner.id,
        "owner_name": owner.name,
        "commit_sha": snapshot.commit_sha,
        "scanner": snapshot.scanner,
        "sbom_format": snapshot.sbom_format,
        "updated_at": snapshot.updated_at,
        "has_document": bool(snapshot.document),
        "components": snapshot.components or [],
    }


def download_response(owner):
    import re

    from django.http import HttpResponse

    kind = "application" if owner.__class__.__name__ == "Application" else "project"
    snapshot = _snapshot_for(owner, kind)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", owner.name).strip("-")[:60] or kind
    sha = re.sub(r"[^A-Za-z0-9]", "", snapshot.commit_sha or "")[:12]
    filename = f"sbom-{slug}{'-' + sha if sha else ''}.cdx.json"
    response = HttpResponse(snapshot_document(snapshot, owner.name), content_type="application/vnd.cyclonedx+json")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["X-Content-Type-Options"] = "nosniff"
    return response
