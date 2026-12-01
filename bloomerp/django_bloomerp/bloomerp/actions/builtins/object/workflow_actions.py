"""Expose record-triggered workflows through the built-in object-action slot."""

import json
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any, TYPE_CHECKING

from django.db.models import Model, Q, QuerySet
from django.http import Http404, HttpRequest, HttpResponse
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_noop
from django_htmx.http import trigger_client_event

from bloomerp.utils.requests import originating_tab_id
from bloomerp.actions.definition import ObjectActionContext, ObjectActionDefinition
from bloomerp.permissions.definition import BloomerpPermission

if TYPE_CHECKING:
    from bloomerp.automation.triggers.object_action_trigger import ObjectActionTrigger
    from bloomerp.models.automation.workflow_node import WorkflowNode
    from bloomerp.permissions.manager import UserPolicyManager


def workflow_action_triggers(content_type_id: int) -> QuerySet["WorkflowNode"]:
    """Find active object-action triggers configured for this content type."""
    from bloomerp.models.automation.workflow_node import WorkflowNode

    return WorkflowNode.objects.filter(
        Q(parameters__content_type_id=content_type_id) | Q(parameters__content_type_id=str(content_type_id)),
        type="TRIGGER",
        sub_type="OBJECT_ACTION",
        workflow__active=True,
    ).select_related("workflow").order_by("pk")


def workflow_trigger_button_attrs(trigger_id: int, context: ObjectActionContext) -> dict[str, str]:
    """Post the selected trigger with the record and its original view context."""
    from bloomerp.services.action_services import with_dataview_context
    from bloomerp.tokens import request_token_headers, request_token_id

    url = reverse("components_automation_run_object_action", kwargs={
        "trigger_id": trigger_id,
        "content_type_id": context.content_type.pk,
        "object_id": context.object.pk,
    })
    if context.dataview is not None:
        url = with_dataview_context(url, context.dataview, record_action=True)
    attrs = {"hx-post": url}
    if context_id := request_token_id(context.request):
        attrs["hx-headers"] = request_token_headers(context_id)
    return attrs


def _rendered_dataview_ids(context: ObjectActionContext, queryset: QuerySet) -> list[object] | None:
    """Reuse the current table or card page for eligibility batches when available."""
    from bloomerp.components.objects.dataviews.dataview import _get_dataview_options, get_context_dataview_token
    from bloomerp.dataviews.registry import DATAVIEW_REGISTRY

    dataview = context.dataview
    route = context.request.resolver_match
    if (
        dataview is None or dataview.model is not context.model or route is None
        or route.url_name != "components_dataview" or dataview.preference is None
        or dataview.preference.view_type not in {"table", "card"}
    ):
        return None
    definition = DATAVIEW_REGISTRY.get(dataview.preference.view_type)
    if definition is None:
        return None

    cache = getattr(context.request, "_bloomerp_workflow_action_pages", None)
    if cache is None:
        cache = context.request._bloomerp_workflow_action_pages = {}
    if queryset not in cache:
        token = get_context_dataview_token(context.request, dataview.content_type.pk)
        options = token.dataview if token and token.dataview else _get_dataview_options(dataview.preference)
        page = definition.renderer_cls.paginate_queryset(queryset, dataview.preference, context.request, options).page_obj
        cache[queryset] = list(page.object_list.values_list("pk", flat=True)) if page is not None else None
    return cache[queryset]


def _workflow_trigger_visibility(
    executor: "ObjectActionTrigger", model: type[Model], manager: "UserPolicyManager", *,
    get_required_filter: Callable[[], Q] | None = None,
) -> Callable[[ObjectActionContext], bool]:
    """Share one visibility check between actions with the same filter and policy."""
    matched_rows: dict[QuerySet, set[object] | None] = {}
    detail_matches: dict[object, bool] = {}
    model_scope: QuerySet | None = None

    def is_visible(context: ObjectActionContext) -> bool:
        """Check one record on POST and cache batched row eligibility during rendering."""
        nonlocal model_scope
        if not context.request.user.is_authenticated:
            return False
        dataview = context.dataview
        same_model = dataview is not None and dataview.model is context.model
        if same_model:
            queryset = dataview.queryset
        else:
            if model_scope is None:
                model_scope = manager.get_accessible_queryset(model, BloomerpPermission.VIEW)
            queryset = model_scope

        if context.request.method == "POST":
            return executor.eligible_queryset(queryset.filter(pk=context.object.pk), manager).exists()

        if dataview is None:
            pk = context.object.pk
            if pk not in detail_matches:
                detail_matches[pk] = False
                detail_matches[pk] = executor.eligible_queryset(
                    queryset.filter(pk=pk), manager, get_required_filter=get_required_filter,
                ).exists()
            return detail_matches[pk]

        if queryset not in matched_rows:
            matched_rows[queryset] = set()
            eligible = executor.eligible_queryset(queryset, manager, get_required_filter=get_required_filter)
            if same_model and eligible is queryset:
                matched_rows[queryset] = None
            else:
                page_ids = _rendered_dataview_ids(context, queryset)
                if page_ids is not None:
                    eligible = eligible.filter(pk__in=page_ids)
                matched_rows[queryset] = set(eligible.order_by().values_list("pk", flat=True).iterator())
        matching = matched_rows[queryset]
        return matching is None or context.object.pk in matching

    return is_visible


def workflow_trigger_action(
    trigger: "WorkflowNode", model: type[Model], manager: "UserPolicyManager", *,
    is_visible: Callable[[ObjectActionContext], bool] | None = None,
) -> ObjectActionDefinition:
    """Build the per-trigger action used for rendering and POST eligibility."""
    from bloomerp.automation.triggers.object_action_trigger import ObjectActionTrigger

    if is_visible is None:
        is_visible = _workflow_trigger_visibility(ObjectActionTrigger(trigger.parameters), model, manager)

    def execute(context: ObjectActionContext) -> HttpResponse:
        """Start the workflow and refresh its originating data view after a synchronous run."""
        from bloomerp.automation.run import run_workflow
        from bloomerp.models.automation.workflow_run import WorkflowRunStatus
        from bloomerp.services.action_services import render_action_success

        result = run_workflow(
            trigger.workflow,
            trigger_data={"event": "object_action", "instance": context.object},
            start_node=trigger,
            started_by_id=context.request.user.pk,
            origin_tab_id=originating_tab_id(context.request),
        )
        if result is None:
            raise Http404("Workflow is no longer active.")
        response = render_action_success(context.request, action, content_type_id=context.content_type.pk)
        if result.status != WorkflowRunStatus.QUEUED:
            dataview = context.dataview
            detail: dict[str, int | str] = {
                "contentTypeId": dataview.content_type.pk if dataview else context.content_type.pk,
            }
            if dataview is not None and dataview.render_id:
                detail["renderId"] = dataview.render_id
            trigger_client_event(response, "bloomerp:dataview-refresh", detail, after="swap")
        return response

    label = (trigger.parameters or {}).get("label")
    action = ObjectActionDefinition(
        id=f"workflow-trigger-{trigger.pk}",
        label=label.strip() if isinstance(label, str) and label.strip() else trigger.workflow.name,
        icon="fa-solid fa-bolt",
        models=model,
        methods=("POST",),
        get_button_attrs=lambda context: workflow_trigger_button_attrs(trigger.pk, context),
        is_visible=is_visible,
        execute=execute,
        success_message=gettext_noop("Workflow started."),
    )
    return action


def _request_workflow_actions(
    request: HttpRequest, content_type_id: int, model: type[Model],
) -> list[ObjectActionDefinition]:
    """Share compiled policies and matching rows across actions within the request."""
    from bloomerp.automation.triggers.object_action_trigger import ObjectActionTrigger
    from bloomerp.permissions.manager import UserPolicyManager

    cache = getattr(request, "_bloomerp_workflow_actions", None)
    if cache is None:
        cache = request._bloomerp_workflow_actions = {}
    if content_type_id not in cache:
        manager = UserPolicyManager(request.user)
        compiled_policies: dict[str, Q] = {}
        visibility_checks: dict[tuple[str, str], Callable[[ObjectActionContext], bool]] = {}
        actions: list[ObjectActionDefinition] = []

        def get_required_filter(policy_key: str, executor: ObjectActionTrigger) -> Q:
            """Compile each distinct policy once for the current user and model."""
            if policy_key not in compiled_policies:
                compiled_policies[policy_key] = manager.minimum_policy_filter(model, executor.required_policy)
            return compiled_policies[policy_key]

        for trigger in workflow_action_triggers(content_type_id):
            policy_key = json.dumps(trigger.parameters.get("required_policy"), sort_keys=True)
            filter_key = json.dumps(trigger.parameters.get("filters"), sort_keys=True)
            key = (policy_key, filter_key)
            if key not in visibility_checks:
                executor = ObjectActionTrigger(trigger.parameters)
                visibility_checks[key] = _workflow_trigger_visibility(
                    executor, model, manager, get_required_filter=partial(get_required_filter, policy_key, executor),
                )
            actions.append(workflow_trigger_action(trigger, model, manager, is_visible=visibility_checks[key]))
        cache[content_type_id] = actions
    return cache[content_type_id]


def render_workflow_actions(context: ObjectActionContext, page_context: Mapping[str, Any]) -> str:
    """Expand the slot into the eligible actions using standard button rendering."""
    from bloomerp.services.action_services import render_action

    if not context.request.user.is_authenticated:
        return ""
    return mark_safe("".join(
        render_action(action, context, dict(page_context), lambda _: "", menu_item=bool(page_context.get("menu_item")))
        for action in _request_workflow_actions(context.request, context.content_type.pk, context.model)
    ))


WORKFLOW_ACTIONS = ObjectActionDefinition(
    id="workflow-actions",
    description=gettext_noop("Show eligible workflows for the selected record."),
    render=render_workflow_actions,
)
