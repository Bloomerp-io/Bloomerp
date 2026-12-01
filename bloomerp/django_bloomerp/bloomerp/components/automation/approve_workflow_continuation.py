from functools import partial
import re
from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpRequest
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django_htmx.http import trigger_client_event

from bloomerp.automation.actions.human_in_the_loop import configured_approver_ids, instant_approver_id
from bloomerp.automation.run import load_serialized_step_output, resume_workflow
from bloomerp.automation.serialization import deserialize_workflow_value
from bloomerp.channels.workflows.events import send_workflow_run_event
from bloomerp.models import WorkflowRun
from bloomerp.models.automation.workflow_run import WorkflowRunStatus
from bloomerp.models.automation.workflow_run_step import (
    WorkflowRunStep,
    WorkflowRunStepStatus,
)
from bloomerp.permissions.definition import BloomerpPermission
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.router import router
from bloomerp.utils.requests import modal_saved_response
from bloomerp.widgets.code_editor_widget import CodeEditorWidget

if TYPE_CHECKING:
    from bloomerp.models.users.user import AbstractBloomerpUser


def can_approve_workflow_step(user: "AbstractBloomerpUser", step: WorkflowRunStep) -> bool:
    """Check the shared approval policy for a workflow step and inbox action."""
    if not user.is_authenticated or step.node is None:
        return False
    return (
        user.pk == instant_approver_id(step)
        or str(user.pk) in configured_approver_ids(step, "approver_users")
        or user.groups.filter(id__in=configured_approver_ids(step, "approver_groups")).exists()
        or UserPolicyManager(user).has_access_to_object(
            step.workflow_run.workflow, BloomerpPermission.CHANGE
        )
    )


def _validate_review_references(value: Any, saved: Any) -> None:
    """Allow only workflow references already present at the same location in the step."""
    if isinstance(value, dict):
        if {"__model__", "__model_class__", "__workflow_value__"}.intersection(value):
            if value != saved:
                raise forms.ValidationError("Workflow references cannot be added or changed during review.")
            return
        original = saved if isinstance(saved, dict) else {}
        for key, child in value.items():
            _validate_review_references(child, original.get(key))
    elif isinstance(value, list):
        original = saved if isinstance(saved, list) else []
        for index, child in enumerate(value):
            _validate_review_references(child, original[index] if index < len(original) else None)


class ApproveWorkflowContinuationForm(forms.Form):
    """Review saved JSON and validate edits before resuming the workflow."""

    data = forms.JSONField(widget=CodeEditorWidget(language="json"), required=False)

    def clean_data(self) -> Any:
        """Validate references against the persisted output before resolving an edit."""
        if not self.data.get(self.add_prefix("data"), "").strip():
            raise forms.ValidationError("Enter a JSON value.")
        value = self.cleaned_data["data"]
        _validate_review_references(value, self.initial["data"])
        return value


@router.register(
    path="components/automation/approve_workflow_continuation/<str:workflow_run_id>",
    url_name="components_automation_approve_workflow_continuation"
)
@login_required
def approve_workflow_continuation(request: HttpRequest, workflow_run_id: str) -> HttpResponse:
    """Component to approve a workflow continuation

    Args:
        request (HttpRequest): the request object
        workflow_run_id (str): the workflow run id

    Returns:
        HttpResponse: summary for the continuation
    """
    workflow_run = get_object_or_404(WorkflowRun, id=workflow_run_id)
    
    paused_step : WorkflowRunStep = workflow_run.steps.filter(
        status=WorkflowRunStepStatus.PAUSED
    ).first()
    
    requested_step_id = request.GET.get("step_id") or request.POST.get("step_id")
    if (
        not paused_step
        or paused_step.node is None
        or (requested_step_id and requested_step_id != str(paused_step.pk))
    ):
        return HttpResponse(
            status=404,
            content="This approval is no longer available."
        )
    
    parameters: dict = paused_step.node.parameters or {}
    if not can_approve_workflow_step(request.user, paused_step):
        return HttpResponse(status=403, content="No permission to approve this workflow")
    
    saved_output = load_serialized_step_output(paused_step)

    form = ApproveWorkflowContinuationForm(
        data=request.POST if request.method == "POST" else None,
        initial={"data": saved_output}
    )
    if request.POST and form.is_valid():
        
        if "cancel" in request.POST and request.POST.get("cancel") == "true":
            with transaction.atomic():
                paused_step.status = WorkflowRunStepStatus.CANCELLED
                paused_step.save(update_fields=["status", "datetime_updated"])

                workflow_run.status = WorkflowRunStatus.CANCELLED
                workflow_run.finished_at = timezone.now()
                workflow_run.save(
                    update_fields=["status", "finished_at", "datetime_updated"]
                )
                transaction.on_commit(
                    partial(
                        send_workflow_run_event,
                        workflow_run,
                        "run.cancelled",
                    )
                )
            
            message = "Workflow cancelled"
        else:
            if form.has_changed():
                resumed_workflow = resume_workflow(
                    paused_step, output_data=deserialize_workflow_value(form.cleaned_data["data"])
                )
            else:
                resumed_workflow = resume_workflow(paused_step)
            message = "Workflow resumed" if resumed_workflow is not None else "Workflow resume queued"

        return trigger_client_event(
            modal_saved_response([{"text": message, "type": "info"}]),
            f"workflow-approval-updated-{paused_step.pk}",
        )

    target = request.headers.get("HX-Target", "")
    modal_id = target.removesuffix("-body")
    if not re.fullmatch(r"bloomerp-general-use-modal(?:-[0-9]+)?", modal_id):
        modal_id = "bloomerp-general-use-modal"
    return render(request, "components/automation/approve_workflow_continuation.html", {
        "modal_id": modal_id,
        "form": form,
        "workflow_run": workflow_run,
        "step": paused_step,
        "message": parameters.get("message", "You have been asked to review the output for the workflow node"),
    })
