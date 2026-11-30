import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
    ]

    operations = [
        migrations.CreateModel(
            name='Sphere',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('chat_id', models.BigIntegerField(unique=True, verbose_name='ID чата')),
                ('title', models.CharField(max_length=255, verbose_name='название')),
                ('kind', models.CharField(choices=[('pending', 'ждёт ответа владельца'), ('sphere', 'сфера'), ('manager', 'менеджер'), ('ignored', 'не используется')], default='pending', max_length=16, verbose_name='тип')),
                ('slug', models.SlugField(blank=True, max_length=64, null=True, unique=True, verbose_name='папка')),
                ('question_message_id', models.BigIntegerField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'verbose_name': 'гиперчат',
                'verbose_name_plural': 'гиперчаты',
            },
        ),
        migrations.CreateModel(
            name='Topic',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('thread_id', models.BigIntegerField(default=0, verbose_name='ID темы')),
                ('title', models.CharField(max_length=255, verbose_name='название')),
                ('type', models.CharField(choices=[('pending', 'ждёт выбора типа'), ('project', 'проект'), ('specialist', 'специалист'), ('general', 'обычный чат сферы'), ('manager', 'менеджер')], default='pending', max_length=16, verbose_name='тип')),
                ('slug', models.SlugField(blank=True, default='', max_length=64, verbose_name='файл')),
                ('question_message_id', models.BigIntegerField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('sphere', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='topics', to='spheres.sphere')),
            ],
            options={
                'verbose_name': 'тема',
                'verbose_name_plural': 'темы',
                'constraints': [models.UniqueConstraint(fields=('sphere', 'thread_id'), name='uniq_topic_thread')],
            },
        ),
    ]
