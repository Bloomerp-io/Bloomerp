"""Expose display settings and saved views as independent toolbar controls."""

from collections.abc import Mapping
from typing import Any

from django.template.loader import render_to_string
from django.utils.translation import gettext_noop

from bloomerp.actions.definition import DataviewActionContext, DataviewActionDefinition


def has_saved_preference(context: DataviewActionContext) -> bool:
    """Show preference controls for a dataview backed by a saved preference."""
    return context.preference is not None and context.preference.pk is not None


def render_preference_control(
    context: DataviewActionContext,
    page_context: Mapping[str, Any],
    *,
    template_name: str,
) -> str:
    """Render a preference control with the active preference and dataview context."""
    return render_to_string(
        template_name,
        {
            **page_context,
            "content_type_id": context.content_type.pk,
            "preference": context.preference,
        },
        request=context.request,
    )


DISPLAY_OPTIONS_ACTION = DataviewActionDefinition(
    id="display-options",
    label=gettext_noop("Display"),
    description="Edit the view type and display settings for the active dataview preference.",
    icon="fa fa-sliders",
    shortcut="mod+5",
    is_visible=has_saved_preference,
    render=lambda context, page_context: render_preference_control(
        context, page_context, template_name="components/objects/dataview_actions/display_options.html",
    ),
)

SELECT_PREFERENCE_ACTION = DataviewActionDefinition(
    id="select-preference",
    label=gettext_noop("Saved Views"),
    description="Switch between saved views for this model.",
    shortcut="mod+6",
    is_visible=has_saved_preference,
    render=lambda context, page_context: render_preference_control(
        context, page_context, template_name="components/objects/dataview_actions/select_preference.html",
    ),
)
