from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404

from bloomerp.actions.definition import ObjectActionContext, ObjectActionDefinition
from bloomerp.components.objects.dataviews.dataview import (
    build_dataview_action_context,
    build_execution_dataview_state,
)
from bloomerp.dataviews.registry import DATAVIEW_REGISTRY
from bloomerp.permissions.definition import BloomerpPermission
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.router import router
from bloomerp.services.action_services import (
    ACTION_DATAVIEW_SOURCE_PARAM,
    action_is_visible,
    find_executable_action,
    get_object_actions,
    render_action_success,
)
from bloomerp.tokens import get_detail_token
from bloomerp.utils.models import get_model_and_content_type_or_404


@router.register(
    path="components/objects/actions/<int:content_type_id>/<int_or_uuid:object_id>/<str:action_id>/",
    url_name="components_objects_actions",
)
def actions_execute(
    request: HttpRequest,
    content_type_id: int,
    object_id: str,
    action_id: str,
) -> HttpResponse | StreamingHttpResponse:
    """Execute a configured action within the record's authorized detail or dataview scope."""
    model, content_type = get_model_and_content_type_or_404(content_type_id)
    if model is None:
        raise Http404("Model not found")

    dataview = None
    source_id = request.GET.get(ACTION_DATAVIEW_SOURCE_PARAM)
    if source_id is None:
        token = get_detail_token(request, model)
        actions = get_object_actions(
            model, surface="detail", allowed_ids=token.object_actions if token is not None else None,
        )
        queryset = UserPolicyManager(request.user).get_accessible_queryset(model, BloomerpPermission.VIEW)
        obj = get_object_or_404(queryset, pk=object_id)
    else:
        try:
            source_id = int(source_id)
        except ValueError as error:
            raise Http404("Invalid source dataview") from error
        state = build_execution_dataview_state(request, source_id)
        if isinstance(state, HttpResponse):
            return state
        definition = DATAVIEW_REGISTRY.get(state.preference.view_type)
        if definition is None or not definition.record_based:
            raise Http404("Record not in dataview")
        obj = definition.renderer_cls(state).get_item(str(object_id))
        if not isinstance(obj, model):
            raise Http404("Record not in dataview")
        actions = state.object_actions if state.model is model else get_object_actions(
            model, surface="dataview_item",
        )
        dataview = build_dataview_action_context(request, state)

    action = find_executable_action(actions, action_id)
    if not isinstance(action, ObjectActionDefinition) or action.execute is None:
        raise Http404("Action not found")
    methods = action.get_allowed_methods()
    if request.method not in methods:
        return HttpResponseNotAllowed(methods)

    context = ObjectActionContext(
        request=request, model=model, content_type=content_type, object=obj, dataview=dataview,
    )
    if not action_is_visible(action, context):
        return HttpResponse(status=403)
    response = action.execute(context)
    if response is not None:
        return response
    return render_action_success(
        request, action, content_type_id=content_type_id, object_id=str(object_id),
    )
