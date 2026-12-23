from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("collaboration", "0006_whiteboard")]

    operations = [
        migrations.AddField(
            model_name="comment",
            name="author_authenticated",
            field=models.BooleanField(default=False),
        ),
    ]
