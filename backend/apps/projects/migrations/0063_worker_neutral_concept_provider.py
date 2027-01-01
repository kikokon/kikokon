"""TW-493: Konzept-Anbieter der Worker-CLIs neutral benennen.

``imac-claude``/``imac-agy``/``imac-codex`` -> ``worker-claude``/``worker-agy``/``worker-codex``
in ``ProjectThread.ai_provider``. Nur die Auswahl und die gespeicherten Werte ändern sich, kein
Schemaeingriff. Rückweg: ``migrate projects 0062`` stellt die alten Werte wieder her.
"""
from django.db import migrations, models

PROVIDERS = {
    "imac-claude": "worker-claude",
    "imac-agy": "worker-agy",
    "imac-codex": "worker-codex",
}


def _rename(apps, schema_editor, mapping):
    threads = apps.get_model("projects", "ProjectThread").objects.using(schema_editor.connection.alias)
    for old, new in mapping.items():
        # queryset.update() lässt auto_now-Zeitstempel unberührt
        threads.filter(ai_provider=old).update(ai_provider=new)


def forwards(apps, schema_editor):
    _rename(apps, schema_editor, PROVIDERS)


def backwards(apps, schema_editor):
    _rename(apps, schema_editor, {new: old for old, new in PROVIDERS.items()})


class Migration(migrations.Migration):
    dependencies = [("projects", "0062_remove_antigravity_product_name")]
    operations = [
        migrations.AlterField(
            model_name="projectthread",
            name="ai_provider",
            field=models.CharField(
                blank=True, default="", max_length=20, verbose_name="KI-Anbieter (Konzept)",
                choices=[
                    ("", "Keiner"),
                    ("worker-claude", "Claude Code CLI (Worker)"),
                    ("worker-agy", "Google Antigravity CLI (Worker)"),
                    ("worker-codex", "Codex CLI (Worker)"),
                    ("litellm", "LiteLLM-Gateway (API-Token)"),
                ],
            ),
        ),
        migrations.RunPython(forwards, backwards),
    ]
