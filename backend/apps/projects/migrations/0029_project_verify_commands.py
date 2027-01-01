from django.db import migrations, models

THREADWEAVER_VERIFY_COMMANDS = (
    "cd backend && python manage.py check && python manage.py test\n"
    "cd frontend && npm run verify"
)


def set_threadweaver_commands(apps, schema_editor):
    """ThreadWeaver selbst behält die Prüfbefehle, die bisher fest im Abgleich-Prompt standen."""
    Project = apps.get_model("projects", "Project")
    Project.objects.filter(is_self=True, verify_commands="").update(verify_commands=THREADWEAVER_VERIFY_COMMANDS)


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0028_release_deployment_evidence"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="verify_commands",
            field=models.TextField(
                blank=True,
                default="",
                help_text="Befehle, mit denen ein Stand dieses Projekts geprüft wird (ein Befehl pro Zeile). Leer = keine automatischen Prüfungen hinterlegt.",
                verbose_name="Prüfbefehle",
            ),
        ),
        migrations.RunPython(set_threadweaver_commands, migrations.RunPython.noop),
    ]
