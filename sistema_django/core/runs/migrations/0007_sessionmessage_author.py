from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0006_agent_messages'),
    ]

    operations = [
        migrations.AddField(
            model_name='sessionmessage',
            name='author',
            field=models.CharField(blank=True, default='', max_length=64, verbose_name='автор'),
        ),
    ]
