from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("system_settings", "0043_api_token_roles")]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="release_auto_merge_enabled",
            field=models.BooleanField(default=True),
        ),
    ]
