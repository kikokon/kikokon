from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0051_apex_preview"),
    ]

    operations = [
        migrations.AddField(
            model_name="application",
            name="simulator_ha_url",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                max_length=500,
                verbose_name="Home-Assistant-Testinstanz (URL)",
            ),
        ),
    ]
