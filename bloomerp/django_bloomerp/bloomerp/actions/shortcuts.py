from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import date, time
from decimal import Decimal
from typing import Any, Literal, TYPE_CHECKING
from urllib.parse import urlencode
from uuid import UUID

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Model
from django.forms.forms import Form
from django.http import HttpResponse
from django.urls import reverse
from django_htmx.http import trigger_client_event

from bloomerp.actions.definition import (
    DataviewActionContext,
    DataviewActionDefinition,
    ObjectActionContext,
    ObjectActionDefinition,
)
from bloomerp.filters.definition import Filters
from bloomerp.utils.callables import ModelSelector

if TYPE_CHECKING:
    from bloomerp.tokens import RequestToken

ActionContext = DataviewActionContext | ObjectActionContext
FormActionContext = ActionContext
type InitialValues = Mapping[str, str | int | float | Decimal | UUID | date | time | None]


def form_action_factory(
    id: str,
    action_type: Literal["dataview", "object"],
    form_factory: Callable[[FormActionContext], Form | type[Form]],
    handler: Callable[[Form, FormActionContext], None],
    is_visible: Callable[[FormActionContext], bool] | None = None,
    label: str | None = None,
    icon: str | None = None,
    shortcut: str | None = None,
    models: ModelSelector = "__all__",
    title: str | None = None,
    target: Literal["modal", "drawer"] = "modal",
    size: Literal["sm", "md", "lg", "xl", "full"] = "md",
    text: str | None = None,
) -> ObjectActionDefinition | DataviewActionDefinition:
    """Open a contextual form in an overlay, with visibility enabled by default."""
    definition_class = DataviewActionDefinition if action_type == "dataview" else ObjectActionDefinition
    overlay_id = f"bloomerp-general-use-{target}"

    def button_attrs(_context: FormActionContext) -> dict[str, str]:
        """Open the configured overlay and animate its body while the form loads."""
        return {
            f"bloomerp-open-{target}": overlay_id,
            f"bloomerp-set-{target}-title-for": overlay_id,
            f"bloomerp-set-{target}-title-to": title or label or "",
            f"bloomerp-set-{target}-size-to": size,
            "hx-target": f"#{overlay_id}-body",
            "hx-animation": "skeleton",
            "hx-push-url": "false",
        }

    def execution_function(context: FormActionContext) -> HttpResponse:
        """Bind submissions, keep invalid forms open, and refresh after a successful handler."""
        from bloomerp.services.action_services import with_dataview_context
        from bloomerp.tokens import request_token_headers, request_token_id
        from bloomerp.utils.requests import render_blank_form

        request = context.request
        kwargs: dict[str, int | str] = {"content_type_id": context.content_type.pk, "action_id": id}
        record_action = isinstance(context, ObjectActionContext)
        if record_action:
            kwargs["object_id"] = str(context.object.pk)
        url_name = "components_objects_actions" if record_action else "components_dataview_action"
        url = reverse(url_name, kwargs=kwargs)
        dataview = context.dataview if record_action else context
        if dataview is not None:
            url = with_dataview_context(url, dataview, record_action=record_action)

        is_submission = request.method == "POST"
        supplied_form = form_factory(context)
        if isinstance(supplied_form, type):
            form = supplied_form(data=request.POST, files=request.FILES) if is_submission else supplied_form()
        else:
            form = supplied_form
            if is_submission and not form.is_bound:
                form.data = request.POST
                form.files = request.FILES
                form.is_bound = True
                form._errors = None
                form.__dict__.pop("changed_data", None)

        if is_submission:
            if form.is_valid():
                try:
                    with transaction.atomic():
                        handler(form, context)
                        if form.errors:
                            transaction.set_rollback(True)
                except ValidationError as error:
                    form.add_error(None, error)
                if not form.errors:
                    response = trigger_client_event(
                        HttpResponse(status=204),
                        f"bloomerp:close-{target}",
                        {f"{target}Id": overlay_id, "result": "saved"},
                    )
                    detail: dict[str, int | str | bool] = {"contentTypeId": context.content_type.pk}
                    if dataview is not None and dataview.render_id:
                        detail["renderId"] = dataview.render_id
                    if record_action:
                        detail["objectId"] = str(context.object.pk)
                        if dataview is None:
                            detail["detailOnly"] = True
                    return trigger_client_event(
                        response,
                        "bloomerp:dataview-record-refresh" if record_action else "bloomerp:dataview-refresh",
                        detail,
                    )

        form_args: dict[str, str] = {}
        if context_id := request_token_id(request):
            form_args["hx-headers"] = request_token_headers(context_id)
        if dataview is not None and dataview.selected_ids:
            form_args["hx-vals"] = json.dumps({"selected_ids": dataview.selected_ids})
        if form.is_multipart():
            form_args.update({"enctype": "multipart/form-data", "hx-encoding": "multipart/form-data"})
        return render_blank_form(request, form=form, url=url, form_args=form_args, text=text)

    return definition_class(
        id=id,
        label=label,
        icon=icon,
        shortcut=shortcut,
        get_button_attrs=button_attrs,
        execute=execution_function,
        models=models,
        **({"is_visible": is_visible} if is_visible is not None else {}),
    )


def dataview_action_factory(
    id: str,
    action_type: Literal["dataview", "object"],
    is_visible: Callable[[ActionContext], bool] | None = None,
    label: str | None = None,
    icon: str | None = None,
    target: Literal["main", "modal", "drawer"] = "modal",
    size: str = "md",
    models: ModelSelector = "__all__",
    request_token: RequestToken | Callable[[ActionContext], RequestToken | None] | None = None,
    *,
    model: type[Model] | None = None,
    filters: Filters | Callable[[ActionContext], Filters | None] | None = None,
    title: str | None = None,
    shortcut: str | None = None,
) -> ObjectActionDefinition | DataviewActionDefinition:
    """Open a dataview for the destination model, defaulting to the source model.

    Filters and request tokens can be supplied directly or computed from the
    action context. The action is visible by default. Request tokens are issued
    for authenticated sessions.
    """
    definition_class = DataviewActionDefinition if action_type == "dataview" else ObjectActionDefinition

    def button_attrs(context: ActionContext) -> dict[str, str]:
        """Build the opening request with its filters, overlay, and optional context."""
        from django.utils.translation import gettext

        from bloomerp.actions.builtins import dataview_action_url, navigation_action_attrs
        from bloomerp.tokens import request_context_attributes

        initial_filters = filters(context) if callable(filters) else filters
        url = dataview_action_url(model or context.model, initial_filters, standalone=target == "main")
        attrs = navigation_action_attrs(url, target, gettext(title or label or ""), size)
        if target != "main":
            attrs["hx-animation"] = "skeleton"
        if request_token is not None and context.request.user.is_authenticated:
            token = request_token(context) if callable(request_token) else request_token
            if token is not None:
                attrs.update(request_context_attributes(context.request, token))
        return attrs

    return definition_class(
        id=id,
        label=label,
        icon=icon,
        shortcut=shortcut,
        models=models,
        methods=("GET",),
        get_button_attrs=button_attrs,
        get_query_params=lambda _: {},
        **({"is_visible": is_visible} if is_visible is not None else {}),
    )


def create_object_action_factory[Context: (ObjectActionContext, DataviewActionContext)](
    id: str | None = None,
    action_type: Literal["dataview", "object"] = "object",
    *,
    model: type[Model] | str,
    is_visible: Callable[[Context], bool] | None = None,
    label: str | None = None,
    icon: str | None = "fa fa-plus",
    target: Literal["main", "modal", "drawer"] = "modal",
    size: str = "md",
    models: ModelSelector = "__all__",
    initial: InitialValues | Callable[[Context], InitialValues] | None = None,
    request_token: RequestToken | Callable[[Context], RequestToken | None] | None = None,
    title: str | None = None,
    shortcut: str | None = None,
    button_attrs: dict[str, Any] | Callable[[Context], dict[str, Any]] | None = None,
) -> ObjectActionDefinition | DataviewActionDefinition:
    """Open a model's standard create form from a record or dataview action.

    Initial values and request tokens may be fixed or derived from the action
    context. Use primary keys for relationships and form input names for inline
    fields. Visibility defaults to users with add permission on the target model.
    """
    from django.utils.translation import gettext

    if isinstance(model, str):
        app_label, separator, model_name = model.partition(".")
        if not app_label or not separator or not model_name or "." in model_name:
            raise ValueError("Use an app_label.ModelName reference for the target model.")
        verbose_name = model_name
    else:
        model_name = model._meta.model_name
        verbose_name = model._meta.verbose_name

    action_label = label if label is not None else gettext("Create %(model)s") % {"model": verbose_name}
    definition_class = DataviewActionDefinition if action_type == "dataview" else ObjectActionDefinition

    def target_model() -> type[Model]:
        """Resolve a deferred model reference when rendering the button."""
        return apps.get_model(model) if isinstance(model, str) else model

    def endpoint(context: Context) -> str:
        """Address the existing create form with its initial field values."""
        from django.contrib.contenttypes.models import ContentType

        from bloomerp.tokens import REQUEST_TOKEN_QUERY_KEYS
        from bloomerp.utils.models import get_create_view_url

        resolved_model = target_model()
        if target == "main":
            url = reverse(get_create_view_url(resolved_model))
        else:
            content_type = ContentType.objects.get_for_model(resolved_model)
            url = reverse("components_create_object", kwargs={"content_type_id": content_type.pk})
        values = initial(context) if callable(initial) else initial
        query = {
            key: value for key, value in (values or {}).items()
            if value is not None and key not in REQUEST_TOKEN_QUERY_KEYS
        }
        return f"{url}?{urlencode(query)}" if query else url

    def request_button_attrs(context: Context) -> dict[str, Any]:
        """Open the form with its loading animation and optional request context."""
        from bloomerp.actions.builtins import navigation_action_attrs
        from bloomerp.tokens import request_context_attributes

        attrs: dict[str, Any] = navigation_action_attrs(endpoint(context), target, gettext(title or action_label), size)
        if target != "main":
            attrs["hx-animation"] = "skeleton"
        attrs.update((button_attrs(context) if callable(button_attrs) else button_attrs) or {})
        token = request_token(context) if callable(request_token) else request_token
        if token is not None:
            attrs.update(request_context_attributes(context.request, token))
        return attrs

    def can_render(context: Context) -> bool:
        """Apply the target model's add permission and any visibility callback."""
        from bloomerp.actions.builtins import can_add_model

        return (
            (request_token is None or context.request.user.is_authenticated)
            and can_add_model(context.request, target_model())
            and (is_visible is None or is_visible(context))
        )

    return definition_class(
        id=id if id is not None else f"create-{model_name.lower()}",
        label=action_label,
        icon=icon,
        shortcut=shortcut,
        models=models,
        methods=("GET",),
        is_visible=can_render,
        get_button_attrs=request_button_attrs,
        get_query_params=lambda _: {},
    )
