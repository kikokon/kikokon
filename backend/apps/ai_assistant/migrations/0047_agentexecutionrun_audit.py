from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0046_worker_token_rejected"),
    ]

    operations = [
        migrations.AddField(
            model_name="agentexecutionrun",
            name="audit",
            field=models.JSONField(blank=True, default=None, null=True, verbose_name="Audit"),
        ),
    ]
