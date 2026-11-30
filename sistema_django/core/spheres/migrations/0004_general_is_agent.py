"""General — такой же агент, как остальные темы: своя папка agents/general/.

Папку создаёт бот при старте (services.ensure_all_agents).
"""
from django.db import migrations, models


def general_to_agent(apps, schema_editor):
    Topic = apps.get_model("spheres", "Topic")
    Topic.objects.filter(thread_id=0).update(type="agent", slug="general")
    Topic.objects.exclude(thread_id=0).update(type="agent")


def back(apps, schema_editor):
    Topic = apps.get_model("spheres", "Topic")
    Topic.objects.filter(thread_id=0).update(type="general", slug="")


class Migration(migrations.Migration):

    dependencies = [
        ("spheres", "0003_topic_agents"),
    ]

    operations = [
        migrations.AlterField(
            model_name="topic",
            name="type",
            field=models.CharField(choices=[("agent", "агент")], default="agent", max_length=16,
                                   verbose_name="тип"),
        ),
        migrations.RunPython(general_to_agent, back),
    ]
