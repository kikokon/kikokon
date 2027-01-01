from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ai_assistant", "0029_finish_halted_runs_of_finished_tasks")]

    operations = [
        migrations.AddIndex(
            model_name="agentexecutionrun",
            index=models.Index(fields=["status", "started_at"], name="agent_run_status_started_idx"),
        ),
    ]
