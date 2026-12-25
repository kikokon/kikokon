"""Auszug aus dem Log eines fehlgeschlagenen CI-Jobs (TW-514).

Liest die relevanten Zeilen aus dem Forgejo-Job-Log: Funde des Secret-Scans (gitleaks) strukturiert mit
Datei, Zeile, Regel und Commit, Funde von pip-audit/npm audit mit Paket, Version und CVE, sonst die
Fehlerzeilen. Werte möglicher Zugangsdaten erscheinen nie: Der Wert ist immer „***“, jede übernommene
Zeile wird zusätzlich maskiert.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

MASK = "***"
MAX_LINES = 30
MAX_LINE_CHARS = 300
MAX_FINDINGS = 50

# Forgejo stellt jeder Log-Zeile einen Zeitstempel voran („2026-12-24T10:00:00.1234567Z …“).
_TS_PREFIX_RE = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z?\s?")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")

# Ausgabe von scripts/ci_secret_report.py: COMMIT "DATEI":ZEILE ["REGEL"]
_REPORT_LINE_RE = re.compile(
    r'^(?P<commit>[0-9a-f]{40}|[0-9a-f]{64}) (?P<file>"(?:[^"\\]|\\.)*"):(?P<line>\d+)(?: (?P<rule>"(?:[^"\\]|\\.)*"|\S+))?\s*$'
)
# Ausgabe von scripts/ci_security_audit.py: - [pip] paket (1.2.3) [HIGH] CVE-…, GHSA-… | Fix: 1.2.4
_AUDIT_LINE_RE = re.compile(
    r"^-\s+\[(?P<eco>[^\]]+)\]\s+(?P<package>\S+)\s+\((?P<version>[^)]*)\)\s+\[(?P<severity>[A-Z]+)\]\s+"
    r"(?P<ids>.*?)(?:\s+\|\s+Fix:\s+(?P<fix>\S+))?\s*$"
)
_ID_RE = re.compile(r"(?:CVE-\d{4}-\d+|GHSA(?:-[0-9a-z]{4}){3}|PYSEC-\d{4}-\d+)", re.IGNORECASE)
_ERROR_RE = re.compile(
    r"(?i)(\berror\b|\bfehler\b|failed|fehlgeschlagen|traceback|assertionerror|exception\b|^FAIL:|"
    r"\bfailures?=|✗|×|exit code [1-9]|Process completed with exit code|zugangsdaten gefunden|sicherheitsluecke)"
)
_NOISE_RE = re.compile(r"(?i)(::group::|::endgroup::|^\s*$|--no-audit|errors=replace)")

# Zusätzliche Muster gegenüber apps.notifications.service.redact
_EXTRA_SECRET_PATTERNS = (
    # gitleaks-JSON: "Secret"/"Match" tragen den gefundenen Wert
    (re.compile(r'(?i)("(?:Secret|Match)"\s*:\s*)"(?:[^"\\]|\\.)*"'), r'\1"' + MASK + '"'),
    (re.compile(r"(?i)\b(authorization\s*[=:]\s*)(?:(bearer|basic|token)\s+)?\S+"), r"\1\2 " + MASK),
    (re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{6,}"), r"\1 " + MASK),
    (re.compile(r"(?i)([?&](?:token|key|secret|password|access_token)=)[^&\s'\"`]+"), r"\1" + MASK),
    (re.compile(r"(?i)\b(\w*(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSWORT|API_KEY)\w*\s*[=:]\s*)\S+"), r"\1" + MASK),
    (re.compile(r"(?i)\b(ghp|gho|github_pat|glpat|xox[abp]|sk|pk)_[A-Za-z0-9_]{10,}"), MASK),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*"), MASK),
)


def redact(text: str) -> str:
    """Maskiert typische Zugangsdaten (Header, URL-Benutzer:Passwort, Zuweisungen, Schlüssel)."""
    from apps.notifications.service import redact as base_redact

    out = str(text or "")
    for pattern, repl in _EXTRA_SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return base_redact(out)


_GITLEAKS_VALUE_LINE_RE = re.compile(r"^\s*(Finding|Secret|Match):")


def _clean_line(raw: str) -> str:
    line = _ANSI_RE.sub("", _TS_PREFIX_RE.sub("", raw.rstrip("\r\n"))).rstrip()
    if _GITLEAKS_VALUE_LINE_RE.match(line):
        return f"{line.split(':', 1)[0].strip()}: {MASK}"
    line = redact(line)
    return line if len(line) <= MAX_LINE_CHARS else line[: MAX_LINE_CHARS - 1] + "…"


def _unquote(value: Optional[str]) -> str:
    if not value:
        return ""
    if value.startswith('"'):
        try:
            return str(json.loads(value))
        except ValueError:
            return value.strip('"')
    return value


def _secret_finding(commit: str, file: str, line: Any, rule: str) -> Optional[Dict[str, Any]]:
    commit = str(commit or "").strip().lower()
    file = redact(str(file or "").strip())[:300]
    try:
        line_no = int(line)
    except (TypeError, ValueError):
        line_no = 0
    if not _SHA_RE.match(commit) or not file:
        return None
    return {
        "commit": commit,
        "commit7": commit[:7],
        "file": file,
        "line": line_no if line_no > 0 else None,
        "rule": redact(str(rule or "").strip())[:120],
        "value": MASK,  # nie den gefundenen Wert übernehmen
    }


def _parse_gitleaks_blocks(lines: List[str]) -> List[Dict[str, Any]]:
    """Native gitleaks-Ausgabe (--verbose): Blöcke aus „Feld: Wert“-Zeilen. Finding/Secret werden verworfen."""
    found: List[Dict[str, Any]] = []
    block: Dict[str, str] = {}

    def flush():
        if block.get("commit") and block.get("file"):
            entry = _secret_finding(block["commit"], block["file"], block.get("line"), block.get("ruleid", ""))
            if entry:
                found.append(entry)
        block.clear()

    for line in lines:
        match = re.match(r"^\s*(Finding|Secret|RuleID|Entropy|File|Line|Commit|Author|Email|Date|Fingerprint|Tags|Match):\s*(.*)$", line)
        if not match:
            if not line.strip():
                flush()
            continue
        key, value = match.group(1).lower(), match.group(2).strip()
        if key == "finding" and block:
            flush()
        if key in ("ruleid", "file", "line", "commit"):
            block[key] = value
        elif key == "fingerprint" and not block.get("commit"):
            parts = value.split(":")
            if len(parts) >= 4:
                block.setdefault("commit", parts[0])
                block.setdefault("line", parts[-1])
                block.setdefault("ruleid", parts[-2])
                block.setdefault("file", ":".join(parts[1:-2]))
    flush()
    return found


def _parse_gitleaks_json(text: str) -> List[Dict[str, Any]]:
    """gitleaks-JSON-Bericht (Liste von Funden), falls er im Log steht."""
    found: List[Dict[str, Any]] = []
    start = text.find("[")
    while start != -1:
        try:
            data, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            start = text.find("[", start + 1)
            continue
        if isinstance(data, list) and data and all(isinstance(d, dict) and "RuleID" in d for d in data):
            for item in data:
                entry = _secret_finding(item.get("Commit"), item.get("File"), item.get("StartLine"), item.get("RuleID"))
                if entry:
                    found.append(entry)
            return found
        start = text.find("[", start + 1)
    return found


def parse_secret_findings(text: str) -> List[Dict[str, Any]]:
    lines = [_ANSI_RE.sub("", _TS_PREFIX_RE.sub("", raw)).strip() for raw in str(text or "").splitlines()]
    found: List[Dict[str, Any]] = []
    for line in lines:
        match = _REPORT_LINE_RE.match(line)
        if match:
            entry = _secret_finding(
                match.group("commit"), _unquote(match.group("file")), match.group("line"), _unquote(match.group("rule")),
            )
            if entry:
                found.append(entry)
    if not found:
        found = _parse_gitleaks_blocks(lines)
    if not found and '"RuleID"' in str(text or ""):
        found = _parse_gitleaks_json(str(text))
    unique: List[Dict[str, Any]] = []
    seen = set()
    for entry in found:
        key = (entry["commit"], entry["file"], entry["line"], entry["rule"])
        if key not in seen:
            seen.add(key)
            unique.append(entry)
    return unique[:MAX_FINDINGS]


def parse_audit_findings(text: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    for raw in str(text or "").splitlines():
        line = _ANSI_RE.sub("", _TS_PREFIX_RE.sub("", raw)).strip()
        match = _AUDIT_LINE_RE.match(line)
        if not match:
            continue
        ids = [i.upper() for i in _ID_RE.findall(match.group("ids") or "")]
        found.append({
            "ecosystem": match.group("eco")[:20],
            "package": redact(match.group("package"))[:120],
            "version": redact(match.group("version"))[:60],
            "severity": match.group("severity")[:12],
            "ids": ids[:10],
            "fix": redact(match.group("fix") or "")[:60],
        })
    return found[:MAX_FINDINGS]


def relevant_lines(text: str) -> List[str]:
    """Fehlerzeilen des Logs (maskiert, gekürzt); ohne Treffer die letzten Zeilen."""
    cleaned = [_clean_line(raw) for raw in str(text or "").splitlines()]
    cleaned = [line for line in cleaned if line and not _NOISE_RE.search(line)]
    hits = [line for line in cleaned if _ERROR_RE.search(line)]
    picked = hits or cleaned
    return picked[-MAX_LINES:]


def extract_ci_log_excerpt(text: str, *, job: str = "") -> Dict[str, Any]:
    """Strukturierter Auszug: kind = secret_scan | audit | generic."""
    secrets = parse_secret_findings(text)
    audit = parse_audit_findings(text)
    kind = "secret_scan" if secrets else "audit" if audit else "generic"
    lines = relevant_lines(text)
    if secrets:
        # Die Fundzeilen stehen strukturiert bereit; aus dem Rohlog nur die Meldungen ohne Fundstellen
        lines = [line for line in lines if not _REPORT_LINE_RE.match(line)]
    return {
        "kind": kind,
        "job": redact(job)[:200],
        "secret_findings": secrets,
        "audit_findings": audit,
        "lines": lines,
        "history_only": None,
        "error": "",
    }


def unavailable_excerpt(reason: str, *, job: str = "") -> Dict[str, Any]:
    return {
        "kind": "unavailable",
        "job": redact(job)[:200],
        "secret_findings": [],
        "audit_findings": [],
        "lines": [],
        "history_only": None,
        "error": redact(reason)[:300],
    }


def _finding_label(entry: Dict[str, Any]) -> str:
    where = f"{entry.get('file')}:{entry.get('line')}" if entry.get("line") else str(entry.get("file") or "")
    rule = f", Regel {entry['rule']}" if entry.get("rule") else ""
    return f"{where} (Commit {entry.get('commit7') or str(entry.get('commit') or '')[:7]}{rule}, Wert {MASK})"


def format_excerpt(excerpt: Optional[Dict[str, Any]], *, limit: int = 3000) -> str:
    """Text für Haltmeldung und Nachbesserungs-Prompt – ohne Zugangsdaten."""
    if not isinstance(excerpt, dict):
        return ""
    parts: List[str] = []
    job = str(excerpt.get("job") or "").strip()
    secrets = excerpt.get("secret_findings") or []
    audit = excerpt.get("audit_findings") or []
    if secrets:
        parts.append(f"Secret-Scan (gitleaks){f' im Job {job}' if job else ''}: mögliche Zugangsdaten gefunden:")
        parts.extend(f"- {_finding_label(entry)}" for entry in secrets)
        if excerpt.get("history_only") is True:
            parts.append(
                "Im aktuellen Stand ist der Fund behoben, er steckt aber noch in einem früheren Commit des PRs. "
                "Ein weiterer Fix-Commit hilft nicht: Die Commits des Tasks müssen zusammengefasst werden."
            )
        else:
            parts.append(
                "Abhilfe: Keine Zugangsdaten im Klartext, auch nicht in Tests; Testwerte zur Laufzeit zusammensetzen."
            )
    if audit:
        parts.append(f"Sicherheitsaudit{f' im Job {job}' if job else ''}: Schwachstellen HIGH/CRITICAL:")
        for entry in audit:
            ids = ", ".join(entry.get("ids") or []) or "ohne ID"
            fix = f", Fix: {entry['fix']}" if entry.get("fix") else ""
            parts.append(f"- [{entry.get('ecosystem')}] {entry.get('package')} {entry.get('version')} ({ids}{fix})")
    lines = [str(line) for line in (excerpt.get("lines") or [])]
    if lines and not secrets and not audit:
        parts.append(f"Log-Auszug{f' ({job})' if job else ''}:")
        parts.extend(lines)
    if excerpt.get("error"):
        parts.append(f"Job-Log nicht abrufbar: {excerpt['error']}")
    text = redact("\n".join(parts))
    return text if len(text) <= limit else text[: limit - 1] + "…"
