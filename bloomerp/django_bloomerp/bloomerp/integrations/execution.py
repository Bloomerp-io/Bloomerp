"""Adapt registered integrations to BloomERP actions and Celery Beat."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from functools import partial
from typing import Any, Literal

from celery import shared_task
from django import forms
from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.core.serializers.json import DjangoJSONEncoder
from django.db import router, transaction
from django.db.models import Model
from django.db.models.signals import pre_delete
from django.utils import timezone
from django_celery_beat.models import CrontabSchedule, PeriodicTask

from bloomerp.actions.definition import (
    DataviewActionContext,
    DataviewActionDefinition,
    ObjectActionContext,
    ObjectActionDefinition,
)
from bloomerp.actions.registry import DATAVIEW_ACTION_REGISTRY, OBJECT_ACTION_REGISTRY
from bloomerp.actions.shortcuts import form_action_factory
from bloomerp.celery.utils import parse_cron_schedule
from bloomerp.integrations.definition import (
    INTEGRATION_REGISTRY,
    AutomaticSync,
    BloomerpIntegrationDefinition,
    ManualSync,
    OnRecordChange,
    RecordChangeEvent,
    RecordSynchronization,
    Synchronization,
)
from bloomerp.models.integrations import (
    BloomerpIntegrationConnection,
    BloomerpIntegrationGrant,
    BloomerpIntegrationRecordChange,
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
        isinstance(op, OnRecordChange)
        for definition in INTEGRATION_REGISTRY.values()
        for op in definition.operations
    ):
        cron, _ = CrontabSchedule.objects.using(using).get_or_create(
            **parse_cron_schedule("* * * * *", source_key="record_changes"),
            timezone=settings.TIME_ZONE,
        )
        name = "bloomerp.integration.retry_record_changes"
        tasks.update_or_create(
            name=name,
            defaults={
                "task": retry_record_changes.name,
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
        pending = BloomerpIntegrationRecordChange.objects.using(using).create(
            connection=connection,
            grant=connection.grant,
            actor=actor,
            operation_id=operation.id,
            event=event,
            record_id=str(row.pk),
            snapshot=snapshot,
            origins=list(origins),
        )
        transaction.on_commit(
            partial(_dispatch_change, str(pending.pk), using), using=using, robust=True
        )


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


def _dispatch_change(event_id: str, using: str) -> None:
    """Publish a committed event to a worker or deliver inline in local deployments."""
    from bloomerp.celery.utils import is_celery_available

    dispatch = (
        deliver_record_change.delay if is_celery_available() else deliver_record_change
    )
    dispatch(event_id, using)


@shared_task
def deliver_record_change(event_id: str, using: str = "default") -> None:
    """Attempt a pending delivery and retain the original event for retry after failure."""
    pending = BloomerpIntegrationRecordChange.objects.using(using).filter(pk=event_id)
    row = pending.select_related("connection__grant", "actor").first()
    if row is None or row.available_at > timezone.now():
        return
    try:
        row.deliver()
    except Exception:
        logging.getLogger(__name__).exception(
            "Integration record change %s failed", event_id
        )
        pending.filter(attempts=row.attempts).update(
            attempts=row.attempts + 1,
            available_at=timezone.now()
            + timedelta(minutes=min(60, 2 ** min(6, row.attempts))),
        )


@shared_task
def retry_record_changes(using: str = "default") -> None:
    """Recover pending deliveries after a provider failure, worker crash or broker outage."""
    ready = BloomerpIntegrationRecordChange.objects.using(using).filter(
        available_at__lte=timezone.now()
    )
    for pk in (
        ready.order_by("datetime_created").values_list("pk", flat=True).iterator()
    ):
        _dispatch_change(str(pk), using)
