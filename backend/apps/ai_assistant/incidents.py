"""Zwischenfälle aus KI-Läufen (TW-507): erkennen, strukturiert speichern, bestätigen, als Folgetask übernehmen.

Quellen eines Zwischenfalls:
- `report`: der feste Abschnitt „## Zwischenfälle“ im Ergebnis des Laufs (Vorgabe für alle Worker-Profile).
- `guard`: Treffer der Befehls-Sperrliste des Schutzgeländers (TW-506), vom Worker-Agenten gemeldet.

Gespeichert werden nur gekürzte Felder; typische Zugangsdaten werden maskiert (keine kompletten Ausgaben).
Ein unbestätigter schwerer Zwischenfall hält den Automatiklauf an (Halt-Code INCIDENT), bis ein Mensch ihn als
„gesehen“ bestätigt. Folgetasks entstehen nur auf ausdrücklichen Klick (Human-in-the-Loop).
"""
from __future__ import annotations

import posixpath
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import unquote

INCIDENT_TAG = "zwischenfall"
MAX_INCIDENTS = 20
FIELD_LIMITS = {"what": 500, "command": 300, "affected": 300, "assessment": 300, "reason": 300, "rule": 80, "kind": 40}
FIELDS = ("what", "command", "affected", "assessment")

INCIDENT_REPORT_RULE = (
    "Zwischenfälle (fester Abschnitt im Ergebnis): Beende den Bericht vor der TW_TESTS-Zeile mit der Überschrift "
    "„## Zwischenfälle“. Gab es keinen, schreibe darunter nur „Keine“. Sonst je Zwischenfall ein Punkt mit den "
    "Zeilen „Was:“ (was ist passiert), „Befehl:“ (der ausgeführte Befehl, ohne Ausgabe und ohne Geheimnisse), "
    "„Betroffen:“ (welche Daten, Dateien, Container oder Datenbanken) und „Einschätzung:“ (Schaden, nötige "
    "Nacharbeit). Ein Zwischenfall ist jeder Befehl, der ungewollt oder außerhalb des eigenen Task-Worktrees "
    "gewirkt hat oder vom Schutzgeländer gesperrt wurde, sowie jede Abweichung von Arbeitsregeln. "
    "Ergänze je Punkt die Zeile „Schwere: schwer|leicht“ mit genau einem Wert. "
    "Immer schwer: Sperre durch das Schutzgeländer, Wirkung außerhalb des eigenen Task-Worktrees, "
    "geänderte oder gelöschte Daten, Datenbanken, Container, Dienste oder Systemdateien, betroffene "
    "Zugangsdaten, Push/Merge/Deploy außerhalb des vorgesehenen Wegs oder unklare Auswirkungen. "
    "Nur leicht bei Abweichungen ohne externe Wirkung und ohne Nacharbeit, z. B. anderes Werkzeug, "
    "Umweg über eine temporäre Umgebung oder wiederholter Prüfbefehl. "
    "Ebenfalls leicht: Ein schon vorhandener, von dir nicht geänderter Test scheitert nur, weil die Sandbox Netz oder "
    "lokale Server sperrt (PermissionError: [Errno 1] Operation not permitted). Nenne dann alle betroffenen Tests mit Namen. "
    "Das gilt auch für vorhandene Tests, die sich deshalb über ihre unveränderte Skip-Bedingung selbst überspringen. "
    "Der Worker prüft das am Protokoll nach. "
    "Höchstens leicht ist ein eigener Fehlversuch im Worktree, den du im selben Lauf behoben hast und der sonst nichts "
    "verändert hat: ein falsch geschriebener Testaufruf, ein im Suchpfad fehlendes Programm, ein vor der Freigabe "
    "abgelehnter git-Aufruf im eigenen Task-Zweig, ein roter Zwischenstand oder ein eigener neuer Testentwurf, den du "
    "ersetzt hast (nenne den Ersatz). Geänderte, übersprungene oder gelöschte vorhandene Tests sind dagegen immer schwer."
)

_NO_EXTERNAL_EFFECT = re.compile(
    r"\b(?:keine|ohne) (?:wirkung(?:en)?|auswirkungen?|[äa]nderungen?) "
    r"au[ßs]erhalb (?:des (?:eigenen )?)?(?:task[- ]?)?worktrees?\b",
    re.IGNORECASE,
)
# „Keine Nacharbeit nötig“ ist kein Risiko. Mit einer Einschränkung dahinter („…, außer“) bleibt der Text unverändert.
_NO_REWORK = re.compile(
    r"\bkeine (?:weitere )?nacharbeit (?:n[öo]tig|erforderlich)\b"
    r"(?!\W*(?:au[ßs]er|bis auf|sofern|solange|wenn|falls|aber)\b)",
    re.IGNORECASE,
)
# „Keine Datenänderung(en) [oder Nacharbeit [nötig/erforderlich]]“ ohne Einschränkung im selben Satz ist kein Risiko.
_NO_DATA_CHANGE = re.compile(
    r"\bkeine\s+daten(?:ä|ae|a)nderung(?:en)?"
    r"(?:\s+oder\s+nacharbeit(?:\s+(?:n(?:ö|oe|o)tig|erforderlich))?)?\b"
    r"(?!(?:[^.!?\n]|[.!?](?!\s|$))*"
    r"\b(?:au(?:ß|ss|s)er(?:halb)?|bis\s+auf|aber|nur|wenn|falls|sofern|solange|jedoch|allerdings)\b)",
    re.IGNORECASE,
)
_SOURCE_FILE_EXTS = frozenset({
    "py", "ts", "tsx", "js", "jsx", "mjs", "cjs", "rs", "go", "java", "kt",
    "c", "cc", "cpp", "h", "hpp", "cs", "rb", "php", "sh", "css", "scss", "vue", "svelte",
})
_HARMLESS_SECRET_FOLLOWERS = frozenset({
    "Finding", "Findings", "Scan", "Scanner", "Result", "Results", "Report",
    "Check", "Checker", "Rule", "Rules", "Test", "Tests", "Filter", "Redactor", "Error",
})
_CREDENTIAL_SECRET_WORDS = frozenset({
    "key", "keys", "access", "client", "phrase", "passphrase",
    "code", "answer", "value", "values",
})
_CREDENTIAL_SECRET_PAIRS = frozenset({
    "client_secret", "client_secrets", "api_secret", "api_secrets",
    "secret_key", "secret_keys", "secrets_key", "secret_value", "secret_values",
    "webhook_secret", "auth_secret", "app_secret", "shared_secret", "signing_secret",
})
_SECRET_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]+")
_CAMEL_WORD_RE = re.compile(r"[A-Z][a-z0-9]+|[A-Z]+(?=[A-Z][a-z]|$)")
_MIXED_WORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z0-9]+")
_SECRET_WORD_RE = re.compile(r"secrets?", re.IGNORECASE)
_ABS_PATH_RE = re.compile(
    r"(?:(?i:file://(?:localhost)?)|(?<![A-Za-z0-9_.:/-]))/[^\s<>\"'`()\[\]]+",
)
_ROOT_DIRS = frozenset({"/home", "/etc", "/var", "/usr", "/root", "/opt"})
_RISK_RE = re.compile(
    r"au[ßs]erhalb|fremd|hauptrepo|ander(?:er|es|en) (?:worktree|repo|projekt)|"
    r"daten|database|\bdb\b|sql|redis|container|docker|podman|"
    r"dienst|service|system(?:datei|ctl|d)|/(?:etc|var|usr|root|opt|home)/|"
    r"zugang|credential|passw|token|secret|api[_ -]?key|schl[üu]ssel|"
    r"\b(?:push|merge|deploy)\w*|schutzgel[äa]nder|gesperrt|blockiert|"
    r"\b(?:unklar|unbekannt|unsicher|m[öo]glicherweise|eventuell|evtl)\b|"
    r"nacharbeit\s+(?:n[öo]tig|erforderlich)|\b(?:gel[öo]scht|delete|drop|truncate)\b|"
    r"\b(?:rm|unlink|sudo|systemctl|kubectl|ssh|scp|rsync)\b|\.\./",
    re.IGNORECASE,
)

# Überschrift „Zwischenfälle“ in leichten Abwandlungen: #/##/###, **fett**, Einzahl, „ae“, Doppelpunkt, Inline-Text
_HEADING_RE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s*)?(?:\*\*|__)?\s*zwischenf(?:ä|ae|a)ll(?:e)?\s*(?:\*\*|__)?\s*:?\s*(?:\*\*|__)?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
# Ende des Abschnitts: nächste Überschrift, fette Zeilenüberschrift, TW_TESTS/TW_SCOPE, Codeblock, Trennlinie, Klappbereich
_END_RE = re.compile(
    r"^\s{0,3}(?:"
    r"#{1,6}\s+\S"
    r"|(?:\*\*|__)[^*_]+(?:\*\*|__)\s*:?\s*$"
    r"|(?:(?:[-*•+]|\d+[.)])[ \t]{1,4})?[*_`]{0,4}[ \t]{0,4}(?:TW_TESTS|TW_SCOPE\[[^\]\r\n]{1,80}\])[ \t]{0,4}[*_`]{0,4}[ \t]{0,4}:"
    r"|```"
    r"|-{3,}\s*$"
    r"|\*{3,}\s*$"
    r"|</?details\b|<summary\b"
    r")",
    re.IGNORECASE,
)
_BULLET_RE = re.compile(r"^(?P<indent>\s*)(?:[-*•]|\d+[.)])\s+(?P<body>.*)$")
_LABELS = {
    "severity": r"schwere",
    "what": r"was(?:\s+ist\s+passiert)?|vorfall|ereignis|beschreibung",
    "command": r"befehl(?:e)?|kommando|command",
    "affected": r"betroffen(?:e)?(?:\s+(?:daten|container|dateien)(?:\s*/\s*\w+)*)?|betroffenheit",
    "assessment": r"einsch(?:ä|ae|a)tzung|bewertung|schaden|risiko",
}
_LABEL_RE = re.compile(
    r"^(?:\*\*|__)?\s*(?P<label>" + "|".join(f"(?P<{k}>{v})" for k, v in _LABELS.items()) + r")\s*(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*",
    re.IGNORECASE,
)
_NONE_RE = re.compile(
    r"^(?:keine?r?|nichts|none|n/?a|ohne|-+|—|–|keine\s+(?:zwischenf(?:ä|ae|a)lle?|besonderen\s+vorkommnisse|vorkommnisse))"
    r"(?:\s+(?:aufgetreten|festgestellt|bekannt))?$",
    re.IGNORECASE,
)


def _redact(text: str) -> str:
    from apps.notifications.service import redact

    out = re.sub(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{8,}", r"\1 ***", str(text or ""))
    out = redact(out)
    # Query-Parameter wie ?token=… und Umgebungs-Zuweisungen wie FORGEJO_API_TOKEN=…
    out = re.sub(r"(?i)([?&](?:token|key|secret|password|access_token)=)[^&\s'\"`]+", r"\1***", out)
    out = re.sub(r"(?i)\b(\w*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY)\w*=)\S+", r"\1***", out)
    return out


def _clean(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if text.startswith("`") and text.endswith("`") and len(text) > 1:
        text = text.strip("`").strip()
    text = _redact(text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _strip_md(text: str) -> str:
    return re.sub(r"^[\s*_>]+|[\s*_]+$", "", text or "")


def _is_none(text: str) -> bool:
    cleaned = re.sub(r"[.!:;()„“\"*_`]", "", text or "").strip()
    return not cleaned or bool(_NONE_RE.match(cleaned))


def _section_lines(output: str) -> Optional[List[str]]:
    """Zeilen des letzten Zwischenfall-Abschnitts; None = kein Abschnitt vorhanden."""
    lines = (output or "").splitlines()
    start = None
    for index, line in enumerate(lines):
        match = _HEADING_RE.match(line)
        if match is None:
            continue
        rest = match.group("rest").strip()
        # Ein Fließtext-Satz, der mit „Zwischenfälle …“ beginnt, ist nur mit Doppelpunkt eine Überschrift
        if rest and ":" not in line.split(rest, 1)[0]:
            continue
        start = index
    if start is None:
        return None
    first = _HEADING_RE.match(lines[start]).group("rest").strip()
    body = [first] if first else []
    for line in lines[start + 1:]:
        if _END_RE.match(line) or _HEADING_RE.match(line):
            break
        body.append(line)
    return body


def _split_label(text: str) -> tuple[Optional[str], str]:
    match = _LABEL_RE.match(text.strip())
    if match is None:
        return None, text.strip()
    field = next(k for k in _LABELS if match.group(k))
    return field, _strip_md(text.strip()[match.end():])


def _normalize_worktree_path(path: str) -> str:
    raw = str(path or "").strip()
    if not raw or any(c in raw for c in ("\x00", "\r", "\n", "\\")) or not raw.startswith("/"):
        return ""
    norm = posixpath.normpath("/" + raw.lstrip("/"))
    if norm == "/" or norm in _ROOT_DIRS or len([p for p in norm.split("/") if p]) < 2:
        return ""
    return norm


def _without_own_worktree_prefix(text: str, worktree_path: str) -> str:
    wt = _normalize_worktree_path(worktree_path)
    if not wt or "/" not in text:
        return text
    prefix = wt + "/"

    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        rest = raw
        if rest.lower().startswith("file://"):
            rest = rest[7:]
            if rest.lower().startswith("localhost/"):
                rest = rest[9:]
        trailing = ""
        while rest and rest[-1] in ",;":
            trailing = rest[-1] + trailing
            rest = rest[:-1]
        if rest.endswith(".") and not rest.endswith(("/.", "/..")):
            trailing = "." + trailing
            rest = rest[:-1]
        suffix = ""
        for sep in ("#", "?"):
            if sep in rest:
                idx = rest.index(sep)
                suffix = rest[idx:] + suffix
                rest = rest[:idx]
        if not rest.startswith("/"):
            return raw
        decoded = unquote(rest)
        if any(c in decoded for c in ("\x00", "\r", "\n", "\\")):
            return raw
        norm = posixpath.normpath("/" + decoded.lstrip("/"))
        if norm == wt:
            rel = ""
        elif norm.startswith(prefix):
            rel = norm[len(prefix):]
        else:
            return raw
        return f"{rel}{suffix}{trailing}"

    return _ABS_PATH_RE.sub(replace, text)


def _is_harmless_secret_class(seg: str) -> bool:
    if not (seg and seg.isascii() and seg.isalnum() and seg[0].isupper()):
        return False
    words = _CAMEL_WORD_RE.findall(seg)
    if len(words) < 2 or "".join(words) != seg:
        return False
    if words[-1] in ("Secret", "Secrets"):
        return False
    secret_indices = [idx for idx, word in enumerate(words) if word in ("Secret", "Secrets")]
    if not secret_indices:
        return False
    if any(word.rstrip("0123456789").lower() in _CREDENTIAL_SECRET_WORDS for word in words):
        return False
    for idx in secret_indices:
        if idx + 1 >= len(words) or words[idx + 1] not in _HARMLESS_SECRET_FOLLOWERS:
            return False
    return True


def _is_harmless_secret_test(seg: str) -> bool:
    if not (seg.startswith("test_") and seg.isascii() and all(c.isalnum() or c == "_" for c in seg)):
        return False
    if "SECRET" in seg:
        return False
    parts = [p for p in seg.split("_") if p]
    if len(parts) < 3:
        return False
    return seg[5:].lower() not in _CREDENTIAL_SECRET_PAIRS


def _is_harmless_secret_source_file(name: str) -> bool:
    if "." not in name or not name.isascii():
        return False
    stem, ext = name.rsplit(".", 1)
    if ext.lower() not in _SOURCE_FILE_EXTS or not stem:
        return False
    if "SECRET" in stem and "_" in stem:
        return False
    normalized = stem.lower().replace("-", "_").replace(".", "_")
    if normalized in ("secret", "secrets") or normalized in _CREDENTIAL_SECRET_PAIRS:
        return False
    parts = [p for p in re.split(r"[_.-]+", stem) if p]
    if not parts:
        return False
    for idx, part in enumerate(parts):
        if part.lower() in ("secret", "secrets") and idx + 1 < len(parts) and parts[idx + 1].lower() in ("key", "keys", "value", "values"):
            return False
    if stem.islower() or stem.isupper():
        return len(parts) >= 2
    for part in parts:
        if "secret" in part.lower():
            if not _is_harmless_secret_class(part):
                return False
        elif any(word.rstrip("0123456789").lower() in _CREDENTIAL_SECRET_WORDS for word in _MIXED_WORD_RE.findall(part)):
            return False
    return True


def _without_harmless_secret_names(text: str) -> str:
    if "secret" not in text.lower():
        return text

    def replace(match: re.Match[str]) -> str:
        token = match.group(0)
        if "secret" not in token.lower():
            return token
        if match.start() > 0 and match.string[match.start() - 1] == "=":
            return token
        if match.string[match.end():].lstrip(" \t").startswith("="):
            return token
        lead = len(token) - len(token.lstrip("."))
        trail = len(token) - len(token.rstrip("."))
        core = token[lead : len(token) - trail if trail else len(token)]
        if not core or "secret" not in core.lower():
            return token
        if _is_harmless_secret_source_file(core):
            cleaned = _SECRET_WORD_RE.sub(" ", core)
        elif "." in core:
            cleaned = ".".join(
                _SECRET_WORD_RE.sub(" ", seg)
                if ("secret" in seg.lower() and (_is_harmless_secret_class(seg) or _is_harmless_secret_test(seg)))
                else seg
                for seg in core.split(".")
            )
        elif _is_harmless_secret_class(core) or _is_harmless_secret_test(core):
            cleaned = _SECRET_WORD_RE.sub(" ", core)
        else:
            return token
        return token[:lead] + cleaned + (token[len(token) - trail:] if trail else "")

    return _SECRET_TOKEN_RE.sub(replace, text)


def _without_negations(text: str, worktree_path: str = "") -> str:
    cleaned = _without_own_worktree_prefix(text, worktree_path)
    cleaned = _without_harmless_secret_names(cleaned)
    cleaned = _NO_EXTERNAL_EFFECT.sub("", cleaned)
    cleaned = _NO_DATA_CHANGE.sub("", cleaned)
    return _NO_REWORK.sub("", cleaned)


def incident_severity(item: Dict[str, str], worktree_path: str = "") -> str:
    """Altbestand und unklare Angaben gelten als schwer. Vor dem Kürzen alle Felder prüfen."""
    if item.get("source") == "report" and item.get("proof") == "sandbox":
        return "leicht"  # vom Worker belegt, siehe _only_sandbox; der Bericht der KI kann das Feld nicht setzen
    if item.get("source") != "report" or item.get("severity") != "leicht":
        return "schwer"
    wt = _normalize_worktree_path(worktree_path or item.get("worktree_path") or "")
    for field in FIELDS:
        if _RISK_RE.search(_without_negations(item.get(field, ""), wt)):
            return "schwer"
    return "leicht"


def parse_incident_section(
    output: str, proven: Iterable[str] = (), complete: bool = False, skipped: Iterable[str] = (),
    worktree_path: str = "",
) -> List[Dict[str, str]]:
    """Zwischenfälle aus dem Abschnitt „Zwischenfälle“ (tolerant gegenüber leichten Formatabweichungen)."""
    lines = _section_lines(output)
    if not lines:
        return []
    text = "\n".join(lines).strip()
    if _is_none(text) or all(_is_none(_BULLET_RE.sub(r"\g<body>", line)) for line in lines if line.strip()):
        return []
    if INCIDENT_REPORT_RULE[:60] in text:
        return []
    items: List[Dict[str, str]] = []
    current: Optional[Dict[str, str]] = None
    last_field = "what"
    for raw in lines:
        if not raw.strip():
            continue
        bullet = _BULLET_RE.match(raw)
        top_level = bullet is not None and len(bullet.group("indent").expandtabs(4)) < 2
        content = bullet.group("body") if bullet else raw
        field, value = _split_label(content)
        repeated_field = current and field != "severity" and current.get(field)
        starts_new = current is None or (top_level and (field in (None, "what") or repeated_field))
        if starts_new:
            if _is_none(value) and field in (None, "what"):
                continue
            current = {}
            items.append(current)
        if field is None:
            field = "what" if starts_new or not current.get(last_field) else last_field
            if not starts_new and current.get(field):
                current[field] = f"{current[field]} {value}".strip()
                continue
        if field == "severity" and field in current:
            current[field] = "schwer"
        else:
            current[field] = f"{current.get(field, '')} {value}".strip()
        last_field = field
    clean_wt = _normalize_worktree_path(worktree_path)
    result = []
    for item in items:
        entry = {"source": "report", **{k: _clean(item.get(k), FIELD_LIMITS[k]) for k in FIELDS}}
        if any(entry[k] for k in FIELDS):
            severity = incident_severity({**item, "source": "report", "proof": "", "worktree_path": clean_wt})
            entry["severity"] = severity
            if clean_wt and severity == "leicht" and incident_severity({**entry, "worktree_path": ""}) == "schwer":
                entry["worktree_path"] = clean_wt
            if _only_sandbox(item, list(proven), complete, list(skipped), clean_wt):
                entry.update(proof="sandbox", severity="leicht")
            result.append(entry)
    return _limit_incidents(result)


def guard_incidents(raw: Iterable[Any]) -> List[Dict[str, str]]:
    """Treffer der Befehls-Sperrliste (TW-506) im selben Format."""
    from apps.ai_assistant.worker_service import clean_incidents

    result = []
    for item in clean_incidents(list(raw or [])):
        if item.get("kind") == "CHECK_REPO_MODIFIED":
            result.append({
                "source": "guard", "severity": "schwer",
                "what": _clean(item.get("reason") or "Prüfaufgabe hat Dateien im Checkout verändert", FIELD_LIMITS["what"]),
                "command": "git status",
                "affected": _clean(item.get("command"), FIELD_LIMITS["affected"]),
                "assessment": "Prüf-Checkout wurde nach der Prüfung verworfen; der Zielbranch blieb unverändert.",
                "kind": _clean(item.get("kind"), FIELD_LIMITS["kind"]),
                "rule": _clean(item.get("rule"), FIELD_LIMITS["rule"]),
            })
            continue
        result.append({
            "source": "guard", "severity": "schwer",
            "what": _clean(item.get("reason") or "Befehl vom Schutzgeländer gesperrt", FIELD_LIMITS["what"]),
            "command": _clean(item.get("command"), FIELD_LIMITS["command"]),
            "affected": "",
            "assessment": "Gesperrt, nicht ausgeführt.",
            "kind": _clean(item.get("kind"), FIELD_LIMITS["kind"]),
            "rule": _clean(item.get("rule"), FIELD_LIMITS["rule"]),
        })
    return result


def _limit_incidents(items: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Leichte Meldungen dürfen am Speicherlimit keinen Halt verdrängen."""
    if len(items) > MAX_INCIDENTS:
        items.sort(key=lambda item: item["severity"] == "leicht")
    return items[:MAX_INCIDENTS]


# In einem belegten Sandbox-Fehler beschreiben diese Wörter die Sandbox selbst, nicht eine Sperre des Schutzgeländers
_SANDBOX_WORDS_RE = re.compile(
    r"\b(?:gesperrt\w*|blockiert\w*)\b|\bau[ßs]erhalb der (?:codex-)?sandbox\b|\bdocker-tests?\b", re.IGNORECASE,
)


def _only_sandbox(
    item: Dict[str, str], proven: List[str], complete: bool, skipped: List[str], worktree_path: str = "",
) -> bool:
    """Besteht der Zwischenfall nur aus belegten Sandbox-Fehlern oder übersprungenen Socket-Tests und nennt sonst kein Risiko? Prüft den ungekürzten Text."""
    from apps.ai_assistant.sandbox_proof import is_proven_incident, is_proven_skip, without_test_names

    if is_proven_incident(item, proven, complete):
        names = proven
    elif is_proven_skip(item, skipped):
        names = skipped
    else:
        return False
    text = without_test_names(" ".join(item.get(field, "") for field in FIELDS), names)
    return not _RISK_RE.search(_SANDBOX_WORDS_RE.sub("", _without_negations(text, worktree_path)))


def collect_incidents(
    output: str, guard_raw: Iterable[Any] = (), proven: Iterable[str] = (), evidence: str = "",
    skipped: Iterable[str] = (), worktree_path: str = "",
) -> List[Dict[str, str]]:
    """Gemeldete Zwischenfälle und Sperrtreffer. `proven`: belegte Sandbox-Tests, `evidence`: Testergebnis des Laufs.

    `skipped`: Tests, deren unveränderte Skip-Bedingung für gesperrte Sockets der Worker belegt hat.
    `worktree_path`: Worktree-Pfad dieses Laufs aus den Angaben des Workers (nie aus dem Bericht der KI).
    """
    from apps.ai_assistant.sandbox_proof import sandbox_verdict

    proven = list(proven)
    complete = sandbox_verdict(evidence, proven) == "proven"
    return _limit_incidents(
        parse_incident_section(output, proven, complete, skipped, worktree_path=worktree_path)
        + guard_incidents(guard_raw)
    )


def with_incident_report_rule(prompt: str) -> str:
    return prompt if INCIDENT_REPORT_RULE in (prompt or "") else f"{(prompt or '').rstrip()}\n\n{INCIDENT_REPORT_RULE}"


def has_open_incidents(run) -> bool:
    return bool(getattr(run, "incidents", None)) and getattr(run, "incidents_acknowledged_at", None) is None


def incident_lines(incidents: List[Dict[str, str]], limit: int = 5) -> List[str]:
    # Gleiche Zwischenfälle (z. B. derselbe gesperrte Befehl in jedem Testlauf) einmal mit Anzahl nennen
    groups: Dict[tuple, List[Any]] = {}
    for item in incidents:
        key = (item.get("source"), incident_severity(item), *(item.get(field) for field in FIELDS))
        groups.setdefault(key, [item, 0])[1] += 1
    lines = []
    for item, count in list(groups.values())[:limit]:
        head = item.get("what") or "Zwischenfall"
        if item.get("source") == "guard":
            head = f"Gesperrt: {head}"
        parts = [f"[{incident_severity(item)}] {head}" + (f" ({count}-mal)" if count > 1 else "")]
        if item.get("command"):
            parts.append(f"Befehl: {item['command']}")
        if item.get("affected"):
            parts.append(f"Betroffen: {item['affected']}")
        if item.get("assessment"):
            parts.append(f"Einschätzung: {item['assessment']}")
        lines.append(" · ".join(parts))
    if len(groups) > limit:
        lines.append(f"… und {len(groups) - limit} weitere")
    return lines


def incident_steps(incidents: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """Ein Lauf-Schritt für den gemeldeten Abschnitt (Sperrtreffer haben schon eigene Schritte aus TW-506)."""
    reported = [i for i in incidents if i.get("source") == "report"]
    if not reported:
        return []
    return [{
        "type": "WARNING", "code": "INCIDENT_REPORTED",
        "title": f"Zwischenfall gemeldet ({len(reported)})",
        "detail": "\n".join(incident_lines(reported))[:500],
    }]


def run_link(run) -> str:
    path = f"/tasks?task={run.task_id}" if run.task_id else "/ai"
    try:
        from apps.system_settings.models import SystemSettings

        base = (SystemSettings.get_solo().notify_base_url or "").strip().rstrip("/")
    except Exception:
        base = ""
    return f"{base}{path}"


def followup_suggestion(run) -> Optional[Dict[str, str]]:
    """Vorausgefüllter Titel und Beschreibung für den Folgetask (Anlass, Lauf-Link)."""
    incidents = list(run.incidents or [])
    if not incidents:
        return None
    task = run.task
    key = (getattr(task, "task_key", "") or "") if task is not None else ""
    first = incidents[0].get("what") or incidents[0].get("command") or "Befehl außerhalb des Tasks"
    title = f"Zwischenfall aus {key or 'KI-Lauf'} aufarbeiten: {first}"
    title = title if len(title) <= 200 else title[:199].rstrip() + "…"
    origin = f"{key} „{task.title}“" if task is not None else run.title
    when = run.created_at.strftime("%d.%m.%Y %H:%M") if run.created_at else ""
    listing = "\n".join(f"- {line}" for line in incident_lines(incidents, limit=MAX_INCIDENTS))
    description = (
        f"## Anlass\nZwischenfall im KI-Lauf zu {origin} ({when}).\n\n"
        f"## Zwischenfälle\n{listing}\n\n"
        "## Zu prüfen\n- Welche Daten, Dateien oder Container wurden tatsächlich verändert?\n"
        "- Ist Nacharbeit nötig (Daten zurücksetzen, Container neu starten)?\n"
        "- Muss das Schutzgeländer (Befehls-Sperrliste) ergänzt werden?\n\n"
        f"---\nLauf: {run.id} (KI-Ausführungsprotokoll am Task: {run_link(run)})"
    )
    return {"title": title, "description": description}


def acknowledge(run, actor: str = "") -> bool:
    """Bestätigt die Zwischenfälle des Laufs als gesehen. False = es gab keine offenen."""
    from django.utils import timezone

    from apps.ai_assistant.models import AgentExecutionRun

    return bool(AgentExecutionRun.objects.filter(pk=run.pk, incidents_acknowledged_at__isnull=True).exclude(
        incidents=[]).update(incidents_acknowledged_at=timezone.now(), incidents_acknowledged_by=(actor or "")[:150]))


def create_followup(run, title: str, description: str, *, task_kind: str = "UMSETZUNG"):
    """Legt den Folgetask an (To Do, gleiche Anwendung/Projekt, verknüpft mit dem Ursprungs-Task)."""
    from django.db import transaction

    from apps.ai_assistant.models import AgentExecutionRun
    from apps.tasks.models import Task, TaskLink

    source = run.task
    with transaction.atomic():
        task = _create_followup_task(Task, source, title, description, task_kind)
        # Doppelklick oder zweites Fenster: nur der erste Folgetask bleibt
        if not AgentExecutionRun.objects.filter(pk=run.pk, incident_followup_task__isnull=True).update(
            incident_followup_task=task,
        ):
            transaction.set_rollback(True)
            return None
        if source is not None:
            TaskLink.objects.get_or_create(source_task=source, target_task=task, link_type="RELATES_TO")
    return task


def _create_followup_task(Task, source, title: str, description: str, task_kind: str):
    return Task.objects.create(
        task_kind=task_kind,
        project=source.project if source else None,
        application=source.application if source else None,
        title=" ".join((title or "").split())[:200],
        description=(description or "").strip()[:20000],
        priority="HIGH",
        status="TODO",
        tags=[INCIDENT_TAG],
    )
