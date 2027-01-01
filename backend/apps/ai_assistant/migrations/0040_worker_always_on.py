from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0039_worker_repo_setup"),
    ]

    operations = [
        migrations.AddField(
            model_name="worker",
            name="always_on",
            field=models.BooleanField(db_default=False, default=False),
        ),
    ]
