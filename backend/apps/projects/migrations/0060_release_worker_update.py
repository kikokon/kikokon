from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("projects", "0059_credential_targets")]

    operations = [
        migrations.AddField(
            model_name="releasestagedeployment",
            name="worker_update",
            field=models.JSONField(blank=True, default=dict, db_default={}),
        ),
    ]
