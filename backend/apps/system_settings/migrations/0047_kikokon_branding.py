from django.db import migrations, models
import re


def update_brand_defaults(apps, schema_editor):
    settings = apps.get_model("system_settings", "SystemSettings").objects.using(schema_editor.connection.alias)
    for row in settings.all():
        updates = {}
        if re.fullmatch(r"thread[ _-]*weaver(?: studio)?|ai[ _-]*task[ _-]*manager", row.brand_product_name.strip(), re.I):
            updates["brand_product_name"] = "KIKokon"
        for field, old, new in (
            ("brand_primary_color", "#6142C4", "#603FC2"),
            ("brand_accent_color", "#E8A33D", "#E4A128"),
        ):
            if getattr(row, field).upper() == old:
                updates[field] = new
        if updates:
            settings.filter(pk=row.pk).update(**updates)


class Migration(migrations.Migration):
    dependencies = [("system_settings", "0046_approved_credential_targets")]
    operations = [
        migrations.AlterField(
            model_name="systemsettings", name="brand_product_name",
            field=models.CharField(max_length=80, default="KIKokon"),
        ),
        migrations.AlterField(
            model_name="systemsettings", name="brand_primary_color",
            field=models.CharField(max_length=7, default="#603FC2"),
        ),
        migrations.AlterField(
            model_name="systemsettings", name="brand_accent_color",
            field=models.CharField(max_length=7, default="#E4A128"),
        ),
        migrations.RunPython(update_brand_defaults, migrations.RunPython.noop),
    ]
