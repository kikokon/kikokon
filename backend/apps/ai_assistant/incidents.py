"""Zwischenfälle aus KI-Läufen (TW-507): erkennen, strukturiert speichern, bestätigen, als Folgetask übernehmen.

Quellen eines Zwischenfalls:
- `report`: der feste Abschnitt „## Zwischenfälle“ im Ergebnis des Laufs (Vorgabe für alle Worker-Profile).
- `guard`: Treffer der Befehls-Sperrliste des Schutzgeländers (TW-506), vom Worker-Agenten gemeldet.

Gespeichert werden nur gekürzte Felder; typische Zugangsdaten werden maskiert (keine kompletten Ausgaben).
Ein neuer, unbestätigter Zwischenfall hält den Automatiklauf an (Halt-Code INCIDENT), bis ein Mensch ihn als
„gesehen“ bestätigt. Folgetasks entstehen nur auf ausdrücklichen Klick (Human-in-the-Loop).
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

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
    "gewirkt hat oder vom Schutzgeländer gesperrt wurde."
)

# Überschrift „Zwischenfälle“ in leichten Abwandlungen: #/##/###, **fett**, Einzahl, „ae“, Doppelpunkt, Inline-Text
_HEADING_RE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s*)?(?:\*\*|__)?\s*zwischenf(?:ä|ae|a)ll(?:e)?\s*(?:\*\*|__)?\s*:?\s*(?:\*\*|__)?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
# Ende des Abschnitts: nächste Überschrift, fette Zeilenüberschrift, TW_TESTS, Codeblock, Trennlinie
_END_RE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s+\S|(?:\*\*|__)[^*_]+(?:\*\*|__)\s*:?\s*$|TW_TESTS\s*:|```|-{3,}\s*$|\*{3,}\s*$)",
    re.IGNORECASE,
)
_BULLET_RE = re.compile(r"^(?P<indent>\s*)(?:[-*•]|\d+[.)])\s+(?P<body>.*)$")
_LABELS = {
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


def parse_incident_section(output: str) -> List[Dict[str, str]]:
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
        starts_new = current is None or (top_level and (field in (None, "what") or current.get(field)))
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
        current[field] = f"{current.get(field, '')} {value}".strip()
        last_field = field
    result = []
    for item in items:
        entry = {"source": "report", **{k: _clean(item.get(k), FIELD_LIMITS[k]) for k in FIELDS}}
        if any(entry[k] for k in FIELDS):
            result.append(entry)
    return result[:MAX_INCIDENTS]


def guard_incidents(raw: Iterable[Any]) -> List[Dict[str, str]]:
    """Treffer der Befehls-Sperrliste (TW-506) im selben Format."""
    from apps.ai_assistant.worker_service import clean_incidents

    result = []
    for item in clean_incidents(list(raw or [])):
        result.append({
            "source": "guard",
            "what": _clean(item.get("reason") or "Befehl vom Schutzgeländer gesperrt", FIELD_LIMITS["what"]),
            "command": _clean(item.get("command"), FIELD_LIMITS["command"]),
            "affected": "",
            "assessment": "Gesperrt, nicht ausgeführt.",
            "kind": _clean(item.get("kind"), FIELD_LIMITS["kind"]),
            "rule": _clean(item.get("rule"), FIELD_LIMITS["rule"]),
        })
    return result


def collect_incidents(output: str, guard_raw: Iterable[Any] = ()) -> List[Dict[str, str]]:
    return (parse_incident_section(output) + guard_incidents(guard_raw))[:MAX_INCIDENTS]


def with_incident_report_rule(prompt: str) -> str:
    return prompt if INCIDENT_REPORT_RULE in (prompt or "") else f"{(prompt or '').rstrip()}\n\n{INCIDENT_REPORT_RULE}"


def has_open_incidents(run) -> bool:
    return bool(getattr(run, "incidents", None)) and getattr(run, "incidents_acknowledged_at", None) is None


def incident_lines(incidents: List[Dict[str, str]], limit: int = 5) -> List[str]:
    lines = []
    for item in incidents[:limit]:
        head = item.get("what") or "Zwischenfall"
        if item.get("source") == "guard":
            head = f"Gesperrt: {head}"
        parts = [head]
        if item.get("command"):
            parts.append(f"Befehl: {item['command']}")
        if item.get("affected"):
            parts.append(f"Betroffen: {item['affected']}")
        if item.get("assessment"):
            parts.append(f"Einschätzung: {item['assessment']}")
        lines.append(" · ".join(parts))
    if len(incidents) > limit:
        lines.append(f"… und {len(incidents) - limit} weitere")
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


def create_followup(run, title: str, description: str):
    """Legt den Folgetask an (To Do, gleiche Anwendung/Projekt, verknüpft mit dem Ursprungs-Task)."""
    from django.db import transaction

    from apps.ai_assistant.models import AgentExecutionRun
    from apps.tasks.models import Task, TaskLink

    source = run.task
    with transaction.atomic():
        task = _create_followup_task(Task, source, title, description)
        # Doppelklick oder zweites Fenster: nur der erste Folgetask bleibt
        if not AgentExecutionRun.objects.filter(pk=run.pk, incident_followup_task__isnull=True).update(
            incident_followup_task=task,
        ):
            transaction.set_rollback(True)
            return None
        if source is not None:
            TaskLink.objects.get_or_create(source_task=source, target_task=task, link_type="RELATES_TO")
    return task


def _create_followup_task(Task, source, title: str, description: str):
    return Task.objects.create(
        project=source.project if source else None,
        application=source.application if source else None,
        title=" ".join((title or "").split())[:200],
        description=(description or "").strip()[:20000],
        priority="HIGH",
        status="TODO",
        tags=[INCIDENT_TAG],
    )
