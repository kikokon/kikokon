# TW-426: Reine Zustands-Migration ohne Datenbank-Schemaänderung.
# Das Feld `external_ticket_id` nutzt weiterhin die bestehende Spalte `helix_ticket_id`.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('servicedesk', '0002_servicedeskticket_archived_at_and_more'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                migrations.AlterModelOptions(
                    name='servicedeskticket',
                    options={
                        'ordering': ['-created_at'],
                        'verbose_name': 'Service-Desk-Ticket',
                        'verbose_name_plural': 'Service-Desk-Tickets',
                    },
                ),
                migrations.RenameField(
                    model_name='servicedeskticket',
                    old_name='helix_ticket_id',
                    new_name='external_ticket_id',
                ),
                migrations.AlterField(
                    model_name='servicedeskticket',
                    name='external_ticket_id',
                    field=models.CharField(
                        db_column='helix_ticket_id',
                        help_text='z. B. INC00001048291 oder TICKET-42',
                        max_length=50,
                        unique=True,
                        verbose_name='Externe Ticket-ID',
                    ),
                ),
                migrations.AlterField(
                    model_name='servicedeskticket',
                    name='project',
                    field=models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='service_desk_tickets',
                        to='projects.project',
                        verbose_name='Zugeordnetes Projekt',
                    ),
                ),
                migrations.AlterField(
                    model_name='servicedeskticket',
                    name='created_task',
                    field=models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='origin_tickets',
                        to='tasks.task',
                        verbose_name='Erstellter Entwicklungs-Task',
                    ),
                ),
            ],
        ),
    ]
