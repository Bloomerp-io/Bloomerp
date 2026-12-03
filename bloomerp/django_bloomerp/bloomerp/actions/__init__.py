from typing import TYPE_CHECKING

from bloomerp.utils.registry import BaseRegistry

from .definition import DataviewActionDefinition, ObjectActionDefinition
from .shortcuts import *

if TYPE_CHECKING:
    from .registry import DATAVIEW_ACTION_REGISTRY, OBJECT_ACTION_REGISTRY
    


def __getattr__(name: str) -> BaseRegistry[DataviewActionDefinition] | BaseRegistry[ObjectActionDefinition]:
    """Load the registries after model configuration types are available."""
    if name in {"DATAVIEW_ACTION_REGISTRY", "OBJECT_ACTION_REGISTRY"}:
        from . import registry

        return getattr(registry, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "ObjectActionDefinition",
    "DataviewActionDefinition",
    "DATAVIEW_ACTION_REGISTRY",
    "OBJECT_ACTION_REGISTRY",
    "SendEmailOptions",
    "OverlaySize",
    "component_action_factory",
    "download_action_factory",
    "send_email_action_factory",
    "form_action_factory",
    "dataview_action_factory",
    "create_object_action_factory",
    "object_detail_action_factory",
    "confirm_action_factory",
    "redirect_action_factory",
    "open_tab_factory",
    "file_picker_action_factory",
]
