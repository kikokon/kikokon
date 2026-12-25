from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('system_settings', '0052_sbom_max_upload_kb'),
    ]

    operations = [
        migrations.AddField(
            model_name='systemsettings',
            name='notify_webhook_allowed_hosts',
            field=models.TextField(blank=True, default=''),
        ),
    ]
