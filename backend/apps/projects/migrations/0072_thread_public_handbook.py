from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0071_concept_context_paths"),
    ]

    operations = [
        migrations.AddField(
            model_name="projectthread",
            name="public_handbook",
            field=models.BooleanField(default=False, verbose_name="Im öffentlichen Handbuch"),
        ),
    ]
