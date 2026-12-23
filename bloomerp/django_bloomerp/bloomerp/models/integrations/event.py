"""One pending integration event per provider operation or Python subscriber."""

from __future__ import annotations

from datetime import timedelta
from functools import partial
from typing import ClassVar

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models, transaction
from django.utils import timezone

from bloomerp.integrations.definition import (
    IntegrationEventContext,
    OnRecordChange,
    RecordChangeContext,
)
from bloomerp.integrations.registry import (
    INTEGRATION_EVENT_HANDLER_REGISTRY,
    INTEGRATION_REGISTRY,
)
from bloomerp.permissions.manager import UserPolicyManager

from .base import IntegrationModel
from .connection import BloomerpIntegrationConnection
from .grant import BloomerpIntegrationGrant


class BloomerpIntegrationEvent(IntegrationModel):
    """Keep one unit of work until it succeeds or its original binding disappears.

    Record changes target operation_id directly. An explicit emit creates a row
    per handler_id with a shared event_id. The row ID identifies a single delivery.
    """

    connection = models.ForeignKey(
        "bloomerp.BloomerpIntegrationConnection", on_delete=models.CASCADE
    )
    grant = models.ForeignKey(
        "bloomerp.BloomerpIntegrationGrant", on_delete=models.CASCADE
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    operation_id = models.CharField(max_length=255)
    event_type = models.CharField(max_length=255)
    handler_id = models.TextField(blank=True, default="")
    event_id = models.UUIDField(null=True, blank=True)
    occurred_at = models.DateTimeField(default=timezone.now)
    record_id = models.CharField(max_length=255, blank=True)
    snapshot = models.JSONField(encoder=DjangoJSONEncoder, default=dict)
    origins = models.JSONField(default=list)
    available_at = models.DateTimeField(default=timezone.now, db_index=True)
    attempts = models.PositiveIntegerField(default=0)

    class Meta(IntegrationModel.Meta):
        db_table = "bloomerp_integration_event"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["connection", "operation_id", "record_id", "datetime_created"],
                name="blp_change_record_order",
            )
        ]

    def enqueue(self, using: str) -> None:
        """Insert alongside the originating writes and wake the worker after commit."""
        from bloomerp.integrations.execution import dispatch_event

        self.save(using=using, force_insert=True)
        delivery_id = str(self.pk)

        def wake_worker() -> None:
            """Dispatch the committed row and leave it queued if the broker is down."""
            dispatch_event(delivery_id, using)

        transaction.on_commit(wake_worker, using=using, robust=True)

    def retry_later(self) -> None:
        """Back off for up to an hour without rescheduling an already handled attempt."""
        type(self).objects.using(self._state.db).filter(
            pk=self.pk, attempts=self.attempts
        ).update(
            attempts=self.attempts + 1,
            available_at=timezone.now()
            + timedelta(minutes=min(60, 2 ** min(6, self.attempts))),
        )

    def _notify(self, connection: BloomerpIntegrationConnection) -> None:
        """Resolve the original subscriber and load the current subject under the actor's permissions."""
        handler = INTEGRATION_EVENT_HANDLER_REGISTRY.get(self.handler_id)
        if (
            handler is None
            or handler.integration_id != connection.integration_id
            or handler.event_type != self.event_type
        ):
            return
        event = connection.grant.definition.get_event(self.event_type)
        if event is None:
            return
        subject = None
        if event.model is not None and self.record_id:
            subject = (
                event.model._default_manager.using(self._state.db)
                .filter(pk=self.record_id)
                .first()
            )
            if subject is not None and not UserPolicyManager(
                self.actor
            ).has_access_to_object(subject, "view"):
                raise PermissionDenied("The event subject is unavailable.")
        handler.handler(
            IntegrationEventContext(
                integration_id=connection.integration_id,
                event_type=self.event_type,
                event_id=str(self.event_id),
                occurred_at=self.occurred_at,
                delivery_id=str(self.pk),
                attempt=self.attempts + 1,
                connection=connection,
                operation_id=self.operation_id,
                actor=self.actor,
                instance=subject,
                data=self.snapshot,
            )
        )

    def deliver(self) -> None:
        """Deliver under the connection lock and preserve provider write order per record."""
        from bloomerp.integrations.execution import operation_origin, publish_event

        database = self._state.db
        connection = self.connection
        if (
            connection.content_object is None
            or connection.grant_id != self.grant_id
            or connection.grant.status != BloomerpIntegrationGrant.Status.ACTIVE
        ):
            self.delete()
            return
        connection._check_actor(self.actor)
        if not self.handler_id:
            definition = INTEGRATION_REGISTRY.get(connection.integration_id)
            operation = (
                definition.get_operation(self.operation_id) if definition else None
            )
            if (
                not isinstance(operation, OnRecordChange)
                or self.event_type not in operation.events
            ):
                self.delete()
                return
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
            if locked is None:
                return
            queue = type(self).objects.using(database)
            if self.handler_id:
                queue = queue.filter(pk=self.pk)
            else:
                queue = queue.filter(
                    connection_id=connection.pk,
                    operation_id=self.operation_id,
                    record_id=self.record_id,
                    handler_id="",
                )
            pending = queue.order_by("datetime_created", "pk").first()
            if (
                pending is None
                or pending.pk != self.pk
                or pending.attempts != self.attempts
                or pending.available_at > timezone.now()
            ):
                return
            locked._check_actor(self.actor)
            with operation_origin(locked, self.actor, origins=tuple(self.origins)):
                if self.handler_id:
                    self._notify(locked)
                else:
                    operation.handler(
                        RecordChangeContext(
                            _publisher=partial(
                                publish_event, locked, self.actor, self.operation_id
                            ),
                            instance=locked.content_object,
                            actor=self.actor,
                            resource_id=locked.external_resource_id,
                            credential=credential,
                            event=self.event_type,
                            event_id=str(self.pk),
                            record_id=self.record_id,
                            snapshot=self.snapshot,
                        )
                    )
            pending.delete()
