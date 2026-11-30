from django.db import migrations, models


def name_existing_guests(apps, schema_editor):
    """У прежних гостевых сфер один гость: его имя — guest_name."""
    Sphere = apps.get_model("spheres", "Sphere")
    for sphere in Sphere.objects.exclude(guest_name=""):
        sphere.guest_names = {str(uid): sphere.guest_name for uid in sphere.guest_user_ids}
        sphere.save(update_fields=["guest_names"])


class Migration(migrations.Migration):

    dependencies = [
        ('spheres', '0005_guest_sphere'),
    ]

    operations = [
        migrations.AddField(
            model_name='sphere',
            name='guest_names',
            field=models.JSONField(blank=True, default=dict, verbose_name='имена гостей'),
        ),
        migrations.AddField(
            model_name='sphere',
            name='shared',
            field=models.BooleanField(default=False, verbose_name='общая'),
        ),
        migrations.RunPython(name_existing_guests, migrations.RunPython.noop),
    ]
