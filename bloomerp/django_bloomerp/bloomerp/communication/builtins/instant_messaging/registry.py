"""Extensible IM provider registry, shared by setup, adapters and presentation."""

from bloomerp.utils.registry import BaseRegistry
from .builtins.bloomerp import INTERNAL_IM_PROVIDER
from .builtins.slack import SLACK_IM_PROVIDER
from .builtins.whatsapp import WHATSAPP_IM_PROVIDER
from .definition import IMProviderDefinition


class IMProviderRegistry(BaseRegistry[IMProviderDefinition]):
    """Index messaging providers by symbolic alias and stored provider ID.

    Registration rejects ambiguous keys and checks that the provider ID
    matches the declared adapter. Setup choices reflect the current registry.
    """

    def _register(self, key: str, obj: IMProviderDefinition) -> None:
        """Reject ambiguous symbolic or persisted identifiers before registration."""
        if not isinstance(obj, IMProviderDefinition):
            raise TypeError("Expected an IMProviderDefinition.")
        for registered_key, provider in self.items():
            if obj.id in (registered_key, provider.id) or key == provider.id:
                raise ValueError(f"IM provider ID {obj.id!r} is already registered")
        if obj.adapter_class.provider_key != obj.id:
            raise ValueError("Provider and adapter keys must match.")
        super()._register(key, obj)

    def get(self, key: str) -> IMProviderDefinition | None:
        """Resolve the provider by its lookup alias or persisted ID."""
        registered = super().get(key)
        if registered is not None:
            return registered
        for provider in self.values():
            if provider.id == key:
                return provider
        return None

    def choices(self) -> list[tuple[str, str]]:
        """Build setup choices lazily so project-level extensions are included."""
        return [(provider.id, provider.display_name) for provider in self.values()]


IM_PROVIDER_REGISTRY = IMProviderRegistry(IMProviderDefinition)

IM_PROVIDER_REGISTRY.register("INTERNAL", INTERNAL_IM_PROVIDER)
IM_PROVIDER_REGISTRY.register("WHATSAPP", WHATSAPP_IM_PROVIDER)
IM_PROVIDER_REGISTRY.register("SLACK", SLACK_IM_PROVIDER)


def im_provider_choices() -> list[tuple[str, str]]:
    """Return current provider choices without freezing extension registrations."""
    return IM_PROVIDER_REGISTRY.choices()


from .builtins.phone import PHONE_IM_PROVIDER

IM_PROVIDER_REGISTRY.register("PHONE", PHONE_IM_PROVIDER)
