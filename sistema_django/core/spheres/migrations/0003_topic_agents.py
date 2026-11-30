"""Все темы — агенты: General — главный агент гиперчата, остальные — агенты со своей папкой.

Папки агентов (agents/<slug>/) создаёт команда migrate_agents и сам бот при первом сообщении.
"""
from django.db import migrations, models


def to_agents(apps, schema_editor):
    Topic = apps.get_model("spheres", "Topic")
    Topic.objects.filter(thread_id=0).update(type="general", slug="")
    Topic.objects.exclude(thread_id=0).update(type="agent")


def back(apps, schema_editor):
    Topic = apps.get_model("spheres", "Topic")
    Topic.objects.filter(sphere__kind="manager").update(type="manager")
    Topic.objects.filter(sphere__kind="sphere", type="agent").update(type="specialist")


class Migration(migrations.Migration):

    dependencies = [
        ("spheres", "0002_topic_model"),
    ]

    operations = [
        migrations.AlterField(
            model_name="topic",
            name="type",
            field=models.CharField(choices=[("general", "главный агент"), ("agent", "агент")],
                                   default="agent", max_length=16, verbose_name="тип"),
        ),
        migrations.AlterField(
            model_name="topic",
            name="slug",
            field=models.SlugField(blank=True, default="", max_length=64, verbose_name="папка агента"),
        ),
        migrations.RunPython(to_agents, back),
    ]
