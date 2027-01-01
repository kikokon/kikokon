from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('system_settings', '0020_concept_cli_prompt_max_bytes'),
    ]

    operations = [
        migrations.AddField(
            model_name='systemsettings',
            name='ai_prompt_task_comments_max',
            field=models.PositiveIntegerField(default=10),
        ),
    ]
