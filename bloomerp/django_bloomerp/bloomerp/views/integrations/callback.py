"""Connect actions and the browser callback for registered integration providers."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import timedelta
from typing import Any

from django import forms
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Model
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django_htmx.http import HttpResponseClientRedirect
from pydantic import TypeAdapter

from bloomerp.actions.definition import ObjectActionContext
from bloomerp.actions.shortcuts import FormActionContext
from bloomerp.integrations.definition import (
    AuthorizationResult,
    BloomerpIntegrationDefinition,
    CallbackContext,
    ConnectionContext,
    DirectAuthorization,
    RedirectAuthorization,
)
from bloomerp.integrations.registry import INTEGRATION_REGISTRY
from bloomerp.models.integrations import BloomerpIntegrationConnection
from bloomerp.models.integrations.credential import _credential_cipher
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.router import router
from bloomerp.utils.async_utils import deserialize_value, serialize_value
from bloomerp.utils.requests import render_blank_form


def _attempt_key(token: str) -> str:
    """Derive a private session-table key from an opaque browser continuation."""
    return hashlib.sha256(f"bloomerp.integration:{token}".encode()).hexdigest()[:40]


def _begin_attempt(
    request: HttpRequest,
    integration_id: str,
    step: str,
    data: dict[str, Any],
) -> str:
    """Store sensitive continuation data server-side for one browser and fifteen minutes."""
    browser = request.session.setdefault(
        "integration_browser", secrets.token_urlsafe(32)
    )
    token = secrets.token_urlsafe(32)
    payload = dict(
        user=str(request.user.pk),
        browser=browser,
        provider=integration_id,
        step=step,
        data=data,
    )
    Session.objects.create(
        session_key=_attempt_key(token),
        session_data=Session.objects.encode(
            {
                "integration_attempt": _credential_cipher()
                .encrypt(json.dumps(payload).encode())
                .decode(),
            }
        ),
        expire_date=timezone.now() + timedelta(minutes=15),
    )
    return token


@transaction.atomic
def _consume_attempt(
    request: HttpRequest,
    integration_id: str,
    step: str,
    token: str,
) -> dict[str, Any]:
    """Consume only a live continuation for this user, browser, provider and step."""
    row = (
        Session.objects.select_for_update()
        .filter(
            session_key=_attempt_key(token),
            expire_date__gt=timezone.now(),
        )
        .first()
    )
    if row is None or not request.user.is_authenticated:
        raise PermissionDenied(
            "The connection attempt has expired or was already used."
        )
    encrypted = row.get_decoded().get("integration_attempt")
    if not encrypted:
        raise PermissionDenied("Invalid connection attempt.")
    payload = json.loads(_credential_cipher().decrypt(encrypted.encode()))
    if (
        payload["provider"] != integration_id
        or payload["step"] != step
        or payload["user"] != str(request.user.pk)
        or payload["browser"] != request.session.get("integration_browser")
    ):
        raise PermissionDenied(
            "This connection attempt belongs to a different session."
        )
    row.delete()
    return payload["data"]


class _ResourceSelectionForm(forms.Form):
    """Submit a resource ID against the verified resources in the one-use ticket."""

    selection_ticket = forms.CharField(widget=forms.HiddenInput)
    resource_id = forms.CharField(label="Account to connect", strip=False)


def connect_form(
    context: FormActionContext, *, definition: BloomerpIntegrationDefinition
) -> type[forms.BaseForm]:
    """Choose the provider setup form or the pending account selection step."""
    if "selection_ticket" in context.request.POST:
        return _ResourceSelectionForm
    return definition.setup_form or forms.Form


def _navigate(request: HttpRequest, url: str) -> HttpResponse:
    """Navigate the whole browser after either an HTMX action or a regular form."""
    if request.headers.get("HX-Request") == "true":
        return HttpResponseClientRedirect(url)
    return HttpResponseRedirect(url)


def _finish(
    request: HttpRequest,
    definition: BloomerpIntegrationDefinition,
    result: AuthorizationResult,
    target: Model | None,
    path: str,
    selected: str | None = None,
) -> HttpResponse:
    """Bind the selected verified target, prompting when consent returned several resources."""
    if target is not None:
        selected = str(getattr(target, definition.identity_field))
    elif selected is None and len(result.resources) == 1:
        selected = result.resources[0].external_id
    if not result.resources:
        return HttpResponseBadRequest("The provider returned no accessible resources.")
    if selected is None:
        data = TypeAdapter(AuthorizationResult).dump_python(result, mode="json")
        for name, credential in result.grant.credentials.items():
            data["grant"]["credentials"][name]["secrets"] = {
                key: value.get_secret_value()
                for key, value in credential.secrets.items()
            }
        ticket = _begin_attempt(
            request, definition.id, "select", {"authorization": data}
        )
        form = _ResourceSelectionForm(initial={"selection_ticket": ticket})
        form.fields["resource_id"] = forms.ChoiceField(
            label="Account to connect",
            choices=[(item.external_id, item.label) for item in result.resources],
        )
        return render_blank_form(request, form=form, url=path, submit_label="Connect")
    connection = BloomerpIntegrationConnection.connect(
        definition, result, selected, actor=request.user, target=target
    )
    try:
        location = connection.content_object.get_absolute_url()
    except (AttributeError, NoReverseMatch):
        return HttpResponse("Connected.")
    return _navigate(request, location)


def connect_action(
    form: forms.BaseForm,
    context: FormActionContext,
    *,
    definition: BloomerpIntegrationDefinition,
) -> HttpResponse:
    """Complete a validated selection or start authorization using the submitted setup form."""
    request = context.request
    target = context.object if isinstance(context, ObjectActionContext) else None
    path = request.get_full_path()
    values = form.cleaned_data
    if isinstance(form, _ResourceSelectionForm):
        if target is not None:
            raise PermissionDenied
        pending = _consume_attempt(
            request, definition.id, "select", values["selection_ticket"]
        )
        result = TypeAdapter(AuthorizationResult).validate_python(
            pending["authorization"]
        )
        return _finish(request, definition, result, None, path, values["resource_id"])
    if isinstance(definition.authorization, DirectAuthorization):
        result = definition.authorization.connect(
            ConnectionContext(request=request, setup_data=values, instance=target)
        )
        return _finish(request, definition, result, target, path)
    uri = request.build_absolute_uri(
        reverse("integration_callback", args=[definition.id])
    )
    verifier = secrets.token_urlsafe(64)
    state = _begin_attempt(
        request,
        definition.id,
        "consent",
        {
            "verifier": verifier,
            "uri": uri,
            "setup": serialize_value(values),
            "target": str(target.pk) if target is not None else None,
            "path": path,
        },
    )
    url = definition.authorization.start(
        CallbackContext(
            request=request,
            setup_data=values,
            instance=target,
            state=state,
            redirect_uri=uri,
            code_verifier=verifier,
        )
    )
    return _navigate(request, url)


@router.register(
    path="integrations/<str:integration_id>/callback/", url_name="integration_callback"
)
@never_cache
@require_GET
def integration_callback(request: HttpRequest, integration_id: str) -> HttpResponse:
    """Consume the consent attempt and connect resources returned by its provider."""
    definition = INTEGRATION_REGISTRY.get(integration_id)
    if definition is None or not isinstance(
        definition.authorization, RedirectAuthorization
    ):
        raise Http404
    state = request.GET.get("state", "")
    pending = _consume_attempt(request, integration_id, "consent", state)
    if request.GET.get("error"):
        return HttpResponseBadRequest("Provider authorization was declined.")
    target = None
    if pending["target"] is not None:
        targets = UserPolicyManager(request.user).get_accessible_queryset(
            definition.model, "change"
        )
        target = get_object_or_404(targets, pk=pending["target"])
    elif not UserPolicyManager(request.user).has_global_permission(
        definition.model, "add"
    ):
        raise PermissionDenied
    try:
        result = definition.authorization.complete(
            CallbackContext(
                request=request,
                setup_data=deserialize_value(pending["setup"]),
                instance=target,
                state=state,
                redirect_uri=pending["uri"],
                code_verifier=pending["verifier"],
            )
        )
        response = _finish(request, definition, result, target, pending["path"])
    except ValidationError:
        response = HttpResponseBadRequest("Unable to complete provider authorization.")
    response["Referrer-Policy"] = "no-referrer"
    return response
