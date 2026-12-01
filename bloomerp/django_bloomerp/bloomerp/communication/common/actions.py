"""Reusable inbox actions shared by built-in and extension folder definitions."""

import json
from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404
from pydantic import JsonValue

from bloomerp.communication.definition import InboxActionDefinition
from bloomerp.communication.utils.permissions import (
    accessible_inbox_folders,
    accessible_inbox_items,
)
from bloomerp.components.communication.emails.reply_to_email import (
    email_reply_is_available,
    reply_to_email,
)
from bloomerp.utils.requests import render_message, render_page_refresh_with_message

if TYPE_CHECKING:
    from bloomerp.models.communication.inbox.inbox_folder import InboxFolder
    from bloomerp.models.communication.inbox.inbox_item import InboxItem
    from bloomerp.models.users.user import AbstractBloomerpUser


def get_structured_inbox_actions(
    target: "InboxItem | InboxFolder", actor: "AbstractBloomerpUser"
) -> list[dict[str, JsonValue]]:
    """List available structured action keys and the schemas for their arguments."""
    visible_target, actions = _get_visible_target_actions(target, actor)
    return [
        {
            "key": action.key,
            "input_schema": action.structured_input_model.model_json_schema(),
        }
        for action in actions
        if action.is_structured_available_for(visible_target, actor)
    ]


def execute_structured_inbox_action(
    target: "InboxItem | InboxFolder",
    actor: "AbstractBloomerpUser",
    action_key: str,
    arguments: dict[str, JsonValue] | None = None,
) -> JsonValue:
    """Recheck access, then parse JSON arguments and invoke the selected action."""
    visible_target, actions = _get_visible_target_actions(target, actor)
    for action in actions:
        execute = action.structured_execution_func
        if (
            action.key == action_key
            and execute is not None
            and action.is_structured_available_for(visible_target, actor)
        ):
            inputs = action.structured_input_model.model_validate_json(
                json.dumps({} if arguments is None else arguments, allow_nan=False)
            )
            return execute(visible_target, actor, inputs)
    raise ValidationError(
        "This structured action is not available for the selected target."
    )


def _get_visible_target_actions(
    target: "InboxItem | InboxFolder", actor: "AbstractBloomerpUser"
) -> tuple["InboxItem | InboxFolder", list[InboxActionDefinition]]:
    """Load a saved target through the same visibility rules as the HTML inbox."""
    from bloomerp.models.communication.inbox.inbox_folder import InboxFolder
    from bloomerp.models.communication.inbox.inbox_item import InboxItem

    if not actor.is_authenticated or not actor.is_active:
        raise Http404("Inbox action target not found.")
    if isinstance(target, InboxItem):
        target = get_object_or_404(
            accessible_inbox_items(actor).select_related("folder"), pk=target.pk
        )
        resolve_definition = target.get_inbox_item_type
    elif isinstance(target, InboxFolder):
        target = get_object_or_404(
            accessible_inbox_folders(actor).select_related("inbox"), pk=target.pk
        )
        resolve_definition = target.inbox_folder_type
    else:
        raise TypeError("An inbox action requires an inbox item or folder.")

    try:
        definition = resolve_definition()
    except ValueError:
        # A saved target can outlast the registration for its type.
        return target, []
    return target, (definition.actions or []) if definition else []


def mark_as_read(request: HttpRequest, item: "InboxItem") -> HttpResponse:
    """Mark the selected item read through its registered handler."""
    item.get_inbox_item_type().on_mark_as_read(item, request)
    return render_message(request, "Item marked as read", "success")


def is_unread(item: "InboxItem") -> bool:
    """Offer the read action only for unread items."""
    return not item.is_read


def delete_item(request: HttpRequest, item: "InboxItem") -> HttpResponse:
    """Delete the selected item through its registered handler."""
    item.get_inbox_item_type().on_delete(item, request)
    return render_page_refresh_with_message(
        request, "Item deleted successfully", "success"
    )


def delete_folder(request: HttpRequest, folder: "InboxFolder") -> HttpResponse:
    """Remove the selected local folder using the existing action contract."""
    folder.delete()
    return render_page_refresh_with_message(
        request, "Inbox folder deleted successfully", "success"
    )


MARK_ALL_AS_READ_ACTION = InboxActionDefinition(
    key="mark_all_as_read", name="Mark All as Read", icon="fa fa-check-double"
)
MARK_INBOX_ITEM_AS_READ_ACTION = InboxActionDefinition(
    key="mark_as_read",
    name="Mark as Read",
    icon="fa fa-check",
    http_method="post",
    execution_func=mark_as_read,
    availability_func=is_unread,
)
DELETE_INBOX_ITEM_ACTION = InboxActionDefinition(
    key="delete_inbox_item",
    name="Delete Inbox Item",
    icon="fa fa-trash",
    is_primary_action=False,
    http_method="post",
    execution_func=delete_item,
)
REPLY_TO_EMAIL_ACTION = InboxActionDefinition(
    key="reply_to_email",
    name="Reply",
    icon="fa fa-reply",
    target="render-item",
    execution_func=reply_to_email,
    availability_func=email_reply_is_available,
)
DELETE_INBOX_FOLDER_ACTION = InboxActionDefinition(
    key="delete_inbox_folder",
    name="Delete Inbox Folder",
    icon="fa fa-trash",
    is_primary_action=False,
    execution_func=delete_folder,
)
