"""Build an action that opens an authorized dataview."""

from typing import Literal, cast

from django.db.models import Model

from bloomerp.actions.definition import ObjectActionDefinition
from bloomerp.actions.shortcuts import dataview_action_factory
from bloomerp.filters.definition import Filters
from bloomerp.tokens import RequestToken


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
    return cast(
        ObjectActionDefinition,
        dataview_action_factory(
            id=id,
            action_type="object",
            model=model,
            label=label,
            filters=filters,
            request_token=request_token,
            target=target,
            size="lg",
            is_visible=lambda context: request_token is None or context.request.user.is_authenticated,
        ),
    )
