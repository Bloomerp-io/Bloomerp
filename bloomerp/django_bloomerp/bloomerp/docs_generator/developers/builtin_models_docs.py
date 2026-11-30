"""Generate built-in model references grouped by Bloomerp module."""

from collections import defaultdict
from pathlib import Path

from bloomerp.docs_generator.developers.markdown import code, table
from bloomerp.docs_generator.docstring_examples import (
    parse_docstring_examples,
    render_docstring_examples,
)
from bloomerp.models.definition import BloomerpModelConfig, get_model_config
from bloomerp.modules.definition import MODULE_REGISTRY
from django.apps import apps
from django.db.models import Model


def _render_fields(model: type[Model]) -> str:
    """Render declared Django fields and their database columns where applicable."""
    rows: list[tuple[str, ...]] = []
    for field in model._meta.get_fields():
        if field.auto_created and not field.concrete:
            continue
        column = None if field.many_to_many else getattr(field, "column", None)
        related = getattr(field, "related_model", None)
        field_type = code(type(field).__name__)
        if isinstance(related, type) and issubclass(related, Model):
            field_type += f" to {code(related._meta.label)}"
        rows.append(
            (
                code(field.name),
                field_type,
                code(column) if column else "—",
                ("Yes" if field.null else "No") if column else "—",
                str(getattr(field, "help_text", "") or "") or "—",
            )
        )
    return table(("Field", "Type", "Column", "Nullable", "Description"), rows)


def _render_model(model: type[Model], config: BloomerpModelConfig | None) -> str:
    """Render the model's description, schema, and tagged docstring examples."""
    qualified_name = f"{model.__module__}.{model.__qualname__}"
    sections = [f"## {model.__name__}", code(qualified_name)]
    if config and config.is_internal:
        sections.append("**Internal model**")
    description = (config.description or "").strip() if config else ""
    if description:
        sections.append(description)

    # Django supplies this signature when the class has no authored docstring.
    signature = (
        f"{model.__name__}({', '.join(field.name for field in model._meta.fields)})"
    )
    docstring = model.__doc__ if model.__doc__ != signature else None
    prose, examples = parse_docstring_examples(docstring, source=qualified_name)
    if prose and prose != description:
        sections.append(prose)
    if not model._meta.proxy:
        sections.append(f"**Database table** {code(model._meta.db_table)}")
    sections.append(_render_fields(model))
    if examples:
        sections.append(render_docstring_examples(examples, level=3))
    return "\n\n".join(sections)


def _model_name(entry: tuple[type[Model], BloomerpModelConfig | None]) -> str:
    """Sort a module's models by their Django model name."""
    return entry[0]._meta.model_name


def generate_builtin_models_docs() -> dict[Path, str]:
    """Return one reference file per module for the shared documentation index."""
    groups: dict[str, list[tuple[type[Model], BloomerpModelConfig | None]]] = (
        defaultdict(list)
    )
    module_names: dict[str, str] = {}
    for model in apps.get_app_config("bloomerp").get_models():
        if not model.__module__.startswith("bloomerp.models."):
            continue
        module = MODULE_REGISTRY.get_module_for_model(model)
        module_id = (module.full_id or module.id) if module else "unassigned"
        module_names[module_id] = module.name if module else "Unassigned"
        groups[module_id].append((model, get_model_config(model)))

    pages: dict[Path, str] = {}
    for module_id, entries in sorted(groups.items()):
        filename = f"{module_id}.md" if module_id != "index" else "module-index.md"
        models = sorted(entries, key=_model_name)
        links = []
        for model, config in models:
            internal = " · Internal" if config and config.is_internal else ""
            links.append(f"- [{model.__name__}](#{model._meta.model_name}){internal}")
        pages[Path(filename)] = (
            "\n\n".join(
                [
                    f"# {module_names[module_id]} models",
                    "\n".join(links),
                    "Column and nullable values apply to fields stored on the model's table.",
                    *(_render_model(model, config) for model, config in models),
                ]
            )
            + "\n"
        )
    return pages
