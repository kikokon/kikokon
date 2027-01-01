"""TW-491: Skill-Kennung ``threadweaver-help`` -> ``kikokon-help`` im Bestand.

Nur Datenänderung, kein Schemaeffekt. Eine gespeicherte Anpassung wird nur umbenannt, wenn es
unter der neuen Kennung noch keine gibt; sonst bleibt die alte Zeile unverändert liegen und wird
von ``skills_registry`` ignoriert. Rückweg: Gegenrichtung mit derselben Regel.
"""
from django.db import migrations

OLD_ID = "threadweaver-help"
NEW_ID = "kikokon-help"


def _rename(apps, old, new):
    AgentSkill = apps.get_model("ai_assistant", "AgentSkill")
    if not AgentSkill.objects.filter(skill_id=new).exists():
        AgentSkill.objects.filter(skill_id=old).update(skill_id=new)


def forwards(apps, schema_editor):
    _rename(apps, OLD_ID, NEW_ID)


def backwards(apps, schema_editor):
    _rename(apps, NEW_ID, OLD_ID)


class Migration(migrations.Migration):

    dependencies = [
        ("ai_assistant", "0023_release_automation_run"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
