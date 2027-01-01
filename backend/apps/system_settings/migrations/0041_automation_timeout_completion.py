from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("system_settings", "0040_apex_release")]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="automation_timeout_completion_enabled",
            field=models.BooleanField(default=True),
        ),
    ]
