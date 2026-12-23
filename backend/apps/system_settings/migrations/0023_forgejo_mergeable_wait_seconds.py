from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("system_settings", "0022_comment_ai_timeout_seconds"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="forgejo_mergeable_wait_seconds",
            field=models.PositiveIntegerField(default=20),
        ),
    ]
