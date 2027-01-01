from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0048_container_smoke_access"),
    ]

    operations = [
        migrations.AddField(
            model_name="application",
            name="dummy_profile",
            field=models.CharField(
                choices=[
                    ("WEB_MOCK", "Web-Mock"),
                    ("APEX", "Oracle APEX"),
                    ("DEVICE_SIM", "Gerätesimulation"),
                    ("IMAGES", "Bilder"),
                    ("NONE", "Kein Klick-Dummy"),
                ],
                default="NONE",
                db_default="NONE",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="projectstage",
            name="dummy_mode",
            field=models.CharField(
                choices=[("off", "Aus"), ("all", "Alle Tasks"), ("list", "Ausgewählte Tasks")],
                default="off",
                db_default="off",
                max_length=4,
            ),
        ),
        migrations.AddField(
            model_name="projectstage",
            name="dummy_task_numbers",
            field=models.JSONField(
                blank=True, default=list, db_default=[], help_text="TW-Nummern für den Klick-Dummy-Modus list.",
            ),
        ),
        migrations.AddConstraint(
            model_name="projectstage",
            constraint=models.CheckConstraint(
                condition=models.Q(dummy_mode="off") | ~(models.Q(role="PROD") | models.Q(stage_type="production")),
                name="projects_stage_prod_dummy_off",
            ),
        ),
    ]
