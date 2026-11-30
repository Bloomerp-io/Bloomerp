"""Generate built-in references and extension guides from shared registries."""

import re
from pathlib import Path

from bloomerp.docs_generator.developers.markdown import code, render_model_fields, table
from bloomerp.docs_generator.docstring_examples import (
    DocstringExample,
    parse_docstring_examples,
    render_docstring_examples,
)
from bloomerp.utils.callables import resolve_model_selector
from bloomerp.utils.registry import BaseRegistry, RegistryDefinition
from pydantic import BaseModel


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
    sections.append(render_model_fields(definition, definition.model_fields))
    if examples:
        sections.append(render_docstring_examples(examples, level=level + 1))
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
) -> dict[Path, str]:
    """Return the built-in reference and an extension guide when examples exist."""
    definition = registry.registry_item_class
    definition_sections, examples = _definition_sections(definition, level=2)
    sections = ["# Built-ins", *definition_sections]
    all_examples = list(examples)
    for lookup_id, entry in registry.items():
        title = (
            getattr(entry, "label", None)
            or getattr(entry, "name", None)
            or getattr(entry, "display_name", None)
            or entry.id
        )
        identity = f"**ID** {code(entry.id)}"
        if lookup_id != entry.id:
            identity += f" · **Lookup ID** {code(lookup_id)}"
        sections.extend((f"## {title}", identity))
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

        values = []
        configurations = []
        for name in definition.model_fields:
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
            config_sections, config_examples = _definition_sections(config, level=3)
            sections.extend(config_sections)
            all_examples.extend(config_examples)
        if examples:
            sections.append(render_docstring_examples(examples, level=3))

    pages = {Path("builtins.md"): "\n\n".join(sections) + "\n"}
    extensions = tuple(
        dict.fromkeys(
            example for example in all_examples if example.kind == "extension"
        )
    )
    if extensions:
        name = _extension_name(definition)
        slug = name.lower().replace(" ", "-")
        pages[Path(f"create-a-custom-{slug}.md")] = (
            "\n\n".join(
                [
                    f"# Create a custom {name}",
                    "See the [built-in reference](builtins.md) for the definition fields and available built-ins.",
                    render_docstring_examples(extensions, level=2),
                ]
            )
            + "\n"
        )
    return pages
