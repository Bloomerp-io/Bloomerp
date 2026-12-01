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
]
