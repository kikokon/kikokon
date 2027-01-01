from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0044_worker_access_state"),
    ]

    operations = [
        migrations.AddField(
            model_name="worker",
            name="quota",
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
    ]
