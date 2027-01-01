import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("system_settings", "0060_migrate_write_password_to_admin_account"),
    ]

    operations = [
        migrations.CreateModel(
            name="WorkerCommandAuditLog",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("actor", models.CharField(db_index=True, max_length=150)),
                ("actor_role", models.CharField(blank=True, default="", max_length=32)),
                ("auth_via", models.CharField(blank=True, default="", max_length=32)),
                ("target_type", models.CharField(db_index=True, max_length=40)),
                ("target_id", models.CharField(db_index=True, max_length=64)),
                ("target_name", models.CharField(blank=True, default="", max_length=200)),
                ("field_name", models.CharField(db_index=True, max_length=80)),
                (
                    "action",
                    models.CharField(
                        choices=[("CREATE", "Angelegt"), ("UPDATE", "Geändert"), ("RESET", "Zurückgesetzt")],
                        default="UPDATE",
                        max_length=20,
                    ),
                ),
                ("old_value", models.TextField(blank=True, default="")),
                ("new_value", models.TextField(blank=True, default="")),
            ],
            options={
                "verbose_name": "Worker-Befehls-Audit",
                "verbose_name_plural": "Worker-Befehls-Audits",
                "ordering": ["-created_at"],
            },
        ),
    ]
