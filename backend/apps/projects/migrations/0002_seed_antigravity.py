from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('projects', '0001_initial'),
    ]

    operations = [
        # Startdaten wurden aus Migrationen gelöst (TW-427):
        # Neue Installationen überspringen den Datenschritt; bestehende Datenbanken behalten ihre Daten.
        migrations.RunPython(migrations.RunPython.noop, migrations.RunPython.noop),
    ]
