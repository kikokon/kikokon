from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0047_agentexecutionrun_audit"),
    ]

    operations = [
        # Bestehende Bindungen bleiben None: Bei ihnen ist nicht bekannt, in welchem Repo der Worktree liegt.
        migrations.AddField(
            model_name="taskworkerbinding",
            name="repo_path",
            field=models.CharField(blank=True, max_length=500, null=True),
        ),
    ]
