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
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
    field_validator,
    model_validator,
)

from bloomerp.celery.utils import parse_cron_schedule
from bloomerp.utils.registry import BaseRegistry, RegistryDefinition

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser

    from bloomerp.actions.definition import ObjectActionContext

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


@dataclass(frozen=True, kw_only=True)
class SynchronizationContext(_ConnectedResourceContext):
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
class RecordSynchronizationContext(_ConnectedResourceContext):
    """Supply the selected row alongside the connected instance that authorizes it."""

    record: Model = field(
        metadata={
            "description": "Selected row of the operation's model. Its connection_field points to instance."
        }
    )


@dataclass(frozen=True, kw_only=True)
class SynchronizationResult:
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
class WebhookSynchronizationContext(_ConnectedResourceContext):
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


class _SynchronizationOperation(BaseModel):
    """Declare the identity and credential requirements common to integration operations."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        min_length=1,
        description="Stable operation ID used within this integration to identify runs.",
    )
    name: str = Field(
        min_length=1,
        description="Human-readable operation label, such as Import orders or Apply product update.",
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


class RecordSynchronization(_SynchronizationOperation):
    """Declare a user-initiated object action on a record belonging to a connected resource."""

    type: Literal["record"] = Field(
        default="record",
        description="Identify an operation invoked on one selected record.",
    )
    model: builtins.type[Model] = Field(
        description="Concrete Django model on which to offer the synchronization action."
    )
    connection_field: str = Field(
        min_length=1,
        description="Name of the forward foreign key or one-to-one field from the selected row to the integration's connected model.",
    )
    handler: Callable[[RecordSynchronizationContext], None] = Field(
        description="Synchronize the selected record using the resolved connection and credential. Return on success or raise on failure."
    )
    is_visible: RecordActionVisibility | None = Field(
        default=None,
        description="Optional object-action visibility rule evaluated with ObjectActionContext. Omit to use the normal action eligibility checks.",
    )

    def validate_connection_field(self, connected_model: builtins.type[Model]) -> None:
        """Check that the action's record has a named forward relation to the integration model."""
        if self.model is Model or self.model._meta.abstract:
            raise ValueError(
                f"Record synchronization {self.id!r} requires a concrete record model."
            )
        relation = next(
            (
                f
                for f in self.model._meta.concrete_fields
                if f.name == self.connection_field
            ),
            None,
        )
        if (
            not isinstance(relation, ForeignKey)
            or relation.remote_field.model is not connected_model
        ):
            raise ValueError(
                f"Record synchronization {self.id!r} requires {self.model._meta.label}.{self.connection_field} "
                f"to be a forward foreign key or one-to-one field to {connected_model._meta.label}."
            )


class Synchronization(_SynchronizationOperation):
    """Configure a manual, scheduled or initial synchronization on a connected resource."""

    type: Literal["manual", "automatic", "both"] = Field(
        default="manual",
        description="Manual runs are user-initiated. Automatic runs can follow connection or a schedule.",
    )
    handler: Callable[[SynchronizationContext], SynchronizationResult] = Field(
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
        if self.type == "manual" and (
            self.default_interval is not None or self.sync_on_connect
        ):
            raise ValueError(
                "A manual synchronization cannot request a schedule or an initial run."
            )
        if self.default_interval is not None:
            try:
                crontab(
                    **parse_cron_schedule(self.default_interval, source_key=self.id)
                )
            except (ParseException, ValueError, ZeroDivisionError) as error:
                raise ValueError(
                    f"Invalid cron schedule for synchronization {self.id!r}."
                ) from error
        return self


class WebhookSynchronization(_SynchronizationOperation):
    """Apply one provider notification matching a declared topic to a connected resource."""

    type: Literal["webhook"] = Field(
        default="webhook",
        description="Identify operations invoked by verified webhook deliveries.",
    )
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
    handler: Callable[[WebhookSynchronizationContext], None] = Field(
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
    Call this function at app startup. The example app supplies the form and handlers.
    The catalog handler takes a SynchronizationContext and returns its progress.
    The push handler takes a RecordSynchronizationContext with the selected product
    in record and its ShopifyStore in instance. The optional can_push_product hook
    receives the ObjectActionContext for the product row.
    The verifier authenticates the raw request and returns a WebhookDelivery with
    the shop domain as each event's resource_key. The product-update handler takes
    a WebhookSynchronizationContext, reads the changed fields from context.event.data,
    and can fetch missing fields using context.credential.

    ```python
    from django.apps import apps

    from bloomerp.integrations.definition import (
        INTEGRATION_REGISTRY, BloomerpIntegrationDefinition, RedirectAuthorization,
        RecordSynchronization, Synchronization, WebhookSynchronization,
    )


    def register_shopify() -> None:
        '''Register store authorization, catalog pulls, product pushes and update deliveries.'''
        from apps.shopify.forms import StoreConnectionForm
        from apps.shopify.handlers import (
            apply_product_update, can_push_product, complete_consent, pull_product_catalog,
            push_product, start_consent, verify_and_parse_shopify,
        )

        INTEGRATION_REGISTRY.register(BloomerpIntegrationDefinition(
            id="shopify",
            name="Shopify",
            model=apps.get_model("shopify", "ShopifyStore"),
            identity_field="shopify_gid",
            setup_form=StoreConnectionForm,
            authorization=RedirectAuthorization(start=start_consent, complete=complete_consent),
            synchronizations=(
                Synchronization(
                    id="pull_products",
                    name="Pull product catalog",
                    type="both",
                    handler=pull_product_catalog,
                    required_scopes=frozenset({"read_products"}),
                    default_interval="0 * * * *",
                    sync_on_connect=True,
                ),
                RecordSynchronization(
                    id="push_product",
                    name="Push to Shopify",
                    model=apps.get_model("shopify", "ShopifyProduct"),
                    connection_field="store",
                    handler=push_product,
                    is_visible=can_push_product,
                    required_scopes=frozenset({"write_products"}),
                ),
                WebhookSynchronization(
                    id="webhook_product_update",
                    name="Apply Shopify product update",
                    type="webhook",
                    topics=("products/update",),
                    resource_key_field="myshopify_domain",
                    verify_and_parse=verify_and_parse_shopify,
                    handler=apply_product_update,
                    required_scopes=frozenset({"read_products"}),
                ),
            ),
        ))
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Run a registered synchronization from application code" kind="extension"-->
    The connection model resolves ownership and prepares the context. The same method
    runs a collection operation for the store or a record operation for a single product.

    ```python
    from django.contrib.auth.base_user import AbstractBaseUser

    from apps.shopify.models import ShopifyProduct
    from bloomerp.integrations.definition import INTEGRATION_REGISTRY
    from bloomerp.models.integrations import BloomerpIntegrationConnection


    def publish_product(product: ShopifyProduct, actor: AbstractBaseUser) -> None:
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
        INTEGRATION_REGISTRY, BloomerpIntegrationDefinition, DirectAuthorization,
    )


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
    synchronizations: tuple[
        Synchronization | RecordSynchronization | WebhookSynchronization, ...
    ] = Field(
        default=(),
        description="Operations available on a connected resource. Each operation ID must be unique within this integration.",
    )

    def get_operation(
        self, operation_id: str,
    ) -> Synchronization | RecordSynchronization | WebhookSynchronization | None:
        """Find a declared synchronization by its provider-local ID, or return None."""
        for operation in self.synchronizations:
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
        for operation in self.synchronizations:
            if isinstance(operation, RecordSynchronization):
                operation.validate_connection_field(self.model)
            if (
                isinstance(operation, WebhookSynchronization)
                and operation.resource_key_field is not None
                and operation.resource_key_field not in model_fields
            ):
                raise ValueError(
                    f"{self.model._meta.label} has no concrete webhook resource key field {operation.resource_key_field!r}."
                )
        ids = [operation.id for operation in self.synchronizations]
        if len(set(ids)) != len(ids):
            raise ValueError(
                "Synchronization IDs must be unique within an integration."
            )
        return self


class BloomerpIntegrationRegistry(BaseRegistry[BloomerpIntegrationDefinition]):
    """Resolve integrations by the provider ID used by connections and callback routes."""

    def _register(self, key: str, obj: BloomerpIntegrationDefinition) -> None:
        """Register a provider under its canonical ID so callbacks and lookups agree."""
        if key != obj.id:
            raise ValueError("Integration registry ID must match the definition ID.")
        from bloomerp.integrations.execution import integration_actions

        actions = integration_actions(obj)
        if any(registry.get(action.id) is not None for registry, action in actions):
            raise ValueError(f"Action IDs for {key!r} are already registered.")
        super()._register(key, obj)
        for registry, action in actions:
            registry.register(action)

    def unregister(self, key: str) -> BloomerpIntegrationDefinition:
        """Remove the integration and its generated toolbar and record actions."""
        from bloomerp.integrations.execution import integration_actions

        definition = super().unregister(key)
        for registry, action in integration_actions(definition):
            registry.unregister(action.id)
        return definition

    def clear(self) -> None:
        """Remove all definitions together with their generated actions."""
        for key, _ in self.items():
            self.unregister(key)


INTEGRATION_REGISTRY = BloomerpIntegrationRegistry(BloomerpIntegrationDefinition)
