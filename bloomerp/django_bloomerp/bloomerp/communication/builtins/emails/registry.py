"""Registry for BloomERP email providers."""

from bloomerp.communication.builtins.emails.email_providers import (
    EmailProvider,
    EmailProviderDefinition,
)
from bloomerp.utils.registry import BaseRegistry


class EmailProviderRegistry(BaseRegistry[EmailProviderDefinition]):
    """Register email transports by symbolic alias and account provider ID.

    Account setup reads its provider choices from the registry. Saved accounts
    resolve their adapter through the provider ID.
    """

    def _register(self, key: str, obj: EmailProviderDefinition) -> None:
        """Store the provider under its lookup alias and reject a duplicate ID."""
        if any(provider.id == obj.id for provider in self.values()):
            raise ValueError(f"Email provider ID {obj.id!r} is already registered")
        super()._register(key, obj)

    def get(self, key: str) -> EmailProviderDefinition | None:
        """Resolve the provider by its lookup alias or persisted ID."""
        registered = super().get(key)
        if registered is not None:
            return registered
        return next(
            (provider for provider in self.values() if provider.id == key),
            None,
        )

    def choices(self) -> list[tuple[str, str]]:
        """Return stored provider IDs and names for account choices."""
        return [(provider.id, provider.name) for provider in self.values()]


EMAIL_PROVIDER_REGISTRY = EmailProviderRegistry(EmailProviderDefinition)

for provider in EmailProvider:
    EMAIL_PROVIDER_REGISTRY.register(provider.name, provider.value)


def email_provider_choices() -> list[tuple[str, str]]:
    """Return provider choices lazily so extension registrations are included."""
    return EMAIL_PROVIDER_REGISTRY.choices()
