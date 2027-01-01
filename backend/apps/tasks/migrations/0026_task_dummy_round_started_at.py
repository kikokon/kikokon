from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tasks", "0025_task_dummy_phase")]

    operations = [
        migrations.AddField(
            model_name="task",
            name="dummy_round_started_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
