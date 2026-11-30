"""Resolve typed extension hooks and deferred model selectors."""

from collections.abc import Callable
from typing import Any, Literal, cast

from django.db.models import Model
from django.utils.module_loading import import_string

type ModelSelection = type[Model] | list[type[Model]] | Literal["__all__"] | None
type ModelSelector = ModelSelection | Callable[[], ModelSelection]


def resolve_model_selector(selector: ModelSelector) -> ModelSelection:
    """Evaluate a deferred model selector without instantiating model classes."""
    if callable(selector) and not (
        isinstance(selector, type) and issubclass(selector, Model)
    ):
        return selector()
    return selector


def model_matches_selector(model: type[Model], selector: ModelSelector) -> bool:
    """Check whether the selector includes this exact Django model class."""
    selection = resolve_model_selector(selector)
    if selection == "__all__":
        return True
    if isinstance(selection, list):
        return any(model_matches_selector(model, item) for item in selection)
    return selection is model

def resolve_hook[Hook: Callable[..., Any]](hook: Hook | str) -> Hook:
    """Resolve an extension hook and reject import paths that are not callable."""
    resolved = import_string(hook) if isinstance(hook, str) else hook
    if not callable(resolved):
        raise TypeError("An extension hook must resolve to a callable.")
    return cast(Hook, resolved)
