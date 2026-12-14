"""Expose the dataview's filter editor as a toolbar control."""

from django.template.loader import render_to_string
from django.utils.translation import gettext_noop

from bloomerp.actions.definition import DataviewActionDefinition


FILTER_ACTION = DataviewActionDefinition(
    id="filter",
    label=gettext_noop("Filter"),
    description="Edit the conditions used to select records in the dataview.",
    icon="fa fa-filter",
    shortcut="mod+1",
    render=lambda context, page_context: render_to_string(
        "components/objects/dataview_actions/filter.html",
        {
            **page_context,
            "content_type_id": context.content_type.pk,
            "initial_filters": page_context.get("initial_filters", context.request.GET.get("filter")),
        },
        request=context.request,
    ),
)
