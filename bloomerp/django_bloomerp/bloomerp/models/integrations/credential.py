"""Encrypted named credentials belonging to a provider grant."""

from __future__ import annotations

import base64
import json
from typing import Any, ClassVar

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext_lazy as _
from pydantic import SecretStr

from bloomerp.integrations.definition import IntegrationCredential

from .base import IntegrationModel
from .grant import BloomerpIntegrationGrant


def _credential_cipher() -> MultiFernet:
    """Encrypt with the current deployment key and accept configured keys during rotation."""
    ciphers = []
    for key in (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS):
        digest = salted_hmac(
            "bloomerp.integrations.credentials", "v1", secret=key, algorithm="sha256"
        ).digest()
        ciphers.append(Fernet(base64.urlsafe_b64encode(digest)))
    return MultiFernet(ciphers)


class BloomerpIntegrationCredential(IntegrationModel):
    """Persist one named credential and expose decrypted values only on explicit read."""

    grant = models.ForeignKey(
        BloomerpIntegrationGrant,
        on_delete=models.CASCADE,
        related_name="credentials",
        help_text=_("Grant that owns this credential and its permissions."),
    )
    name = models.CharField(
        max_length=255,
        default="default",
        help_text=_("Name requested by a synchronization's credential_name."),
    )
    ciphertext = models.BinaryField(
        editable=False,
        serialize=False,
        help_text=_("Encrypted provider secret mapping written by set_credential()."),
    )
    scopes = models.JSONField(
        default=list,
        blank=True,
        help_text=_(
            "Permission names actually granted by the provider for this credential."
        ),
    )
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Access credential expiry when reported by the provider."),
    )
    refresh_expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Refresh credential expiry when reported by the provider."),
    )

    class Meta(IntegrationModel.Meta):
        db_table = "bloomerp_integration_credential"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["grant", "name"], name="blp_credential_grant_name"
            ),
            models.CheckConstraint(
                condition=~models.Q(ciphertext=b""),
                name="blp_credential_has_ciphertext",
            ),
        ]

    def __str__(self) -> str:
        """Identify the credential by name without exposing its contents."""
        return f"{self.name} credential for grant {self.grant_id}"

    def set_credential(self, credential: IntegrationCredential) -> None:
        """Prepare encrypted secrets, granted scopes and both expiry dates for one save."""
        secrets = {
            name: secret.get_secret_value()
            for name, secret in credential.secrets.items()
        }
        self.ciphertext = _credential_cipher().encrypt(json.dumps(secrets).encode())
        self.scopes = sorted(credential.scopes)
        self.expires_at = credential.expires_at
        self.refresh_expires_at = credential.refresh_expires_at

    def get_credential(self) -> IntegrationCredential:
        """Decrypt the provider payload and reconstruct the credential expected by handlers."""
        try:
            secrets = json.loads(_credential_cipher().decrypt(bytes(self.ciphertext)))
        except (InvalidToken, TypeError, ValueError):
            raise ValidationError(
                _("Unable to decrypt this integration credential.")
            ) from None
        return IntegrationCredential(
            secrets={name: SecretStr(value) for name, value in secrets.items()},
            scopes=frozenset(self.scopes),
            expires_at=self.expires_at,
            refresh_expires_at=self.refresh_expires_at,
        )

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Reject missing or unreadable ciphertext before persisting a credential."""
        self.get_credential()
        super().save(*args, **kwargs)
