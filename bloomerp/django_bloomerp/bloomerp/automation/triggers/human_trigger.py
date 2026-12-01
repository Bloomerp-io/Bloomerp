"""Configure and validate inputs for manually started workflows."""

from collections.abc import Mapping
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.db import models
from django.forms.fields import BaseTemporalField

from bloomerp.automation.results import PreparedInput
from bloomerp.automation.runtime import WorkflowNodeExecutionContext
from bloomerp.automation.schema import (
    WorkflowInputRequirement,
    WorkflowIOSchema,
    WorkflowValueField,
    WorkflowValueType,
)
from bloomerp.automation.triggers.base import BaseTrigger
from bloomerp.automation.utils import field_type_for_django_field, json_to_type_and_fields
from bloomerp.forms.field_schema import (
    SchemaField,
    build_schema_fields,
    clean_schema_values,
    supports_field_input,
)
from bloomerp.widgets.code_editor_widget import CodeEditorWidget
from bloomerp.widgets.field_schema_editor_widget import FieldSchemaEditorWidget

_TRANSPORT_KEYS = frozenset({"__model__", "__model_class__", "__workflow_value__"})


def has_input_schema(value: Any) -> bool:
    """Keep absent and empty schema settings in the existing raw JSON mode."""
    return value not in (None, "", [])


def build_input_fields(schema: Any) -> dict[str, SchemaField]:
    """Build workflow inputs with their registered behavior and reserved mapping keys."""
    return build_schema_fields(schema, reserved_names=_TRANSPORT_KEYS | {"input"})


class HumanTriggerForm(forms.Form):
    """Edit a manual trigger's optional schema and raw JSON defaults."""

    input_schema = forms.JSONField(
        label="Input schema",
        required=False,
        widget=FieldSchemaEditorWidget(field_type_filter=supports_field_input),
        initial=list,
        help_text="Add the fields to show when running this workflow. Use underscore-separated field names.",
    )
    data = forms.JSONField(
        label="Default trigger data",
        required=False,
        widget=CodeEditorWidget(language="json"),
        initial=dict,
        help_text="Applied when running this trigger with raw JSON.",
    )

    def clean_input_schema(self) -> list[dict[str, Any]] | None:
        """Validate schema settings without rewriting the editor's saved rows."""
        schema = self.cleaned_data["input_schema"]
        build_input_fields(schema)
        return schema


class HumanTriggerRunForm(forms.Form):
    """Build and bind the saved trigger inputs."""

    def __init__(
        self,
        *,
        schema: Any,
        data: Mapping[str, Any] | None = None,
        initial: dict[str, Any] | None = None,
    ) -> None:
        """Load the configured fields for a manual workflow run."""
        super().__init__(data=data, initial=initial, prefix="input")
        self.schema_fields = build_input_fields(schema)
        self.fields.update(
            {name: row.field for name, row in self.schema_fields.items()}
        )

    def clean(self) -> dict[str, Any]:
        """Return validated, JSON-compatible values keyed by their schema field names."""
        cleaned = super().clean()
        cleaned.update(
            clean_schema_values(
                self,
                self.schema_fields,
                reserved_keys=_TRANSPORT_KEYS,
            )
        )
        return cleaned


# Types describe the JSON value a downstream node receives after form cleaning.
_FORM_VALUE_TYPES = {
    forms.BooleanField: WorkflowValueType.BOOLEAN,
    forms.IntegerField: WorkflowValueType.NUMBER,
    forms.DecimalField: WorkflowValueType.STRING,
    BaseTemporalField: WorkflowValueType.DATETIME,
    forms.DurationField: WorkflowValueType.STRING,
    forms.CharField: WorkflowValueType.STRING,
    forms.ChoiceField: WorkflowValueType.STRING,
    forms.TypedChoiceField: WorkflowValueType.ANY,
    forms.MultipleChoiceField: WorkflowValueType.LIST,
    forms.JSONField: WorkflowValueType.ANY,
}


def _output_field(row: SchemaField) -> WorkflowValueField:
    """Infer mapping metadata from the Django field that cleans the answer."""
    value_type = next(
        (_FORM_VALUE_TYPES[cls] for cls in type(row.field).__mro__ if cls in _FORM_VALUE_TYPES),
        WorkflowValueType.ANY,
    )
    if isinstance(row.field, forms.TypedChoiceField):
        source = getattr(row.field.coerce, "__self__", None)
        if isinstance(source, models.Field):
            value_type = field_type_for_django_field(source)
    return WorkflowValueField(
        path=row.name,
        label=str(row.field.label),
        value_type=value_type,
        optional=not row.field.required,
    )


class HumanTrigger(BaseTrigger):
    """Start a workflow with validated form data or existing raw trigger data."""

    config_form = HumanTriggerForm
    parameter_validators = {"input_schema": build_input_fields}
    label = "Human Trigger"
    input_description = (
        "Manual triggers start workflows and do not receive upstream input."
    )

    def _merge_default_data(self, trigger_data: Any) -> Any:
        """Apply the legacy JSON defaults with supplied values taking precedence."""
        data = self.config.get("data", {})
        if isinstance(data, dict) and isinstance(trigger_data, dict):
            return {**data, **trigger_data}
        return data if trigger_data in ({}, None) else trigger_data

    def prepare(
        self, input_data: Any, context: WorkflowNodeExecutionContext
    ) -> PreparedInput:
        """Retain raw defaults when a run explicitly starts from this node."""
        if (
            has_input_schema(self.config.get("input_schema"))
            and context.workflow_run.start_node_id is not None
        ):
            input_data = self._merge_default_data(input_data)
        return PreparedInput(input_data=input_data)

    def execute(self, trigger_data: Any) -> Any:
        """Forward schema inputs as submitted and merge defaults for legacy triggers."""
        if has_input_schema(self.config.get("input_schema")):
            return trigger_data
        return self._merge_default_data(trigger_data)

    @classmethod
    def get_input_requirement(
        cls, config: dict[str, Any] | None = None
    ) -> WorkflowInputRequirement:
        """Declare that this entry point has no incoming workflow edge."""
        return WorkflowInputRequirement(
            value_type="none",
            label="No input",
            description=cls.input_description,
        )

    @classmethod
    def get_output_schema(
        cls,
        config: dict[str, Any] | None = None,
        input_schema: WorkflowIOSchema | None = None,
        port_id: str = "default",
    ) -> WorkflowIOSchema:
        """Publish the saved fields and retain inferred output for raw JSON workflows."""
        parameters = config or {}
        try:
            fields = build_input_fields(parameters.get("input_schema"))
        except ValidationError:
            fields = {}
        if fields:
            return WorkflowIOSchema(
                value_type=WorkflowValueType.OBJECT,
                label=cls.label,
                fields=[_output_field(row) for row in fields.values()],
            )

        data = parameters.get("data")
        if data is None:
            return WorkflowIOSchema(value_type=WorkflowValueType.NONE, label=cls.label)
        value_type, output_fields = json_to_type_and_fields(data)
        if value_type == WorkflowValueType.ANY:
            output_fields = [
                WorkflowValueField(
                    path="input", label="Input", value_type=WorkflowValueType.ANY
                )
            ]
        return WorkflowIOSchema(
            value_type=value_type, label=cls.label, fields=output_fields
        )
