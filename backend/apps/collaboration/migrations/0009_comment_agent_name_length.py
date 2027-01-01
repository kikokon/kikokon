from django.db import migrations, models


class Migration(migrations.Migration):
    """Nur länger: Eine ältere Version liest und schreibt die Spalte unverändert weiter."""

    dependencies = [("collaboration", "0008_userprofile_proxy_subject")]

    operations = [
        migrations.AlterField(
            model_name="comment",
            name="agent_name",
            field=models.CharField(blank=True, default="", max_length=150),
        ),
    ]
