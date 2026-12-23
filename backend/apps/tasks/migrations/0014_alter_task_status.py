from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tasks', '0013_task_task_number'),
    ]

    operations = [
        migrations.AlterField(
            model_name='task',
            name='status',
            field=models.CharField(
                choices=[
                    ('TODO', 'To Do'),
                    ('REFINEMENT', 'Spezifikation / Schärfung'),
                    ('IN_PROGRESS', 'In Bearbeitung'),
                    ('REVIEW', 'Review / Prüfung'),
                    ('APPROVED', 'Freigegeben (Rollout)'),
                    ('BLOCKED', 'Blockiert'),
                    ('DONE', 'Abgeschlossen'),
                    ('WONT_DO', "Verworfen / Won't Do"),
                ],
                db_index=True,
                default='TODO',
                max_length=20,
            ),
        ),
    ]
