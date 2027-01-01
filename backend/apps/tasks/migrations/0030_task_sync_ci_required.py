from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tasks", "0029_public_roadmap")]

    operations = [
        migrations.AddField(
            model_name="task",
            name="sync_ci_required",
            field=models.BooleanField(default=False, db_default=False, help_text="Nach Abgleich ist grüne PR-CI erforderlich."),
        ),
    ]
