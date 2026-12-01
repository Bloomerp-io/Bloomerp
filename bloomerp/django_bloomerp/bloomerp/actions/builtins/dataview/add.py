"""Open the create form from the dataview toolbar."""

from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext_noop

from bloomerp.actions.definition import DataviewActionContext, DataviewActionDefinition
from bloomerp.permissions.definition import BloomerpPermission


def can_create_dataview_object(context: DataviewActionContext) -> bool:
    """Enable Add when the model exposes a create route and the user can add records."""
    from bloomerp.permissions.manager import UserPolicyManager
    from bloomerp.utils.models import get_create_view_url

    if context.create_url is not None:
        return True
    if not UserPolicyManager(context.request.user).has_global_permission(
        context.model, BloomerpPermission.ADD,
    ):
        return False
    try:
        reverse(get_create_view_url(context.model))
    except NoReverseMatch:
        return False
    return True


ADD_ACTION = DataviewActionDefinition(
    id="add",
    label=gettext_noop("Add"),
    description="Open a form to create a record in this dataview's model.",
    icon="fa fa-plus",
    shortcut="mod+2",
    is_visible=can_create_dataview_object,
    get_button_attrs=lambda context: {"data-dataview-create-button": "true"},
)
