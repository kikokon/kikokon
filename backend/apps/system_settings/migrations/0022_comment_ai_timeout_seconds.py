from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("system_settings", "0021_ai_prompt_task_comments_max"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="comment_ai_timeout_seconds",
            field=models.PositiveIntegerField(default=240),
        ),
    ]
