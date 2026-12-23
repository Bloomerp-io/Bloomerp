"""Execute registered object actions within the inbox access boundary."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404

from bloomerp.communication.common.actions import inbox_action_context
from bloomerp.communication.utils.permissions import accessible_inbox_folders, accessible_inbox_items
from bloomerp.router import router
from bloomerp.services.action_services import (
    execute_object_action,
    get_object_actions,
)
from bloomerp.utils.requests import render_message


@router.register(
    path="components/communication/execute_inbox_action/<str:level>/<str:item_id>/<str:action_key>",
    url_name="components_execute_inbox_action",
)
@login_required
def execute_inbox_action(
    request: HttpRequest, level: str, item_id: str, action_key: str,
) -> HttpResponse | StreamingHttpResponse:
    """Reload the visible record and recheck action eligibility before execution."""
    if level == "folder":
        queryset = accessible_inbox_folders(request.user).select_related("inbox")
    elif level == "item":
        queryset = accessible_inbox_items(request.user).select_related("folder")
    else:
        raise Http404("Unknown inbox action level")

    target = get_object_or_404(queryset, pk=item_id)
    context = inbox_action_context(request, target)
    actions = get_object_actions(context.model, surface=context.surface)
    try:
        return execute_object_action(context, actions, action_key)
    except ValidationError as exc:
        return render_message(request, "; ".join(exc.messages), "error")
