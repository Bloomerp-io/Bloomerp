"""Connections between provider resources and local records."""

from __future__ import annotations

import json
from collections.abc import Iterable
from functools import partial
from hashlib import sha256
from typing import ClassVar, Literal

from django import forms
from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, router, transaction
from django.utils.translation import gettext_lazy as _

from bloomerp.integrations.definition import (
    AuthorizationResult,
    BloomerpIntegrationDefinition,
    ConnectionSyncContext,
    ExternalResource,
    OnWebhook,
    RecordSyncContext,
    Synchronization,
    SyncResult,
    WebhookContext,
    WebhookEvent,
)
from bloomerp.permissions.manager import UserPolicyManager

from .base import IntegrationModel, IntegrationOwnershipQuerySet
from .grant import BloomerpIntegrationGrant


class BloomerpIntegrationConnection(IntegrationModel):
    """Link a target to its shared grant or to one grant per personal owner."""

    objects = IntegrationOwnershipQuerySet.as_manager()

    integration_id = models.CharField(
        max_length=255,
        editable=False,
        help_text=_(
            "Integration copied from the grant to enforce target uniqueness across grants."
        ),
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        null=True,
        blank=True,
        editable=False,
        help_text=_(
            "Personal owner copied from the grant. Empty for a shared connection."
        ),
    )

    grant = models.ForeignKey(
        BloomerpIntegrationGrant,
        on_delete=models.CASCADE,
        related_name="connections",
        help_text=_("Provider grant used when synchronizing this resource."),
    )
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        related_name="+",
        help_text=_(
            "Django model of the local record created or selected during connection."
        ),
    )
    object_id = models.CharField(
        max_length=255,
        help_text=_("Primary key of the connected local record, stored as text."),
    )
    content_object = GenericForeignKey("content_type", "object_id")
    external_resource_id = models.CharField(
        max_length=255,
        help_text=_(
            "Verified provider resource ID matched when reconnecting this record."
        ),
    )

    checkpoints = models.JSONField(
        default=dict,
        editable=False,
        help_text=_("Last successful resume position by synchronization ID."),
    )
    webhook_receipts = models.JSONField(
        default=dict,
        editable=False,
        help_text=_("Most recent 512 processed event keys per webhook operation."),
    )

    class Meta(IntegrationModel.Meta):
        db_table = "bloomerp_integration_connection"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["content_type", "object_id", "integration_id"],
                condition=models.Q(owner__isnull=True),
                name="blp_shared_connection_target",
            ),
            models.UniqueConstraint(
                fields=["content_type", "object_id", "integration_id", "owner"],
                condition=models.Q(owner__isnull=False),
                name="blp_personal_connection_target",
            ),
            models.UniqueConstraint(
                fields=["grant", "external_resource_id"],
                name="blp_connection_grant_resource",
            ),
        ]

    def __str__(self) -> str:
        """Label the connection without fetching the target record or grant."""
        return f"Integration connection {self.pk}"

    @classmethod
    def for_target(
        cls,
        definition: BloomerpIntegrationDefinition,
        target: models.Model,
        actor: AbstractBaseUser,
    ) -> BloomerpIntegrationConnection | None:
        """Find the shared or acting user's personal binding for this target."""
        return (
            cls.objects.select_related("grant")
            .filter(
                integration_id=definition.id,
                content_type=ContentType.objects.get_for_model(target),
                object_id=str(target.pk),
                owner=actor if definition.connection_mode == "personal" else None,
            )
            .first()
        )

    @classmethod
    @transaction.atomic
    def connect(
        cls,
        definition: BloomerpIntegrationDefinition,
        authorization: AuthorizationResult,
        resource_id: str,
        *,
        actor: AbstractBaseUser,
        target: models.Model | None = None,
    ) -> BloomerpIntegrationConnection:
        """Connect a verified resource, reusing its local record and enforcing the actor's write access."""
        from bloomerp.celery.utils import is_celery_available
        from bloomerp.integrations.execution import (
            automatic_operation,
            run_connection_sync,
        )

        resource = next(
            (
                item
                for item in authorization.resources
                if item.external_id == resource_id
            ),
            None,
        )
        if resource is None or not resource_id or not actor.is_active:
            raise PermissionDenied("Select a verified resource.")
        target = cls._resolve_target(definition, resource, actor, target)
        grant = BloomerpIntegrationGrant.from_authorization(
            definition, authorization.grant, actor
        )
        connection, _ = cls.objects.select_for_update().get_or_create(
            integration_id=definition.id,
            owner=grant.owner,
            content_type=ContentType.objects.get_for_model(target),
            object_id=str(target.pk),
            defaults={
                "grant": grant,
                "external_resource_id": resource_id,
                "created_by": actor,
            },
        )
        if connection.external_resource_id != resource_id:
            raise PermissionDenied(
                "This record is already bound to another provider resource."
            )
        if connection.grant_id != grant.pk:
            previous = connection.grant
            connection.grant = grant
            connection.external_resource_id = resource_id
            connection.checkpoints = {}
            connection.webhook_receipts = {}
            connection.save(
                update_fields=[
                    "grant",
                    "external_resource_id",
                    "checkpoints",
                    "webhook_receipts",
                ]
            )
            connection.webhook_subscriptions.all().delete()
            previous.revoke_if_unused()
        for declaration in definition.operations:
            operation = automatic_operation(declaration)
            if operation and operation.on_connect:
                dispatch = (
                    run_connection_sync.delay
                    if is_celery_available()
                    else run_connection_sync
                )
                transaction.on_commit(
                    partial(dispatch, str(connection.pk), operation.id, "on_connect")
                )
        return connection

    @staticmethod
    def _resolve_target(
        definition: BloomerpIntegrationDefinition,
        resource: ExternalResource,
        actor: AbstractBaseUser,
        target: models.Model | None,
    ) -> models.Model:
        """Match a verified provider identity, applying only fields the actor can write."""
        model = definition.model
        resource_id = resource.external_id
        identity = {definition.identity_field: resource_id}
        if target is not None and (
            not isinstance(target, model)
            or str(getattr(target, definition.identity_field)) != resource_id
        ):
            raise PermissionDenied("The verified resource does not match this record.")
        policy = UserPolicyManager(actor)
        values = dict(resource.values)
        if definition.identity_field in values:
            raise ValidationError("Supply the provider identity through external_id.")
        fields = {
            f.name: f
            for f in model._meta.concrete_fields
            if f.editable and not f.primary_key
        }
        if values.keys() - fields.keys():
            raise ValidationError(
                "The provider supplied an unknown or read-only target field."
            )
        attributes = {fields[name].attname: value for name, value in values.items()}
        targets = model._default_manager.select_for_update()
        created = False
        if target is not None:
            target = targets.get(pk=target.pk, **identity)
        else:
            # Personal grants can discover the same new resource concurrently. Models
            # with a non-unique identity field need a common lock before matching it.
            if not model._meta.get_field(definition.identity_field).unique:
                content_type = ContentType.objects.get_for_model(model)
                ContentType.objects.select_for_update().get(pk=content_type.pk)
            try:
                target = targets.get(**identity)
            except model.DoesNotExist:
                target = None
            except model.MultipleObjectsReturned as error:
                raise ValidationError(
                    "Multiple records match this resource. Connect from the intended record."
                ) from error
        if target is None:
            if not policy.has_global_permission(model, "add"):
                raise PermissionDenied
            writable = policy.get_accessible_fields(model, "add").values_list(
                "field", flat=True
            )
            if not actor.is_superuser and not (
                values.keys() | identity.keys()
            ).issubset(writable):
                raise PermissionDenied
            target, created = targets.get_or_create(**identity, defaults=attributes)
        if not created:
            if not policy.has_access_to_object(
                target, "change", fields=list(values) or None
            ):
                raise PermissionDenied
            for field, value in attributes.items():
                setattr(target, field, value)
            if values:
                target.save(update_fields=list(values))
        return target

    def _check_actor(self, actor: AbstractBaseUser) -> None:
        """Require an active actor with access to change the connected resource."""
        if (
            actor is None
            or not actor.is_active
            or self.owner_id not in (None, actor.pk)
            or self.content_object is None
            or not UserPolicyManager(actor).has_access_to_object(
                self.content_object, "change"
            )
        ):
            raise PermissionDenied("This connection is unavailable to the acting user.")

    @transaction.atomic
    def disconnect(self, *, actor: AbstractBaseUser) -> None:
        """Unlink this resource and revoke the remote grant when its final binding is removed."""
        grant = BloomerpIntegrationGrant.objects.select_for_update().get(
            pk=self.grant_id
        )
        connection = type(self).objects.select_for_update().get(pk=self.pk, grant=grant)
        connection._check_actor(actor)
        connection.delete()
        grant.revoke_if_unused()

    def synchronize(
        self,
        operation_id: str,
        *,
        actor: AbstractBaseUser,
        record: models.Model | None = None,
        form: forms.BaseForm | None = None,
        trigger: Literal["manual", "scheduled", "on_connect"] = "manual",
    ) -> SyncResult | None:
        """Run a synchronization and commit a collection handler's returned checkpoint.

        For a manual run that declares manual_form, supply an instance bound to the
        input. The handler receives its cleaned fields in context.form_data.
        """
        from bloomerp.integrations.execution import (
            automatic_operation,
            manual_operation,
            operation_origin,
            publish_event,
        )

        self._check_actor(actor)
        declaration = self.grant.definition.get_operation(operation_id)
        manual = manual_operation(declaration) if trigger == "manual" else None
        operation = manual if trigger == "manual" else automatic_operation(declaration)
        if trigger in ("scheduled", "on_connect") and isinstance(
            declaration, Synchronization
        ):
            # Legacy model callers could start automatic runs without a Beat schedule.
            operation = declaration if declaration.type != "manual" else None
        if operation is None or trigger not in ("manual", "scheduled", "on_connect"):
            raise ValidationError("This synchronization does not accept that trigger.")
        if not isinstance(operation, Synchronization) and (
            (trigger == "scheduled" and not operation.schedule)
            or (trigger == "on_connect" and not operation.on_connect)
        ):
            raise ValidationError("This automatic trigger is disabled.")
        if manual and manual.model is not None:
            if not isinstance(record, manual.model):
                raise PermissionDenied("The record is unavailable for synchronization.")
        elif record is not None:
            raise ValidationError("This operation runs on a connection.")
        expected_form = manual.manual_form if manual else None
        if expected_form is not None:
            if not isinstance(form, expected_form) or not form.is_valid():
                raise ValidationError(
                    "This synchronization requires a valid manual form."
                )
        elif form is not None:
            raise ValidationError(
                "This synchronization does not accept a form for this trigger."
            )
        credential = self.grant.credential_for(
            operation.credential_name, operation.required_scopes
        )
        with operation_origin(self, actor), transaction.atomic():
            current = (
                type(self)
                .objects.select_for_update()
                .get(pk=self.pk, grant_id=self.grant_id)
            )
            context = {
                "_publisher": partial(publish_event, current, actor, operation_id),
                "instance": current.content_object,
                "actor": actor,
                "resource_id": current.external_resource_id,
                "credential": credential,
                "form_data": form.cleaned_data if form is not None else {},
            }
            if record is not None:
                record = operation.model._default_manager.select_for_update().get(
                    pk=record.pk
                )
                if getattr(
                    record, operation.connection_field
                ) != current.content_object or not UserPolicyManager(
                    actor
                ).has_access_to_object(record, "change"):
                    raise PermissionDenied(
                        "The record is unavailable for synchronization."
                    )
                operation.handler(
                    RecordSyncContext(record=record, **context)
                )
                return None
            result = operation.handler(
                ConnectionSyncContext(
                    trigger=trigger,
                    checkpoint=current.checkpoints.get(operation_id),
                    **context,
                )
            )
            current.checkpoints[operation_id] = result.checkpoint
            current.save(update_fields=["checkpoints"])
            self.checkpoints = current.checkpoints
            return result

    def apply_webhook(
        self,
        operation_id: str,
        event: WebhookEvent,
        *,
        delivery_id: str | None = None,
        index: int = 0,
    ) -> None:
        """Apply one verified event and remember its key only after the handler succeeds."""
        from bloomerp.integrations.execution import operation_origin, publish_event

        operation = self.grant.definition.get_operation(operation_id)
        if not isinstance(operation, OnWebhook) or event.topic not in operation.topics:
            raise ValidationError("This webhook does not accept the event topic.")
        actor = self.owner or self.grant.created_by
        self._check_actor(actor)
        credential = self.grant.credential_for(
            operation.credential_name, operation.required_scopes
        )
        key = None
        if event.deduplication_key or delivery_id:
            source = (
                ["event", event.deduplication_key]
                if event.deduplication_key
                else ["delivery", delivery_id, index]
            )
            key = sha256(
                json.dumps([event.subscription_id, source]).encode()
            ).hexdigest()
        with operation_origin(self, actor), transaction.atomic():
            current = (
                type(self)
                .objects.select_for_update()
                .get(pk=self.pk, grant_id=self.grant_id)
            )
            recent = current.webhook_receipts.get(operation_id, [])
            if key and key in recent:
                return
            operation.handler(
                WebhookContext(
                    _publisher=partial(publish_event, current, actor, operation_id),
                    instance=current.content_object,
                    actor=actor,
                    resource_id=current.external_resource_id,
                    credential=credential,
                    event=event,
                    delivery_id=delivery_id,
                )
            )
            if key:
                current.webhook_receipts[operation_id] = [*recent[-511:], key]
                current.save(update_fields=["webhook_receipts"])

    def prepare_ownership(self, database: str) -> None:
        """Copy the authoritative provider and owner from the grant in the write database."""
        grant = (
            BloomerpIntegrationGrant.objects.using(database)
            .only("integration_id", "owner_id")
            .get(pk=self.grant_id)
        )
        grant.clean()
        self.integration_id, self.owner_id = grant.integration_id, grant.owner_id

    def save(
        self,
        force_insert: bool | tuple[type[models.Model], ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        """Write the grant and its authoritative ownership columns together on each binding."""
        database = using or router.db_for_write(type(self), instance=self)
        if update_fields is not None:
            update_fields = frozenset(update_fields)
        if (
            update_fields is None
            or IntegrationOwnershipQuerySet.ownership_fields.intersection(update_fields)
        ):
            self.prepare_ownership(database)
            if not self._state.adding or force_update or update_fields is not None:
                previous = (
                    type(self)
                    .objects.using(database)
                    .filter(pk=self.pk)
                    .values_list("integration_id", "owner_id")
                    .first()
                )
                if previous is not None and previous != (
                    self.integration_id,
                    self.owner_id,
                ):
                    raise ValidationError(
                        {
                            "grant": _(
                                "Reconnect using a grant for the same integration and owner."
                            )
                        }
                    )
            if update_fields is not None:
                update_fields = update_fields.union(
                    {"grant", "owner", "integration_id"}
                )
        super().save(
            force_insert=force_insert,
            force_update=force_update,
            using=database,
            update_fields=update_fields,
        )
