import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('spheres', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='ProcessedUpdate',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('update_id', models.BigIntegerField(unique=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name='TaskRun',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(choices=[('answer', 'ответ'), ('intro', 'знакомство в новой теме'), ('compact', 'сжатие разговора')], default='answer', max_length=16)),
                ('status', models.CharField(choices=[('queued', 'в очереди'), ('running', 'выполняется'), ('completed', 'готово'), ('failed', 'ошибка'), ('cancelled', 'отменён'), ('interrupted', 'прерван перезапуском')], default='queued', max_length=16)),
                ('input_message_ids', models.JSONField(blank=True, default=list)),
                ('model', models.CharField(blank=True, default='', max_length=64)),
                ('reasoning_effort', models.CharField(blank=True, default='', max_length=16)),
                ('error_kind', models.CharField(blank=True, default='', max_length=32)),
                ('error_text', models.TextField(blank=True, default='')),
                ('sent_message_ids', models.JSONField(blank=True, default=list)),
                ('memory_changes', models.JSONField(blank=True, default=list)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('started_at', models.DateTimeField(blank=True, null=True)),
                ('finished_at', models.DateTimeField(blank=True, null=True)),
                ('duration_ms', models.IntegerField(blank=True, null=True)),
                ('parent_run', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to='runs.taskrun')),
                ('topic', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='runs', to='spheres.topic')),
            ],
            options={
                'verbose_name': 'запуск',
                'verbose_name_plural': 'запуски',
                'ordering': ['-created_at'],
            },
        ),
        migrations.CreateModel(
            name='UsageRecord',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('agent_kind', models.CharField(max_length=16)),
                ('model', models.CharField(max_length=64)),
                ('input_tokens', models.IntegerField(default=0)),
                ('cached_input_tokens', models.IntegerField(default=0)),
                ('output_tokens', models.IntegerField(default=0)),
                ('reasoning_tokens', models.IntegerField(default=0)),
                ('source', models.CharField(choices=[('reported', 'точно (от Codex)'), ('estimated', 'оценка')], max_length=16)),
                ('duration_ms', models.IntegerField(default=0)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('run', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='usage', to='runs.taskrun')),
                ('sphere', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to='spheres.sphere')),
                ('topic', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to='spheres.topic')),
            ],
            options={
                'verbose_name': 'расход',
                'verbose_name_plural': 'расход',
                'ordering': ['-created_at'],
            },
        ),
    ]
