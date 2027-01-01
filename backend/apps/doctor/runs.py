"""Gemeinsame Auswahl und Aktionen für die Laufreservierungen der Doctor-Befehle."""
from apps.ai_assistant import automation_overview, router
from apps.doctor import audit


def stale_runs(now):
    yield "KI", router.stale_pending_runs(now)
    yield from automation_overview.stale_runs(now)


def abort(kind, run, *, orphaned):
    if kind == "KI":
        # Der bestehende Abbruch protokolliert den Akteur bereits selbst.
        return router.cancel_run(run, audit.ACTOR, orphaned=orphaned)["cancelled"]
    automation_overview.apply_action(kind, run, "cancel", actor=audit.ACTOR)
    return True
