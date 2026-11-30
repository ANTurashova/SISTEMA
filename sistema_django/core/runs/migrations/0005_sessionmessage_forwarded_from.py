from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("runs", "0004_sessionmessage_sent_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessionmessage",
            name="forwarded_from",
            field=models.TextField("переслано от", blank=True, default=""),
        ),
    ]
