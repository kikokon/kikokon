from django.db import migrations

APPLICATIONS_EXTRA_NAV = {
    "to": "/applications",
    "label": "Anwendungen",
    "icon": "pi pi-sitemap",
    "group": "WISSEN & QUALITÄT",
}


def apply_infra_role_profiles_for_model(RoleProfile):
    """
    Setzt Startseite und Zusatznavigation (/applications) für OPERATOR und SECURITY,
    sofern die jeweiligen Felder noch auf ihrem unveränderten Standardwert stehen.
    """
    defaults_by_role = {
        "OPERATOR": "/applications",
        "SECURITY": "/schwachstellen",
    }

    for role_key, target_start_route in defaults_by_role.items():
        profile = RoleProfile.objects.filter(key=role_key).first()
        if not profile:
            continue

        update_fields = []
        current_start = (profile.start_route or "").strip()
        if current_start in ("", "/"):
            profile.start_route = target_start_route
            update_fields.append("start_route")

        if not profile.extra_nav:
            profile.extra_nav = [dict(APPLICATIONS_EXTRA_NAV)]
            update_fields.append("extra_nav")

        if update_fields:
            profile.save(update_fields=update_fields)


def forwards(apps, schema_editor):
    RoleProfile = apps.get_model("system_settings", "RoleProfile")
    apply_infra_role_profiles_for_model(RoleProfile)


class Migration(migrations.Migration):

    dependencies = [
        ("system_settings", "0014_systemsettings_code_map_max_files"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
