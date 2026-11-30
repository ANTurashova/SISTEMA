from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0005_sessionmessage_forwarded_from'),
    ]

    operations = [
        migrations.AddField(
            model_name='sessionmessage',
            name='from_agent',
            field=models.TextField(blank=True, default='', verbose_name='от агента'),
        ),
        migrations.AlterField(
            model_name='taskrun',
            name='kind',
            field=models.CharField(choices=[('answer', 'ответ'), ('intro', 'знакомство в новой теме'), ('compact', 'сжатие разговора'), ('ask', 'вопрос от другого агента')], default='answer', max_length=16),
        ),
    ]
