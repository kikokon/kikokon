# Generated manually for TW-558 (SQLite & PostgreSQL compatible)

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('system_settings', '0056_automation_default_skill'),
    ]

    operations = [
        migrations.AddField(
            model_name='systemsettings',
            name='worker_check_allowed_commands',
            field=models.TextField(
                blank=True,
                default='npm run audit:ui\nnpm run verify\nmanage.py check\nmanage.py test',
            ),
        ),
    ]
