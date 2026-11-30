from typing import ClassVar

from django.db import migrations, models
from django.db.migrations.operations.base import Operation

from bloomerp.models.tutorial.tutorial import validate_tutorial_required_access


class Migration(migrations.Migration):
    """Store optional serialized access requirements on tutorials."""

    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("bloomerp", "0118_booking_link_email_settings")
    ]

    operations: ClassVar[list[Operation]] = [
        migrations.AddField(
            model_name="tutorial",
            name="required_access",
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text="Learners must already have these permissions to start this tutorial.",
                validators=[validate_tutorial_required_access],
                verbose_name="Required access",
            ),
        ),
    ]
