#!/usr/bin/env python3
"""Auswertung von npm audit und pip-audit mit Abbruch bei Hoch/Kritisch (TW-397).

Liest die JSON-Berichte von ``npm audit --json`` und ``pip-audit -f json`` sowie die
gepflegte Ausnahmedatei (``.forgejo/audit-exceptions.json``).

Regeln:
- Funde der Stufe HIGH oder CRITICAL lassen den Lauf mit Exit-Code 1 abbrechen,
  sofern keine gueltige (nicht abgelaufene, begruendete) Ausnahme hinterlegt ist.
- Funde der Stufe LOW oder MEDIUM (npm: moderate) werden protokolliert, brechen aber
  nicht ab.
- Defekte/fehlende Audit-Berichte oder ungueltige Ausnahmedateien brechen mit
  Exit-Code 2 ab (Fail-Closed).
- Optional (--report) werden CVE-Alarme und CycloneDX-SBOM-Kennzahlen best-effort an
  KIKokon gemeldet (nur auf push/workflow_dispatch, nicht auf PRs). Gemeldet werden alle
  Funde (TW-504): HIGH/CRITICAL mit Task, MEDIUM/LOW ohne Task, ausgenommene als DISMISSED.
  Mit --resolve-missing (nur main) werden nicht mehr auftretende CI-Eintraege aufgeloest.
  Fehlgeschlagene Meldungen erscheinen als ::warning::, beeinflussen den Exit-Code aber nicht.
- SBOM-Kennzahlen (TW-465) stammen ausschliesslich aus den SBOMs: Komponentenzahl und
  Lizenzhinweise (Positivliste ``.forgejo/license-allowlist.json``; fehlende/unbekannte
  und nicht gelistete Lizenzen zaehlen als Hinweis). Fehlt oder ist eine SBOM defekt,
  werden beide Werte als unbekannt (null) gemeldet und der Lauf endet mit Exit-Code 2.
- TW-470: Zusaetzlich geht die Komponentenliste (Name, Version, Typ, Lizenz, purl, offene CVEs)
  im selben Aufruf mit; KIKokon speichert sie als letzten Stand und berechnet die Kennzahlen daraus.
"""
from __future__ import annotations

import argparse
import dataclasses
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
from typing import Callable
import urllib.error
import urllib.parse
import urllib.request

# Basis-URL der KIKokon-API kommt aus der CI-Umgebung (TW-439), nicht aus dem Code.
API_BASE = (os.environ.get("KIKOKON_API_URL") or "http://127.0.0.1:8000/api/v1").rstrip("/")
ALERTS_API = f"{API_BASE}/compliance/security-alerts"
# Eigener Endpunkt mit X-Webhook-Secret: ALERTS_API selbst verlangt eine angemeldete Rolle.
ALERT_INGEST_API = f"{ALERTS_API}/ci-audit"
SBOM_API = f"{API_BASE}/projects/sbom-metrics"
PROJECT_ID = "00000000-0000-0000-0000-000000000001"
OSV_VULN_API = "https://api.osv.dev/v1/vulns/{vuln_id}"

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LICENSE_ALLOWLIST = REPO_ROOT / ".forgejo" / "license-allowlist.json"
# cyclonedx-py requirements liefert keine Lizenzen; die geprüfte Backend-SBOM (TW-468)
# ergänzt sie nur für exakt gleiche Name/Version-Paare.
DEFAULT_REVIEWED_BACKEND_SBOM = REPO_ROOT / "scripts" / "third-party-backend.cdx.json"
LICENSE_TOKEN_RE = re.compile(r"\(|\)|[^\s()]+")

BLOCKING_SEVERITIES = frozenset({"HIGH", "CRITICAL"})
VALID_ECOSYSTEMS = frozenset({"npm", "pip"})
GHSA_RE = re.compile(r"GHSA-[A-Za-z0-9]{4}-[A-Za-z0-9]{4}-[A-Za-z0-9]{4}", re.IGNORECASE)
CVE_RE = re.compile(r"CVE-\d{4}-\d{4,}", re.IGNORECASE)


class AuditConfigError(ValueError):
    """Ungueltige oder fehlende Ausnahmedatei."""


class AuditInputError(ValueError):
    """Defekter, fehlender oder fehlerhafter Audit-Bericht."""


@dataclasses.dataclass(frozen=True)
class AuditException:
    id: str
    ecosystem: str
    reason: str
    package: str | None = None
    expires: date | None = None
    reviewed_by: str | None = None
    ticket: str | None = None

    @property
    def id_upper(self) -> str:
        return self.id.strip().upper()

    @property
    def package_norm(self) -> str | None:
        return normalize_package_name(self.package, self.ecosystem) if self.package else None


@dataclasses.dataclass(frozen=True)
class AuditFinding:
    ecosystem: str
    package: str
    severity: str
    ids: tuple[str, ...]
    vulnerable_version: str = ""
    patched_version: str = ""
    summary: str = ""

    @property
    def primary_id(self) -> str:
        return self.ids[0] if self.ids else ""

    @property
    def id_set_upper(self) -> frozenset[str]:
        return frozenset(i.strip().upper() for i in self.ids if i and i.strip())

    @property
    def package_norm(self) -> str:
        return normalize_package_name(self.package, self.ecosystem)


@dataclasses.dataclass
class AuditEvaluation:
    blocking: list[AuditFinding]
    suppressed: list[tuple[AuditFinding, AuditException]]
    non_blocking: list[AuditFinding]
    severity_counts: dict[str, int]

    @property
    def passed(self) -> bool:
        return len(self.blocking) == 0


def normalize_package_name(name: str, ecosystem: str) -> str:
    clean = name.strip().lower()
    if ecosystem == "pip":
        return re.sub(r"[-_.]+", "-", clean)
    return clean


def normalize_severity(raw: str | None, *, default: str = "HIGH") -> str:
    if not raw:
        return default
    sev = str(raw).strip().upper()
    if sev == "MODERATE":
        return "MEDIUM"
    if sev in {"CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"}:
        return sev
    return default


def load_exceptions(
    path: Path,
    *,
    today: date | None = None,
) -> tuple[list[AuditException], list[AuditException]]:
    """Laedt und validiert Ausnahmen; trennt aktive von abgelaufenen Eintraegen."""
    if not path.exists():
        raise AuditConfigError(f"Ausnahmedatei nicht gefunden: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AuditConfigError(f"Ausnahmedatei nicht lesbar ({path}): {exc}") from exc

    if not isinstance(raw, dict) or not isinstance(raw.get("exceptions"), list):
        raise AuditConfigError(f"Ausnahmedatei ({path}) muss ein JSON-Objekt mit Liste 'exceptions' enthalten.")

    ref_date = today or date.today()
    active: list[AuditException] = []
    expired: list[AuditException] = []

    for idx, entry in enumerate(raw["exceptions"]):
        if not isinstance(entry, dict):
            raise AuditConfigError(f"Ausnahme #{idx + 1} in {path} muss ein JSON-Objekt sein.")

        exc_id = str(entry.get("id") or "").strip()
        if not exc_id:
            raise AuditConfigError(f"Ausnahme #{idx + 1} in {path}: Pflichtfeld 'id' fehlt oder ist leer.")

        ecosystem = str(entry.get("ecosystem") or "").strip().lower()
        if ecosystem not in VALID_ECOSYSTEMS:
            raise AuditConfigError(
                f"Ausnahme '{exc_id}': 'ecosystem' muss 'npm' oder 'pip' sein (erhalten: {ecosystem!r})."
            )

        reason = str(entry.get("reason") or "").strip()
        if not reason:
            raise AuditConfigError(
                f"Ausnahme '{exc_id}': Pflichtfeld 'reason' fehlt – jede Ausnahme muss fachlich begruendet sein."
            )

        package_raw = entry.get("package")
        package = str(package_raw).strip() if package_raw is not None and str(package_raw).strip() else None

        expires_val: date | None = None
        expires_raw = entry.get("expires")
        if expires_raw is not None and str(expires_raw).strip():
            try:
                expires_val = date.fromisoformat(str(expires_raw).strip())
            except ValueError as exc:
                raise AuditConfigError(
                    f"Ausnahme '{exc_id}': ungueltiges Ablaufdatum 'expires' ({expires_raw!r}, erwartet YYYY-MM-DD)."
                ) from exc

        reviewed_by = str(entry.get("reviewed_by") or "").strip() or None
        ticket = str(entry.get("ticket") or "").strip() or None

        item = AuditException(
            id=exc_id,
            ecosystem=ecosystem,
            reason=reason,
            package=package,
            expires=expires_val,
            reviewed_by=reviewed_by,
            ticket=ticket,
        )
        if expires_val is not None and expires_val < ref_date:
            expired.append(item)
        else:
            active.append(item)

    return active, expired


def _extract_npm_ids(advisory: dict) -> tuple[str, ...]:
    found: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        key = val.upper()
        if key not in seen:
            seen.add(key)
            found.append(val)

    for text in (str(advisory.get("url") or ""), str(advisory.get("title") or "")):
        for match in GHSA_RE.findall(text):
            _add("GHSA-" + match[5:].lower())
    for text in (str(advisory.get("url") or ""), str(advisory.get("title") or ""), str(advisory.get("cve") or "")):
        for match in CVE_RE.findall(text):
            _add(match.upper())
    source = advisory.get("source")
    if source is not None and str(source).strip():
        _add(f"NPM-{str(source).strip()}")
    return tuple(found)


def parse_npm_audit(data: object) -> list[AuditFinding]:
    """Extrahiert deduplizierte Findings aus ``npm audit --json`` (Audit Report v2)."""
    if not isinstance(data, dict):
        raise AuditInputError("npm-audit-Bericht ist kein JSON-Objekt.")
    if "error" in data and data["error"]:
        err = data["error"]
        summary = err.get("summary") if isinstance(err, dict) else str(err)
        raise AuditInputError(f"npm audit meldete einen Fehler statt eines Berichts: {summary}")
    vulns = data.get("vulnerabilities")
    if not isinstance(vulns, dict):
        raise AuditInputError("npm-audit-Bericht enthaelt kein gueltiges Feld 'vulnerabilities'.")

    findings: list[AuditFinding] = []
    seen: set[tuple[str, str]] = set()

    for pkg, info in vulns.items():
        if not isinstance(info, dict):
            continue
        via_list = info.get("via") or []
        dict_advisories = [v for v in via_list if isinstance(v, dict)]
        string_refs = [v for v in via_list if isinstance(v, str)]

        if dict_advisories:
            for adv in dict_advisories:
                adv_pkg = str(adv.get("name") or adv.get("dependency") or pkg).strip() or str(pkg)
                sev = normalize_severity(adv.get("severity") or info.get("severity"), default="HIGH")
                ids = _extract_npm_ids(adv)
                summary = str(adv.get("title") or f"npm audit ({sev}): {adv_pkg}").strip()[:300]
                dedup_key = (normalize_package_name(adv_pkg, "npm"), (ids[0] if ids else summary).upper())
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                findings.append(
                    AuditFinding(
                        ecosystem="npm",
                        package=adv_pkg,
                        severity=sev,
                        ids=ids,
                        vulnerable_version=str(adv.get("range") or info.get("range") or ""),
                        summary=summary,
                    )
                )
        else:
            # Transitive Knoten verweisen per Paketnamen auf ein anderes Paket in vulns.
            # Nur wenn kein solcher Verweis aufloesbar ist, als eigenes Fail-Safe-Finding erfassen.
            has_known_target = any(ref in vulns for ref in string_refs)
            if not has_known_target:
                sev = normalize_severity(info.get("severity"), default="HIGH")
                dedup_key = (normalize_package_name(str(pkg), "npm"), f"UNRESOLVED:{sev}")
                if dedup_key not in seen:
                    seen.add(dedup_key)
                    findings.append(
                        AuditFinding(
                            ecosystem="npm",
                            package=str(pkg),
                            severity=sev,
                            ids=(),
                            vulnerable_version=str(info.get("range") or ""),
                            summary=f"npm audit ({sev}): {pkg}",
                        )
                    )

    return findings


def _severity_from_cvss_score(score: float) -> str:
    if score >= 9.0:
        return "CRITICAL"
    if score >= 7.0:
        return "HIGH"
    if score >= 4.0:
        return "MEDIUM"
    return "LOW"


def resolve_osv_severity(
    vuln: dict,
    cache: dict[str, str],
    *,
    timeout: float = 5.0,
) -> str:
    """Ermittelt die Severity einer pip-audit-Luecke ueber die OSV-API (Fail-Safe: HIGH)."""
    vuln_id = str(vuln.get("id") or "").strip()
    aliases = [str(a).strip() for a in (vuln.get("aliases") or []) if str(a).strip()]
    ghsa_ids = [i for i in [vuln_id, *aliases] if i.upper().startswith("GHSA-")]
    candidates = [*ghsa_ids, *(i for i in [vuln_id, *aliases] if i and i not in ghsa_ids)]

    for candidate in candidates:
        key = candidate.upper()
        if key in cache:
            return cache[key]

    for candidate in candidates[:2]:
        url = OSV_VULN_API.format(vuln_id=urllib.parse.quote(candidate, safe=""))
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "kikokon-ci-audit"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
            continue

        db_sev = (data.get("database_specific") or {}).get("severity")
        if isinstance(db_sev, str) and db_sev.strip():
            resolved = normalize_severity(db_sev, default="HIGH")
            for cid in candidates:
                cache[cid.upper()] = resolved
            return resolved

        for sev_entry in data.get("severity") or []:
            if not isinstance(sev_entry, dict):
                continue
            raw_score = str(sev_entry.get("score") or "").strip()
            try:
                resolved = _severity_from_cvss_score(float(raw_score))
                for cid in candidates:
                    cache[cid.upper()] = resolved
                return resolved
            except ValueError:
                continue

    # Fail-Safe: Unbewertete pip-audit-Funde zaehlen als HIGH.
    for cid in candidates:
        cache[cid.upper()] = "HIGH"
    return "HIGH"


def parse_pip_audit(
    data: object,
    *,
    resolve_severity: Callable[[dict], str] | None = None,
) -> list[AuditFinding]:
    """Extrahiert deduplizierte Findings aus ``pip-audit -f json``."""
    if not isinstance(data, dict) or not isinstance(data.get("dependencies"), list):
        raise AuditInputError("pip-audit-Bericht enthaelt keine gueltige Liste 'dependencies'.")

    findings: list[AuditFinding] = []
    seen: set[tuple[str, str]] = set()

    for dep in data["dependencies"]:
        if not isinstance(dep, dict):
            continue
        pkg = str(dep.get("name") or "").strip()
        version = str(dep.get("version") or "").strip()
        for vuln in dep.get("vulns") or []:
            if not isinstance(vuln, dict):
                continue
            primary = str(vuln.get("id") or "").strip()
            aliases = [str(a).strip() for a in (vuln.get("aliases") or []) if str(a).strip()]
            ordered_ids: list[str] = []
            seen_ids: set[str] = set()
            for ident in [primary, *aliases]:
                if ident and ident.upper() not in seen_ids:
                    seen_ids.add(ident.upper())
                    ordered_ids.append(ident)

            dedup_key = (normalize_package_name(pkg, "pip"), (primary or ",".join(ordered_ids)).upper())
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            raw_sev = vuln.get("severity")
            if isinstance(raw_sev, str) and raw_sev.strip():
                severity = normalize_severity(raw_sev, default="HIGH")
            elif resolve_severity is not None:
                severity = normalize_severity(resolve_severity(vuln), default="HIGH")
            else:
                severity = "HIGH"

            findings.append(
                AuditFinding(
                    ecosystem="pip",
                    package=pkg,
                    severity=severity,
                    ids=tuple(ordered_ids),
                    vulnerable_version=version,
                    patched_version=",".join(str(v) for v in (vuln.get("fix_versions") or [])),
                    summary=str(vuln.get("description") or "pip-audit finding").strip()[:300],
                )
            )

    return findings


def match_exception(finding: AuditFinding, exceptions: list[AuditException]) -> AuditException | None:
    for exc in exceptions:
        if exc.ecosystem != finding.ecosystem:
            continue
        if exc.id_upper not in finding.id_set_upper:
            continue
        if exc.package_norm is not None and exc.package_norm != finding.package_norm:
            continue
        return exc
    return None


def evaluate_findings(
    findings: list[AuditFinding],
    active_exceptions: list[AuditException],
) -> AuditEvaluation:
    blocking: list[AuditFinding] = []
    suppressed: list[tuple[AuditFinding, AuditException]] = []
    non_blocking: list[AuditFinding] = []
    sev_counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}

    for finding in findings:
        if finding.severity in sev_counts:
            sev_counts[finding.severity] += 1
        matched = match_exception(finding, active_exceptions)
        if matched is not None:
            suppressed.append((finding, matched))
        elif finding.severity in BLOCKING_SEVERITIES:
            blocking.append(finding)
        else:
            non_blocking.append(finding)

    return AuditEvaluation(
        blocking=blocking,
        suppressed=suppressed,
        non_blocking=non_blocking,
        severity_counts=sev_counts,
    )


def _load_json_file(path: Path, label: str) -> object:
    if not path.exists():
        raise AuditInputError(f"{label}-Bericht nicht gefunden: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AuditInputError(f"{label}-Bericht ist kein gueltiges JSON ({path}): {exc}") from exc


@dataclasses.dataclass(frozen=True)
class SbomSummary:
    """Kennzahlen aus den SBOMs; ``None`` bedeutet unbekannt (keine Ersatzzahl)."""

    components_total: int | None
    license_issues: int | None
    license_findings: list[tuple[str, str]]
    errors: list[str]
    # TW-470: Komponentenliste (Name, Version, Typ, Lizenz, purl, license_issue) fuer KIKokon
    components: list[dict] = dataclasses.field(default_factory=list)


def load_license_allowlist(path: Path) -> frozenset[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AuditConfigError(f"Lizenz-Positivliste nicht lesbar ({path}): {exc}") from exc
    licenses = data.get("licenses") if isinstance(data, dict) else None
    if not isinstance(licenses, list) or not licenses or not all(
        isinstance(item, str) and item.strip() for item in licenses
    ):
        raise AuditConfigError(f"Lizenz-Positivliste {path} braucht eine nicht leere Liste 'licenses'.")
    return frozenset(item.strip().upper() for item in licenses)


def load_reviewed_licenses(path: Path) -> dict[str, str]:
    """Geprüft festgestellte Lizenzen (purl samt Version -> Lizenz) aus dem Abschnitt 'reviewed' der Positivliste."""
    allowed = load_license_allowlist(path)
    entries = json.loads(path.read_text(encoding="utf-8")).get("reviewed", [])
    reviewed: dict[str, str] = {}
    for entry in entries if isinstance(entries, list) else [None]:
        values = [entry.get(key) for key in ("purl", "license", "decision")] if isinstance(entry, dict) else []
        if len(values) != 3 or not all(isinstance(value, str) and value.strip() for value in values):
            raise AuditConfigError(f"Jeder Eintrag unter 'reviewed' in {path} braucht purl, license und decision.")
        purl, license_value = values[0].strip(), values[1].strip()
        if not re.fullmatch(r"pkg:[a-z]+/\S+@[^@\s]+", purl):
            raise AuditConfigError(f"'{purl}' unter 'reviewed' in {path} ist keine purl mit Version.")
        if not license_allowed(license_value, allowed):
            raise AuditConfigError(f"Lizenz '{license_value}' von '{purl}' steht nicht auf der Positivliste {path}.")
        reviewed[purl] = license_value
    return reviewed


def license_allowed(expression: str, allowed: frozenset[str]) -> bool:
    """Wertet einen SPDX-Ausdruck aus: OR = eine Alternative reicht, AND = alle noetig."""
    tokens = LICENSE_TOKEN_RE.findall(expression)
    pos = 0

    def parse_or() -> bool:
        nonlocal pos
        result = parse_and()
        while pos < len(tokens) and tokens[pos].upper() == "OR":
            pos += 1
            right = parse_and()
            result = result or right
        return result

    def parse_and() -> bool:
        nonlocal pos
        result = parse_atom()
        while pos < len(tokens) and tokens[pos].upper() == "AND":
            pos += 1
            right = parse_atom()
            result = result and right
        return result

    def parse_atom() -> bool:
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError("unvollstaendiger Lizenzausdruck")
        token = tokens[pos]
        pos += 1
        if token == "(":
            result = parse_or()
            if pos >= len(tokens) or tokens[pos] != ")":
                raise ValueError("fehlende Klammer im Lizenzausdruck")
            pos += 1
            return result
        if token in (")",) or token.upper() in {"AND", "OR", "WITH"}:
            raise ValueError(f"unerwartetes Token {token!r}")
        if pos < len(tokens) and tokens[pos].upper() == "WITH":
            # Ausnahmen (z. B. Classpath-exception) bleiben ungeprueft -> Hinweis.
            pos += 2
            return False
        return token.upper() in allowed

    try:
        result = parse_or()
    except ValueError:
        return False
    return result and pos == len(tokens)


def _component_licenses(component: dict) -> list[str]:
    values = []
    for entry in component.get("licenses") or []:
        if not isinstance(entry, dict):
            continue
        info = entry.get("license") if isinstance(entry.get("license"), dict) else {}
        value = entry.get("expression") or info.get("id") or info.get("name")
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return values


def _canonical_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _load_sbom_components(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("bomFormat") != "CycloneDX":
        raise ValueError("keine CycloneDX-SBOM")
    components = data.get("components")
    if not isinstance(components, list) or not all(isinstance(c, dict) for c in components):
        raise ValueError("Feld 'components' fehlt oder ist ungueltig")
    return components


def summarize_sboms(
    sbom_paths: list[Path],
    *,
    allowed_licenses: frozenset[str],
    reviewed_sbom: Path | None = None,
    reviewed_licenses: dict[str, str] | None = None,
) -> SbomSummary:
    errors: list[str] = []
    components: list[dict] = []
    if not sbom_paths:
        errors.append("keine SBOM angegeben")
    for path in sbom_paths:
        try:
            components.extend(_load_sbom_components(path))
        except (OSError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
    if errors:
        return SbomSummary(None, None, [], errors)

    reviewed: dict[tuple[str, str], list[str]] = {}
    if reviewed_sbom is not None:
        for component in _load_sbom_components(reviewed_sbom):
            key = (_canonical_name(str(component.get("name", ""))), str(component.get("version", "")))
            reviewed[key] = _component_licenses(component)

    allowed = frozenset(item.upper() for item in allowed_licenses)
    findings: list[tuple[str, str]] = []
    listed: list[dict] = []
    for component in components:
        name = str(component.get("name", "?"))
        licenses = _component_licenses(component)
        if not licenses:
            licenses = reviewed.get((_canonical_name(name), str(component.get("version", ""))), [])
        if not licenses:
            # Einzelfall ohne eigene Angabe: nur genau diese purl samt Version
            decided = (reviewed_licenses or {}).get(str(component.get("purl") or ""))
            licenses = [decided] if decided else []
        # Mehrere Lizenzeintraege einer Komponente gelten gemeinsam (CycloneDX: alle zutreffend).
        issue = not licenses or not all(license_allowed(value, allowed) for value in licenses)
        if not licenses:
            findings.append((name, "unbekannt"))
        elif issue:
            findings.append((name, " / ".join(licenses)))
        group = str(component.get("group") or "")
        listed.append({
            "name": f"{group}/{name}" if group else name,
            "version": str(component.get("version") or ""),
            "type": str(component.get("type") or "library"),
            "license": " AND ".join(f"({v})" if " " in v and len(licenses) > 1 else v for v in licenses),
            "purl": str(component.get("purl") or ""),
            "license_issue": issue,
        })
    return SbomSummary(len(components), len(findings), findings, [], listed)


def attach_open_vulnerabilities(components: list[dict], open_alerts: list[dict]) -> list[dict]:
    """TW-470: Haengt offene CVE-Eintraege an die passende Komponente (Name, bevorzugt gleiche Version).

    Funde ohne passende Komponente werden als eigener Eintrag angehaengt, damit die aus der Liste
    berechneten CVE-Zahlen den offenen Eintraegen der CVE-Ansicht entsprechen.
    """
    result = [dict(c, vulnerabilities=[]) for c in components]
    by_name: dict[str, list[dict]] = {}
    for comp in result:
        by_name.setdefault(_canonical_name(comp.get("name", "")), []).append(comp)
    for alert in open_alerts:
        pkg = str(alert.get("package_name") or "")
        version = str(alert.get("vulnerable_version") or "")
        candidates = by_name.get(_canonical_name(pkg), [])
        target = next((c for c in candidates if c.get("version") == version), candidates[0] if candidates else None)
        if target is None:
            target = {"name": pkg, "version": version, "type": "library", "license": "", "purl": "",
                      "license_issue": None, "vulnerabilities": []}
            result.append(target)
            by_name.setdefault(_canonical_name(pkg), []).append(target)
        vid = str(alert.get("cve_id") or "") or f"{pkg}-advisory"
        if all(v["id"] != vid for v in target["vulnerabilities"]):
            target["vulnerabilities"].append({"id": vid, "severity": alert.get("severity", "")})
    return result


def _alert_key(cve_id: str, package_name: str, vulnerable_version: str) -> tuple[str, str, str]:
    """Gleicher Deduplizierungsschluessel wie im KIKokon-Ingest (Paket + CVE bzw. Version)."""
    cve = (cve_id or "").strip().lower()
    pkg = (package_name or "").strip().lower()
    return (pkg, cve, "") if cve else (pkg, "", (vulnerable_version or "").strip())


def build_alert_payloads(evaluation: AuditEvaluation) -> list[dict]:
    """Alle Funde als CVE-Eintraege (TW-504): blockierende mit Task, MEDIUM/LOW ohne Task,
    per Ausnahme unterdrueckte als DISMISSED mit Begruendung. Dedupliziert wie der Ingest."""

    def _payload(f: AuditFinding, *, auto_task: bool, status: str = "OPEN", reason: str = "") -> dict:
        return {
            "project_id": PROJECT_ID,
            "cve_id": f.primary_id,
            "package_name": f.package,
            "severity": f.severity,
            "vulnerable_version": f.vulnerable_version,
            "patched_version": f.patched_version,
            "summary": f.summary or f"{f.ecosystem} audit ({f.severity}): {f.package}",
            "auto_create_task": auto_task,
            "status": status,
            "dismiss_reason": reason,
            "source": "CI_AUDIT",
        }

    candidates = [_payload(f, auto_task=True) for f in evaluation.blocking]
    candidates += [_payload(f, auto_task=False) for f in evaluation.non_blocking]
    for f, exc in evaluation.suppressed:
        reason = exc.reason + (f" (Ticket: {exc.ticket})" if exc.ticket else "")
        if exc.expires:
            reason += f", gueltig bis {exc.expires.isoformat()}"
        candidates.append(_payload(f, auto_task=False, status="DISMISSED", reason=reason))

    alerts: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for alert in candidates:
        key = _alert_key(alert["cve_id"], alert["package_name"], alert["vulnerable_version"])
        if key in seen:
            continue
        seen.add(key)
        alerts.append(alert)
    return alerts


def _post_json(url: str, payload: dict, headers: dict[str, str]) -> object:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    body = urllib.request.urlopen(req, timeout=5).read()
    try:
        return json.loads(body) if isinstance(body, (bytes, str)) and body else None
    except ValueError:
        return None


def _warn(message: str) -> None:
    # ::warning:: wird von Forgejo/GitHub Actions als Annotation angezeigt.
    print(f"::warning::{message}")


def report_to_kikokon(
    evaluation: AuditEvaluation,
    *,
    sbom_summary: SbomSummary,
    webhook_secret: str,
    commit_sha: str,
    resolve_missing: bool = False,
) -> int:
    """Meldet CVE-Eintraege und SBOM-Kennzahlen best-effort; liefert die Zahl fehlgeschlagener Meldungen.

    Der Audit-Ausgang (Exit-Code) haengt davon nicht ab.
    """
    headers = {"Content-Type": "application/json"}
    if webhook_secret:
        headers["X-Webhook-Secret"] = webhook_secret

    failures = 0
    alerts = build_alert_payloads(evaluation)
    open_counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
    open_alerts: list[dict] = []
    for alert in alerts:
        status = alert["status"]
        try:
            response = _post_json(ALERT_INGEST_API, alert, headers)
            if isinstance(response, dict) and isinstance(response.get("status"), str):
                # Manuell ignorierte Eintraege bleiben ignoriert und zaehlen nicht als offen.
                status = response["status"]
        except Exception as exc:
            failures += 1
            _warn(f"CVE-Meldung an KIKokon fehlgeschlagen ({alert['package_name']} {alert['cve_id'] or '-'}): {exc}")
        if status not in ("DISMISSED", "RESOLVED") and alert["severity"] in open_counts:
            open_counts[alert["severity"]] += 1
            open_alerts.append(alert)
    print(f"Reported {len(alerts) - failures}/{len(alerts)} CVE alert(s)")

    if resolve_missing:
        active = [
            {"cve_id": a["cve_id"], "package_name": a["package_name"], "vulnerable_version": a["vulnerable_version"]}
            for a in alerts
        ]
        try:
            result = _post_json(
                f"{ALERTS_API}/resolve-missing",
                {"project_id": PROJECT_ID, "source": "CI_AUDIT", "active": active},
                headers,
            )
            resolved = result.get("resolved") if isinstance(result, dict) else "?"
            print(f"Nicht mehr auftretende CVE-Eintraege als behoben markiert: {resolved}")
        except Exception as exc:
            failures += 1
            _warn(f"Aufloesen nicht mehr auftretender CVE-Eintraege fehlgeschlagen: {exc}")

    try:
        # Kennzahlen = offene Eintraege der CVE-Ansicht (ohne Ausnahmen/ignorierte), TW-504.
        sbom_payload = {
            "project_id": PROJECT_ID,
            "scanner": "cyclonedx+audit",
            "sbom_format": "CycloneDX 1.5",
            "components_total": sbom_summary.components_total,
            "vuln_critical": open_counts["CRITICAL"],
            "vuln_high": open_counts["HIGH"],
            "vuln_medium": open_counts["MEDIUM"],
            "vuln_low": open_counts["LOW"],
            "license_issues": sbom_summary.license_issues,
            "commit_sha": commit_sha,
        }
        if sbom_summary.components_total is not None:
            # TW-470: Liste mitsenden; KIKokon berechnet die Kennzahlen daraus.
            sbom_payload["components"] = attach_open_vulnerabilities(sbom_summary.components, open_alerts)
        _post_json(SBOM_API, sbom_payload, headers)
        printable = {k: v for k, v in sbom_payload.items() if k != "components"}
        print("Reported SBOM metrics:", printable, f"(+{len(sbom_payload.get('components', []))} Komponenten)")
    except Exception as exc:
        failures += 1
        _warn(f"SBOM-Kennzahlen an KIKokon fehlgeschlagen: {exc}")

    if failures:
        _warn(f"{failures} Meldung(en) an KIKokon fehlgeschlagen; der Audit-Ausgang ist davon unberuehrt.")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Wertet npm audit und pip-audit aus und bricht bei nicht ausgenommenen HIGH/CRITICAL-Funden ab."
    )
    parser.add_argument("--npm-audit", type=Path, help="Pfad zur JSON-Ausgabe von npm audit --json")
    parser.add_argument("--pip-audit", type=Path, help="Pfad zur JSON-Ausgabe von pip-audit -f json")
    parser.add_argument("--exceptions", type=Path, required=True, help="Pfad zur Ausnahmedatei (.forgejo/audit-exceptions.json)")
    parser.add_argument("--no-osv", action="store_true", help="Kein OSV-API-Lookup fuer pip-audit-Severity (unbewertete gelten als HIGH)")
    parser.add_argument("--today", type=str, default=None, help="Referenzdatum (YYYY-MM-DD) fuer Ablaufpruefung (Tests)")
    parser.add_argument("--report", action="store_true", help="Alarme und SBOM-Metriken an KIKokon melden")
    parser.add_argument(
        "--resolve-missing",
        action="store_true",
        help="Mit --report: nicht mehr auftretende CI-Audit-Eintraege als behoben markieren (nur Laeufe auf main)",
    )
    parser.add_argument("--sbom-frontend", type=Path, default=None)
    parser.add_argument("--sbom-backend", type=Path, default=None)
    parser.add_argument("--license-allowlist", type=Path, default=DEFAULT_LICENSE_ALLOWLIST)
    parser.add_argument("--reviewed-backend-sbom", type=Path, default=DEFAULT_REVIEWED_BACKEND_SBOM)
    args = parser.parse_args(argv)

    if not args.npm_audit and not args.pip_audit:
        print("FEHLER: Mindestens --npm-audit oder --pip-audit muss angegeben werden.", file=sys.stderr)
        return 2

    try:
        ref_date = date.fromisoformat(args.today) if args.today else date.today()
    except ValueError as exc:
        print(f"FEHLER: Ungueltiges --today Datum: {exc}", file=sys.stderr)
        return 2

    try:
        active_exceptions, expired_exceptions = load_exceptions(args.exceptions, today=ref_date)
    except AuditConfigError as exc:
        print(f"FEHLER in Ausnahmedatei: {exc}", file=sys.stderr)
        return 2

    findings: list[AuditFinding] = []

    try:
        if args.npm_audit:
            npm_data = _load_json_file(args.npm_audit, "npm-audit")
            findings.extend(parse_npm_audit(npm_data))
        if args.pip_audit:
            pip_data = _load_json_file(args.pip_audit, "pip-audit")
            osv_cache: dict[str, str] = {}
            resolver = None if args.no_osv else (lambda v: resolve_osv_severity(v, osv_cache))
            findings.extend(parse_pip_audit(pip_data, resolve_severity=resolver))
    except AuditInputError as exc:
        print(f"FEHLER beim Lesen der Audit-Berichte: {exc}", file=sys.stderr)
        return 2

    evaluation = evaluate_findings(findings, active_exceptions)

    for exp in expired_exceptions:
        print(
            f"WARNUNG: Ausnahme abgelaufen und nicht mehr wirksam: "
            f"[{exp.ecosystem}] {exp.id} (abgelaufen am {exp.expires.isoformat() if exp.expires else '-'})"
        )

    for finding, exc in evaluation.suppressed:
        exp_info = f", gueltig bis {exc.expires.isoformat()}" if exc.expires else ""
        print(
            f"[AUSNAHME] [{finding.ecosystem}] {finding.package} ({finding.severity}, "
            f"{', '.join(finding.ids) or 'ohne ID'}) – {exc.reason}{exp_info}"
        )

    for finding in evaluation.non_blocking:
        print(
            f"[HINWEIS]  [{finding.ecosystem}] {finding.package} ({finding.severity}, "
            f"{', '.join(finding.ids) or 'ohne ID'}) – unterhalb der Abbruch-Schwelle (HIGH/CRITICAL)"
        )

    sbom_failed = False
    if args.report:
        try:
            allowed_licenses = load_license_allowlist(args.license_allowlist)
            reviewed = args.reviewed_backend_sbom
            sbom_summary = summarize_sboms(
                [p for p in (args.sbom_frontend, args.sbom_backend) if p is not None],
                allowed_licenses=allowed_licenses,
                reviewed_sbom=reviewed if reviewed is not None and reviewed.exists() else None,
                reviewed_licenses=load_reviewed_licenses(args.license_allowlist),
            )
        except (AuditConfigError, OSError, ValueError) as exc:
            sbom_summary = SbomSummary(None, None, [], [str(exc)])
        for name, license_text in sbom_summary.license_findings:
            print(f"[LIZENZ]   {name}: {license_text} – nicht in der Positivliste")
        for error in sbom_summary.errors:
            print(f"FEHLER: SBOM unbrauchbar, Kennzahlen werden als unbekannt gemeldet: {error}", file=sys.stderr)
        sbom_failed = bool(sbom_summary.errors)
        report_to_kikokon(
            evaluation,
            sbom_summary=sbom_summary,
            webhook_secret=os.environ.get("WEBHOOK_SECRET", ""),
            commit_sha=os.environ.get("COMMIT_SHA") or os.environ.get("GITHUB_SHA", ""),
            resolve_missing=args.resolve_missing,
        )

    if evaluation.blocking:
        print(
            f"\nFEHLER: {len(evaluation.blocking)} Sicherheitsluecke(n) der Stufe HIGH/CRITICAL ohne gueltige Ausnahme gefunden:",
            file=sys.stderr,
        )
        for finding in evaluation.blocking:
            fix = f" | Fix: {finding.patched_version}" if finding.patched_version else ""
            ids_str = ", ".join(finding.ids) if finding.ids else "ohne ID"
            print(
                f"  - [{finding.ecosystem}] {finding.package} ({finding.vulnerable_version or '?'}) "
                f"[{finding.severity}] {ids_str}{fix}",
                file=sys.stderr,
            )
        print(
            f"\nAbhilfe: Paket aktualisieren oder eine bewertete Ausnahme in {args.exceptions} hinterlegen.",
            file=sys.stderr,
        )
        return 1

    if sbom_failed:
        return 2

    counts = evaluation.severity_counts
    print(
        f"Security-Audit bestanden: CRITICAL={counts['CRITICAL']}, HIGH={counts['HIGH']}, "
        f"MEDIUM={counts['MEDIUM']}, LOW={counts['LOW']} "
        f"(davon ausgenommen: {len(evaluation.suppressed)})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
