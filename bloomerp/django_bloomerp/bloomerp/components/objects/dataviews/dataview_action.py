from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, StreamingHttpResponse
from django.utils.translation import gettext

from bloomerp.actions.definition import DataviewActionDefinition

from bloomerp.components.objects.dataviews.dataview import (
    build_dataview_action_context,
    build_execution_dataview_state,
)
from bloomerp.router import router
from bloomerp.services.action_services import (
    action_is_visible,
    find_executable_action,
    get_dataview_actions,
    render_action_success,
)


@router.register(
    path="components/dataview/<int:content_type_id>/action/<str:action_id>/",
    name="components_dataview_action",
)
def configured_dataview_action(
    request: HttpRequest,
    content_type_id: int,
    action_id: str,
) -> HttpResponse | StreamingHttpResponse:
    """Execute a configured Dataview action against its permission-filtered context."""
    if request.method not in {"GET", "POST"}:
        return HttpResponseNotAllowed(["GET", "POST"])

    state = build_execution_dataview_state(request, content_type_id)
    if isinstance(state, HttpResponse):
        return state

    action = find_executable_action(
        get_dataview_actions(state.model, state.layout_actions), action_id,
    )
    if not isinstance(action, DataviewActionDefinition) or action.execute is None:
        return HttpResponse("Action not found", status=404)
    if request.method != action.method:
        return HttpResponseNotAllowed([action.method])

    context = build_dataview_action_context(request, state)
    if not action_is_visible(action, context):
        return HttpResponse(status=403)
    if action.requires_selection and not context.selected_ids:
        return HttpResponse(gettext("Select at least one record."), status=400)

    response = action.execute(context)
    if response is not None:
        return response
    return render_action_success(request, action, content_type_id=content_type_id)
