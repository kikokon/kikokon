from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("projects", "0026_release_core_fields_and_stage_deployments")]

    operations = [
        migrations.RemoveConstraint(
            model_name="releasestagedeployment",
            name="unique_release_stage_deployment",
        ),
    ]
