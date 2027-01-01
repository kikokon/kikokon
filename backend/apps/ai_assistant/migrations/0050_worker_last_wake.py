from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0049_worker_agents"),
    ]

    operations = [
        migrations.AddField(
            model_name="worker",
            name="last_wake_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="worker",
            name="wake_since",
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
    ]
