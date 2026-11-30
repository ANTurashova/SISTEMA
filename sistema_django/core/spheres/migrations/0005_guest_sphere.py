from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('spheres', '0004_general_is_agent'),
    ]

    operations = [
        migrations.AddField(
            model_name='sphere',
            name='guest_name',
            field=models.CharField(blank=True, default='', max_length=64, verbose_name='гость'),
        ),
        migrations.AddField(
            model_name='sphere',
            name='guest_user_ids',
            field=models.JSONField(blank=True, default=list, verbose_name='Telegram ID гостей'),
        ),
    ]
