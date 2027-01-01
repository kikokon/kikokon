"""Ergänzt die Wegwerf-Datenbank der UI-Prüfung um ein Prüfkonto und Zustände, die `seed_demo` nicht enthält.

Aufruf nur durch run.sh: python seed_audit.py ZIELORDNER

Das Passwort entsteht je Lauf zufällig und steht nur in login.json im temporären Arbeitsordner. demo.json nennt
der Browser-Prüfung die Beispiel-Aufgaben. Nicht Teil von `seed_demo`, damit Demo-Installationen keine
Automatikläufe enthalten, die der Watchdog fortsetzen würde.
"""
import json
import os
from datetime import timedelta
from pathlib import Path
import secrets
import sys

import django

django.setup()

from django.conf import settings  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.ai_assistant.models import AutomationRun  # noqa: E402
from apps.projects.management.commands.seed_demo import DEMO_PROJECT_NAME  # noqa: E402
from apps.projects.models import Project, ProjectThread  # noqa: E402
from apps.tasks.models import Task  # noqa: E402
from config import write_protection  # noqa: E402


def write_json(path: Path, data: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def main(target: Path) -> None:
    if str(settings.DATABASES["default"]["NAME"]) != os.environ.get("UI_AUDIT_DB"):
        sys.exit("seed_audit.py läuft nur gegen die Wegwerf-Datenbank der UI-Prüfung (UI_AUDIT_DB).")
    login = {"username": "ui-audit", "password": secrets.token_urlsafe(24)}
    write_protection.complete_initial_setup(login["username"], login["password"])
    write_json(target / "login.json", login)

    project = Project.objects.get(name=DEMO_PROJECT_NAME)
    thread = ProjectThread.objects.create(
        project=project, title="Benachrichtigungen per E-Mail", phase="ARCH_APPROVAL", status="ACTIVE",
        objective="Portalnutzer über Statuswechsel ihrer Vorgänge informieren.",
    )

    def task(title: str, status: str) -> Task:
        return Task.objects.create(
            project=project, thread=thread, title=title, status=status, category="GENERAL", story_points=3,
            description="Beispielaufgabe für die UI-Prüfung.",
        )

    # Posteingang: Architektur-Freigabe (Thread oben) und Aufgabe im Review
    task("Vorlagen für Benachrichtigungen prüfen", "REVIEW")
    running, halted = task("Versand im Hintergrund umsetzen", "IN_PROGRESS"), task("Abmeldelink ergänzen", "IN_PROGRESS")
    now = timezone.now()
    # Lebenszeichen in der Zukunft: Der Watchdog greift den Beispiellauf während der Prüfung nicht auf
    AutomationRun.objects.create(
        task=running, state="ACTIVE", step="IMPLEMENT", branch="ai/beispiel-1", triggered_by="ui-audit",
        driver_token="ui-audit", heartbeat_at=now + timedelta(days=1),
        history=[{"at": now.isoformat(), "step": "IMPLEMENT", "note": "Umsetzung gestartet", "kind": "INFO"}],
    )
    AutomationRun.objects.create(
        task=halted, state="HALTED", step="IMPLEMENT", branch="ai/beispiel-2", triggered_by="ui-audit",
        halt_code="RUN_MISSING", halt_reason="Der Umsetzungslauf ist nicht mehr vorhanden.",
        halt_actions=["retry_run", "cancel"],
        history=[{"at": now.isoformat(), "step": "IMPLEMENT", "note": "Halt: Umsetzungslauf fehlt", "kind": "HALT"}],
    )
    fresh = Task.objects.get(project=project, title="CSV-Export der gefilterten Übersicht bereitstellen")
    write_json(target / "demo.json", {
        "taskId": str(fresh.id), "projectId": str(project.id),
        "runningTaskId": str(running.id), "haltedTaskId": str(halted.id),
    })


if __name__ == "__main__":
    main(Path(sys.argv[1]))
