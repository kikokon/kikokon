import json

from django.db import Error, transaction

from apps.ai_assistant.worker_service import is_cli_worker_enabled
from apps.doctor import audit, protocol
from apps.doctor.command import DoctorCommand
from apps.system_settings.models import SystemSettings


class Command(DoctorCommand):
    help = "Worker-Starts anzeigen, sperren oder wieder freigeben."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("status", "disconnect", "reconnect"))
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        action = options["action"]
        dry_run = options["dry_run"]
        report = {"action": action, "dry_run": dry_run, "result": "ok", "exit_code": 0}
        try:
            if not is_cli_worker_enabled():
                report.update(configured=False, message="kein Worker konfiguriert")
            elif action == "status" or dry_run:
                report.update(configured=True, disconnected=SystemSettings.worker_is_disconnected())
                if action != "status":
                    report["target"] = action == "disconnect"
            else:
                report.update(configured=True, disconnected=self.change(action))
        except Error:
            report.update(result="fehler", exit_code=2, message="Workerstatus nicht verfügbar")
        self.stdout.write(json.dumps(report, ensure_ascii=False))
        if report["exit_code"]:
            raise SystemExit(report["exit_code"])

    @transaction.atomic
    def change(self, action):
        settings = SystemSettings.get_solo(for_update=True)
        disconnected = action == "disconnect"
        if settings.worker_disconnected == disconnected:
            return disconnected
        settings.worker_disconnected = disconnected
        settings.save(update_fields=["worker_disconnected", "updated_at"])
        message = "disconnect: Worker getrennt" if disconnected else "reconnect: Worker wieder verbunden"

        def record():
            audit.record_worker_change(action)
            protocol.append("doctor_worker", dry_run=False, result="ok", exit_code=0, message=message)

        transaction.on_commit(record)
        return disconnected
