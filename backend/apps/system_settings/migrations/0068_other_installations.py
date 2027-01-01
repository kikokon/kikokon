from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('system_settings', '0067_solo_mode'),
    ]

    operations = [
        migrations.AddField(
            model_name='systemsettings',
            name='organisation_name',
            field=models.CharField(blank=True, db_default='', default='', max_length=80),
        ),
        migrations.AddField(
            model_name='systemsettings',
            name='other_installations',
            field=models.JSONField(blank=True, db_default=[], default=list),
        ),
    ]
