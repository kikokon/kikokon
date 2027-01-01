"""
Aktualitäts-Check für KI-Umsetzungen.

Task-Beschreibungen werden oft lange vor der Umsetzung ausgearbeitet. Wurden inzwischen andere
Tasks nach main gemergt, kann die Beschreibung dem aktuellen Code widersprechen – oder die
Anforderung ist schon umgesetzt (Duplikat-Task). Die KI soll dann nicht raten:

- kleine Abweichungen am Code ausrichten und dokumentieren,
- echte Widersprüche mit ``NEEDS_REDESIGN:`` melden → Task zurück in die Schärfung,
- bereits vollständig vorhandene Anforderungen mit ``ALREADY_DONE:`` melden → Task zur Prüfung
  (Review), damit ein Mensch ihn als Duplikat schließen kann.

In beiden Fällen ändert die KI nichts; die Begründung erscheint als KI-Rückfrage im Posteingang
(Human-in-the-Loop).
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

from django.utils import timezone

REDESIGN_MARKER = "NEEDS_REDESIGN:"
ALREADY_DONE_MARKER = "ALREADY_DONE:"
STOP_MARKERS = (REDESIGN_MARKER, ALREADY_DONE_MARKER)
FRESHNESS_HEADER = "Aktualitäts-Check (vor der Umsetzung):"

FRESHNESS_INSTRUCTION = (
    f"{FRESHNESS_HEADER}\n"
    "Die Task-Beschreibung wurde eventuell vor Änderungen an main ausgearbeitet. Vergleiche sie zuerst "
    "mit dem aktuellen Code in diesem Arbeitsverzeichnis.\n"
    "- Kleine Abweichungen (z. B. Datei/Funktion umbenannt, Teil bereits vorhanden): am aktuellen Code "
    "ausrichten und am Ende unter der Überschrift „Abweichungen von der Beschreibung“ auflisten.\n"
    "- Anforderung ist bereits vollständig umgesetzt (z. B. Duplikat eines anderen Tasks): NICHTS ändern, "
    "nichts committen und die Antwort mit einer eigenen Zeile beenden, die mit "
    f"„{ALREADY_DONE_MARKER}“ beginnt, gefolgt davon, wo und wie es bereits umgesetzt ist "
    "(Dateien, Funktionen, ggf. Task/Commit).\n"
    "- Echte Widersprüche (Anforderung ergibt mit dem aktuellen Code keinen Sinn mehr, widerspricht "
    "bereits umgesetztem Verhalten oder ist nicht mehr eindeutig): NICHTS ändern, nichts committen und "
    f"die Antwort mit einer eigenen Zeile beenden, die mit „{REDESIGN_MARKER}“ beginnt, gefolgt von "
    "den konkreten Widersprüchen und einer Empfehlung, wie der Task neu geschärft werden sollte."
)

# Marker am Zeilenanfang, optional mit Markdown-Hervorhebung (**NEEDS_REDESIGN:** …)
_MARKER_RE = re.compile(
    r"^[ \t>*_`#-]*(NEEDS_REDESIGN|ALREADY_DONE)[*_`]*:[*_`]*[ \t]*(.*?)(?=^[ \t>*_`#-]*(?:NEEDS_REDESIGN|ALREADY_DONE)[*_`]*:|\Z)",
    re.MULTILINE | re.DOTALL,
)

_DEFAULT_REASON = {
    "NEEDS_REDESIGN": "Die KI meldet Widersprüche zwischen Task-Beschreibung und aktuellem Code.",
    "ALREADY_DONE": "Die KI meldet, dass die Anforderung im aktuellen Code bereits umgesetzt ist.",
}


def add_freshness_check(prompt: str) -> str:
    """Hängt den Aktualitäts-Check an den Umsetzungs-Prompt an (idempotent)."""
    if FRESHNESS_HEADER in (prompt or ""):
        return prompt
    return f"{prompt}\n\n{FRESHNESS_INSTRUCTION}"


def has_freshness_check(prompt: str) -> bool:
    return FRESHNESS_HEADER in (prompt or "")


def extract_stop_outcome(output: str) -> Optional[Tuple[str, str]]:
    """Liefert (Art, Begründung) für den letzten Stop-Marker oder None.

    Art ist ``NEEDS_REDESIGN`` oder ``ALREADY_DONE``.
    """
    if not output:
        return None
    matches = list(_MARKER_RE.finditer(output))
    if not matches:
        return None
    kind = matches[-1].group(1)
    reason = matches[-1].group(2).strip()
    return kind, reason or _DEFAULT_REASON[kind]


def extract_redesign_reason(output: str) -> Optional[str]:
    """Begründung hinter NEEDS_REDESIGN (None, wenn nicht vorhanden oder anderer Marker)."""
    outcome = extract_stop_outcome(output)
    return outcome[1] if outcome and outcome[0] == "NEEDS_REDESIGN" else None


def is_stop_summary(summary: str) -> bool:
    return (summary or "").startswith(STOP_MARKERS)


def apply_stop_outcome(task, run, kind: str, reason: str, output: str) -> None:
    """Lauf als WARNING markieren, Task umsetzen, KI-Rückfrage im Posteingang anlegen."""
    from apps.collaboration.models import Comment

    marker = f"{kind}:"
    if kind == "ALREADY_DONE":
        step_title = "Anforderung ist bereits umgesetzt – Task zur Prüfung (Duplikat?)"
        target_status = "REVIEW"
        question = (
            "Die Anforderung dieses Tasks ist im aktuellen Code bereits umgesetzt. Ich habe nichts geändert. "
            "Bitte prüfen: Kann der Task als Duplikat bzw. erledigt geschlossen werden?"
        )
    else:
        step_title = "Beschreibung passt nicht mehr zum Code – Task zurück in die Schärfung"
        target_status = "REFINEMENT"
        question = (
            "Die Task-Beschreibung passt nicht mehr zum aktuellen Code. Ich habe nichts geändert. "
            "Soll der Task neu geschärft werden?"
        )

    run.status = "WARNING"
    run.summary = f"{marker} {reason}\n\n---\n\n{output}"
    steps = list(run.steps or [])
    steps.append(
        {
            "step_index": len(steps) + 1,
            "type": kind,
            "title": step_title,
            "detail": reason[:500],
            "timestamp": timezone.now().isoformat(),
        }
    )
    run.steps = steps
    run.save()

    if task is None:
        return
    if task.status == "IN_PROGRESS":
        task.status = target_status
        task.save(update_fields=["status", "updated_at"])
    Comment.objects.create(
        task=task,
        author_name="KI-Umsetzung",
        is_ai_agent=True,
        agent_name="KI-Umsetzung",
        content=f"{question}\n\n{reason}",
    )


def apply_redesign(task, run, reason: str, output: str) -> None:
    apply_stop_outcome(task, run, "NEEDS_REDESIGN", reason, output)
