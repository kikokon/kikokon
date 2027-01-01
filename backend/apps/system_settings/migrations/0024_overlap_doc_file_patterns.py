from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("system_settings", "0023_forgejo_mergeable_wait_seconds"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name="overlap_doc_file_patterns",
            field=models.CharField(blank=True, default="*.md", max_length=300),
        ),
    ]
