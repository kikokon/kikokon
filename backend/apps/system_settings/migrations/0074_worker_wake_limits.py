from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0073_verify_run_wait"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="worker_wake_interval_seconds",
            field=models.PositiveIntegerField(db_default=60, default=60),
        ),
        migrations.AddField(
            model_name="systemsettings",
            name="worktree_prepare_max_timeouts",
            field=models.PositiveIntegerField(db_default=3, default=3),
        ),
    ]
