"""TW-492: Standardprofil der Google Antigravity CLI einheitlich benennen.

Nur der unveränderte Standardname „Antigravity CLI“ eines agy-Profils wird umbenannt;
eigene Profilnamen bleiben erhalten. IDs, Adapter und Routen bleiben unverändert.
"""
from django.db import migrations

OLD_NAME = "Antigravity CLI"
NEW_NAME = "Google Antigravity CLI"


def rename_default_agy_profile(apps, schema_editor):
    settings = apps.get_model("system_settings", "SystemSettings").objects.using(schema_editor.connection.alias)
    for row in settings.all():
        profiles = row.ai_worker_profiles
        if not isinstance(profiles, list):
            continue
        changed = False
        for profile in profiles:
            if isinstance(profile, dict) and profile.get("adapter") == "agy" and profile.get("name") == OLD_NAME:
                profile["name"] = NEW_NAME
                changed = True
        if changed:
            settings.filter(pk=row.pk).update(ai_worker_profiles=profiles)


class Migration(migrations.Migration):
    dependencies = [("system_settings", "0047_kikokon_branding")]
    operations = [
        migrations.RunPython(rename_default_agy_profile, migrations.RunPython.noop),
    ]
