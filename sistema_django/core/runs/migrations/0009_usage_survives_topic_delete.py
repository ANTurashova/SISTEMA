import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0008_taskrun_kind_emoji'),
    ]

    operations = [
        migrations.AlterField(
            model_name='usagerecord',
            name='run',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='usage', to='runs.taskrun'),
        ),
    ]
