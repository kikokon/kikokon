"""TW-596: Beendet vorhandene HALTED-Task-Automatikläufe erledigter oder geschlossener Tasks.

Idempotent; aktive (ACTIVE) Läufe sowie angehaltene Läufe offener Tasks bleiben unberührt.
"""
from django.db import migrations
from django.utils import timezone

FINISHED_TASK_STATUSES = ("DONE", "CLOSED", "WONT_DO")
TASK_FINISHED_NOTE = "Task erledigt, Lauf beendet."
HISTORY_MAX = 80


def finish_halted_runs(apps, schema_editor):
    AutomationRun = apps.get_model("ai_assistant", "AutomationRun")
    db_alias = schema_editor.connection.alias
    now = timezone.now()
    qs = AutomationRun.objects.using(db_alias).filter(
        state="HALTED",
        task__status__in=FINISHED_TASK_STATUSES,
    )
    for run in qs.iterator():
        history = list(run.history or [])
        history.append({"at": now.isoformat(), "step": run.step, "kind": "DONE", "note": TASK_FINISHED_NOTE})
        AutomationRun.objects.using(db_alias).filter(pk=run.pk, state="HALTED").update(
            state="DONE",
            halt_code="",
            halt_reason="",
            halt_actions=[],
            history=history[-HISTORY_MAX:],
            finished_at=now,
            updated_at=now,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("ai_assistant", "0028_agentexecutionrun_usage_fields"),
    ]

    operations = [
        migrations.RunPython(finish_halted_runs, migrations.RunPython.noop),
    ]
