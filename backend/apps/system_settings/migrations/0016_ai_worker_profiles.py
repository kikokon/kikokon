from django.db import migrations, models
import apps.system_settings.models


class Migration(migrations.Migration):

    dependencies = [
        ('system_settings', '0015_roleprofile_infra_nav'),
    ]

    operations = [
        migrations.AddField(
            model_name='systemsettings',
            name='ai_worker_profiles',
            field=models.JSONField(default=apps.system_settings.models.default_ai_worker_profiles),
        ),
        migrations.AddField(
            model_name='systemsettings',
            name='ai_worker_routes',
            field=models.JSONField(default=apps.system_settings.models.default_ai_worker_routes),
        ),
    ]
