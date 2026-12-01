"""Carrier definitions resolved independently of IM provider configuration."""

from bloomerp.utils.registry import BaseRegistry

from .builtins.telnyx import TELNYX_PROVIDER
from .builtins.twilio import TWILIO_PROVIDER
from .definition import VoIPProviderDefinition


class VoIPProviderRegistry(BaseRegistry[VoIPProviderDefinition]):
    """Index carriers by the provider key stored on a voice connection.

    Registration checks that the key also matches the definition and the
    adapter, giving saved connections a single carrier identity.
    """

    def _register(self, key: str, obj: VoIPProviderDefinition) -> None:
        """Reject duplicate or mismatched carrier identities."""
        if key != obj.id or key != obj.adapter_class.provider_key or self.get(key):
            raise ValueError("Invalid or duplicate VoIP provider ID")
        super()._register(key, obj)


VOIP_PROVIDER_REGISTRY = VoIPProviderRegistry(VoIPProviderDefinition)
VOIP_PROVIDER_REGISTRY.register(TWILIO_PROVIDER)

VOIP_PROVIDER_REGISTRY.register(TELNYX_PROVIDER)
