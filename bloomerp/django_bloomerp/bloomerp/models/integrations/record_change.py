"""Transactional outbox for committed local changes awaiting provider delivery."""

from __future__ import annotations

from typing import ClassVar

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models, transaction
from django.utils import timezone

from bloomerp.integrations.definition import (
    INTEGRATION_REGISTRY,
    OnRecordChange,
    RecordChangeContext,
)

from .base import IntegrationModel


class BloomerpIntegrationRecordChange(IntegrationModel):
    """Keep the original actor, destination and captured values until delivery succeeds."""

    connection = models.ForeignKey(
        "bloomerp.BloomerpIntegrationConnection", on_delete=models.CASCADE
    )
    grant = models.ForeignKey(
        "bloomerp.BloomerpIntegrationGrant", on_delete=models.CASCADE
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    operation_id = models.CharField(max_length=255)
    event = models.CharField(max_length=8)
    record_id = models.CharField(max_length=255)
    snapshot = models.JSONField(encoder=DjangoJSONEncoder, default=dict)
    origins = models.JSONField(default=list)
    available_at = models.DateTimeField(default=timezone.now, db_index=True)
    attempts = models.PositiveIntegerField(default=0)

    class Meta(IntegrationModel.Meta):
        db_table = "bloomerp_integration_record_change"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["connection", "operation_id", "record_id", "datetime_created"],
                name="blp_change_record_order",
            )
        ]

    def deliver(self) -> None:
        """Deliver once locally under a connection lock, preserving the event ID across retries."""
        from bloomerp.integrations.execution import operation_origin

        from .connection import BloomerpIntegrationConnection
        from .grant import BloomerpIntegrationGrant

        database = self._state.db
        connection = self.connection
        definition = INTEGRATION_REGISTRY.get(connection.integration_id)
        operation = definition.get_operation(self.operation_id) if definition else None
        if (
            not isinstance(operation, OnRecordChange)
            or self.event not in operation.events
        ):
            self.delete()
            return
        if (
            connection.content_object is None
            or connection.grant_id != self.grant_id
            or connection.grant.status != BloomerpIntegrationGrant.Status.ACTIVE
        ):
            self.delete()
            return
        connection._check_actor(self.actor)
        # Rotation must commit even if the provider handler subsequently fails.
        credential = connection.grant.credential_for(
            operation.credential_name, operation.required_scopes
        )
        with transaction.atomic(using=database):
            locked = (
                BloomerpIntegrationConnection.objects.using(database)
                .select_for_update()
                .filter(
                    pk=connection.pk,
                    grant_id=self.grant_id,
                    grant__status=BloomerpIntegrationGrant.Status.ACTIVE,
                )
                .first()
            )
            pending = (
                type(self)
                .objects.using(database)
                .filter(
                    connection_id=connection.pk,
                    operation_id=self.operation_id,
                    record_id=self.record_id,
                )
                .order_by("datetime_created", "pk")
                .first()
            )
            if (
                locked is None
                or pending is None
                or pending.pk != self.pk
                or pending.available_at > timezone.now()
            ):
                return
            locked._check_actor(self.actor)
            with operation_origin(locked, self.actor, origins=tuple(self.origins)):
                operation.handler(
                    RecordChangeContext(
                        instance=locked.content_object,
                        actor=self.actor,
                        resource_id=locked.external_resource_id,
                        credential=credential,
                        event=self.event,
                        event_id=str(self.pk),
                        record_id=self.record_id,
                        snapshot=self.snapshot,
                    )
                )
            pending.delete()
