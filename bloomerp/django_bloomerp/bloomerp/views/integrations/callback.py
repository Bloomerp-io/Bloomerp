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
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django_htmx.http import HttpResponseClientRedirect
from pydantic import TypeAdapter

from bloomerp.integrations.definition import (
    INTEGRATION_REGISTRY,
    AuthorizationResult,
    BloomerpIntegrationDefinition,
    CallbackContext,
    ConnectionContext,
    DirectAuthorization,
    RedirectAuthorization,
)
from bloomerp.models.integrations import BloomerpIntegrationConnection
from bloomerp.models.integrations.credential import _credential_cipher
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.router import router
from bloomerp.utils.async_utils import deserialize_value, serialize_value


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


def _form_response(
    request: HttpRequest, form: forms.BaseForm, path: str, label: str
) -> HttpResponse:
    """Render a standard Django form that posts back to the original action."""
    return HttpResponse(
        format_html(
            '<form method="post" action="{}"><input type="hidden" name="csrfmiddlewaretoken" value="{}">'
            '{}<button type="submit" class="btn btn-primary">{}</button></form>',
            path,
            get_token(request),
            form.as_div(),
            label,
        )
    )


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
        form = forms.Form(initial={"selection_ticket": ticket})
        form.fields["resource_id"] = forms.ChoiceField(
            label="Account to connect",
            choices=[(item.external_id, item.label) for item in result.resources],
        )
        form.fields["selection_ticket"] = forms.CharField(widget=forms.HiddenInput)
        return _form_response(request, form, path, "Connect")
    connection = BloomerpIntegrationConnection.connect(
        definition, result, selected, actor=request.user, target=target
    )
    try:
        location = connection.content_object.get_absolute_url()
    except (AttributeError, NoReverseMatch):
        return HttpResponse("Connected.")
    return _navigate(request, location)


def connect_action(
    request: HttpRequest,
    definition: BloomerpIntegrationDefinition,
    target: Model | None,
) -> HttpResponse:
    """Present setup, verify direct credentials or start provider consent from an action."""
    path = request.get_full_path()
    if request.method == "POST" and "selection_ticket" in request.POST:
        if target is not None:
            raise PermissionDenied
        pending = _consume_attempt(
            request, definition.id, "select", request.POST["selection_ticket"]
        )
        result = TypeAdapter(AuthorizationResult).validate_python(
            pending["authorization"]
        )
        return _finish(
            request, definition, result, None, path, request.POST.get("resource_id", "")
        )
    form_class = definition.setup_form or forms.Form
    form = form_class(
        request.POST if request.method == "POST" else None, files=request.FILES or None
    )
    if request.method != "POST" or not form.is_valid():
        return _form_response(request, form, path, f"Connect {definition.name}")
    values = form.cleaned_data
    try:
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
    except ValidationError as error:
        form.add_error(None, "; ".join(error.messages))
        return _form_response(request, form, path, f"Connect {definition.name}")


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
