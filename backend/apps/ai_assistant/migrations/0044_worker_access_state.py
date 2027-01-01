from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("ai_assistant", "0043_worker_scaling_state")]

    operations = [
        migrations.AddField(
            model_name="worker",
            name="access_state",
            field=models.CharField(blank=True, db_default="", default="", editable=False, max_length=12),
        ),
    ]
