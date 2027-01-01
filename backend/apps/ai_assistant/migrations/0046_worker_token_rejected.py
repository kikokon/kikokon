from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0045_worker_quota"),
    ]

    operations = [
        migrations.AddField(
            model_name="worker",
            name="token_rejected",
            field=models.BooleanField(db_default=False, default=False, editable=False),
        ),
        migrations.AddField(
            model_name="worker",
            name="started_at",
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
    ]
