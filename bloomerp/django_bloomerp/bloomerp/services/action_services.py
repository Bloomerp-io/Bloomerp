"""Resolve and render object and dataview actions."""

import json
import logging
from collections.abc import Callable, Iterator, Sequence
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit, urlunsplit

from django.core.exceptions import PermissionDenied
from django.db.models import Model
from django.forms.utils import flatatt
from django.http import (
    Http404, HttpRequest, HttpResponse, HttpResponseNotAllowed, QueryDict, StreamingHttpResponse,
)
from django.middleware.csrf import get_token
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import conditional_escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.utils.translation import gettext
from django_htmx.http import trigger_client_event

from bloomerp.actions.definition import (
    ActionGroup, DataviewActionContext, DataviewActionDefinition, DataviewActionGroup,
    ObjectActionContext, ObjectActionDefinition, ObjectActionGroup,
)
from bloomerp.actions.registry import (
    DATAVIEW_ACTION_GROUPS, DATAVIEW_ACTION_REGISTRY, get_default_dataview_action_layout,
    OBJECT_ACTION_REGISTRY, get_default_object_action_layout,
)
from bloomerp.models.definition import get_model_config
from bloomerp.utils.callables import resolve_model_selector
from bloomerp.utils.registry import BaseRegistry
from bloomerp.utils.requests import render_message

logger = logging.getLogger(__name__)

ActionContext = ObjectActionContext | DataviewActionContext
ActionDefinition = ObjectActionDefinition | DataviewActionDefinition
ObjectActionEntry = ObjectActionDefinition | ObjectActionGroup
DataviewActionEntry = DataviewActionDefinition | DataviewActionGroup
ActionEntry = ActionDefinition | ActionGroup
HTMX_REQUEST_ATTRIBUTES = ("hx-get", "hx-post", "hx-put", "hx-patch", "hx-delete")
ACTION_DATAVIEW_PREFERENCE_PARAM = "_action_preference"
ACTION_DATAVIEW_SOURCE_PARAM = "_action_dataview"
ACTION_DATAVIEW_RENDER_PARAM = "_action_render_id"


def _restrict_layout(
    layout: Sequence[str | ActionGroup], allowed_ids: set[str] | None,
    *,
    model: type[Model],
    registry: BaseRegistry[ObjectActionDefinition] | BaseRegistry[DataviewActionDefinition],
) -> list[str | ActionGroup]:
    """Limit registered actions by model scope and the optional layout allowlist."""
    entries = []
    for entry in layout:
        if isinstance(entry, str):
            if allowed_ids is None or entry in allowed_ids:
                action = registry.get(entry)
                if action is not None and action.applies_to_model(model):
                    entries.append(entry)
        else:
            group_allowed = allowed_ids is None or entry.id in allowed_ids
            children = _restrict_layout(
                entry.actions,
                None if group_allowed else allowed_ids,
                model=model,
                registry=registry,
            )
            if children:
                entries.append(entry.model_copy(update={"actions": children}))
    return entries


def get_object_actions(
    model: type[Model],
    *,
    surface: Literal["detail", "dataview_item", "inbox"],
    allowed_ids: Sequence[str] | None = None,
    group_all: bool = False,
) -> list[ObjectActionEntry]:
    """Resolve record actions configured for the requested view."""
    settings = None
    if surface == "inbox":
        # Generic actions may assume a detail sidebar or dataview selection.
        layout = [
            key for key, action in OBJECT_ACTION_REGISTRY.items()
            if resolve_model_selector(action.models) != "__all__"
        ]
    else:
        config = get_model_config(model)
        if config:
            settings = config.detail_view_settings if surface == "detail" else config.model_view_settings
        layout = settings.get_action_layout() if settings else get_default_object_action_layout()

    layout = _restrict_layout(
        layout, set(allowed_ids) if allowed_ids is not None else None, model=model, registry=OBJECT_ACTION_REGISTRY,
    )
    if group_all and layout:
        if settings is None or settings.actions is None:
            layout = [
                key for entry in layout
                for key in (entry.actions if isinstance(entry, ObjectActionGroup) else [entry])
            ]
        layout = [ObjectActionGroup(id="more-actions", actions=layout)]
    return _resolve_object_actions(layout)


def _resolve_object_actions(layout: Sequence[str | ObjectActionGroup]) -> list[ObjectActionEntry]:
    """Replace record action IDs with their registered definitions."""
    return [
        action for entry in layout
        if (action := OBJECT_ACTION_REGISTRY.get(entry) if isinstance(entry, str) else entry) is not None
    ]


def get_dataview_actions(
    model: type[Model], allowed_ids: Sequence[str] | None = None,
) -> list[DataviewActionEntry]:
    """Resolve the toolbar by model scope and the signed layout's allowlist."""
    config = get_model_config(model)
    settings = config.model_view_settings if config else None
    if settings and settings.dataview_actions is not None:
        layout = [DATAVIEW_ACTION_GROUPS.get(key, key) for key in settings.dataview_actions]
    else:
        layout = get_default_dataview_action_layout(model)
    layout = _restrict_layout(
        layout,
        set(allowed_ids) if allowed_ids is not None else None,
        model=model,
        registry=DATAVIEW_ACTION_REGISTRY,
    )
    return [
        action for entry in layout
        if (action := DATAVIEW_ACTION_REGISTRY.get(entry) if isinstance(entry, str) else entry) is not None
    ]


def _group_actions(group: ObjectActionGroup | DataviewActionGroup) -> list[ActionEntry]:
    """Resolve the children of a toolbar or record-action group."""
    if isinstance(group, ObjectActionGroup):
        return _resolve_object_actions(group.actions)
    return [
        action for key in group.actions
        if (action := DATAVIEW_ACTION_REGISTRY.get(key)) is not None
    ]


def iter_actions(actions: Sequence[ActionEntry]) -> Iterator[ActionDefinition]:
    """Yield registered action definitions in their display order."""
    for action in actions:
        if isinstance(action, ActionGroup):
            yield from iter_actions(_group_actions(action))
        else:
            yield action


def with_dataview_context(
    url: str, context: DataviewActionContext, *, record_action: bool = False,
) -> str:
    """Carry the originating preference and filters to a dataview endpoint."""
    parts = urlsplit(url)
    query = QueryDict(context.querystring, mutable=True)
    if context.preference is not None and context.preference.pk is not None:
        query[ACTION_DATAVIEW_PREFERENCE_PARAM] = context.preference.pk
    if context.render_id:
        query[ACTION_DATAVIEW_RENDER_PARAM] = context.render_id
    if record_action:
        query[ACTION_DATAVIEW_SOURCE_PARAM] = context.content_type.pk
    return urlunsplit(parts._replace(query=query.urlencode()))


def object_action_url(context: ObjectActionContext, action_id: str) -> str:
    """Keep buttons, downloads and form submissions on the originating access path."""
    if context.inbox_level:
        return reverse("components_execute_inbox_action", kwargs={
            "level": context.inbox_level, "item_id": context.object.pk, "action_key": action_id,
        })
    url = reverse("components_objects_actions", kwargs={
        "content_type_id": context.content_type.pk, "object_id": context.object.pk, "action_id": action_id,
    })
    return with_dataview_context(url, context.dataview, record_action=True) if context.dataview else url


def render_action_success(
    request: HttpRequest,
    action: ActionDefinition,
    *,
    content_type_id: int,
    object_id: str | None = None,
) -> HttpResponse:
    """Show the success notice and apply the configured refresh in the originating DataView."""
    response = render_message(
        request, gettext(action.success_message or "Action executed successfully"), "success",
    )
    detail: dict[str, int | str | bool] = {"contentTypeId": content_type_id, "originOnly": True}
    if action.refresh_on_success == "item" and object_id is not None:
        detail["objectId"] = object_id
        trigger_client_event(response, "bloomerp:dataview-record-refresh", detail, after="swap")
    elif action.refresh_on_success == "dataview":
        trigger_client_event(response, "bloomerp:dataview-refresh", detail, after="swap")
    return response


def action_is_visible(action: ActionDefinition, context: ActionContext) -> bool:
    """Check model scope and evaluate visibility for the current request."""
    try:
        if not action.applies_to_model(context.model):
            return False
        return action.is_visible(context)
    except PermissionDenied:
        return False
    except Exception:
        logger.exception("Visibility check failed for action %s", action.id)
        return False


def find_executable_action(
    actions: Sequence[ActionEntry], action_id: str,
) -> ActionDefinition | None:
    """Find a registered executable action within the configured layout."""
    return next(
        (action for action in iter_actions(actions) if action.id == action_id and action.execute is not None),
        None,
    )


def execute_object_action(
    context: ObjectActionContext, actions: Sequence[ObjectActionEntry], action_id: str,
) -> HttpResponse | StreamingHttpResponse:
    """Enforce the layout, visibility and HTTP method for an already scoped record."""
    action = find_executable_action(actions, action_id)
    if not isinstance(action, ObjectActionDefinition) or action.execute is None:
        raise Http404("Action not found")
    methods = action.get_allowed_methods()
    if context.request.method not in methods:
        return HttpResponseNotAllowed(methods)
    if not action_is_visible(action, context):
        return HttpResponse(status=403)
    object_id = str(context.object.pk)
    response = action.execute(context)
    if response is not None:
        return response
    return render_action_success(
        context.request, action, content_type_id=context.content_type.pk, object_id=object_id,
    )


def _button_attrs(
    action: ActionDefinition,
    context: ActionContext,
    execution_url: Callable[[str], str],
    *,
    menu_item: bool,
    selection_only: bool = False,
) -> dict[str, Any] | None:
    """Build the action's attributes with sizing for its surface and menu placement."""
    if menu_item:
        attrs = {
            "class": (
                "flex w-full items-center gap-2 px-4 py-2 text-left text-sm "
                "text-gray-700 hover:bg-gray-100 focus:bg-gray-100"
            ),
            "role": "menuitem",
            "@click": "$dispatch('dropdown-close')",
        }
    elif isinstance(context, DataviewActionContext):
        attrs = {
            "class": "btn btn-xs btn-ghost" if selection_only
            else "btn btn-sm btn-secondary w-full justify-center sm:w-auto",
        }
    elif context.surface == "dataview_item":
        attrs = {"class": f"btn btn-{context.button_size} btn-ghost"}
    else:
        attrs = {"class": f"btn btn-{context.button_size} btn-secondary"}

    attrs.update({"type": "button", **action.get_button_attrs(context)})
    if isinstance(context, ObjectActionContext):
        attrs["data-object-action-id"] = action.id
        attrs["data-no-row-click"] = ""
    if not action.label:
        attrs.setdefault("aria-label", action.id.replace("_", " ").replace("-", " "))

    request_attr = "href" if "href" in attrs else next(
        (key for key in HTMX_REQUEST_ATTRIBUTES if key in attrs), None,
    )
    registered_handler = request_attr is None
    if request_attr is None:
        if action.execute is None:
            return attrs
        url = execution_url(action.id)
        request_attr = f"hx-{action.get_allowed_methods()[0].lower()}"
        attrs[request_attr] = url

    url = attrs[request_attr]
    if not isinstance(url, str) or not url:
        return None if request_attr == "href" else attrs
    explicit_params = {}
    if action.get_query_params is not None:
        params = action.get_query_params(context)
        explicit_params = dict(params.lists() if isinstance(params, QueryDict) else params)
        if registered_handler:
            for key in (ACTION_DATAVIEW_PREFERENCE_PARAM, ACTION_DATAVIEW_RENDER_PARAM, ACTION_DATAVIEW_SOURCE_PARAM):
                explicit_params.pop(key, None)
        if explicit_params:
            parts = urlsplit(url)
            query = QueryDict(parts.query, mutable=True)
            for key in explicit_params:
                query.pop(key, None)
            query.update(QueryDict(urlencode(explicit_params, doseq=True)))
            url = attrs[request_attr] = parts._replace(query=query.urlencode()).geturl()
    if request_attr == "href":
        attrs.pop("type", None)
        return attrs
    if isinstance(action, DataviewActionDefinition):
        if registered_handler or action.get_query_params is None:
            attrs["data-dataview-action"] = "true"
            if explicit_params:
                attrs["data-dataview-action-query-params"] = json.dumps(list(explicit_params))
        elif action.requires_selection:
            attrs["data-dataview-action"] = "selection"
    request = context.request
    default_target = (
        "#data-view-data-section"
        if isinstance(context, DataviewActionContext) and (
            not action.refresh_on_success or action.execute is None
        )
        else "#object-actions-target"
    )
    if isinstance(context, ObjectActionContext) and context.inbox_level:
        default_target = "#inbox-message-target"
    attrs.setdefault("hx-target", default_target)
    attrs.setdefault("hx-swap", "innerHTML")
    if request_attr != "hx-get" and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        attrs.setdefault("hx-vals", json.dumps({"csrfmiddlewaretoken": get_token(request)}))
    return attrs


def render_action(
    action: ActionEntry,
    context: ActionContext,
    template_context: dict[str, Any],
    execution_url: Callable[[str], str],
    *,
    menu_item: bool = False,
    selection_only: bool | None = None,
) -> str:
    """Render a registered action or a non-empty dropdown in its placement."""
    values = {**template_context, "action": action, "action_context": context, "menu_item": menu_item}
    if isinstance(action, ActionGroup):
        items = [
            mark_safe(markup)
            for child in _group_actions(action)
            if (markup := render_action(
                child, context, template_context, execution_url,
                menu_item=True, selection_only=selection_only,
            )).strip()
        ]
        if not items:
            return ""
        label = conditional_escape(gettext(action.label)) if action.label else ""
        values.update({
            "items": items,
            "submenu": menu_item,
            "dataview_group": isinstance(action, DataviewActionGroup),
            "selection_only": selection_only,
            "group_button_size": context.button_size if isinstance(context, ObjectActionContext) else (
                "xs" if selection_only else "sm"
            ),
            "group_label": label,
            "group_name": label or gettext("More actions"),
            "group_icon": action.icon or ("fa-solid fa-ellipsis" if not action.label else ""),
        })
        return render_to_string("components/objects/actions/group.html", values, request=context.request)

    if isinstance(action, DataviewActionDefinition):
        if selection_only is not None and action.requires_selection != selection_only:
            return ""
    if not action_is_visible(action, context):
        return ""
    if action.render is not None:
        return action.render(context, values)
    attrs = _button_attrs(
        action, context, execution_url,
        menu_item=menu_item, selection_only=selection_only is True,
    )
    if attrs is None:
        return ""
    values["action_tag"] = "a" if "href" in attrs else "button"
    values["button_attributes"] = flatatt(attrs)
    return render_to_string("components/objects/actions/button.html", values, request=context.request)
