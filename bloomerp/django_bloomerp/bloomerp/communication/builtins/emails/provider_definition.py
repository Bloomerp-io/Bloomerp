"""Provider-neutral registration contracts for email transports and authorization."""

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from django.utils.functional import Promise
from pydantic import ConfigDict, Field, SkipValidation

from bloomerp.utils.registry import RegistryDefinition

from .base_adapter import BaseEmailAdapter


class EmailSyncMode(Enum):
    """Synchronization strategies understood by the shared email dispatcher."""

    POLLING = "polling"
    PUSH = "push"

    @property
    def label(self) -> str:
        """Return the human-readable synchronization mode."""
        return self.value.title()


def _default_sync_modes() -> list[EmailSyncMode]:
    """Give each provider its own backwards-compatible list of polling modes."""
    return [EmailSyncMode.POLLING]


@dataclass(frozen=True)
class EmailSyncCapability:
    """Declare a provider's supported scheduling strategies and defaults."""

    default_mode: EmailSyncMode = EmailSyncMode.POLLING
    default_poll_interval_minutes: int = 5
    supported_modes: list[EmailSyncMode] = field(default_factory=_default_sync_modes)


class StartEmailAuthorization(Protocol):
    """Build a consent URL using the framework's state and PKCE verifier."""

    def __call__(
        self,
        adapter: BaseEmailAdapter,
        *,
        redirect_uri: str,
        state: str,
        code_verifier: str,
    ) -> str:
        """Return the remote authorization URL without persisting an account."""
        ...


class CompleteEmailAuthorization(Protocol):
    """Exchange a code and populate the candidate account's verified credentials."""

    def __call__(
        self,
        adapter: BaseEmailAdapter,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> None:
        """Validate consent and identity before filling tokens on the candidate."""
        ...


@dataclass(frozen=True)
class EmailAuthorizationDefinition:
    """Opt into shared authorization, callback, reconnect and disconnect handling."""

    start: StartEmailAuthorization
    complete: CompleteEmailAuthorization
    label: str = "Connect account"
    disconnect: Callable[[BaseEmailAdapter], None] | None = None
    prepare: Callable[[BaseEmailAdapter], None] | None = None


class EmailProviderDefinition(RegistryDefinition):
    """Describe an email transport and the fields required to connect an account.

    The registry resolves the transport from the provider ID stored on the
    account. The definition controls setup fields, defaults, authorization,
    and synchronization capabilities.

    <!--START_BLOOMERP_EXAMPLE title="Add an account preset for a known mail server" kind="extension"-->
    Reuse the IMAP and SMTP adapter. Use the example hosts as placeholders for
    your organization’s servers.

    ```python
    from bloomerp.communication.builtins.emails.email_providers import EmailProvider
    from bloomerp.communication.builtins.emails.provider_definition import EmailProviderDefinition
    from bloomerp.communication.builtins.emails.registry import EMAIL_PROVIDER_REGISTRY

    imap = EmailProvider.IMAP.value
    operations = EmailProviderDefinition(
        id="example_operations_mail",
        name="Operations mail",
        description="IMAP and SMTP setup for operations mailboxes.",
        icon=imap.icon,
        adapter_class=imap.adapter_class,
        fields=imap.fields,
        required_fields=imap.required_fields,
        initial={"imap_host": "imap.example.com", "smtp_host": "smtp.example.com"},
    )
    EMAIL_PROVIDER_REGISTRY.register("EXAMPLE_OPERATIONS_MAIL", operations)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Set the polling interval for a provider preset" kind="extension"-->
    Keep the original transport and account fields while publishing a
    different polling default.

    ```python
    from bloomerp.communication.builtins.emails.email_providers import EmailProvider
    from bloomerp.communication.builtins.emails.provider_definition import EmailSyncCapability
    from bloomerp.communication.builtins.emails.registry import EMAIL_PROVIDER_REGISTRY

    archive_mail = EmailProvider.IMAP.value.model_copy(
        update={
            "id": "example_archive_mail",
            "name": "Archive mail",
            "sync_capabilities": EmailSyncCapability(default_poll_interval_minutes=15),
        },
    )
    EMAIL_PROVIDER_REGISTRY.register("EXAMPLE_ARCHIVE_MAIL", archive_mail)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    model_config = ConfigDict(frozen=True)
    _positional_fields = (
        "id",
        "name",
        "description",
        "icon",
        "adapter_class",
        "fields",
        "required_fields",
        "initial",
        "setup_instructions",
        "sync_capabilities",
        "authorization",
        "mailbox_defaults",
    )

    id: str = Field(description="Stable ID stored on email accounts that use this provider.")
    name: str = Field(description="Name shown when adding an email account.")
    description: str | Promise = Field(description="Summary of the provider's supported transport.")
    icon: str = Field(description="Icon shown for this provider.")
    adapter_class: type[BaseEmailAdapter] = Field(
        description="Transport adapter class for incoming and outgoing email.",
    )
    fields: list[str] = Field(
        default_factory=list,
        description="Connection form fields offered by this provider.",
    )
    required_fields: list[str] = Field(
        default_factory=list,
        description="Connection form fields that must be supplied.",
    )
    initial: dict[str, Any] = Field(default_factory=dict, description="Initial connection form values.")
    setup_instructions: str | None = Field(
        default=None,
        description="Setup instructions shown to the account owner.",
    )
    sync_capabilities: EmailSyncCapability = Field(
        default_factory=EmailSyncCapability,
        description="Sync features implemented by this provider.",
    )
    authorization: SkipValidation[EmailAuthorizationDefinition] | None = Field(
        default=None,
        description="OAuth setup metadata when the provider uses authorization.",
    )
    mailbox_defaults: Callable[[BaseEmailAdapter], dict[str, dict[str, Any]]] | None = Field(
        default=None,
        description="Callback that supplies initial folder settings for a connected mailbox.",
    )
