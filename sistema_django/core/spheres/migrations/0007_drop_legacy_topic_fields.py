from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('spheres', '0006_shared_guest_sphere'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='topic',
            name='question_message_id',
        ),
        migrations.RemoveField(
            model_name='topic',
            name='type',
        ),
    ]
