from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0003_taskrun_input_media'),
    ]

    operations = [
        migrations.AddField(
            model_name='sessionmessage',
            name='sent_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='отправлено в Telegram'),
        ),
    ]
