from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0033_worker_queue_start_parameters"),
    ]

    operations = [
        migrations.AddField(
            model_name="workerqueueentry",
            name="worker_bound",
            field=models.BooleanField(default=False, db_default=False),
        ),
    ]
