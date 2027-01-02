from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("projects", "0073_project_test_scopes")]

    operations = [
        migrations.AddField(
            model_name="projectrelease",
            name="unnumbered_promote_by",
            field=models.CharField(
                blank=True, db_default="", default="", max_length=150, verbose_name="Promote ohne Versionsnummer bestätigt von"),
        ),
    ]
