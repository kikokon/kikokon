from django.db import migrations, models


def backfill_task_numbers(apps, schema_editor):
    Task = apps.get_model('tasks', 'Task')
    existing_max = Task.objects.aggregate(m=models.Max('task_number'))['m'] or 0
    next_num = existing_max + 1
    for task in Task.objects.filter(task_number__isnull=True).order_by('created_at', 'id'):
        task.task_number = next_num
        task.save(update_fields=['task_number'])
        next_num += 1


class Migration(migrations.Migration):

    dependencies = [
        ('tasks', '0012_alter_task_category_alter_task_required_skill'),
    ]

    operations = [
        migrations.AddField(
            model_name='task',
            name='task_number',
            field=models.PositiveIntegerField(
                blank=True,
                db_index=True,
                null=True,
                unique=True,
                verbose_name='Task-Nummer',
            ),
        ),
        migrations.RunPython(backfill_task_numbers, migrations.RunPython.noop),
    ]
