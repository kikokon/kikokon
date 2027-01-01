from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0072_login_limits"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="verify_run_wait_minutes",
            field=models.PositiveIntegerField(db_default=180, default=180),
        ),
    ]
