"""Konfigurierbare Prüfbereiche nach geänderten Pfaden je Projekt (TW-711).

Ohne Konfiguration bleibt das bisherige Verhalten unverändert: Im KI-Lauf gelten immer alle Prüfbefehle.
Ist eine Zuordnung hinterlegt, laufen im KI-Lauf nur die Prüfbefehle der laut Worktree-Diff betroffenen
Teile, dort aber vollständig. Die CI und Prüfläufe für Repos ohne CI prüfen weiterhin immer alles.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

MAX_SCOPES = 20
MAX_PATTERNS = 100
MAX_COMMANDS_PER_SCOPE = 20
MAX_COMMAND_CHARS = 500
MAX_NOTES_CHARS = 2000

_SCOPE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_NOT_AFFECTED_RE = re.compile(
    r"^(?:nicht[ \t]+betroffen|not[ \t]+affected|unbetroffen|nicht[ \t]+n[öo]tig[ \t]*\(?nicht[ \t]+betroffen\)?)[ \t.,!]*$",
    re.I,
)
_TW_SCOPE_LINE_RE = re.compile(
    r"^TW_SCOPE\[(?P<key>[^\]\r\n]+)\][ \t]*:[ \t]*(?P<value>[^\r\n]+)$",
    re.I | re.M,
)

# Startwert für KIKokon selbst (additive Migration 0073_project_test_scopes).
DEFAULT_KIKOKON_TEST_SCOPES: Dict[str, Any] = {
    "scopes": [
        {
            "id": "backend",
            "label": "Backend",
            "paths": ["backend/**"],
            "commands": [
                "cd backend && python manage.py check && python manage.py test --parallel auto",
            ],
            "notes": (
                "Verhindert die Sandbox den Start paralleler Prozesse, führe die ganze Suite nacheinander mit "
                "`python manage.py test` aus und melde den Grund. Bricht der parallele Lauf mit MaybeEncodingError "
                "oder einem anderen Fehler ohne Testnamen ab, wiederhole die betroffenen Apps einmal ohne --parallel "
                "und werte den tatsächlichen Fehler aus. Ist die Zuordnung unklar, wiederhole die ganze Suite. "
                "Ein solcher Abbruch gilt nie als bestanden; melde ihn auch bei grüner Diagnose in TW_TESTS als Fehler."
            ),
        },
        {
            "id": "frontend",
            "label": "Frontend",
            "paths": ["frontend/**"],
            "commands": [
                "cd frontend && npm run verify",
            ],
            "notes": "",
        },
    ],
    "neutral_paths": [
        "CHANGELOG.md",
    ],
    "cross_reference_paths": [
        # Frontend liest beim Build oder in Tests Dateien aus backend/
        "backend/VERSION",
        "backend/apps/projects/short_links.py",
        # Backend-Tests lesen gezielt Dateien aus frontend/
        "frontend/package.json",
        "frontend/package-lock.json",
        "frontend/vite.config.ts",
        "frontend/public/third-party-font-licenses.md",
        "frontend/scripts/ci-test-metrics.mjs",
        "frontend/src/utils/kikokonFlow.ts",
        "frontend/src/pages/SettingsPage.tsx",
        "frontend/src/components/settings/**",
    ],
}


def normalize_repo_path(raw: str) -> str:
    """Normalisiert einen Repo-relativen Pfad auf POSIX-Trenner ohne führendes ./ oder /."""
    text = str(raw or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/")
    return text


def _clean_path_list(raw: Any, *, field_name: str, required: bool = False) -> List[str]:
    if raw is None:
        items: List[str] = []
    elif isinstance(raw, list):
        items = [normalize_repo_path(v) for v in raw if isinstance(v, str) and normalize_repo_path(v)]
    else:
        raise ValueError(f"{field_name} muss eine Liste von Pfadmustern sein.")
    deduped = list(dict.fromkeys(items))
    if len(deduped) > MAX_PATTERNS:
        raise ValueError(f"{field_name} darf höchstens {MAX_PATTERNS} Einträge enthalten.")
    if required and not deduped:
        raise ValueError(f"{field_name} darf nicht leer sein.")
    return deduped


def validate_test_scopes(raw: Any) -> Dict[str, Any]:
    """Prüft und normalisiert eine Projekt-Konfiguration für Prüfbereiche; {} = deaktiviert."""
    if raw is None or raw == {}:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("test_scopes muss ein JSON-Objekt sein.")

    raw_scopes = raw.get("scopes")
    neutral_paths = _clean_path_list(raw.get("neutral_paths"), field_name="neutral_paths")
    cross_reference_paths = _clean_path_list(raw.get("cross_reference_paths"), field_name="cross_reference_paths")

    if not raw_scopes:
        if neutral_paths or cross_reference_paths:
            raise ValueError("Ohne mindestens einen Prüfbereich dürfen neutral_paths/cross_reference_paths nicht allein gesetzt werden.")
        return {}
    if not isinstance(raw_scopes, list):
        raise ValueError("scopes muss eine Liste sein.")
    if len(raw_scopes) > MAX_SCOPES:
        raise ValueError(f"Höchstens {MAX_SCOPES} Prüfbereiche zulässig.")

    seen_ids = set()
    scopes: List[Dict[str, Any]] = []
    for index, item in enumerate(raw_scopes):
        if not isinstance(item, dict):
            raise ValueError(f"Prüfbereich #{index + 1} muss ein Objekt sein.")
        scope_id = str(item.get("id") or "").strip().lower()
        if not _SCOPE_ID_RE.fullmatch(scope_id):
            raise ValueError(
                f"Prüfbereich #{index + 1}: id muss aus Kleinbuchstaben, Ziffern, - oder _ bestehen (1–40 Zeichen)."
            )
        if scope_id in seen_ids:
            raise ValueError(f"Prüfbereich-Kennung „{scope_id}“ ist doppelt.")
        seen_ids.add(scope_id)

        label = str(item.get("label") or "").strip()[:80]
        if not label:
            raise ValueError(f"Prüfbereich „{scope_id}“ braucht einen Namen (label).")

        paths = _clean_path_list(item.get("paths"), field_name=f"scopes[{scope_id}].paths", required=True)

        raw_cmds = item.get("commands")
        if not isinstance(raw_cmds, list):
            raise ValueError(f"Prüfbereich „{scope_id}“: commands muss eine Liste sein.")
        commands = [str(c).strip() for c in raw_cmds if isinstance(c, str) and str(c).strip()]
        if not commands:
            raise ValueError(f"Prüfbereich „{scope_id}“ braucht mindestens einen Prüfbefehl.")
        if len(commands) > MAX_COMMANDS_PER_SCOPE or any(len(c) > MAX_COMMAND_CHARS for c in commands):
            raise ValueError(
                f"Prüfbereich „{scope_id}“: höchstens {MAX_COMMANDS_PER_SCOPE} Befehle mit je {MAX_COMMAND_CHARS} Zeichen."
            )

        notes = str(item.get("notes") or "").strip()[:MAX_NOTES_CHARS]
        scopes.append({
            "id": scope_id,
            "label": label,
            "paths": paths,
            "commands": commands,
            "notes": notes,
        })

    return {
        "scopes": scopes,
        "neutral_paths": neutral_paths,
        "cross_reference_paths": cross_reference_paths,
    }


def normalize_test_scopes(raw: Any) -> Dict[str, Any]:
    """Fehlertolerante Normalisierung gespeicherter Konfigurationen (ungültig -> {})."""
    try:
        return validate_test_scopes(raw)
    except ValueError:
        return {}


def has_test_scopes(config: Any) -> bool:
    return bool(normalize_test_scopes(config).get("scopes"))


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Segmentbewusster Glob: * bleibt innerhalb eines Ordners, ** überquert Ordner, dir/ passt alles darunter."""
    pat = normalize_repo_path(pattern)
    if pat.endswith("/"):
        return re.compile(rf"^{re.escape(pat)}.+$")
    out: List[str] = ["^"]
    i = 0
    n = len(pat)
    while i < n:
        if pat[i : i + 3] == "**/":
            out.append("(?:.*/)?")
            i += 3
        elif pat[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def match_path_pattern(path: str, pattern: str) -> bool:
    norm_path = normalize_repo_path(path)
    norm_pat = normalize_repo_path(pattern)
    if not norm_path or not norm_pat:
        return False
    return bool(_glob_to_regex(norm_pat).match(norm_path))


def _matches_any(path: str, patterns: Iterable[str]) -> bool:
    return any(match_path_pattern(path, pat) for pat in patterns)


def resolve_affected_scopes(config: Any, changed_files: Optional[Iterable[str]]) -> Dict[str, Any]:
    """Ermittelt aus tatsächlichen Diff-Pfaden die betroffenen Prüfbereiche samt auslösenden Dateien."""
    cfg = normalize_test_scopes(config)
    scopes = cfg.get("scopes") or []
    if not scopes:
        return {
            "configured": False,
            "paths_available": changed_files is not None,
            "all_affected": False,
            "all_reason": "",
            "affected_ids": [],
            "unaffected_ids": [],
            "scopes": [],
        }

    scope_ids = [s["id"] for s in scopes]
    triggers: Dict[str, List[str]] = {sid: [] for sid in scope_ids}

    def _add_trigger(sid: str, path: str) -> None:
        if path and path not in triggers[sid]:
            triggers[sid].append(path)

    if changed_files is None:
        return {
            "configured": True,
            "paths_available": False,
            "all_affected": True,
            "all_reason": "Geänderte Pfade vom Worker nicht verfügbar – alle Prüfbereiche sind erforderlich.",
            "affected_ids": list(scope_ids),
            "unaffected_ids": [],
            "scopes": [
                {
                    "id": s["id"],
                    "label": s["label"],
                    "affected": True,
                    "triggering_files": [],
                    "commands": list(s["commands"]),
                }
                for s in scopes
            ],
        }

    normalized_files = list(dict.fromkeys(
        normalize_repo_path(p) for p in changed_files if isinstance(p, str) and normalize_repo_path(p)
    ))
    if not normalized_files:
        return {
            "configured": True,
            "paths_available": True,
            "all_affected": True,
            "all_reason": "Leerer Diff – alle Prüfbereiche gelten als betroffen.",
            "affected_ids": list(scope_ids),
            "unaffected_ids": [],
            "scopes": [
                {
                    "id": s["id"],
                    "label": s["label"],
                    "affected": True,
                    "triggering_files": [],
                    "commands": list(s["commands"]),
                }
                for s in scopes
            ],
        }

    neutral_patterns = cfg.get("neutral_paths") or []
    cross_ref_patterns = cfg.get("cross_reference_paths") or []

    all_affected = False
    all_reasons: List[str] = []
    affected_set = set()
    non_neutral_seen = False

    for path in normalized_files:
        if _matches_any(path, cross_ref_patterns):
            non_neutral_seen = True
            all_affected = True
            all_reasons.append(f"Querbezug: {path}")
            for sid in scope_ids:
                affected_set.add(sid)
                _add_trigger(sid, path)
            continue

        if _matches_any(path, neutral_patterns):
            continue

        non_neutral_seen = True
        matched_ids = [s["id"] for s in scopes if _matches_any(path, s["paths"])]
        if not matched_ids:
            all_affected = True
            all_reasons.append(f"Außerhalb der Prüfbereiche: {path}")
            for sid in scope_ids:
                affected_set.add(sid)
                _add_trigger(sid, path)
        else:
            for sid in matched_ids:
                affected_set.add(sid)
                _add_trigger(sid, path)

    if not non_neutral_seen:
        # Ausschließlich neutrale Dateien geändert -> alle Prüfbereiche laufen
        all_affected = True
        all_reasons.append("Nur neutrale Dateien geändert")
        for sid in scope_ids:
            affected_set.add(sid)
            for path in normalized_files:
                _add_trigger(sid, path)

    affected_ids = [sid for sid in scope_ids if sid in affected_set]
    unaffected_ids = [sid for sid in scope_ids if sid not in affected_set]
    return {
        "configured": True,
        "paths_available": True,
        "all_affected": all_affected or len(affected_ids) == len(scope_ids),
        "all_reason": "; ".join(all_reasons[:3]),
        "affected_ids": affected_ids,
        "unaffected_ids": unaffected_ids,
        "scopes": [
            {
                "id": s["id"],
                "label": s["label"],
                "affected": s["id"] in affected_set,
                "triggering_files": triggers[s["id"]],
                "commands": list(s["commands"]),
            }
            for s in scopes
        ],
    }


def build_test_scopes_prompt(config: Any) -> str:
    """Formuliert die projektspezifische Prüfbereichs-Regel für den KI-Auftrag."""
    cfg = normalize_test_scopes(config)
    scopes = cfg.get("scopes") or []
    if not scopes:
        return ""

    lines = [
        "Prüfbereiche nach geänderten Pfaden:",
        "Führe am Ende des Laufs nur die Prüfbefehle der Teile aus, die vom tatsächlichen Diff des Worktrees "
        "gegen die Task-Basis betroffen sind (einschließlich neuer, gelöschter, umbenannter mit altem und neuem Pfad "
        "sowie nicht eingecheckter Dateien) – dort aber vollständig. Eigene Tests für die Änderung bleiben Pflicht (Test zuerst).",
    ]
    for scope in scopes:
        pats = ", ".join(f"`{p}`" for p in scope["paths"])
        cmds = " ; ".join(f"`{c}`" for c in scope["commands"])
        entry = f"- **{scope['label']}** (`{scope['id']}`): Pfade {pats} → Prüfbefehle: {cmds}"
        if scope.get("notes"):
            entry += f"\n  Hinweis: {scope['notes']}"
        lines.append(entry)

    neutral = cfg.get("neutral_paths") or []
    if neutral:
        lines.append(
            "- Neutrale Dateien (ändern neben Dateien eines Teils die Zuordnung nicht; sind ausschließlich diese geändert, "
            "laufen alle Teile): " + ", ".join(f"`{p}`" for p in neutral)
        )
    cross = cfg.get("cross_reference_paths") or []
    if cross:
        lines.append(
            "- Querbezüge (lösen immer alle Teile aus): " + ", ".join(f"`{p}`" for p in cross)
        )
    lines.append(
        "- Alle anderen Pfade, gemischte Änderungen, unklare Zuordnung oder ein leerer Diff lösen immer alle Teile aus."
    )
    example = " und ".join(
        f"`TW_SCOPE[{s['id']}]: <Ergebnis oder nicht betroffen>`" for s in scopes[:2]
    )
    lines.append(
        f"Setze die `TW_SCOPE`-Zeilen ganz am Ende direkt vor die Zeile `TW_TESTS: <Ergebnis>` "
        f"(für jeden Teil eine eigene Zeile im Format {example}). "
        f"KIKokon prüft die Zuordnung anhand des tatsächlichen Worktree-Diffs nach."
    )
    return "\n".join(lines)


def _is_not_affected_text(value: str) -> bool:
    return bool(_NOT_AFFECTED_RE.match((value or "").strip()))


def extract_scope_results(output: str, config: Any) -> Dict[str, Dict[str, str]]:
    """Liest je konfiguriertem Prüfbereich das gemeldete Ergebnis aus der KI-Ausgabe."""
    from apps.ai_assistant.run_outcome import (
        _normalize_for_test_evidence,
        _valid_tw_tests_line,
        extract_test_evidence,
        is_failed_test_evidence,
    )

    cfg = normalize_test_scopes(config)
    scopes = cfg.get("scopes") or []
    if not scopes:
        return {}

    plain = _normalize_for_test_evidence(output or "")
    by_key: Dict[str, str] = {}
    for scope in scopes:
        by_key[scope["id"].lower()] = scope["id"]
        by_key[scope["label"].lower()] = scope["id"]

    raw_values: Dict[str, str] = {}
    for match in _TW_SCOPE_LINE_RE.finditer(plain):
        key = match.group("key").strip().lower()
        sid = by_key.get(key)
        if sid:
            raw_values[sid] = " ".join(match.group("value").split())[:300]

    # Fallback: Zeilen im Format „Backend: nicht betroffen“ oder „Frontend: Tests 42 passed“
    for scope in scopes:
        sid = scope["id"]
        if sid in raw_values:
            continue
        label_pat = re.compile(
            rf"^(?:{re.escape(scope['label'])}|{re.escape(sid)})[ \t]*:[ \t]*(?P<val>[^\r\n]+)$",
            re.I | re.M,
        )
        for match in label_pat.finditer(plain):
            val = " ".join(match.group("val").split())[:300]
            if _is_not_affected_text(val) or extract_test_evidence(val):
                raw_values[sid] = val

    results: Dict[str, Dict[str, str]] = {}
    for scope in scopes:
        sid = scope["id"]
        val = raw_values.get(sid, "").strip()
        if not val:
            results[sid] = {"status": "missing", "evidence": ""}
        elif _is_not_affected_text(val):
            results[sid] = {"status": "not_affected", "evidence": "nicht betroffen"}
        elif is_failed_test_evidence(val):
            results[sid] = {"status": "failed", "evidence": val}
        elif _valid_tw_tests_line(f"TW_TESTS: {val}"):
            results[sid] = {"status": "passed", "evidence": val}
        else:
            results[sid] = {"status": "missing", "evidence": ""}
    return results


def evaluate_scope_evidence(
    config: Any,
    changed_files: Optional[Iterable[str]],
    output: str,
    *,
    sandbox_proven: Optional[List[str]] = None,
    is_timeout: bool = False,
) -> Dict[str, Any]:
    """Prüft die gemeldeten Teil-Ergebnisse gegen die laut Diff betroffenen Prüfbereiche."""
    from apps.ai_assistant.sandbox_proof import sandbox_verdict

    resolution = resolve_affected_scopes(config, changed_files)
    if not resolution["configured"]:
        return {
            "configured": False,
            "paths_available": resolution["paths_available"],
            "all_reason": "",
            "failed_scopes": [],
            "missing_scopes": [],
            "scope_report": [],
        }

    reported = extract_scope_results(output, config)
    proven = list(sandbox_proven or [])
    failed_scopes: List[Dict[str, Any]] = []
    missing_scopes: List[Dict[str, Any]] = []
    scope_report: List[Dict[str, Any]] = []

    for scope in resolution["scopes"]:
        sid = scope["id"]
        rep = reported.get(sid, {"status": "missing", "evidence": ""})
        status = rep["status"]
        evidence = rep["evidence"]

        if status == "failed" and proven:
            if sandbox_verdict(f"TW_TESTS: {evidence}", proven) == "proven":
                status = "passed"

        if is_timeout and status == "passed":
            # Ein Lauf im Zeitlimit zählt nie als bestandener Testnachweis.
            status = "missing"
            evidence = ""

        if status == "failed":
            failed_scopes.append({
                "id": sid,
                "label": scope["label"],
                "affected": scope["affected"],
                "evidence": evidence,
            })
        elif scope["affected"]:
            if status != "passed":
                missing_scopes.append({
                    "id": sid,
                    "label": scope["label"],
                    "triggering_files": list(scope["triggering_files"]),
                })
        else:
            if status in ("missing", "not_affected"):
                status = "not_affected"
                evidence = "nicht betroffen"

        scope_report.append({
            "id": sid,
            "label": scope["label"],
            "affected": scope["affected"],
            "status": status,
            "evidence": evidence,
            "triggering_files": list(scope["triggering_files"]),
        })

    return {
        "configured": True,
        "paths_available": resolution["paths_available"],
        "all_reason": resolution["all_reason"],
        "failed_scopes": failed_scopes,
        "missing_scopes": missing_scopes,
        "scope_report": scope_report,
    }


def format_missing_scopes_reason(scope_eval: Dict[str, Any]) -> str:
    """Verständliche Halt-Begründung für fehlende Nachweise betroffener Prüfbereiche."""
    missing = scope_eval.get("missing_scopes") or []
    parts: List[str] = []
    for item in missing:
        label = item["label"]
        files = item.get("triggering_files") or []
        if files:
            shown = ", ".join(files[:8])
            if len(files) > 8:
                shown += f" (+{len(files) - 8} weitere)"
            parts.append(f"{label} (ausgelöst durch: {shown})")
        else:
            parts.append(label)
    suffix = ""
    if not scope_eval.get("paths_available", True):
        suffix = " Die geänderten Pfade konnten vom Worker nicht ermittelt werden, daher sind alle Prüfbereiche erforderlich."
    elif scope_eval.get("all_reason"):
        suffix = f" ({scope_eval['all_reason']})."
    return (
        f"Fehlender Testnachweis für betroffene Prüfbereiche: {', '.join(parts)}."
        f"{suffix} Bitte den Diff prüfen oder die Umsetzung mit Tests wiederholen."
    )
