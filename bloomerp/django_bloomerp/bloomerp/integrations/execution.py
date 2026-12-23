"""Adapt registered integrations to BloomERP actions and Celery Beat."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import partial
from typing import Any, Literal
from uuid import uuid4

from celery import shared_task
from django import forms
from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import router, transaction
from django.db.models import Model
from django.db.models.signals import pre_delete
from django.utils import timezone
from django.utils.translation import gettext_noop
from django_celery_beat.models import CrontabSchedule, PeriodicTask
from pydantic import JsonValue

from bloomerp.actions.definition import (
    DataviewActionContext,
    DataviewActionDefinition,
    ObjectActionContext,
    ObjectActionDefinition,
    ObjectActionGroup,
)
from bloomerp.actions.registry import DATAVIEW_ACTION_REGISTRY, OBJECT_ACTION_REGISTRY
from bloomerp.actions.shortcuts import form_action_factory
from bloomerp.celery.utils import parse_cron_schedule
from bloomerp.integrations.definition import (
    AutomaticSync,
    BloomerpIntegrationDefinition,
    ManualSync,
    OnRecordChange,
    RecordChangeEvent,
    RecordSynchronization,
    Synchronization,
)
from bloomerp.integrations.registry import (
    INTEGRATION_EVENT_HANDLER_REGISTRY,
    INTEGRATION_REGISTRY,
)
from bloomerp.models.integrations import (
    BloomerpIntegrationConnection,
    BloomerpIntegrationEvent,
    BloomerpIntegrationGrant,
)
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.utils.registry import BaseRegistry

type ActionContext = ObjectActionContext | DataviewActionContext


def manual_operation(operation: object) -> ManualSync | None:
    """Resolve the manual declaration, adapting a provider installed with BloomERP 1.20.4."""
    if isinstance(operation, ManualSync):
        return operation
    if (
        isinstance(operation, (RecordSynchronization, Synchronization))
        and operation.type != "automatic"
    ):
        return ManualSync(
            **operation.model_dump(
                exclude={"type", "sync_on_connect", "default_interval"}
            )
        )
    return None


def automatic_operation(operation: object) -> AutomaticSync | None:
    """Resolve automatic triggers, including schedules from older provider declarations."""
    if isinstance(operation, AutomaticSync):
        return operation
    if isinstance(operation, Synchronization) and (
        operation.default_interval or operation.sync_on_connect
    ):
        return AutomaticSync(
            **operation.model_dump(
                exclude={"type", "manual_form", "sync_on_connect", "default_interval"}
            ),
            schedule=operation.default_interval,
            on_connect=operation.sync_on_connect,
        )
    return None


def _action_target(
    context: ActionContext, operation: ManualSync | None
) -> Model | None:
    """Resolve the connected target from a toolbar, a target row or a dependent record."""
    if isinstance(context, DataviewActionContext):
        return None
    if operation is not None and operation.model is not None:
        return getattr(context.object, operation.connection_field)
    return context.object


def _visible(
    context: ActionContext,
    *,
    definition: BloomerpIntegrationDefinition,
    command: str,
    operation: ManualSync | None = None,
) -> bool:
    """Offer actions only for the actor's writable records and eligible grant."""
    actor = context.request.user
    if not actor.is_authenticated or not actor.is_active:
        return False
    policy = UserPolicyManager(actor)
    if isinstance(context, DataviewActionContext):
        return command == "connect" and policy.has_global_permission(
            definition.model, "add"
        )
    target = _action_target(context, operation)
    if target is None or not policy.has_access_to_object(target, "change"):
        return False
    connection = BloomerpIntegrationConnection.for_target(definition, target, actor)
    if command == "connect":
        return connection is None
    if connection is None:
        return False
    if operation is None:
        return True
    if connection.grant.status != BloomerpIntegrationGrant.Status.ACTIVE:
        return False
    if operation.model is not None and not policy.has_access_to_object(
        context.object, "change"
    ):
        return False
    if operation.is_visible and not operation.is_visible(context):
        return False
    scopes = (
        connection.grant.credentials.filter(name=operation.credential_name)
        .values_list("scopes", flat=True)
        .first()
    )
    return scopes is not None and operation.required_scopes.issubset(scopes)


def _execute(
    context: ActionContext,
    *,
    definition: BloomerpIntegrationDefinition,
    operation: ManualSync | None = None,
    form: forms.BaseForm | None = None,
) -> None:
    """Disconnect the target or invoke a manual operation with its submitted form."""
    target = _action_target(context, operation)
    actor = context.request.user
    connection = BloomerpIntegrationConnection.for_target(definition, target, actor)
    if connection is None:
        raise PermissionDenied
    if operation is None:
        connection.disconnect(actor=actor)
    else:
        record = context.object if operation.model is not None else None
        connection.synchronize(operation.id, actor=actor, record=record, form=form)


def _manual_form(operation: ManualSync, context: ActionContext) -> type[forms.BaseForm]:
    """Return the input form declared for this manual action."""
    assert operation.manual_form is not None
    return operation.manual_form


def _submit_manual_form(
    form: forms.BaseForm,
    context: ActionContext,
    *,
    definition: BloomerpIntegrationDefinition,
    operation: ManualSync,
) -> None:
    """Pass the bound action form to the connection handling the selected record."""
    _execute(context, definition=definition, operation=operation, form=form)


def integration_action_groups() -> list[ObjectActionGroup]:
    """Group account operations in default layouts, leaving record-specific actions in place."""
    sync_ids: list[str] = []
    connection_ids: list[str] = []
    for definition in INTEGRATION_REGISTRY.values():
        prefix = f"integration.{definition.id}"
        connection_ids.extend(
            f"{prefix}.{command}" for command in ("connect", "reconnect", "disconnect")
        )
        for declaration in definition.operations:
            operation = manual_operation(declaration)
            if operation and operation.model in (None, definition.model):
                sync_ids.append(f"{prefix}.sync.{operation.id}")
    return [
        ObjectActionGroup(
            id="integration-sync",
            label=gettext_noop("Synchronize"),
            icon="fa-solid fa-arrows-rotate",
            actions=sync_ids,
        ),
        ObjectActionGroup(
            id="integration-connection",
            label=gettext_noop("Connection"),
            icon="fa-solid fa-plug",
            actions=connection_ids,
        ),
    ]


def integration_actions(
    definition: BloomerpIntegrationDefinition,
) -> list[tuple[BaseRegistry, ObjectActionDefinition | DataviewActionDefinition]]:
    """Build model-scoped actions with stable IDs for default and custom layouts."""
    from bloomerp.views.integrations.callback import connect_action, connect_form

    actions = []
    for command, action_type, registry in (
        ("connect", "dataview", DATAVIEW_ACTION_REGISTRY),
        ("connect", "object", OBJECT_ACTION_REGISTRY),
        ("reconnect", "object", OBJECT_ACTION_REGISTRY),
    ):
        action = form_action_factory(
            id=f"integration.{definition.id}.{command}",
            label=f"{command.capitalize()} {definition.name}",
            icon="fa-solid fa-plug" if command == "connect" else "fa-solid fa-rotate",
            models=definition.model,
            action_type=action_type,
            is_visible=partial(_visible, definition=definition, command=command),
            form_factory=partial(connect_form, definition=definition),
            handler=partial(connect_action, definition=definition),
        )
        actions.append((registry, action))

    disconnect = ObjectActionDefinition(
        id=f"integration.{definition.id}.disconnect",
        label=f"Disconnect {definition.name}",
        icon="fa-solid fa-link-slash",
        models=definition.model,
        methods=("POST",),
        is_visible=partial(_visible, definition=definition, command="disconnect"),
        execute=partial(_execute, definition=definition),
    )
    actions.append((OBJECT_ACTION_REGISTRY, disconnect))
    for declaration in definition.operations:
        operation = manual_operation(declaration)
        if operation is None:
            continue
        options = {
            "id": f"integration.{definition.id}.sync.{operation.id}",
            "label": operation.name,
            "icon": "fa-solid fa-arrows-rotate",
            "models": operation.model or definition.model,
            "is_visible": partial(
                _visible, definition=definition, command="sync", operation=operation
            ),
        }
        if operation.manual_form is None:
            action = ObjectActionDefinition(
                **options,
                methods=("POST",),
                execute=partial(_execute, definition=definition, operation=operation),
                refresh_on_success="item",
            )
        else:
            action = form_action_factory(
                **options,
                form_factory=partial(_manual_form, operation),
                handler=partial(
                    _submit_manual_form, definition=definition, operation=operation
                ),
                # Credential rotation must commit independently of the sync handler.
                atomic=False,
            )
        actions.append((OBJECT_ACTION_REGISTRY, action))
    return actions


@shared_task
def run_connection_sync(
    connection_id: str, operation_id: str, trigger: Literal["scheduled", "on_connect"]
) -> None:
    """Execute a queued operation with the grant owner's or shared installer's current permissions."""
    connection = (
        BloomerpIntegrationConnection.objects.select_related(
            "grant", "owner", "grant__created_by"
        )
        .filter(
            pk=connection_id,
            grant__status=BloomerpIntegrationGrant.Status.ACTIVE,
        )
        .first()
    )
    if connection is None:
        return
    definition = INTEGRATION_REGISTRY.get(connection.integration_id)
    operation = (
        automatic_operation(definition.get_operation(operation_id))
        if definition
        else None
    )
    if operation is None:
        return
    if trigger == "scheduled" and not operation.schedule:
        return
    if trigger == "on_connect" and not operation.on_connect:
        return
    connection.synchronize(
        operation_id,
        actor=connection.owner or connection.grant.created_by,
        trigger=trigger,
    )


@shared_task
def schedule_integration_sync(integration_id: str, operation_id: str) -> None:
    """Queue each active connection independently when its provider operation is due."""
    definition = INTEGRATION_REGISTRY.get(integration_id)
    if definition is None:
        return
    operation = automatic_operation(definition.get_operation(operation_id))
    if operation is None or not operation.schedule:
        return
    connections = BloomerpIntegrationConnection.objects.filter(
        integration_id=integration_id,
        grant__status=BloomerpIntegrationGrant.Status.ACTIVE,
    )
    for pk in connections.values_list("pk", flat=True).iterator():
        run_connection_sync.delay(str(pk), operation_id, "scheduled")


def reconcile_integration_schedules(sender: object, using: str, **kwargs: Any) -> None:
    """Reconcile integration-owned Beat entries after migration, including removed schedules."""
    from django.db import connections, router

    if not router.allow_migrate_model(using, PeriodicTask):
        return
    if (
        PeriodicTask._meta.db_table
        not in connections[using].introspection.table_names()
    ):
        return
    tasks = PeriodicTask.objects.using(using)
    active_names = []
    for definition in INTEGRATION_REGISTRY.values():
        for declaration in definition.operations:
            operation = automatic_operation(declaration)
            if operation is None or not operation.schedule:
                continue
            fields = parse_cron_schedule(operation.schedule, source_key=operation.id)
            cron, _ = CrontabSchedule.objects.using(using).get_or_create(
                **fields, timezone=settings.TIME_ZONE
            )
            name = f"bloomerp.integration.{definition.id}.{operation.id}"
            tasks.update_or_create(
                name=name,
                defaults={
                    "task": schedule_integration_sync.name,
                    "args": json.dumps([definition.id, operation.id]),
                    "crontab": cron,
                    "interval": None,
                    "clocked": None,
                    "solar": None,
                },
            )
            active_names.append(name)
    if any(
        definition.events
        or any(isinstance(op, OnRecordChange) for op in definition.operations)
        for definition in INTEGRATION_REGISTRY.values()
    ):
        cron, _ = CrontabSchedule.objects.using(using).get_or_create(
            **parse_cron_schedule("* * * * *", source_key="integration_events"),
            timezone=settings.TIME_ZONE,
        )
        name = "bloomerp.integration.retry_integration_events"
        tasks.update_or_create(
            name=name,
            defaults={
                "task": retry_integration_events.name,
                "args": json.dumps([using]),
                "crontab": cron,
                "enabled": True,
            },
        )
        active_names.append(name)
    tasks.filter(name__startswith="bloomerp.integration.").exclude(
        name__in=active_names
    ).delete()


# Context follows nested handlers; queued changes persist the chain across workers.
_origin: ContextVar[tuple[tuple[str, ...], AbstractBaseUser | None]] = ContextVar(
    "bloomerp_integration_origin", default=((), None)
)
_watched: dict[
    type[Model], list[tuple[BloomerpIntegrationDefinition, OnRecordChange]]
] = {}
_original_saves: dict[type[Model], Callable | None] = {}


@contextmanager
def operation_origin(
    connection: BloomerpIntegrationConnection,
    actor: AbstractBaseUser,
    *,
    origins: tuple[str, ...] | None = None,
) -> Iterator[None]:
    """Mark handler writes with their connection and actor, restoring the caller on exit."""
    chain = _origin.get()[0] if origins is None else origins
    token = _origin.set(((*chain, str(connection.pk)), actor))
    try:
        yield
    finally:
        _origin.reset(token)


def publish_event(
    connection: BloomerpIntegrationConnection,
    actor: AbstractBaseUser,
    operation_id: str,
    event_type: str,
    instance: Model | None,
    data: Mapping[str, JsonValue],
    occurred_at: datetime | None,
) -> None:
    """Validate an operation's event and deliver its snapshot only after commit."""
    integration_id = connection.integration_id
    definition = INTEGRATION_REGISTRY.get(integration_id)
    event = definition.get_event(event_type) if definition else None
    if event is None:
        raise ValidationError(f"Unknown event {event_type!r} for {integration_id!r}.")
    database = connection._state.db
    origins, _ = _origin.get()
    if (
        not origins
        or origins[-1] != str(connection.pk)
        or not transaction.get_connection(database).in_atomic_block
    ):
        raise RuntimeError("Integration events must be emitted during an operation.")
    if instance is not None:
        if event.model is None or not isinstance(instance, event.model):
            raise ValidationError(f"Unexpected subject for event {event_type!r}.")
        if (
            instance._state.adding
            or instance.pk is None
            or instance._state.db != database
        ):
            raise ValidationError(
                "The event subject must be saved in the connection database."
            )
    try:
        snapshot = dict(data)
        json.dumps(snapshot, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Event data must be JSON serializable.") from exc

    event_id = uuid4()
    timestamp = occurred_at or timezone.now()
    for handler_id, consumer in INTEGRATION_EVENT_HANDLER_REGISTRY.items():
        if (
            consumer.integration_id != integration_id
            or consumer.event_type != event_type
        ):
            continue
        BloomerpIntegrationEvent(
            connection=connection,
            grant_id=connection.grant_id,
            actor=actor,
            operation_id=operation_id,
            handler_id=handler_id,
            event_id=event_id,
            event_type=event_type,
            occurred_at=timestamp,
            record_id=str(instance.pk) if instance is not None else "",
            snapshot=snapshot,
            origins=list(origins[:-1]),
        ).enqueue(database)


def _capture_changes(
    row: Model,
    event: RecordChangeEvent,
    previous: Model | None,
    using: str,
) -> None:
    """Persist eligible deliveries with the same database transaction as the record mutation."""
    from django.contrib.contenttypes.models import ContentType

    from bloomerp.middleware import current_request

    origins, initiating_actor = _origin.get()
    if initiating_actor is None:
        initiating_actor = getattr(current_request(), "user", None)
    if initiating_actor is not None and not initiating_actor.is_authenticated:
        return
    for definition, operation in _watched.get(type(row), ()):
        if event not in operation.events:
            continue
        if (
            event == "update"
            and operation.watch_fields
            and all(
                field.value_from_object(previous) == field.value_from_object(row)
                for field in (
                    row._meta.get_field(name) for name in operation.watch_fields
                )
            )
        ):
            continue
        target = getattr(row, operation.connection_field)
        if target is None:
            continue
        if definition.connection_mode == "personal" and initiating_actor is None:
            continue
        connection = (
            BloomerpIntegrationConnection.objects.using(using)
            .select_related("grant__created_by")
            .filter(
                integration_id=definition.id,
                content_type=ContentType.objects.db_manager(using).get_for_model(
                    target
                ),
                object_id=str(target.pk),
                grant__status=BloomerpIntegrationGrant.Status.ACTIVE,
                owner=initiating_actor
                if definition.connection_mode == "personal"
                else None,
            )
            .first()
        )
        if connection is None or str(connection.pk) in origins:
            continue
        actor = initiating_actor or connection.grant.created_by
        if actor is None or not actor.is_active:
            continue
        policy = UserPolicyManager(actor)
        if not policy.has_access_to_object(
            target, "change"
        ) or not policy.has_access_to_object(
            row,
            "view",
            fields=list(operation.snapshot_fields + operation.watch_fields) or None,
        ):
            continue
        snapshot = {}
        for name in operation.snapshot_fields:
            field = row._meta.get_field(name)
            value = field.value_from_object(row)
            try:
                snapshot[name] = json.loads(json.dumps(value, cls=DjangoJSONEncoder))
            except TypeError:
                snapshot[name] = field.value_to_string(row)
        BloomerpIntegrationEvent(
            connection=connection,
            grant=connection.grant,
            actor=actor,
            operation_id=operation.id,
            event_type=event,
            record_id=str(row.pk),
            snapshot=snapshot,
            origins=list(origins),
        ).enqueue(using)


def _before_delete(
    sender: type[Model], instance: Model, using: str, **kwargs: Any
) -> None:
    """Capture persisted values while Django's deletion transaction still owns the record."""
    row = (
        sender._base_manager.using(using)
        .select_for_update()
        .filter(pk=instance.pk)
        .first()
    )
    if row is not None:
        _capture_changes(row, "delete", None, using)


def _watch_model(model: type[Model]) -> None:
    """Make standalone saves atomic with their outbox insert for this subscribed model only."""
    original = model.save_base
    _original_saves[model] = model.__dict__.get("save_base")

    def save_with_events(
        instance: Model,
        raw: bool = False,
        force_insert: bool | tuple[type[Model], ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        """Compare persisted rows, including partial saves and database-computed values."""
        database = using or router.db_for_write(model, instance=instance)
        options = {
            "raw": raw,
            "force_insert": force_insert,
            "force_update": force_update,
            "using": database,
            "update_fields": update_fields,
        }
        if raw or type(instance) is not model or model not in _watched:
            original(instance, **options)
            return
        rows = model._base_manager.using(database)
        with transaction.atomic(using=database):
            before = (
                rows.select_for_update().filter(pk=instance.pk).first()
                if instance.pk is not None
                else None
            )
            original(instance, **options)
            _capture_changes(
                rows.get(pk=instance.pk),
                "create" if before is None else "update",
                before,
                database,
            )

    model.save_base = save_with_events
    pre_delete.connect(_before_delete, sender=model)


def refresh_record_hooks() -> None:
    """Attach and release per-model hooks as integrations enter and leave the registry."""
    subscriptions: dict[
        type[Model], list[tuple[BloomerpIntegrationDefinition, OnRecordChange]]
    ] = {}
    for definition in INTEGRATION_REGISTRY.values():
        for operation in definition.operations:
            if isinstance(operation, OnRecordChange):
                subscriptions.setdefault(operation.model, []).append(
                    (definition, operation)
                )
    for model in _watched.keys() - subscriptions.keys():
        pre_delete.disconnect(_before_delete, sender=model)
        original = _original_saves.pop(model)
        if original is None:
            delattr(model, "save_base")
        else:
            model.save_base = original
    for model in subscriptions.keys() - _watched.keys():
        _watch_model(model)
    _watched.clear()
    _watched.update(subscriptions)


def dispatch_event(event_id: str, using: str) -> None:
    """Publish a committed event to a worker or deliver inline in local deployments."""
    from bloomerp.celery.utils import is_celery_available

    dispatch = (
        deliver_integration_event.delay
        if is_celery_available()
        else deliver_integration_event
    )
    dispatch(event_id, using)


@shared_task
def deliver_integration_event(event_id: str, using: str = "default") -> None:
    """Attempt a pending delivery and retain the original event for retry after failure."""
    pending = BloomerpIntegrationEvent.objects.using(using).filter(pk=event_id)
    row = pending.select_related("connection__grant", "actor").first()
    if row is None or row.available_at > timezone.now():
        return
    try:
        row.deliver()
    except Exception:
        logging.getLogger(__name__).exception(
            "Integration event delivery %s failed", event_id
        )
        row.retry_later()


@shared_task
def retry_integration_events(using: str = "default") -> None:
    """Recover pending deliveries after a provider failure, worker crash or broker outage."""
    ready = BloomerpIntegrationEvent.objects.using(using).filter(
        available_at__lte=timezone.now()
    )
    for pk in (
        ready.order_by("datetime_created").values_list("pk", flat=True).iterator()
    ):
        dispatch_event(str(pk), using)
