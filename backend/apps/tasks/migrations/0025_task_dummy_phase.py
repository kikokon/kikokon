from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tasks", "0024_backlog_grooming"),
    ]

    operations = [
        migrations.AddField(
            model_name="task",
            name="dummy_state",
            field=models.JSONField(
                blank=True,
                default=dict,
                db_default={},
                help_text="Klick-Dummy-Metadaten: archived_pr, dummy_release_id, switch_task_number, round, approved_by, approved_at.",
            ),
        ),
        migrations.AddField(
            model_name="task",
            name="ui_phase",
            field=models.CharField(
                blank=True,
                choices=[("", "Keine Klick-Dummy-Phase"), ("DUMMY", "Klick-Dummy"), ("UMSETZUNG", "Umsetzung")],
                default="",
                db_default="",
                max_length=9,
            ),
        ),
    ]
