import json

from django.db import Error, transaction
from ninja.errors import HttpError

from apps.ai_assistant.automation import AutomationError
from apps.doctor.command import DoctorCommand
from apps.doctor import audit, locks, protocol


class Command(DoctorCommand):
    help = "Sperren anzeigen oder nach Rückfrage lösen. Betriebssystem-Sperren sind nur lesbar."

    def add_arguments(self, parser):
        parser.add_argument("--release", metavar="ART:ID", help="worktree, release, automatik oder migration")
        parser.add_argument("--force", action="store_true", help="Auch aktive Sperren nach Rückfrage lösen")
        parser.add_argument("--dry-run", action="store_true", help="Freigabe nur anzeigen")

    def handle(self, *args, **options):
        self.plan = {"dry_run": options["dry_run"]}
        try:
            if options["release"] is None:
                self.stdout.write(json.dumps({"locks": list(locks.list_locks())}))
                return
            kind, _, identifier = options["release"].partition(":")
            self.release(kind, identifier, options["force"])
        except (Error, HttpError, AutomationError, OSError):
            self.finish("fehler", 2, "Sperre konnte nicht bearbeitet werden")

    def release(self, kind, identifier, force):
        if (kind, identifier) in locks.FILE_LOCKS:
            return self.finish("fehler", 2, "Betriebssystem-Sperren können nur angezeigt werden")
        match = locks.find(kind, identifier)
        if match is None:
            return self.finish("fehler", 2, "Sperre nicht gefunden oder nicht eindeutig")
        run_kind, lock = match
        self.plan.update(kind=kind, id=str(lock.pk), orphaned=lock.orphaned, force=force)
        if not lock.orphaned and not force:
            return self.finish("fehler", 2, "Aktive Sperre: Zum Lösen ist --force erforderlich")
        if not lock.orphaned:
            self.stderr.write("Achtung: --force löst eine aktive Sperre. Ein laufender Vorgang kann abbrechen.")
        if self.plan["dry_run"]:
            return self.finish("ok", 0, "Freigabe geplant")
        if not self.confirm():
            return self.finish("abgebrochen", 4, "Rückfrage nicht bestätigt")

        with transaction.atomic():
            current = locks.find(kind, identifier, for_update=True)
            if current is None or locks.snapshot(*current) != locks.snapshot(*match):
                return self.finish("fehler", 2, "Sperre hat sich seit der Rückfrage geändert")
            if not locks.release(*current):
                return self.finish("fehler", 2, "Sperre konnte nicht gelöst werden")
        if run_kind != "KI":
            audit.record_lock_release(kind, lock.pk, not lock.orphaned)
        self.finish("ok", 0, "Sperre gelöst")

    def confirm(self):
        self.stderr.write(f'Sperre {self.plan["kind"]}:{self.plan["id"]} lösen? (ja) ')
        try:
            return input() == "ja"
        except (EOFError, KeyboardInterrupt):
            return False

    def finish(self, result, code, message):
        if not self.plan["dry_run"]:
            protocol.append("doctor_locks", dry_run=False, result=result, exit_code=code, message=message)
        report = {**self.plan, "result": result, "exit_code": code, "message": message}
        self.stdout.write(json.dumps(report, ensure_ascii=False))
        if code:
            raise SystemExit(code)
