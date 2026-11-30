from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0002_topicsession_sessionmessage_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='taskrun',
            name='input_media',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
