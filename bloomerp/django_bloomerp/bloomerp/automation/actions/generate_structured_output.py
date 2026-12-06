"""Generate a typed workflow object from a prompt and an ordered field schema."""

from datetime import date, datetime, time
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from pydantic import BaseModel, ConfigDict, Field, create_model

from bloomerp.automation.actions.generate_text import (
    AgentPromptExecutor,
    GenerateTextForm,
)
from bloomerp.automation.base_executor import NodeExecutionError
from bloomerp.automation.schema import (
    WorkflowIOSchema,
    WorkflowValueField,
    WorkflowValueType,
)
from bloomerp.field_types.registry import FIELD_TYPE_REGISTRY
from bloomerp.forms.field_schema import build_schema_fields
from bloomerp.widgets.field_schema_editor_widget import FieldSchemaEditorWidget


_OUTPUT_TYPES = {
    "CharField": (str, WorkflowValueType.STRING),
    "TextField": (str, WorkflowValueType.STRING),
    "IntegerField": (int, WorkflowValueType.NUMBER),
    "FloatField": (float, WorkflowValueType.NUMBER),
    "BooleanField": (bool, WorkflowValueType.BOOLEAN),
    "DateField": (date, WorkflowValueType.DATETIME),
    "DateTimeField": (datetime, WorkflowValueType.DATETIME),
    "TimeField": (time, WorkflowValueType.DATETIME),
}


def build_output_schema(
    schema: Any,
) -> tuple[type[BaseModel], list[WorkflowValueField]]:
    """Build matching model fields and workflow paths from validated editor rows."""
    fields = build_schema_fields(schema, use_registered_widgets=False)
    if not fields:
        raise ValidationError("Configure at least one output field.")

    definitions = {}
    paths = []
    for row in schema:
        name = row["name"]
        if name.startswith("_") or hasattr(BaseModel, name) or name == "input":
            raise ValidationError(f"Output field {name} uses a reserved name.")
        if row["type"] not in _OUTPUT_TYPES:
            raise ValidationError(f"Unsupported output field type for {name}.")
        field = fields[name].field
        annotation, value_type = _OUTPUT_TYPES[row["type"]]
        optional = not field.required
        if annotation is bool:
            # Django checkbox fields allow False even when a value is mandatory.
            construction = FIELD_TYPE_REGISTRY.from_id("BooleanField").construction
            optional = construction.resolve_settings(row["settings"])["blank"]
        label = str(field.label)
        description = str(field.help_text) or None
        options = {"title": label, "description": description}
        if annotation is str and field.max_length is not None:
            options["max_length"] = field.max_length
        definitions[name] = (
            annotation | None if optional else annotation,
            Field(default=None if optional else ..., **options),
        )
        paths.append(
            WorkflowValueField(
                path=name,
                label=label,
                description=description,
                value_type=value_type,
                optional=optional,
            )
        )
    model = create_model(
        "WorkflowStructuredOutput",
        __config__=ConfigDict(extra="forbid", allow_inf_nan=False),
        **definitions,
    )
    return model, paths


class GenerateStructuredOutputForm(GenerateTextForm):
    """Collect the agent, workflow prompt, and expected output fields."""

    output_schema = forms.JSONField(
        label="Output schema",
        widget=FieldSchemaEditorWidget(
            field_type_filter=lambda definition: definition.id in _OUTPUT_TYPES
        ),
        help_text="Define the fields the AI model should return.",
    )

    def clean_output_schema(self) -> list[dict[str, Any]]:
        """Validate the configured schema and preserve its editor representation."""
        schema = self.cleaned_data["output_schema"]
        build_output_schema(schema)
        return schema


class GenerateStructuredOutputExecutor(AgentPromptExecutor):
    """Invoke an agent with a Pydantic response model and expose its JSON fields."""

    action_label = "Generate Structured Output"
    config_form = GenerateStructuredOutputForm
    parameter_validators = {"output_schema": build_output_schema}

    @classmethod
    def get_output_schema(
        cls,
        config: dict[str, Any] | None = None,
        input_schema: WorkflowIOSchema | None = None,
        port_id: str = "default",
    ) -> WorkflowIOSchema:
        """Expose the configured field paths even before the workflow has run."""
        try:
            _, fields = build_output_schema((config or {}).get("output_schema"))
        except ValidationError:
            fields = []
        return WorkflowIOSchema(
            value_type=WorkflowValueType.OBJECT, label=cls.action_label, fields=fields
        )

    def execute(self, trigger_data: Any) -> dict[str, Any]:
        """Validate the schema and serialize the agent's typed response as JSON data."""
        try:
            model, _ = build_output_schema(self.config.get("output_schema"))
        except ValidationError as error:
            raise NodeExecutionError(" ".join(error.messages)) from error
        agent, prompt = self.prepare_prompt(trigger_data)
        return agent.invoke(prompt, output_schema=model).model_dump(mode="json")
