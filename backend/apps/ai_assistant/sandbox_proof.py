"""Testfehler, die nur an der Sandbox des KI-Laufs liegen (gesperrte Sockets).

Die KI darf solche Tests als env-limited melden. Anerkannt wird das nur, wenn der Worker es am Protokoll des Laufs belegt
hat (`sandbox_limited_tests` im Worker-Agenten): der Test bestand schon auf der Basis, der Task hat ihn nicht geändert, und
er scheiterte allein beim Öffnen eines Sockets. Ohne Beleg oder bei abweichender Anzahl gilt der Fehler wie bisher.
Dasselbe gilt für Tests, die sich ohne Sockets selbst übersprangen und die der Worker als solche belegt hat
(`sandbox_skipped_tests`), sofern der Lauf keinen Fehler meldet.
Ein Nachweis für den Merge ist das nie: Den liefert die CI bzw. der Prüflauf, wo diese Tests wirklich laufen.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence

MAX_TESTS = 200
MAX_EVIDENCE_CHARS = 300  # Länge, auf die `extract_test_evidence` kürzt
_NAME_RE = re.compile(r"[\w.:<>]{3,300}")
_COUNT_RE = re.compile(r"\b(\d+)[ \t]+(?:failed|errors?)\b", re.I)
_ENV_RE = re.compile(r"\benv-limited[ \t]*=[ \t]*(\d+|unknown)(?:[ \t]*\(([^)]*)\))?", re.I)
_SKIPPED_COUNT_RE = re.compile(r"\b(\d+)[ \t]+skipped\b|\bskipped[ \t]*=[ \t]*(\d+)", re.I)
# Alles, was eine anerkannte Zeile enthalten darf (siehe _only_proven_skips)
_SKIP_LINE_RE = re.compile(
    r"^\s*TW_TESTS\b"
    # Auch die Begründung darf nur bekannte Wörter enthalten, sonst ließe sich dort ein Fehler verstecken
    r"|\benv-limited=\d+[ \t]*\((?=[^()]*\bsocket)"
    r"(?:(?:sandbox|sockets?|socket-tests?|lokale|gesperrte?|in|skipped|enthalten|übersprungen)\b[ \t:,;]*)+\)"
    r"|\bRan[ \t]+\d+[ \t]+tests?[ \t]+in[ \t]+[\d.]+s,?[ \t]+OK(?:[ \t]*\(skipped=\d+\))?"
    r"|(?<![\d.])(?:\d+[ \t]+(?:passed|skipped)|0[ \t]+(?:failed|errors?))\b"
    r"|[,;][ \t]*",
    re.I,
)
_SANDBOX_REASON_RE = re.compile(r"sandbox|socket|server|netz|permission|permitted|port\b", re.I)
_DENIED_RE = re.compile(r"operation not permitted|permissionerror|permissiondenied", re.I)
_SKIP_RE = re.compile(r"[üu]berspr(?:ungen|ang(?:en)?|ingen)|\bskip", re.I)
_CHANGE_RE = re.compile(
    r"\bge[äa]ndert|\bangepasst|\bentfernt|\bdeaktiviert|\bersetzt|\berg[äa]nzt|\beingebaut|\bhinzugef|\bfehlgeschlagen|\bgescheitert",
    re.I,
)
_TEST_NAME_RE = re.compile(r"\b(?:[\w]+(?:\.|::))*test\w*", re.I)


def clean_names(raw: Any) -> List[str]:
    """Testnamen aus der Worker-Antwort, nur wohlgeformte Einträge."""
    names = [n for n in (raw if isinstance(raw, list) else []) if isinstance(n, str) and _NAME_RE.fullmatch(n)]
    return list(dict.fromkeys(names))[:MAX_TESTS]


def proven_tests(execution) -> List[str]:
    return clean_names((getattr(execution, "resume_context", None) or {}).get("sandbox_limited"))


def skipped_tests(execution) -> List[str]:
    return clean_names((getattr(execution, "resume_context", None) or {}).get("sandbox_skipped"))


def _claims(evidence: str) -> tuple[int, int | None]:
    """(gemeldete Fehler, mit der Sandbox begründete env-limited; None = Anzahl unbekannt)."""
    errors = sum(int(n) for n in _COUNT_RE.findall(evidence))
    limited = 0
    for count, reason in _ENV_RE.findall(evidence):
        if _SANDBOX_REASON_RE.search(reason or ""):
            if not count.isdigit():
                return errors, None
            limited += int(count)
    return errors, limited


def _only_proven_skips(evidence: str, limited: int, skipped: List[str]) -> bool:
    """Meldet der Lauf ausdrücklich keinen Fehler und genau so viele Socket-Tests, wie der Worker als übersprungen belegt?

    Die Zeile darf nur aus bekannten Zählern bestehen. Jeder Zusatz kann ein Fehler in anderen Worten sein, dann hält der Lauf.
    """
    from apps.ai_assistant.run_outcome import is_failed_test_evidence

    if is_failed_test_evidence(evidence) or limited != len(skipped) or len(evidence) >= MAX_EVIDENCE_CHARS:  # abgeschnitten: Der Rest ist unbekannt
        return False
    counts = [int(a or b) for a, b in _SKIPPED_COUNT_RE.findall(evidence)]
    zeros = all(re.search(rf"\b0[ \t]+{word}\b", evidence, re.I) for word in ("failed", "errors?"))
    if not zeros or max(counts, default=0) < limited:
        return False
    return not _SKIP_LINE_RE.sub("", evidence).strip(" \t.,;:–-")


def sandbox_verdict(evidence: str, proven: List[str], skipped: Sequence[str] = ()) -> str:
    """Wertet die gemeldeten Sandbox-Tests aus.

    "" = Sandbox spielt keine Rolle, "proven" = alle gemeldeten Fehler sind belegt, "skipped" = kein Fehler, und genau die
    belegten Tests übersprangen sich, "unproven" = behauptet, nicht belegt.
    """
    if not re.match(r"\s*TW_TESTS\b", evidence or "", re.I):
        return ""
    errors, limited = _claims(evidence)
    if limited is None:
        return "unproven"
    from apps.ai_assistant.run_outcome import is_failed_test_evidence

    # Was außer diesen Zählern noch auf Fehler deutet (z. B. „failures=1“ oder „1241/1243“), ist nicht belegt
    rest = _ENV_RE.sub("", _COUNT_RE.sub("", evidence))
    if errors + limited and errors + limited == len(proven) and not is_failed_test_evidence(rest):
        return "proven"
    if limited and not errors and not proven and _only_proven_skips(evidence, limited, list(skipped)):
        return "skipped"
    return "unproven" if limited else ""


def _short(name: str) -> str:
    return re.split(r"\.|::", name)[-1]


def is_proven_incident(item: Dict[str, str], proven: List[str], complete: bool = False) -> bool:
    """Beschreibt der gemeldete Zwischenfall ausschließlich belegte Sandbox-Fehler?

    `complete`: Alle gemeldeten Testfehler des Laufs sind belegt. Dann darf der Bericht viele Tests zusammenfassen
    („43 Tests in cli.rs“), sonst muss er mindestens einen belegten Test mit Namen nennen. Nennt er einen anderen, zählt
    der Zwischenfall wie bisher.
    """
    if not proven:
        return False
    text = " ".join(str(item.get(field) or "") for field in ("what", "affected", "assessment"))
    if not _DENIED_RE.search(text):
        return False
    short = {_short(name) for name in proven}
    named = {_short(name) for name in _TEST_NAME_RE.findall(text) if re.search(r"test_\w", name, re.I)}
    named |= {name for name in short if re.search(rf"\b{re.escape(name)}\b", text)}
    return named <= short and (bool(named) or complete)


def is_proven_skip(item: Dict[str, str], skipped: List[str]) -> bool:
    """Meldet der Zwischenfall nur Tests, die sich ohne Sockets selbst überspringen?

    `skipped` belegt der Worker: Test, Skip-Bedingung und ihr Hilfsmodul sind gegenüber der Basis unverändert. Jeder Test muss
    mit Namen genannt sein. Berichtet der Punkt auch von einer Änderung, zählt er wie bisher.
    """
    text = " ".join(str(item.get(field) or "") for field in ("what", "affected", "assessment"))
    # Ohne Testnamen: „test_server“ ist keine Begründung
    reason = without_test_names(text, skipped)
    if not skipped or not _SKIP_RE.search(reason) or not _SANDBOX_REASON_RE.search(reason) or _CHANGE_RE.search(reason):
        return False
    named = {_short(name) for name in _TEST_NAME_RE.findall(text) if re.search(r"test_\w", name, re.I)}
    return bool(named) and named <= {_short(name) for name in skipped}


def without_test_names(text: str, proven: List[str]) -> str:
    """Entfernt Verweise auf belegte Tests: Namen, Module und Dateilinks enthalten oft Wörter, die sonst als Risiko zählen."""
    text = re.sub(r"\]\([^)\s]*\)", "]", text)
    for name in {_short(full) for full in proven}:
        text = re.sub(rf"[\w.:]*\b{re.escape(name)}\b", "", text)
    for module in {full.rpartition("::")[0] for full in proven} - {""}:
        text = re.sub(rf"\b{re.escape(module)}\b(?:::\*)?", "", text)
    return text
