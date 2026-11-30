"""Shared storage and lookup for Bloomerp extension registries."""

from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema


class RegistryDefinition(BaseModel):
    """Describe a registered extension with typed fields and tagged examples."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")
    _positional_fields: ClassVar[tuple[str, ...]] = ()

    id: str = Field(min_length=1, description="Stable identifier used by this definition.")
    documentation: SkipJsonSchema[str] = Field(
        default="",
        exclude=True,
        repr=False,
        description="Markdown and tagged examples included in the generated developer reference.",
    )

    def __init__(self, /, *args: Any, **data: Any) -> None:
        """Validate a definition and preserve positional arguments of former dataclasses."""
        names = type(self)._positional_fields
        if len(args) > len(names):
            raise TypeError(f"{type(self).__name__} accepts at most {len(names)} positional arguments.")
        for name, value in zip(names, args):
            if name in data:
                raise TypeError(f"Multiple values for {name!r}.")
            data[name] = value
        super().__init__(**data)


class BaseRegistry[RegistryItem: RegistryDefinition]:
    """Store typed definitions under stable lookup IDs in registration order.

    Register a definition by its ID or supply a lookup alias with it. Read
    the definitions and their lookup identifiers through items(), and use
    get() to resolve one entry. Subclasses can check feature-specific
    constraints before using the shared storage.
    """

    def __init__(self, registry_item_class: type[RegistryItem]) -> None:
        """Initialize an empty registry for the given definition type."""
        self.registry_item_class = registry_item_class
        self._registry: dict[str, RegistryItem] = {}

    def register(self, identifier: str | RegistryItem, obj: RegistryItem | None = None) -> None:
        """Register a definition by its ID or by an explicit lookup identifier."""
        if isinstance(identifier, self.registry_item_class) and obj is None:
            obj = identifier
            identifier = obj.id
        if not isinstance(identifier, str) or not isinstance(obj, self.registry_item_class):
            raise TypeError(f"Expected a registry ID and a {self.registry_item_class.__name__} definition")
        self._register(identifier, obj)

    def _register(self, identifier: str, obj: RegistryItem) -> None:
        """Apply this registry's registration rules to a normalized entry."""
        self._store(identifier, obj)

    def _store(self, key: str, obj: RegistryItem, *, replace: bool = False) -> None:
        """Validate and store an entry, allowing subclasses to support replacement."""
        if not isinstance(obj, self.registry_item_class):
            raise TypeError(f"Object must be an instance of {self.registry_item_class.__name__}")
        if not replace and key in self._registry:
            raise ValueError("Already registered")
        self._registry[key] = obj

    def unregister(self, key: str) -> RegistryItem:
        """Remove and return the entry registered under the given key."""
        try:
            return self._registry.pop(key)
        except KeyError as error:
            raise KeyError(f"No item registered with key {key!r}") from error

    def get(self, key: str) -> RegistryItem | None:
        """Look up an entry by key, returning None if it is absent."""
        return self._registry.get(key)

    def __getattr__(self, key: str) -> RegistryItem:
        """Allows you to access registry items as attributes by their key."""
        try:
            return self._registry[key]
        except KeyError as error:
            raise AttributeError(f"{type(self).__name__!s} has no attribute {key!r}") from error
    
    def values(self) -> list[RegistryItem]:
        """Return a snapshot of definitions in registration order."""
        return list(self._registry.values())

    def items(self) -> list[tuple[str, RegistryItem]]:
        """Return a snapshot of lookup IDs and definitions in registration order."""
        return list(self._registry.items())

    def clear(self) -> None:
        """Remove all entries from the registry."""
        self._registry.clear()
