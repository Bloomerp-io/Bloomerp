from typing import TYPE_CHECKING, Literal

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse

from bloomerp.automation.base_executor import BaseExecutor
from bloomerp.automation.results import PauseResult
from bloomerp.forms.base_workflow_node_form import BaseWorkflowNodeForm
from bloomerp.utils.realtime import send_user_message
from bloomerp.widgets.foreign_field_widget import ForeignFieldWidget

if TYPE_CHECKING:
    from bloomerp.models.automation.workflow_run_step import WorkflowRunStep


def configured_approver_ids(
    step: "WorkflowRunStep", field: Literal["approver_users", "approver_groups"]
) -> list[str]:
    """Read selected approver IDs, ignoring empty picker values in saved workflows."""
    selected = (step.node.parameters or {}).get(field) if step.node_id else None
    values = selected if isinstance(selected, list) else [selected]
    return [pk for pk in map(str, values) if pk.isascii() and pk.isdecimal()]


def instant_approver_id(step: "WorkflowRunStep") -> int | None:
    """Identify the run initiator when this review requests an immediate decision."""
    if step.action_id == "HUMAN_IN_THE_LOOP" and step.node_id and (
        step.node.parameters or {}
    ).get("prompt_initiator") is True:
        return step.workflow_run.started_by_id
    return None


def notify_initiator(step: "WorkflowRunStep") -> None:
    """Open this saved review in the tab that started the run."""
    run = step.workflow_run
    user_id = instant_approver_id(step)
    if user_id is not None and run.origin_tab_id:
        url = reverse("components_automation_approve_workflow_continuation", args=[run.pk])
        send_user_message(user_id, {
            "action": "workflow.approval.requested",
            "origin_tab_id": str(run.origin_tab_id),
            "review_url": f"{url}?step_id={step.pk}",
        })


class HumanInTheLoopForm(BaseWorkflowNodeForm):
    """Form for configuring the Human in the Loop action."""
    message = forms.CharField(
        label="Message to User",
        required=True,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="The message that will be displayed to the user when the workflow is paused."
    )
    prompt_initiator = forms.BooleanField(
        label="Ask the person who started the run to approve immediately",
        required=False,
        help_text="Open the review in their originating tab and send it to their inbox. "
                  "Runs without an initiating user use the configured approvers.",
    )
    approver_users = forms.MultipleChoiceField(
        label="Approver Users",
        widget=ForeignFieldWidget(
            attrs={
                "is_m2m": True,
                "class" : "input w-full"
            }
        ),
        help_text="Users that can approve this workflow",
        required=False,
    )
    approver_groups = forms.MultipleChoiceField(
        widget=ForeignFieldWidget(
            model=Group,
            attrs={
                "is_m2m": True,
                "class" : "input w-full"
            }
        ),
        help_text="Users belonging to groups that can approve this workflow",
        required=False
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["approver_users"].widget.model = get_user_model()
    

class HumanInTheLoopExecutor(BaseExecutor):
    """An action that pauses the workflow and waits for a human to provide input."""
    config_form = HumanInTheLoopForm

    def execute(self, trigger_data: dict) -> PauseResult:
        """Pause for review and notify the initiator after the run is committed."""
        return PauseResult(
            output=trigger_data,
            on_paused=notify_initiator if self.config.get("prompt_initiator") is True else None,
        )
    
    @classmethod
    def get_output_schema(
        cls,
        config=None,
        input_schema=None,
        port_id="default",
    ):
        return input_schema
    
    
