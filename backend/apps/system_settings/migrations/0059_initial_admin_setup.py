"""TW-565: Ersteinrichtung (Admin-Konto, einmaliger Einrichtungscode) und Schreibschutz standardmäßig an."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0058_automation_halt_all_incidents"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="admin_username",
            field=models.CharField(blank=True, default="", max_length=150),
        ),
        migrations.AddField(
            model_name="systemsettings",
            name="setup_code_hash",
            field=models.CharField(blank=True, default="", max_length=128),
        ),
        migrations.AlterField(
            model_name="systemsettings",
            name="write_protection_enabled",
            field=models.BooleanField(default=True),
        ),
    ]
