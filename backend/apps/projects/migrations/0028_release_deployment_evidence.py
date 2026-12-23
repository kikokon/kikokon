from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0027_allow_repeated_release_stage_deployments"),
    ]

    operations = [
        migrations.AddField(
            model_name="releasestagedeployment",
            name="stage_role",
            field=models.CharField(blank=True, default="", max_length=8),
        ),
        migrations.AddField(
            model_name="releasestagedeployment",
            name="source_image_refs",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="releasestagedeployment",
            name="image_refs",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="releasestagedeployment",
            name="deploy_url",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="releasestagedeployment",
            name="mark_tasks_done",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="releasestagedeployment",
            name="status",
            field=models.CharField(
                choices=[("UNVERIFIED", "Unbestätigt"), ("PENDING", "Ausstehend"), ("CONFIRMED", "Bestätigt")],
                default="UNVERIFIED",
                max_length=10,
            ),
        ),
    ]
