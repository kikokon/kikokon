from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0068_other_installations"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="codex_quota_interval_minutes",
            field=models.PositiveIntegerField(db_default=10, default=10),
        ),
    ]
