import json

from django.db import Error, transaction

from apps.doctor.command import DoctorCommand
from apps.doctor import audit, protocol
from apps.system_settings.models import SystemSettings


class Command(DoctorCommand):
    help = "Globale Startsperre für neue Automatikläufe anzeigen, setzen oder aufheben."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("status", "pause", "resume"))
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        action = options["action"]
        dry_run = options["dry_run"]
        report = {"action": action, "dry_run": dry_run, "result": "ok", "exit_code": 0}
        try:
            if action == "status" or dry_run:
                report["paused"] = SystemSettings.automation_is_paused()
                if action != "status":
                    report["target"] = action == "pause"
            else:
                report["paused"] = self.change(action)
        except Error:
            report.update(result="fehler", exit_code=2, message="Automatikstatus nicht verfügbar")
        self.stdout.write(json.dumps(report, ensure_ascii=False))
        if report["exit_code"]:
            raise SystemExit(report["exit_code"])

    @transaction.atomic
    def change(self, action):
        settings = SystemSettings.get_solo(for_update=True)
        settings.automation_paused = action == "pause"
        settings.save(update_fields=["automation_paused", "updated_at"])
        message = "pause: Neue Automatikläufe pausiert" if settings.automation_paused else "resume: Starts freigegeben"

        def record():
            audit.record_automation_change(action)
            protocol.append("doctor_automation", dry_run=False, result="ok", exit_code=0, message=message)

        transaction.on_commit(record)
        return settings.automation_paused
