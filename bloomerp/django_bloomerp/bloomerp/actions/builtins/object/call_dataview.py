"""Build an action that opens an authorized dataview."""

from typing import Literal

from django.db.models import Model
from django.utils.translation import gettext

from bloomerp.actions.builtins import dataview_action_url, navigation_action_attrs
from bloomerp.actions.definition import ObjectActionContext, ObjectActionDefinition
from bloomerp.filters.definition import Filters
from bloomerp.tokens import RequestToken, request_context_attributes


def call_dataview_action(
    id: str,
    model: type[Model],
    label: str,
    *,
    filters: Filters | None = None,
    request_token: RequestToken | None = None,
    target: Literal["main", "modal", "drawer"] = "modal",
) -> ObjectActionDefinition:
    """Open an existing dataview with initial filters and optional signed context."""
    def button_attrs(context: ObjectActionContext) -> dict[str, str]:
        """Supply the view URL, overlay attributes, and request context headers."""
        url = dataview_action_url(model, filters, standalone=target == "main")
        attrs = navigation_action_attrs(url, target, gettext(label), "lg")
        if request_token is not None:
            attrs.update(request_context_attributes(context.request, request_token))
        return attrs

    return ObjectActionDefinition(
        id=id, label=label, get_button_attrs=button_attrs,
        is_visible=lambda context: request_token is None or context.request.user.is_authenticated,
    )
