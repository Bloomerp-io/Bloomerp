"""Generate built-in references and extension guides from shared registries."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from bloomerp.automation.registry import WorkflowNodeDefinition
from bloomerp.docs_generator.developers.markdown import code, render_model_fields, table
from bloomerp.docs_generator.docstring_examples import (
    DocstringExample,
    parse_docstring_examples,
    render_docstring_examples,
)
from bloomerp.utils.callables import resolve_model_selector
from bloomerp.utils.registry import BaseRegistry, RegistryDefinition
from bloomerp.views.mcp.workflows_resource import node_reference


def _workflow_parameter_row(field: dict[str, Any]) -> tuple[str, ...]:
    """Render a declared form field using the same static metadata as MCP."""
    initial = "—"
    if field.get("initial") is not None:
        initial = code(repr(field["initial"]))
    elif field["default_status"] == "dynamic_not_evaluated":
        initial = "Dynamic"

    details = [field["help_text"] or field["label"]]
    choices = []
    for key, label in field.get("choices", []):
        if isinstance(label, list):
            choices.extend(code(str(value)) for value, _ in label)
        else:
            choices.append(code(str(key)))
    if choices:
        details.append("Choices: " + ", ".join(choices))
    for key, label in (
        ("min_value", "Minimum"),
        ("max_value", "Maximum"),
        ("min_length", "Minimum length"),
        ("max_length", "Maximum length"),
    ):
        if key in field:
            details.append(f"{label}: {code(str(field[key]))}")
    return (
        code(field["name"]),
        code(field["form_field_type"]),
        "Yes" if field["required"] else "No",
        initial,
        "<br>".join(details),
    )


def _workflow_parameters(entry: WorkflowNodeDefinition) -> str:
    """Describe registered parameters without constructing forms or running nodes."""
    reference = node_reference(entry)
    if reference["configuration_status"] != "declared_fields_only":
        return "No configuration form is declared."
    if not reference["parameters"]:
        return "No parameters are declared."
    return table(
        ("Parameter", "Form field", "Required", "Initial value", "Description"),
        (_workflow_parameter_row(field) for field in reference["parameters"]),
    )


def _usage_examples(examples: tuple[DocstringExample, ...], *, level: int) -> str:
    """Keep usage examples in the reference and reserve extensions for the guide."""
    return render_docstring_examples(
        tuple(example for example in examples if example.kind == "usage"), level=level
    )


def _definition_sections(
    definition: type[BaseModel],
    *,
    level: int,
) -> tuple[list[str], tuple[DocstringExample, ...]]:
    """Render the definition reference and return its examples for the guide."""
    source = f"{definition.__module__}.{definition.__qualname__}"
    prose, examples = parse_docstring_examples(definition.__doc__, source=source)
    sections = [f"{'#' * level} {definition.__name__}"]
    if prose:
        sections.append(prose)
    fields = [name for name in definition.model_fields if name != "documentation"]
    if issubclass(definition, WorkflowNodeDefinition):
        fields.remove("icon")
    sections.append(render_model_fields(definition, fields))
    if usage := _usage_examples(examples, level=level + 1):
        sections.append(usage)
    return sections, examples


def _extension_name(definition: type[RegistryDefinition]) -> str:
    """Name the extension after its definition while keeping acronyms readable."""
    name = definition.__name__.removeprefix("Registered").removesuffix("Definition")
    name = name.removesuffix("Config") or definition.__name__
    words = re.findall(r"VoIP|[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+", name)
    return " ".join(
        word if word.isupper() or word == "VoIP" else word.lower() for word in words
    )


def generate_registry_docs[DefinitionT: RegistryDefinition](
    registry: BaseRegistry[DefinitionT],
    *,
    group_by: Callable[[DefinitionT], str] | None = None,
) -> dict[Path, str]:
    """Build the reference and extension guide, grouping entries by optional heading.

    Groups appear in first-seen order and retain registration order within each
    group. Without a grouping callback, entries remain at the top level.
    """
    definition = registry.registry_item_class
    definition_sections, examples = _definition_sections(definition, level=2)
    reference = ["# Built-ins", *definition_sections]
    metadata_fields = list(definition.model_fields)
    if issubclass(definition, WorkflowNodeDefinition):
        reference.append(
            "The parameter tables list fields declared on each executor's configuration "
            "form. Initial values are editor suggestions and may differ from runtime "
            "defaults. Fields added at runtime and dynamic choices are omitted."
        )
        metadata_fields = [
            name
            for name in metadata_fields
            if name not in {"type", "icon", "output_port_keys_parameter"}
        ]
    all_examples = list(examples)
    groups: dict[str | None, list[str]] = {}
    entry_level = 3 if group_by is not None else 2
    for lookup_id, entry in registry.items():
        heading = group_by(entry) if group_by is not None else None
        sections = groups.setdefault(heading, [])
        title = (
            getattr(entry, "label", None)
            or getattr(entry, "name", None)
            or getattr(entry, "display_name", None)
            or entry.id
        )
        identity = f"**ID** {code(entry.id)}"
        if lookup_id != entry.id:
            identity += f" · **Lookup ID** {code(lookup_id)}"
        if isinstance(entry, WorkflowNodeDefinition):
            identity += f" · **Type** {code(entry.type)}"
        sections.extend((f"{'#' * entry_level} {title}", identity))
        description = getattr(entry, "description", None)
        if description:
            sections.append(str(description))
        if "models" in definition.model_fields:
            selection = resolve_model_selector(entry.models)
            if selection == "__all__":
                scope = "All models"
            else:
                models = (
                    selection
                    if isinstance(selection, list)
                    else [selection]
                    if selection
                    else []
                )
                scope = (
                    ", ".join(code(model._meta.label_lower) for model in models)
                    or "No models"
                )
            sections.append(f"**Models** {scope}")

        source = f"{definition.__name__}[{lookup_id!r}].documentation"
        prose, examples = parse_docstring_examples(entry.documentation, source=source)
        all_examples.extend(examples)
        if prose:
            sections.append(prose)

        if isinstance(entry, WorkflowNodeDefinition):
            sections.append(_workflow_parameters(entry))
            if entry.output_port_keys_parameter:
                sections.append(
                    f"Each key in {code(entry.output_port_keys_parameter)} defines an output port."
                )

        values = []
        configurations = []
        for name in metadata_fields:
            value = getattr(entry, name)
            if isinstance(value, type) and issubclass(value, BaseModel):
                if value not in configurations:
                    configurations.append(value)
            elif (
                name
                not in {
                    "id",
                    "label",
                    "name",
                    "display_name",
                    "description",
                    "documentation",
                    "models",
                }
                and isinstance(value, (str, int, float, bool))
                and value != ""
            ):
                values.append((code(name), code(str(value))))
        if values:
            sections.append(table(("Field", "Value"), values))
        for config in configurations:
            config_sections, config_examples = _definition_sections(
                config, level=entry_level + 1
            )
            sections.extend(config_sections)
            all_examples.extend(config_examples)
        if usage := _usage_examples(examples, level=entry_level + 1):
            sections.append(usage)

    pages: dict[Path, str] = {}
    extensions = tuple(
        dict.fromkeys(
            example for example in all_examples if example.kind == "extension"
        )
    )
    if extensions:
        name = _extension_name(definition)
        slug = name.lower().replace(" ", "-")
        guide = Path(f"create-a-custom-{slug}.md")
        reference.append(f"[Create a custom {name}]({guide})")
        pages[guide] = (
            "\n\n".join(
                [
                    f"# Create a custom {name}",
                    "See the [built-in reference](builtins.md) for the definition fields and available built-ins.",
                    render_docstring_examples(extensions, level=2),
                ]
            )
            + "\n"
        )
    for heading, sections in groups.items():
        if heading is not None:
            reference.append(f"## {heading}")
        reference.extend(sections)
    return {Path("builtins.md"): "\n\n".join(reference) + "\n", **pages}
