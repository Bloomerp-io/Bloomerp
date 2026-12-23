"""Register integration event consumers when their application imports them."""

from collections.abc import Callable
from typing import Any

from bloomerp.integrations.definition import (
    IntegrationEventContext,
    IntegrationEventHandler,
)
from bloomerp.integrations.registry import INTEGRATION_EVENT_HANDLER_REGISTRY


def integration_event_handler[Handler: Callable[[IntegrationEventContext[Any]], None]](
    *, integration: str, event: str, handler_id: str | None = None
) -> Callable[[Handler], Handler]:
    """Subscribe a function to an event such as `integration="shopify", event="order.paid"`.

    Import the consumer module from the subscribing app's AppConfig.ready().
    Registration uses provider IDs so either app can load first. By default the
    integration, event and qualified function name identify the subscription.
    Supply a globally unique handler_id to keep that identity across renames.
    """

    def register(handler: Handler) -> Handler:
        """Store the subscription and preserve the original callable and its type."""
        key = handler_id
        if key is None:
            key = f"{integration}:{event}:{handler.__module__}.{handler.__qualname__}"
        INTEGRATION_EVENT_HANDLER_REGISTRY.register(
            IntegrationEventHandler(
                id=key,
                integration_id=integration,
                event_type=event,
                handler=handler,
            )
        )
        return handler

    return register
