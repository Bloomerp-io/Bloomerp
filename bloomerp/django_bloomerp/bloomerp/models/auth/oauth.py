"""Persist authorization codes and access tokens for Bloomerp OAuth."""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class OAuthAccessDuration(models.IntegerChoices):
    """Offer the exact token lifetimes a user can authorize."""

    ONE_WEEK = 7, _("1 week")
    TWO_WEEKS = 14, _("2 weeks")
    ONE_MONTH = 30, _("1 month (30 days)")
    THREE_MONTHS = 90, _("3 months (90 days)")


class OAuthAuthorizationCode(models.Model):
    """Store a short-lived, single-use authorization code for PKCE exchange."""

    code_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_id = models.TextField()
    redirect_uri = models.TextField()
    resource = models.TextField()
    scope = models.CharField(max_length=200)
    code_challenge = models.CharField(max_length=128)
    access_duration_days = models.PositiveSmallIntegerField(
        choices=OAuthAccessDuration.choices, default=OAuthAccessDuration.TWO_WEEKS
    )
    expires_at = models.DateTimeField()


class OAuthAccessToken(models.Model):
    """Store only a digest of an OAuth bearer token."""

    token_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_id = models.TextField()
    resource = models.TextField()
    scope = models.CharField(max_length=200)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
