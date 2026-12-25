from django.db import migrations, models


class Migration(migrations.Migration):
    """TW-513: Am Lauf steht, ob Kommentare als Prompt-Kontext mitgingen.

    Bestehende Läufe bleiben leer (unbekannt; vor TW-513 gingen Kommentare automatisch mit),
    neue Läufe bekommen den Standard „nein“. Rein additiv, abwärtskompatibel.
    """

    dependencies = [
        ("ai_assistant", "0025_run_incidents"),
    ]

    operations = [
        migrations.AddField(
            model_name="agentexecutionrun",
            name="include_comments",
            field=models.BooleanField(null=True, blank=True, verbose_name="Kommentare mitgegeben"),
        ),
        migrations.AlterField(
            model_name="agentexecutionrun",
            name="include_comments",
            field=models.BooleanField(null=True, blank=True, default=False, verbose_name="Kommentare mitgegeben"),
        ),
    ]
