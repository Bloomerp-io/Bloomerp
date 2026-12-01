"""Provider-neutral contracts for IM presentation, discovery and transport.

Adapters never create conversations/messages. Native directory lookup applies
user visibility; the controller rechecks authorization before persistence.
The messaging controller persists once, commits, and then dispatches transport.
Provider IDs are opaque strings scoped by connection (and endpoint as needed).
These DTOs do not depend on Django IM models.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, Required, TypedDict
from uuid import UUID

from django.http import HttpRequest, HttpResponse
from django.utils.functional import Promise

if TYPE_CHECKING:
    from bloomerp.models.base_bloomerp_model import BloomerpModel
    from bloomerp.models.communication.conferencing import ConferenceSession
    from bloomerp.models.communication.instant_messaging import (
        IMConversation,
        IMIdentity,
        IMMessage,
    )
    from bloomerp.models.users.user import AbstractBloomerpUser
else:
    # These names occur in callback annotations while Django loads the registry.
    AbstractBloomerpUser = BloomerpModel = IMConversation = IMIdentity = Any
    ConferenceSession = IMMessage = Any

from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from bloomerp.communication.definition import (
    InboxFolderTypeDefinition,
    InboxItemTypeDefinition,
)
from bloomerp.communication.inbox_sources import InboxEventSource
from bloomerp.utils.registry import RegistryDefinition

from .inbox_source import read_conversation_details, render_inbox_conversation


class IMUnsupportedOperation(NotImplementedError):
    """An operation is outside this connection's supported capabilities."""


class IMAdapterNotReady(NotImplementedError):
    """An adapter is a draft and has no operational provider transport yet."""


@dataclass(frozen=True)
class IMCapabilities:
    """Describe effective connection features; unavailable features default off.

    Directory mode distinguishes a browsable remote directory, contact updates
    received through synchronization, a service-scoped staff directory, and no
    directory. Provider support does not replace per-user authorization.
    """

    groups: bool = False
    create_groups: bool = False
    quoted_replies: bool = False
    threads: bool = False
    attachments: bool = False
    read_receipts: bool = False
    typing: bool = False
    reactions: bool = False
    edits: bool = False
    history_sync: bool = False
    outbound_templates: bool = False
    directory: Literal["none", "staff", "remote", "sync"] = "none"
    manual_address: bool = False


@dataclass(frozen=True)
class IMConnectionContext:
    """Provide server-only account context, separate from provider-wide app secrets.

    Credentials are supplied decrypted by the server credential resolver. Never
    serialize this context into browser payloads, jobs, logs or provider metadata;
    jobs should carry only IDs and resolve fresh credentials when they run.
    """

    connection_id: str | None
    provider: str
    actor_id: str | None = None
    endpoint_id: str | None = None
    authorization_id: str | None = None
    credentials: Mapping[str, str] = field(
        default_factory=dict, repr=False, compare=False
    )
    settings: Mapping[str, str] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class IMIdentityData:
    """Represent a messaging identity without requiring a CRM contact record.

    external_id is an opaque addressable identity within the connection; address
    is a display value and must not be treated as a universal identity key.
    """

    external_id: str
    display_name: str
    address: str = ""
    avatar_url: str = ""
    kind: Literal["person", "channel"] = "person"


@dataclass(frozen=True)
class IMRecipientPage:
    """Return one page of provider identities with an opaque continuation cursor."""

    items: tuple[IMIdentityData, ...] = ()
    next_cursor: str | None = None


@dataclass(frozen=True)
class IMMessageReference:
    """Keep local and external IDs distinct for quotes and thread roots."""

    message_id: str
    provider_message_id: str | None = None


@dataclass(frozen=True)
class IMAttachmentReference:
    """Reference authorized FileNode storage; never embed binaries or signed URLs."""

    file_id: str
    filename: str
    content_type: str
    size: int


@dataclass(frozen=True)
class IMOutboundMessage:
    """Describe one persisted send, with independent quote and thread references.

    The service validates membership, reference scope and file access first.
    idempotency_key stays stable across delivery attempts. recipient_user_ids
    contains only service-authorized internal notification recipients.
    """

    message_id: str
    conversation_id: str
    idempotency_key: str
    sender_id: str
    body: str
    recipient: str | None = None
    provider_conversation_id: str | None = None
    recipient_user_ids: tuple[str, ...] = ()
    reply_to: IMMessageReference | None = None
    thread_root: IMMessageReference | None = None
    attachments: tuple[IMAttachmentReference, ...] = ()
    template_name: str | None = None
    body_html: str = ""


@dataclass(frozen=True)
class IMDeliveryResult:
    """Acknowledge transport acceptance, never imply recipient delivery or reading."""

    provider_message_id: str | None = None
    provider_conversation_id: str | None = None
    status: Literal["accepted"] = "accepted"


@dataclass(frozen=True)
class IMConnectionValidation:
    """Report a real connection check separately from configuration completeness."""

    valid: bool
    capabilities: IMCapabilities
    issues: tuple[str, ...] = ()
    account_display_name: str = ""


@dataclass(frozen=True)
class IMProviderEvent:
    """Normalize inbound data for service-owned persistence and reconciliation.

    event_id is a connection-scoped deduplication key, not just a message ID:
    distinct status transitions on the same message must remain distinct events.
    No credentials or raw webhook bodies belong in this DTO.
    """

    event_id: str
    kind: Literal["message", "status", "identity_upsert", "identity_delete"]
    occurred_at: datetime
    endpoint_id: str | None = None
    provider_message_id: str | None = None
    provider_conversation_id: str | None = None
    sender: IMIdentityData | None = None
    body: str = ""
    reply_to_provider_id: str | None = None
    thread_root_provider_id: str | None = None
    status: Literal["sent", "delivered", "read", "failed"] | None = None


class BaseIMAdapter(ABC):
    """Define transport and directory boundaries without message persistence or Inbox calls."""

    provider_key: str

    def __init__(self, context: IMConnectionContext) -> None:
        """Bind this adapter to exactly one provider connection and authorization."""
        if context.provider != self.provider_key:
            raise ValueError("The connection provider does not match this adapter.")
        self.context = context

    @abstractmethod
    def validate_connection(self) -> IMConnectionValidation:
        """Check actual transport access and return effective account capabilities."""
        raise NotImplementedError

    @abstractmethod
    def send_message(self, message: IMOutboundMessage) -> IMDeliveryResult:
        """Dispatch a committed message once; the service schedules safe retries."""
        raise NotImplementedError

    def format_message(self, message: IMOutboundMessage) -> str:
        """Return the default plain-text transport body without changing stored HTML."""
        return message.body

    def discover_recipients(
        self, query: str, *, cursor: str | None = None, limit: int = 25
    ) -> IMRecipientPage:
        """Discover recipients only where a provider exposes a remote directory.

        The native directory is available to active staff independently of user
        policies. CRM search remains permission-filtered; synchronized identities
        are stored by the service. Other adapters must not scan unfiltered records.
        """
        raise IMUnsupportedOperation("This adapter has no remote recipient directory.")

    def request_contact_sync(self) -> None:
        """Request provider contact synchronization; identities arrive as events."""
        raise IMUnsupportedOperation("This connection does not support contact sync.")

    def receive_events(
        self, body: bytes, headers: Mapping[str, str]
    ) -> tuple[IMProviderEvent, ...]:
        """Verify raw bytes/signature and replay limits before parsing any events.

        Implementations must reject invalid authentication before normalization.
        Webhook challenge handshakes and HTTP responses belong to the endpoint.
        """
        raise IMUnsupportedOperation("This adapter does not accept provider webhooks.")


class IMConnectionConfiguration(BaseModel):
    """Describe provider setup fields used by the shared connection wizard."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=255, title="Connection name")

    def external_account_id(self) -> str:
        """Return an optional remote account identifier for this configuration."""
        return ""


@dataclass(frozen=True)
class IMSelectionOption:
    """Carry an opaque selection value with a visible label and optional address."""

    value: str
    label: str
    description: str = ""


@dataclass(frozen=True)
class IMSelectionPage:
    """Return bounded selection options and a provider-owned continuation cursor."""

    items: tuple[IMSelectionOption, ...] = ()
    next_cursor: str | None = None


type IMSelectionResolver = Callable[
    ["AbstractBloomerpUser", dict[str, str], str, str], IMSelectionPage
]
type IMStartHandler = Callable[
    ["AbstractBloomerpUser", dict[str, str]], "IMConversation"
]


class IMConversationActions(TypedDict, total=False):
    """Describe composer availability and optional calling controls for a conversation."""

    can_send: Required[bool]
    business_number: str


type IMActionsResolver = Callable[
    ["AbstractBloomerpUser", "IMConversation"], IMConversationActions
]
type IMIdentityLabelResolver = Callable[["IMIdentity", int | UUID], str]
type IMTimelineResolver = Callable[
    ["AbstractBloomerpUser", "IMConversation"], Iterable["BloomerpModel"]
]
type IMCreationHandler = Callable[
    [HttpRequest, "IMProviderDefinition", "IMCreationAction"], HttpResponse
]
type IMPermissionResolver = Callable[[HttpRequest], bool]


class IMSendHandler(Protocol):
    """Define the keyword-capable contract for provider-owned message submission."""

    def __call__(
        self,
        user: AbstractBloomerpUser,
        conversation_id: UUID,
        html: str,
        client_id: str,
        **kwargs: Any,
    ) -> IMMessage:
        """Send validated editor content through the provider's authorized transport."""
        ...


@dataclass(frozen=True)
class IMSelectionStep:
    """Declare a dependent selection resolved server-side by a typed function."""

    key: str
    label: str
    resolver: IMSelectionResolver | str
    searchable: bool = False


@dataclass(frozen=True)
class IMTimelineSource:
    """Register a separate activity source and its shared timeline renderer."""

    resolver: IMTimelineResolver | str
    template: str


@dataclass(frozen=True)
class IMCreationAction:
    """Declare a provider-owned creation flow and its server-side authorization check."""

    key: str
    label: str
    icon: str
    handler: IMCreationHandler | str
    permission_resolver: IMPermissionResolver | str


@dataclass(frozen=True)
class IMCallCapabilities:
    """Describe calls currently available to an actor in a conversation."""

    audio: bool = False
    video: bool = False
    groups: bool = False
    screen_share: bool = False
    share_links: bool = False


@dataclass(frozen=True)
class IMCallingDefinition:
    """Declare provider-owned call initiation, eligibility and availability hooks."""

    capabilities_resolver: (
        Callable[[AbstractBloomerpUser, IMConversation], IMCallCapabilities] | str
    )
    participants_resolver: (
        Callable[[AbstractBloomerpUser, IMConversation], Iterable[AbstractBloomerpUser]]
        | str
    )
    start_handler: (
        Callable[[AbstractBloomerpUser, IMConversation, str, str], dict[str, str]]
        | str
    )
    session_changed_handler: Callable[[ConferenceSession], None] | str = ""
    browser_driver: str = ""
    registrations_resolver: Callable[[AbstractBloomerpUser], list[dict[str, str]]] | str = ""


class IMProviderDefinition(RegistryDefinition):
    """Describe a messaging provider’s setup, identity, and adapter.

    The definition ID matches the adapter’s provider_key. The definition describes
    setup and intended capabilities. The adapter validates the connected
    account and determines which features are available for that connection.

    <!--START_BLOOMERP_EXAMPLE title="Register a draft messaging provider" kind="extension"-->
    Reuse the existing draft Slack adapter as a scaffold. The definition stays
    unavailable for transport while connection validation is being
    implemented.

    ```python
    from bloomerp.communication.builtins.instant_messaging.builtins.slack import SlackAdapter, SlackConnectionConfiguration
    from bloomerp.communication.builtins.instant_messaging.definition import IMProviderDefinition
    from bloomerp.communication.builtins.instant_messaging.registry import IM_PROVIDER_REGISTRY


    class ReviewChatAdapter(SlackAdapter):
        '''Identify the draft adapter for the review chat integration.'''

        provider_key = "example_review_chat"


    review_chat = IMProviderDefinition(
        id=ReviewChatAdapter.provider_key,
        display_name="Review chat",
        icon="fa-solid fa-comments",
        address_field="id",
        adapter_class=ReviewChatAdapter,
        config_schema=SlackConnectionConfiguration,
        transport_ready=False,
    )
    IM_PROVIDER_REGISTRY.register("EXAMPLE_REVIEW_CHAT", review_chat)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Add a field to the messaging setup form" kind="extension"-->
    Use a connection schema subclass to collect an extra setting. The adapter
    can read it from the validated connection configuration.

    ```python
    from pydantic import Field

    from bloomerp.communication.builtins.instant_messaging.builtins.slack import SlackAdapter, SlackConnectionConfiguration
    from bloomerp.communication.builtins.instant_messaging.definition import IMProviderDefinition
    from bloomerp.communication.builtins.instant_messaging.registry import IM_PROVIDER_REGISTRY


    class SupportChatSettings(SlackConnectionConfiguration):
        '''Collect the channel that belongs to the support team.'''

        support_channel: str = Field(min_length=1, title="Support channel")


    class SupportChatAdapter(SlackAdapter):
        '''Identify the draft adapter for support chat connections.'''

        provider_key = "example_support_chat"


    support_chat = IMProviderDefinition(
        id=SupportChatAdapter.provider_key,
        display_name="Support chat",
        icon="fa-solid fa-headset",
        address_field="id",
        adapter_class=SupportChatAdapter,
        config_schema=SupportChatSettings,
        transport_ready=False,
    )
    IM_PROVIDER_REGISTRY.register("EXAMPLE_SUPPORT_CHAT", support_chat)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    model_config = ConfigDict(frozen=True)
    _positional_fields = (
        "id",
        "display_name",
        "icon",
        "address_field",
        "adapter_class",
        "description",
        "auth_mode",
        "planned_capabilities",
        "selection_steps",
        "creation_actions",
        "start_handler",
        "send_handler",
        "actions_resolver",
        "identity_label_resolver",
        "timeline_sources",
        "calling",
        "internal",
        "transport_ready",
        "config_schema",
    )

    id: str = Field(description="Stable ID used in connection and conversation records.")
    display_name: str | Promise = Field(description="Name shown in the connection editor.")
    icon: str = Field(description="Icon shown for this provider.")
    address_field: str = Field(description="Identity field holding the provider address.")
    adapter_class: type[BaseIMAdapter] = Field(
        description="Class that implements the provider's messaging transport.",
    )
    description: str | Promise = Field(
        default="",
        description="Summary of the provider's supported messaging integration.",
    )
    auth_mode: Literal["internal", "embedded_signup", "oauth"] = Field(
        default="internal",
        description="How users establish a provider connection.",
    )
    planned_capabilities: IMCapabilities = Field(
        default_factory=IMCapabilities,
        description="Capabilities declared by the integration design.",
    )
    selection_steps: tuple[IMSelectionStep, ...] = Field(
        default=(),
        description="Steps for selecting an existing provider identity or conversation.",
    )
    creation_actions: tuple[IMCreationAction, ...] = Field(
        default=(),
        description="Actions that create a provider conversation or contact.",
    )
    start_handler: IMStartHandler | str = Field(
        default="",
        description="Callback or import path for starting a conversation.",
    )
    send_handler: SkipValidation[IMSendHandler] | str = Field(
        default="",
        description="Callback or import path for sending a message.",
    )
    actions_resolver: IMActionsResolver | str = Field(
        default="",
        description="Callback or import path for resolving available actions.",
    )
    identity_label_resolver: IMIdentityLabelResolver | str = Field(
        default="",
        description="Callback or import path for formatting provider identities.",
    )
    timeline_sources: tuple[IMTimelineSource, ...] = Field(
        default=(),
        description="Configured sources of timeline events.",
    )
    calling: IMCallingDefinition | None = Field(
        default=None,
        description="Optional calling configuration for the provider.",
    )
    internal: bool = Field(
        default=False,
        description="Whether the provider is used for BloomERP's internal messaging.",
    )
    transport_ready: bool = Field(
        default=False,
        description="Whether the provider transport is ready to connect.",
    )
    config_schema: type[IMConnectionConfiguration] = Field(
        default=IMConnectionConfiguration,
        description="Pydantic model used to validate provider connection settings.",
    )

    def resolve_identity(self, identity: Mapping[str, str]) -> dict[str, str]:
        """Resolve UI identity fields with provider-specific address fallback."""
        address = identity.get(self.address_field, "")
        return {
            "displayName": identity.get("name") or address,
            "avatar": identity.get("avatar", ""),
            "address": address,
        }

    def create_adapter(self, context: IMConnectionContext) -> BaseIMAdapter:
        """Instantiate the declared adapter with server-resolved connection context."""
        return self.adapter_class(context)


INSTANT_MESSAGING = InboxFolderTypeDefinition(
    id="instant_messaging",
    name="Messages",
    description="Contains conversations",
    default_sources=[
        InboxEventSource(
            id="im.conversation.activity",
            folder_qs_resolver="bloomerp.communication.builtins.instant_messaging.inbox_source.resolve_conversation_folders",
            handler="bloomerp.communication.builtins.instant_messaging.inbox_source.handle_conversation_activity",
            run_async=False,
        )
    ],
    icon="fa fa-message",
    is_default=True,
    item_type=InboxItemTypeDefinition(
        key="instant_messaging_item",
        name="Conversation",
        name_plural="Conversations",
        icon="fa fa-message",
        source_model="bloomerp.IMConversation",
        on_render=render_inbox_conversation,
        renders_own_body=lambda item: True,
        on_structured_read=read_conversation_details,
        on_mark_as_read=None,
    ),
)
