"""Shared registries for integration providers and event handlers."""

from bloomerp.integrations.definition import (
    BloomerpIntegrationDefinition,
    IntegrationEventHandler,
)
from bloomerp.utils.registry import BaseRegistry


class BloomerpIntegrationRegistry(BaseRegistry[BloomerpIntegrationDefinition]):
    """Resolve integrations by the provider ID used by connections and callback routes."""

    def _register(self, key: str, obj: BloomerpIntegrationDefinition) -> None:
        """Register a provider under its canonical ID so callbacks and lookups agree."""
        if key != obj.id:
            raise ValueError("Integration registry ID must match the definition ID.")
        from bloomerp.integrations.execution import (
            integration_actions,
            refresh_record_hooks,
        )

        actions = integration_actions(obj)
        if any(registry.get(action.id) is not None for registry, action in actions):
            raise ValueError(f"Action IDs for {key!r} are already registered.")
        super()._register(key, obj)
        for registry, action in actions:
            registry.register(action)
        refresh_record_hooks()

    def unregister(self, key: str) -> BloomerpIntegrationDefinition:
        """Remove the integration and its generated toolbar and record actions."""
        from bloomerp.integrations.execution import (
            integration_actions,
            refresh_record_hooks,
        )

        definition = super().unregister(key)
        for registry, action in integration_actions(definition):
            registry.unregister(action.id)
        refresh_record_hooks()
        return definition

    def clear(self) -> None:
        """Remove all definitions together with their generated actions."""
        for definition in self.values():
            self.unregister(definition.id)


INTEGRATION_REGISTRY = BloomerpIntegrationRegistry(BloomerpIntegrationDefinition)
INTEGRATION_EVENT_HANDLER_REGISTRY = BaseRegistry(IntegrationEventHandler)
