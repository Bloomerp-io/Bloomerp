"""Provider authorizations shared by connected resources."""

from __future__ import annotations

from collections.abc import Iterable
from typing import ClassVar

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, router, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from bloomerp.integrations.definition import (
    AuthorizationGrant,
    BloomerpIntegrationDefinition,
    IntegrationCredential,
)
from bloomerp.integrations.registry import INTEGRATION_REGISTRY

from .base import IntegrationModel, IntegrationOwnershipQuerySet


class BloomerpIntegrationGrant(IntegrationModel):
    """Hold a shared provider authorization or one user's personal authorization."""

    objects = IntegrationOwnershipQuerySet.as_manager()

    class Status(models.TextChoices):
        ACTIVE = "active", _("Active")
        REAUTHORIZATION_REQUIRED = (
            "reauthorization_required",
            _("Reauthorization required"),
        )
        REVOKED = "revoked", _("Revoked")

    integration_id = models.CharField(
        max_length=255,
        help_text=_("Stable ID of the registered integration definition."),
    )
    external_grant_id = models.CharField(
        max_length=255,
        help_text=_(
            "Provider identity for the authorization shared by these resources."
        ),
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        help_text=_(
            "Owner of a personal authorization. Shared grants have no user owner; created_by records the installer."
        ),
    )
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.ACTIVE,
        help_text=_("Whether the provider authorization can currently be used."),
    )
    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text=_(
            "Non-secret provider context needed for renewal or revocation, such as a shop domain."
        ),
    )

    class Meta(IntegrationModel.Meta):
        db_table = "bloomerp_integration_grant"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["owner", "integration_id", "external_grant_id"],
                name="blp_grant_owner_provider_id",
            ),
            models.UniqueConstraint(
                fields=["integration_id", "external_grant_id"],
                condition=models.Q(owner__isnull=True),
                name="blp_shared_grant_provider_id",
            ),
        ]

    def __str__(self) -> str:
        """Identify the integration and its grant without disclosing provider metadata."""
        return f"{self.integration_id} grant {self.pk}"

    @property
    def definition(self) -> BloomerpIntegrationDefinition:
        """Resolve the installed provider whose handlers own this grant."""
        definition = INTEGRATION_REGISTRY.get(self.integration_id)
        if definition is None:
            raise ValidationError(_("This integration is no longer installed."))
        return definition

    def as_authorization_grant(self) -> AuthorizationGrant:
        """Build the private grant supplied to provider renewal and revocation hooks."""
        return AuthorizationGrant(
            external_id=self.external_grant_id,
            metadata=self.metadata,
            credentials={
                row.name: row.get_credential() for row in self.credentials.all()
            },
        )

    @classmethod
    @transaction.atomic
    def from_authorization(
        cls,
        definition: BloomerpIntegrationDefinition,
        verified: AuthorizationGrant,
        actor: AbstractBaseUser,
    ) -> BloomerpIntegrationGrant:
        """Persist the verified grant and replace its named credentials atomically."""
        grant, _ = cls.objects.select_for_update().get_or_create(
            integration_id=definition.id,
            external_grant_id=verified.external_id,
            owner=actor if definition.connection_mode == "personal" else None,
            defaults={"created_by": actor},
        )
        grant.metadata = dict(verified.metadata)
        grant.status = cls.Status.ACTIVE
        grant.save(update_fields=["metadata", "status"])
        for name, value in verified.credentials.items():
            row = grant.credentials.filter(
                name=name
            ).first() or grant.credentials.model(grant=grant, name=name)
            row.set_credential(value)
            row.save()
        verification_names = grant.connections.values_list(
            "webhook_subscriptions__verification_credential_name", flat=True
        )
        retained = set(verified.credentials) | {
            name for name in verification_names if name
        }
        grant.credentials.exclude(name__in=retained).delete()
        return grant

    def credential_for(
        self,
        name: str,
        required_scopes: frozenset[str] = frozenset(),
    ) -> IntegrationCredential:
        """Read a usable named credential, serializing renewal of rotating tokens."""
        credential = self._renew_if_expired(name)
        if not required_scopes.issubset(credential.scopes):
            raise PermissionDenied("The provider has not granted the required scopes.")
        return credential

    @transaction.atomic
    def _renew_if_expired(self, name: str) -> IntegrationCredential:
        """Commit a rotated refresh token even if the caller subsequently lacks a scope."""
        grant = type(self).objects.select_for_update().get(pk=self.pk)
        if grant.status != self.Status.ACTIVE:
            raise PermissionDenied("This grant requires reconnection.")
        row = grant.credentials.filter(name=name).first()
        if row is None:
            raise PermissionDenied("The required integration credential is missing.")
        credential = row.get_credential()
        now = timezone.now()
        if credential.expires_at and credential.expires_at <= now:
            renew = grant.definition.renew_credential
            if renew is None or (
                credential.refresh_expires_at and credential.refresh_expires_at <= now
            ):
                raise PermissionDenied("Reconnect to renew this credential.")
            credential = renew(grant.as_authorization_grant(), name)
            row.set_credential(credential)
            row.save()
        return credential

    @transaction.atomic
    def revoke_if_unused(self) -> None:
        """Revoke and erase credentials once the final resource has been unlinked."""
        grant = type(self).objects.select_for_update().get(pk=self.pk)
        if grant.connections.exists() or grant.status == self.Status.REVOKED:
            return
        revoke = grant.definition.revoke_grant
        if revoke is not None:
            revoke(grant.as_authorization_grant())
        grant.credentials.all().delete()
        grant.status = self.Status.REVOKED
        grant.save(update_fields=["status"])
        self.status = grant.status

    def clean(self) -> None:
        """Validate ownership against the provider's registered connection mode."""
        super().clean()
        definition = INTEGRATION_REGISTRY.get(self.integration_id)
        if definition is not None and (definition.connection_mode == "personal") != (
            self.owner_id is not None
        ):
            raise ValidationError(
                {
                    "owner": _(
                        "A personal grant requires an owner. A shared grant must have no owner."
                    )
                }
            )

    def prepare_ownership(self, database: str) -> None:
        """Check that the grant's ownership matches its registered provider before insertion."""
        self.clean()

    def save(
        self,
        force_insert: bool | tuple[type[models.Model], ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        """Keep the original integration and owner of a grant across credential renewals."""
        database = using or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=database):
            previous = (
                type(self)
                .objects.using(database)
                .select_for_update()
                .filter(pk=self.pk)
                .values_list("integration_id", "owner_id")
                .first()
            )
            if previous is not None and previous != (
                self.integration_id,
                self.owner_id,
            ):
                raise ValidationError(
                    _(
                        "A grant's integration and owner cannot change. Create a new grant to change ownership."
                    )
                )
            self.clean()
            super().save(
                force_insert=force_insert,
                force_update=force_update,
                using=database,
                update_fields=update_fields,
            )
