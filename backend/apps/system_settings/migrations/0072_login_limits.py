from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("system_settings", "0071_repo_context_max_bytes")]

    operations = [
        migrations.AddField(
            model_name="systemsettings",
            name=name,
            field=models.PositiveIntegerField(default=value, db_default=value),
        )
        for name, value in (
            ("login_address_limit", 30),
            ("login_pair_limit", 5),
            ("login_window_seconds", 15),
        )
    ] + [
        migrations.CreateModel(
            name="LoginAttempt",
            fields=[
                ("key", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("expires", models.BigIntegerField(db_index=True)),
                ("count", models.PositiveIntegerField(default=0)),
            ],
        ),
    ]
