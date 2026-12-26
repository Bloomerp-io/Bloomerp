import json
import uuid
from typing import Any

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db.models import Model, Q, QuerySet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBadRequest, QueryDict
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.generic import TemplateView
from pydantic import ValidationError as PydanticValidationError

from bloomerp.actions.builtins.dataview.add import can_create_dataview_object
from bloomerp.actions.builtins.object.details import CONTACT_ACTION
from bloomerp.actions.definition import DataviewActionContext, DataviewActionDefinition
from bloomerp.dataviews.definition import (
    DATAVIEW_PAGE_PARAM,
    BaseDataview,
    DataviewPagination,
    DataviewState,
)
from bloomerp.dataviews.registry import DATAVIEW_REGISTRY
from bloomerp.filters.compiler import clean_lookup_value
from bloomerp.filters.manager import ModelFilterManager
from bloomerp.filters.parser import NON_FILTER_PARAMETERS, deserialize_filters, parse_filters, serialize_filters
from bloomerp.filters.resolver import FilterFieldResolver, resolve_lookup
from bloomerp.models import ApplicationField
from bloomerp.models.definition import get_model_config
from bloomerp.models.users.user_list_view_preference import UserListViewPreference
from bloomerp.permissions.definition import BloomerpPermission
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.router import router
from bloomerp.services.action_services import (
    ACTION_DATAVIEW_PREFERENCE_PARAM,
    ACTION_DATAVIEW_RENDER_PARAM,
    ACTION_DATAVIEW_SOURCE_PARAM,
    get_dataview_actions,
    get_object_actions,
    iter_actions,
    render_action,
    with_dataview_context,
)
from bloomerp.services.object_contact_services import (
    get_object_contact_access,
)
from bloomerp.services.preference_services import PreferenceManager
from bloomerp.services.search_services import string_search_on_queryset
from bloomerp.services.user_services import get_data_view_fields
from bloomerp.tokens import (
    REQUEST_TOKEN_HEADER,
    REQUEST_TOKEN_QUERY_KEYS,
    DataviewToken,
    RequestToken,
    get_token,
    issue_token,
    request_query_params,
    request_token_headers,
    request_token_id,
)
from bloomerp.utils.models import get_model_and_content_type_or_404
from bloomerp.views.mixins.htmx_mixin import HtmxMixin

# -----------------------------------
# Filter helpers
# -----------------------------------
DATAVIEW_RENDER_HEADER = "X-Bloomerp-Dataview-Render"
SHELL_RESERVED_QUERY_KEYS = REQUEST_TOKEN_QUERY_KEYS | {
    "q",
    "selected_ids",
    "page",
    "_component_id",
    DATAVIEW_PAGE_PARAM,
    ACTION_DATAVIEW_PREFERENCE_PARAM,
    ACTION_DATAVIEW_RENDER_PARAM,
    ACTION_DATAVIEW_SOURCE_PARAM,
}

class _DataviewPage(HtmxMixin, TemplateView):
    """Give a standalone Data View the standard Bloomerp page chrome."""

    template_name = "components/objects/dataview.html"

    def get_context_data(self, *, model_label: str, **kwargs: Any) -> dict[str, Any]:
        """Use the displayed model's name in the page breadcrumb."""
        context = super().get_context_data(**kwargs)
        context["route_title"] = model_label
        context["breadcrumbs"][-1]["text"] = model_label
        return context


def resolve_dataview_preference(
    request: HttpRequest,
    content_type_id: int,
    preference_id: int,
) -> UserListViewPreference:
    """Resolve the effective layout for a saved preference available to the viewer."""
    available = (
        PreferenceManager(request.user).get_available(
            UserListViewPreference, {"content_type_id": content_type_id},
        )
        .filter(Q(pk=preference_id) | Q(source_object_id=preference_id))
        .first()
    )
    if available is not None:
        return available.effective_preference
    raise Http404("Dataview preference not found")


def get_context_dataview_token(request: HttpRequest, content_type_id: int) -> DataviewToken | None:
    """Resolve this model's layout grant from the active request context."""
    context = get_token(request)
    if context is None:
        return None
    model, _content_type = get_model_and_content_type_or_404(content_type_id)
    return context.dataviews.get(model)


def build_execution_dataview_state(
    request: HttpRequest,
    content_type_id: int,
) -> DataviewState | HttpResponse:
    """Rebuild the originating dataview and its permissions for an action request."""
    preference = None
    raw_id = request.GET.get(ACTION_DATAVIEW_PREFERENCE_PARAM)
    if raw_id is not None and get_context_dataview_token(request, content_type_id) is None:
        try:
            preference_id = int(raw_id)
        except ValueError as error:
            raise Http404("Invalid dataview preference") from error
        preference = resolve_dataview_preference(request, content_type_id, preference_id)
    return _build_dataview_state(request, content_type_id, preference, calculate_count=False)


def _screen_optional_structured_values(
    query: QueryDict, *, model: type[Model],
) -> QueryDict:
    """Discard invalid input values only from optional, already authorized UI filters.

    Unknown fields/lookups, malformed JSON and required/default/action scopes
    remain strict. Preserve explicit empty groups and the remaining AND/OR logic.
    """
    screened = query.copy()
    resolver = FilterFieldResolver.for_model(model)
    accepted: list[str] = []
    for value in query.getlist("filter"):
        groups = []
        for group in deserialize_filters(value):
            if not group.conditions:
                groups.append(group)
                continue
            conditions = []
            for condition in group.conditions:
                field, target = resolver.resolve(condition.field_path)
                lookup = resolve_lookup(field, target, condition.lookup_id)
                if lookup.nested or lookup.get_q_factory() is None:
                    raise ValidationError("Invalid terminal lookup")
                try:
                    clean_lookup_value(field, lookup, condition.value)
                except ValidationError:
                    continue
                conditions.append(condition)
            if conditions:
                groups.append(group.model_copy(update={"conditions": conditions}))
        if groups:
            accepted.append(serialize_filters(groups))
    if accepted:
        screened.setlist("filter", accepted)
    else:
        screened.pop("filter", None)
    return screened


def _dataview_query_params(request: HttpRequest, state: DataviewState) -> QueryDict:
    """Use normalized editable filters in links after discarding invalid values."""
    query = request_query_params(request)
    raw = [group for value in query.getlist("filter") for group in deserialize_filters(value)]
    if raw != state.request_filters[:len(raw)]:
        for key in state.shorthand_filter_keys:
            query.pop(key, None)
        query.pop("filter", None)
        if state.request_filters:
            query["filter"] = serialize_filters(state.request_filters)
    return query


def _build_dataview_state(
    request: HttpRequest,
    content_type_id: int,
    preference: UserListViewPreference | None = None,
    *,
    calculate_count: bool = True,
    renderer_action: str | None = None,
) -> DataviewState | HttpResponse:
    """Builds the dataview query state

    Args:
        request (HttpRequest): the request object
        content_type_id (int): the content type id
        preference: An explicit available preference, or the user's selected preference.
        calculate_count: Calculate the filtered total when the renderer needs it.
        renderer_action: Let the selected renderer decide whether its operation needs a total.

    Returns:
        DataviewState | HttpResponse: The prepared state or an error response.
    """
    # Get the query
    query = request.GET.get('q')
    
    # Get the model and content type
    Model, content_type = get_model_and_content_type_or_404(content_type_id)

    context_token = get_token(request)
    optional_request_filters = (
        context_token is None and preference is None and calculate_count and renderer_action is None
    )
    token = context_token.dataviews.get(Model) if context_token else None
    layout = None
    if token is not None:
        layout = token.dataview
        if layout is not None:
            if layout.view_type in {"kanban", "gantt"}:
                return HttpResponse("This renderer requires a saved preference.", status=400)
            preference = _preference_from_layout(content_type, layout)
        elif token.preference_id is not None:
            # A verified embedding can reference a layout shared through a workspace.
            preference = get_object_or_404(
                UserListViewPreference, pk=token.preference_id, content_type=content_type,
            ).effective_preference

    manager = UserPolicyManager(request.user)
    queryset = manager.get_queryset(Model, BloomerpPermission.VIEW)
    if layout is not None and (config := get_model_config(Model)) and config.model_view_settings:
        scope = config.model_view_settings.embedded_queryset_scope
        if scope is not None:
            queryset = scope(request, queryset, layout.component_args)
    
    # Get preference and options
    if preference is None:
        preference = PreferenceManager(request.user).get_or_create_selected(
            UserListViewPreference,
            {"content_type_id": content_type.id},
        )
    elif preference.content_type_id != content_type.id:
        return HttpResponse("Invalid list view preference", status=400)
    dataview_options = layout if layout is not None else _get_dataview_options(preference)
    dataview_fields = get_data_view_fields(preference, user=request.user)
    avatar_field, dataview_render_fields = _split_avatar_field(dataview_fields)

    # String search if 
    if query:
        queryset = string_search_on_queryset(queryset, query)

    definition = DATAVIEW_REGISTRY.get(preference.view_type)
    if definition is None:
        return HttpResponse("Invalid view type", status=400)

    reserved_query_keys = (
        SHELL_RESERVED_QUERY_KEYS
        | set().union(*(
            entry.renderer_cls.get_reserved_query_params()
            for entry in DATAVIEW_REGISTRY.values()
        ))
    )
    filter_querydict = request_query_params(request)
    for key in reserved_query_keys:
        filter_querydict.pop(key, None)
    for key in list(filter_querydict.keys()):
        if key.startswith("_arg_"):
            filter_querydict.pop(key, None)
    filter_manager = ModelFilterManager(Model)
    ignored_filter_keys: tuple[str, ...] = ()
    if optional_request_filters:
        filter_querydict, ignored_filter_keys = filter_manager.screen_optional_shorthand(
            filter_querydict, queryset, lambda groups: manager.validate_filters(Model, groups),
        )
    request_filter_query = filter_querydict.copy()
    if layout is None:
        filter_querydict = preference.apply_default_filters(filter_querydict)
    else:
        for key, value in layout.default_filters.items():
            filter_querydict.setlist(
                key, filter_querydict.getlist(key) + (value if isinstance(value, list) else [value])
            )
    
    try:
        filters = parse_filters(filter_querydict, model=Model)
        manager.validate_filters(Model, filters)
        queryset = filter_manager.apply(filters, queryset)
        request_filters = parse_filters(request_filter_query, model=Model)
    except ValidationError as error:
        if not optional_request_filters or "filter" not in request_filter_query:
            return HttpResponseBadRequest(" ".join(error.messages))
        try:
            screened = _screen_optional_structured_values(request_filter_query, model=Model)
            if screened == request_filter_query:
                return HttpResponseBadRequest(" ".join(error.messages))
            request_filter_query = screened
            request_filters = parse_filters(request_filter_query, model=Model)
            filters = parse_filters(preference.apply_default_filters(screened.copy()), model=Model)
            manager.validate_filters(Model, filters)
            queryset = filter_manager.apply(filters, queryset)
        except ValidationError as screened_error:
            return HttpResponseBadRequest(" ".join(screened_error.messages))
    
    queryset = _select_related_rendered_relations(
        queryset,
        dataview_render_fields + ([avatar_field] if avatar_field else []),
    )
    
    queryset, renderer_context = definition.renderer_cls.apply_sorting(
        queryset,
        request,
        dataview_fields,
        dataview_options,
    )

    if renderer_action is not None:
        calculate_count = definition.renderer_cls.action_requires_count(renderer_action)
    count = queryset.count() if calculate_count else 0
    object_actions = get_object_actions(
        Model, surface="dataview_item", group_all=definition.id == "calendar",
        allowed_ids=token.object_actions if token is not None else None,
    )
    permission_fields = dataview_render_fields + ([avatar_field] if avatar_field else [])
    if any(action is CONTACT_ACTION for action in iter_actions(object_actions)):
        permission_fields.extend(get_object_contact_access(request).fields_for(Model))
    queryset = manager.annotate_field_permissions(
        queryset,
        permission_fields,
        BloomerpPermission.VIEW,
    )

    return DataviewState(
        request=request,
        content_type=content_type,
        model=Model,
        preference=preference,
        options=dataview_options,
        fields=dataview_fields,
        render_fields=dataview_render_fields,
        avatar_field=avatar_field,
        queryset=queryset,
        object_actions=object_actions,
        layout_actions=token.dataview_actions if token is not None else None,
        create_url=token.create_url if token is not None else None,
        hide_filters=token.hide_filters if token is not None else False,
        query=query,
        context=renderer_context,
        count=count,
        filters=filters,
        request_filters=request_filters,
        shorthand_filter_keys=tuple(
            key for key in request_filter_query if key != "filter" and key not in NON_FILTER_PARAMETERS
        ) + ignored_filter_keys,
    )


def _preference_from_layout(content_type: ContentType, layout: BaseDataview) -> UserListViewPreference:
    """Adapt a fixed layout for existing renderers without saving a user preference."""
    field_ids = dict(
        ApplicationField.objects.filter(
            content_type=content_type, field__in=layout.display_fields,
        ).values_list("field", "pk")
    )
    return UserListViewPreference(
        content_type=content_type,
        name=layout.name,
        view_type=layout.view_type,
        view_mode=layout.view_mode,
        display_fields={layout.view_type: [field_ids[name] for name in layout.display_fields if name in field_ids]},
    )


def _split_avatar_field(dataview_fields) -> tuple[ApplicationField | None, list[ApplicationField]]:
    avatar_field = None
    fields = []

    for field in dataview_fields.visible_fields:
        if field.field == "avatar":
            avatar_field = field
            continue
        fields.append(field)

    return avatar_field, fields


def _select_related_rendered_relations(
    queryset: QuerySet,
    application_fields: list[ApplicationField],
) -> QuerySet:
    """Eager-load direct relations required to render the current DataView page."""
    relation_names = []
    for application_field in application_fields:
        try:
            model_field = queryset.model._meta.get_field(application_field.field)
        except FieldDoesNotExist:
            continue

        if (
            getattr(model_field, "concrete", False)
            and (model_field.many_to_one or model_field.one_to_one)
        ):
            relation_names.append(model_field.name)

    if not relation_names:
        return queryset

    return queryset.select_related(*dict.fromkeys(relation_names))


def _get_component_args(request:HttpRequest) -> dict[str, str]:
    """Returns the component args

    Args:
        request (HttpRequest): the request object

    Returns:
        dict[str, str]: the parsed arguments
    """
    args = {}
    for arg, value in request.GET.items():
        if arg.startswith("_arg_"):
            cleaned_arg = arg[5:].lower().replace("_","-")
            args[cleaned_arg] = value
    
    return args


def _get_dataview_options_initial(preference: UserListViewPreference, view_type: str) -> dict:
    definition = DATAVIEW_REGISTRY.get(view_type)
    if definition is None:
        return {}

    dataview_options = _get_dataview_options(preference, view_type)
    if dataview_options is None:
        return {}
    return dataview_options.dump_options()


def _get_dataview_options(
    preference: UserListViewPreference, view_type: str | None = None
) -> BaseDataview | None:
    """Returns the data view options for a specific preference type
    """
    view_type = view_type or preference.view_type
    definition = DATAVIEW_REGISTRY.get(view_type)
    if definition is None:
        return None

    raw_options = (preference.options or {}).get(view_type, {})
    options_model = definition.config_cls
    try:
        options = options_model.model_validate(raw_options or {})
        if view_type == preference.view_type and preference.view_mode not in {"normal", "split", "drawer"}:
            preference.view_mode = options.view_mode
        return options
    except PydanticValidationError:
        try:
            return options_model.model_validate({})
        except PydanticValidationError:
            # Some views require configuration before they can produce an
            # options model. Keep the state unconfigured so its form can be
            # rendered and collect those required values.
            return None


def _get_dataview_options_form(
    state: DataviewState,
) -> forms.Form | None:
    """Build the options form using preferences for the selected dataview ID."""
    definition = DATAVIEW_REGISTRY.get(state.preference.view_type)
    if definition is None or not definition.config_cls.option_field_names():
        return None

    form_cls = definition.config_cls.form_factory(state)
    return form_cls(
        initial=_get_dataview_options_initial(state.preference, definition.id)
    )


def _render_dataview_body(
    state: DataviewState,
    pagination: DataviewPagination,
    context: dict,
) -> str:
    definition = DATAVIEW_REGISTRY.get(state.preference.view_type)
    if definition is None:
        return ""

    state.context = context
    return definition.renderer_cls(state).render(pagination)


def build_dataview_action_context(
    request: HttpRequest,
    state: DataviewState,
    *,
    render_id: str | None = None,
) -> DataviewActionContext:
    """Expose the active filters and accessible selection for Dataview actions."""
    values = request.POST if request.method == "POST" else request.GET
    selected_ids = values.getlist("selected_ids")
    try:
        normalized_ids = [state.model._meta.pk.to_python(value) for value in selected_ids]
    except (ValidationError, ValueError, TypeError):
        normalized_ids = []
    accessible_ids = {
        str(value) for value in state.queryset.filter(pk__in=normalized_ids).values_list("pk", flat=True)
    } if normalized_ids else set()
    query = _dataview_query_params(request, state)
    for key in (ACTION_DATAVIEW_PREFERENCE_PARAM, ACTION_DATAVIEW_RENDER_PARAM, ACTION_DATAVIEW_SOURCE_PARAM):
        query.pop(key, None)
    return DataviewActionContext(
        request=request,
        model=state.model,
        content_type=state.content_type,
        preference=state.preference,
        queryset=state.queryset,
        querystring=query.urlencode(),
        filters=state.filters or [],
        selected_ids=list(dict.fromkeys(str(value) for value in normalized_ids if str(value) in accessible_ids)),
        component_args=getattr(state.options, "component_args", {}),
        render_id=render_id or request.GET.get(ACTION_DATAVIEW_RENDER_PARAM),
        create_url=state.create_url,
    )


def _render_dataview_actions(
    action_context: DataviewActionContext,
    context: dict[str, Any],
    action_ids: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Render toolbar and selection controls with the same layout and visibility rules."""
    toolbar_actions: list[str] = []
    selection_actions: list[str] = []

    def execution_url(action_id: str) -> str:
        """Build a server-action URL scoped to this toolbar's dataview."""
        url = reverse(
            "components_dataview_action",
            kwargs={"content_type_id": action_context.content_type.pk, "action_id": action_id},
        )
        return with_dataview_context(url, action_context)

    template_context = {**context, "model": action_context.model}
    for action in get_dataview_actions(action_context.model, action_ids):
        for selection_only, rendered_actions in ((False, toolbar_actions), (True, selection_actions)):
            markup = render_action(
                action, action_context, template_context, execution_url,
                selection_only=selection_only,
            )
            if not markup:
                continue
            if selection_only or not (isinstance(action, DataviewActionDefinition) and action.render is not None):
                markup = render_to_string(
                    "components/objects/dataview_actions/action.html",
                    {
                        "action": action,
                        "action_markup": mark_safe(markup),
                        "selection_only": selection_only,
                    },
                    request=action_context.request,
                )
            rendered_actions.append(markup)

    return toolbar_actions, selection_actions
    


@router.register(
    path="components/dataview/<int:content_type_id>/",
    name="components_dataview",
)
def dataview(
    request: HttpRequest,
    content_type_id: int,
    preference: UserListViewPreference | None = None,
    *,
    actions: list[str] | None = None,
) -> HttpResponse:
    """Render a permission-filtered Dataview in its request context.

    A dataview can be of type:
        - table
        - kanban
        - card
        - ...

    Args:
        request (HttpRequest): request object
        content_type_id (int): content type id
        preference (UserListViewPreference | None, optional): Injected preference object. Defaults to None.
        actions (list[str] | None, optional): IDs of the actions to render. When
            omitted, all actions configured for the model are rendered.

    Returns:
        HttpResponse: The response
    """
    preference_was_explicit = preference is not None
    state = _build_dataview_state(request, content_type_id, preference)
    if isinstance(state, HttpResponse):
        return state

    context_id = request_token_id(request)
    restrict_actions = actions is not None and state.layout_actions is None
    if (
        (preference_was_explicit or restrict_actions)
        and request.user.is_authenticated
        and getattr(getattr(request, "session", None), "session_key", None)
    ):
        token = get_token(request) or RequestToken()
        layout = token.dataviews.get(state.model)
        if restrict_actions and layout is not None:
            layout = layout.model_copy(update={"dataview_actions": actions})
        elif layout is None and state.preference.pk is not None:
            layout = DataviewToken(preference_id=state.preference.pk, dataview_actions=actions)
        else:
            layout = None
        if layout is not None:
            token = token.model_copy(update={
                "dataviews": {**token.dataviews, state.model: layout},
            })
            context_id = issue_token(token, request)

    definition = DATAVIEW_REGISTRY.get(state.preference.view_type)
    if definition is None:
        return HttpResponse("Invalid view type", status=400)

    pagination = definition.renderer_cls.paginate_queryset(
        state.queryset,
        state.preference,
        request,
        state.options,
    )
    
    normalized_query = _dataview_query_params(request, state)
    page_querystring = normalized_query.copy()
    page_querystring.pop('page', None)
    search_querystring = normalized_query.copy()
    search_querystring.pop('page', None)
    search_querystring.pop('q', None)
    create_querystring = normalized_query.copy()
    create_querystring.pop('page', None)
    create_querystring.pop('q', None)
    create_querystring.pop(DATAVIEW_PAGE_PARAM, None)
    for key in definition.renderer_cls.get_reserved_query_params():
        search_querystring.pop(key, None)
        create_querystring.pop(key, None)
    create_component_url = state.create_url
    htmx_target = (
        getattr(getattr(request, "htmx", None), "target", None)
        or request.headers.get("HX-Target", "")
    )
    is_data_section_request = str(htmx_target).lstrip("#") == "data-view-data-section"
    # A results-only swap retains the root and its refresh listener.
    render_id = request.headers.get(DATAVIEW_RENDER_HEADER) if is_data_section_request else str(uuid.uuid4())
    dataview_headers = {DATAVIEW_RENDER_HEADER: render_id}
    if context_id:
        dataview_headers[REQUEST_TOKEN_HEADER] = context_id
    action_context = build_dataview_action_context(request, state, render_id=render_id)
    if create_component_url is None and can_create_dataview_object(action_context):
        create_component_url = reverse(
            "components_create_object", kwargs={"content_type_id": state.content_type.pk}
        )
        if create_querystring:
            create_component_url += f"?{create_querystring.urlencode()}"
    standalone = request.GET.get(DATAVIEW_PAGE_PARAM) == "true"
    sync_url = (
        standalone
        or request.headers.get("X-Bloomerp-Sync-Url", "false").lower() == "true"
        or definition.id == "file_browser"
    )
    container_component_id = request.GET.get("_component_id") or getattr(
        state.options, "container_component_id", None,
    )

    dataview_base_url = reverse(
        "components_dataview",
        kwargs={"content_type_id": content_type_id},
    )
    data_view_querystring = normalized_query.urlencode()
    data_view_url = (
        f"{dataview_base_url}?{data_view_querystring}"
        if data_view_querystring
        else dataview_base_url
    )
    context = {
        'content_type_id': content_type_id,
        'queryset': pagination.queryset,
        'page_obj': pagination.page_obj,
        'fields': state.fields,
        'dataview_render_fields': state.render_fields,
        'avatar_field': state.avatar_field,
        'preference': state.preference,
        'filter_host': state.preference if state.preference.pk is not None else None,
        'render_id': render_id,
        'record_based': definition.record_based,
        'search_query': state.query or '',
        'search_querystring': search_querystring.urlencode(),
        'create_querystring': create_querystring.urlencode(),
        'create_component_url': create_component_url,
        'sync_url': sync_url,
        'page_querystring': page_querystring.urlencode(),
        'pagination_pages': pagination.pagination_pages or [],
        'show_global_pagination': pagination.show_global_pagination,
        'container_component_id': container_component_id,
        'item_click_action_id': getattr(state.options, "item_click_action_id", None),
        'component_args': {
            **_get_component_args(request),
            **{key.replace("_", "-"): value for key, value in action_context.component_args.items()},
        },
        'object_actions' : state.object_actions,
        'view_types' : [vt for vt in DATAVIEW_REGISTRY.values() if vt.available_for_model(state.model)],
        'dataview_options_form': _get_dataview_options_form(
            state,
        ),
        'dataview_base_url': dataview_base_url,
        'data_view_url': data_view_url,
        'normalized_filter_url': (
            data_view_url if normalized_query != request_query_params(request) else None
        ),
        'dataview_request_context_id': context_id,
        'dataview_headers': json.dumps(dataview_headers),
        'request_context_headers': request_token_headers(context_id) if context_id else None,
        'renderer_operation_querystring': data_view_querystring,
        'initial_filters': serialize_filters(state.request_filters),
        'shorthand_filter_keys': json.dumps(state.shorthand_filter_keys),
        'hide_filters': (
            state.hide_filters or request.GET.get('_arg_hide_filters', '').lower() == 'true'
        ),
        'count' : state.count,
        'is_data_section_request': is_data_section_request,
        'filters' : state.filters
    }
    context.update(state.context)
    context["dataview_action_context"] = action_context
    if not is_data_section_request:
        toolbar_actions, selection_actions = _render_dataview_actions(
            action_context,
            context,
            state.layout_actions if state.layout_actions is not None else actions,
        )
        context["rendered_dataview_actions"] = toolbar_actions
        context["rendered_selection_actions"] = selection_actions
    context["rendered_dataview"] = _render_dataview_body(state, pagination, context)

    if standalone and (
        not request.htmx or request.htmx.history_restore_request or htmx_target == "main-content"
    ):
        return _DataviewPage.as_view()(
            request, model_label=str(state.model._meta.verbose_name_plural).title(), **context,
        )
    return render(request, 'components/objects/dataview.html', context)
