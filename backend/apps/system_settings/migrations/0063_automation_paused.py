from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0062_concept_file_requests_max"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="automation_paused",
            field=models.BooleanField(default=False),
        ),
    ]
