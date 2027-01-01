import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('projects', '0002_seed_antigravity'),
        ('tasks', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='task',
            name='project',
            field=models.ForeignKey(
                blank=True,
                help_text='Optionale Zuordnung zu einem Projekt',
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='tasks',
                to='projects.project',
                verbose_name='Projekt',
            ),
        ),
        migrations.AddField(
            model_name='task',
            name='target_stage',
            field=models.ForeignKey(
                blank=True,
                help_text='Für welche Stage ist dieser Task relevant?',
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='tasks',
                to='projects.projectstage',
                verbose_name='Ziel-Stage',
            ),
        ),
    ]
