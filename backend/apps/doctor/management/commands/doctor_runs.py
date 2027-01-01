import json
from uuid import UUID

from django.db import Error, transaction
from django.utils import timezone
from ninja.errors import HttpError

from apps.ai_assistant import automation, automation_overview, router
from apps.ai_assistant.schemas import AgentRunResolveIn
from apps.doctor.command import DoctorCommand
from apps.doctor import audit, protocol, runs


def find_run(run_id, *, lock=False):
    matches = []
    for kind, candidates in runs.stale_runs(timezone.now()):
        if lock:
            candidates = candidates.select_for_update()
        matches.extend((kind, run) for run in candidates.filter(pk=run_id))
    return matches[0] if len(matches) == 1 else None


def change_run(kind, run, action, target):
    if action == "abort":
        return runs.abort(kind, run, orphaned=True)
    if kind == "KI":
        router.resolve_run(run, AgentRunResolveIn(
            status=target, summary=f"Hängender Lauf zurückgesetzt von {audit.ACTOR}.",
        ))
    else:
        automation_overview.halt_stale_run(kind, run, actor=audit.ACTOR)
    return True


class Command(DoctorCommand):
    help = "Hängende KI- und Automatikläufe anzeigen, abbrechen oder zur manuellen Prüfung zurücksetzen."

    def add_arguments(self, parser):
        actions = parser.add_mutually_exclusive_group()
        actions.add_argument("--abort", type=UUID, metavar="ID")
        actions.add_argument("--reset", type=UUID, metavar="ID")
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        run_id = options["abort"] or options["reset"]
        if run_id is None:
            rows = [
                {"id": str(pk), "kind": kind, "status": "PENDING" if kind == "KI" else "ACTIVE"}
                for kind, candidates in runs.stale_runs(timezone.now())
                for pk in candidates.order_by("pk").values_list("pk", flat=True)
            ]
            self.stdout.write(json.dumps({"runs": rows}))
            return

        action = "abort" if options["abort"] else "reset"
        plan = {"id": str(run_id), "action": action, "dry_run": options["dry_run"]}
        try:
            self.execute_action(run_id, plan, options["yes"])
        except (Error, HttpError, automation.AutomationError):
            self.finish(plan, "fehler", 2, "Aktion fehlgeschlagen")

    def confirm(self, plan):
        verb = "abbrechen" if plan["action"] == "abort" else "zurücksetzen"
        self.stderr.write(f'{plan["kind"]}-Lauf {plan["id"]} auf {plan["target"]} {verb}? (ja) ')
        try:
            return input() == "ja"
        except (EOFError, KeyboardInterrupt):
            return False

    def execute_action(self, run_id, plan, yes):
        match = find_run(run_id)
        if match is None:
            return self.finish(plan, "fehler", 2, "Lauf nicht gefunden")
        kind, _ = match
        action = plan["action"]
        target = "CANCELLED" if action == "abort" else ("WARNING" if kind == "KI" else "HALTED")
        plan.update(kind=kind, target=target)
        if plan["dry_run"]:
            return self.finish(plan, "ok", 0, "Änderung geplant")
        if not yes and not self.confirm(plan):
            return self.finish(plan, "abgebrochen", 4, "Rückfrage nicht bestätigt")

        with transaction.atomic():
            current = find_run(run_id, lock=True)
            if current != match or not change_run(kind, current[1], action, target):
                return self.finish(plan, "fehler", 2, "Lauf nicht mehr änderbar")
        if kind != "KI" or action != "abort":
            audit.record_run_change(kind, run_id, action, target)
        self.finish(plan, "ok", 0, "Lauf abgebrochen" if action == "abort" else "Lauf zurückgesetzt")

    def finish(self, plan, result, code, message):
        protocol.append("doctor_runs", dry_run=plan["dry_run"], result=result, exit_code=code, message=message)
        report = {**plan, "result": result, "exit_code": code, "message": message}
        self.stdout.write(json.dumps(report, ensure_ascii=False))
        if code:
            raise SystemExit(code)
