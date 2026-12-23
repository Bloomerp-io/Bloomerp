"""Register inbox actions and render menus using the shared object action contract."""

from collections.abc import Sequence

from django.contrib.contenttypes.models import ContentType
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from django.utils.translation import gettext_noop

from bloomerp.actions import OBJECT_ACTION_REGISTRY, ObjectActionDefinition
from bloomerp.actions.definition import ObjectActionContext
from bloomerp.communication.definition import INBOX_ITEM_RENDER_TARGET
from bloomerp.components.communication.emails.new_email import new_email
from bloomerp.components.communication.emails.reply_to_email import (
    email_reply_is_available,
    reply_to_email,
)
from bloomerp.components.communication.emails.sync_emails import sync_emails
from bloomerp.models.communication.inbox.inbox_folder import InboxFolder
from bloomerp.models.communication.inbox.inbox_item import InboxItem
from bloomerp.services.action_services import render_action
from bloomerp.services.preference_services import PreferenceManager
from bloomerp.utils.callables import model_matches_selector, resolve_model_selector
from bloomerp.utils.requests import render_message, render_page_refresh_with_message


class InboxActionContext(ObjectActionContext):
    """Route record actions through the inbox's shared and owned record checks."""

    def execution_url(self, action_id: str) -> str:
        """Keep submissions scoped to the particular folder or item being rendered."""
        return reverse("components_execute_inbox_action", kwargs={
            "level": "folder" if isinstance(self.object, InboxFolder) else "item",
            "item_id": self.object.pk,
            "action_key": action_id,
        })


def get_inbox_actions(model: type[InboxItem] | type[InboxFolder]) -> list[ObjectActionDefinition]:
    """Include explicit registrations for this model and omit global toolbar actions."""
    actions = []
    for action in OBJECT_ACTION_REGISTRY.values():
        selector = resolve_model_selector(action.models)
        if selector != "__all__" and model_matches_selector(model, selector):
            actions.append(action)
    return actions


def inbox_action_context(
    request: HttpRequest, target: InboxItem | InboxFolder,
) -> InboxActionContext:
    """Bind the action to the same accessible record for display and execution."""
    return InboxActionContext(
        request=request,
        model=type(target),
        content_type=ContentType.objects.get_for_model(target),
        object=target,
    )


def render_inbox_actions(
    request: HttpRequest, target: InboxItem | InboxFolder, actions: Sequence[ObjectActionDefinition],
) -> list[str]:
    """Render visible buttons and custom fragments against this particular target."""
    context = inbox_action_context(request, target)
    values = {"object": target, "request": request, "content_type_id": context.content_type.pk}
    return [
        markup for action in actions
        if (markup := render_action(
            action, context, values, context.execution_url, menu_item=True,
        )).strip()
    ]


def mark_as_read(context: ObjectActionContext) -> HttpResponse:
    """Mark the selected item read through its registered handler."""
    item = context.object
    item.get_inbox_item_type().on_mark_as_read(item, context.request)
    return render_message(context.request, "Item marked as read", "success")


def delete_item(context: ObjectActionContext) -> HttpResponse:
    """Delete the selected item through its registered handler."""
    item = context.object
    item.get_inbox_item_type().on_delete(item, context.request)
    return render_page_refresh_with_message(
        context.request, "Item deleted successfully", "success"
    )


def delete_folder(context: ObjectActionContext) -> HttpResponse:
    """Remove an inbox folder owned by the requesting user."""
    context.object.delete()
    return render_page_refresh_with_message(
        context.request, "Inbox folder deleted successfully", "success"
    )


def email_folder(context: ObjectActionContext) -> bool:
    """Offer email controls only on actual email folders."""
    return isinstance(context, InboxActionContext) and context.object.type == "email"


def supports_folder_controls(context: ObjectActionContext) -> bool:
    """Keep the original folder controls on the types that offered them."""
    return isinstance(context, InboxActionContext) and context.object.type in {
        "all", "email", "in_app_notifications",
    }


def supports_item_controls(context: ObjectActionContext) -> bool:
    """Keep read and delete controls scoped to email and notification items."""
    return isinstance(context, InboxActionContext) and context.object.item_type in {"email", "notification"}


def reading_pane_attrs(context: ObjectActionContext) -> dict[str, str]:
    """Open the composer in the inbox reading pane."""
    return {"hx-target": f"#{INBOX_ITEM_RENDER_TARGET}"}


OBJECT_ACTION_REGISTRY.register(ObjectActionDefinition(
    id="new_email",
    models=InboxFolder,
    label=gettext_noop("New Email"),
    icon="fa fa-pen-to-square",
    methods=("GET",),
    is_visible=email_folder,
    get_button_attrs=reading_pane_attrs,
    execute=lambda context: new_email(context.request, context.object),
))
OBJECT_ACTION_REGISTRY.register(ObjectActionDefinition(
    id="mark_all_as_read",
    models=InboxFolder,
    label=gettext_noop("Mark All as Read"),
    icon="fa fa-check-double",
    methods=("GET",),
    is_visible=supports_folder_controls,
    # Preserve the existing informational response until bulk read is implemented.
    execute=lambda context: render_message(context.request, "Action executed successfully", "info"),
))
OBJECT_ACTION_REGISTRY.register(ObjectActionDefinition(
    id="sync_emails",
    models=InboxFolder,
    label=gettext_noop("Sync Emails"),
    icon="fa fa-sync",
    methods=("GET",),
    is_visible=email_folder,
    get_button_attrs=lambda context: {
        "hx-target": "#bloomerp-general-use-modal-body",
        "bloomerp-open-modal": "bloomerp-general-use-modal",
    },
    execute=lambda context: sync_emails(context.request, context.object),
))
OBJECT_ACTION_REGISTRY.register(ObjectActionDefinition(
    id="delete_inbox_folder",
    models=InboxFolder,
    label=gettext_noop("Delete Inbox Folder"),
    icon="fa fa-trash",
    methods=("POST",),
    is_visible=lambda context: supports_folder_controls(context) and PreferenceManager(
        context.request.user,
    ).can_manage(context.object.inbox),
    execute=delete_folder,
))
OBJECT_ACTION_REGISTRY.register(ObjectActionDefinition(
    id="reply_to_email",
    models=InboxItem,
    label=gettext_noop("Reply"),
    icon="fa fa-reply",
    methods=("GET",),
    is_visible=lambda context: isinstance(context, InboxActionContext) and email_reply_is_available(context.object),
    get_button_attrs=reading_pane_attrs,
    execute=lambda context: reply_to_email(context.request, context.object),
))
OBJECT_ACTION_REGISTRY.register(ObjectActionDefinition(
    id="mark_as_read",
    models=InboxItem,
    label=gettext_noop("Mark as Read"),
    icon="fa fa-check",
    methods=("POST",),
    is_visible=lambda context: supports_item_controls(context) and not context.object.is_read,
    execute=mark_as_read,
))
OBJECT_ACTION_REGISTRY.register(ObjectActionDefinition(
    id="delete_inbox_item",
    models=InboxItem,
    label=gettext_noop("Delete Inbox Item"),
    icon="fa fa-trash",
    methods=("POST",),
    is_visible=supports_item_controls,
    execute=delete_item,
))
