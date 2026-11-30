from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0007_sessionmessage_author'),
    ]

    operations = [
        migrations.AlterField(
            model_name='taskrun',
            name='kind',
            field=models.CharField(choices=[('answer', 'ответ'), ('intro', 'знакомство в новой теме'), ('compact', 'сжатие разговора'), ('ask', 'вопрос от другого агента'), ('emoji', 'описание пака смайлов')], default='answer', max_length=16),
        ),
    ]
