"""Route workflow data to the choice selected by a configured AI agent."""

from dataclasses import replace
from functools import partial
from typing import Any
from uuid import UUID

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from bloomerp.automation.base_executor import BaseExecutor, NodeExecutionError
from bloomerp.automation.ports import WorkflowNodeOutputPort
from bloomerp.automation.results import RouteResult
from bloomerp.automation.schema import (
    WorkflowInputRequirement,
    WorkflowIOFlowKind,
    WorkflowIOSchema,
    WorkflowValueType,
)
from bloomerp.automation.values import resolve_value
from bloomerp.form_fields.mapping_field import MappingField
from bloomerp.forms.base_workflow_node_form import BaseWorkflowNodeForm
from bloomerp.models.agents.ai_agent import AIAgent


def validate_decision_choices(
    value: object, *, required: bool = True
) -> dict[str, str]:
    """Validate the stored choice mapping with the existing workflow port rules."""
    if not isinstance(value, dict):
        raise ValidationError(_("Choices must be a mapping of keys to descriptions."))
    if required and not value:
        raise ValidationError(_("Configure at least one decision choice."))
    for key, description in value.items():
        if not isinstance(key, str) or len(key) > 100:
            raise ValidationError(
                _("Choice keys must be text with at most 100 characters.")
            )
        try:
            WorkflowNodeOutputPort(key, key)
        except ValueError as error:
            raise ValidationError(
                _("Invalid choice key “%(key)s”. %(reason)s"),
                params={
                    "key": key,
                    "reason": str(error),
                },
            ) from error
        if not isinstance(description, str) or not description.strip():
            raise ValidationError(
                _("Describe the choice “%(key)s”."), params={"key": key}
            )
    return value


class AIDecisionForm(BaseWorkflowNodeForm):
    """Collect the AI model, prompt, decision criteria, and branch choices."""

    agent_id = forms.ModelChoiceField(
        queryset=AIAgent.objects.none(),
        label=_("AI model"),
    )
    prompt = forms.CharField(
        label=_("Prompt"),
        help_text=_(
            "Enter a prompt such as “Classify {{ input.message }}”. "
            "Use {{ input }} for an incoming text value."
        ),
        widget=forms.Textarea(
            attrs={"rows": 4, "data-workflow-parameter-type": "string"}
        ),
    )
    criteria = forms.CharField(
        label=_("Decision criteria"),
        required=False,
        help_text=_(
            "Tell the agent how to choose a branch, for example which choice to prefer "
            "when several fit. Leave blank if the choice descriptions are enough."
        ),
        widget=forms.Textarea(
            attrs={"rows": 3, "data-workflow-parameter-type": "string"}
        ),
    )
    choices = MappingField(
        label=_("Choices"),
        initial=dict,
        help_text=_(
            "Each key becomes a branch. Describe when the AI should choose it."
        ),
        left_field=forms.CharField(
            strip=False,
            widget=forms.TextInput(
                attrs={"placeholder": _("Choice key")},
            ),
        ),
        right_field=forms.CharField(
            strip=False,
            widget=forms.Textarea(
                attrs={"rows": 2, "placeholder": _("Description")},
            ),
        ),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Show configured agents capable of producing a decision through text."""
        super().__init__(*args, **kwargs)
        self.fields["agent_id"].queryset = AIAgent.configured_text_agents()

    def clean_choices(self) -> dict[str, str]:
        """Validate cleaned mapping keys as exact workflow output port IDs."""
        return validate_decision_choices(self.cleaned_data["choices"])


class AIDecisionExecutor(BaseExecutor):
    """Evaluate the configured prompt and forward the original input to one branch."""

    config_form = AIDecisionForm
    parameter_validators = {"choices": partial(validate_decision_choices, required=False)}
    input_requirement = WorkflowInputRequirement(
        value_type=WorkflowValueType.ANY,
        label="Prompt data",
        description="Use incoming fields in the prompt.",
    )
    output_schema = WorkflowIOSchema(
        value_type=WorkflowValueType.ANY,
        flow_kind=WorkflowIOFlowKind.CONDITION_GATE,
        label="Original input",
    )

    @classmethod
    def get_output_schema(
        cls,
        config: dict[str, Any] | None = None,
        input_schema: WorkflowIOSchema | None = None,
        port_id: str = "default",
    ) -> WorkflowIOSchema:
        """Expose the incoming value and its fields on every decision branch."""
        if input_schema is None:
            return cls.output_schema
        return replace(input_schema, flow_kind=WorkflowIOFlowKind.CONDITION_GATE)

    @classmethod
    def get_output_ports(
        cls, config: dict[str, Any] | None = None
    ) -> tuple[WorkflowNodeOutputPort, ...]:
        """Expose one port per configured key, with no ports on an empty draft."""
        try:
            choices = validate_decision_choices(
                (config or {}).get("choices", {}), required=False
            )
        except ValidationError:
            return ()
        return tuple(
            WorkflowNodeOutputPort(key, key, max_connections=None) for key in choices
        )

    def execute(self, trigger_data: Any) -> RouteResult:
        """Invoke the saved model and route the input only to the selected port."""
        prompt = resolve_value(self.config.get("prompt"), trigger_data)
        if not isinstance(prompt, str) or not prompt.strip():
            raise NodeExecutionError(
                _("Configure an AI Decision prompt that resolves to nonempty text.")
            )
        try:
            agent_id = UUID(str(self.config.get("agent_id", "")))
        except ValueError as error:
            raise NodeExecutionError(
                _("Select an AI model for AI Decision.")
            ) from error
        agent = AIAgent.objects.filter(pk=agent_id).first()
        if agent is None:
            raise NodeExecutionError(_("The selected AI model is unavailable."))

        criteria = self.config.get("criteria", "")
        if not isinstance(criteria, str):
            raise NodeExecutionError(_("Decision criteria must be text."))
        try:
            choices = validate_decision_choices(self.config.get("choices", {}))
            decision = agent.decide(prompt, choices, criteria)
        except ValidationError as error:
            raise NodeExecutionError(" ".join(error.messages)) from error
        if decision.key not in choices:
            raise NodeExecutionError(_("The AI model did not return a valid choice."))
        return RouteResult(port_id=decision.key, output=trigger_data)
