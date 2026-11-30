from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('integrations', '0001_initial'),
    ]

    operations = [
        migrations.AlterField(
            model_name='pendingaction',
            name='kind',
            field=models.CharField(choices=[('create', 'создать'), ('update', 'изменить'), ('delete', 'удалить'), ('transition', 'сменить статус'), ('comment', 'комментарий')], max_length=16),
        ),
    ]
