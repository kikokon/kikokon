from django.db import migrations, models


def enable_existing_workers(apps, schema_editor):
    worker = apps.get_model("ai_assistant", "Worker")
    worker.objects.using(schema_editor.connection.alias).update(auto_ensure_repo=True)


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0038_worker_metrics"),
        ("projects", "0073_project_test_scopes"),
    ]

    operations = [
        migrations.AddField(
            model_name="worker",
            name="auto_ensure_repo",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.RunPython(enable_existing_workers, migrations.RunPython.noop),
        migrations.CreateModel(
            name="WorkerRepoSetup",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("started_at", models.DateTimeField()),
                ("status", models.CharField(max_length=10)),
                ("message", models.TextField(blank=True)),
                ("project", models.ForeignKey(on_delete=models.CASCADE, to="projects.project")),
                ("worker", models.ForeignKey(on_delete=models.CASCADE, to="ai_assistant.worker")),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("worker", "project"), name="worker_repo_setup_unique")],
            },
        ),
    ]
