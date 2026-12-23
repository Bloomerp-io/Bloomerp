"""Register the default actions under the IDs available to a view's action list."""

from django.db.models import Model
from django.utils.translation import gettext_noop

from bloomerp.actions.builtins.dataview.add import ADD_ACTION
from bloomerp.actions.builtins.dataview.bulk import (
    BULK_MATCHING_ACTION,
    BULK_SELECTED_ACTION,
)
from bloomerp.actions.builtins.dataview.display import (
    DISPLAY_OPTIONS_ACTION,
    SELECT_PREFERENCE_ACTION,
)
from bloomerp.actions.builtins.dataview.filter import FILTER_ACTION
from bloomerp.actions.builtins.dataview.transfer import EXPORT_ACTION, IMPORT_ACTION
from bloomerp.actions.builtins.object.create_todo import CREATE_TODO_ACTION
from bloomerp.actions.builtins.object.details import (
    ACTIVITY_ACTION,
    COMMENTS_ACTION,
    CONTACT_ACTION,
)
from bloomerp.actions.builtins.object.workflow_actions import WORKFLOW_ACTIONS
from bloomerp.actions.definition import (
    DataviewActionDefinition,
    DataviewActionGroup,
    ObjectActionDefinition,
    ObjectActionGroup,
    ObjectActionId,
)
from bloomerp.utils.registry import BaseRegistry

OBJECT_ACTION_REGISTRY = BaseRegistry(ObjectActionDefinition)
for object_action in (ACTIVITY_ACTION, COMMENTS_ACTION, CREATE_TODO_ACTION, CONTACT_ACTION, WORKFLOW_ACTIONS):
    OBJECT_ACTION_REGISTRY.register(object_action.id, object_action)

DEFAULT_DATAVIEW_ACTIONS = (
    FILTER_ACTION,
    ADD_ACTION,
    BULK_MATCHING_ACTION,
    BULK_SELECTED_ACTION,
    IMPORT_ACTION,
    EXPORT_ACTION,
    DISPLAY_OPTIONS_ACTION,
    SELECT_PREFERENCE_ACTION,
)
DATAVIEW_ACTION_REGISTRY = BaseRegistry(DataviewActionDefinition)
for dataview_action in DEFAULT_DATAVIEW_ACTIONS:
    DATAVIEW_ACTION_REGISTRY.register(dataview_action.id, dataview_action)

DATAVIEW_ACTION_GROUPS = {
    "bulk-actions": DataviewActionGroup(
        id="bulk-actions", label=gettext_noop("Bulk Actions"), icon="fa fa-list-check",
        shortcut="mod+3", actions=[BULK_MATCHING_ACTION.id, BULK_SELECTED_ACTION.id],
    ),
    "import-export": DataviewActionGroup(
        id="import-export", label=gettext_noop("Import/Export"), icon="fa-solid fa-right-left",
        shortcut="mod+4", actions=[IMPORT_ACTION.id, EXPORT_ACTION.id],
    ),
}

DEFAULT_DATAVIEW_ACTION_LAYOUT = (
    FILTER_ACTION.id, ADD_ACTION.id, "bulk-actions", "import-export", DISPLAY_OPTIONS_ACTION.id,
    SELECT_PREFERENCE_ACTION.id,
)


def get_default_dataview_action_layout(model: type[Model]) -> list[str | DataviewActionGroup]:
    """Substitute connection actions for creation and import on integration target models."""
    from bloomerp.integrations.registry import INTEGRATION_REGISTRY

    connect_ids = [
        f"integration.{definition.id}.connect"
        for definition in INTEGRATION_REGISTRY.values() if definition.model is model
    ]
    layout = []
    for key in DEFAULT_DATAVIEW_ACTION_LAYOUT:
        if connect_ids and key == ADD_ACTION.id:
            layout.extend(connect_ids)
        elif connect_ids and key == "import-export":
            group = DATAVIEW_ACTION_GROUPS[key]
            layout.append(group.model_copy(update={"actions": [
                child for child in group.actions if child != IMPORT_ACTION.id
            ]}))
        else:
            layout.append(DATAVIEW_ACTION_GROUPS.get(key, key))
    return layout


def get_default_object_action_layout() -> list[ObjectActionId | ObjectActionGroup]:
    """Group account and secondary actions while preserving standalone record actions."""
    from bloomerp.integrations.execution import integration_action_groups

    groups = integration_action_groups()
    grouped_ids = {key for group in groups for key in group.actions if isinstance(key, str)}
    secondary_ids = {CREATE_TODO_ACTION.id, CONTACT_ACTION.id, WORKFLOW_ACTIONS.id}
    actions: list[ObjectActionId | ObjectActionGroup] = []
    secondary_actions: list[str] = []
    for action_id, _ in OBJECT_ACTION_REGISTRY.items():  # noqa: PERF102 - registry keys can be aliases
        if action_id in secondary_ids:
            secondary_actions.append(action_id)
        elif action_id not in grouped_ids:
            actions.append(action_id)
    actions.extend(group for group in groups if group.actions)
    if secondary_actions:
        actions.append(ObjectActionGroup(
            id="more-actions", icon="fa-solid fa-ellipsis", actions=secondary_actions,
        ))
    return actions
