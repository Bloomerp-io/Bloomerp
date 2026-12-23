"""Build and validate Django forms from registered field construction metadata."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.db.models.fields.related import RelatedField
from django.utils.choices import CallableChoiceIterator
from django.utils.html import escape

from bloomerp.field_types.registry import (
    FIELD_TYPE_REGISTRY,
    FieldContext,
    FieldTypeDefinition,
)
from bloomerp.utils.json_serialization import make_json_safe


@dataclass(frozen=True)
class SchemaField:
    """Pair a form field with the schema key used to store its answer."""

    name: str
    field: forms.Field


def supports_schema_construction(definition: FieldTypeDefinition) -> bool:
    """Offer constructible fields other than Django model relationships."""
    model_field = definition.model_field_cls
    return definition.construction is not None and not (
        model_field is not None and issubclass(model_field, RelatedField)
    )


def supports_field_input(definition: FieldTypeDefinition) -> bool:
    """Offer fields whose default control can submit a standalone JSON answer."""
    if not supports_schema_construction(definition) or not (
        definition.model_field_cls or definition.form_factory
    ):
        return False

    construction = definition.construction
    defaults = construction.get_defaults()
    if any(option.required and defaults.get(option.id) in (None, "", []) for option in construction.options):
        # The editor must collect these settings before the field can be built.
        return True
    try:
        _build_input_field(definition.id, definition, {}, use_registered_widgets=True)
    except (ValidationError, TypeError, ValueError, KeyError):
        return False
    return True


def _build_input_field(
    name: str,
    definition: FieldTypeDefinition,
    settings: Mapping[str, Any],
    *,
    use_registered_widgets: bool,
) -> SchemaField:
    """Apply the registered construction behavior and factories to one schema row."""
    construction = definition.construction
    if not supports_schema_construction(definition):
        raise ValidationError("This field type is unavailable for this form.")
    field = construction.build_form_field(definition.model_field_cls, settings)
    if definition.form_factory is not None:
        field = definition.form_factory(FieldContext(form_field=field), field)
    if field is None or field.disabled:
        raise ValidationError("This field type is unavailable for this form.")

    if getattr(field, "queryset", None) is not None:
        raise ValidationError("Record selections are unavailable in schema forms.")
    if isinstance(getattr(field, "choices", None), CallableChoiceIterator):
        raise ValidationError("Schema fields must use static choices.")

    if not field.label:
        field.label = name.replace("_", " ").capitalize()
    field.help_text = escape(field.help_text or "")
    field.show_hidden_initial = False

    if use_registered_widgets:
        # Match application field forms, including custom widgets that Crispy
        # does not recognize as standard Django inputs.
        attrs = {"class": "input w-full"}
        if definition.widget_factory is not None:
            field.widget = definition.widget_factory(
                FieldContext(form_field=field, attrs=attrs)
            )
        elif not isinstance(field.widget, forms.CheckboxInput):
            field.widget.attrs.setdefault("class", attrs["class"])
    if field.widget.needs_multipart_form:
        raise ValidationError("This field type is unavailable for this form.")
    return SchemaField(name, field)


def build_schema_fields(
    schema: Any,
    *,
    use_registered_widgets: bool = True,
    reserved_names: frozenset[str] = frozenset(),
) -> dict[str, SchemaField]:
    """Validate schema rows and return their Django fields in their saved order."""
    if schema in (None, "", []):
        return {}
    if not isinstance(schema, list):
        raise ValidationError("Enter an ordered list of input fields.")

    fields = {}
    for index, row in enumerate(schema, start=1):
        if not isinstance(row, dict):
            raise ValidationError(
                f"Input field {index} must have a name, type, and settings."
            )
        name, field_type, settings = (
            row.get("name"),
            row.get("type"),
            row.get("settings"),
        )
        if not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*", name
        ):
            raise ValidationError(
                f"Input field {index} needs a name using letters, numbers, and underscores, "
                "starting with a letter or underscore."
            )
        if name in reserved_names:
            raise ValidationError(f"Input field {name} uses a reserved name.")
        if name in fields:
            raise ValidationError(f"Input field names must be unique. Rename {name}.")
        if (
            not isinstance(field_type, str)
            or not field_type
            or not isinstance(settings, dict)
        ):
            raise ValidationError(
                f"Input field {name} must have a field type and settings."
            )
        try:
            definition = FIELD_TYPE_REGISTRY.from_id(field_type)
        except ValueError as error:
            raise ValidationError(
                f"Input field {name} uses an unavailable field type."
            ) from error
        try:
            fields[name] = _build_input_field(
                name,
                definition,
                settings,
                use_registered_widgets=use_registered_widgets,
            )
        except ValidationError as error:
            raise ValidationError(
                [f"{name}: {message}" for message in error.messages]
            ) from error
        except (KeyError, TypeError, ValueError) as error:
            raise ValidationError(
                f"Input field {name} has invalid construction settings."
            ) from error
    return fields


def _contains_reserved_key(value: Any, reserved_keys: frozenset[str]) -> bool:
    """Check nested JSON objects for keys owned by the consuming application."""
    if isinstance(value, dict):
        return bool(reserved_keys.intersection(value)) or any(
            _contains_reserved_key(item, reserved_keys) for item in value.values()
        )
    if isinstance(value, list):
        return any(_contains_reserved_key(item, reserved_keys) for item in value)
    return False


def clean_schema_values(
    form: forms.Form,
    fields: Mapping[str, SchemaField],
    *,
    reserved_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Serialize validated schema fields using their original keys and attach field errors."""
    values = {}
    for form_name, field in fields.items():
        if form_name not in form.cleaned_data:
            continue
        try:
            value = make_json_safe(form.cleaned_data[form_name])
            if reserved_keys and _contains_reserved_key(value, reserved_keys):
                raise ValidationError("This value contains a reserved workflow key.")
            json.dumps(value, allow_nan=False)
        except ValidationError as error:
            form.add_error(form_name, error)
        except (TypeError, ValueError):
            form.add_error(form_name, "Enter a value that can be stored in JSON.")
        else:
            values[field.name] = value
    return values
