"""Generate workflow text with a configured AI agent."""

from typing import Any
from uuid import UUID

from django import forms
from django.utils.translation import gettext_lazy as _

from bloomerp.agents.definition import supports_text_output
from bloomerp.automation.base_executor import BaseExecutor, NodeExecutionError
from bloomerp.automation.schema import (
    WorkflowInputRequirement,
    WorkflowIOSchema,
    WorkflowValueType,
)
from bloomerp.automation.values import resolve_value
from bloomerp.forms.base_workflow_node_form import BaseWorkflowNodeForm
from bloomerp.models.agents.ai_agent import AIAgent


class GenerateTextForm(BaseWorkflowNodeForm):
    """Collect the AI agent, prompt template, and optional system instructions."""

    agent_id = forms.ModelChoiceField(
        queryset=AIAgent.objects.none(),
        label=_("AI model"),
        error_messages={
            "invalid_choice": _(
                "Select an available AI model that supports text output."
            ),
        },
    )
    prompt = forms.CharField(
        label=_("Prompt"),
        help_text=_(
            "Enter a prompt such as “Summarize {{ input.message }}”. "
            "Use {{ input }} for an incoming text value."
        ),
        widget=forms.Textarea(
            attrs={"rows": 4, "data-workflow-parameter-type": "string"},
        ),
    )
    system_context = forms.CharField(
        label=_("System context"),
        help_text=_(
            "Additional instructions for this node. Leave blank to use the agent’s defaults."
        ),
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 4, "data-workflow-parameter-type": "string"},
        ),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """List enabled agents configured for direct invocation with text output."""
        super().__init__(*args, **kwargs)
        self.fields["agent_id"].queryset = AIAgent.configured_text_agents()


class AgentPromptExecutor(BaseExecutor):
    """Prepare a configured agent and resolve a workflow prompt for invocation."""

    action_label = "Generate Text"

    config_form = GenerateTextForm
    input_requirement = WorkflowInputRequirement(
        value_type=WorkflowValueType.ANY,
        label="Prompt data",
        description="Use incoming fields in the prompt.",
    )

    def prepare_prompt(self, trigger_data: Any) -> tuple[AIAgent, str]:
        """Resolve the prompt and load the selected agent with local instructions."""
        prompt = resolve_value(self.config.get("prompt"), trigger_data)
        if not isinstance(prompt, str) or not prompt.strip():
            raise NodeExecutionError(
                _("Configure a %(action)s prompt that resolves to nonempty text.")
                % {"action": self.action_label}
            )

        try:
            agent_id = UUID(str(self.config.get("agent_id", "")))
        except ValueError as error:
            raise NodeExecutionError(
                _("Select an AI model for %(action)s.") % {"action": self.action_label}
            ) from error

        agent = AIAgent.objects.filter(pk=agent_id).first()
        if agent is None:
            raise NodeExecutionError(_("The selected AI model is unavailable."))
        if not supports_text_output(agent.modalities):
            raise NodeExecutionError(
                _("%(action)s requires an AI model that supports text output.")
                % {"action": self.action_label}
            )

        system_context = self.config.get("system_context")
        if system_context is None:
            system_context = ""
        if not isinstance(system_context, str):
            raise NodeExecutionError(_("System context must be text."))
        if system_context := system_context.strip():
            # This instance was loaded for this execution and is never saved.
            agent.default_instructions = "\n\n".join(
                filter(None, (agent.default_instructions, system_context))
            )
        return agent, prompt


class GenerateTextExecutor(AgentPromptExecutor):
    """Generate text from a prompt that can reference the incoming workflow data."""

    output_schema = WorkflowIOSchema(
        value_type=WorkflowValueType.STRING,
        label="Generated text",
    )

    def execute(self, trigger_data: Any) -> str:
        """Generate text using the configured agent and resolved workflow prompt."""
        agent, prompt = self.prepare_prompt(trigger_data)
        return agent.invoke(prompt)
