from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0069_codex_quota_interval"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="ci_runner_wait_minutes",
            field=models.PositiveIntegerField(db_default=15, default=15),
        ),
    ]
