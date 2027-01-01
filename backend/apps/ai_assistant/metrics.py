"""Messwerte zu KI-Läufen für Prometheus. Worker-Namen dienen als Label.

Eigener Lese-Token (KIKOKON_METRICS_TOKEN), der sonst nichts öffnet. Ohne Token ist die Adresse abgeschaltet.
Vergangene Zeiträume zählt die Datenbank, deshalb sind sie ab dem ersten Abruf vollständig.
"""
import hmac
from datetime import timedelta

from django.conf import settings
from django.db.models import Count, Min, Q
from django.http import HttpResponse
from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError

from apps.ai_assistant import maintenance
from apps.ai_assistant.followups import FOLLOWUP_TAG, is_followup
from apps.ai_assistant.models import AgentExecutionRun, AgentQuestion, AutomationRun, Worker, WorkerQueueEntry
from apps.ai_assistant.worker_service import is_cli_worker_enabled
from apps.tasks.models import Task
from apps.tasks.plan_order import is_settled
from config.auth import role_exempt

router = Router(tags=["Messwerte"])

WINDOWS = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}
RUN_RESULTS = ("SUCCESS", "WARNING", "FAILED", "CANCELLED")

METRICS = {
    "kikokon_incidents": "Zwischenfälle aus KI-Läufen im Zeitraum",
    "kikokon_incidents_unacknowledged": "Noch nicht als gesehen bestätigte Zwischenfälle",
    "kikokon_followup_tasks_created": "Von KI-Umsetzungen angelegte Folgetasks im Zeitraum",
    "kikokon_followup_tasks_open": "Offene Folgetasks aus KI-Umsetzungen",
    "kikokon_questions_asked": "Rückfragen der KI im Zeitraum",
    "kikokon_questions_open": "Unbeantwortete Rückfragen der KI",
    "kikokon_question_oldest_open_age_seconds": "Alter der ältesten unbeantworteten Rückfrage",
    "kikokon_automation_runs": "Offene Automatikläufe (je Task) nach Zustand",
    "kikokon_automation_halted": "Haltende Automatikläufe (je Task) nach Haltegrund",
    "kikokon_agent_runs": "Beendete KI-Läufe nach Ergebnis und Zeitraum (Zeitpunkt der Anlage)",
    "kikokon_agent_runs_open": "Wartende und laufende KI-Läufe",
    "kikokon_maintenance_active": "1, solange die Wartung an ist",
    "kikokon_worker_up": "Zuletzt als erreichbar gemeldeter Worker",
    "kikokon_worker_always_on": "Dauerhaft laufender Worker, dessen Ausfall gemeldet wird",
    "kikokon_worker_jobs_running": "Offene Jobs mit Startzeit oder Worker-Job-ID",
    "kikokon_worker_jobs_max": "Maximale Zahl paralleler Jobs",
    "kikokon_queue_length": "Wartende Jobs insgesamt",
    "kikokon_queue_oldest_age_seconds": "Alter des ältesten wartenden Jobs in Sekunden",
    "kikokon_worker_queue_length": "Wartende Jobs je zugeordnetem Worker",
    "kikokon_worker_queue_oldest_age_seconds": "Alter des ältesten wartenden Jobs je Worker in Sekunden",
    "kikokon_worker_wake_attempts_total": "Weckversuche je Worker",
    "kikokon_worker_http_409_total": "HTTP-409-Antworten je Worker",
    "kikokon_worker_repairs_total": "Automatisch wieder eingereihte, wieder aufgenommene oder freigegebene Jobs je Worker",
}


def _worker_metrics(now):
    # In der Wartung wartet alles mit Absicht. Das ist kein Stau und darf keinen Alarm auslösen (TW-826).
    in_maintenance = maintenance.is_active()
    yield "kikokon_maintenance_active", {}, int(in_maintenance)
    waiting = () if in_maintenance else (
        WorkerQueueEntry.objects.filter(state=WorkerQueueEntry.State.WAITING, run__status="PENDING")
        .order_by().values("worker_id").annotate(length=Count("pk"), oldest=Min("arrived_at"))
    )
    queues = {row["worker_id"]: row for row in waiting}

    def age(arrival):
        return max(0, int((now - arrival).total_seconds())) if arrival else 0

    yield "kikokon_queue_length", {}, sum(row["length"] for row in queues.values())
    yield "kikokon_queue_oldest_age_seconds", {}, age(min((row["oldest"] for row in queues.values()), default=None))

    running = Q(execution_runs__status="PENDING") & (
        Q(execution_runs__started_at__isnull=False) | ~Q(execution_runs__worker_job_id="")
    )
    workers = Worker.objects.values(
        "pk", "name", "reachable", "always_on", "operating_state", "max_parallel",
        "counters__wake_attempts", "counters__http_409", "counters__repairs",
    ).annotate(running=Count("execution_runs", filter=running)).order_by("position", "name")
    # Ohne CLI-Worker gibt es keine Statusabfragen, ein alter Ausfall darf dann nicht weiter melden.
    polled = is_cli_worker_enabled()
    for worker in workers:
        labels = {"worker": worker["name"]}
        queue = queues.get(worker["pk"], {})
        # Ein absichtlich ausgeschalteter Worker ist kein Ausfall und liefert deshalb keine Erreichbarkeit.
        off = worker["operating_state"] == Worker.OperatingState.OFF
        if worker["reachable"] is not None and not off:
            yield "kikokon_worker_up", labels, int(worker["reachable"])
        yield "kikokon_worker_always_on", labels, int(worker["always_on"] and polled and not off)
        yield "kikokon_worker_jobs_running", labels, worker["running"]
        yield "kikokon_worker_jobs_max", labels, worker["max_parallel"]
        yield "kikokon_worker_queue_length", labels, queue.get("length", 0)
        yield "kikokon_worker_queue_oldest_age_seconds", labels, age(queue.get("oldest"))
        yield "kikokon_worker_wake_attempts_total", labels, worker["counters__wake_attempts"] or 0
        yield "kikokon_worker_http_409_total", labels, worker["counters__http_409"] or 0
        yield "kikokon_worker_repairs_total", labels, worker["counters__repairs"] or 0


def _collect(now):
    """Liefert (Name, Labels, Wert)."""
    since = {window: now - age for window, age in WINDOWS.items()}
    oldest = min(since.values())
    in_window = {f"w{window}": Count("pk", filter=Q(created_at__gte=start)) for window, start in since.items()}

    def per_window(name, dated):
        for window, start in since.items():
            yield name, {"window": window}, sum(n for created, n in dated if created >= start)

    incidents = list(
        AgentExecutionRun.objects.filter(Q(created_at__gte=oldest) | Q(incidents_acknowledged_at=None))
        .exclude(incidents=[]).order_by().values_list("created_at", "incidents", "incidents_acknowledged_at")
    )
    yield from per_window("kikokon_incidents", [(created, len(items)) for created, items, _ in incidents])
    yield "kikokon_incidents_unacknowledged", {}, sum(len(items) for _, items, seen in incidents if seen is None)

    # Die Textsuche in der Tag-Liste ist nur eine Vorauswahl
    followups = [
        task for task in Task.objects.filter(tags__icontains=FOLLOWUP_TAG).order_by()
        .only("tags", "status", "forgejo_pr_merged", "created_at") if is_followup(task)
    ]
    yield from per_window("kikokon_followup_tasks_created", [(task.created_at, 1) for task in followups])
    yield "kikokon_followup_tasks_open", {}, sum(not is_settled(task) for task in followups)

    is_open = Q(status="OPEN")
    questions = AgentQuestion.objects.order_by().aggregate(
        **in_window, open=Count("pk", filter=is_open), oldest=Min("created_at", filter=is_open)
    )
    for window in WINDOWS:
        yield "kikokon_questions_asked", {"window": window}, questions[f"w{window}"]
    yield "kikokon_questions_open", {}, questions["open"]
    age = (now - questions["oldest"]).total_seconds() if questions["oldest"] else 0
    yield "kikokon_question_oldest_open_age_seconds", {}, max(0, int(age))

    automation = list(
        AutomationRun.objects.filter(state__in=AutomationRun.OPEN_STATES).order_by()
        .values_list("state", "halt_code").annotate(Count("pk"))
    )
    for state in AutomationRun.OPEN_STATES:
        yield "kikokon_automation_runs", {"state": state.lower()}, sum(n for s, _, n in automation if s == state)
    for state, code, count in automation:
        if state == "HALTED":
            yield "kikokon_automation_halted", {"reason": code or "UNKNOWN"}, count

    runs = {
        row["status"]: row
        for row in AgentExecutionRun.objects.filter(Q(created_at__gte=oldest) | Q(status="PENDING")).order_by()
        .values("status").annotate(total=Count("pk"), **in_window)
    }
    for status in RUN_RESULTS:
        for window in WINDOWS:
            count = runs.get(status, {}).get(f"w{window}", 0)
            yield "kikokon_agent_runs", {"status": status.lower(), "window": window}, count
    yield "kikokon_agent_runs_open", {}, runs.get("PENDING", {}).get("total", 0)
    yield from _worker_metrics(now)


def _escape_label(text):
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(now=None) -> str:
    """Textformat von Prometheus."""
    samples = {}
    for name, labels, value in _collect(now or timezone.now()):
        label_text = ",".join(f'{key}="{_escape_label(text)}"' for key, text in labels.items())
        samples.setdefault(name, []).append(f"{name}{{{label_text}}} {value}" if labels else f"{name} {value}")
    lines = []
    for name, help_text in METRICS.items():
        kind = "counter" if name.endswith("_total") else "gauge"
        lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", *samples.get(name, [])]
    return "\n".join(lines) + "\n"


@router.get("", auth=None, include_in_schema=False)
@role_exempt("Prometheus benötigt den ausschließlich für Metriken gültigen Bearer-Token.")
def metrics(request):
    token = settings.KIKOKON_METRICS_TOKEN
    expected = f"Bearer {token}".encode()
    if not token or not hmac.compare_digest(request.headers.get("Authorization", "").encode("utf-8", "replace"), expected):
        raise HttpError(401, "Unauthorized")
    return HttpResponse(render(), content_type="text/plain; version=0.0.4; charset=utf-8")
