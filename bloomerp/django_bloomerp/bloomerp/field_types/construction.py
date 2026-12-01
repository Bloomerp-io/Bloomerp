from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from math import isfinite
from typing import Any, Literal

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import models


@dataclass
class FieldConstructionOption:
    id: str
    label: str
    primitive_input_type: Literal[
        "text", "number", "bool", "list", "model", "choices", "callable"
    ]
    description: str | None = None
    required: bool = False
    default_value: Any = None
    choices: list[str] | None = None  # valid values when primitive_input_type='choices'
    mutually_exclusive_with: list[str] = dataclass_field(default_factory=list)
    python_type: Any = Any
    choice_values: Mapping[str, Any] = dataclass_field(default_factory=dict)

    def __hash__(self) -> int:
        return hash(self.id)

    def resolve(self, value: Any) -> Any:
        """Validate a serialized construction option and resolve its registered value."""
        kind = self.primitive_input_type
        if self.choices is not None:
            if not isinstance(value, str) or value not in self.choices:
                raise ValidationError(
                    f"{self.label} must be one of the available choices."
                )
            return self.choice_values.get(value, value)
        if kind == "model":
            return resolve_construction_model(value)
        if kind == "callable":
            raise ValidationError(f"{self.label} must use a registered callable.")
        if (
            (kind == "bool" and not isinstance(value, bool))
            or (
                kind == "number"
                and not _is_construction_number(value, self.python_type)
            )
            or (
                kind == "text"
                and self.python_type is str
                and not isinstance(value, str)
            )
            or (kind in ("list", "choices") and not isinstance(value, list))
        ):
            raise ValidationError(f"{self.label} has an invalid value.")
        if kind == "choices" and not all(
            isinstance(item, (list, tuple))
            and len(item) == 2
            and isinstance(item[0], (str, int, float))
            and isinstance(item[1], str)
            for item in value
        ):
            raise ValidationError(f"{self.label} must contain value and label pairs.")
        return value


def _is_construction_number(value: Any, python_type: Any) -> bool:
    """Distinguish JSON numbers and whole numbers from booleans."""
    return type(value) is int or (
        python_type is not int and type(value) is float and isfinite(value)
    )


def resolve_construction_model(reference: Any) -> type[models.Model]:
    """Resolve an installed Django model from a trusted class or portable model label."""
    if isinstance(reference, type) and issubclass(reference, models.Model):
        return reference
    if isinstance(reference, str):
        try:
            return apps.get_model(reference)
        except (LookupError, ValueError):
            pass
    raise ValidationError("Select an installed related model.")


def construction_value_reference(value: Any) -> Any:
    """Represent model and callable objects without evaluating user-supplied paths."""
    if isinstance(value, type) and issubclass(value, models.Model):
        return value._meta.label_lower
    if (
        callable(value)
        and hasattr(value, "__module__")
        and hasattr(value, "__qualname__")
    ):
        return f"{value.__module__}.{value.__qualname__}"
    return value


NULL_FIELD_OPTION = FieldConstructionOption(
    id="null",
    label="Nullable",
    primitive_input_type="bool",
    description="Whether this field can be set to null",
    default_value=True,
    python_type=bool,
)

BLANK_FIELD_OPTION = FieldConstructionOption(
    id="blank",
    label="Allow Empty Input",
    primitive_input_type="bool",
    description="Whether this field can be left empty in forms.",
    default_value=True,
    python_type=bool,
)

UNIQUE_FIELD_OPTION = FieldConstructionOption(
    id="unique",
    label="Unique",
    primitive_input_type="bool",
    description="Whether values for this field must be unique.",
    default_value=False,
    python_type=bool,
)

DB_INDEX_FIELD_OPTION = FieldConstructionOption(
    id="db_index",
    label="Indexed",
    primitive_input_type="bool",
    description="Whether to create a database index for this field.",
    default_value=False,
    python_type=bool,
)

DEFAULT_FIELD_OPTION = FieldConstructionOption(
    id="default",
    label="Default Value",
    primitive_input_type="text",
    description="Default value used when no value is provided.",
    python_type=Any,
)

HELP_TEXT_FIELD_OPTION = FieldConstructionOption(
    id="help_text",
    label="Help Text",
    primitive_input_type="text",
    description="Optional helper text shown to end users on forms.",
    default_value="",
    python_type=str,
)

MAX_LENGTH_FIELD_OPTION = FieldConstructionOption(
    id="max_length",
    label="Maximum Length",
    primitive_input_type="number",
    description="Maximum number of characters allowed.",
    required=True,
    python_type=int,
)

MAX_DIGITS_FIELD_OPTION = FieldConstructionOption(
    id="max_digits",
    label="Max Digits",
    primitive_input_type="number",
    description="Maximum number of digits stored by this decimal field.",
    required=True,
    python_type=int,
)

DECIMAL_PLACES_FIELD_OPTION = FieldConstructionOption(
    id="decimal_places",
    label="Decimal Places",
    primitive_input_type="number",
    description="Number of decimal places stored by this decimal field.",
    required=True,
    python_type=int,
)

UPLOAD_TO_FIELD_OPTION = FieldConstructionOption(
    id="upload_to",
    label="Upload Folder",
    primitive_input_type="text",
    description="Storage path prefix used when uploading files.",
    default_value="",
    python_type=str,
)

AUTO_NOW_FIELD_OPTION = FieldConstructionOption(
    id="auto_now",
    label="Auto Update On Save",
    primitive_input_type="bool",
    description="Automatically update this field to the current date/time on each save.",
    default_value=False,
    mutually_exclusive_with=["auto_now_add"],
    python_type=bool,
)

AUTO_NOW_ADD_FIELD_OPTION = FieldConstructionOption(
    id="auto_now_add",
    label="Auto Set On Create",
    primitive_input_type="bool",
    description="Automatically set this field to the current date/time when the object is created.",
    default_value=False,
    mutually_exclusive_with=["auto_now"],
    python_type=bool,
)

RELATED_NAME_FIELD_OPTION = FieldConstructionOption(
    id="related_name",
    label="Reverse Relation Name",
    primitive_input_type="text",
    description="Optional related_name used on the reverse side of relationships.",
    python_type=str,
)

VERBOSE_NAME_FIELD_OPTION = FieldConstructionOption(
    id="verbose_name",
    label="Label",
    primitive_input_type="text",
    description="Human-readable name shown as the field label in forms and admin.",
    python_type=str,
)

TO_FIELD_OPTION = FieldConstructionOption(
    id="to",
    label="Related Model",
    primitive_input_type="model",
    description="The model this field points to.",
    required=True,
    python_type=type[models.Model] | str,
)

ON_DELETE_CHOICES = {
    "CASCADE": models.CASCADE,
    "PROTECT": models.PROTECT,
    "SET_NULL": models.SET_NULL,
    "SET_DEFAULT": models.SET_DEFAULT,
    "DO_NOTHING": models.DO_NOTHING,
}

ON_DELETE_FIELD_OPTION = FieldConstructionOption(
    id="on_delete",
    label="On Delete Behaviour",
    primitive_input_type="choices",
    description="What happens to this object when the related object is deleted.",
    required=True,
    default_value="CASCADE",
    choices=list(ON_DELETE_CHOICES),
    python_type=Callable[..., Any],
    choice_values=ON_DELETE_CHOICES,
)

CHOICES_FIELD_OPTION = FieldConstructionOption(
    id="choices",
    label="Choices",
    primitive_input_type="choices",
    description="Fixed options available for this field.",
    required=True,
    default_value=[],
    python_type=list[tuple[Any, Any]],
)

PROPERTY_EXPRESSION = FieldConstructionOption(
    id="property_expression",
    label="Property Expression",
    primitive_input_type="text",
    description="Python expression used to compute the value of this property field.",
    required=True,
    default_value="return self",
    python_type=str,
)

COMMON_FIELD_OPTIONS = [
    VERBOSE_NAME_FIELD_OPTION,
    NULL_FIELD_OPTION,
    BLANK_FIELD_OPTION,
    UNIQUE_FIELD_OPTION,
    DB_INDEX_FIELD_OPTION,
    DEFAULT_FIELD_OPTION,
    HELP_TEXT_FIELD_OPTION,
]

COMMON_TEXT_FIELD_OPTIONS = [
    *COMMON_FIELD_OPTIONS,
    MAX_LENGTH_FIELD_OPTION,
]

COMMON_CHOICE_FIELD_OPTIONS = [
    *COMMON_FIELD_OPTIONS,
    CHOICES_FIELD_OPTION,
    MAX_LENGTH_FIELD_OPTION,
]

COMMON_RELATION_FIELD_OPTIONS = [
    TO_FIELD_OPTION,
    VERBOSE_NAME_FIELD_OPTION,
    NULL_FIELD_OPTION,
    BLANK_FIELD_OPTION,
    DB_INDEX_FIELD_OPTION,
    RELATED_NAME_FIELD_OPTION,
    HELP_TEXT_FIELD_OPTION,
]
