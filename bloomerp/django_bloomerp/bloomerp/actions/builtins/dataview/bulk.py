"""Open the bulk dialog for all matching records or the current selection."""

from typing import Literal

from django.http import HttpResponse, QueryDict
from django.urls import reverse
from django.utils.translation import gettext_noop

from bloomerp.actions.builtins import request_for_form_view
from bloomerp.actions.definition import DataviewActionContext, DataviewActionDefinition
from bloomerp.permissions.definition import BloomerpPermission


def can_use_dataview_bulk_actions(context: DataviewActionContext) -> bool:
    """Offer the bulk dialog to users who can change or delete records in bulk."""
    from bloomerp.permissions.manager import UserPolicyManager

    manager = UserPolicyManager(context.request.user)
    return (
        manager.has_global_permission(context.model, BloomerpPermission.BULK_CHANGE)
        or manager.has_global_permission(context.model, BloomerpPermission.BULK_DELETE)
    )


def open_bulk_dialog(
    context: DataviewActionContext, selection: Literal["filtered", "selected"],
) -> HttpResponse:
    """Pass the active query and selection to the permission-checked bulk view."""
    from bloomerp.components.objects.dataviews.bulk_actions import bulk_actions

    query = QueryDict(context.querystring, mutable=True)
    query["selection"] = selection
    if selection == "selected":
        query.setlist("selected_ids", context.selected_ids)
    if context.render_id:
        query["_dataview_instance"] = context.render_id
    kwargs = {"content_type_id": context.content_type.pk}
    path = reverse("components_bulk_actions", kwargs=kwargs)
    return bulk_actions(request_for_form_view(context.request, path, query), **kwargs)


def open_bulk_selected(context: DataviewActionContext) -> HttpResponse:
    """Open the bulk dialog when the dataview has an accessible selection."""
    if not context.selected_ids:
        return HttpResponse(status=400)
    return open_bulk_dialog(context, "selected")


def bulk_button_attrs(context: DataviewActionContext) -> dict[str, str]:
    """Load the bulk fragment into its dialog."""
    return {
        "hx-target": "#bulk-actions-modal-body",
        "hx-push-url": "false",
        "bloomerp-open-modal": "bulk-actions-modal",
    }


BULK_MATCHING_ACTION = DataviewActionDefinition(
    id="bulk-all-matching",
    methods=("GET",),
    label=gettext_noop("All matching records"),
    description="Open bulk operations for every record matching the active search and filters.",
    icon="fa fa-filter",
    is_visible=can_use_dataview_bulk_actions,
    execute=lambda context: open_bulk_dialog(context, "filtered"),
    get_button_attrs=bulk_button_attrs,
)

BULK_SELECTED_ACTION = DataviewActionDefinition(
    id="bulk-selected-records",
    methods=("GET",),
    label=gettext_noop("Selected records"),
    description="Open bulk operations for the records selected in this dataview.",
    icon="fa fa-list-check",
    requires_selection=True,
    is_visible=can_use_dataview_bulk_actions,
    execute=open_bulk_selected,
    get_button_attrs=bulk_button_attrs,
)
