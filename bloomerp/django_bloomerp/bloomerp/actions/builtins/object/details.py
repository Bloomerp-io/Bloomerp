"""Open activity, comments, and contact controls for a record."""

from collections.abc import Mapping
from copy import copy
from typing import Any

from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils.translation import gettext_noop

from bloomerp.actions.definition import ObjectActionContext, ObjectActionDefinition


def open_activity(context: ObjectActionContext) -> HttpResponse:
    """Return the activity component for the selected record."""
    from bloomerp.components.activity.activity_log import activity_log

    request = copy(context.request)
    request.GET = request.GET.copy()
    request.GET["content_type_id"] = str(context.content_type.pk)
    request.GET["object_id"] = str(context.object.pk)
    return activity_log(request)


def open_comments(context: ObjectActionContext) -> HttpResponse:
    """Return the comments component for the selected record."""
    from bloomerp.components.objects.details.comments import comments

    return comments(context.request, context.content_type.pk, str(context.object.pk))


def has_contact_fields(context: ObjectActionContext) -> bool:
    """Offer contact controls for models with email or phone fields."""
    from bloomerp.services.object_contact_services import contact_fields

    return bool(contact_fields(context.model))


def render_contact(context: ObjectActionContext, page_context: Mapping[str, Any]) -> str:
    """Render contact menu items for the record's readable contact fields."""
    from bloomerp.services.object_contact_services import object_contact_context

    return render_to_string(
        "components/objects/details/contact_actions.html",
        {
            **page_context,
            **object_contact_context(context),
            "action_context": context,
        },
        request=context.request,
    )


SIDEBAR_BUTTON_ATTRS = {
    "class": "btn btn-secondary btn-sm",
    "hx-target": "next [data-detail-sidebar-content]",
    "hx-animation": True,
}


ACTIVITY_ACTION = ObjectActionDefinition(
    id="activity",
    methods=("GET",),
    label=gettext_noop("Activity"),
    description="Show changes recorded for this record in its detail sidebar.",
    icon="fa fa-history",
    shortcut="d then a",
    is_visible=lambda context: context.dataview is None,
    execute=open_activity,
    get_button_attrs=lambda context: {**SIDEBAR_BUTTON_ATTRS, "data-detail-sidebar-view": "activity"},
)

COMMENTS_ACTION = ObjectActionDefinition(
    id="comments",
    methods=("GET",),
    label=gettext_noop("Comments"),
    description="Open the conversation attached to this record in its detail sidebar.",
    icon="fa fa-comments",
    shortcut="d then m",
    is_visible=lambda context: context.dataview is None,
    execute=open_comments,
    get_button_attrs=lambda context: {**SIDEBAR_BUTTON_ATTRS, "data-detail-sidebar-view": "comments"},
)

CONTACT_ACTION = ObjectActionDefinition(
    id="contact",
    label=gettext_noop("Contact"),
    description="Show available communication options for readable contact fields.",
    icon="fa fa-address-book",
    shortcut="d then c",
    is_visible=has_contact_fields,
    render=render_contact,
)
