from django.db import migrations, models

from apps.projects.test_scopes import DEFAULT_KIKOKON_TEST_SCOPES


def set_kikokon_test_scopes(apps, schema_editor):
    """Für das eigene KIKokon-Projekt gelten die Standard-Prüfbereiche (Backend/Frontend) als Startwert."""
    Project = apps.get_model("projects", "Project")
    for project in Project.objects.filter(is_self=True):
        if not (project.test_scopes or {}):
            project.test_scopes = DEFAULT_KIKOKON_TEST_SCOPES
            project.save(update_fields=["test_scopes"])


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0072_thread_public_handbook"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="test_scopes",
            field=models.JSONField(
                blank=True,
                default=dict,
                db_default={},
                help_text="Optionale Zuordnung von Pfadmustern zu Prüfbefehlen, neutralen Dateien und Querbezügen im KI-Lauf. Leer = immer alle Prüfbefehle.",
                verbose_name="Prüfbereiche nach Pfaden",
            ),
        ),
        migrations.RunPython(set_kikokon_test_scopes, migrations.RunPython.noop),
    ]
