from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0055_container_smoke_rollback"),
    ]

    operations = [
        migrations.AddField(
            model_name="releasestagedeployment",
            name="close_tasks",
            field=models.BooleanField(default=False),
        ),
    ]
