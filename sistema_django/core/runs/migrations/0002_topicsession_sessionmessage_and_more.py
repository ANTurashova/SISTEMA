import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0001_initial'),
        ('spheres', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='TopicSession',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('is_active', models.BooleanField(default=True)),
                ('summary', models.TextField(blank=True, default='')),
                ('summary_at', models.DateTimeField(blank=True, null=True)),
                ('compacted_messages', models.IntegerField(default=0)),
                ('compact_failed_window', models.IntegerField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('topic', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='sessions', to='spheres.topic')),
            ],
            options={
                'verbose_name': 'сессия',
                'verbose_name_plural': 'сессии',
            },
        ),
        migrations.CreateModel(
            name='SessionMessage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('role', models.CharField(choices=[('user', 'пользователь'), ('assistant', 'агент')], max_length=16)),
                ('telegram_message_id', models.BigIntegerField(blank=True, null=True)),
                ('text', models.TextField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('session', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='messages', to='runs.topicsession')),
            ],
            options={
                'ordering': ['id'],
            },
        ),
        migrations.AddConstraint(
            model_name='topicsession',
            constraint=models.UniqueConstraint(condition=models.Q(('is_active', True)), fields=('topic',), name='one_active_session_per_topic'),
        ),
    ]
