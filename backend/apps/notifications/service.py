"""Benachrichtigungen bei Halts (TW-412): Ereignisse schreiben und im Hintergrund versenden.

Regeln:
- ``emit`` schreibt nur Zeilen (Ereignis + Zustellungen) und plant den Versand per
  ``transaction.on_commit`` in einem Hintergrund-Thread. Nie wird im HTTP-Request versendet.
- Jeder Fehler in ``emit`` oder beim Versand wird gefangen und geloggt, nie an den Lauf weitergereicht.
- Kanäle melden sich über ``register_sender(typ)`` an (``send(channel, payload) -> None | raise``).
  ``SkipDelivery`` = bewusst nicht gesendet, ``PermanentFailure`` = sofort FAILED ohne Wiederholung,
  jede andere Exception = Wiederholung nach ``RETRY_DELAYS``.
- Keine Geheimnisse, Diffs oder Prompts in Nutzlast und Logs.
"""
from __future__ import annotations

import logging
import re
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, Optional

from django.db import close_old_connections, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

PAYLOAD_VERSION = 1
TEXT_MAX = 300
ERROR_MAX = 500
DEDUPE_WINDOW = timedelta(minutes=10)
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=15))
MAX_ATTEMPTS = 5
# Solange ein Versuch läuft, ist die Zustellung für andere Prozesse/Threads gesperrt
SEND_LEASE = timedelta(minutes=2)

# ---------------------------------------------------------------------------
# Gruppen der Halt-Codes (zentrale Tabelle; unbekannte Codes = fehler)
# ---------------------------------------------------------------------------

_GROUP_CODES = {
    "entscheidung": (
        "MERGE_READY", "OVERLAP_DECISION", "QUESTION", "RELEASE_REQUIRED", "TASK_CONFLICT", "START_BLOCKED",
        "MERGE_BLOCKED", "MERGE", "TARGET_REACHED", "TARGET_REMOVED", "CONFLICT",
        "BRANCH_DIVERGED", "REWORK_UNCLEAR",
    ),
    "fehler": (
        "CI_FAILED", "BUILD_FAILED", "BUILD_MISSING", "BUILD_UNVERIFIABLE", "VERIFY_FAILED", "VERIFY_PROFILE",
        "RUN_FAILED", "RUN_MISSING", "RUN_WARNING", "PUBLISH_FAILED", "NO_CHANGES", "PR_CLOSED", "FORGEJO",
        "WORKER", "PROFILE", "ERROR", "INCIDENT",
    ),
    "kontingent": ("QUOTA",),
}
CODE_GROUPS: Dict[str, str] = {code: group for group, codes in _GROUP_CODES.items() for code in codes}
# Vom Menschen selbst ausgelöst: nie melden
SILENT_CODES = frozenset({"PAUSED", "PAUSE_REQUESTED"})
DEFAULT_GROUP = "fehler"
OPEN_ARTS = ("halt", "frage")


def group_for(code: str) -> Optional[str]:
    """Gruppe eines Halt-Codes; None = nie melden."""
    code = (code or "").strip().upper()
    if code in SILENT_CODES:
        return None
    return CODE_GROUPS.get(code, DEFAULT_GROUP)


# ---------------------------------------------------------------------------
# Kanal-Registry
# ---------------------------------------------------------------------------

Sender = Callable[[Any, Dict[str, Any]], None]


class SkipDelivery(Exception):
    """Vom Versender geworfen, wenn der Kanal dieses Ereignis bewusst nicht sendet (Status SKIPPED, kein Fehler)."""


class PermanentFailure(Exception):
    """Vom Versender geworfen, wenn eine Wiederholung nichts ändert (z. B. HTTP 4xx, Ziel nicht erlaubt).

    Die Zustellung wird sofort FAILED, ohne weitere Versuche.
    """


SENDERS: Dict[str, Sender] = {}


def register_sender(typ: str) -> Callable[[Sender], Sender]:
    """Dekorator für Kanal-Versender: ``@register_sender("MQTT") def send(channel, payload): ...``."""
    def deco(fn: Sender) -> Sender:
        SENDERS[typ] = fn
        return fn
    return deco


# ---------------------------------------------------------------------------
# Hintergrund
# ---------------------------------------------------------------------------

def run_in_background(fn: Callable, *args) -> None:
    """Startet fn als Daemon-Thread nach dem Commit der laufenden Transaktion (in Tests gepatcht)."""
    transaction.on_commit(lambda: threading.Thread(target=_guarded, args=(fn, *args), daemon=True).start())


def _guarded(fn: Callable, *args) -> None:
    try:
        fn(*args)
    except Exception:
        logger.exception("Versand der Benachrichtigungen fehlgeschlagen")
    finally:
        close_old_connections()


def _settings():
    from apps.system_settings.models import SystemSettings

    return SystemSettings.get_solo()


# ---------------------------------------------------------------------------
# Läufe beschreiben (ohne Diffs, Prompts oder Geheimnisse)
# ---------------------------------------------------------------------------

def _lauf_typ(run) -> str:
    from apps.ai_assistant.models import AutomationRun, ConceptAutomationRun, Maintenance, ReleaseAutomationRun

    if isinstance(run, AutomationRun):
        return "task"
    if isinstance(run, ReleaseAutomationRun):
        return "release"
    if isinstance(run, ConceptAutomationRun):
        return "konzept"
    if isinstance(run, Maintenance):
        return "wartung"
    raise TypeError(f"Unbekannter Lauf: {type(run).__name__}")


def _task_label(task) -> str:
    return (getattr(task, "task_key", "") or (task.title or "")[:60]) if task is not None else ""


def _action_labels(lauf_typ: str) -> Dict[str, str]:
    try:
        if lauf_typ == "release":
            from apps.ai_assistant.release_automation import ACTION_LABELS
        elif lauf_typ == "konzept":
            from apps.ai_assistant.concept_automation import ACTION_LABELS
        elif lauf_typ == "wartung":
            return {"end": "Wartung beenden"}
        else:
            from apps.ai_assistant.automation import ACTION_LABELS
        return dict(ACTION_LABELS)
    except Exception:
        return {}


def _describe(run, lauf_typ: str) -> Dict[str, Any]:
    task = release = project = None
    subject = ""
    path = "/"
    if lauf_typ == "task":
        task = run.task
        project = getattr(task, "project", None)
        subject = _task_label(task)
        path = f"/tasks?task={task.pk}"
    elif lauf_typ == "release":
        release = run.release
        task = run.current_task
        project = release.project
        subject = f"Release {release.version}"
        path = "/projects"
    elif lauf_typ == "wartung":
        subject = "Wartung"
    else:
        thread = run.thread
        task = run.current_task
        project = thread.project
        subject = f"Konzept {getattr(thread, 'thread_key', '') or (thread.title or '')[:60]}".strip()
        path = "/projects"
    return {
        "task": {"key": getattr(task, "task_key", "") or "", "titel": (task.title or "")[:200]} if task else None,
        "release": release.version if release is not None else None,
        "projekt": getattr(project, "name", "") or "",
        "subject": subject,
        "path": path,
    }


_SECRET_PATTERNS = (
    (re.compile(r"(://)[^/@\s:]+:[^/@\s]+@"), r"\1***@"),
    (re.compile(r"(?i)\b(token|password|passwort|secret|api[_-]?key|authorization)\b(\s*[=:]\s*)\S+"), r"\1\2***"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***"),
)


def redact(text: str, *secrets: str) -> str:
    """Entfernt bekannte Geheimnisse und typische Zugangsdaten-Muster aus einem Text."""
    out = str(text or "")
    for secret in secrets:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "***")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _shorten(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _title(art: str, subject: str, code: str, aktionen: Iterable[str], labels: Dict[str, str], ausgang: str) -> str:
    if art == "frage":
        return f"{subject} hat eine Rückfrage"
    if art == "fertig":
        return f"{subject} ist abgeschlossen"
    if art == "halt_ende":
        return f"{subject}: Halt {ausgang or 'beendet'}"
    first = next((a for a in aktionen if a != "cancel"), "")
    if first and labels.get(first):
        return f"{subject} wartet auf „{labels[first]}“"
    return f"{subject} hält an ({code})"


# ---------------------------------------------------------------------------
# Ereignisse
# ---------------------------------------------------------------------------

def emit(
    art: str,
    run,
    *,
    code: str = "",
    text: str = "",
    aktionen: Iterable[str] = (),
    gruppe: Optional[str] = None,
    ausgang: str = "",
):
    """Schreibt ein Ereignis samt Zustellungen und plant den Versand. Wirft nie; None = nichts gemeldet."""
    try:
        return _emit(art, run, code=code, text=text, aktionen=list(aktionen or []), gruppe=gruppe, ausgang=ausgang)
    except Exception:
        logger.exception("Benachrichtigung (%s %s) konnte nicht angelegt werden", art, code)
        return None


def _emit(art, run, *, code, text, aktionen, gruppe, ausgang):
    from .models import NotificationEvent

    settings_obj = _settings()
    if not settings_obj.notify_enabled:
        return None
    code = (code or "").strip().upper()
    if gruppe is None:
        gruppe = group_for(code)
    if gruppe is None:
        return None
    lauf_typ = _lauf_typ(run)
    lauf_id = run.pk
    now = timezone.now()
    dedupe_key = f"{lauf_typ}:{lauf_id}:{code}" if art in OPEN_ARTS else f"{lauf_typ}:{lauf_id}:{art}:{code}"
    if art in OPEN_ARTS:
        last = (
            NotificationEvent.objects.filter(
                lauf_typ=lauf_typ, lauf_id=lauf_id, created_at__gte=now - DEDUPE_WINDOW
            )
            .order_by("-created_at").only("art", "dedupe_key").first()
        )
        if last and last.art in OPEN_ARTS and last.dedupe_key == dedupe_key:
            return None

    info = _describe(run, lauf_typ)
    base = (settings_obj.notify_base_url or "").strip().rstrip("/")
    event_id = uuid.uuid4()
    payload = {
        "v": PAYLOAD_VERSION,
        "id": str(event_id),
        "art": art,
        "gruppe": gruppe,
        "code": code,
        "lauf": {"typ": lauf_typ, "id": str(lauf_id)},
        "task": info["task"],
        "release": info["release"],
        "projekt": info["projekt"],
        "titel": _shorten(_title(art, info["subject"], code, aktionen, _action_labels(lauf_typ), ausgang), 200),
        "text": _shorten(redact(text), TEXT_MAX),
        "aktionen": [a for a in aktionen if isinstance(a, str)],
        "link": f"{base}{info['path']}",
        "zeit": timezone.localtime(now).isoformat(),
        "instanz": (settings_obj.notify_instance_name or "").strip() or getattr(settings_obj, "brand_product_name", ""),
    }
    with transaction.atomic():
        event = NotificationEvent.objects.create(
            id=event_id, art=art, gruppe=gruppe, code=code, lauf_typ=lauf_typ, lauf_id=lauf_id,
            payload=payload, dedupe_key=dedupe_key,
        )
        planned = _plan_deliveries(event, now)
    if planned:
        run_in_background(deliver_due, event.id)
    return event


def halt_ended(run, ausgang: str = "fortgesetzt") -> None:
    """Meldet das Ende eines gemeldeten Halts (fortgesetzt, abgebrochen, erledigt). Wirft nie.

    Gemeldet wird nur, wenn das letzte Ereignis dieses Laufs ein Halt oder eine Rückfrage ist; so
    erzeugen nie gemeldete Halts (PAUSED, gespiegelte Halts) auch kein Ende-Ereignis.
    """
    try:
        from .models import NotificationEvent

        if not _settings().notify_enabled:
            return
        last = (
            NotificationEvent.objects.filter(lauf_typ=_lauf_typ(run), lauf_id=run.pk)
            .order_by("-created_at").only("art", "code", "gruppe").first()
        )
        if last is None or last.art not in OPEN_ARTS:
            return
        emit("halt_ende", run, code=last.code, gruppe=last.gruppe, ausgang=ausgang)
    except Exception:
        logger.exception("Ende des Halts konnte nicht gemeldet werden")


def question_created(question) -> None:
    """Neue Rückfrage der KI (art=frage). Lauf = offener Task-Automatiklauf, sonst der KI-Lauf selbst."""
    try:
        from apps.ai_assistant.models import AutomationRun

        run = AutomationRun.objects.filter(task_id=question.task_id, state__in=AutomationRun.OPEN_STATES).first()
        if run is None:
            run = AutomationRun(id=question.execution_run_id or question.pk, task=question.task)
        emit("frage", run, code="QUESTION", text=question.question, aktionen=["answer"], gruppe="entscheidung")
    except Exception:
        logger.exception("Rückfrage konnte nicht gemeldet werden")


# ---------------------------------------------------------------------------
# Zustellungen planen
# ---------------------------------------------------------------------------

def _in_quiet(channel, local_now: datetime) -> bool:
    start, end = channel.ruhezeit_von, channel.ruhezeit_bis
    if start is None or end is None or start == end:
        return False
    t = local_now.time()
    if start < end:
        return start <= t < end
    return t >= start or t < end


def quiet_end(channel, now: datetime) -> datetime:
    """Nächster Zeitpunkt „Ende der Ruhezeit“ in TIME_ZONE, als aware datetime."""
    local = timezone.localtime(now)
    candidate = local.replace(hour=channel.ruhezeit_bis.hour, minute=channel.ruhezeit_bis.minute, second=0, microsecond=0)
    if candidate <= local:
        candidate = candidate + timedelta(days=1)  # Wanduhr-Arithmetik in der Zone (Sommer-/Winterzeit)
    return candidate


def _plan_deliveries(event, now: datetime) -> int:
    """Je aktivem Kanal mit passender Gruppe eine Zustellung. Rückgabe: sofort fällige Zustellungen."""
    from .models import NotificationChannel, NotificationDelivery

    local_now = timezone.localtime(now)
    due = 0
    for channel in NotificationChannel.objects.filter(aktiv=True):
        groups = channel.gruppen if isinstance(channel.gruppen, list) else []
        if event.gruppe not in groups:
            continue
        status, next_try, note = "PENDING", now, ""
        if _in_quiet(channel, local_now):
            if channel.ruhezeit_modus == "morgens_sammeln":
                next_try = quiet_end(channel, now)
            else:
                status, next_try, note = "SKIPPED", None, "In der Ruhezeit verworfen."
        NotificationDelivery.objects.create(
            event=event, channel=channel, status=status, next_try_at=next_try, letzter_fehler=note,
        )
        if status == "PENDING" and next_try <= now:
            due += 1
    return due


# ---------------------------------------------------------------------------
# Versand
# ---------------------------------------------------------------------------

def deliver_due(event_id=None, now: Optional[datetime] = None) -> int:
    """Versendet alle fälligen Zustellungen (optional nur eines Ereignisses). Rückgabe: erfolgreich gesendet."""
    from .models import NotificationDelivery

    now = now or timezone.now()
    qs = NotificationDelivery.objects.filter(status="PENDING", next_try_at__lte=now)
    if event_id is not None:
        qs = qs.filter(event_id=event_id)
    sent = 0
    for delivery_id in list(qs.order_by("next_try_at").values_list("id", flat=True)[:200]):
        try:
            sent += 1 if _deliver_one(delivery_id, now) else 0
        except Exception:
            logger.exception("Zustellung %s konnte nicht verarbeitet werden", delivery_id)
    return sent


def _deliver_one(delivery_id, now: datetime) -> bool:
    from .models import NotificationDelivery

    delivery = NotificationDelivery.objects.select_related("event", "channel").filter(pk=delivery_id).first()
    if delivery is None or delivery.status != "PENDING" or (delivery.next_try_at and delivery.next_try_at > now):
        return False
    # Nur ein Thread/Prozess versendet: gesperrt wird nur, wenn der Stand noch unverändert ist.
    claimed = NotificationDelivery.objects.filter(
        pk=delivery.pk, status="PENDING", versuche=delivery.versuche, next_try_at=delivery.next_try_at,
    ).update(next_try_at=now + SEND_LEASE)
    if not claimed:
        return False
    channel = delivery.channel
    if not channel.aktiv:
        NotificationDelivery.objects.filter(pk=delivery.pk).update(
            status="SKIPPED", next_try_at=None, letzter_fehler="Kanal ist deaktiviert.",
        )
        return False
    sender = SENDERS.get(channel.typ)
    if sender is None:
        NotificationDelivery.objects.filter(pk=delivery.pk).update(
            status="SKIPPED", next_try_at=None, letzter_fehler=f"Kanaltyp {channel.typ} ist noch nicht verfügbar.",
        )
        return False
    attempts = delivery.versuche + 1
    try:
        sender(channel, dict(delivery.event.payload or {}))
    except SkipDelivery as exc:
        NotificationDelivery.objects.filter(pk=delivery.pk).update(
            status="SKIPPED", next_try_at=None, letzter_fehler=_shorten(str(exc), ERROR_MAX),
        )
        return False
    except Exception as exc:
        secret = ""
        try:
            secret = channel.get_geheimnis()
        except Exception:
            pass
        error = _shorten(redact(f"{type(exc).__name__}: {exc}", secret), ERROR_MAX)
        if attempts >= MAX_ATTEMPTS or isinstance(exc, PermanentFailure):
            updates = {"status": "FAILED", "next_try_at": None}
        else:
            updates = {"next_try_at": timezone.now() + RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]}
        NotificationDelivery.objects.filter(pk=delivery.pk).update(versuche=attempts, letzter_fehler=error, **updates)
        logger.warning(
            "Benachrichtigung über Kanal %s (%s) fehlgeschlagen (Versuch %s/%s): %s",
            channel.name, channel.typ, attempts, MAX_ATTEMPTS, error,
        )
        return False
    NotificationDelivery.objects.filter(pk=delivery.pk).update(
        status="SENT", versuche=attempts, sent_at=timezone.now(), next_try_at=None, letzter_fehler="",
    )
    return True


_tick_lock = threading.Lock()


def _tick_run() -> None:
    try:
        deliver_due()
    finally:
        _tick_lock.release()


def tick() -> bool:
    """Watchdog: liegengebliebene und fällige Zustellungen (auch nach Neustart) im eigenen Thread versenden.

    Ein langsamer Kanal hält so den Watchdog der Automatikläufe nie auf. True = Versand gestartet.
    """
    from .models import NotificationDelivery

    if not NotificationDelivery.objects.filter(status="PENDING", next_try_at__lte=timezone.now()).exists():
        return False
    if not _tick_lock.acquire(blocking=False):
        return False  # der vorige Durchgang läuft noch
    try:
        threading.Thread(target=_guarded, args=(_tick_run,), name="notifications-tick", daemon=True).start()
    except Exception:
        _tick_lock.release()
        raise
    return True


# ---------------------------------------------------------------------------
# Testnachricht (Testknopf der Oberfläche, TW-413)
# ---------------------------------------------------------------------------

def test_payload() -> Dict[str, Any]:
    """Nutzlast einer Testnachricht (art=test, gruppe=info) im gleichen Format wie echte Ereignisse."""
    settings_obj = _settings()
    instanz = (settings_obj.notify_instance_name or "").strip() or getattr(settings_obj, "brand_product_name", "")
    base = (settings_obj.notify_base_url or "").strip().rstrip("/")
    return {
        "v": PAYLOAD_VERSION,
        "id": str(uuid.uuid4()),
        "art": "test",
        "gruppe": "info",
        "code": "TEST",
        "lauf": None,
        "task": None,
        "release": None,
        "projekt": "",
        "titel": "Testnachricht",
        "text": f"Testnachricht von {instanz}." if instanz else "Testnachricht.",
        "aktionen": [],
        "link": f"{base}/settings",
        "zeit": timezone.localtime(timezone.now()).isoformat(),
        "instanz": instanz,
    }


def send_test(channel) -> tuple:
    """Sendet sofort eine Testnachricht über den Kanal. Rückgabe ``(ok, fehlertext)``, wirft nie.

    Läuft synchron (bis zum Zeitlimit des Kanals); ein Endpunkt ruft es daher nur im Hintergrund auf.
    Der Fehlertext enthält weder Passwort noch Token.
    """
    secret = ""
    try:
        secret = channel.get_geheimnis()
    except Exception:
        pass
    try:
        sender = SENDERS.get(channel.typ)
        if sender is None:
            return False, f"Kanaltyp {channel.typ} ist noch nicht verfügbar."
        sender(channel, test_payload())
    except Exception as exc:
        error = _shorten(redact(f"{type(exc).__name__}: {exc}", secret), ERROR_MAX)
        logger.warning("Testnachricht über Kanal %s (%s) fehlgeschlagen: %s", channel.name, channel.typ, error)
        return False, error
    return True, ""
