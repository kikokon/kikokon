from django.db import migrations, models


def backfill_thread_numbers(apps, schema_editor):
    ProjectThread = apps.get_model('projects', 'ProjectThread')
    existing_max = ProjectThread.objects.aggregate(m=models.Max('thread_number'))['m'] or 0
    next_num = existing_max + 1
    for thread in ProjectThread.objects.filter(thread_number__isnull=True).order_by('created_at', 'id'):
        thread.thread_number = next_num
        thread.save(update_fields=['thread_number'])
        next_num += 1


class Migration(migrations.Migration):

    dependencies = [
        ('projects', '0012_projectthread_docs_generation_error_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='projectthread',
            name='thread_number',
            field=models.PositiveIntegerField(
                blank=True,
                db_index=True,
                null=True,
                unique=True,
                verbose_name='Thread-Nummer',
            ),
        ),
        migrations.RunPython(backfill_thread_numbers, migrations.RunPython.noop),
    ]
