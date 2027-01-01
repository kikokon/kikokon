import json

from django.db import Error

from apps.ai_assistant import maintenance
from apps.doctor.command import DoctorCommand
from apps.doctor import audit, protocol
from apps.system_settings.models import SystemSettings


class Command(DoctorCommand):
    help = "Wartung für ganz KIKokon anzeigen, einschalten oder beenden."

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

    def change(self, action):
        """Setzt und löst dieselbe Sperre wie der Schalter in der Oberfläche (TW-826)."""
        if action == "pause":
            try:
                maintenance.begin(actor=maintenance.DOCTOR_ACTOR, source=maintenance.Maintenance.Source.DOCTOR)
            except maintenance.AlreadyActive:
                pass
            message = "pause: Wartung an, Neues wartet"
        else:
            # Dieser Prozess endet gleich. Die wartenden Läufe verteilt der Watchdog des Servers.
            maintenance.end(actor=maintenance.DOCTOR_ACTOR, dispatch=False)
            message = "resume: Starts freigegeben"
        audit.record_automation_change(action)
        protocol.append("doctor_automation", dry_run=False, result="ok", exit_code=0, message=message)
        return action == "pause"
