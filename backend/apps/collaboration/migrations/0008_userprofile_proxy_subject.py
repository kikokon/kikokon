from django.db import migrations, models


class Migration(migrations.Migration):
    """Rein additiv: Eine ältere Version kennt die Spalte nicht und lässt sie bei neuen Zeilen leer (NULL)."""

    dependencies = [("collaboration", "0007_comment_author_authenticated")]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="proxy_subject",
            field=models.CharField(blank=True, max_length=255, null=True, unique=True),
        ),
    ]
