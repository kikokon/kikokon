from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0063_automation_paused"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="worker_disconnected",
            field=models.BooleanField(default=False),
        ),
    ]
