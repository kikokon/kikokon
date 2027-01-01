import uuid
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name='Project',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('name', models.CharField(max_length=200, verbose_name='Projektname')),
                ('description', models.TextField(blank=True, default='', verbose_name='Beschreibung')),
                ('git_url', models.URLField(blank=True, default='', verbose_name='Git Repository URL')),
                ('status', models.CharField(choices=[('ACTIVE', 'Aktiv'), ('ARCHIVED', 'Archiviert'), ('PLANNING', 'In Planung')], db_index=True, default='ACTIVE', max_length=20)),
                ('is_self', models.BooleanField(default=False, help_text='Schutzflag: KIKokon-eigenes Projekt darf nicht gelöscht werden.', verbose_name='Ist KIKokon selbst')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': 'Projekt',
                'verbose_name_plural': 'Projekte',
                'ordering': ['-created_at'],
            },
        ),
        migrations.CreateModel(
            name='ProjectStage',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('name', models.CharField(help_text="z. B. 'local-pc', 'raspberry-pi', 'cloud'", max_length=100, verbose_name='Stage-Name')),
                ('stage_type', models.CharField(choices=[('dev', 'Development'), ('staging', 'Staging'), ('production', 'Production'), ('custom', 'Benutzerdefiniert')], default='dev', max_length=20)),
                ('target_url', models.URLField(blank=True, default='', verbose_name='Ziel-URL')),
                ('docker_image', models.CharField(blank=True, default='', max_length=255, verbose_name='Docker Image')),
                ('portainer_webhook_url', models.URLField(blank=True, default='', verbose_name='Portainer Webhook URL')),
                ('is_active', models.BooleanField(default=True, verbose_name='Aktiv')),
                ('is_current', models.BooleanField(default=False, verbose_name='Aktuelle Stage')),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='stages', to='projects.project')),
            ],
            options={
                'verbose_name': 'Projekt-Stage',
                'verbose_name_plural': 'Projekt-Stages',
                'ordering': ['order', 'name'],
            },
        ),
        migrations.AlterUniqueTogether(
            name='projectstage',
            unique_together={('project', 'name')},
        ),
    ]
