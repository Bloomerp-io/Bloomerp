from collections.abc import Callable
from typing import Any, Literal, cast

from django.db.models import Model

from bloomerp.actions.definition import ObjectActionContext, ObjectActionDefinition
from bloomerp.actions.shortcuts import InitialValues, create_object_action_factory
from bloomerp.tokens import RequestToken


def create_object_action(
    model: type[Model] | str,
    *,
    target: Literal["main", "modal", "drawer"] = "modal",
    initial: InitialValues | Callable[[ObjectActionContext], InitialValues] | None = None,
    id: str | None = None,
    label: str | None = None,
    icon: str | None = "fa fa-plus",
    title: str | None = None,
    size: str = "md",
    button_attrs: dict[str, Any] | Callable[[ObjectActionContext], dict[str, Any]] | None = None,
    is_visible: Callable[[ObjectActionContext], bool] | None = None,
    request_token: RequestToken | Callable[[ObjectActionContext], RequestToken | None] | None = None,
) -> ObjectActionDefinition:
    """Open a prefilled create form from a record through the shared action factory."""
    return cast(
        ObjectActionDefinition,
        create_object_action_factory(
            id=id,
            action_type="object",
            model=model,
            target=target,
            initial=initial,
            label=label,
            icon=icon,
            title=title,
            size=size,
            button_attrs=button_attrs,
            is_visible=is_visible,
            request_token=request_token,
        ),
    )
