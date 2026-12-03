"""Adapt registered integrations to BloomERP actions and Celery Beat."""

from __future__ import annotations

import json
from functools import partial
from typing import Any, Literal

from celery import shared_task
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db.models import Model
from django.http import HttpResponse
from django_celery_beat.models import CrontabSchedule, PeriodicTask

from bloomerp.actions.definition import (
    DataviewActionContext,
    DataviewActionDefinition,
    ObjectActionContext,
    ObjectActionDefinition,
)
from bloomerp.actions.registry import DATAVIEW_ACTION_REGISTRY, OBJECT_ACTION_REGISTRY
from bloomerp.celery.utils import parse_cron_schedule
from bloomerp.integrations.definition import (
    INTEGRATION_REGISTRY,
    BloomerpIntegrationDefinition,
    RecordSynchronization,
    Synchronization,
)
from bloomerp.models.integrations import (
    BloomerpIntegrationConnection,
    BloomerpIntegrationGrant,
)
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.utils.registry import BaseRegistry

type ActionContext = ObjectActionContext | DataviewActionContext


def _action_target(
    context: ActionContext, operation: RecordSynchronization | Synchronization | None
) -> Model | None:
    """Resolve the connected target from a toolbar, a target row or a dependent record."""
    if isinstance(context, DataviewActionContext):
        return None
    if isinstance(operation, RecordSynchronization):
        return getattr(context.object, operation.connection_field)
    return context.object


def _visible(
    context: ActionContext,
    *,
    definition: BloomerpIntegrationDefinition,
    command: str,
    operation: RecordSynchronization | Synchronization | None = None,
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
    if isinstance(operation, RecordSynchronization):
        if not policy.has_access_to_object(context.object, "change") or (
            operation.is_visible and not operation.is_visible(context)
        ):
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
    command: str,
    operation: RecordSynchronization | Synchronization | None = None,
) -> HttpResponse | None:
    """Dispatch an authorized action through the same connection API used by workers."""
    from bloomerp.views.integrations.callback import connect_action

    target = _action_target(context, operation)
    actor = context.request.user
    if command in {"connect", "reconnect"}:
        return connect_action(context.request, definition, target)
    connection = BloomerpIntegrationConnection.for_target(definition, target, actor)
    if connection is None:
        raise PermissionDenied
    if command == "disconnect":
        connection.disconnect(actor=actor)
    else:
        record = (
            context.object if isinstance(operation, RecordSynchronization) else None
        )
        connection.synchronize(operation.id, actor=actor, record=record)
    return None


def integration_actions(
    definition: BloomerpIntegrationDefinition,
) -> list[tuple[BaseRegistry, ObjectActionDefinition | DataviewActionDefinition]]:
    """Build model-scoped actions with stable IDs for default and custom layouts."""
    actions = []
    for command, label in (
        ("connect", "Connect"),
        ("reconnect", "Reconnect"),
        ("disconnect", "Disconnect"),
    ):
        options = dict(
            id=f"integration.{definition.id}.{command}",
            label=f"{label} {definition.name}",
            models=definition.model,
            methods=("POST",) if command == "disconnect" else ("GET", "POST"),
            is_visible=partial(_visible, definition=definition, command=command),
            execute=partial(_execute, definition=definition, command=command),
        )
        actions.append((OBJECT_ACTION_REGISTRY, ObjectActionDefinition(**options)))
        if command == "connect":
            actions.append(
                (DATAVIEW_ACTION_REGISTRY, DataviewActionDefinition(**options))
            )
    for operation in definition.synchronizations:
        if (
            not isinstance(operation, (RecordSynchronization, Synchronization))
            or operation.type == "automatic"
        ):
            continue
        actions.append(
            (
                OBJECT_ACTION_REGISTRY,
                ObjectActionDefinition(
                    id=f"integration.{definition.id}.sync.{operation.id}",
                    label=operation.name,
                    methods=("POST",),
                    models=operation.model
                    if isinstance(operation, RecordSynchronization)
                    else definition.model,
                    is_visible=partial(
                        _visible,
                        definition=definition,
                        command="sync",
                        operation=operation,
                    ),
                    execute=partial(
                        _execute,
                        definition=definition,
                        command="sync",
                        operation=operation,
                    ),
                    refresh_on_success="item",
                ),
            )
        )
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
    operation = definition.get_operation(operation_id) if definition else None
    if not isinstance(operation, Synchronization):
        return
    if trigger == "scheduled" and not operation.default_interval:
        return
    if trigger == "on_connect" and not operation.sync_on_connect:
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
    operation = definition.get_operation(operation_id)
    if not isinstance(operation, Synchronization) or not operation.default_interval:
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
        for operation in definition.synchronizations:
            if (
                not isinstance(operation, Synchronization)
                or not operation.default_interval
            ):
                continue
            fields = parse_cron_schedule(
                operation.default_interval, source_key=operation.id
            )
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
    tasks.filter(name__startswith="bloomerp.integration.").exclude(
        name__in=active_names
    ).delete()
