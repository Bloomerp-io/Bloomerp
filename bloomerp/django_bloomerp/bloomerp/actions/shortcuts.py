from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import date, time
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlencode
from uuid import UUID

from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.files import File
from django.db import transaction
from django.db.models import Model
from django.forms.forms import Form
from django.http import HttpResponse
from django.urls import reverse
from django.utils.translation import gettext, gettext_noop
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


def _action_submission_url(context: ActionContext, action_id: str) -> str:
    """Address the registered action with its originating dataview scope."""
    from bloomerp.services.action_services import with_dataview_context

    kwargs = {"content_type_id": context.content_type.pk, "action_id": action_id}
    if isinstance(context, ObjectActionContext):
        kwargs["object_id"] = str(context.object.pk)
        url = reverse("components_objects_actions", kwargs=kwargs)
        return with_dataview_context(url, context.dataview, record_action=True) if context.dataview else url
    return with_dataview_context(reverse("components_dataview_action", kwargs=kwargs), context)


def _action_form_attrs(context: ActionContext) -> dict[str, str]:
    """Carry the request token and authorized selection into an overlay form submission."""
    from bloomerp.tokens import request_token_headers, request_token_id

    attrs = {}
    if context_id := request_token_id(context.request):
        attrs["hx-headers"] = request_token_headers(context_id)
    dataview = context.dataview if isinstance(context, ObjectActionContext) else context
    if dataview is not None and dataview.selected_ids:
        attrs["hx-vals"] = json.dumps({"selected_ids": dataview.selected_ids})
    return attrs


def _overlay_success(
    context: ActionContext, target: Literal["modal", "drawer"], message: str | None = None,
) -> HttpResponse:
    """Close the action overlay and refresh the source record or dataview."""
    from django.utils.html import conditional_escape

    close: dict[str, Any] = {f"{target}Id": f"bloomerp-general-use-{target}", "result": "saved"}
    if message:
        close["messages"] = [{"text": conditional_escape(message), "type": "success"}]
    response = trigger_client_event(HttpResponse(status=204), f"bloomerp:close-{target}", close)
    detail: dict[str, int | str | bool] = {"contentTypeId": context.content_type.pk}
    dataview = context.dataview if isinstance(context, ObjectActionContext) else context
    if dataview is not None and dataview.render_id:
        detail["renderId"] = dataview.render_id
    if isinstance(context, ObjectActionContext):
        detail["objectId"] = str(context.object.pk)
        if dataview is None:
            detail["detailOnly"] = True
        return trigger_client_event(response, "bloomerp:dataview-record-refresh", detail)
    return trigger_client_event(response, "bloomerp:dataview-refresh", detail)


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
        from bloomerp.utils.requests import render_blank_form

        request = context.request
        url = _action_submission_url(context, id)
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
                    return _overlay_success(context, target)

        form_args = _action_form_attrs(context)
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


def object_detail_action_factory[Context: (ObjectActionContext, DataviewActionContext)](
    id: str,
    action_type: Literal["dataview", "object"],
    object_resolver: Callable[[Context], Model],
    is_visible: Callable[[Context], bool] | None = None,
    label: str | None = None,
    icon: str | None = None,
    target: Literal["main", "modal", "drawer"] = "modal",
    shortcut: str | None = None,
    size: str = "md",
    models: ModelSelector = "__all__",
    request_token: RequestToken | Callable[[Context], RequestToken | None] | None = None,
) -> ObjectActionDefinition | DataviewActionDefinition:
    """Open the detail view of a record resolved from the source action context.

    The destination must be visible to the requesting user. A request token
    configures the destination request and requires an authenticated session.

    <!--START_BLOOMERP_EXAMPLE title="View a Todo's initiative" kind="usage"-->
    ```python
    from bloomerp.actions import OBJECT_ACTION_REGISTRY, object_detail_action_factory
    from bloomerp.models.project_management.todo import Todo

    view_initiative = object_detail_action_factory(
        id="view-initiative",
        action_type="object",
        models=Todo,
        object_resolver=lambda context: context.object.initiative,
        is_visible=lambda context: context.object.initiative_id is not None,
        label="View initiative",
        target="modal",
    )
    OBJECT_ACTION_REGISTRY.register(view_initiative.id, view_initiative)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """
    definition_class = DataviewActionDefinition if action_type == "dataview" else ObjectActionDefinition

    def button_attrs(context: Context) -> dict[str, str]:
        """Resolve the destination once and expose its URL only after checking view access."""
        from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
        from django.urls import NoReverseMatch
        from bloomerp.actions.builtins import navigation_action_attrs
        from bloomerp.permissions.definition import BloomerpPermission
        from bloomerp.permissions.manager import UserPolicyManager
        from bloomerp.tokens import request_context_attributes
        from bloomerp.utils.models import get_detail_view_url

        try:
            obj = object_resolver(context)
            if not UserPolicyManager(context.request.user).has_access_to_object(obj, BloomerpPermission.VIEW):
                return {"href": ""}
            url = reverse(get_detail_view_url(type(obj)), kwargs={"pk": obj.pk})
        except (ObjectDoesNotExist, NoReverseMatch, PermissionDenied):
            # The shared action renderer omits links without a destination.
            return {"href": ""}

        attrs = navigation_action_attrs(url, target, gettext(label) if label else str(obj), size)
        if target != "main":
            attrs["hx-animation"] = "skeleton"
        token = request_token(context) if callable(request_token) else request_token
        if token is not None:
            attrs.update(request_context_attributes(context.request, token))
        return attrs

    def can_render(context: Context) -> bool:
        """Check source visibility before resolving the record or issuing a token."""
        return (
            (request_token is None or context.request.user.is_authenticated)
            and (is_visible is None or is_visible(context))
        )

    return definition_class(
        id=id,
        label=label,
        icon=icon,
        shortcut=shortcut,
        models=models,
        methods=("GET",),
        is_visible=can_render,
        get_button_attrs=button_attrs,
        get_query_params=lambda _: {},
    )


def confirm_action_factory[Context: (ObjectActionContext, DataviewActionContext)](
    id: str,
    action_type: Literal["dataview", "object"],
    on_confirm: Callable[[Context], HttpResponse | None],
    is_visible: Callable[[Context], bool] | None = None,
    label: str | None = None,
    icon: str | None = None,
    shortcut: str | None = None,
    confirmation_message: str | Callable[[Context], str] | None = None,
    submit_button_label: str | None = None,
    modal_title: str | None = None,
    models: ModelSelector = "__all__",
    *,
    text: str | Callable[[Context], str] | None = None,
) -> ObjectActionDefinition | DataviewActionDefinition:
    """Ask for confirmation on GET and call the handler on an authorized POST.

    Return an HttpResponse to control the response. A handler that returns
    None must supply a confirmation message. The modal closes, the source
    refreshes, and the message appears as a toast.
    Use format_html for questions that emphasize a value from the record.

    <!--START_BLOOMERP_EXAMPLE title="Confirm completing a Todo" kind="usage"-->
    ```python
    from django.utils.html import format_html

    from bloomerp.actions import OBJECT_ACTION_REGISTRY, confirm_action_factory
    from bloomerp.actions.definition import ObjectActionContext
    from bloomerp.models.project_management.todo import Todo, TodoStatus
    from bloomerp.permissions.definition import BloomerpPermission
    from bloomerp.permissions.manager import UserPolicyManager


    def complete_todo(context: ObjectActionContext) -> None:
        '''Mark the confirmed Todo as completed.'''
        context.object.status = TodoStatus.COMPLETED
        context.object.save(update_fields=["status"])


    complete = confirm_action_factory(
        id="confirm-complete", action_type="object", models=Todo, label="Complete",
        modal_title="Confirm completion", on_confirm=complete_todo,
        text=lambda context: format_html("Complete <strong>{}</strong>?", context.object),
        confirmation_message="Todo completed",
        is_visible=lambda context: UserPolicyManager(context.request.user).has_access_to_object(
            context.object, BloomerpPermission.CHANGE,
        ),
    )
    OBJECT_ACTION_REGISTRY.register(complete.id, complete)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """
    definition_class = DataviewActionDefinition if action_type == "dataview" else ObjectActionDefinition

    def button_attrs(_context: Context) -> dict[str, str]:
        """Open the shared confirmation modal using the registered action endpoint."""
        from bloomerp.actions.builtins import modal_action_attrs

        attrs = modal_action_attrs("", gettext(modal_title or label or "Confirm"))
        del attrs["hx-get"]
        return attrs

    def execute(context: Context) -> HttpResponse:
        """Render the question or handle its confirmed submission."""
        from django.core.exceptions import ImproperlyConfigured
        from django.forms.utils import flatatt
        from django.shortcuts import render

        if context.request.method == "POST":
            with transaction.atomic():
                response = on_confirm(context)
                if response is not None:
                    return response
                message = confirmation_message(context) if callable(confirmation_message) else confirmation_message
                if not message:
                    raise ImproperlyConfigured(f"Action {id!r} must return an HttpResponse or supply confirmation_message.")
                return _overlay_success(context, "modal", gettext(message))

        question = text(context) if callable(text) else gettext(text or "Are you sure?")
        return render(context.request, "components/objects/actions/confirm.html", {
            "url": _action_submission_url(context, id),
            "form_attrs": flatatt(_action_form_attrs(context)),
            "question": question,
            "submit_label": gettext(submit_button_label or label or "Confirm"),
        })

    return definition_class(
        id=id, label=label, icon=icon, shortcut=shortcut, models=models,
        methods=("GET", "POST"), get_button_attrs=button_attrs, execute=execute,
        **({"is_visible": is_visible} if is_visible is not None else {}),
    )


def redirect_action_factory[Context: (ObjectActionContext, DataviewActionContext)](
    id: str,
    action_type: Literal["dataview", "object"],
    url_resolver: Callable[[Context], str],
    is_visible: Callable[[Context], bool] | None = None,
    label: str | None = None,
    icon: str | None = None,
    shortcut: str | None = None,
    request_token: RequestToken | Callable[[Context], RequestToken | None] | None = None,
    models: ModelSelector = "__all__",
) -> ObjectActionDefinition | DataviewActionDefinition:
    """Open a contextual URL in the main panel and push it into browser history.

    A fixed or context-dependent request token travels in the authenticated
    session's HTMX header, leaving the URL suitable for browser history.

    <!--START_BLOOMERP_EXAMPLE title="Open the Todo list" kind="usage"-->
    ```python
    from django.urls import reverse

    from bloomerp.actions import DATAVIEW_ACTION_REGISTRY, redirect_action_factory
    from bloomerp.models.project_management.todo import Todo
    from bloomerp.utils.models import get_list_view_url

    open_todos = redirect_action_factory(
        id="open-todos", action_type="dataview", label="Open Todos",
        url_resolver=lambda context: reverse(get_list_view_url(Todo)),
    )
    DATAVIEW_ACTION_REGISTRY.register(open_todos.id, open_todos)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """
    definition_class = DataviewActionDefinition if action_type == "dataview" else ObjectActionDefinition

    def button_attrs(context: Context) -> dict[str, str]:
        """Navigate to the resolved URL without appending the source dataview filters."""
        from bloomerp.actions.builtins import navigation_action_attrs
        from bloomerp.tokens import request_context_attributes

        attrs = navigation_action_attrs(url_resolver(context), "main", "", "md")
        if request_token is not None and context.request.user.is_authenticated:
            token = request_token(context) if callable(request_token) else request_token
            if token is not None:
                attrs.update(request_context_attributes(context.request, token))
        return attrs

    return definition_class(
        id=id, label=label, icon=icon, shortcut=shortcut, methods=("GET",),
        get_button_attrs=button_attrs, get_query_params=lambda _: {},
        **({"is_visible": is_visible} if is_visible is not None else {}),
        **({"models": models} if models is not None else {}),
    )


def file_picker_action_factory[Context: (ObjectActionContext, DataviewActionContext)](
    id: str,
    action_type: Literal["dataview", "object"],
    handler: Callable[[Context, File], HttpResponse | None],
    allow_multiple: bool = False,
    is_visible: Callable[[Context], bool] | None = None,
    label: str | None = None,
    icon: str | None = None,
    shortcut: str | None = None,
    success_message: str | None = None,
    models: ModelSelector = "__all__",
) -> ObjectActionDefinition | DataviewActionDefinition:
    """Open the native file picker and submit its selection to the registered action.

    The handler receives one uploaded file at a time, in selection order. The
    last non-None response is shown in the main panel. If all calls return None,
    show the configured success message or the standard action notice. When both
    the label and icon are omitted, display a default picker label.

    <!--START_BLOOMERP_EXAMPLE title="Inspect an uploaded file" kind="usage"-->
    ```python
    from django.core.files import File
    from django.http import HttpResponse

    from bloomerp.actions import DATAVIEW_ACTION_REGISTRY, file_picker_action_factory
    from bloomerp.actions.definition import DataviewActionContext


    def show_file_size(_context: DataviewActionContext, file: File) -> HttpResponse:
        '''Display the size of the selected file.'''
        return HttpResponse(f"Uploaded {file.size} bytes", content_type="text/plain")


    inspect_file = file_picker_action_factory(
        id="inspect-file", action_type="dataview", label="Inspect file", handler=show_file_size,
    )
    DATAVIEW_ACTION_REGISTRY.register(inspect_file.id, inspect_file)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """
    definition_class = DataviewActionDefinition if action_type == "dataview" else ObjectActionDefinition
    if label is None and icon is None:
        label = gettext_noop("Choose files") if allow_multiple else gettext_noop("Choose file")

    def button_attrs(context: Context) -> dict[str, str]:
        """Open the picker on click and send a multipart POST only after a selection."""
        from bloomerp.tokens import request_token_headers, request_token_id

        attrs = {
            "hx-target": "#main-content",
            "hx-push-url": "false",
            "hx-encoding": "multipart/form-data",
            "hx-trigger": "bloomerp:files-selected",
            "hx-on:click": (
                "const picker = document.createElement('input');"
                "picker.type = 'file';"
                f"picker.multiple = {'true' if allow_multiple else 'false'};"
                "picker.addEventListener('change', () => {"
                "    if (picker.files.length) {"
                "        this.dispatchEvent(new CustomEvent('bloomerp:files-selected', {detail: picker.files}));"
                "    }"
                "}, {once: true});"
                "picker.click();"
            ),
            "hx-on::config-request": (
                "const selection = event.detail.triggeringEvent;"
                "if (selection?.type !== 'bloomerp:files-selected') return;"
                "for (const file of selection.detail) event.detail.formData.append('file', file);"
            ),
        }
        if context_id := request_token_id(context.request):
            attrs["hx-headers"] = request_token_headers(context_id)
        return attrs

    def execute(context: Context) -> HttpResponse:
        """Validate file counts and handle the batch before returning its response."""
        from django.utils.html import conditional_escape

        from bloomerp.utils.requests import render_message

        files = context.request.FILES.getlist("file")
        if not files:
            return HttpResponse(gettext("Select a file to upload."), status=400)
        if len(files) > 1 and not allow_multiple:
            return HttpResponse(gettext("Select only one file."), status=400)

        response = None
        try:
            with transaction.atomic():
                for file in files:
                    result = handler(context, file)
                    if result is not None:
                        response = result
        except ValidationError as error:
            notice = render_message(context.request, conditional_escape(" ".join(error.messages)), "error")
        else:
            if response is not None:
                return response
            message = gettext(success_message or "Action executed successfully")
            notice = render_message(context.request, conditional_escape(message), "success")
        notice["HX-Retarget"] = "#object-actions-target"
        return notice

    return definition_class(
        id=id, label=label, icon=icon, shortcut=shortcut, methods=("POST",),
        get_button_attrs=button_attrs, execute=execute, success_message=success_message,
        **({"is_visible": is_visible} if is_visible is not None else {}),
        **({"models": models} if models is not None else {}),
    )
