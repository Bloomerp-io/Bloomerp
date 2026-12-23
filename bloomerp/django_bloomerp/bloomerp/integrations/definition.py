"""Provider declarations for connecting external resources and synchronizing their records."""

from __future__ import annotations

import builtins
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Self

from celery.schedules import ParseException, crontab
from django import forms
from django.db.models import ForeignKey, Model
from django.http import HttpRequest
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
    field_validator,
    model_validator,
)

from bloomerp.celery.utils import parse_cron_schedule
from bloomerp.utils.registry import RegistryDefinition

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser

    from bloomerp.actions.definition import ObjectActionContext
    from bloomerp.models.integrations import BloomerpIntegrationConnection

    RecordActionVisibility = Callable[[ObjectActionContext], bool]
else:
    # Importing ObjectActionContext loads Django content types during model discovery.
    RecordActionVisibility = Callable[..., bool]


@dataclass(frozen=True, kw_only=True)
class ConnectionContext:
    """Supply the initiating request, validated setup data, and optional record to reconnect."""

    request: HttpRequest = field(
        repr=False,
        metadata={
            "description": "Current HTTP request, including the provider parameters on callback."
        },
    )
    setup_data: Mapping[str, Any] = field(
        default_factory=dict,
        repr=False,
        metadata={
            "description": "Cleaned values from the setup form submitted when the connection began."
        },
    )
    instance: Model | None = field(
        default=None,
        metadata={
            "description": "Existing local record on reconnect. A new connection starts with None."
        },
    )


@dataclass(frozen=True, kw_only=True)
class CallbackContext(ConnectionContext):
    """Supply the original attempt values on start and completion; request is the current request."""

    redirect_uri: str = field(
        metadata={
            "description": "Callback URI to use in both the consent URL and the code exchange."
        }
    )
    state: str = field(
        repr=False,
        metadata={
            "description": "Opaque value sent on redirect to correlate the callback with this attempt."
        },
    )
    code_verifier: str = field(
        repr=False,
        metadata={
            "description": "Private PKCE verifier. For PKCE providers, derive the public challenge from it and use the verifier during exchange."
        },
    )


@dataclass(frozen=True, kw_only=True)
class IntegrationCredential:
    """Carry one named credential's secrets, actual permissions and renewal dates privately."""

    secrets: Mapping[str, SecretStr] = field(
        repr=False,
        metadata={
            "description": "Provider-specific secret values, such as access_token and refresh_token."
        },
    )
    scopes: frozenset[str] = field(
        default=frozenset(),
        metadata={
            "description": "Permissions the provider actually granted to this credential."
        },
    )
    expires_at: datetime | None = field(
        default=None,
        metadata={
            "description": "Expiry of the access credential, when supplied by the provider."
        },
    )
    refresh_expires_at: datetime | None = field(
        default=None,
        metadata={
            "description": "Expiry of the refresh credential, when supplied by the provider."
        },
    )


@dataclass(frozen=True, kw_only=True)
class AuthorizationGrant:
    """Identify a provider grant and its named credentials independently of selected resources."""

    external_id: str = field(
        metadata={
            "description": "Stable provider-side identity for the grant shared by its accessible resources."
        }
    )
    credentials: Mapping[str, IntegrationCredential] = field(
        repr=False,
        metadata={
            "description": "Credentials keyed by the names synchronization operations request, such as default."
        },
    )
    metadata: Mapping[str, JsonValue] = field(
        default_factory=dict,
        repr=False,
        metadata={
            "description": "Non-secret provider context needed for renewal or revocation, such as the shop domain."
        },
    )


@dataclass(frozen=True, kw_only=True)
class ExternalResource:
    """Describe a verified target for selection and the local fields the provider can populate."""

    external_id: str = field(
        metadata={
            "description": "Verified provider ID written to the integration's identity_field and matched on reconnect."
        }
    )
    label: str = field(
        metadata={
            "description": "Human-readable resource name shown when the user chooses what to connect."
        }
    )
    values: Mapping[str, JsonValue] = field(
        default_factory=dict,
        repr=False,
        metadata={
            "description": "Additional local model field names and values obtained from the verified resource."
        },
    )


@dataclass(frozen=True, kw_only=True)
class AuthorizationResult:
    """Return one grant and the resources accessible through it for selection or reconnection."""

    grant: AuthorizationGrant = field(
        metadata={
            "description": "Verified grant that authorized discovery of these resources."
        }
    )
    resources: tuple[ExternalResource, ...] = field(
        metadata={
            "description": "Targets the user may connect or reconnect using this grant."
        }
    )


class RedirectAuthorization(BaseModel):
    """Build the consent URL and complete the callback after the framework checks the attempt.

    The provider verifies any additional callback signature and returns trusted identity
    and credentials. Both hooks receive the same redirect URI, state and PKCE verifier.
    """

    model_config = ConfigDict(extra="forbid")
    start: Callable[[CallbackContext], str] = Field(
        description="Build the provider's consent URL for this attempt using its state and redirect URI."
    )
    complete: Callable[[CallbackContext], AuthorizationResult] = Field(
        description="Verify provider-specific callback parameters, exchange the code, and return the grant and accessible resources."
    )


class DirectAuthorization(BaseModel):
    """Verify a connection directly, for example using an API key from the setup form."""

    model_config = ConfigDict(extra="forbid")
    connect: Callable[[ConnectionContext], AuthorizationResult] = Field(
        description="Verify the submitted credentials with the provider and return the grant and accessible resources."
    )


@dataclass(frozen=True, kw_only=True)
class _ConnectedResourceContext:
    """Supply the connected record and authority shared by integration handlers."""

    instance: Model = field(
        metadata={
            "description": "Connected local record that supplies the provider identity and credential for this operation."
        }
    )
    actor: AbstractBaseUser = field(
        metadata={
            "description": "BloomERP user under whose permissions this operation runs."
        }
    )
    resource_id: str = field(
        metadata={
            "description": "Verified external resource ID used to target the provider request."
        }
    )
    credential: IntegrationCredential = field(
        repr=False,
        metadata={
            "description": "Grant credential selected by this operation's credential_name."
        },
    )
    _publisher: (
        Callable[[str, Model | None, Mapping[str, JsonValue], datetime | None], None]
        | None
    ) = field(default=None, repr=False, compare=False)

    def emit(
        self,
        event_type: str,
        *,
        instance: Model | None = None,
        data: Mapping[str, JsonValue] | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        """Notify subscribers of a declared event after this operation commits.

        For example, call `context.emit("order.paid", instance=order)` on a
        payment transition. Pass JSON data to preserve facts that could change
        before delivery. Only emit events for changes consumers should act on.
        """
        if self._publisher is None:
            raise RuntimeError("This context has no integration event publisher.")
        self._publisher(
            event_type, instance, data if data is not None else {}, occurred_at
        )


@dataclass(frozen=True, kw_only=True)
class _ManualSyncContext(_ConnectedResourceContext):
    """Expose the optional input from the manual action to its handler."""

    form_data: Mapping[str, Any] = field(
        default_factory=dict,
        repr=False,
        metadata={
            "description": "Cleaned fields from the submitted manual form. Empty for actions without a form and for scheduled or on-connect runs."
        },
    )


@dataclass(frozen=True, kw_only=True)
class ConnectionSyncContext(_ManualSyncContext):
    """Supply the trigger and resume position for a manual or automatic operation."""

    trigger: Literal["manual", "scheduled", "on_connect"] = field(
        metadata={
            "description": "Whether a user, a schedule, or the initial connection started this run."
        }
    )
    checkpoint: JsonValue = field(
        default=None,
        metadata={
            "description": "Last committed position for this resource and operation. None means no resume position is available."
        },
    )


@dataclass(frozen=True, kw_only=True)
class RecordSyncContext(_ManualSyncContext):
    """Supply the selected row alongside the connected instance that authorizes it."""

    record: Model = field(
        metadata={
            "description": "Selected row of the operation's model. Its connection_field points to instance."
        }
    )


@dataclass(frozen=True, kw_only=True)
class SyncResult:
    """Report processed records and the durable position reached by a successful run."""

    processed: int = field(
        metadata={
            "description": "Number of records the handler successfully processed in this run."
        }
    )
    checkpoint: JsonValue = field(
        default=None,
        metadata={
            "description": "Resume position reached after committing the processed records, such as a provider cursor."
        },
    )


@dataclass(frozen=True, kw_only=True)
class WebhookEvent:
    """Describe one notification parsed from an authenticated provider request."""

    topic: str = field(
        metadata={
            "description": "Provider topic used to select matching webhook operations."
        }
    )
    resource_key: str = field(
        metadata={
            "description": "Provider routing value to match against the connected record's resource_key_field."
        }
    )
    data: JsonValue = field(
        default=None,
        repr=False,
        metadata={
            "description": "Normalized changed fields or identifiers for this event. A signal-only notification may omit data."
        },
    )
    subscription_id: str | None = field(
        default=None,
        metadata={
            "description": "Provider subscription or channel ID for this event. Events in one delivery may belong to different subscriptions."
        },
    )
    deduplication_key: str | None = field(
        default=None,
        metadata={
            "description": "Provider-defined key for this event, stable across retries or rebatching within its source. Omit when the provider cannot supply a reliable key."
        },
    )


@dataclass(frozen=True, kw_only=True)
class WebhookDelivery:
    """Group notifications verified together from one HTTP request."""

    events: tuple[WebhookEvent, ...] = field(
        metadata={
            "description": "Individual notifications carried by the delivery, in provider order."
        }
    )
    delivery_id: str | None = field(
        default=None,
        metadata={
            "description": "Provider identifier stable across retries of this delivery, when available."
        },
    )


@dataclass(frozen=True, kw_only=True)
class WebhookChallengeResponse:
    """Reply to a provider's endpoint verification handshake before any event dispatch."""

    body: str | bytes = field(
        repr=False,
        metadata={
            "description": "Exact text or bytes the provider expects in the HTTP response, such as its decoded challenge token."
        },
    )
    content_type: str = field(
        default="text/plain",
        metadata={
            "description": "Media type of the supplied body. For a JSON challenge, supply serialized JSON and application/json."
        },
    )
    status_code: int = field(
        default=200,
        metadata={
            "description": "HTTP status required by the provider for a successful verification response."
        },
    )


class WebhookVerificationError(ValueError):
    """Indicate that the provider could not authenticate the incoming delivery."""


class WebhookPayloadError(ValueError):
    """Indicate that an authenticated delivery could not be parsed."""


@dataclass(frozen=True, kw_only=True)
class WebhookContext(_ConnectedResourceContext):
    """Supply one matching event and its resolved connection to the webhook handler."""

    event: WebhookEvent = field(
        metadata={
            "description": "Required notification with its matched topic, routing key and provider data."
        }
    )
    delivery_id: str | None = field(
        default=None,
        metadata={
            "description": "Identifier of the verified delivery that carried this event, when available."
        },
    )


RecordChangeEvent = Literal["create", "update", "delete"]


@dataclass(frozen=True, kw_only=True)
class RecordChangeContext(_ConnectedResourceContext):
    """Describe a committed local change, including the identity of a deleted record."""

    event_id: str = field(
        metadata={
            "description": "Stable delivery identity to use for provider-side idempotency across retries."
        }
    )
    event: RecordChangeEvent = field(
        metadata={"description": "Local model event that triggered this operation."}
    )
    record_id: str = field(
        metadata={
            "description": "Local primary key of the changed row, captured as text before deletion."
        }
    )
    snapshot: Mapping[str, JsonValue] = field(
        repr=False,
        metadata={
            "description": "Values of snapshot_fields after a save or immediately before a delete, keyed by local field name."
        },
    )


class _IntegrationOperation(BaseModel):
    """Declare the identity and credential requirements common to integration operations."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        min_length=1,
        description="Stable operation ID used within this integration to identify runs.",
    )
    name: str = Field(
        default_factory=lambda data: data.get("id", ""),
        min_length=1,
        description="Human-readable operation label. Defaults to the operation ID.",
    )
    description: str | None = Field(
        default=None,
        description="Explain to users which records this operation reads or updates.",
    )
    credential_name: str = Field(
        default="default",
        min_length=1,
        description="Key in the grant's credentials mapping used to authenticate this operation.",
    )
    required_scopes: frozenset[str] = Field(
        default=frozenset(),
        description="Permissions the selected credential must have to run this operation.",
    )


class _ManualSyncOperation(_IntegrationOperation):
    """Configure form input for operations with a user-facing action."""

    name: str = Field(
        min_length=1, description="Label shown on the synchronization action."
    )

    manual_form: builtins.type[forms.BaseForm] | None = Field(
        default=None,
        description="Optional Django form displayed when a user starts this action. Its cleaned fields are available as context.form_data for that run.",
    )


class _RecordOperation(_IntegrationOperation):
    """Resolve the connected resource through a forward relation on the local record."""

    model: builtins.type[Model] = Field(
        description="Concrete Django model whose records belong to the connected resource."
    )
    connection_field: str = Field(
        min_length=1,
        description="Name of the forward foreign key or one-to-one field from the selected row to the integration's connected model.",
    )

    def validate_connection_field(self, connected_model: type[Model]) -> None:
        """Verify that the declared relation points to the integration's connected model."""
        _validate_connection_field(self.model, self.connection_field, connected_model)


def _validate_connection_field(
    model: type[Model], connection_field: str, connected_model: type[Model]
) -> None:
    """Check that the local record points to the integration's connected model."""
    if model is Model or model._meta.abstract:
        raise ValueError("A record operation requires a concrete model.")
    relation = next(
        (f for f in model._meta.concrete_fields if f.name == connection_field), None
    )
    if (
        not isinstance(relation, ForeignKey)
        or relation.remote_field.model is not connected_model
    ):
        raise ValueError(
            f"{model._meta.label}.{connection_field} must be a forward foreign key "
            f"or one-to-one field to {connected_model._meta.label}."
        )


def _validate_schedule(schedule: str, operation_id: str) -> None:
    """Check that Celery can execute the declared five-part cron schedule."""
    try:
        crontab(**parse_cron_schedule(schedule, source_key=operation_id))
    except (ParseException, ValueError, ZeroDivisionError) as error:
        raise ValueError(
            f"Invalid cron schedule for operation {operation_id!r}."
        ) from error


class ManualSync(_ManualSyncOperation):
    """Offer a sync action on the connection, or on one of its related records."""

    model: type[Model] | None = Field(
        default=None,
        description="Related record model for a row action. Omit to put the action on the connected model.",
    )
    connection_field: str | None = Field(
        default=None,
        min_length=1,
        description="Forward relation on model pointing to the connected resource. Required when model is set.",
    )
    handler: (
        Callable[[ConnectionSyncContext], SyncResult]
        | Callable[[RecordSyncContext], None]
    ) = Field(
        description="For a connection, accept ConnectionSyncContext and return SyncResult. For a related row, accept RecordSyncContext and return None.",
    )
    is_visible: RecordActionVisibility | None = Field(
        default=None,
        description="Optional visibility check for the object action, in addition to the connection's eligibility checks.",
    )

    @model_validator(mode="after")
    def validate_record_target(self) -> Self:
        """Require both parts of a record target or default to a connection action."""
        if (self.model is None) != (self.connection_field is None):
            raise ValueError(
                "Supply model and connection_field together for a record action."
            )
        return self


class AutomaticSync(_IntegrationOperation):
    """Run a connection handler on a schedule, immediately after connection, or both."""

    schedule: str | None = Field(
        default=None,
        description="Five-part cron expression for recurring runs on each active connection.",
    )
    on_connect: bool = Field(
        default=False,
        description="Request an initial run when the connection is committed.",
    )
    handler: Callable[[ConnectionSyncContext], SyncResult] = Field(
        description="Process the connected resource with this operation's checkpoint and return the new progress.",
    )

    @model_validator(mode="after")
    def validate_triggers(self) -> Self:
        """Require at least one automatic trigger and validate any cron expression."""
        if self.schedule is None and not self.on_connect:
            raise ValueError("An automatic sync requires schedule or on_connect=True.")
        if self.schedule is not None:
            _validate_schedule(self.schedule, self.id)
        return self


class OnWebhook(_IntegrationOperation):
    """Apply one provider notification matching a declared topic to a connected resource."""

    topics: tuple[str, ...] = Field(
        min_length=1,
        description="Provider topic names accepted by this handler, such as products/update.",
    )
    resource_key_field: str | None = Field(
        default=None,
        min_length=1,
        description="Local model field matching WebhookEvent.resource_key. Defaults to the integration's identity_field.",
    )
    verify_and_parse: Callable[
        [HttpRequest], WebhookDelivery | WebhookChallengeResponse
    ] = Field(
        description="Return a verified event delivery or the provider's endpoint challenge response. Raise WebhookVerificationError for invalid authentication or WebhookPayloadError for malformed data."
    )
    handler: Callable[[WebhookContext], None] = Field(
        description="Apply the matching event using its data or fetch the affected record. Return on success or raise on failure."
    )

    @field_validator("topics")
    @classmethod
    def validate_topics(cls, topics: tuple[str, ...]) -> tuple[str, ...]:
        """Require distinct, nonblank topic names that can be matched exactly."""
        if any(not topic.strip() for topic in topics) or len(set(topics)) != len(
            topics
        ):
            raise ValueError(
                "Webhook topics must be nonblank and unique within an operation."
            )
        return topics


class OnRecordChange(_RecordOperation):
    """React after a local record save or delete commits."""

    events: tuple[RecordChangeEvent, ...] = Field(
        min_length=1, description="Local lifecycle events the handler should receive."
    )
    watch_fields: tuple[str, ...] = Field(
        default=(),
        description="On update, run when a listed field changes. Empty means any field. Create and delete events ignore this filter.",
    )
    snapshot_fields: tuple[str, ...] = Field(
        default=(),
        description="Concrete fields to capture for the handler, including any external ID needed after a delete.",
    )
    handler: Callable[[RecordChangeContext], None] = Field(
        description="React to the captured event using the related connection's credential and the declared snapshot."
    )

    @model_validator(mode="after")
    def validate_event_fields(self) -> Self:
        """Reject duplicate events and field names that cannot be captured from the row."""
        if len(set(self.events)) != len(self.events):
            raise ValueError("Record change events must be unique within an operation.")
        fields = {field.name for field in self.model._meta.concrete_fields}
        for names in (self.watch_fields, self.snapshot_fields):
            if unknown := set(names) - fields:
                raise ValueError(
                    f"Unknown record fields on {self.model._meta.label}: {sorted(unknown)}"
                )
        return self


# The 1.20.4 executor and installed providers still use these declaration classes.
class RecordSynchronization(_ManualSyncOperation, _RecordOperation):
    """Declare a user-initiated object action on a record belonging to a connected resource."""

    type: Literal["record"] = Field(
        default="record",
        description="Identify an operation invoked on one selected record.",
    )
    handler: Callable[[RecordSyncContext], None] = Field(
        description="Synchronize the selected record using the resolved connection and credential. Return on success or raise on failure."
    )
    is_visible: RecordActionVisibility | None = Field(
        default=None,
        description="Optional object-action visibility rule evaluated with ObjectActionContext. Omit to use the normal action eligibility checks.",
    )


class Synchronization(_ManualSyncOperation):
    """Configure a manual, scheduled or initial synchronization on a connected resource."""

    type: Literal["manual", "automatic", "both"] = Field(
        default="manual",
        description="Manual runs are user-initiated. Automatic runs can follow connection or a schedule.",
    )
    handler: Callable[[ConnectionSyncContext], SyncResult] = Field(
        description="Process records for the connected resource and return the processed count and resume position."
    )
    default_interval: str | None = Field(
        default=None,
        description="Default five-part cron expression for recurring runs. Omit it for an operation without a default schedule.",
    )
    sync_on_connect: bool = Field(
        default=False,
        description="Queue an initial run after the resource connection is committed.",
    )

    @model_validator(mode="after")
    def validate_automatic_settings(self) -> Self:
        """Reject automatic defaults for manual actions and schedules Celery cannot execute."""
        if self.type == "automatic" and self.manual_form is not None:
            raise ValueError(
                "An automatic-only synchronization cannot have a manual form."
            )
        if self.type == "manual" and (
            self.default_interval is not None or self.sync_on_connect
        ):
            raise ValueError(
                "A manual synchronization cannot request a schedule or an initial run."
            )
        if self.default_interval is not None:
            _validate_schedule(self.default_interval, self.id)
        return self


class WebhookSynchronization(OnWebhook):
    """Accept the webhook discriminator used by 1.20.4 provider declarations."""

    type: Literal["webhook"] = Field(
        default="webhook", description="Legacy webhook discriminator."
    )


IntegrationOperation = ManualSync | AutomaticSync | OnWebhook | OnRecordChange
_LegacyOperation = Synchronization | RecordSynchronization | WebhookSynchronization

SynchronizationContext = ConnectionSyncContext
RecordSynchronizationContext = RecordSyncContext
WebhookSynchronizationContext = WebhookContext
SynchronizationResult = SyncResult


class IntegrationEvent(BaseModel):
    """Describe a business event that any operation of this integration can emit."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        min_length=1,
        description="Stable event type within this integration, such as order.paid.",
    )
    name: str = Field(
        default_factory=lambda data: data.get("id", ""),
        min_length=1,
        description="Label for the workflow builder. Defaults to the event ID.",
    )
    description: str | None = Field(
        default=None,
        description="Explain when this event occurs and what its snapshot contains.",
    )
    model: type[Model] | None = Field(
        default=None,
        description="Optional subject model whose fields are available to handlers and workflows.",
    )

    @field_validator("model")
    @classmethod
    def validate_subject_model(cls, model: type[Model] | None) -> type[Model] | None:
        """Require a concrete record type when an event declares a subject."""
        if model is Model or (model is not None and model._meta.abstract):
            raise ValueError("An event subject must be a concrete model.")
        return model


@dataclass(frozen=True, kw_only=True)
class IntegrationEventContext[T: Model]:
    """Describe one delivery of a committed event to a consumer.

    The event ID identifies the occurrence across all consumers. The delivery ID
    identifies one consumer's work and stays stable across its retry attempts.
    The instance reflects current state and may be absent for a deleted record
    or a model-free event. Data captures the facts at the time of the event.
    """

    integration_id: str
    event_type: str
    event_id: str
    occurred_at: datetime
    delivery_id: str
    attempt: int
    connection: BloomerpIntegrationConnection
    operation_id: str | None = None
    actor: AbstractBaseUser | None = None
    instance: T | None = None
    data: Mapping[str, JsonValue] = field(default_factory=dict, repr=False)


class IntegrationEventHandler[T: Model](RegistryDefinition):
    """Declare one consumer independently of the integration that publishes the event."""

    id: str = Field(
        min_length=1,
        description="Stable consumer ID, such as inventory.reserve_stock.",
    )
    integration_id: str = Field(
        min_length=1,
        description="Registry ID of the publishing integration, such as shopify.",
    )
    event_type: str = Field(
        min_length=1,
        description="ID of the event declared by that integration, such as order.paid.",
    )
    handler: Callable[[IntegrationEventContext[T]], None] = Field(
        description="Handle one delivery. Use context.delivery_id for idempotency across retries.",
    )


class BloomerpIntegrationDefinition(RegistryDefinition):
    """Connect a provider to a Django model and declare the operations on connected records.

    identity_field receives ExternalResource.external_id. Resource values supply additional
    fields after permission checks. Reconnect must match the existing resource identity.
    Store credentials privately at grant scope. Keep OAuth client configuration in the
    provider app's deployment settings. Access tokens and refresh tokens belong to the grant.
    Use a unique target identity field whenever the provider guarantees uniqueness.

    Register the definition from the provider app's AppConfig.ready(). Registration supplies
    the target's Connect, Reconnect and Disconnect actions. Its default dataview offers
    Connect in place of Add and Import. An explicit action layout can select
    `integration.<id>.connect` or `integration.<id>.sync.<operation_id>`.

    Reverse `integration_callback` with the integration ID to obtain the browser callback.
    Reverse `integration_webhook` with the integration ID and webhook operation ID to obtain
    a notification URL. Providers own signature verification and remote subscription setup.
    A subscription ID returned by a verifier must identify a saved subscription on the connection.
    Handlers should tolerate retries. BloomERP remembers the last 512 event or delivery keys
    per connection and webhook operation. Events without either key rely on handler idempotency.

    Celery Beat schedules are reconciled after migrations. Each scheduled operation queues one
    run per active connection. Scheduled and webhook handlers use the personal grant owner or
    the shared grant's installer, who must still have change access to the target. Manual
    operations use the acting user. Handlers enforce permissions for any additional models
    they read or change. A successful collection run commits its returned checkpoint together
    with local writes. Provider-side effects should use the provider's idempotency mechanism.

    <!--START_BLOOMERP_EXAMPLE title="Pull a Shopify catalog, push a product and apply product webhooks" kind="extension"-->
    The example app supplies the forms and handlers.
    Pull now and the hourly pull share pull_product_catalog and its ConnectionSyncContext.
    Only the button opens CatalogPullForm. The hourly operation also runs on connection.
    Each operation ID owns its checkpoint, so a filtered manual pull and the hourly
    import can resume independently.
    The push handler takes a RecordSyncContext with the selected product
    in record and its ShopifyStore in instance. The optional can_push_product hook
    receives the ObjectActionContext for the product row.
    The verifier authenticates the raw request and returns a WebhookDelivery with
    the shop domain as each event's resource_key. The product-update handler takes
    a WebhookContext, reads the changed fields from context.event.data,
    and can fetch missing fields using context.credential.
    OnRecordChange captures declared fields at save or delete and delivers after commit.
    Its snapshot carries the Shopify GID after deletion. Use context.event_id for
    idempotency on retries. Bulk writes that bypass save bypass save-based triggers.
    Writes by a handler suppress reactions back to its originating connection.
    Personal connections follow the initiating actor. Background writes without an
    actor use only shared connections, under the installer's permissions.

    ```python
    from django.apps import apps

    from bloomerp.integrations.definition import (
        BloomerpIntegrationDefinition, RedirectAuthorization,
        ManualSync, AutomaticSync, OnWebhook, OnRecordChange,
    )
    from bloomerp.integrations.registry import INTEGRATION_REGISTRY


    def register_shopify() -> None:
        '''Register store authorization, catalog pulls, product pushes and update deliveries.'''
        from apps.shopify.forms import CatalogPullForm, StoreConnectionForm
        from apps.shopify.handlers import (
            apply_product_update, can_push_product, complete_consent, delete_product_in_shopify, pull_product_catalog,
            push_product, start_consent, verify_and_parse_shopify,
        )

        INTEGRATION_REGISTRY.register(BloomerpIntegrationDefinition(
            id="shopify",
            name="Shopify",
            model=apps.get_model("shopify", "ShopifyStore"),
            identity_field="shopify_gid",
            setup_form=StoreConnectionForm,
            authorization=RedirectAuthorization(start=start_consent, complete=complete_consent),
            operations=(
                ManualSync(
                    id="pull_products_now",
                    name="Pull products now",
                    handler=pull_product_catalog,
                    manual_form=CatalogPullForm,
                    required_scopes=frozenset({"read_products"}),
                ),
                AutomaticSync(
                    id="pull_products_hourly",
                    name="Pull products hourly",
                    schedule="0 * * * *",
                    on_connect=True,
                    handler=pull_product_catalog,
                    required_scopes=frozenset({"read_products"}),
                ),
                ManualSync(
                    id="push_product",
                    name="Push to Shopify",
                    model=apps.get_model("shopify", "ShopifyProduct"),
                    connection_field="store",
                    handler=push_product,
                    is_visible=can_push_product,
                    required_scopes=frozenset({"write_products"}),
                ),
                OnWebhook(
                    id="webhook_product_update",
                    name="Apply Shopify product update",
                    topics=("products/update",),
                    resource_key_field="myshopify_domain",
                    verify_and_parse=verify_and_parse_shopify,
                    handler=apply_product_update,
                    required_scopes=frozenset({"read_products"}),
                ),
                OnRecordChange(
                    id="delete_product_in_shopify",
                    model=apps.get_model("shopify", "ShopifyProduct"),
                    connection_field="store",
                    events=("delete",),
                    snapshot_fields=("shopify_gid",),
                    required_scopes=frozenset({"write_products"}),
                    handler=delete_product_in_shopify,
                ),
            ),
        ))
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Run a registered synchronization from application code" kind="extension"-->
    The connection model resolves ownership and prepares the context. The same method
    runs a collection operation for the store or a record operation for a single product.

    ```python
    from typing import TYPE_CHECKING

    from django.contrib.auth.base_user import AbstractBaseUser

    from bloomerp.integrations.registry import INTEGRATION_REGISTRY
    from bloomerp.models.integrations import BloomerpIntegrationConnection

    if TYPE_CHECKING:
        from apps.shopify.models import ShopifyProduct


    def publish_product(product: "ShopifyProduct", actor: AbstractBaseUser) -> None:
        '''Push a product through its store connection using the acting user's grant.'''
        definition = INTEGRATION_REGISTRY.get("shopify")
        if definition is None:
            raise ValueError("The Shopify integration is unavailable.")
        connection = BloomerpIntegrationConnection.for_target(definition, product.store, actor)
        if connection is None:
            raise ValueError("Connect this store before publishing a product.")
        connection.synchronize("push_product", actor=actor, record=product)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Connect an account using an API key" kind="extension"-->
    The billing app supplies an account model and a handler that reads the cleaned
    API key from the form, verifies it with the provider and returns the account ID
    as an external resource. The key belongs in the grant's credentials.

    ```python
    from django import forms
    from django.apps import apps

    from bloomerp.integrations.definition import (
        BloomerpIntegrationDefinition, DirectAuthorization,
    )
    from bloomerp.integrations.registry import INTEGRATION_REGISTRY


    class BillingKeyForm(forms.Form):
        '''Collect the API key used to verify a billing account.'''

        api_key = forms.CharField(widget=forms.PasswordInput, strip=False)


    def register_billing() -> None:
        '''Register direct API key verification for the billing app.'''
        from apps.billing.handlers import verify_account_key

        INTEGRATION_REGISTRY.register(BloomerpIntegrationDefinition(
            id="billing",
            name="Billing account",
            model=apps.get_model("billing", "Account"),
            identity_field="provider_account_id",
            setup_form=BillingKeyForm,
            authorization=DirectAuthorization(connect=verify_account_key),
        ))
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    id: str = Field(
        min_length=1,
        description="Stable registry ID used to resolve the provider for saved connections and callbacks.",
    )
    name: str = Field(
        min_length=1,
        description="Provider name shown when users choose an integration to connect.",
    )
    model: type[Model] = Field(
        description="Concrete Django model whose records represent connected external resources."
    )
    connection_mode: Literal["shared", "personal"] = Field(
        default="shared",
        description="Shared connections serve authorized users of the target record. Personal connections use the acting user's own grant for that record.",
    )
    identity_field: str = Field(
        min_length=1,
        description="Concrete model field that stores ExternalResource.external_id for matching a resource on reconnect.",
    )
    description: str | None = Field(
        default=None,
        description="User-facing explanation of what connecting this provider enables.",
    )
    setup_form: type[forms.BaseForm] | None = Field(
        default=None,
        description="Optional Django form that collects connection inputs. Its cleaned values become ConnectionContext.setup_data.",
    )
    authorization: RedirectAuthorization | DirectAuthorization = Field(
        description="Provider hooks for browser consent and callback, or for direct verification of setup credentials."
    )
    renew_credential: (
        Callable[[AuthorizationGrant, str], IntegrationCredential] | None
    ) = Field(
        default=None,
        description="Refresh or mint the named credential using this grant.",
    )
    revoke_grant: Callable[[AuthorizationGrant], None] | None = Field(
        default=None,
        description="Revoke the entire grant. Unlinking one resource may leave other resources using it.",
    )
    operations: tuple[IntegrationOperation | _LegacyOperation, ...] = Field(
        default=(),
        validation_alias=AliasChoices("operations", "synchronizations"),
        description="Operations available on a connected resource. Each operation ID must be unique within this integration.",
    )
    events: tuple[IntegrationEvent, ...] = Field(
        default=(),
        description="Events this integration can publish across its operations. Consumers subscribe by integration ID and event type.",
    )

    @field_validator("events")
    @classmethod
    def validate_event_ids(
        cls, events: tuple[IntegrationEvent, ...]
    ) -> tuple[IntegrationEvent, ...]:
        """Ensure each event type resolves unambiguously within its integration."""
        if len({event.id for event in events}) != len(events):
            raise ValueError("Event IDs must be unique within an integration.")
        return events

    @property
    def synchronizations(self) -> tuple[IntegrationOperation | _LegacyOperation, ...]:
        """Expose operations under the original provider definition field name."""
        return self.operations

    @synchronizations.setter
    def synchronizations(
        self, operations: tuple[IntegrationOperation | _LegacyOperation, ...]
    ) -> None:
        """Preserve assignment through the original 1.20.4 field name."""
        self.operations = operations

    def get_event(self, event_type: str) -> IntegrationEvent | None:
        """Find a declared event by its provider-local ID, or return None."""
        return next((event for event in self.events if event.id == event_type), None)

    def get_operation(
        self,
        operation_id: str,
    ) -> IntegrationOperation | _LegacyOperation | None:
        """Find a declared operation by its provider-local ID, or return None."""
        for operation in self.operations:
            if operation.id == operation_id:
                return operation
        return None

    @model_validator(mode="after")
    def validate_target_and_operations(self) -> Self:
        """Check the target field and ensure saved operation IDs resolve within this provider."""
        if self.model is Model or self.model._meta.abstract:
            raise ValueError("An integration requires a concrete target model.")
        model_fields = {f.name for f in self.model._meta.concrete_fields}
        if self.identity_field not in model_fields:
            raise ValueError(
                f"{self.model._meta.label} has no concrete field {self.identity_field!r}."
            )
        for operation in self.operations:
            if isinstance(operation, _RecordOperation):
                operation.validate_connection_field(self.model)
            elif (
                isinstance(operation, ManualSync)
                and operation.model is not None
                and operation.connection_field is not None
            ):
                _validate_connection_field(
                    operation.model, operation.connection_field, self.model
                )
            if (
                isinstance(operation, OnWebhook)
                and operation.resource_key_field is not None
                and operation.resource_key_field not in model_fields
            ):
                raise ValueError(
                    f"{self.model._meta.label} has no concrete webhook resource key field {operation.resource_key_field!r}."
                )
        ids = [operation.id for operation in self.operations]
        if len(set(ids)) != len(ids):
            raise ValueError("Operation IDs must be unique within an integration.")
        return self
