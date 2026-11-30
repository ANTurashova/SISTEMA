import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('spheres', '0005_guest_sphere'),
    ]

    operations = [
        migrations.CreateModel(
            name='PendingAction',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('service', models.CharField(default='calendar', max_length=32)),
                ('kind', models.CharField(choices=[('create', 'создать событие'), ('update', 'изменить событие'), ('delete', 'удалить событие')], max_length=16)),
                ('payload', models.JSONField(default=dict)),
                ('preview', models.TextField()),
                ('status', models.CharField(choices=[('pending', 'ждёт кнопки'), ('running', 'выполняется'), ('done', 'сделано'), ('cancelled', 'отменено'), ('failed', 'ошибка')], default='pending', max_length=16)),
                ('message_id', models.BigIntegerField(blank=True, null=True)),
                ('result', models.JSONField(blank=True, default=dict)),
                ('error', models.TextField(blank=True, default='')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('decided_at', models.DateTimeField(blank=True, null=True)),
                ('topic', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='pending_actions', to='spheres.topic')),
            ],
            options={
                'verbose_name': 'действие во внешнем сервисе',
                'verbose_name_plural': 'действия во внешних сервисах',
                'ordering': ['-id'],
            },
        ),
    ]
