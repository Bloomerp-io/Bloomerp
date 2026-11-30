"""Typed carrier contracts, separate from conversation and database persistence."""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from django.http import HttpRequest
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _
from pydantic import BaseModel, ConfigDict, Field

from bloomerp.utils.registry import RegistryDefinition


@dataclass(frozen=True)
class VoIPCapabilities:
    """Describe effective transport operations for one configured account."""

    sms: bool = False
    voice: bool = False
    browser_calling: bool = False
    history_sync: bool = False


@dataclass(frozen=True)
class VoIPNumberData:
    """Normalize a provider-owned number without local assignments or labels."""

    external_id: str
    number: str
    name: str
    sms: bool
    voice: bool


@dataclass(frozen=True)
class VoIPCallData:
    """Normalize one provider leg for idempotent history reconciliation."""

    external_id: str
    parent_id: str
    from_address: str
    to_address: str
    direction: str
    status: str
    started_at: datetime | None
    ended_at: datetime | None
    duration: int


@dataclass(frozen=True)
class VoIPContext:
    """Supply server-only credentials and nonsecret connection configuration."""

    connection_id: str
    account_id: str
    settings: Mapping[str, Any] = field(repr=False)
    credentials: Mapping[str, str] = field(repr=False)


class VoIPConfiguration(BaseModel):
    """Define common typed setup fields for carrier connection wizards."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=255, title=_("Connection name"))

    def external_account_id(self) -> str:
        """Return the account identifier used to bind verified webhooks."""
        raise NotImplementedError


class VoIPNumberOptions(BaseModel):
    """Validate provider-owned operation inputs without accepting undeclared keys."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    field_choices: ClassVar[Mapping[str, tuple[tuple[str, str], ...]]] = {}


class BaseVoIPAdapter(ABC):
    """Normalize carrier operations without owning database or inbox writes."""

    provider_key: str

    def __init__(self, context: VoIPContext) -> None:
        """Bind a carrier adapter to one configured account."""
        self.context = context

    @abstractmethod
    def validate_connection(self) -> VoIPCapabilities:
        """Verify account access and return effective capabilities."""
        raise NotImplementedError

    @abstractmethod
    def list_numbers(self) -> tuple[VoIPNumberData, ...]:
        """Fetch the complete account inventory before changing local state."""
        raise NotImplementedError

    def sync_calls(self, since: datetime | None) -> tuple[VoIPCallData, ...]:
        """Fetch history when supported by the carrier."""
        raise NotImplementedError

    def send_sms(self, sender: str, recipient: str, body: str, callback: str) -> str:
        """Send an SMS once and return its provider identifier."""
        raise NotImplementedError

    def search_numbers(self, options: Mapping[str, Any]) -> tuple[VoIPNumberData, ...]:
        """Find available carrier numbers without reserving or purchasing them."""
        raise NotImplementedError

    def provision_number(
        self,
        number: str,
        name: str,
        options: Mapping[str, Any],
        callbacks: Mapping[str, str],
    ) -> VoIPNumberData:
        """Purchase one exact number and configure its application callbacks."""
        raise NotImplementedError

    def callback_url(self, kind: str, **kwargs: Any) -> str:
        """Resolve a provider-specific callback address from trusted configuration."""
        raise NotImplementedError

    def verify_request(self, request: HttpRequest, kind: str, **kwargs: Any) -> bool:
        """Reject incoming requests unless the carrier implementation authenticates them."""
        return False

    def browser_call_reference(self, call_id: UUID) -> str:
        """Return the opaque reservation reference expected by this provider's browser driver."""
        return str(call_id)

    def browser_token(self, identity: str) -> str:
        """Issue short-lived credentials for one authorized browser identity."""
        raise NotImplementedError


class VoIPProviderDefinition(RegistryDefinition):
    """Declare a carrier’s account settings and transport adapter.

    The connection wizard validates the configuration with the carrier’s
    schema. Match the definition ID to the adapter’s provider_key. The
    definition can advertise number selection, callbacks, and calling support.

    <!--START_BLOOMERP_EXAMPLE title="Register a project carrier using an existing adapter" kind="extension"-->
    Give the variant a unique adapter key and keep the existing connection
    schema and capability declarations.

    ```python
    from bloomerp.communication.builtins.voip.builtins.telnyx import TELNYX_PROVIDER, TelnyxAdapter
    from bloomerp.communication.builtins.voip.registry import VOIP_PROVIDER_REGISTRY


    class DispatchCarrierAdapter(TelnyxAdapter):
        '''Identify the Telnyx-backed carrier for dispatch.'''

        provider_key = "example_dispatch_carrier"


    dispatch_carrier = TELNYX_PROVIDER.model_copy(
        update={
            "id": DispatchCarrierAdapter.provider_key,
            "display_name": "Dispatch carrier",
            "adapter_class": DispatchCarrierAdapter,
        },
    )
    VOIP_PROVIDER_REGISTRY.register(dispatch_carrier)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Limit a carrier preset to one user per number" kind="extension"-->
    Use the carrier’s existing number setup and configure the assignment limit
    on the new provider entry.

    ```python
    from bloomerp.communication.builtins.voip.builtins.twilio import TWILIO_PROVIDER, TwilioAdapter
    from bloomerp.communication.builtins.voip.registry import VOIP_PROVIDER_REGISTRY


    class SingleUserCarrierAdapter(TwilioAdapter):
        '''Identify the Twilio-backed carrier for individual lines.'''

        provider_key = "example_single_user_carrier"


    single_user_carrier = TWILIO_PROVIDER.model_copy(
        update={
            "id": SingleUserCarrierAdapter.provider_key,
            "display_name": "Individual lines",
            "adapter_class": SingleUserCarrierAdapter,
            "max_assigned_users": 1,
        },
    )
    VOIP_PROVIDER_REGISTRY.register(single_user_carrier)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    model_config = ConfigDict(frozen=True)
    _positional_fields = (
        "id",
        "display_name",
        "icon",
        "description",
        "config_schema",
        "adapter_class",
        "number_search_schema",
        "number_purchase_schema",
        "purchase_notice",
        "pricing_url",
        "account_id_field",
        "immutable_config_fields",
        "callback_labels",
        "callback_help",
        "configuration_help",
        "webhook_handlers",
        "browser_driver",
        "operation_errors",
        "max_sms_length",
        "max_assigned_users",
    )

    id: str = Field(description="Stable ID for the phone provider.")
    display_name: str | Promise = Field(description="Provider name in the connection editor.")
    icon: str = Field(description="Icon shown for this provider.")
    description: str | Promise = Field(description="Summary of the supported calling and messaging transport.")
    config_schema: type[VoIPConfiguration] = Field(
        description="Pydantic model used to validate provider connection settings.",
    )
    adapter_class: type[BaseVoIPAdapter] = Field(description="Class implementing provider operations.")
    number_search_schema: type[VoIPNumberOptions] | None = Field(
        default=None,
        description="Options for searching available phone numbers.",
    )
    number_purchase_schema: type[VoIPNumberOptions] | None = Field(
        default=None,
        description="Options for buying a phone number.",
    )
    purchase_notice: str | Promise = Field(
        default="",
        description="Provider-specific information shown before buying a number.",
    )
    pricing_url: str = Field(default="", description="Link to the provider's pricing page.")
    account_id_field: str = Field(
        default="",
        description="Configuration field that identifies the connected provider account.",
    )
    immutable_config_fields: tuple[str, ...] = Field(
        default=(),
        description="Settings that become fixed after connecting.",
    )
    callback_labels: Mapping[str, str | Promise] = Field(
        default_factory=dict,
        description="Display names for provider callback endpoints.",
    )
    callback_help: str | Promise = Field(default="", description="Instructions for configuring callbacks.")
    configuration_help: str | Promise = Field(
        default="",
        description="Help displayed with the connection settings.",
    )
    webhook_handlers: Mapping[str, str] = Field(
        default_factory=dict,
        description="Import paths for provider event handlers by event key.",
    )
    browser_driver: str = Field(default="", description="Browser calling integration key.")
    operation_errors: tuple[type[Exception], ...] = Field(
        default=(ValueError,),
        description="Provider exceptions handled as operation failures.",
    )
    max_sms_length: int = Field(
        default=1600,
        description="Maximum number of characters for an SMS submission.",
    )
    max_assigned_users: int | None = Field(
        default=None,
        description="Maximum number of users assignable to a phone line, when limited.",
    )

    def create_adapter(self, context: VoIPContext) -> BaseVoIPAdapter:
        """Construct a server-side adapter from freshly resolved secrets."""
        return self.adapter_class(context)
