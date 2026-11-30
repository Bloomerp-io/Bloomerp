"""Start a workflow from the record selected by its built-in action."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpRequest, HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from bloomerp.actions.builtins.object.workflow_actions import (
    WORKFLOW_ACTIONS,
    workflow_action_triggers,
    workflow_trigger_action,
)
from bloomerp.actions.definition import ObjectActionContext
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
    get_object_actions,
    iter_actions,
    render_action_success,
)
from bloomerp.tokens import get_detail_token
from bloomerp.utils.models import get_model_and_content_type_or_404


@router.register(
    path="components/automation/object-action/<int:trigger_id>/<int:content_type_id>/<int_or_uuid:object_id>/",
    url_name="components_automation_run_object_action",
)
@login_required
@require_POST
def run_object_action(
    request: HttpRequest, trigger_id: int, content_type_id: int, object_id: str,
) -> HttpResponse | StreamingHttpResponse:
    """Recheck the action slot, record scope, and trigger requirements before starting a run."""
    model, content_type = get_model_and_content_type_or_404(content_type_id)
    if model is None:
        raise Http404("Model not found")

    manager = UserPolicyManager(request.user)
    source_id = request.GET.get(ACTION_DATAVIEW_SOURCE_PARAM)
    dataview = None
    if source_id is None:
        token = get_detail_token(request, model)
        actions = get_object_actions(
            model, surface="detail", allowed_ids=token.object_actions if token is not None else None,
        )
        queryset = manager.get_accessible_queryset(model, BloomerpPermission.VIEW)
        try:
            obj = get_object_or_404(queryset, pk=object_id)
        except (ValidationError, ValueError) as error:
            raise Http404("Record not found") from error
    else:
        try:
            source_content_type_id = int(source_id)
        except ValueError as error:
            raise Http404("Invalid source dataview") from error
        state = build_execution_dataview_state(request, source_content_type_id)
        if isinstance(state, HttpResponse):
            return state
        definition = DATAVIEW_REGISTRY.get(state.preference.view_type)
        if definition is None or not definition.record_based:
            raise Http404("Record not in dataview")
        obj = definition.renderer_cls(state).get_item(str(object_id))
        if not isinstance(obj, model):
            raise Http404("Record not in dataview")
        actions = state.object_actions if state.model is model else get_object_actions(model, surface="dataview_item")
        dataview = build_dataview_action_context(request, state)

    if not any(action.id == WORKFLOW_ACTIONS.id for action in iter_actions(actions)):
        raise Http404("Workflow actions are unavailable in this view")
    trigger = get_object_or_404(workflow_action_triggers(content_type_id), pk=trigger_id)
    context = ObjectActionContext(
        request=request, model=model, content_type=content_type, object=obj, dataview=dataview,
    )
    action = workflow_trigger_action(trigger, model, manager)
    if action.execute is None or not action_is_visible(action, context):
        return HttpResponse(status=403)
    response = action.execute(context)
    if response is not None:
        return response
    return render_action_success(request, action, content_type_id=content_type_id, object_id=str(object_id))
