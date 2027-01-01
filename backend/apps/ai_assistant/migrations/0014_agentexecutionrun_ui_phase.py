from datetime import timezone as dt_timezone

from django.db import migrations, models
from django.utils import timezone
from django.utils.dateparse import parse_datetime


def backfill_run_ui_phase(apps, schema_editor):
    AgentExecutionRun = apps.get_model("ai_assistant", "AgentExecutionRun")
    for run in AgentExecutionRun.objects.select_related("task").iterator():
        if not run.task_id or not run.task:
            phase = ""
        elif run.task.ui_phase == "UMSETZUNG":
            raw_approved = (run.task.dummy_state or {}).get("approved_at")
            approved_dt = parse_datetime(raw_approved) if isinstance(raw_approved, str) else None
            if approved_dt is not None:
                if timezone.is_naive(approved_dt):
                    approved_dt = timezone.make_aware(approved_dt, dt_timezone.utc)
                phase = "UMSETZUNG" if run.created_at >= approved_dt else "DUMMY"
            else:
                phase = ""
        else:
            phase = run.task.ui_phase or ""
        AgentExecutionRun.objects.filter(pk=run.pk).update(ui_phase=phase)


class Migration(migrations.Migration):

    dependencies = [
        ("ai_assistant", "0013_agent_skill"),
        ("tasks", "0025_task_dummy_phase"),
    ]

    operations = [
        migrations.AddField(
            model_name="agentexecutionrun",
            name="ui_phase",
            field=models.CharField(
                blank=True,
                default=None,
                max_length=9,
                null=True,
                verbose_name="UI-Phase des Tasks",
            ),
        ),
        migrations.RunPython(backfill_run_ui_phase, migrations.RunPython.noop),
    ]
