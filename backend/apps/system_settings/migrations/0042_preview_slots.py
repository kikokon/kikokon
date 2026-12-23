from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("system_settings", "0041_automation_timeout_completion")]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="preview_static_max_slots",
            field=models.PositiveIntegerField(default=6),
        ),
        migrations.AddField(
            model_name="systemsettings",
            name="preview_static_ttl_hours",
            field=models.PositiveIntegerField(default=48),
        ),
        migrations.AddField(
            model_name="systemsettings",
            name="preview_backend_max_slots",
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="systemsettings",
            name="preview_backend_ttl_hours",
            field=models.PositiveIntegerField(default=4),
        ),
    ]
