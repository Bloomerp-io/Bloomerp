"""Registry for BloomERP automation nodes."""

import json
from typing import Literal, Optional, Type

from django.core.serializers.json import DjangoJSONEncoder
from django.utils.translation import gettext_lazy as _
from pydantic import ConfigDict, Field, SkipValidation

from bloomerp.automation.actions.call_api import CallApiExecutor
from bloomerp.automation.actions.compute import ComputeExecutor
from bloomerp.automation.actions.create_object import CreateObjectExecutor
from bloomerp.automation.actions.delete_object import DeleteObjectExecutor
from bloomerp.automation.actions.enrich import EnrichExecutor
from bloomerp.automation.actions.extract_field import ExtractFieldExecutor
from bloomerp.automation.actions.generate_pdf import GeneratePdfExecutor
from bloomerp.automation.actions.generate_structured_output import GenerateStructuredOutputExecutor
from bloomerp.automation.actions.generate_text import GenerateTextExecutor
from bloomerp.automation.actions.get_object import GetObjectExecutor
from bloomerp.automation.actions.human_in_the_loop import HumanInTheLoopExecutor
from bloomerp.automation.actions.list_objects import ListObjectsExecutor
from bloomerp.automation.actions.merge_branches import MergeBranchExecutor
from bloomerp.automation.actions.run_workflow import RunWorkflowExecutor
from bloomerp.automation.actions.send_email import SendEmailExecutor
from bloomerp.automation.actions.send_user_message import SendUserMessage
from bloomerp.automation.actions.sql_query import SqlQueryActionExecutor
from bloomerp.automation.actions.update_object import UpdateObjectExecutor
from bloomerp.automation.actions.wait import WaitExecutor
from bloomerp.automation.base_executor import BaseExecutor
from bloomerp.automation.flows.ai_decision import AIDecisionExecutor
from bloomerp.automation.flows.collect import CollectExecutor
from bloomerp.automation.flows.filter_objects import FilterObjectsExecutor
from bloomerp.automation.flows.for_each import ForEachExecutor
from bloomerp.automation.flows.if_condition import IfConditionExecutor
from bloomerp.automation.flows.list_count_condition import ListCountConditionExecutor
from bloomerp.automation.flows.object_if_condition import ObjectIfConditionExecutor
from bloomerp.automation.ports import WorkflowNodeOutputPort
from bloomerp.automation.triggers.human_trigger import HumanTrigger
from bloomerp.automation.triggers.object_action_trigger import ObjectActionTrigger
from bloomerp.automation.triggers.object_crud_trigger import ObjectCrudTrigger
from bloomerp.automation.triggers.on_schedule_trigger import ScheduleTrigger
from bloomerp.utils.registry import BaseRegistry, RegistryDefinition

WorkflowNodeType = Literal["ACTION", "FLOW", "TRIGGER"]

WORKFLOW_NODE_TYPES: tuple[WorkflowNodeType, ...] = (
    "TRIGGER",
    "ACTION",
    "FLOW",
)

WORKFLOW_NODE_TYPE_METADATA = {
    "TRIGGER": {
        "name": _("Trigger"),
        "description": _("The trigger for a workflow"),
    },
    "ACTION": {
        "name": _("Action"),
        "description": _("An action to perform"),
    },
    "FLOW": {
        "name": _("Flow"),
        "description": _("A flow node to branch the workflow"),
    },
}


class WorkflowNodeDefinition(RegistryDefinition):
    """A `WorkflowNodeDefinition` describes a reusable trigger, action, or flow node.

    Register the definition once in `WORKFLOW_NODE_REGISTRY`. Each
    `WorkflowNode` stores the definition's `id` in `sub_type` and keeps its
    own `parameters`. For example, two **Send Email** nodes can use the same
    definition with different recipients and subjects.

    The definition identifies the executor class that implements the node's
    behavior. The executor also defines its configuration form, input
    requirements, output schema, and output ports.

    <!--START_BLOOMERP_EXAMPLE title="Register an action that extracts a title" kind="extension"-->
    An action consumes the incoming payload and returns its output for the
    next node.

    ```python
    from typing import Any

    from bloomerp.automation.base_executor import BaseExecutor
    from bloomerp.automation.registry import WORKFLOW_NODE_REGISTRY, WorkflowNodeDefinition


    class ExtractTitleExecutor(BaseExecutor):
        '''Project the incoming title into a small output object.'''

        def execute(self, trigger_data: dict[str, Any]) -> dict[str, str]:
            '''Return the incoming title as text.'''
            return {"title": str(trigger_data.get("title", ""))}


    extract_title = WorkflowNodeDefinition(
        id="EXAMPLE_EXTRACT_TITLE",
        type="ACTION",
        name="Extract title",
        description="Copy the incoming title into the output.",
        executor_cls=ExtractTitleExecutor,
    )
    WORKFLOW_NODE_REGISTRY.register(extract_title.id, extract_title)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Give a workflow action a configuration form" kind="extension"-->
    The workflow editor uses the executor’s form to collect the amount. The
    executor resolves it against the current input.

    ```python
    from typing import Any

    from django import forms

    from bloomerp.automation.base_executor import BaseExecutor
    from bloomerp.automation.registry import WORKFLOW_NODE_REGISTRY, WorkflowNodeDefinition


    class AddDaysConfig(forms.Form):
        '''Collect the number of days to add to a numeric input.'''

        days = forms.IntegerField(min_value=0, initial=1)


    class AddDaysExecutor(BaseExecutor):
        '''Add a configured number of days to an incoming day count.'''

        config_form = AddDaysConfig

        def execute(self, trigger_data: dict[str, Any]) -> dict[str, int]:
            '''Return the adjusted day count.'''
            config = self.resolve_config(trigger_data)
            return {"days": int(trigger_data["days"]) + int(config["days"])}


    add_days = WorkflowNodeDefinition(
        id="EXAMPLE_ADD_DAYS",
        type="ACTION",
        name="Add days",
        description="Add a configurable amount to a day count.",
        executor_cls=AddDaysExecutor,
    )
    WORKFLOW_NODE_REGISTRY.register(add_days.id, add_days)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Define output ports from a configuration mapping" kind="extension"-->
    Suppose a workflow routes tickets by team. Each workflow can configure
    its own teams, so the node needs one output port per configured team.

    Set `output_port_keys_parameter="teams"` to name the form field that
    holds the mapping. In `{"teams": {"sales": "Sales", "support": "Technical support"}}`,
    the keys `sales` and `support` are port IDs. This executor uses the
    values as display labels.

    - `get_output_ports()` creates the ports from the configured teams.
    - `output_port_keys_parameter` tells the builder which keys to check
      when saving edges. Removing `support` from `teams` also removes its
      outgoing connections from the next save. Changing only its label
      preserves those connections.
    - `execute()` returns a `RouteResult` with the matching port ID and
      the original ticket.

    ```python
    from typing import Any

    from django import forms

    from bloomerp.automation.base_executor import BaseExecutor, NodeExecutionError
    from bloomerp.automation.ports import WorkflowNodeOutputPort
    from bloomerp.automation.registry import WORKFLOW_NODE_REGISTRY, WorkflowNodeDefinition
    from bloomerp.automation.results import RouteResult
    from bloomerp.form_fields.mapping_field import MappingField


    class TeamConfig(forms.Form):
        '''Map stable team IDs to the labels shown in the builder.'''

        teams = MappingField(
            left_field=forms.RegexField(r"^[A-Za-z0-9][A-Za-z0-9_-]*$", max_length=100),
        )


    class RouteByTeamExecutor(BaseExecutor):
        '''Route a ticket to the team identified by its team field.'''

        config_form = TeamConfig

        @classmethod
        def get_output_ports(
            cls, config: dict[str, Any] | None = None
        ) -> tuple[WorkflowNodeOutputPort, ...]:
            '''Expose one port per team, or no ports for an empty draft.'''
            teams = (config or {}).get("teams", {})
            return tuple(
                WorkflowNodeOutputPort(id=key, label=label)
                for key, label in teams.items()
            )

        def execute(self, trigger_data: dict[str, Any]) -> RouteResult:
            '''Forward the ticket through the matching team port.'''
            team = trigger_data.get("team")
            if not isinstance(team, str) or team not in self.config.get("teams", {}):
                raise NodeExecutionError("The ticket has no configured team.")
            return RouteResult(port_id=team, output=trigger_data)


    route_by_team = WorkflowNodeDefinition(
        id="EXAMPLE_ROUTE_BY_TEAM",
        type="FLOW",
        name="Route by team",
        description="Send a ticket to the branch for its assigned team.",
        executor_cls=RouteByTeamExecutor,
        output_port_keys_parameter="teams",
    )
    WORKFLOW_NODE_REGISTRY.register(route_by_team.id, route_by_team)

    config = {"teams": {"sales": "Sales", "support": "Technical support"}}
    ticket = {"id": 42, "team": "support"}
    ports = route_by_team.get_output_ports(config)
    assert [port.id for port in ports] == ["sales", "support"]
    assert RouteByTeamExecutor(config).execute(ticket) == RouteResult("support", ticket)
    ```

    For a node with fixed ports, such as **If Condition**, declare
    `output_ports` on the executor and leave `output_port_keys_parameter` unset.
    <!--END_BLOOMERP_EXAMPLE-->
    """

    model_config = ConfigDict(frozen=True)
    _positional_fields = ("id", "type", "name", "description", "executor_cls", "icon")

    id: str = Field(description="Stable identifier stored in WorkflowNode.sub_type.")
    type: SkipValidation[WorkflowNodeType] = Field(
        description="Category for the editor and execution engine, validated during registration."
    )
    name: str = Field(description="Name shown in the workflow editor.")
    description: str = Field(description="Summary of the node's behavior.")
    executor_cls: Optional[Type[BaseExecutor]] = Field(
        default=None,
        description="Executor class that provides configuration, data contracts, ports, and execution.",
    )
    icon: Optional[str] = Field(default=None, description="Icon shown beside the node.")

    output_port_keys_parameter: str | None = Field(
        default=None,
        description=(
            "Name of the parameter that maps output port IDs to values. "
            "When saving, the builder keeps only edges whose port IDs are keys in this mapping."
        ),
    )

    def get_output_ports(
        self,
        config: dict | None = None,
    ) -> tuple[WorkflowNodeOutputPort, ...]:
        if self.executor_cls is None:
            return ()
        return self.executor_cls.get_output_ports(config or {})

    @property
    def default_output_ports_json(self) -> str:
        return json.dumps(
            [port.to_dict() for port in self.get_output_ports({})],
            cls=DjangoJSONEncoder,
        )


class WorkflowNodeRegistry(BaseRegistry[WorkflowNodeDefinition]):
    """Register workflow triggers, actions, and flow nodes.

    Look up nodes by their registration alias or persisted node ID. Registration
    checks the supported categories and rejects duplicate IDs.
    """

    def _register(self, key: str, obj: WorkflowNodeDefinition) -> None:
        """Validate the node category and keep its stored ID unique."""
        if obj.type not in WORKFLOW_NODE_TYPES:
            raise ValueError(f"Unsupported workflow node type {obj.type!r}")
        if any(definition.id == obj.id for definition in self.values()):
            raise ValueError(f"Workflow node ID {obj.id!r} is already registered")
        super()._register(key, obj)

    def get(self, key: str) -> WorkflowNodeDefinition | None:
        registered = super().get(key)
        if registered is not None:
            return registered
        return next(
            (definition for definition in self.values() if definition.id == key),
            None,
        )

    def choices(self) -> list[tuple[str, str]]:
        return [(definition.id, definition.name) for definition in self.values()]

    def for_type(self, node_type: WorkflowNodeType) -> list[WorkflowNodeDefinition]:
        return [
            definition
            for definition in self.values()
            if definition.type == node_type
        ]

    def grouped(self, *, exclude_types: set[str] | None = None) -> list[dict]:
        excluded = exclude_types or set()
        return [
            {
                "id": node_type,
                **WORKFLOW_NODE_TYPE_METADATA[node_type],
                "nodes": self.for_type(node_type),
            }
            for node_type in WORKFLOW_NODE_TYPES
            if node_type not in excluded
        ]


WORKFLOW_NODE_REGISTRY = WorkflowNodeRegistry(WorkflowNodeDefinition)


WORKFLOW_NODES = [
    WorkflowNodeDefinition("ON_OBJECT_CREATE", "TRIGGER", "On Object Create", "Triggered when a new object is created", ObjectCrudTrigger, "fa-solid fa-circle-plus"),
    WorkflowNodeDefinition("ON_OBJECT_UPDATE", "TRIGGER", "On Object Update", "Triggered when an object is updated", ObjectCrudTrigger, "fa-solid fa-pen-to-square"),
    WorkflowNodeDefinition("ON_OBJECT_CREATE_OR_UPDATE", "TRIGGER", "On Object Create or Update", "Triggered when an object is created or updated", ObjectCrudTrigger, "fa-solid fa-arrows-rotate"),
    WorkflowNodeDefinition("ON_OBJECT_DELETE", "TRIGGER", "On Object Deletion", "Triggered when an object is deleted", ObjectCrudTrigger, "fa-solid fa-trash-can"),
    WorkflowNodeDefinition("SCHEDULE", "TRIGGER", "On Schedule", "Triggered on a defined schedule", ScheduleTrigger, "fa-solid fa-clock"),
    WorkflowNodeDefinition("HUMAN_TRIGGER", "TRIGGER", "Human Trigger", "Starts a workflow manually with optional input fields.", HumanTrigger, "fa-solid fa-hand-pointer"),
    WorkflowNodeDefinition("SEND_EMAIL", "ACTION", "Send Email", "Sends an email to specified recipients", SendEmailExecutor, "fa-solid fa-envelope"),
    WorkflowNodeDefinition("GET_OBJECT", "ACTION", "Get Object", "Get a specific object by ID", GetObjectExecutor, "fa-solid fa-database"),
    WorkflowNodeDefinition("CREATE_OBJECT", "ACTION", "Create Object", "Creates a new object in the database", CreateObjectExecutor, "fa-solid fa-database"),
    WorkflowNodeDefinition("UPDATE_OBJECT", "ACTION", "Update Object", "Updates an existing object in the database", UpdateObjectExecutor, "fa-solid fa-pen"),
    WorkflowNodeDefinition("DELETE_OBJECT", "ACTION", "Delete Object", "Delete an existing object in the database", DeleteObjectExecutor, "fa-solid fa-trash"),
    WorkflowNodeDefinition("ENRICH_DATA", "ACTION", "Enrich Data", "Enriches the input data with additional fields", EnrichExecutor, "fa-solid fa-magic"),
    WorkflowNodeDefinition("EXTRACT_FIELD", "ACTION", "Extract Field", "Extracts a field from the incoming value", ExtractFieldExecutor, "fa-solid fa-code"),
    WorkflowNodeDefinition("CALL_API", "ACTION", "Call API", "Makes an external API call", CallApiExecutor, "fa-solid fa-cloud-arrow-up"),
    WorkflowNodeDefinition("LIST_OBJECTS", "ACTION", "List Objects", "List different objects", ListObjectsExecutor, "fa-solid fa-list"),
    WorkflowNodeDefinition("SEND_USER_MESSAGE", "ACTION", "Send User Message", "Send a message to a user", SendUserMessage, "fa-solid fa-message"),
    WorkflowNodeDefinition("GENERATE_PDF", "ACTION", "Generate PDF", "Generate a pdf from a document template", GeneratePdfExecutor, "fa fa-file-pdf"),
    WorkflowNodeDefinition(
        "GENERATE_TEXT",
        "ACTION",
        "Generate Text",
        "Generate text with a configured AI model.",
        GenerateTextExecutor,
        "fa-solid fa-wand-magic-sparkles",
    ),
    WorkflowNodeDefinition(
        "GENERATE_STRUCTURED_OUTPUT",
        "ACTION",
        "Generate Structured Output",
        "Generate a validated object with a configured AI model.",
        GenerateStructuredOutputExecutor,
        "fa-solid fa-wand-magic-sparkles",
        documentation="""
        <!--START_BLOOMERP_EXAMPLE title="Extract an order quantity" kind="usage"-->
        Select a text-capable AI model that supports structured responses. Enter
        a prompt and optionally supply system context for this action. Use the
        output schema editor to add named fields. Help text describes a field to
        the model, and a field marked blank may be omitted or returned as null.

        For example, add an `IntegerField` named `quantity` and set the prompt
        to `Extract the order quantity from {{ input.message }}`. Given
        `{"message": "Please send four chairs"}`, the action can return
        `{"quantity": 4}`. A downstream node can read `{{ input.quantity }}`.
        Use `{{ input }}` when the entire incoming value is the prompt text.
        <!--END_BLOOMERP_EXAMPLE-->
        """,
    ),
    WorkflowNodeDefinition("SQL_QUERY", "ACTION", "SQL Query", "Execute a raw SQL query against the database", SqlQueryActionExecutor, "fa-solid fa-database"),
    WorkflowNodeDefinition(
        "COMPUTE",
        "ACTION",
        "Compute",
        "Compute a value using a custom Python function",
        ComputeExecutor,
        "fa-solid fa-calculator",
        documentation="The executor requires an `expression` parameter containing a Python expression.",
    ),
    WorkflowNodeDefinition("HUMAN_IN_THE_LOOP", "ACTION", "Human in the Loop", "Pauses the workflow and waits for a human to provide input", HumanInTheLoopExecutor, "fa-solid fa-hand-paper"),
    WorkflowNodeDefinition("WAIT", "ACTION", "Wait", "Pauses the workflow for a certain amount of seconds", WaitExecutor, "fa-solid fa-clock"),
    WorkflowNodeDefinition(
        "AI_DECISION",
        "FLOW",
        "AI Decision",
        "Choose a branch using the configured prompt and choices.",
        AIDecisionExecutor,
        "fa-solid fa-code-branch",
        output_port_keys_parameter="choices",
    ),
    WorkflowNodeDefinition("IF_CONDITION", "FLOW", "If Condition", "Routes input through a true or false output", IfConditionExecutor, "fa-solid fa-code-branch"),
    WorkflowNodeDefinition("FILTER_OBJECTS", "FLOW", "Filter Objects", "Filters a collection of objects based on field values", FilterObjectsExecutor, "fa-solid fa-filter"),
    WorkflowNodeDefinition("FOR_EACH", "FLOW", "For Each", "Runs the downstream branch once for each item in a collection", ForEachExecutor, "fa-solid fa-repeat"),
    WorkflowNodeDefinition("COLLECT", "FLOW", "Collect", "Collects all results from a For Each into one ordered list", CollectExecutor, "fa-solid fa-layer-group"),
    WorkflowNodeDefinition("MERGE_BRANCHES", "FLOW", "Merge Branches", "Waits for all upstream branches, then passes their outputs downstream as one object", MergeBranchExecutor, "fa-solid fa-code-merge"),
    WorkflowNodeDefinition("OBJECT_IF_CONDITION", "FLOW", "Object If Condition", "Routes an object through a true or false output", ObjectIfConditionExecutor, "fa-solid fa-code-branch"),
    WorkflowNodeDefinition(
        "RUN_WORKFLOW",
        "ACTION",
        "Run workflow",
        "Run's another workflow with this workflow's input data",
        executor_cls=RunWorkflowExecutor,
        icon="fa-solid fa-code-branch"
    ),
    WorkflowNodeDefinition(
        "LIST_COUNT_CONDITION",
        "FLOW",
        "List count condition",
        "Check whether the number of elements in a list satisfies a condition",
        executor_cls=ListCountConditionExecutor,
        icon="fa-solid fa-code-branch"
    ),
    WorkflowNodeDefinition(
        "OBJECT_ACTION",
        "TRIGGER",
        "Object Action Trigger",
        "Triggers a workflow when a user clicks a button on a particular object.",
        executor_cls=ObjectActionTrigger,
        icon="fa-solid fa-bolt"
    )
]

for workflow_node in WORKFLOW_NODES:
    WORKFLOW_NODE_REGISTRY.register(workflow_node.id, workflow_node)


def workflow_node_type_choices() -> list[tuple[str, str]]:
    return [
        (node_type, WORKFLOW_NODE_TYPE_METADATA[node_type]["name"])
        for node_type in WORKFLOW_NODE_TYPES
    ]


def workflow_node_sub_type_choices() -> list[tuple[str, str]]:
    """Return node choices lazily so extension registrations are included."""
    return WORKFLOW_NODE_REGISTRY.choices()
