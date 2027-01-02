"""
Bewertung eines KI-Laufs: Der Status ergibt sich aus drei getrennten Befunden –
dem Ausgang der CLI, den Änderungen im Worktree und dem, was die CLI gemeldet hat.

Vorher zählte nur der Exit-Code. Ein Lauf mit fertigem Code im Worktree galt nach einem
Zeitlimit als fehlgeschlagen, ein Lauf ohne Schreibrechte und ohne Änderung als Erfolg.
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Die CLI ist nicht sauber zu Ende gekommen; ein Ergebnis kann trotzdem vorliegen.
UNCLEAN_OUTCOMES = ("ZEITLIMIT", "HING", "UNTERBROCHEN")

_NO_WRITE_RE = re.compile(
    r"read[- ]only (sandbox|file ?system|mode)|sandbox[^\n]{0,40}read[- ]only|"
    r"keine schreibrechte|schreibgesch[üu]tzt|nur[- ]lese|operation not permitted|permission denied",
    re.I,
)

# Erschöpftes Kontingent des CLI-Kontos. Kein Fehler des Auftrags: Derselbe Lauf klappt später.
_QUOTA_RE = re.compile(
    r"RESOURCE_EXHAUSTED|\b429\b|\bquota\b|rate[ _-]?limit|usage[ _-]limit|limit reached|"
    r"\bhit your (?:\d+[- ](?:hour|day)|weekly|daily) limit\b",
    re.I,
)
_DURATION_PART_RE = re.compile(r"(\d{1,6})\s*([dhms])", re.I)
_RESET_RE = re.compile(
    r"\b(?:resets?[ \t]+(?:(?P<relative>in)[ \t]+|at[ \t]+)?|(?P<retry>try again at)[ \t]+)"
    r"(?:(?P<duration>(?:\d{1,6}[ \t]*[dhms][ \t]*){1,4})\b|"
    r"(?P<clock>(?:(?P<date>[a-z]{3}[ \t]+\d{1,2}(?:st|nd|rd|th)?,?[ \t]+\d{4},?)[ \t]+)?"
    r"(?P<time>\d{1,2}(?::\d{2})?(?:[ \t]*[ap]m)?)\b"
    r"(?:[ \t]*\((?P<zone>[a-z0-9_+/-]+)\))?))",
    re.I,
)
_RESET_HINT_RE = re.compile(r"resets?\s+(in|at)\s+([^\n.;,\"]{1,40})", re.I)
# Kontingentmeldungen der CLIs sind kurz und stehen am Ende. Längere Texte können das Wort
# „quota“ aus ganz anderem Grund enthalten (z. B. ein Task über Kontingente).
QUOTA_SCAN_CHARS = 1500


def is_quota_error(text: str) -> bool:
    return bool(_QUOTA_RE.search(text or ""))


def quota_reset_hint(text: str) -> str:
    """„Reset in 3h“ / „Reset um 14:00“, wenn die CLI einen Zeitpunkt nennt, sonst leer."""
    reset = _RESET_RE.search(text or "")
    if reset:
        if reset["relative"] and reset["duration"]:
            return f"Reset in {reset['duration'].strip()}"
        if reset["clock"] and not reset["relative"]:
            return f"Reset um {reset['clock']}"
    hint = _RESET_HINT_RE.search(text or "")
    return f"Reset {'in' if hint[1].lower() == 'in' else 'um'} {hint[2].strip()}" if hint else ""


def quota_reset_at(text: str, observed_at: datetime) -> Optional[datetime]:
    """Löst relative Angaben und lokale CLI-Reset-Zeiten relativ zum Laufende auf."""
    reset = _RESET_RE.search(text or "")
    if not reset:
        return None
    if reset["relative"] and reset["duration"]:
        units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        seconds = sum(int(value) * units[unit.lower()] for value, unit in _DURATION_PART_RE.findall(reset["duration"]))
        return observed_at.astimezone(timezone.utc) + timedelta(seconds=seconds) if seconds else None
    if reset["relative"] or not reset["clock"]:
        return None
    try:
        local = observed_at.astimezone(ZoneInfo(reset["zone"])) if reset["zone"] else observed_at
        clock = re.sub(r"[ \t]+", "", reset["time"]).upper()
        if clock.endswith(("AM", "PM")):
            clock_format = "%I:%M%p" if ":" in clock else "%I%p"
        elif ":" in clock:
            clock_format = "%H:%M"
        else:
            return None
        clock_time = datetime.strptime(clock, clock_format).time()
        reset_date = local.date()
        if reset["date"]:
            date_text = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b|,", "", reset["date"], flags=re.I)
            reset_date = datetime.strptime(date_text, "%b %d %Y").date()
        candidate = datetime.combine(reset_date, clock_time, local.tzinfo)
        if not reset["date"] and not reset["retry"] and candidate < local.replace(second=0, microsecond=0):
            candidate += timedelta(days=1)
        candidate = candidate.astimezone(timezone.utc)
        if candidate >= observed_at.replace(second=0, microsecond=0):
            return candidate
    except (ValueError, ZoneInfoNotFoundError):
        pass
    return None


_SECONDS = r"\d+(?:\.\d+)?s\b"
_RATIO = r"\d+[ \t]*/[ \t]*\d+"
_COUNT_OR_RATIO = rf"(?:{_RATIO}|\d+)"
_TEST_STATUS_WORD = r"(?:gr[üu]n|bestanden|erfolgreich|passed|ok|fehlgeschlagen|gescheitert|fehlerhaft|failed|rot)"
_VITEST_COUNT = r"\d+[ \t]+(?:passed|failed|skipped|todo)\b"
_PYTEST_COUNTS = (
    r"\d+[ \t]+(?:passed|failed|errors?|skipped|deselected|xfailed|xpassed)\b"
    r"(?:,[ \t]+\d+[ \t]+(?:passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?)\b)*"
)
_TABLE_RESULT_TOKEN = (
    rf"(?:{_PYTEST_COUNTS}"
    rf"|{_RATIO}[ \t]+(?:tests?[ \t]+)?{_TEST_STATUS_WORD}\b"
    rf"|\d+[ \t]+(?:tests?[ \t]+)?(?:gr[üu]n|bestanden|erfolgreich|fehlgeschlagen|gescheitert|fehlerhaft|rot|fehler)\b"
    rf"|\d+[ \t]+tests?[ \t]+(?:passed|failed|ok)\b)"
)
_TABLE_STATUS_CELL = r"(?:✅|❌|✓|✗|✘|\b(?:ok|passed|failed|gr[üu]n|rot|bestanden|erfolgreich|fehlgeschlagen|gescheitert)\b)"
_TEST_EVIDENCE_RE = re.compile(
    r"^(?P<tw_tests>TW_TESTS[ \t]*:[ \t]*[^\r\n]+)"
    rf"|^\|[^\r\n]*\b{_TABLE_RESULT_TOKEN}[^\r\n]*\|[ \t]*$"
    rf"|^\|[^\r\n]*\b(?:{_RATIO}|\d+[ \t]+tests?\b)[^\r\n]*\|[^\r\n]*{_TABLE_STATUS_CELL}[^\r\n]*\|[ \t]*$"
    rf"|\bRan[ \t]+\d+[ \t]+tests?\b(?:[ \t]+in[ \t]+{_SECONDS})?"
    r"(?:\s*[….,:;→–—/|-]+\s*|\s+)(?:OK|FAILED)\b(?:[ \t]+\([^\r\n)]*\))?"
    rf"|\bTests:?[ \t]+{_VITEST_COUNT}(?:[ \t]*\|[ \t]*{_VITEST_COUNT})*(?:[ \t]+\(\d+\))?"
    rf"|=+ +{_PYTEST_COUNTS}(?: +in +{_SECONDS})? +=+"
    rf"|\b{_PYTEST_COUNTS}[ \t]+in[ \t]+{_SECONDS}"
    rf"|\bpytest[ \t]*[:→][ \t]*(?P<pytest_result>{_PYTEST_COUNTS}(?:[ \t]+in[ \t]+{_SECONDS})?)"
    rf"|\b(?:alle[ \t]+)?{_COUNT_OR_RATIO}[ \t]+tests?[ \t]+{_TEST_STATUS_WORD}\b[^\r\n]*"
    rf"|\b(?:alle[ \t]+)?tests?[ \t]*:?[ \t]*{_TEST_STATUS_WORD}[ \t]*"
    rf"(?::[ \t]*{_COUNT_OR_RATIO}|\({_COUNT_OR_RATIO}\b[^\r\n)]*\)|[ \t]+{_RATIO})"
    rf"|\btests?[ \t]*:[ \t]*(?:{_RATIO}(?:[ \t]+{_TEST_STATUS_WORD}\b)?|\d+[ \t]+{_TEST_STATUS_WORD}\b)"
    r"|\bTW_(?:JAKARTA|EAP)_VERIFIED=[0-9a-f]{40,64}\b"
    r"|\bTW_APEX_VALIDATED=[a-zA-Z0-9_./-]+",
    re.I | re.M,
)
# Formatierung, ANSI-Codes, Code-Fences und Listen-/Zitat-Präfixe trennen sonst
# mehrzeilige Ergebnisse wie „- Ran N tests\n- OK“ oder „Ran N tests“ / „OK“ (TW-378, TW-398).
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
_CODE_FENCE_RE = re.compile(r"^[ \t]*```[a-zA-Z0-9_-]*[ \t]*$", re.M)
_HTML_BR_RE = re.compile(r"<br\s*/?>", re.I)
_MARKDOWN_FORMAT_RE = re.compile(r"`+|\*\*|__|[„“”\"«»]")
_MARKDOWN_ITALIC_RE = re.compile(r"(?<!\w)\*(?!\s)([^*\r\n]+?)(?<!\s)\*(?!\w)")
_MARKDOWN_LINE_PREFIX_RE = re.compile(r"^[ \t]*(?:>[ \t]*)*(?:[-*•+][ \t]+)?", re.M)
_UNICODE_SPACE_RE = re.compile(r"[\u00a0\u2009\u202f]")
_TW_TESTS_PLACEHOLDER_RE = re.compile(r"<[^>\r\n]+>")
_TW_TESTS_EMPTY_OR_NONE_RE = re.compile(
    r"^(?:[….\-–—\s]*|"
    r"(?:keine(?:[ \t]+tests?)?|no[ \t]+tests?|none|n/?a|"
    r"(?:tests?[ \t]+)?(?:nicht[ \t]+(?:ausgef[üu]hrt|gelaufen)|not[ \t]+run|[üu]bersprungen|skipped))"
    r"(?:[ \t]+(?:ausgef[üu]hrt|gelaufen|run))?[ \t.,!]*)$",
    re.I,
)
_VERIFICATION_MARKER_RE = re.compile(r"^(?:TW_JAKARTA_VERIFIED=|TW_EAP_VERIFIED=|TW_APEX_VALIDATED=)", re.I)
_ZERO_FAILURE_RE = re.compile(
    r"\b0[ \t]+(?:failed|errors?|failures?|fehlgeschlagen|gescheitert|fehler(?:haft)?)\b"
    r"|\b(?:failures?|errors?|failed|fehlgeschlagen|fehler)[ \t]*[:=][ \t]*0\b"
    r"|\b(?:keine|no)[ \t]+(?:failures?|errors?|fehler)\b",
    re.I,
)
_FAILED_EVIDENCE_RE = re.compile(
    r"\b(?:failed|fehlgeschlagen|gescheitert|fehlerhaft)\b"
    r"|\b[1-9]\d*[ \t]+(?:errors?|failures?|fehler|rot)\b"
    r"|\b(?:errors?|failures?|fehler)[ \t]*[:=][ \t]*[1-9]\d*\b"
    r"|\btests?[ \t]*:?[ \t]*rot\b"
    r"|\bTW_TESTS[ \t]*:[ \t]*rot\b"
    r"|\|[ \t]*rot[ \t]*\|"
    r"|[❌✗✘]",
    re.I,
)
_EVIDENCE_RATIO_RE = re.compile(
    r"(?<![\w./-])(\d+)[ \t]*/[ \t]*(\d+)(?![\w./-])(?![ \t]+(?:skipped|deselected|todo|xfailed)\b)",
    re.I,
)


def _normalize_for_test_evidence(output: str) -> str:
    text = _ANSI_RE.sub("", output or "")
    text = _UNICODE_SPACE_RE.sub(" ", text)
    text = _CODE_FENCE_RE.sub("", text)
    text = _HTML_BR_RE.sub(" ", text)
    text = _MARKDOWN_FORMAT_RE.sub("", text)
    text = _MARKDOWN_ITALIC_RE.sub(r"\1", text)
    return _MARKDOWN_LINE_PREFIX_RE.sub("", text)


def _valid_tw_tests_line(line: str) -> bool:
    _, _, payload = line.partition(":")
    value = payload.strip()
    if not value or _TW_TESTS_PLACEHOLDER_RE.search(value):
        return False
    return not _TW_TESTS_EMPTY_OR_NONE_RE.match(value)


def extract_test_evidence(output: str) -> str:
    """Letztes gemeldetes Testergebnis aus CLI-Ausgabe oder Markdown-Zusammenfassung."""
    plain_output = _normalize_for_test_evidence(output)
    found = ""
    for match in _TEST_EVIDENCE_RE.finditer(plain_output):
        tw_tests = match.group("tw_tests")
        if tw_tests is not None:
            if not _valid_tw_tests_line(tw_tests):
                continue
            found = tw_tests
            continue
        found = match.group("pytest_result") or match.group()
    return " ".join(found.split())[:300]


def is_failed_test_evidence(evidence: str) -> bool:
    """Prüft, ob ein erkannter Testnachweis fehlgeschlagene Tests oder Fehler meldet."""
    text = (evidence or "").strip()
    if not text or _VERIFICATION_MARKER_RE.match(text):
        return False
    cleaned = _ZERO_FAILURE_RE.sub("", text)
    if _FAILED_EVIDENCE_RE.search(cleaned):
        return True
    for ratio in _EVIDENCE_RATIO_RE.finditer(cleaned):
        passed, total = int(ratio.group(1)), int(ratio.group(2))
        if total > 0 and passed < total:
            return True
    return False


def timeout_minutes_from_seconds(timeout_sec: Optional[int]) -> Optional[int]:
    try:
        secs = int(timeout_sec or 0)
    except (TypeError, ValueError):
        return None
    if secs <= 0:
        return None
    return max(1, round(secs / 60))


def _timeout_verdict(
    *,
    write_run: bool,
    has_changes: Optional[bool],
    timeout_sec: Optional[int],
) -> tuple[str, str, str]:
    minutes = timeout_minutes_from_seconds(timeout_sec)
    prefix = f"Zeitlimit von {minutes} Minuten erreicht" if minutes else "Zeitlimit erreicht"
    if write_run and has_changes:
        title = (
            "Zeitlimit erreicht – Ergebnis vorhanden, CLI nicht sauber beendet"
            if minutes is None
            else prefix
        )
        detail = (
            "Der Stand im Worktree bleibt erhalten. Ergebnis vorhanden – "
            "Ergebnis prüfen, dann fortsetzen oder freigeben."
        )
        return "WARNING", title, detail
    if write_run and has_changes is False:
        detail = (
            "Der Lauf hat keine Änderungen im Worktree hinterlassen. "
            "Ergebnis prüfen, dann fortsetzen oder das Zeitlimit in den Einstellungen anpassen."
        )
        return "FAILED", prefix, detail
    if write_run:
        detail = (
            "Der Stand im Worktree bleibt erhalten (Änderungsstand konnte nicht geprüft werden). "
            "Ergebnis prüfen, dann fortsetzen oder freigeben."
        )
        return "FAILED", prefix, detail
    detail = "Der Lauf wurde nach Ablauf des Zeitlimits beendet. Ergebnis prüfen und bei Bedarf erneut starten."
    return "FAILED", prefix, detail


def format_timeout_notice(
    *,
    summary: str = "",
    has_changes: Optional[bool] = None,
    timeout_sec: Optional[int] = None,
    fallback_minutes: Optional[int] = None,
) -> tuple[str, Optional[int]]:
    """Klare Zeitlimit-Meldung samt Minutenangabe für Task, KI-Läufe und Automatiklauf-Halt."""
    minutes = timeout_minutes_from_seconds(timeout_sec) or fallback_minutes
    first_para = next((p.strip() for p in (summary or "").split("\n\n") if p.strip()), "")
    first_line = next((line.strip() for line in first_para.splitlines() if line.strip()), "")
    if first_line.startswith("Zeitlimit"):
        return first_line[:400], minutes
    eff_sec = (minutes * 60) if minutes else timeout_sec
    _, title, detail = _timeout_verdict(write_run=True, has_changes=has_changes, timeout_sec=eff_sec)
    return f"{title}. {detail}", minutes


def classify_run(
    *,
    ok: bool,
    cli_outcome: str,
    output: str,
    write_run: bool,
    has_changes: Optional[bool],
    error_text: str = "",
    stderr: str = "",
    observed_at: Optional[datetime] = None,
    check_run: bool = False,
    check_dirty: bool = False,
    check_commit_missing: bool = False,
    worker_unreachable: bool = False,
    timeout_sec: Optional[int] = None,
) -> Dict[str, Any]:
    """Status eines Laufs samt Begründung.

    `write_run`: Umsetzung im Worktree (soll Dateien ändern).
    `has_changes`: Änderungen im Worktree, None = nicht ermittelbar.
    `error_text`: Fehlertext eines fehlgeschlagenen Laufs (für die Erkennung erschöpfter Kontingente).
    Rückgabe: status, cli_outcome, usable (Ergebnis auswertbar), title, detail und bei Kontingent quota_reset_at.
    """
    outcome = cli_outcome or ("OK" if ok else "FEHLER")
    has_output = bool((output or "").strip())
    # Der Fall `agy -p`: Ergebnis ausgegeben, Prozess beendet sich nicht.
    hung_after_work = outcome == "HING" and has_output
    usable = ok or hung_after_work
    hung_note = "Die CLI hat ihr Ergebnis ausgegeben, sich aber nicht beendet; der Worker hat sie beendet."

    def result(status: str, title: str = "", detail: str = "", new_outcome: str = "") -> Dict[str, Any]:
        return {
            "status": status, "cli_outcome": new_outcome or outcome,
            "usable": usable and status not in ("FAILED", "CANCELLED"),
            "title": title, "detail": detail,
        }

    if worker_unreachable:
        # Änderungen können noch von einem laufenden Job stammen.
        return result("FAILED", new_outcome="UNTERBROCHEN")

    if outcome == "ABGEBROCHEN":
        return result(
            "CANCELLED",
            "Lauf abgebrochen",
            "Der KI-Lauf wurde abgebrochen. Worktree und Task-Status bleiben unverändert.",
            "ABGEBROCHEN",
        )

    quota_texts = []
    if not usable and outcome == "FEHLER":
        tails = ((text or "")[-QUOTA_SCAN_CHARS:] for text in (error_text, stderr, output))
        quota_texts = [tail for tail in tails if is_quota_error(tail)]
    if quota_texts:
        reset_hint = ""
        reset_at = None
        for text in quota_texts:
            reset_hint = reset_hint or quota_reset_hint(text)
            reset_at = quota_reset_at(text, observed_at) if observed_at else None
            if reset_at:
                reset_hint = quota_reset_hint(text)
                break
        changes = " Im Worktree liegen bereits Änderungen; sie bleiben erhalten." if has_changes else ""
        return {**result(
            "WARNING",
            "Kontingentpause",
            "Das Kontingent des gewählten Worker-Profils ist erschöpft"
            + (f" ({reset_hint})" if reset_hint else "")
            + ". Der Lauf wechselt nicht auf ein anderes Profil. Task, Worktree und Basis bleiben, wie sie sind;"
            " „Erneut versuchen“ startet denselben Auftrag noch einmal." + changes,
            "KONTINGENT",
        ), "quota_reset_at": reset_at}

    if check_run and check_dirty:
        return result(
            "FAILED",
            "Zwischenfall: Prüfaufgabe hat Dateien geändert",
            "Im lesenden Prüf-Checkout wurden versionierte oder unignorierte Dateien verändert. "
            "Der Checkout wurde verworfen; bitte den Zwischenfall prüfen.",
            "ZWISCHENFALL",
        )

    if check_run and check_commit_missing and usable:
        return result(
            "FAILED",
            "Geprüfter Stand unbekannt",
            "Der Worker hat nicht gemeldet, welchen Commit er geprüft hat. Das Ergebnis zählt deshalb nicht. "
            "Bitte den Worker aktualisieren und die Prüfung neu starten.",
            "FEHLER",
        )

    if outcome == "ZEITLIMIT":
        status, title, detail = _timeout_verdict(
            write_run=write_run,
            has_changes=has_changes,
            timeout_sec=timeout_sec,
        )
        return {
            "status": status,
            "cli_outcome": "ZEITLIMIT",
            "usable": False,
            "title": title,
            "detail": detail,
        }

    if not write_run or has_changes is None:
        if usable:
            if check_run:
                from apps.ai_assistant.check_tasks import detect_blocked_check_report

                blocked = detect_blocked_check_report(output)
                if blocked:
                    return result(
                        "WARNING",
                        "Prüfaufgabe nicht erfüllt (BLOCKED)",
                        blocked,
                        "BLOCKIERT",
                    )
            return result("SUCCESS", "CLI hing nach getaner Arbeit" if hung_after_work else "", hung_note if hung_after_work else "")
        return result("FAILED")

    if outcome in UNCLEAN_OUTCOMES and not hung_after_work:
        if has_changes:
            return result(
                "WARNING",
                "Ergebnis vorhanden, CLI nicht sauber beendet",
                "Im Worktree liegen Änderungen. Bitte den Diff prüfen; ein Abschlusslauf auf demselben Stand kann den Rest erledigen.",
            )
        return result("FAILED")

    if not usable:
        return result(
            "FAILED",
            "Im Worktree liegen Änderungen" if has_changes else "",
            "Der Lauf ist fehlgeschlagen, hat aber Dateien geändert. Bitte den Diff prüfen." if has_changes else "",
        )

    if not has_changes:
        if _NO_WRITE_RE.search(output or ""):
            return result(
                "FAILED",
                "Keine Schreibrechte im Worktree",
                "Die CLI meldet, dass sie nicht schreiben durfte, und im Worktree ist nichts geändert.",
                "KEINE_SCHREIBRECHTE",
            )
        return result(
            "WARNING",
            "Keine Änderung im Worktree",
            "Die CLI ist ohne Fehler zu Ende gelaufen, hat aber keine Datei geändert.",
        )
    return result("SUCCESS", "CLI hing nach getaner Arbeit" if hung_after_work else "", hung_note if hung_after_work else "")
