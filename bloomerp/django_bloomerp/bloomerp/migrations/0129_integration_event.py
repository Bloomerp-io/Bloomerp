"""Generalize the existing outbox while retaining delivery IDs and retry order."""

from typing import ClassVar

from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.utils import timezone


def preserve_occurred_at(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Use the original capture time for record changes queued before this migration."""
    events = apps.get_model("bloomerp", "BloomerpIntegrationEvent")
    events.objects.using(schema_editor.connection.alias).update(
        occurred_at=models.F("datetime_created")
    )


def check_pending_handlers(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Prevent a downgrade from converting pending handler calls to provider writes."""
    events = apps.get_model("bloomerp", "BloomerpIntegrationEvent")
    if (
        events.objects.using(schema_editor.connection.alias)
        .exclude(handler_id="")
        .exists()
    ):
        raise RuntimeError("Drain pending integration handlers before downgrading.")


class Migration(migrations.Migration):
    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("bloomerp", "0128_oauth_access_duration")
    ]
    operations: ClassVar[list[migrations.operations.base.Operation]] = [
        migrations.RenameModel(
            "BloomerpIntegrationRecordChange", "BloomerpIntegrationEvent"
        ),
        migrations.AlterModelTable(
            "bloomerpintegrationevent", "bloomerp_integration_event"
        ),
        migrations.RenameField("bloomerpintegrationevent", "event", "event_type"),
        migrations.AlterField(
            "bloomerpintegrationevent", "event_type", models.CharField(max_length=255)
        ),
        migrations.AlterField(
            "bloomerpintegrationevent",
            "record_id",
            models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            "bloomerpintegrationevent",
            "handler_id",
            models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            "bloomerpintegrationevent",
            "event_id",
            models.UUIDField(blank=True, null=True),
        ),
        migrations.AddField(
            "bloomerpintegrationevent",
            "occurred_at",
            models.DateTimeField(default=timezone.now),
        ),
        migrations.RunPython(preserve_occurred_at, check_pending_handlers),
    ]
