from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0048_taskworkerbinding_repo_path"),
    ]

    operations = [
        migrations.AddField(
            model_name="worker",
            name="agents",
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
        migrations.AddField(
            model_name="workerqueueentry",
            name="required_agent",
            field=models.CharField(blank=True, db_default="", default="", max_length=20),
        ),
    ]
