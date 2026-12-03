"""Provider-managed notification channels for connected resources."""

from typing import ClassVar

from django.db import models
from django.utils.translation import gettext_lazy as _

from .base import IntegrationModel
from .connection import BloomerpIntegrationConnection


class BloomerpIntegrationWebhookSubscription(IntegrationModel):
    """Track one remote registration, including overlapping channels during renewal."""

    connection = models.ForeignKey(
        BloomerpIntegrationConnection,
        on_delete=models.CASCADE,
        related_name="webhook_subscriptions",
        help_text=_("Connection that authorized this remote subscription."),
    )
    external_subscription_id = models.CharField(
        max_length=255,
        db_index=True,
        help_text=_(
            "Provider subscription or channel ID carried by WebhookEvent.subscription_id."
        ),
    )
    watched_resource = models.TextField(
        help_text=_(
            "Provider resource identifier, path, or topic watched by this registration."
        ),
    )
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_(
            "Expiry of this remote registration, when supplied. Separate from credential expiry."
        ),
    )
    verification_credential_name = models.CharField(
        max_length=255,
        blank=True,
        help_text=_(
            "Optional name of the encrypted credential on this connection's grant that holds webhook verification material."
        ),
    )

    class Meta(IntegrationModel.Meta):
        db_table = "bloomerp_integration_webhook_subscription"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["connection", "external_subscription_id"],
                name="blp_webhook_connection_sub_id",
            ),
        ]

    def __str__(self) -> str:
        """Identify the registration without reading its verification credential."""
        return f"Webhook subscription {self.external_subscription_id}"
