from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def mark_production_stages(apps, schema_editor):
    Stage = apps.get_model("projects", "ProjectStage")
    Stage.objects.using(schema_editor.connection.alias).filter(stage_type="production").update(role="PROD")


class Migration(migrations.Migration):
    dependencies = [("projects", "0025_concept_related_applications")]

    operations = [
        migrations.AddField("projectstage", "role", models.CharField(choices=[("TEST", "Test"), ("PROD", "Produktion")], db_index=True, default="TEST", max_length=8)),
        migrations.AddField("projectstage", "deployed_image", models.CharField(blank=True, default="", max_length=255, verbose_name="Ausgerolltes Image")),
        migrations.AddField("projectrelease", "goal", models.CharField(blank=True, default="", max_length=500, verbose_name="Release-Ziel")),
        migrations.AddField("projectrelease", "target_date_kind", models.CharField(choices=[("FIXED", "Fix"), ("SOFT", "Unverbindlich")], default="FIXED", max_length=8)),
        migrations.AddField("projectrelease", "constraints", models.TextField(blank=True, default="", verbose_name="Einschränkungen")),
        migrations.AddField("projectrelease", "target_branch", models.CharField(blank=True, default="main", max_length=255)),
        migrations.AddField("projectrelease", "base_release", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="derived_releases", to="projects.projectrelease")),
        migrations.RunPython(mark_production_stages, migrations.RunPython.noop),
        migrations.CreateModel(
            name="ReleaseStageDeployment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("deployed_image", models.CharField(blank=True, default="", max_length=255)),
                ("deployed_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("release", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="stage_deployments", to="projects.projectrelease")),
                ("stage", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="release_deployments", to="projects.projectstage")),
            ],
            options={"ordering": ["-deployed_at"], "constraints": [models.UniqueConstraint(fields=("release", "stage"), name="unique_release_stage_deployment")]},
        ),
    ]
