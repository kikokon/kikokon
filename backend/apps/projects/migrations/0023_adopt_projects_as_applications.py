from django.db import migrations


def forwards_adopt_projects(apps, schema_editor):
    from apps.projects.models_applications import adopt_projects_with_models

    Project = apps.get_model("projects", "Project")
    Application = apps.get_model("projects", "Application")
    ProjectApplication = apps.get_model("projects", "ProjectApplication")
    ProjectStage = apps.get_model("projects", "ProjectStage")
    ProjectRelease = apps.get_model("projects", "ProjectRelease")
    adopt_projects_with_models(
        Project,
        Application,
        ProjectApplication,
        ProjectStage,
        ProjectRelease,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0022_application_sbom_commit_sha_and_more"),
    ]

    operations = [
        migrations.RunPython(forwards_adopt_projects, migrations.RunPython.noop),
    ]
