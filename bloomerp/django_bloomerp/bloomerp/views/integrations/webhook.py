"""Receive provider challenges and dispatch authenticated integration notifications."""

from django.contrib.contenttypes.models import ContentType
from django.http import Http404, HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from bloomerp.integrations.definition import (
    OnWebhook,
    WebhookChallengeResponse,
    WebhookPayloadError,
    WebhookVerificationError,
)
from bloomerp.integrations.registry import INTEGRATION_REGISTRY
from bloomerp.models.integrations import (
    BloomerpIntegrationConnection,
    BloomerpIntegrationGrant,
)
from bloomerp.router import router


@router.register(
    path="integrations/<str:integration_id>/webhooks/<str:operation_id>/",
    url_name="integration_webhook",
)
@csrf_exempt
@require_http_methods(["GET", "POST"])
def integration_webhook(
    request: HttpRequest, integration_id: str, operation_id: str
) -> HttpResponse:
    """Verify the raw delivery before routing its events to unambiguous active connections."""
    definition = INTEGRATION_REGISTRY.get(integration_id)
    if definition is None:
        raise Http404
    operation = definition.get_operation(operation_id)
    if not isinstance(operation, OnWebhook):
        raise Http404
    try:
        delivery = operation.verify_and_parse(request)
    except WebhookVerificationError:
        return HttpResponse(status=403)
    except WebhookPayloadError:
        return HttpResponse(status=400)
    if isinstance(delivery, WebhookChallengeResponse):
        return HttpResponse(
            delivery.body,
            content_type=delivery.content_type,
            status=delivery.status_code,
        )

    active = BloomerpIntegrationConnection.objects.select_related(
        "grant", "owner", "grant__created_by"
    ).filter(
        integration_id=integration_id,
        content_type=ContentType.objects.get_for_model(definition.model),
        grant__status=BloomerpIntegrationGrant.Status.ACTIVE,
    )
    for index, event in enumerate(delivery.events):
        if event.topic not in operation.topics:
            continue
        if (
            not operation.resource_key_field
            or operation.resource_key_field == definition.identity_field
        ):
            matches = active.filter(external_resource_id=event.resource_key)
        else:
            targets = definition.model._default_manager.filter(
                **{operation.resource_key_field: event.resource_key}
            )
            matches = active.filter(
                object_id__in=[str(pk) for pk in targets.values_list("pk", flat=True)]
            )
        if event.subscription_id is not None:
            matches = matches.filter(
                webhook_subscriptions__external_subscription_id=event.subscription_id
            )
        candidates = list(matches[:2])
        if not candidates:
            raise Http404
        if len(candidates) != 1:
            return HttpResponse("Ambiguous integration connection.", status=409)
        candidates[0].apply_webhook(
            operation_id, event, delivery_id=delivery.delivery_id, index=index
        )
    return HttpResponse(status=204)
