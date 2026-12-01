"""Render public configuration metadata as Markdown tables."""

import inspect
import re
from collections.abc import Iterable
from enum import Enum
from typing import Any

from pydantic import BaseModel
from pydantic.fields import FieldInfo

CONSTRAINTS = {
    "min_length": "Minimum length",
    "max_length": "Maximum length",
    "gt": "Greater than",
    "ge": "At least",
    "lt": "Less than",
    "le": "At most",
    "pattern": "Pattern",
}


def code(value: str) -> str:
    """Format a value as inline Markdown code."""
    delimiter = "``" if "`" in value else "`"
    return f"{delimiter}{value}{delimiter}"


def type_label(annotation: Any) -> str:
    """Display an annotation with public type names in place of import paths."""
    if annotation is inspect.Parameter.empty:
        return "—"
    formatted = inspect.formatannotation(annotation)
    return re.sub(
        r"\b(?:bloomerp|django|typing|collections\.abc)(?:\.\w+)*\.", "", formatted
    )


def default_label(value: Any) -> str:
    """Describe a declared default without invoking callbacks or factories."""
    if isinstance(value, Enum):
        return f"{type(value).__name__}.{value.name}"
    if callable(value):
        return getattr(value, "__qualname__", type(value).__name__)
    return repr(value)


def field_default(field: FieldInfo) -> str:
    """Describe required fields, literal defaults, and declared factories."""
    if field.is_required():
        return "Required"
    factory = field.default_factory
    if factory is list:
        return code("[]")
    if factory is dict:
        return code("{}")
    if factory is not None:
        name = default_label(factory)
        return "Factory-defined" if name == "<lambda>" else f"Factory: {code(name)}"
    return code(default_label(field.default))


def table(headers: tuple[str, ...], rows: Iterable[tuple[str, ...]]) -> str:
    """Render Markdown table cells with escaped separators and no line breaks."""
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        cells = [" ".join(cell.splitlines()).replace("|", r"\|") for cell in row]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def render_model_fields(model: type[BaseModel], field_names: Iterable[str]) -> str:
    """Render selected Pydantic field definitions without constructing a model."""
    rows: list[tuple[str, ...]] = []
    for name in field_names:
        field = model.model_fields[name]
        constraints = [
            f"{label}: {code(repr(value))}"
            for entry in field.metadata
            for attribute, label in CONSTRAINTS.items()
            if (value := getattr(entry, attribute, None)) is not None
        ]
        rows.append(
            (
                code(name),
                code(type_label(field.annotation)),
                field_default(field),
                "<br>".join(
                    str(detail)
                    for detail in [field.description, *constraints]
                    if detail
                )
                or "—",
            )
        )
    return table(("Setting", "Type", "Default", "Description"), rows)
