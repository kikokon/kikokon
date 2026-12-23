"""TW-390: Vorhandene API-Tokens erhalten abwärtskompatibel die bisherige Standardrolle ARCHITECT."""
from django.db import migrations

VALID_ROLES = {"ADMIN", "ARCHITECT", "PRODUCT_OWNER", "SECURITY", "OPERATOR", "DEVELOPER"}
LEGACY_TOKEN_ROLE = "ARCHITECT"


def backfill_api_token_roles(apps, schema_editor):
    SystemSettings = apps.get_model("system_settings", "SystemSettings")
    for cfg in SystemSettings.objects.all():
        raw_tokens = cfg.api_tokens
        if not isinstance(raw_tokens, list) or not raw_tokens:
            continue
        updated = []
        changed = False
        for entry in raw_tokens:
            if not isinstance(entry, dict):
                updated.append(entry)
                continue
            item = dict(entry)
            raw_role = str(item.get("role") or "").strip().upper()
            if raw_role not in VALID_ROLES:
                item["role"] = LEGACY_TOKEN_ROLE
                changed = True
            elif item.get("role") != raw_role:
                item["role"] = raw_role
                changed = True
            updated.append(item)
        if changed:
            cfg.api_tokens = updated
            cfg.save(update_fields=["api_tokens"])


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0042_preview_slots"),
    ]

    operations = [
        migrations.RunPython(backfill_api_token_roles, migrations.RunPython.noop),
    ]
