from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('spheres', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='topic',
            name='model_key',
            field=models.CharField(blank=True, default='', max_length=64, verbose_name='модель'),
        ),
        migrations.AddField(
            model_name='topic',
            name='reasoning_effort',
            field=models.CharField(blank=True, default='', max_length=16, verbose_name='сила размышлений'),
        ),
    ]
