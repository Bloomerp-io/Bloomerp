"""Preserve the user-approved access duration on each authorization code."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("bloomerp", "0127_integration_record_change"),
    ]

    operations = [
        migrations.AddField(
            model_name="oauthauthorizationcode",
            name="access_duration_days",
            field=models.PositiveSmallIntegerField(
                choices=[(7, "1 week"), (14, "2 weeks"), (30, "1 month (30 days)"), (90, "3 months (90 days)")],
                default=14,
            ),
        ),
    ]
