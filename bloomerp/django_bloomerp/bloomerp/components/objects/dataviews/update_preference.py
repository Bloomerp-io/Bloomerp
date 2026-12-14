from django.contrib.contenttypes.models import ContentType
from django.http import HttpRequest, HttpResponse, QueryDict
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, render
from pydantic import ValidationError as PydanticValidationError

from bloomerp.components.objects.dataviews.dataview import (
    _build_dataview_state,
    _get_dataview_options_form,
)
from bloomerp.dataviews.definition import DataviewState
from bloomerp.dataviews.registry import DATAVIEW_REGISTRY
from bloomerp.models import ApplicationField
from bloomerp.models.users.user_list_view_preference import UserListViewPreference
from bloomerp.permissions.definition import BloomerpPermission
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.router import router
from bloomerp.services.preference_services import PreferenceManager
from bloomerp.services.user_services import toggle_field_visibility


def _change_data_view_field_visibility(
    request: HttpRequest,
    content_type: ContentType,
    preference: UserListViewPreference,
    post_data,
) -> HttpResponse | None:
    try:
        field_id = int(post_data["toggle_field_id"])
        view_type = post_data.get("toggle_view_type", preference.view_type)
        if DATAVIEW_REGISTRY.get(view_type) is None:
            return HttpResponse("Invalid view type", status=400)

        permission_manager = UserPolicyManager(request.user)
        application_field = ApplicationField.objects.get(id=field_id)

        if not permission_manager.has_field_permission(
            application_field,
            BloomerpPermission.VIEW
        ):
            return HttpResponse("Permission denied", status=403)

        toggle_field_visibility(request.user, content_type, field_id, view_type)
        # toggle_field_visibility loads and saves the selected preference through
        # PreferenceManager. Refresh this request's instance so the response does
        # not render the field button state from one click behind.
        preference.refresh_from_db(fields=["display_fields"])
    except (ValueError, ApplicationField.DoesNotExist) as e:
        return HttpResponse(f"Invalid field: {e}", status=400)

    return None


def _change_data_view_options(
    state: DataviewState,
    post_data: QueryDict,
) -> HttpResponse | None:
    """Validate typed options and return useful errors for invalid mapping rows."""
    preference = state.preference
    view_type = post_data["dataview_options_view_type"]
    if view_type != preference.view_type:
        return HttpResponse("Invalid options view type", status=400)

    definition = DATAVIEW_REGISTRY.get(view_type)
    if definition is None:
        return HttpResponse("Invalid view type", status=400)

    form_cls = definition.config_cls.form_factory(state)
    form = form_cls(post_data)
    if not form.is_valid():
        return HttpResponse(f"Invalid options: {form.errors.as_text()}", status=400)

    options = dict(preference.options or {})
    option_model = definition.config_cls
    try:
        cleaned_options = {
            key: value
            for key, value in form.cleaned_data.items()
            if value != ""
        }
        existing_options = options.get(view_type) or {}
        # Older panels omit these controls. Current panels send an explicit false when unchecked.
        for key in ("show_labels", "lane_width"):
            if key in form.fields and key not in post_data:
                cleaned_options[key] = getattr(state.options, key, option_model.model_fields[key].default)
        for key in ("container_component_id", "dataview_component_id", "item_click_action_id"):
            if key in existing_options:
                cleaned_options[key] = existing_options[key]
        options[view_type] = option_model.model_validate(
            cleaned_options
        ).dump_options()
    except PydanticValidationError as error:
        return HttpResponse(f"Invalid options: {error}", status=400)

    preference.options = options
    preference.save(update_fields=["options"])
    return None


def _change_view_mode(preference: UserListViewPreference, post_data: QueryDict) -> HttpResponse | None:
    """Validate the detail presentation mode, accepting legacy split submissions."""
    mode = post_data.get("view_mode")
    if mode is None:
        mode = "split" if post_data.get("split_view_enabled", "").lower() == "true" else "normal"
    if mode not in UserListViewPreference.ViewMode.values:
        return HttpResponse("Invalid view mode", status=400)
    preference.view_mode = mode
    preference.save(update_fields=["view_mode"])
    return None


def _change_data_view_type(preference: UserListViewPreference, post_data) -> HttpResponse | None:
    view_type = post_data["view_type"]
    
    registered_view_type = DATAVIEW_REGISTRY.get(view_type)
    if registered_view_type is None or not registered_view_type.available_for_model(preference.content_type.model_class()):
        return HttpResponse("Invalid view type", status=400)

    preference.view_type = view_type
    preference.save(update_fields=["view_type"])
    return None


def _render_display_options(
    request: HttpRequest,
    content_type_id: int,
    preference: UserListViewPreference,
) -> HttpResponse:
    state = _build_dataview_state(request, content_type_id, preference)
    if isinstance(state, HttpResponse):
        return state
    return render(
        request,
        "cotton/features/dataviews/display_options.html",
        {
            "content_type_id": content_type_id,
            "container_component_id": request.GET.get("_component_id") or getattr(
                state.options, "container_component_id", None,
            ),
            "view_types": [vt for vt in DATAVIEW_REGISTRY.values()],
            "preference": preference,
            "fields": state.fields,
            "accessible_fields": state.accessible_fields,
            "dataview_options_form": _get_dataview_options_form(state),
            "csrf_token": get_token(request),
        },
    )


def _change_data_view_field_order(state: DataviewState, post_data: QueryDict) -> HttpResponse | None:
    """Save a permutation of the current visible fields without changing visibility or access."""
    view_type = post_data.get("reorder_view_type")
    if view_type != state.preference.view_type:
        return HttpResponse("Invalid reorder view type", status=400)
    try:
        field_ids = [int(value) for value in post_data.getlist("field_order")]
    except ValueError:
        return HttpResponse("Invalid field order", status=400)
    accessible_ids = {field.id for field in state.accessible_fields}
    if not set(field_ids).issubset(accessible_ids):
        return HttpResponse("Permission denied", status=403)
    visible_ids = {field.id for field in state.fields.visible_fields}
    if len(field_ids) != len(set(field_ids)) or set(field_ids) != visible_ids:
        return HttpResponse("Field order must contain each visible field exactly once", status=400)
    state.preference.set_visible_field_ids(view_type, field_ids)
    state.preference.save(update_fields=["display_fields"])
    return None


def _get_preference_operation(post_data: QueryDict) -> str | None:
    """Resolve the requested display preference operation from submitted values."""
    if "reorder_view_type" in post_data:
        return "field_order"
    if "view_type" in post_data:
        return "change_type"
    if "view_mode" in post_data or "split_view_enabled" in post_data:
        return "view_mode"
    if "dataview_options_view_type" in post_data:
        return "opt"
    if "toggle_field_id" in post_data:
        return "field"
    return None


@router.register(
    path="components/change_data_view_preference/<int:content_type_id>/",
    name="components_update_dataview_preference",
)
def update_dataview_preference(request: HttpRequest, content_type_id: int) -> HttpResponse:
    """Changes the dataview preference

    Args:
        request (HttpRequest): the request object
        content_type_id (int): The content type ID

    Returns:
        HttpResponse: the rendered datatable with the different preferences
    """
    if request.method != "POST":
        return HttpResponse("Method not allowed", status=405)

    # Get the content type, user, and list view preference
    content_type = get_object_or_404(ContentType, id=content_type_id)
    user = request.user
    manager = PreferenceManager(user)
    preference = manager.get_or_create_selected(UserListViewPreference, {
        "content_type_id": content_type.id,
    })

    if not manager.can_manage(preference):
        return HttpResponse("Forbidden", status=403)

    operation = _get_preference_operation(request.POST)
    match operation:
        case "change_type":
            error_response = _change_data_view_type(preference, request.POST)
        case "view_mode":
            error_response = _change_view_mode(preference, request.POST)
        case "opt":
            state = _build_dataview_state(request, content_type_id, preference)
            if isinstance(state, HttpResponse):
                return state
            error_response = _change_data_view_options(state, request.POST)
        case "field":
            error_response = _change_data_view_field_visibility(request, content_type, preference, request.POST)
        case "field_order":
            state = _build_dataview_state(request, content_type_id, preference)
            if isinstance(state, HttpResponse):
                return state
            error_response = _change_data_view_field_order(state, request.POST)
        case _:
            error_response = None

    if error_response is not None:
        return error_response

    return _render_display_options(request, content_type_id, preference)
