"""TW-492: Altnamen „Antigravity“ als eigener Produktname im Bestand durch KIKokon ersetzen.

Nur das Selbstprojekt (Schutzflag oder feste Seed-ID) und seine Threads werden angepasst,
und nur über feste Wendungen, die das System selbst meinen. Erwähnungen der angebundenen
Google Antigravity CLI (z. B. „Claude Code, Antigravity, Codex“) bleiben unverändert.
IDs, Verknüpfungen und Zeitstempel bleiben erhalten; die Migration ist wiederholbar.
"""
from django.db import migrations, models


SELF_PROJECT_ID = "00000000-0000-0000-0000-000000000001"

PROJECT_REPLACEMENTS = (
    ("ThreadWeaver (Antigravity Task & Code Manager)", "KIKokon"),
    ("Threadweaver (Antigravity Task & Code Manager)", "KIKokon"),
    ("KIKokon (Antigravity Task & Code Manager)", "KIKokon"),
    ("Antigravity • AI Task & Code Manager", "KIKokon"),
    ("Antigravity Task & Code Manager", "KIKokon"),
)

THREAD_REPLACEMENTS = PROJECT_REPLACEMENTS + (
    ("Antigravity Task Manager", "KIKokon"),
    ("# Antigravity – Knowledge-Hub", "# KIKokon – Knowledge-Hub"),
    ("Sektion innerhalb von Antigravity", "Sektion innerhalb von KIKokon"),
    ("von Antigravity verwalteten", "von KIKokon verwalteten"),
    ("**Zielsystem:** Antigravity", "**Zielsystem:** KIKokon"),
    ("Leitstelle von Antigravity", "Leitstelle von KIKokon"),
    ("<antigravity-host>", "<kikokon-host>"),
    ("Notify Antigravity", "Notify KIKokon"),
    ("direkt in Antigravity", "direkt in KIKokon"),
    ("Öffne in Antigravity", "Öffne in KIKokon"),
)

PROJECT_FIELDS = ("description", "target_objective", "architectural_rules")
THREAD_FIELDS = ("title", "description", "objective", "documentation_markdown", "runbook_markdown", "training_markdown")


def _replace(text, replacements):
    for old, new in replacements:
        text = text.replace(old, new)
    return text


def _changed_fields(obj, fields, replacements):
    updates = {}
    for field in fields:
        value = getattr(obj, field) or ""
        new_value = _replace(value, replacements)
        if new_value != value:
            updates[field] = new_value
    return updates


def remove_antigravity_product_name(apps, schema_editor):
    alias = schema_editor.connection.alias
    projects = apps.get_model("projects", "Project").objects.using(alias)
    threads = apps.get_model("projects", "ProjectThread").objects.using(alias)
    own_projects = projects.filter(models.Q(is_self=True) | models.Q(pk=SELF_PROJECT_ID))
    for project in own_projects:
        updates = _changed_fields(project, PROJECT_FIELDS, PROJECT_REPLACEMENTS)
        if updates:
            # queryset.update() lässt auto_now-Zeitstempel und alle übrigen Felder unberührt
            projects.filter(pk=project.pk).update(**updates)
    for thread in threads.filter(project__in=own_projects):
        updates = _changed_fields(thread, THREAD_FIELDS, THREAD_REPLACEMENTS)
        if updates:
            threads.filter(pk=thread.pk).update(**updates)


class Migration(migrations.Migration):
    dependencies = [("projects", "0061_kikokon_display_names")]
    operations = [
        # Nur die Anzeige-Beschriftung der Auswahl ändert sich, kein Schemaeingriff in der Datenbank
        migrations.AlterField(
            model_name="projectthread",
            name="ai_provider",
            field=models.CharField(
                blank=True, default="", max_length=20, verbose_name="KI-Anbieter (Konzept)",
                choices=[
                    ("", "Keiner"),
                    ("imac-claude", "Claude Code CLI (iMac)"),
                    ("imac-agy", "Google Antigravity CLI (iMac)"),
                    ("litellm", "LiteLLM-Gateway (API-Token)"),
                ],
            ),
        ),
        migrations.RunPython(remove_antigravity_product_name, migrations.RunPython.noop),
    ]
