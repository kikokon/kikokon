from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0070_ci_runner_wait"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="repo_context_max_bytes",
            field=models.PositiveIntegerField(db_default=60000, default=60000),
        ),
    ]
