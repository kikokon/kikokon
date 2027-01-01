from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0056_release_deployment_close_tasks"),
    ]

    operations = [
        migrations.AddField(
            model_name="releasestagedeployment",
            name="covered_task_ids",
            field=models.JSONField(blank=True, default=None, null=True),
        ),
    ]
