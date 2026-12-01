"""Django widget for editing an ordered schema backed by field construction metadata."""

import json
from collections.abc import Callable
from typing import Any

from django import forms
from django.apps import apps
from django.core.serializers.json import DjangoJSONEncoder

from bloomerp.field_types.construction import construction_value_reference
from bloomerp.field_types.registry import (
    FIELD_TYPE_REGISTRY,
    FieldConstruction,
    FieldTypeDefinition,
)
from bloomerp.forms.field_schema import supports_schema_construction


class FieldSchemaJSONEncoder(DjangoJSONEncoder):
    """Encode Django models and construction callables as portable references."""

    def default(self, value: Any) -> Any:
        """Return a model label or callable path without invoking the callable."""
        reference = construction_value_reference(value)
        if reference is not value:
            return reference
        return super().default(value)


def _construction_context(construction: FieldConstruction) -> dict[str, Any]:
    """Combine declared defaults and option metadata for the generic editor."""
    defaults = construction.get_defaults()
    options = []
    for option in construction.options:
        default = defaults.get(option.id)
        if callable(default) and getattr(default, "__name__", None) in (
            option.choices or ()
        ):
            defaults[option.id] = default.__name__
        options.append(
            {
                "id": option.id,
                "label": option.label,
                "kind": option.primitive_input_type,
                "description": option.description,
                "required": option.required,
                "choices": option.choices,
                "mutuallyExclusiveWith": option.mutually_exclusive_with,
                "integer": option.python_type is int,
            }
        )
    return {"defaults": defaults, "options": options}


class FieldSchemaEditorWidget(forms.Widget):
    """Edit a JSONField containing ordered records with name, type, and settings."""

    template_name = "widgets/field_schema_editor_widget.html"

    def __init__(
        self,
        attrs: dict[str, Any] | None = None,
        *,
        field_type_filter: Callable[[FieldTypeDefinition], bool] | None = None,
    ) -> None:
        """Allow the consuming form to narrow the constructible catalog."""
        super().__init__(attrs)
        self.field_type_filter = field_type_filter

    def format_value(self, value: Any) -> str:
        """Support both prepared JSONField strings and native initial values."""
        if isinstance(value, str):
            return "[]" if value in ("", "null") else value
        return json.dumps([] if value is None else value, cls=FieldSchemaJSONEncoder)

    def id_for_label(self, id_: str) -> str:
        """Use the fieldset legend to label the editor's group of controls."""
        return ""

    def get_context(
        self, name: str, value: Any, attrs: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Publish the current constructible registry and installed model labels."""
        context = super().get_context(name, value, attrs)
        context["widget"]["schema_described_by"] = context["widget"]["attrs"].get(
            "aria-describedby"
        )
        field_types = [
            {
                "id": definition.id,
                "label": definition.label,
                **_construction_context(definition.construction),
            }
            for definition in FIELD_TYPE_REGISTRY.values()
            if supports_schema_construction(definition)
            and (self.field_type_filter is None or self.field_type_filter(definition))
        ]
        model_choices = []
        if any(
            option["kind"] == "model"
            for field_type in field_types
            for option in field_type["options"]
        ):
            model_choices = [
                {
                    "value": model._meta.label_lower,
                    "label": f"{model._meta.verbose_name} ({model._meta.label_lower})",
                }
                for model in sorted(
                    apps.get_models(), key=lambda model: model._meta.label_lower
                )
            ]
        context["widget"]["field_schema_catalog"] = json.dumps(
            {"types": field_types, "models": model_choices}, cls=FieldSchemaJSONEncoder
        )
        return context
